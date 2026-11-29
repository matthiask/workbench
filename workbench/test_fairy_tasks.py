import datetime as dt
from unittest import mock

from django.core import mail
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.test.utils import override_settings
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.tasks import (
    nobody_with_bookkeeping_notice,
    work_anniversaries_notice,
)
from workbench.invoices.models import Invoice


class FairyTasksTest(TestCase):
    def test_failing_task(self):
        """A failing task doesn't keep the others from running, the command
        fails at the end"""

        def changes_mails():
            raise RuntimeError("SMTP")

        later = mock.Mock(__name__="send_notes_digest")
        path = "workbench.management.commands.fairy_tasks"
        with (
            mock.patch(f"{path}.TASKS", [changes_mails, later]),
            self.assertLogs(path, level="ERROR") as logs,
            self.assertRaises(CommandError),
        ):
            call_command("fairy_tasks")
        later.assert_called_once()
        self.assertIn("changes_mails", logs.output[0])

    def test_all_tasks(self):
        """The tasks run without data"""
        call_command("fairy_tasks")

    @override_settings(
        FEATURES={
            FEATURES.BOOKKEEPING: F.USER,
            FEATURES.PERSONNEL_ADMINISTRATION: F.USER,
        }
    )
    def test_work_anniversaries(self):
        """Upcoming work anniversaries go to personnel administration"""
        hr = factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        factories.UserFactory.create(date_of_employment=dt.date(2016, 12, 15))
        with travel("2026-12-01 03:00"):
            work_anniversaries_notice()
        self.assertEqual([m.to for m in mail.outbox], [[hr.email]])

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_nobody_with_bookkeeping_notice(self):
        """Admins are told on Mondays that nobody has bookkeeping while
        people who left still own open projects, unpaid invoices or running
        recurring invoices, in their language"""
        admin = factories.UserFactory.create(is_admin=True, language="de")
        factories.UserFactory.create(is_admin=True, is_active=False)
        factories.UserFactory.create()
        inactive = factories.UserFactory.create(is_active=False)

        with travel("2026-11-30 03:00"):  # Monday
            nobody_with_bookkeeping_notice()
            self.assertEqual(len(mail.outbox), 0)  # Nothing which needs it

            project = factories.ProjectFactory.create(
                owned_by=inactive, closed_on=dt.date(2026, 11, 1)
            )
            invoice = factories.InvoiceFactory.create(
                owned_by=inactive,
                project=project,
                customer=project.customer,
                status=Invoice.PAID,
            )
            nobody_with_bookkeeping_notice()
            self.assertEqual(len(mail.outbox), 0)  # Closed and paid

            invoice.status = Invoice.SENT
            invoice.save()
            nobody_with_bookkeeping_notice()
            self.assertEqual([m.to for m in mail.outbox], [[admin.email]])
            self.assertIn("Buchhaltung", mail.outbox[0].subject)

        with travel("2026-12-01 03:00"):  # Tuesday
            nobody_with_bookkeeping_notice()
            self.assertEqual(len(mail.outbox), 1)

        factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        with travel("2026-12-07 03:00"):
            nobody_with_bookkeeping_notice()
            self.assertEqual(len(mail.outbox), 1)

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_nobody_with_bookkeeping_notice_projects_and_recurring(self):
        """Open projects and running recurring invoices of people who left
        need someone with bookkeeping too"""
        factories.UserFactory.create(is_admin=True)
        inactive = factories.UserFactory.create(is_active=False)
        with travel("2026-11-30 03:00"):
            project = factories.ProjectFactory.create(owned_by=inactive)
            nobody_with_bookkeeping_notice()
            self.assertEqual(len(mail.outbox), 1)

        with travel("2026-12-07 03:00"):
            project.closed_on = dt.date(2026, 12, 1)
            project.save()
            ri = factories.RecurringInvoiceFactory.create(owned_by=inactive)
            nobody_with_bookkeeping_notice()
            self.assertEqual(len(mail.outbox), 2)

            ri.ends_on = dt.date(2026, 12, 1)
            ri.save()
            nobody_with_bookkeeping_notice()
            self.assertEqual(len(mail.outbox), 2)
