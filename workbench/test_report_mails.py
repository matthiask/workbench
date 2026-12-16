import datetime as dt
import io
from decimal import Decimal

import openpyxl
from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.utils.translation import override
from time_machine import travel

from workbench import factories
from workbench.tools.testing import html_mail
from workbench.tools.validation import monday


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

    def test_employment_percentages_without_employments(self):
        """Without employments there's nothing to mail"""
        call_command("employment_percentages", mailto="report@example.com")
        self.assertEqual(mail.outbox, [])


class WorkloadTest(TestCase):
    def test_workload_percentage(self):
        """A full week of planned work is a workload of 100 (percent), also
        for people working part-time and per specialist field"""
        names = []
        for percentage, hours in [(100, 40), (50, 20)]:
            user = factories.UserFactory.create(planning_hours_per_day=8)
            names.append(str(user))
            factories.EmploymentFactory.create(
                user=user, date_from=dt.date(2020, 1, 1), percentage=percentage
            )
            factories.PlannedWorkFactory.create(
                user=user, planned_hours=Decimal(hours), weeks=[monday()]
            )
        call_command("workload", mailto="report@example.com")
        ((_name, content, _type),) = mail.outbox[0].attachments
        workbook = openpyxl.load_workbook(io.BytesIO(content))
        users, _fields = (
            list(sheet.iter_rows(values_only=True)) for sheet in workbook.worksheets[:2]
        )
        self.assertEqual([row[2] for row in users if row[0] in names], [100, 100])

    def test_last_week_and_group(self):
        """The last week counts its holidays on all weekdays, the last
        four-week group averages the weeks it has"""
        from workbench.awt.models import Holiday

        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        last = monday() + dt.timedelta(days=7 * 26)
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=last + dt.timedelta(days=2),
            name="Holiday",
            fraction=1,
        )
        factories.PlannedWorkFactory.create(
            user=user,
            planned_hours=Decimal(40 * 27),
            weeks=[monday() + dt.timedelta(days=7 * i) for i in range(27)],
        )
        call_command("workload", mailto="report@example.com")
        ((_name, content, _type),) = mail.outbox[0].attachments
        workbook = openpyxl.load_workbook(io.BytesIO(content))
        users, _fields, grouped, _sf_grouped = (
            list(sheet.iter_rows(values_only=True)) for sheet in workbook.worksheets
        )
        (row,) = [row for row in users if row[0] == str(user)]
        # Workload, external, internal and absences per week
        self.assertEqual(row[-1], 8)
        (row,) = [row for row in grouped if row[0] == str(user)]
        self.assertEqual(len(row), len(grouped[0]))
        self.assertIsNotNone(row[-1])

    @travel("2026-07-01 12:00")
    def test_last_week_across_the_year_end(self):
        """Holidays of the next year in the last week count with that year's
        employment"""
        from workbench.awt.models import Holiday

        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        # The last week starts on 2026-12-28
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=dt.date(2027, 1, 1),
            name="New Year",
            fraction=1,
        )
        call_command("workload", mailto="report@example.com")
        ((_name, content, _type),) = mail.outbox[0].attachments
        users = list(
            openpyxl
            .load_workbook(io.BytesIO(content))
            .worksheets[0]
            .iter_rows(values_only=True)
        )
        (row,) = [row for row in users if row[0] == str(user)]
        self.assertEqual(row[-1], 8)

    def test_sheet_names(self):
        """Sheet names fit Excel's 31 characters in all languages"""
        factories.EmploymentFactory.create(
            user=factories.UserFactory.create(), date_from=dt.date(2020, 1, 1)
        )
        for language in ["en", "de"]:
            with self.subTest(language=language), override(language):
                mail.outbox.clear()
                call_command("workload", mailto="report@example.com")
                ((_name, content, _type),) = mail.outbox[0].attachments
                workbook = openpyxl.load_workbook(io.BytesIO(content))
                self.assertEqual(
                    [name for name in workbook.sheetnames if len(name) > 31], []
                )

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
