from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase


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
