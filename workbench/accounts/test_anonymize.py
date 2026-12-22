import datetime as dt
from importlib import import_module
from types import SimpleNamespace
from unittest import mock

from django.apps import apps
from django.conf import settings
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all, override
from time_machine import travel

from workbench import factories
from workbench.accounts import anonymize as anonymize_module
from workbench.accounts.anonymize import (
    announce_anonymization,
    anonymize,
    anonymize_users,
    years_later,
)
from workbench.accounts.features import FEATURES, F
from workbench.accounts.middleware import set_user_name
from workbench.accounts.models import APIToken, User
from workbench.audit.models import LoggedAction
from workbench.awt.models import Absence, Employment, VacationDaysOverride
from workbench.contacts.models import NewsletterOutreach
from workbench.logbook.models import Break, LoggedHours
from workbench.projects.models import InternalType, InternalTypeUser
from workbench.timer.models import Timestamp
from workbench.tools.testing import html_mail
from workbench.tools.validation import in_days


backfill = import_module(
    "workbench.accounts.migrations.0034_backfill_deactivated_on"
).backfill


def deactivated(**kwargs):
    user = factories.UserFactory.create(**kwargs)
    user.is_active = False
    user.save()
    return user


class DeactivationTest(TestCase):
    def test_failing_user(self):
        """A failing user doesn't keep the others from being anonymized"""
        users = [
            factories.UserFactory.create(is_active=False, anonymize_on=in_days(-1))
            for _i in range(2)
        ]
        original = anonymize_module.anonymize
        failed = []

        def fail_once(user):
            if not failed:
                failed.append(user)
                raise ValueError("Broken")
            return original(user)

        with (
            mock.patch.object(anonymize_module, "anonymize", fail_once),
            self.assertRaises(ValueError),
        ):
            anonymize_users()
        self.assertEqual(
            {
                bool(u.anonymized_on)
                for u in User.objects.filter(id__in=[u.pk for u in users])
            },
            {True, False},
        )

    def test_deactivating_and_reactivating(self):
        """Deactivating records the date, reactivating clears it and the
        announcement"""
        user = factories.UserFactory.create()
        self.assertIsNone(user.deactivated_on)

        with travel("2026-12-03"):
            user.is_active = False
            user.save()
        user.refresh_from_db()
        self.assertEqual(user.deactivated_on, dt.date(2026, 12, 3))

        # Saving again doesn't move the date
        user.save()
        user.refresh_from_db()
        self.assertEqual(user.deactivated_on, dt.date(2026, 12, 3))

        User.objects.filter(pk=user.pk).update(anonymize_on=dt.date(2037, 1, 1))
        user.refresh_from_db()
        user.is_active = True
        user.save(update_fields=["is_active"])
        user.refresh_from_db()
        self.assertIsNone(user.deactivated_on)
        self.assertIsNone(user.anonymize_on)

    def test_deactivating_deletes_api_tokens(self):
        """Reactivated users don't get their old tokens back"""
        user = factories.UserFactory.create()
        APIToken.create_for(user=user, title="wb", access=APIToken.Access.READ)
        timer_token = user.token
        user.is_active = False
        user.save(update_fields=["is_active"])
        self.assertFalse(APIToken.objects.filter(user=user).exists())

        user.is_active = True
        user.save()
        user.refresh_from_db()
        self.assertNotEqual(user.token, timer_token)
        response = self.client.post(
            "/create-timestamp/", {"type": "start", "token": timer_token}
        )
        self.assertEqual(response.status_code, 400)

    def test_deactivating_ends_employments(self):
        """Inactive users can't have an employment without end, in the user
        admin (also ending it in the same step) and the employment admin"""
        user = factories.UserFactory.create()
        employment = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1)
        )
        self.client.force_login(factories.UserFactory.create(is_admin=True))
        url = f"/admin/accounts/user/{user.pk}/change/"
        response = self.client.get(url)
        data = {
            key: value
            for key, value in response.context["adminform"].form.initial.items()
            if value is not None and not isinstance(value, (list, tuple))
        }
        for inline in response.context["inline_admin_formsets"]:
            formset = inline.formset
            data[f"{formset.prefix}-TOTAL_FORMS"] = formset.total_form_count()
            data[f"{formset.prefix}-INITIAL_FORMS"] = formset.initial_form_count()
            for form in formset.initial_forms:
                for name in form.fields:
                    if (value := form[name].value()) is not None:
                        data[form.add_prefix(name)] = value
                if isinstance(form.instance, Employment):
                    until = form.add_prefix("date_until")
        del data["is_active"]

        response = self.client.post(url, data)
        self.assertContains(response, "Inactive users can&#x27;t have")
        user.refresh_from_db()
        self.assertTrue(user.is_active)

        response = self.client.post(url, data | {until: "2026-11-30"})
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

        response = self.client.post(
            f"/admin/awt/employment/{employment.pk}/change/",
            {
                "user": user.pk,
                "date_from": "2020-01-01",
                "date_until": dt.date.max.isoformat(),
                "percentage": "100",
                "vacation_weeks": "5",
                "notes": "",
            },
        )
        self.assertContains(response, "Inactive users can&#x27;t have")

    def test_created_inactive(self):
        """Users created inactive count from their creation"""
        user = factories.UserFactory.create(is_active=False)
        self.assertEqual(user.deactivated_on, dt.date.today())

    def test_anonymized_users_stay_inactive(self):
        """Anonymized users can't be reactivated, neither by the form nor by
        saving them"""
        user = deactivated()
        User.objects.filter(pk=user.pk).update(anonymized_on=dt.date.today())
        user.refresh_from_db()

        user.is_active = True
        with self.assertRaises(ValidationError):
            user.full_clean()
        with self.assertRaises(ValidationError):
            user.save()
        # Clearing the date in memory doesn't help
        user.anonymized_on = None
        with self.assertRaises(ValidationError):
            user.save()

    def test_admin(self):
        """The admin shows anonymized users read only"""
        user = deactivated()
        User.objects.filter(pk=user.pk).update(anonymized_on=dt.date.today())
        self.client.force_login(factories.UserFactory.create(is_admin=True))

        url = f"/admin/accounts/user/{user.pk}/change/"
        response = self.client.get(url)
        self.assertContains(response, "Anonymization")
        self.assertNotContains(response, 'name="is_active"')
        response = self.client.post(url, {"is_active": "on"})
        self.assertEqual(response.status_code, 403)
        response = self.client.get(f"/admin/accounts/user/{user.pk}/delete/")
        self.assertEqual(response.status_code, 403)

    def test_other_admins(self):
        """The admins of employments, absences, vacation day overrides,
        internal types and teams don't offer anonymized users and show
        their rows read only"""
        user = deactivated()
        employment = factories.EmploymentFactory.create(user=user)
        override = VacationDaysOverride.objects.create(year=2026, user=user, days=2)
        User.objects.filter(pk=user.pk).update(anonymized_on=dt.date.today())
        self.client.force_login(factories.UserFactory.create(is_admin=True))

        workbench = SimpleNamespace(
            **vars(settings.WORKBENCH) | {"READ_WRITE_ADMIN": True}
        )
        self.enterContext(override_settings(WORKBENCH=workbench))
        for url in [
            "/admin/awt/employment/add/",
            "/admin/awt/absence/add/",
            "/admin/awt/vacationdaysoverride/add/",
            "/admin/projects/internaltype/add/",
            "/admin/accounts/team/add/",
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, f'value="{user.pk}"')

        for url in [
            f"/admin/awt/employment/{employment.pk}/",
            f"/admin/awt/vacationdaysoverride/{override.pk}/",
        ]:
            with self.subTest(url=url):
                response = self.client.post(url + "change/", {"user": user.pk})
                self.assertEqual(response.status_code, 403)
                response = self.client.get(url + "delete/")
                self.assertEqual(response.status_code, 403)

    def test_years_later(self):
        self.assertEqual(years_later(dt.date(2016, 2, 29), 10), dt.date(2026, 2, 28))
        self.assertEqual(years_later(dt.date(2026, 12, 3), -10), dt.date(2016, 12, 3))


@override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
class AnnounceTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_announce(self):
        """Users deactivated ten years before the end of the month are
        announced once, anonymized at least 30 days later"""
        hr = factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        factories.UserFactory.create(is_admin=True)  # Not notified
        with travel("2016-11-20"):
            early = deactivated(_full_name="Hans Muster", _short_name="hm")
        with travel("2016-12-28"):
            late = deactivated()
        with travel("2017-01-01"):
            later = deactivated()
        with travel("2016-01-01"):
            active = factories.UserFactory.create()

        with travel("2026-12-03"):
            announce_anonymization()

        early.refresh_from_db()
        late.refresh_from_db()
        later.refresh_from_db()
        self.assertEqual(early.anonymize_on, dt.date(2027, 1, 2))
        self.assertEqual(late.anonymize_on, dt.date(2027, 1, 2))
        self.assertIsNone(later.anonymize_on)
        active.refresh_from_db()
        self.assertIsNone(active.anonymize_on)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [hr.email])
        self.assertEqual(mail.outbox[0].subject, "Users who left will be anonymized")
        self.assertIn(
            "Hans Muster (hm), deactivated on 20.11.2016: 02.01.2027",
            mail.outbox[0].body,
        )
        self.assertIn("Hans Muster", html_mail(mail.outbox[0]))

        # Announced once
        with travel("2026-12-04"):
            announce_anonymization()
        self.assertEqual(len(mail.outbox), 1)

        # The next month brings the next ones, anonymized ten years after
        with travel("2027-01-01"):
            announce_anonymization()
        later.refresh_from_db()
        self.assertEqual(later.anonymize_on, dt.date(2027, 1, 31))
        self.assertEqual(len(mail.outbox), 2)

    def test_mail_failing(self):
        """Users are only marked as announced once the notice has been sent"""
        factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        with travel("2010-01-01"):
            user = deactivated()
        with (
            mock.patch(
                "django.core.mail.EmailMessage.send", side_effect=OSError("SMTP")
            ),
            self.assertRaises(OSError),
        ):
            announce_anonymization()
        user.refresh_from_db()
        self.assertIsNone(user.anonymize_on)

    def test_admins_without_personnel_administration(self):
        """Nobody has personnel administration: the admins are notified"""
        admin = factories.UserFactory.create(is_admin=True)
        with travel("2010-01-01"):
            deactivated()
        announce_anonymization()
        self.assertEqual([message.to for message in mail.outbox], [[admin.email]])

    def test_without_deactivation_date(self):
        """Users deactivated without ``save()`` aren't anonymized"""
        factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        user = factories.UserFactory.create()
        User.objects.filter(pk=user.pk).update(is_active=False)
        announce_anonymization()
        self.assertEqual(len(mail.outbox), 0)

    def test_announce_failing_mail(self):
        """A failing mail doesn't keep the others from being sent; the users
        count as announced once someone got the notice"""
        factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        with travel("2016-11-20"):
            user = deactivated()

        send = EmailMultiAlternatives.send
        calls = []

        def fail_first(message, *args, **kwargs):
            calls.append(message)
            if len(calls) == 1:
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            travel("2026-12-03"),
            mock.patch.object(EmailMultiAlternatives, "send", fail_first),
            self.assertRaises(OSError),
        ):
            announce_anonymization()

        self.assertEqual(len(calls), 2)
        self.assertEqual(len(mail.outbox), 1)
        user.refresh_from_db()
        self.assertEqual(user.anonymize_on, dt.date(2027, 1, 2))


class AnonymizeTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_anonymize(self):
        """Working time data, name and history go, logged hours and the
        employments stay"""
        user = factories.UserFactory.create(
            _full_name="Hans Muster",
            _short_name="hm",
            date_of_employment=dt.date(2008, 1, 1),
            person=factories.PersonFactory.create(),
        )
        other = factories.UserFactory.create()
        set_user_name(user)
        employment = factories.EmploymentFactory.create(
            user=user,
            date_from=dt.date(2008, 1, 1),
            notes="Raise in March",
            hourly_labor_costs=80,
            green_hours_target=70,
        )
        employment.date_until = dt.date(2016, 6, 30)
        employment.save()
        factories.AbsenceFactory.create(user=user, starts_on=dt.date(2015, 3, 2))
        VacationDaysOverride.objects.create(
            user=user,
            year=2015,
            type=VacationDaysOverride.Type.RELATIVE,
            days=2,
            notes="Move",
        )
        factories.BreakFactory.create(user=user)
        Timestamp.objects.create(user=user, type=Timestamp.STOP)
        InternalTypeUser.objects.create(
            user=user,
            internal_type=InternalType.objects.create(name="Admin", percentage=10),
        )
        APIToken.create_for(user=user, title="wb", access=APIToken.Access.READ)
        hours = factories.LoggedHoursFactory.create(rendered_by=user, created_by=user)
        user.pinned_projects.add(hours.service.project)
        factories.TeamFactory.create().members.add(user)
        LogEntry.objects.create(
            user=user,
            content_type=ContentType.objects.get_for_model(User),
            object_id=str(other.pk),
            object_repr=str(other),
            action_flag=CHANGE,
        )
        set_user_name(other)
        other.planning_hours_per_day = 6
        other.save()  # Changes of others stay as they are

        user.is_active = False
        user.save()
        User.objects.filter(pk=user.pk).update(anonymize_on=dt.date.today())
        anonymize_users()
        user.refresh_from_db()

        self.assertEqual(user.get_full_name(), f"Anonymized user {user.pk}")
        with override("de"):
            self.assertEqual(
                user.get_full_name(), f"Anonymisierte:r Mitarbeiter:in {user.pk}"
            )
        self.assertEqual(user.get_short_name(), f"#{user.pk}")
        self.assertEqual(user.email, f"user-{user.pk}@anonymized.invalid")
        self.assertFalse(user.has_usable_password())
        self.assertEqual((user._full_name, user._short_name), ("", ""))
        self.assertIsNone(user.person)
        self.assertIsNone(user.date_of_employment)
        self.assertEqual(user.anonymized_on, dt.date.today())

        self.assertFalse(Absence.objects.filter(user=user).exists())
        self.assertFalse(VacationDaysOverride.objects.filter(user=user).exists())
        self.assertFalse(Break.objects.filter(user=user).exists())
        self.assertFalse(Timestamp.objects.filter(user=user).exists())
        self.assertFalse(InternalTypeUser.objects.filter(user=user).exists())
        self.assertFalse(APIToken.objects.filter(user=user).exists())
        self.assertFalse(LogEntry.objects.filter(user=user).exists())
        self.assertFalse(user.pinned_projects.exists())
        self.assertFalse(user.teams.exists())

        employment.refresh_from_db()
        self.assertEqual(employment.notes, "")
        self.assertEqual(employment.percentage, 100)
        self.assertIsNone(employment.hourly_labor_costs)
        self.assertIsNone(employment.green_hours_target)
        self.assertTrue(
            LoggedHours.objects.filter(pk=hours.pk, rendered_by=user).exists()
        )

        # The history of the user and their rows is gone, their initials too
        self.assertFalse(
            LoggedAction.objects
            .for_model(User)
            .filter(row_data__id=str(user.pk))
            .exists()
        )
        self.assertFalse(
            LoggedAction.objects
            .for_model(Employment)
            .filter(row_data__user_id=str(user.pk))
            .exists()
        )
        names = set(LoggedAction.objects.values_list("user_name", flat=True))
        self.assertIn(f"user-{user.pk}-", names)
        self.assertFalse({
            name for name in names if name.startswith(f"user-{user.pk}-h")
        })
        self.assertIn(f"user-{other.pk}-{other.get_short_name()}", names)

        # Running again changes nothing
        anonymize_users()
        user.refresh_from_db()
        self.assertEqual(user.anonymized_on, dt.date.today())

    def test_admin_log_entries_about_them(self):
        """Admin log entries about the user and their rows go, those about
        others stay"""
        user = factories.UserFactory.create(_full_name="Hans Muster")
        other = factories.UserFactory.create()
        absence = factories.AbsenceFactory.create(user=user)
        for obj in [user, absence, other]:
            LogEntry.objects.create(
                user=other,
                content_type=ContentType.objects.get_for_model(obj),
                object_id=str(obj.pk),
                object_repr=str(obj),
                action_flag=CHANGE,
            )
        user.is_active = False
        user.save()
        anonymize(user)
        self.assertEqual(
            list(LogEntry.objects.values_list("object_repr", flat=True)),
            [str(other)],
        )

    def test_archives_their_contacts(self):
        """People and organizations still having the user as their primary
        contact are archived (using them unarchives them); organizations
        with active people of others stay"""
        user = deactivated()
        other = factories.UserFactory.create()
        theirs = factories.OrganizationFactory.create(primary_contact=user)
        person = factories.PersonFactory.create(
            primary_contact=user, organization=theirs
        )
        shared = factories.OrganizationFactory.create(primary_contact=user)
        factories.PersonFactory.create(primary_contact=other, organization=shared)
        unrelated = factories.PersonFactory.create(primary_contact=other)

        anonymize(user)
        for obj in [theirs, person, shared, unrelated]:
            obj.refresh_from_db()
        self.assertTrue(theirs.is_archived)
        self.assertTrue(person.is_archived)
        self.assertFalse(shared.is_archived)
        self.assertFalse(unrelated.is_archived)

    def test_newsletter_outreaches(self):
        """The copies of the user's name, email and portrait on newsletter
        outreaches go too"""
        user = deactivated()
        outreach = NewsletterOutreach.objects.create(
            person=factories.PersonFactory.create(),
            email="beispiel@example.com",
            given_name="Beispiel",
            family_name="Person",
            primary_contact=user,
            primary_contact_name="Hans Muster",
            primary_contact_email="hans@example.com",
            portrait_url="https://example.com/hm.jpg",
            email_sent=True,
        )
        anonymize(user)
        outreach.refresh_from_db()
        self.assertEqual(
            (
                outreach.primary_contact_name,
                outreach.primary_contact_email,
                outreach.portrait_url,
            ),
            ("", "", ""),
        )

    def test_keeps_contacts_in_use(self):
        """Organizations in use (e.g. an active site, a running recurring
        invoice or an open project) and the last contacts for outages of
        active sites stay; organizations left without active people of
        others are archived"""
        user = deactivated()
        other = factories.UserFactory.create()
        hosting = factories.OrganizationFactory.create(primary_contact=user)
        outage = factories.PersonFactory.create(
            primary_contact=user, organization=hosting
        )
        site = factories.SiteFactory.create(customer=hosting, owned_by=other)
        site.contacts.create(person=outage, role="outage")
        customer = factories.OrganizationFactory.create(primary_contact=user)
        factories.ProjectFactory.create(customer=customer, owned_by=other)
        left = factories.OrganizationFactory.create(primary_contact=other)
        last = factories.PersonFactory.create(primary_contact=user, organization=left)

        anonymize(user)
        for obj in [hosting, outage, customer, left, last]:
            obj.refresh_from_db()
        self.assertFalse(hosting.is_archived)
        self.assertFalse(outage.is_archived)
        self.assertFalse(customer.is_archived)
        self.assertTrue(last.is_archived)
        self.assertTrue(left.is_archived)

    def test_keeps_people_in_use(self):
        """People who are the contact of open projects or deals or of running
        recurring invoices stay, like archiving them by hand"""
        user = deactivated()
        other = factories.UserFactory.create()
        customer = factories.OrganizationFactory.create(primary_contact=other)
        project = factories.PersonFactory.create(
            primary_contact=user, organization=customer
        )
        factories.ProjectFactory.create(
            customer=customer, contact=project, owned_by=other
        )
        deal = factories.PersonFactory.create(
            primary_contact=user, organization=customer
        )
        factories.DealFactory.create(customer=customer, contact=deal, owned_by=other)
        recurring = factories.PersonFactory.create(
            primary_contact=user, organization=customer
        )
        factories.RecurringInvoiceFactory.create(
            customer=customer, contact=recurring, owned_by=other
        )

        anonymize(user)
        for person in [project, deal, recurring]:
            person.refresh_from_db()
            self.assertFalse(person.is_archived, person)

    def test_failing_part_way(self):
        """Users anonymized before a failure lose their initials in the audit
        log too"""
        first = deactivated(_short_name="ab")
        second = deactivated(_short_name="cd")
        for user in [first, second]:
            set_user_name(user)
            factories.AbsenceFactory.create(user=factories.UserFactory.create())
        User.objects.filter(pk__in=[first.pk, second.pk]).update(
            anonymize_on=dt.date.today()
        )
        calls = []

        def first_then_fail(user):
            calls.append(user)
            if len(calls) > 1:
                raise RuntimeError("Second")
            anonymize(user)

        with (
            mock.patch(
                "workbench.accounts.anonymize.anonymize", side_effect=first_then_fail
            ),
            self.assertRaises(RuntimeError),
        ):
            anonymize_users()
        anonymized = calls[0]
        self.assertFalse(
            LoggedAction.objects.filter(
                user_name=f"user-{anonymized.pk}-{anonymized._short_name}"
            ).exists()
        )

    def test_history_of_rows_moved_to_them(self):
        """The history of rows moved to the user goes too, also from
        before they were moved"""
        user = deactivated()
        other = factories.UserFactory.create()
        employment = factories.EmploymentFactory.create(
            user=other, notes="Notes about the user"
        )
        employment.user = user
        employment.save()

        anonymize(user)
        self.assertFalse(
            LoggedAction.objects
            .for_model(Employment)
            .filter(row_data__id=str(employment.pk))
            .exists()
        )

    def test_audit_user_names(self):
        """Initials go, tokens stay; other users keep theirs"""
        from workbench.accounts.anonymize import forget_audit_user_names

        user = factories.UserFactory.create(_short_name="ab")
        other = factories.UserFactory.create(_short_name="cd")
        for name in [
            f"user-{user.pk}-ab",
            f"user-{user.pk}-ab-token-3",
            f"user-{user.pk}0-ef",
            f"user-{other.pk}-cd",
        ]:
            set_user_name(name)
            factories.AbsenceFactory.create(user=other)

        forget_audit_user_names([user.pk])
        self.assertEqual(
            set(
                LoggedAction.objects.filter(user_name__startswith="user-").values_list(
                    "user_name", flat=True
                )
            ),
            {
                f"user-{user.pk}-",
                f"user-{user.pk}--token-3",
                f"user-{user.pk}0-ef",
                f"user-{other.pk}-cd",
            },
        )

    def test_not_yet(self):
        """Users announced for later and reactivated ones stay"""
        user = deactivated()
        User.objects.filter(pk=user.pk).update(
            anonymize_on=dt.date.today() + dt.timedelta(days=1)
        )
        anonymize_users()
        user.refresh_from_db()
        self.assertIsNone(user.anonymized_on)


class InterfaceTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_choices_and_api(self):
        """Selects and the users API leave anonymized users out"""
        anonymized = deactivated()
        User.objects.filter(pk=anonymized.pk).update(anonymized_on=dt.date.today())
        inactive = deactivated()

        ids = {
            id
            for _label, values in User.objects.choices(collapse_inactive=False)[1:]
            if isinstance(values, list)
            for id, _name in values
        }
        self.assertIn(inactive.pk, ids)
        self.assertNotIn(anonymized.pk, ids)

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/api/users/?include_inactive=true")
        ids = {user["id"] for user in response.json()["items"]}
        self.assertIn(inactive.pk, ids)
        self.assertNotIn(anonymized.pk, ids)

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_annual_working_time(self):
        """The annual working time leaves anonymized users out and hides the
        sums of the years they're missing from"""
        hr = factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        factories.YearFactory.create(
            year=2015, working_time_model=hr.working_time_model
        )
        factories.EmploymentFactory.create(user=hr, date_from=dt.date(2010, 1, 1))
        anonymized = factories.UserFactory.create(
            working_time_model=hr.working_time_model
        )
        factories.EmploymentFactory.create(
            user=anonymized,
            date_from=dt.date(2010, 1, 1),
            date_until=dt.date(2015, 12, 31),
        )
        anonymized.is_active = False
        anonymized.save()
        User.objects.filter(pk=anonymized.pk).update(anonymized_on=dt.date.today())

        self.client.force_login(hr)
        response = self.client.get("/report/annual-working-time/?year=2015&user=active")
        self.assertContains(response, hr.get_full_name())
        self.assertNotContains(response, f"Anonymized user {anonymized.pk}")
        self.assertContains(response, "1 anonymized user isn")
        self.assertNotContains(response, "wb-total-row")
        self.assertNotContains(response, "wb-stats")

        response = self.client.get(
            f"/report/annual-working-time/?year=2015&user={anonymized.pk}"
        )
        self.assertNotContains(response, f"Anonymized user {anonymized.pk}")

        factories.YearFactory.create(
            year=2016, working_time_model=hr.working_time_model
        )
        response = self.client.get("/report/annual-working-time/?year=2016&user=active")
        self.assertNotContains(response, "anonymized")
        self.assertContains(response, "wb-total-row")


class BackfillTest(TestCase):
    @travel("2026-12-03")
    def test_backfill(self):
        """Users inactive already count from their latest login, logged hours
        or costs or end of employment; without any of these they're due"""
        hours = factories.LoggedHoursFactory.create(rendered_on=dt.date(2014, 5, 2))
        user = hours.rendered_by
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2010, 1, 1), date_until=dt.date(2014, 3, 31)
        )
        nothing = factories.UserFactory.create()
        active = factories.UserFactory.create()
        User.objects.filter(pk__in=[user.pk, nothing.pk]).update(is_active=False)

        backfill(apps, None)

        user.refresh_from_db()
        nothing.refresh_from_db()
        active.refresh_from_db()
        self.assertEqual(user.deactivated_on, dt.date(2014, 5, 2))
        self.assertEqual(nothing.deactivated_on, dt.date(2016, 12, 3))
        self.assertIsNone(active.deactivated_on)
