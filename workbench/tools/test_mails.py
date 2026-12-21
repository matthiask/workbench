from django.test import SimpleTestCase

from workbench.tools.mails import render_mail


class MailsTest(SimpleTestCase):
    def test_each_recipient_once(self):
        """Mails reach everyone once: addresses in To aren't repeated in Cc
        or Bcc (case-insensitively), e.g. a manager owning overdue invoices in
        the autodunning mail or the owner of recurring invoices in
        RECURRING_INVOICES_CC"""
        mail = render_mail(
            "mails/attachment",
            {"title": "Test", "text": "", "filename": "test.txt"},
            to=["a@example.com", "A@example.com"],
            cc=["a@example.com", "b@example.com", "B@example.com"],
            bcc=["b@example.com", "c@example.com"],
        )
        self.assertEqual(mail.to, ["a@example.com"])
        self.assertEqual(mail.cc, ["b@example.com"])
        self.assertEqual(mail.bcc, ["c@example.com"])
        self.assertEqual(
            mail.recipients(), ["a@example.com", "b@example.com", "c@example.com"]
        )
