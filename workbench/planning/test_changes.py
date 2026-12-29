import datetime as dt
from unittest import mock

from django.core import mail
from django.core.mail import EmailMessage
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.middleware import set_user_name
from workbench.accounts.models import User
from workbench.audit.models import LoggedAction
from workbench.planning import updates
from workbench.planning.models import ExternalWork
from workbench.tools.testing import html_mail
from workbench.tools.validation import in_days


class ChangesTest(TestCase):
    def setUp(self):
        deactivate_all()

    def set_current_user(self):
        user = factories.UserFactory.create()
        set_user_name(f"user-{user.pk}-{user.get_short_name()}")
        return user

    def into_last_week(self):
        """The audit trigger stamps created_at from the database clock which
        time_machine doesn't move: changes made during the test (newer than
        the travelled now) are moved into last week, the mail's window"""
        LoggedAction.objects.filter(created_at__gt=timezone.now()).update(
            created_at=updates.start_of_monday() - dt.timedelta(hours=1)
        )

    def test_weekly_hours_with_earlier_changes(self):
        """A weekly digest can include updates from before the weekly field existed."""
        before = LoggedAction(
            row_data={"planned_hours": "5.0"},
            changed_fields={"planned_hours": "6.0"},
        )
        after = LoggedAction(changed_fields={"hours_per_week": "3.0"})
        change = updates.change_obj(
            updates.UPDATE,
            [before, after],
            aux={},
            pretty_changes=updates.pretty_changes_work(
                users={}, milestones={}, offers={}, projects={}
            ),
        )
        self.assertEqual(
            [
                (row["field"], row["pretty_field"], row["old"], row["new"])
                for row in change["changes"]
            ],
            [
                ("planned_hours", "total hours", "5.0", "6.0"),
                ("hours_per_week", "hours per week", "<no value>", "3.0"),
            ],
        )

    def test_deleted_project_changes(self):
        """Deleted projects and work still appears in the view"""

        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(0)])
        pw.project.delete()

        updates.changes(since=timezone.now() - dt.timedelta(days=1))

    @travel("2021-10-18")
    def test_updates(self):
        """Test the planning updates functionality"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (0, 7, 14)])
        original_pw_user = pw.user
        m = factories.MilestoneFactory.create(project=pw.project, date=dt.date.today())

        # The audit trigger stamps created_at from the database clock which
        # time_machine does not freeze, so move the creations out of the window
        # by setting an absolute timestamp. Only the updates below remain.
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )

        pw.user = pw.project.owned_by
        pw.planned_hours = 50
        pw.weeks = [in_days(d) for d in (7, 14, 21)]
        pw.milestone = m
        pw.save()
        m.date = dt.date.today() + dt.timedelta(days=1)
        m.color = "#E03131"
        m.save()

        c = updates.changes(since=timezone.now() - dt.timedelta(days=1))
        self.assertEqual(set(c), {original_pw_user, pw.user})

        [work] = c[original_pw_user][pw.project]["objects"]
        self.assertEqual(work["type"], updates.UPDATE)
        changed = {row["field"]: (row["old"], row["new"]) for row in work["changes"]}
        self.assertEqual(changed["user_id"], (original_pw_user, pw.user))
        self.assertEqual(changed["planned_hours"], ("20.0", "50.0"))
        self.assertEqual(
            changed["weeks"], ("18.10.2021 - 07.11.2021", "25.10.2021 - 14.11.2021")
        )
        self.assertEqual(changed["milestone_id"], ("<no value>", m))

        # The owner is affected by the milestone change as well
        [_work, milestone] = c[pw.user][pw.project]["objects"]
        self.assertEqual(milestone["type"], updates.UPDATE)
        self.assertEqual(milestone["object"], m)
        changed = {
            row["field"]: (row["old"], row["new"]) for row in milestone["changes"]
        }
        self.assertEqual(changed["date"], ("18.10.2021", "19.10.2021"))
        self.assertEqual(changed["color"], ("<no value>", "red"))

        self.into_last_week()
        updates.changes_mails()
        self.assertEqual(len(mail.outbox), 2)
        for message in mail.outbox:
            self.assertIn("Updated: ", message.body)
            self.assertNotIn("Created: ", message.body)
            self.assertIn("Updated:", html_mail(message))

    @travel("2021-10-18")
    def test_changes_back(self):
        """Values changed back to what they were aren't changes, work
        changed back entirely isn't listed, neither is work whose notes only
        changed"""
        self.set_current_user()
        pw = factories.PlannedWorkFactory.create(weeks=[in_days(0)], planned_hours=20)
        other = factories.PlannedWorkFactory.create(
            project=pw.project, weeks=[in_days(0)], planned_hours=10
        )
        notes = factories.PlannedWorkFactory.create(
            project=pw.project, weeks=[in_days(0)]
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )

        pw.planned_hours = 50
        pw.save()
        pw.planned_hours = 20
        pw.weeks = [in_days(7)]
        pw.save()
        other.planned_hours = 15
        other.save()
        other.planned_hours = 10
        other.save()
        notes.notes = "Changed"
        notes.save()

        c = updates.changes(since=timezone.now() - dt.timedelta(days=1))
        [work] = c[pw.user][pw.project]["objects"]
        self.assertEqual([row["field"] for row in work["changes"]], ["weeks"])
        self.assertNotIn(other.user, c)
        self.assertNotIn(notes.user, c)

    @travel("2021-10-18")
    def test_moved_work(self):
        """Work moved to another project is reported there, the owners of both
        projects are told"""
        self.set_current_user()
        pw = factories.PlannedWorkFactory.create(weeks=[in_days(0)])
        old_project = pw.project
        new_project = factories.ProjectFactory.create()
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )

        pw.project = new_project
        pw.save()

        c = updates.changes(since=timezone.now() - dt.timedelta(days=1))
        self.assertEqual(set(c), {pw.user, old_project.owned_by, new_project.owned_by})
        for user in c:
            self.assertEqual(set(c[user]), {new_project})
        [work] = c[new_project.owned_by][new_project]["objects"]
        changed = {row["field"]: (row["old"], row["new"]) for row in work["changes"]}
        self.assertEqual(changed["project_id"], (old_project, new_project))

    @travel("2021-10-18")
    def test_moved_to_suppressed_project(self):
        """Work moved to a project without planning mails is reported on the
        project it has been moved from"""
        self.set_current_user()
        pw = factories.PlannedWorkFactory.create(weeks=[in_days(0)])
        old_project = pw.project
        new_project = factories.ProjectFactory.create(
            suppress_planning_update_mails=True
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )

        pw.project = new_project
        pw.save()

        c = updates.changes(since=timezone.now() - dt.timedelta(days=1))
        self.assertEqual(set(c), {pw.user, old_project.owned_by})
        for user in c:
            self.assertEqual(set(c[user]), {old_project})

    @travel("2021-10-18")
    def test_pretty_offer_provisional_and_gaps(self):
        """Offers and booleans are shown readably, weeks with a gap too"""
        self.set_current_user()
        pw = factories.PlannedWorkFactory.create(
            weeks=[in_days(d) for d in (0, 7, 14)], is_provisional=True
        )
        offer = factories.OfferFactory.create(project=pw.project)
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )

        pw.offer = offer
        pw.is_provisional = False
        pw.weeks = [in_days(0), in_days(14)]
        pw.save()

        c = updates.changes(since=timezone.now() - dt.timedelta(days=1))
        [work] = c[pw.user][pw.project]["objects"]
        changed = {row["field"]: (row["old"], row["new"]) for row in work["changes"]}
        self.assertEqual(changed["offer_id"], ("<no value>", offer))
        self.assertEqual(changed["is_provisional"], ("yes", "no"))
        self.assertEqual(
            changed["weeks"],
            (
                "18.10.2021 - 07.11.2021",
                "18.10.2021 - 24.10.2021, 01.11.2021 - 07.11.2021",
            ),
        )

    @travel("2021-10-18")
    def test_failing_mail(self):
        """A failing mail doesn't keep the others from being sent, also not
        those in other languages"""
        self.set_current_user()
        for language in ["en", "de"]:
            factories.PlannedWorkFactory.create(
                user=factories.UserFactory.create(language=language),
                weeks=[in_days(7)],
            )
        self.into_last_week()
        updates.changes_mails()
        count = len(mail.outbox)
        self.assertGreater(count, 2)

        mail.outbox = []
        send = EmailMessage.send
        failed = []

        def fail_once(message, *args, **kwargs):
            if not failed:
                failed.append(message.to)
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            mock.patch.object(EmailMessage, "send", fail_once),
            self.assertRaises(OSError),
        ):
            updates.changes_mails()
        self.assertEqual(len(mail.outbox), count - 1)

    @travel("2021-10-18")
    def test_deleted_user(self):
        """Work moved away from a user who has been deleted since doesn't
        stop everyone's mails"""
        self.set_current_user()
        deleted = factories.UserFactory.create()
        work = factories.PlannedWorkFactory.create(
            user=deleted, created_by=factories.UserFactory.create(), weeks=[in_days(7)]
        )
        work.user = factories.UserFactory.create()
        work.save()
        deleted.delete()
        self.into_last_week()
        updates.changes_mails()
        self.assertIn([work.user.email], [m.to for m in mail.outbox])

    @travel("2021-10-18")
    def test_own_changes(self):
        """Nobody gets a mail listing only their own changes, but others'
        changes come with their own ones; replies go to the others who made
        the changes"""
        user = self.set_current_user()
        pw = factories.PlannedWorkFactory.create(user=user, weeks=[in_days(7)])
        owner = pw.project.owned_by
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )

        pw.planned_hours = 50
        pw.save()

        self.into_last_week()
        updates.changes_mails()
        self.assertEqual([m.to for m in mail.outbox], [[owner.email]])
        self.assertEqual(mail.outbox[0].reply_to, [user.email])

        mail.outbox = []
        set_user_name(f"user-{owner.pk}-{owner.get_short_name()}")
        factories.MilestoneFactory.create(project=pw.project, date=in_days(7))

        self.into_last_week()
        updates.changes_mails()
        self.assertEqual(len(mail.outbox), 2)
        [own] = [m for m in mail.outbox if m.to == [user.email]]
        self.assertIn("Updated: ", own.body)
        self.assertIn("Created: ", own.body)
        self.assertEqual(own.reply_to, [owner.email])

    @travel("2021-10-18")
    def test_absence_changes(self):
        """Absences of people one shares projects with land in the updates"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        absence = factories.AbsenceFactory.create(
            user=pw.user,
            starts_on=in_days(7),
            ends_on=in_days(11),
            days=5,
            description="Herbstferien",
        )

        c = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))
        # The absent user and the project owner, nobody else
        self.assertEqual(set(c), {pw.user, pw.project.owned_by})

        [change] = c[pw.project.owned_by]
        self.assertEqual(change["type"], updates.CREATE)
        self.assertEqual(
            change["object"],
            f"{pw.user.get_short_name()}: vacation, 25.10.2021 - 29.10.2021 (5.00d) Herbstferien",
        )

        absence.ends_on = in_days(18)
        absence.days = 10
        absence.save()

        c = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))
        [change] = c[pw.project.owned_by]
        self.assertEqual(change["type"], updates.CREATE)  # Created and updated

    @travel("2021-10-18")
    def test_absence_changes_of_people_who_worked_on_the_project(self):
        """Logging hours on a project is enough to be part of the audience"""
        self.set_current_user()

        project = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(project=project)
        hours = factories.LoggedHoursFactory.create(service=service)
        factories.AbsenceFactory.create(
            user=hours.rendered_by, starts_on=in_days(3), ends_on=in_days(10), days=6
        )

        c = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))
        self.assertEqual(set(c), {hours.rendered_by, project.owned_by})

    @travel("2021-10-18")
    def test_uninteresting_absences(self):
        """Past absences and working time corrections are skipped"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        factories.AbsenceFactory.create(
            user=pw.user, starts_on=in_days(-20), ends_on=in_days(-10), days=8
        )
        factories.AbsenceFactory.create(
            user=pw.user,
            starts_on=in_days(7),
            days=1,
            reason=factories.Absence.CORRECTION,
        )

        self.assertEqual(
            updates.absence_changes(since=timezone.now() - dt.timedelta(days=1)), {}
        )

    @travel("2021-10-18")
    def test_former_correction(self):
        """Absences which were working time corrections don't show their
        former reason and days"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        absence = factories.AbsenceFactory.create(
            user=pw.user,
            starts_on=in_days(7),
            days=-3,
            reason=factories.Absence.CORRECTION,
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )
        absence.reason = factories.Absence.VACATION
        absence.days = 1
        absence.save()

        [change] = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))[
            pw.project.owned_by
        ]
        self.assertEqual(change["type"], updates.CREATE)
        self.assertNotIn("changes", change)

    @travel("2021-10-18")
    def test_confirmed_absences(self):
        """Confirming paid leave doesn't change the absence"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        absence = factories.AbsenceFactory.create(
            user=pw.user,
            starts_on=in_days(7),
            ends_on=in_days(11),
            days=5,
            reason=factories.Absence.PAID,
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )
        absence.confirmed_at = timezone.now()
        absence.confirmed_by = self.set_current_user()
        absence.save()

        self.assertEqual(
            updates.absence_changes(since=timezone.now() - dt.timedelta(days=1)), {}
        )

    def test_absence_changed_twice_by_the_same_person(self):
        """People who changed an absence several times are named once"""
        user = self.set_current_user()
        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        absence = factories.AbsenceFactory.create(
            user=pw.user, starts_on=in_days(7), days=1
        )
        absence.ends_on = in_days(8)
        absence.days = 2
        absence.save()

        c = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))
        [change] = c[pw.project.owned_by]
        self.assertEqual(change["by"], [user])

    @travel("2021-10-18")
    def test_absence_changed_into_correction(self):
        """Absences changed into working time corrections are gone for the
        planning, their new values are only visible to the person and HR"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        absence = factories.AbsenceFactory.create(
            user=pw.user, starts_on=in_days(7), ends_on=in_days(11), days=5
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )
        absence.reason = factories.Absence.CORRECTION
        absence.days = -3
        absence.save()

        [change] = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))[
            pw.project.owned_by
        ]
        self.assertEqual(change["type"], updates.DELETE)
        self.assertEqual(
            change["object"],
            f"{pw.user.get_short_name()}: vacation, 25.10.2021 - 29.10.2021 (5.00d)",
        )

        # Also when deleted afterwards
        absence.delete()
        [change] = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))[
            pw.project.owned_by
        ]
        self.assertEqual(change["type"], updates.DELETE)
        self.assertEqual(
            change["object"],
            f"{pw.user.get_short_name()}: vacation, 25.10.2021 - 29.10.2021 (5.00d)",
        )

    @travel("2021-10-18")
    def test_absences_are_not_reported_for_suppressed_projects(self):
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        pw.project.suppress_planning_update_mails = True
        pw.project.save()
        factories.AbsenceFactory.create(
            user=pw.user, starts_on=in_days(7), ends_on=in_days(11), days=5
        )

        self.assertEqual(
            updates.absence_changes(since=timezone.now() - dt.timedelta(days=1)), {}
        )

    @travel("2021-10-18")
    def test_absence_mails(self):
        """Absence changes alone are enough to produce a planning update mail"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        # The audit trigger stamps created_at from the database clock which
        # time_machine does not freeze, so move the planning changes out of the
        # mail's window by setting an absolute timestamp.
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )
        factories.AbsenceFactory.create(
            user=pw.user,
            starts_on=in_days(7),
            ends_on=in_days(11),
            days=5,
            description="Herbstferien",
        )

        since = updates.start_of_monday() - dt.timedelta(days=7)
        self.assertEqual(updates.changes(since=since), {})
        self.assertTrue(updates.absence_changes(since=since))

        self.into_last_week()
        # In the recipient's language
        User.objects.filter(pk=pw.user.pk).update(language="de")
        updates.changes_mails()
        self.assertEqual(len(mail.outbox), 2)
        for message in mail.outbox:
            self.assertIn("Herbstferien", message.body)
            self.assertIn("Herbstferien", html_mail(message))
        [german] = [m for m in mail.outbox if m.to == [pw.user.email]]
        [english] = [m for m in mail.outbox if m.to != [pw.user.email]]
        self.assertIn("Absenzen von Personen", german.body)
        self.assertIn("Planungsupdates vom", german.subject)
        self.assertIn("Absences of people in your projects", english.body)

        # The mail and its links are about the planning
        mail.outbox.clear()
        with override_settings(FEATURES={FEATURES.PLANNING: F.NEVER}):
            updates.changes_mails()
        self.assertEqual(mail.outbox, [])

    @travel("2021-10-18")
    def test_absence_updates_and_deletions(self):
        """Updated and deleted absences are reported with all their details"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        other = factories.PlannedWorkFactory.create(
            project=pw.project, weeks=[in_days(d) for d in (7, 14)]
        )
        absence = factories.AbsenceFactory.create(
            user=pw.user, starts_on=in_days(7), days=1, description="Brückentag"
        )
        deleted = factories.AbsenceFactory.create(
            user=other.user, starts_on=in_days(3), ends_on=in_days(5), days=3
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )

        absence.user = other.user
        absence.ends_on = in_days(9)
        absence.days = 3
        absence.reason = factories.Absence.SICKNESS
        absence.save()
        deleted.delete()

        c = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))
        self.assertEqual(set(c), {pw.user, other.user, pw.project.owned_by})

        removed, updated = sorted(
            c[pw.project.owned_by], key=lambda obj: obj["pretty_type"]
        )

        self.assertEqual(removed["type"], updates.DELETE)
        self.assertEqual(
            removed["object"],
            f"{other.user.get_short_name()}: vacation, 21.10.2021 - 23.10.2021 (3.00d)",
        )

        self.assertEqual(updated["type"], updates.UPDATE)
        changed = {row["field"]: (row["old"], row["new"]) for row in updated["changes"]}
        self.assertEqual(changed["user_id"], (pw.user, other.user))
        self.assertEqual(changed["ends_on"], ("<no value>", "27.10.2021"))
        # Everyone may know that someone is sick
        self.assertEqual(changed["reason"], ("vacation", "sickness"))
        self.assertEqual(changed["days"], ("1.00", "3.00"))
        # Derived from the reason, not worth reporting
        self.assertNotIn("is_vacation", changed)

    @travel("2021-10-18")
    def test_absence_no_longer_sickness_hides_description(self):
        """The description of an absence which was a sickness absence may be
        health data, also when the reason has been changed since"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        absence = factories.AbsenceFactory.create(
            user=pw.user,
            starts_on=in_days(7),
            days=1,
            reason=factories.Absence.SICKNESS,
            description="Operation",
        )
        deleted = factories.AbsenceFactory.create(
            user=pw.user,
            starts_on=in_days(8),
            days=1,
            reason=factories.Absence.SICKNESS,
            description="Arzttermin",
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )

        absence.reason = factories.Absence.VACATION
        absence.save()
        deleted.reason = factories.Absence.VACATION
        deleted.save()
        deleted.delete()

        c = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))
        objects = [change["object"] for change in c[pw.project.owned_by]]
        self.assertEqual(len(objects), 2)
        for obj in objects:
            self.assertIn("vacation", obj)
            self.assertNotIn("Operation", obj)
            self.assertNotIn("Arzttermin", obj)

    @travel("2021-10-18")
    def test_absences_of_project_owners(self):
        """Owners are part of their projects' audience in both directions"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (7, 14)])
        factories.AbsenceFactory.create(
            user=pw.project.owned_by, starts_on=in_days(7), ends_on=in_days(11), days=5
        )

        c = updates.absence_changes(since=timezone.now() - dt.timedelta(days=1))
        self.assertEqual(set(c), {pw.user, pw.project.owned_by})

    @travel("2021-10-18")
    def test_absences_of_owners_of_dormant_projects(self):
        """Owning a project nobody works on doesn't put anyone in the audience"""
        self.set_current_user()

        project = factories.ProjectFactory.create()
        factories.AbsenceFactory.create(
            user=project.owned_by, starts_on=in_days(7), ends_on=in_days(11), days=5
        )

        self.assertEqual(
            updates.absence_changes(since=timezone.now() - dt.timedelta(days=1)), {}
        )

    @travel("2021-10-18")
    def test_deleted_milestone(self):
        """Deleted milestones are reported with a readable date"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (0, 7)])
        m = factories.MilestoneFactory.create(
            project=pw.project, date=in_days(14), title="Launch"
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )
        m.delete()

        c = updates.changes(since=timezone.now() - dt.timedelta(days=1))
        [milestone] = c[pw.user][pw.project]["objects"]
        self.assertEqual(milestone["type"], updates.DELETE)
        self.assertEqual(milestone["object"], "Launch (01.11.2021)")

    @travel("2021-10-18")
    def test_work_of_deleted_milestones_and_offers(self):
        """Work names the milestone and the offer deleted since, not their IDs"""
        self.set_current_user()
        project = factories.ProjectFactory.create()
        pw = factories.PlannedWorkFactory.create(
            project=project,
            weeks=[in_days(0)],
            milestone=factories.MilestoneFactory.create(
                project=project, date=in_days(14), title="Launch"
            ),
            offer=factories.OfferFactory.create(project=project, title="Website"),
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )
        milestone, offer = pw.milestone, pw.offer
        pw.offer = None
        pw.save()
        milestone.delete()
        offer.delete()

        c = updates.changes(since=timezone.now() - dt.timedelta(days=1))
        [work] = [obj for obj in c[pw.user][project]["objects"] if "changes" in obj]
        self.assertEqual(
            {(row["field"], str(row["old"]), row["new"]) for row in work["changes"]},
            {
                ("milestone_id", "Launch (01.11.2021)", "<no value>"),
                ("offer_id", "Website", "<no value>"),
            },
        )

    def test_deleted_after_the_period(self):
        """What has been deleted between the end of the week and the mail is
        described as it was"""
        self.set_current_user()
        pw = factories.PlannedWorkFactory.create(title="Design", weeks=[in_days(0)])
        until = timezone.now() + dt.timedelta(hours=1)
        project, user = pw.project, pw.user
        pw.delete()
        LoggedAction.objects.filter(action="D").update(
            created_at=until + dt.timedelta(minutes=30)
        )

        c = updates.changes(since=until - dt.timedelta(days=1), until=until)
        [work] = c[user][project]["objects"]
        self.assertEqual(work["type"], updates.CREATE)
        self.assertRegex(work["object"], r"^Design \(.*\) \(deleted since\)$")

    @travel("2021-10-18")
    def test_external_work(self):
        """Changes of external work (e.g. a customer's delivery moved) are
        mailed like milestones to everyone planned on the project"""
        self.set_current_user()

        pw = factories.PlannedWorkFactory.create(weeks=[in_days(d) for d in (0, 7)])
        agency = factories.OrganizationFactory.create(name="Beispiel AG")
        moved = ExternalWork.objects.create(
            project=pw.project,
            provided_by=agency,
            created_by=pw.project.owned_by,
            title="Photos",
            weeks=[in_days(7)],
        )
        deleted = ExternalWork.objects.create(
            project=pw.project,
            provided_by=agency,
            created_by=pw.project.owned_by,
            title="Texts",
            weeks=[in_days(14)],
        )
        LoggedAction.objects.all().update(
            created_at=timezone.now() - dt.timedelta(days=14)
        )
        moved.weeks = [in_days(14)]
        moved.save()
        deleted.delete()

        c = updates.changes(since=timezone.now() - dt.timedelta(days=1))
        self.assertEqual(set(c), {pw.user, pw.project.owned_by})
        objects = c[pw.user][pw.project]["objects"]
        self.assertEqual(
            [(obj["type"], str(obj["object"])) for obj in objects],
            [
                (updates.UPDATE, "Photos (Beispiel AG)"),
                (updates.DELETE, "Texts (Beispiel AG, 01.11.2021 - 07.11.2021)"),
            ],
        )
        self.assertEqual(
            [(row["field"], row["old"], row["new"]) for row in objects[0]["changes"]],
            [("weeks", "25.10.2021 - 31.10.2021", "01.11.2021 - 07.11.2021")],
        )

    def test_changes_without_user(self):
        """Changes without a user (migrations, the shell) don't break the
        mail, they aren't attributed to anyone"""
        self.set_current_user()
        with travel("2026-11-24 10:00"):
            factories.PlannedWorkFactory.create(weeks=[dt.date(2026, 12, 7)])
            set_user_name("Migrations")
            factories.PlannedWorkFactory.create(weeks=[dt.date(2026, 12, 7)])
        LoggedAction.objects.update(
            created_at=timezone.make_aware(dt.datetime(2026, 11, 24, 10))
        )
        with travel("2026-11-30 03:00"):
            updates.changes_mails()
        self.assertTrue(mail.outbox)

    def test_changes_mail_week(self):
        """The mail lists the changes of last week, those made on Monday
        before the mail come next Monday"""
        self.set_current_user()
        factories.PlannedWorkFactory.create(weeks=[dt.date(2026, 12, 7)])
        LoggedAction.objects.update(
            created_at=timezone.make_aware(dt.datetime(2026, 11, 30, 0, 30))
        )
        with travel("2026-11-30 03:00"):
            updates.changes_mails()
        self.assertEqual(len(mail.outbox), 0)
        with travel("2026-12-07 03:00"):
            updates.changes_mails()
        self.assertEqual(len(mail.outbox), 2)
