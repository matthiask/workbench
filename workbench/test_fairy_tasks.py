import datetime as dt
import io
from unittest import mock

from django.core import mail
from django.core.management import CommandError, call_command
from django.db import OperationalError, connection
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

    def test_lost_connection(self):
        """The tasks after one which lost the database connection run with a
        new one, holding the lock and the name for the audit log again"""

        def changes_mails():
            raise OperationalError("server closed the connection unexpectedly")

        held = []

        def send_notes_digest():
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype='advisory'"
                    " AND pid=pg_backend_pid()"
                )
                held.append(cursor.fetchone()[0])

        def close():
            # What closing the session does
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock_all()")

        with (
            mock.patch(f"{PATH}.TASKS", [changes_mails, send_notes_digest]),
            mock.patch.object(connection, "is_usable", return_value=False),
            mock.patch.object(connection, "close", side_effect=close) as closed,
            mock.patch(f"{PATH}.set_user_name") as set_user_name,
            self.assertLogs(PATH, level="ERROR"),
            self.assertRaisesMessage(CommandError, "changes_mails"),
        ):
            call_command("fairy_tasks")
        closed.assert_called_once()
        self.assertEqual(held, [1])
        self.assertEqual(set_user_name.call_count, 2)

    def test_lost_connection_still_locked(self):
        """The server may hold the lock of the lost session for a while, the
        tasks run nevertheless"""

        def changes_mails():
            raise OperationalError("server closed the connection unexpectedly")

        later = mock.Mock(__name__="send_notes_digest")
        with (
            mock.patch(f"{PATH}.TASKS", [changes_mails, later]),
            mock.patch(f"{PATH}.Command.lock", side_effect=[True, False]),
            mock.patch.object(connection, "is_usable", return_value=False),
            mock.patch.object(connection, "close"),
            self.assertLogs(PATH, level="WARNING"),
            self.assertRaisesMessage(CommandError, "changes_mails"),
        ):
            call_command("fairy_tasks")
        later.assert_called_once()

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
        """Upcoming work anniversaries go to personnel administration, each
        once, two to three months ahead"""
        hr = factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        factories.UserFactory.create(date_of_employment=dt.date(2016, 12, 15))
        factories.UserFactory.create(date_of_employment=dt.date(2017, 3, 1))
        # Four years only
        factories.UserFactory.create(date_of_employment=dt.date(2023, 1, 15))
        mentioned = {}
        for month in [
            (2026, 8),
            (2026, 9),
            (2026, 10),
            (2026, 11),
            (2026, 12),
            (2027, 1),
        ]:
            with travel(f"{month[0]}-{month[1]:02d}-01 03:00"):
                work_anniversaries_notice()
            mentioned[month] = [
                date
                for date in ["15.12.2016", "01.03.2017", "15.01.2023"]
                if mail.outbox and date in html_mail(mail.outbox[-1])
            ]
            mail.outbox.clear()
        self.assertEqual(
            mentioned,
            {
                (2026, 8): [],
                (2026, 9): [],
                (2026, 10): ["15.12.2016"],
                (2026, 11): [],
                (2026, 12): ["01.03.2017"],
                (2027, 1): [],
            },
        )

        with travel("2026-10-01 03:00"):
            work_anniversaries_notice()
        self.assertEqual([m.to for m in mail.outbox], [[hr.email]])
        self.assertIn(": 10 ", mail.outbox[0].body)
