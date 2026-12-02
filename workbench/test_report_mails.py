from django.core import mail
from django.core.management import call_command
from django.test import TestCase

from workbench import factories
from workbench.tools.testing import html_mail


class ReportMailsTest(TestCase):
    def test_report_commands_mail_their_spreadsheet(self):
        """The report commands mail their spreadsheet with an HTML version"""
        hours = factories.LoggedHoursFactory.create()
        factories.EmploymentFactory.create(user=hours.rendered_by)
        for args in [
            ["analyze_deals"],
            ["employment_percentages"],
            ["internal_types", "2026"],
            ["workload"],
            ["squeeze", "--year", "2026"],
        ]:
            with self.subTest(command=args[0]):
                mail.outbox.clear()
                call_command(*args, mailto="report@example.com")
                (message,) = mail.outbox
                self.assertEqual(message.to, ["report@example.com"])
                ((filename, _content, _mimetype),) = message.attachments
                self.assertTrue(filename.endswith(".xlsx"))
                self.assertIn(filename, html_mail(message))
