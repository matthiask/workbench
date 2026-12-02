import datetime as dt
import io
from unittest import mock

from django.core import mail
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import override_settings
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.tasks import work_anniversaries_notice
from workbench.management.commands.fairy_tasks import FAIRY_TASKS_LOCK
from workbench.tools.testing import html_mail


PATH = "workbench.management.commands.fairy_tasks"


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

    def test_concurrent_runs(self):
        """Fairy tasks don't run while they're already running, e.g. started
        twice by cron, the second run stops without failing"""
        task = mock.Mock(__name__="send_notes_digest")
        other = connection.get_new_connection(connection.get_connection_params())
        try:
            # What a running fairy tasks command holds
            other.execute("SELECT pg_advisory_lock(%s)", [FAIRY_TASKS_LOCK])
            stderr = io.StringIO()
            with mock.patch(f"{PATH}.TASKS", [task]):
                call_command("fairy_tasks", stderr=stderr)
            task.assert_not_called()
            self.assertIn("already running", stderr.getvalue())
            other.execute("SELECT pg_advisory_unlock(%s)", [FAIRY_TASKS_LOCK])
        finally:
            other.close()

        with mock.patch(f"{PATH}.TASKS", [task]):
            call_command("fairy_tasks")
        task.assert_called_once()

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
        self.assertIn("15.12.2016", html_mail(mail.outbox[0]))
