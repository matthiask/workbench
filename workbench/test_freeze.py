import datetime as dt

from django.core.management import CommandError, call_command
from django.test import TestCase
from time_machine import travel

from workbench.reporting.models import FreezeDate


class FreezeTest(TestCase):
    def test_last_month_not_too_early(self):
        """--last-month refuses to freeze the last month before the 9th, e.g.
        when a changed cronjob schedule runs a missed job right away"""
        with travel("2026-12-04 15:20"), self.assertRaises(CommandError):
            call_command("freeze", last_month=True)
        self.assertEqual(FreezeDate.objects.up_to(), dt.date.min)

        with travel("2026-12-09 04:50"):
            call_command("freeze", last_month=True)
        self.assertEqual(FreezeDate.objects.up_to(), dt.date(2026, 11, 30))

    def test_day(self):
        """An explicit --day may be frozen anytime"""
        with travel("2026-12-04 15:20"):
            call_command("freeze", day="2026-11-30")
        self.assertEqual(FreezeDate.objects.up_to(), dt.date(2026, 11, 30))

    def test_invalid_arguments(self):
        """Missing or invalid days are refused with a message"""
        for kwargs in [{}, {"day": "2026-02-30"}, {"day": "yesterday"}]:
            with self.subTest(kwargs=kwargs), self.assertRaises(CommandError):
                call_command("freeze", **kwargs)
        self.assertFalse(FreezeDate.objects.exists())
