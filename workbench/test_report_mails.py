import datetime as dt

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


class WorkloadTest(TestCase):
    def test_absences_and_holidays_like_the_planning(self):
        """The workload report spreads absences over their weeks by weekdays
        like the planning, leaves out working time corrections and holidays
        on weekends, and frees a day at most once"""
        from workbench.awt.models import Absence, Holiday
        from workbench.management.commands.workload import (
            absence_hours_by_week,
            holiday_fractions,
        )

        week = dt.date(2026, 11, 2)
        next_week = week + dt.timedelta(days=7)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        # Friday to Monday: one day in each week
        factories.AbsenceFactory.create(
            user=user,
            starts_on=week + dt.timedelta(days=4),
            ends_on=next_week,
            days=2,
        )
        Absence.objects.create(
            user=user, starts_on=week, days=3, reason=Absence.CORRECTION
        )
        self.assertEqual(
            absence_hours_by_week(Absence.objects.all()),
            {(user, week): 8, (user, next_week): 8},
        )

        wtm = user.working_time_model
        for kind in [Holiday.Kind.PUBLIC, Holiday.Kind.COMPANY]:
            Holiday.objects.create(
                working_time_model=wtm,
                date=week + dt.timedelta(days=2),
                name=kind,
                fraction=1,
                kind=kind,
            )
        Holiday.objects.create(
            working_time_model=wtm,
            date=week + dt.timedelta(days=5),
            name="Saturday",
            fraction=1,
        )
        self.assertEqual(
            holiday_fractions(week, next_week),
            {wtm.id: {week + dt.timedelta(days=2): 1}},
        )
