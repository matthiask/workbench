import datetime as dt
import importlib
from decimal import Decimal
from unittest.mock import PropertyMock, patch

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.utils.translation import override
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.forms import TeamForm, TeamSearchForm
from workbench.accounts.models import UnknownFeature, User
from workbench.accounts.reporting import (
    average_employment_duration,
    birthdays,
    work_anniversaries,
)
from workbench.projects.models import Project
from workbench.tools.testing import messages


class AccountsTest(TestCase):
    def test_user(self):
        """User's methods and atttributes work as expected"""
        with self.assertRaises(ValueError):
            User.objects.create_user("", "")

        user = User.objects.create_user("test@example.com", "")
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.has_perm("stuff"))
        self.assertTrue(user.has_module_perms("stuff"))
        self.assertFalse(user.is_staff)

    def test_admin(self):
        """Admin user's methods and atttributes work as expected"""
        user = User.objects.create_superuser("test@example.com", "")
        self.assertFalse(user.has_usable_password())
        self.assertTrue(user.has_perm("stuff"))
        self.assertTrue(user.has_module_perms("stuff"))
        self.assertTrue(user.is_staff)

        self.client.force_login(user)

        # Creating an user through the admin interface is possible
        wtm = factories.WorkingTimeModelFactory.create()
        data = {
            "email": "test@example.org",
            "is_active": "on",
            "language": "en",
            "working_time_model": wtm.id,
            "planning_hours_per_day": 6,
            "employments-TOTAL_FORMS": 0,
            "employments-INITIAL_FORMS": 0,
            "employments-MAX_NUM_FORMS": 1000,
            "vacation_days_overrides-TOTAL_FORMS": 0,
            "vacation_days_overrides-INITIAL_FORMS": 0,
            "vacation_days_overrides-MAX_NUM_FORMS": 1000,
            "internaltypeuser_set-TOTAL_FORMS": 0,
            "internaltypeuser_set-INITIAL_FORMS": 0,
            "internaltypeuser_set-MAX_NUM_FORMS": 1000,
            "_features": ["LATE_LOGGING"],
        }
        # Users need both names, the initials identify them in the API, the
        # planning import and wb
        response = self.client.post("/admin/accounts/user/add/", data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            sorted(response.context["adminform"].form.errors),
            ["_full_name", "_short_name"],
        )
        response = self.client.post(
            "/admin/accounts/user/add/",
            data | {"_short_name": "te", "_full_name": "Hans Muster"},
        )
        self.assertEqual(response.status_code, 302)

        user = User.objects.latest("pk")
        self.assertEqual(user._features, ["LATE_LOGGING"])

    def test_fill_names_migration(self):
        """Users without names get the names shown before, short names from
        their email address (unique ignoring case); anonymized users stay"""
        fill_names = importlib.import_module(
            "workbench.accounts.migrations.0035_fill_names"
        ).fill_names
        factories.UserFactory.create(_short_name="HANS")
        nameless = factories.UserFactory.create(
            email="hans@example.com", _short_name="", _full_name=""
        )
        short_only = factories.UserFactory.create(
            email="ab@example.com", _short_name="ab", _full_name=""
        )
        anonymized = factories.UserFactory.create(
            _short_name="",
            _full_name="",
            is_active=False,
            anonymized_on=dt.date.today(),
        )

        fill_names(apps, None)
        for user in [nameless, short_only, anonymized]:
            user.refresh_from_db()
        self.assertEqual(
            (nameless._short_name, nameless._full_name), ("hans2", "hans@example.com")
        )
        self.assertEqual((short_only._short_name, short_only._full_name), ("ab", "ab"))
        self.assertEqual((anonymized._short_name, anonymized._full_name), ("", ""))

    @override("de")
    def test_choices(self):
        """User.objects.choices() does what it should"""
        u1 = factories.UserFactory.create(_full_name="M A", is_active=True)
        u2 = factories.UserFactory.create(_full_name="M I", is_active=False)

        self.assertEqual(
            list(User.objects.choices(collapse_inactive=False)),
            [
                ("", "Alle Mitarbeiter:innen"),
                ("Aktiv", [(u1.pk, "M A")]),
                ("Inaktiv", [(u2.pk, "M I")]),
            ],
        )

        self.assertEqual(
            list(User.objects.choices(collapse_inactive=True)),
            [
                ("", "Alle Mitarbeiter:innen"),
                (0, "Inaktive Mitarbeiter:innen"),
                ("Aktiv", [(u1.pk, "M A")]),
            ],
        )

    def test_ordering(self):
        """Ordering of users while falling back to different attributes"""
        self.assertTrue(User(_short_name="a") < User(_full_name="b"))

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.NEVER})
    def test_feature_required(self):
        """The feature_required decorator redirects users and adds a message"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get(reverse("credit_control_creditentry_upload"))
        self.assertRedirects(response, "/")
        self.assertEqual(
            messages(response),
            ["You do not have access to the required feature 'Bookkeeping'."],
        )

    @override_settings(
        FEATURES={"yes": F.ALWAYS, "no": F.NEVER, "maybe": F.USER, "invalid": 42}
    )
    def test_user_features(self):
        """Features may either be enabled for all, for some or for no users"""
        user = User(email="test@example.org", _features=[])
        self.assertTrue(user.features["yes"])
        self.assertFalse(user.features["no"])
        self.assertFalse(user.features["maybe"])
        with self.assertRaises(UnknownFeature):
            user.features["missing"]

        user = User(email="test@example.com", _features=["maybe"])
        self.assertTrue(user.features["yes"])
        self.assertFalse(user.features["no"])
        self.assertTrue(user.features["maybe"])
        with self.assertRaises(UnknownFeature):
            user.features["missing"]

        with self.assertRaises(ValueError):
            user.features["invalid"]

    def test_user_views(self):
        """The user views do not crash"""
        hours = factories.LoggedHoursFactory.create()
        hours = factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(
                project=factories.ProjectFactory.create(type=Project.INTERNAL)
            ),
            rendered_by=hours.rendered_by,
        )
        self.client.force_login(hours.rendered_by)
        user = hours.rendered_by

        response = self.client.get("/users/")
        self.assertContains(response, user.get_full_name())

        response = self.client.get(f"/users/{user.id}/")
        self.assertContains(response, user.email)

    def test_work_anniversaries(self):
        """The work anniversaries report doesn't crash"""
        user = factories.UserFactory.create()
        user.employments.create(
            percentage=100, vacation_weeks=5, date_from=dt.date(2018, 1, 1)
        )

        self.client.force_login(user)
        response = self.client.get("/report/work-anniversaries/")
        self.assertContains(response, user.get_full_name())

    @travel("2026-11-01")
    def test_birthdays_and_anniversaries_window(self):
        """Dates of the last 60 days are shown, otherwise the next ones"""

        def user(*, born=None, employed=None, without_year=False):
            person = factories.PersonFactory.create(
                date_of_birth=born, year_of_birth_unknown=without_year
            )
            return factories.UserFactory.create(
                person=person, date_of_employment=employed
            )

        recent = user(born=dt.date(1990, 10, 15), employed=dt.date(2018, 10, 20))
        older = user(born=dt.date(1990, 8, 1), employed=dt.date(2026, 9, 1))
        leap = user(born=dt.date(1992, 2, 29), employed=dt.date(2026, 12, 1))
        unknown = user(born=dt.date(2026, 11, 20), without_year=True)

        rows = {row["user"]: row for row in birthdays()["users_with_birthdays"]}
        self.assertEqual(
            (rows[recent]["on"], rows[recent]["age"], rows[recent]["already"]),
            (dt.date(2026, 10, 15), 36, True),
        )
        self.assertEqual(
            (rows[older]["on"], rows[older]["age"], rows[older]["already"]),
            (dt.date(2027, 8, 1), 37, False),
        )
        self.assertEqual(
            (rows[leap]["on"], rows[leap]["age"]), (dt.date(2027, 2, 28), 35)
        )
        self.assertEqual(
            (rows[unknown]["on"], rows[unknown]["age"]), (dt.date(2026, 11, 20), None)
        )
        self.assertEqual(list(rows), [recent, unknown, leap, older])

        rows = {row["user"]: row for row in work_anniversaries()}
        self.assertEqual(
            (rows[recent]["this_year"], rows[recent]["anniversary"]),
            (dt.date(2026, 10, 20), 8),
        )
        self.assertTrue(rows[recent]["already"])
        # The first day of work is shown until the first anniversary
        self.assertEqual(
            (rows[leap]["this_year"], rows[leap]["anniversary"]),
            (dt.date(2026, 12, 1), 0),
        )
        self.assertEqual(
            (rows[older]["this_year"], rows[older]["anniversary"]),
            (dt.date(2027, 9, 1), 1),
        )

    def test_team_crud(self):
        """CRUD of teams"""

        rf = RequestFactory()
        req = rf.get("/")

        form = TeamSearchForm(request=req)
        stuff = object()
        self.assertEqual(form.filter(stuff), stuff)

        user = factories.UserFactory.create()
        inactive = factories.UserFactory.create(is_active=False)

        form = TeamForm({"name": "A Team", "members": [user.id]}, request=req)
        self.assertEqual(set(form.fields["members"].queryset), {user})

        team = form.save()
        self.assertEqual(set(team.members.all()), {user})

        team.members.add(inactive)
        form = TeamForm(instance=team, request=req)
        self.assertEqual(set(form.fields["members"].queryset), {user})

    def test_team_names_unique(self):
        """The APIs find teams by their name (case-insensitive)"""
        req = RequestFactory().get("/")
        user = factories.UserFactory.create()
        team = factories.TeamFactory.create(name="Design")

        form = TeamForm({"name": "design", "members": [user.id]}, request=req)
        self.assertEqual(
            form.errors, {"name": ["A team with this name exists already."]}
        )
        form = TeamForm(
            {"name": "DESIGN", "members": [user.id]}, instance=team, request=req
        )
        self.assertTrue(form.is_valid(), form.errors)

    @override_settings(
        FEATURES={
            FEATURES.BOOKKEEPING: F.ALWAYS,
            FEATURES.BREAKS_NAG: F.NEVER,
            FEATURES.CAMPAIGNS: F.USER,
        }
    )
    def test_feature_admin(self):
        """Feature checkboxes in the user admin form are shown correctly"""
        user = factories.UserFactory.create(is_admin=True)
        self.client.force_login(user)

        response = self.client.get(f"/admin/accounts/user/{user.pk}/change/")
        # Features enabled for everyone or not available are only listed
        self.assertNotContains(response, 'value="BOOKKEEPING"')
        self.assertNotContains(response, 'value="BREAKS_NAG"')
        self.assertContains(response, "Enabled for everyone")
        self.assertContains(response, "Not available")
        self.assertContains(
            response,
            '<input type="checkbox" name="_features" value="CAMPAIGNS">',
            html=True,
        )

        user._features.append(FEATURES.CAMPAIGNS)
        user.save()

        response = self.client.get(f"/admin/accounts/user/{user.pk}/change/")
        self.assertContains(
            response,
            '<input type="checkbox" name="_features" value="CAMPAIGNS" checked>',
            html=True,
        )

    def test_coffee_feature(self):
        """Coffee feature activation and deactivation"""
        user = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        self.client.force_login(user)
        self.assertEqual(user._features, [FEATURES.BOOKKEEPING])

        response = self.client.post(
            "/accounts/update/",
            {
                "_full_name": "Full Name",
                "_short_name": "FN",
                "language": "de",
                "planning_hours_per_day": 6,
                "feature_coffee": "on",
            },
        )
        self.assertRedirects(response, "/")

        user.refresh_from_db()
        self.assertEqual(user._features, [FEATURES.BOOKKEEPING, FEATURES.COFFEE])

        response = self.client.post(
            "/accounts/update/",
            {
                "_full_name": "Full Name",
                "_short_name": "FN",
                "language": "de",
                "planning_hours_per_day": 6,
                "feature_coffee": "",
            },
        )
        self.assertRedirects(response, "/")

        user.refresh_from_db()
        self.assertEqual(user._features, [FEATURES.BOOKKEEPING])


class EmploymentDurationTest(TestCase):
    @travel("2030-06-01 12:00")
    def test_today_is_the_applications(self):
        """Today is the application's day, not the database's"""
        factories.EmploymentFactory.create(
            user=factories.UserFactory.create(),
            date_from=dt.date(2029, 6, 1),
        )
        stats = average_employment_duration()
        self.assertAlmostEqual(stats["current_users"], Decimal(365 / 365.24), 3)
        self.assertAlmostEqual(stats["all_users"], Decimal(365 / 365.24), 3)

    @travel("2030-06-01 12:00")
    def test_ended_employments(self):
        """The last day of an employment counts too"""
        user = factories.UserFactory.create()
        for date_from, date_until in [
            (dt.date(2029, 1, 1), dt.date(2029, 6, 30)),
            (dt.date(2029, 7, 1), dt.date(2029, 12, 31)),
        ]:
            factories.EmploymentFactory.create(
                user=user, date_from=date_from, date_until=date_until
            )
        stats = average_employment_duration()
        self.assertAlmostEqual(stats["current_users"], Decimal(365 / 365.24), 3)
        self.assertAlmostEqual(stats["all_users"], Decimal(365 / 365.24), 3)

    def test_average_employment_duration(self):
        """Only the past part of employments counts, future employments
        don't count at all"""
        today = dt.date.today()
        factories.EmploymentFactory.create(
            user=factories.UserFactory.create(),
            date_from=today - dt.timedelta(days=365),
            date_until=today + dt.timedelta(days=365),
        )
        factories.EmploymentFactory.create(
            user=factories.UserFactory.create(),
            date_from=today + dt.timedelta(days=30),
        )
        stats = average_employment_duration()
        self.assertAlmostEqual(stats["current_users"], Decimal(365 / 365.24), 3)
        self.assertAlmostEqual(stats["all_users"], Decimal(365 / 365.24), 3)


class HoursSinceLatestTest(TestCase):
    def _make_user(self, latest_created_at):
        user = factories.UserFactory.create()
        with patch.object(
            type(user),
            "latest_created_at",
            new_callable=PropertyMock,
            return_value=latest_created_at,
        ):
            return user.hours_since_latest

    def test_future_timestamp_returns_zero(self):
        from django.utils import timezone

        future = timezone.now() + dt.timedelta(hours=2)
        self.assertEqual(self._make_user(future), Decimal("0.0"))

    def test_no_timestamp_returns_zero(self):
        self.assertEqual(self._make_user(None), Decimal("0.0"))

    def test_past_timestamp_returns_positive(self):
        from django.utils import timezone

        past = timezone.now() - dt.timedelta(hours=3)
        self.assertGreater(self._make_user(past), Decimal("0.0"))

    @travel("2026-12-08 10:00 +0100", tick=False)
    def test_entries_of_later_days_dont_count(self):
        """Breaks and timestamps logged for later days (e.g. tomorrow's
        lunch) don't make the time since the latest entry zero, those later
        today do (e.g. a stop set a few minutes ahead)"""
        from django.utils import timezone

        from workbench.timer.models import Timestamp

        user = factories.UserFactory.create()
        now = timezone.now()
        user.timestamp_set.create(
            type=Timestamp.STOP, created_at=now - dt.timedelta(hours=2)
        )
        factories.BreakFactory.create(
            user=user,
            starts_at=now + dt.timedelta(days=1),
            ends_at=now + dt.timedelta(days=1, hours=1),
        )
        user.timestamp_set.create(
            type=Timestamp.STOP, created_at=now + dt.timedelta(days=1)
        )
        self.assertEqual(user.hours_since_latest, Decimal("2.0"))

        user.timestamp_set.create(
            type=Timestamp.STOP, created_at=now + dt.timedelta(minutes=5)
        )
        user = type(user).objects.get(pk=user.pk)
        self.assertEqual(user.hours_since_latest, Decimal("0.0"))


class ShortNameTest(TestCase):
    def test_unique_short_names(self):
        """Short names are unique, blank short names are allowed"""
        user = factories.UserFactory.create(_short_name="ab")
        factories.UserFactory.create(_short_name="")
        factories.UserFactory.create(_short_name="")

        other = factories.UserFactory.create()
        other._short_name = "ab"
        with self.assertRaises(ValidationError):
            other.validate_constraints()
        other._short_name = "AB"
        with self.assertRaises(ValidationError):
            other.validate_constraints()

        user.validate_constraints()

    def test_rename_case_insensitive_duplicates(self):
        """Short names which only differ in case are renamed too"""
        migration = importlib.import_module(
            "workbench.accounts.migrations.0029_unique_short_name_case_insensitive"
        )
        with connection.cursor() as cursor:
            cursor.execute("DROP INDEX accounts_user_unique_short_name_ci")
        active = factories.UserFactory.create(_short_name="ab")
        inactive = factories.UserFactory.create(_short_name="AB", is_active=False)

        migration.rename_duplicate_short_names(apps, None)

        inactive.refresh_from_db()
        active.refresh_from_db()
        self.assertEqual(active._short_name, "ab")
        self.assertEqual(inactive._short_name, "AB-2")

    def test_rename_duplicate_short_names(self):
        """Duplicates are renamed, inactive users first"""
        migration = importlib.import_module(
            "workbench.accounts.migrations.0028_unique_short_name"
        )
        with connection.cursor() as cursor:
            cursor.execute("DROP INDEX accounts_user_unique_short_name_ci")
        inactive = factories.UserFactory.create(_short_name="ab", is_active=False)
        active = factories.UserFactory.create(_short_name="ab")
        newer = factories.UserFactory.create(_short_name="ab")
        taken = factories.UserFactory.create(_short_name="ab-2")

        migration.rename_duplicate_short_names(apps, None)

        names = dict(
            User.objects.filter(
                pk__in=[inactive.pk, active.pk, newer.pk, taken.pk]
            ).values_list("pk", "_short_name")
        )
        self.assertEqual(names[active.pk], "ab")
        self.assertEqual(names[newer.pk], "ab-3")
        self.assertEqual(names[inactive.pk], "ab-4")
        self.assertEqual(names[taken.pk], "ab-2")
