import datetime as dt
import io
import zipfile
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.core import mail
from django.core.exceptions import ValidationError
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
from workbench.awt.admin import planned_work_after_last_day
from workbench.awt.changes import changes_by_others_mails, is_reported_move
from workbench.awt.models import (
    Absence,
    Employment,
    Holiday,
    VacationDaysOverride,
    WorkingTimeModel,
    Year,
)
from workbench.awt.reporting import (
    active_users,
    annual_working_time,
    annual_working_time_warnings,
    balance_cutoff,
    days_taken_and_planned,
    expected_balance,
    two_consecutive_weeks,
)
from workbench.awt.tasks import (
    annual_working_time_warnings_mails,
    clear_sickness_descriptions,
    create_holidays,
    is_previous_month_locked_starting_today,
)
from workbench.awt.utils import monthly_days
from workbench.tools.formats import Z1
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, check_code, html_mail, messages, weekday
from workbench.tools.validation import in_days


class AWTTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_redirect(self):
        """Invalid years and users produce a redirect"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        for query in ["year=asdf", "year=0", "year=10000&user=active", "user=abc"]:
            response = self.client.get(f"/report/annual-working-time/?{query}")
            self.assertRedirects(response, "/report/annual-working-time/")

    def test_year(self):
        """Basic year methods work"""
        year = factories.YearFactory.create()
        self.assertEqual(year.months, [30 for i in range(12)])

    def test_monthly_days(self):
        """Days per month are calculated correctly  for partial months"""
        for from_, until_, dates in [
            (
                dt.date(2018, 2, 1),
                dt.date(2018, 7, 31),
                [
                    (dt.date(2018, 2, 1), 28),
                    (dt.date(2018, 3, 1), 31),
                    (dt.date(2018, 4, 1), 30),
                    (dt.date(2018, 5, 1), 31),
                    (dt.date(2018, 6, 1), 30),
                    (dt.date(2018, 7, 1), 31),
                ],
            ),
            (
                dt.date(2018, 2, 2),
                dt.date(2018, 7, 30),
                [
                    (dt.date(2018, 2, 1), 27),
                    (dt.date(2018, 3, 1), 31),
                    (dt.date(2018, 4, 1), 30),
                    (dt.date(2018, 5, 1), 31),
                    (dt.date(2018, 6, 1), 30),
                    (dt.date(2018, 7, 1), 30),
                ],
            ),
            (dt.date(2018, 2, 10), dt.date(2018, 2, 19), [(dt.date(2018, 2, 1), 10)]),
        ]:
            with self.subTest(locals()):
                self.assertEqual(list(monthly_days(from_, until_)), dates)

    def test_working_time(self):
        """Verify that the annual working time report yields correct results"""
        service = factories.ServiceFactory.create()
        user = service.project.owned_by
        year = factories.YearFactory.create(
            year=2018, working_time_model=user.working_time_model
        )
        user.loggedhours.create(
            service=service,
            created_by=user,
            hours=1000,
            description="anything",
            rendered_on=dt.date(2018, 1, 1),
        )
        user.absences.create(starts_on=dt.date(2018, 1, 1), days=5, reason="vacation")
        user.absences.create(starts_on=dt.date(2018, 4, 1), days=45, reason="vacation")
        user.absences.create(starts_on=dt.date(2018, 7, 1), days=10, reason="paid")
        user.absences.create(starts_on=dt.date(2018, 10, 1), days=10, reason="vacation")
        user.employments.create(
            date_from=dt.date(2014, 1, 1),
            date_until=dt.date(2014, 3, 31),
            percentage=80,
            vacation_weeks=5,
        )
        user.employments.create(
            date_from=dt.date(2017, 1, 1), percentage=80, vacation_weeks=5
        )
        user.employments.create(
            date_from=dt.date(2018, 10, 1), percentage=100, vacation_weeks=5
        )

        # Should have no effect
        a = user.absences.create(starts_on=dt.date(2018, 8, 1), days=10, reason="other")
        self.assertFalse(a.is_working_time)

        employments = list(user.employments.all())
        self.assertEqual(employments[0].date_until, dt.date(2014, 3, 31))
        self.assertEqual(employments[1].date_until, dt.date(2018, 9, 30))
        self.assertEqual(employments[2].date_until, dt.date(9999, 12, 31))

        awt = annual_working_time(year.year, users=[user])["statistics"][0]

        self.assertAlmostEqual(awt["totals"]["target_days"], Decimal(360))
        self.assertAlmostEqual(awt["totals"]["percentage"], Decimal(85))
        # 3/4 * 20 + 1/4 * 25 = 21.25
        self.assertAlmostEqual(
            awt["totals"]["available_vacation_days"], Decimal("21.25")
        )

        self.assertAlmostEqual(awt["totals"]["hours"], Decimal(1000))
        self.assertAlmostEqual(awt["totals"]["absence_vacation"], Decimal(60))
        # 21.25 - 50 - 10 = -38.75
        self.assertAlmostEqual(
            awt["totals"]["vacation_days_correction"], Decimal("-38.75")
        )
        self.assertAlmostEqual(awt["totals"]["absence_sickness"], Decimal(0))
        self.assertAlmostEqual(awt["totals"]["absence_paid"], Decimal(10))

        # 3/4 * 80% * 360 + 1/4 * 100% * 360 = 306
        self.assertAlmostEqual(awt["totals"]["target"], Decimal(306) * 8)

        # 1000 / 8 + 21.25 + 10 = 125 + 21.25 + 10 = 156.25
        self.assertAlmostEqual(awt["totals"]["working_time"], Decimal("156.25") * 8)

        # 306 * 8 - 1000 - 21.25 * 8 - 10 * 8 = 1198
        self.assertAlmostEqual(awt["totals"]["running_sum"], Decimal(-1198))

        # Now, test that the PDF does not crash
        self.client.force_login(user)

        response = self.client.get("/report/annual-working-time/?export=pdf&year=2018")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

        # Rows which don't fit on a page are split, texts aren't markup
        user.absences.create(
            starts_on=dt.date(2018, 10, 2),
            days=0,
            reason="vacation",
            description="\n".join(["Holidays <b> & more"] * 200),
        )
        response = self.client.get("/report/annual-working-time/?export=pdf&year=2018")
        self.assertEqual(response.status_code, 200)

        user.employments.all().delete()
        response = self.client.get("/report/annual-working-time/?export=pdf&year=2018")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

        user.absences.create(
            starts_on=dt.date(2018, 10, 1), days=10, reason="correction"
        )
        response = self.client.get("/report/annual-working-time/?export=pdf&year=2018")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

    def test_vacation_days_overrides(self):
        """An absolute override replaces the available vacation days, a
        relative one adds to them; the correction and the credit follow"""
        user = factories.UserFactory.create()
        factories.YearFactory.create(
            year=2018, working_time_model=user.working_time_model
        )
        user.employments.create(
            date_from=dt.date(2018, 1, 1), percentage=100, vacation_weeks=5
        )
        user.absences.create(starts_on=dt.date(2018, 4, 2), days=12, reason="vacation")

        def totals():
            awt = annual_working_time(2018, users=[user])["statistics"][0]
            return tuple(
                round(value, 1)
                for value in (
                    awt["totals"]["available_vacation_days"],
                    awt["totals"]["vacation_days_correction"],
                    awt["totals"]["vacation_days_credit"],
                    awt["months"]["vacation_days_correction"][3],
                )
            )

        self.assertEqual(totals(), (25, 0, 13, 0))
        override = VacationDaysOverride.objects.create(
            user=user, year=2018, type=VacationDaysOverride.Type.ABSOLUTE, days=10
        )
        self.assertEqual(totals(), (10, -2, 0, -2))
        override.type = VacationDaysOverride.Type.RELATIVE
        override.days = 3
        override.save()
        self.assertEqual(totals(), (28, 0, 16, 0))

    def test_pdf_holidays(self):
        """The PDF lists the holidays of the working time model on a page of
        their own"""
        user = factories.UserFactory.create()
        factories.YearFactory.create(
            year=2018, working_time_model=user.working_time_model
        )
        user.employments.create(
            date_from=dt.date(2018, 1, 1), percentage=100, vacation_weeks=5
        )
        self.client.force_login(user)
        url = "/report/annual-working-time/?export=pdf&year=2018"

        def pages():
            response = self.client.get(url)
            self.assertEqual(response["content-type"], "application/pdf")
            return response.content.count(b"/Type /Page\n")

        without = pages()
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=dt.date(2018, 8, 1),
            name="Bundesfeier",
            fraction=Decimal("0.5"),
        )
        self.assertEqual(pages(), without + 1)

    def test_absences_across_months(self):
        """Absences spanning several months are split by calendar days, the
        vacation days correction is computed per month"""
        user = factories.UserFactory.create()
        factories.YearFactory.create(
            year=2018, working_time_model=user.working_time_model
        )
        user.employments.create(
            date_from=dt.date(2018, 1, 1), percentage=100, vacation_weeks=5
        )
        user.absences.create(starts_on=dt.date(2018, 4, 2), days=22, reason="vacation")
        # 30.7. - 5.8.: two of seven calendar days in July, five in August
        user.absences.create(
            starts_on=dt.date(2018, 7, 30),
            ends_on=dt.date(2018, 8, 5),
            days=7,
            reason="vacation",
        )

        awt = annual_working_time(2018, users=[user])["statistics"][0]
        vacation = awt["months"]["absence_vacation"]
        self.assertAlmostEqual(vacation[6], Decimal(2))
        self.assertAlmostEqual(vacation[7], Decimal(5))
        self.assertAlmostEqual(awt["totals"]["absence_vacation"], Decimal(29))

        # 25 available, 22 taken in April: July's 2 days are covered, 1 of
        # August's 5 days too
        correction = awt["months"]["vacation_days_correction"]
        self.assertAlmostEqual(correction[6], Decimal(0))
        self.assertAlmostEqual(correction[7], Decimal(-4))
        self.assertAlmostEqual(awt["totals"]["vacation_days_correction"], Decimal(-4))

    @travel("2026-05-13 12:00")
    def test_as_of(self):
        """Balance at the end of the last month, vacation taken and planned"""
        user = factories.UserFactory.create()
        factories.YearFactory.create(
            year=2026, working_time_model=user.working_time_model
        )
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2026, 1, 1))
        for starts_on, ends_on, days in [
            (dt.date(2026, 2, 2), dt.date(2026, 2, 6), 5),
            # Wednesday is today: three days taken, two planned
            (dt.date(2026, 5, 11), dt.date(2026, 5, 15), 5),
            (dt.date(2026, 8, 3), dt.date(2026, 8, 14), 10),
        ]:
            factories.AbsenceFactory.create(
                user=user, starts_on=starts_on, ends_on=ends_on, days=days
            )
        factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=dt.date(2026, 5, 4), hours=8
        )

        awt = annual_working_time(2026, users=[user])
        self.assertEqual(awt["as_of"], dt.date(2026, 4, 30))
        [row] = awt["statistics"]
        totals = row["totals"]
        # Logged hours of May don't count yet
        self.assertEqual(totals["balance_as_of"], row["running_sums"][3])
        self.assertEqual(totals["balance_as_of"], (5 - 4 * 30) * 8)
        self.assertEqual(totals["vacation_days_taken"], 8)
        self.assertEqual(totals["vacation_days_planned"], 12)
        self.assertEqual(totals["vacation_days_left"], 5)
        self.assertEqual(awt["overall"]["vacation_days_left"], 5)

    def expected_balance(self, user):
        [row] = annual_working_time(dt.date.today().year, users=[user])["statistics"]
        return expected_balance(row)

    def december(self, **kwargs):
        """Someone who only started in December: 23 weekdays, one holiday"""
        user = factories.UserFactory.create()
        factories.YearFactory.create(
            year=2026, working_time_model=user.working_time_model, december=23
        )
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 12, 1), **kwargs
        )
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=dt.date(2026, 12, 25),
            name="Christmas",
            fraction=1,
        )
        return user

    @travel("2026-12-23 12:00")
    def test_expected_balance(self):
        """The balance at the end of the current month: the hours logged and
        absences entered so far, and the target time left from today"""
        user = self.december()
        # 16 weekdays before today
        hours = factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=dt.date(2026, 12, 22), hours=16 * 8 + 3
        )

        # 23rd, 24th, 28th to 31st, not the holiday
        balance = self.expected_balance(user)
        self.assertEqual(balance["date"], dt.date(2026, 12, 31))
        self.assertEqual(balance["remaining"], 6 * 8)
        self.assertEqual(balance["without_further_hours"], 3 - 6 * 8)
        self.assertEqual(balance["expected"], 3)

        self.assertEqual(balance["hours"], 16 * 8 + 3)
        self.assertEqual(balance["absences_time"], 0)
        self.assertEqual(balance["target"], 22 * 8)

        # Part of today is done
        factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=dt.date(2026, 12, 23), hours=5
        )
        balance = self.expected_balance(user)
        self.assertEqual(balance["remaining"], 6 * 8 - 5)
        self.assertEqual(balance["expected"], 3)

        # Overtime today doesn't shorten the other days
        hours.pk = None
        hours.rendered_on = dt.date(2026, 12, 23)
        hours.hours = 5
        hours.save()
        balance = self.expected_balance(user)
        self.assertEqual(balance["remaining"], 5 * 8)
        self.assertEqual(balance["expected"], 5)

        # Vacation is neither worked nor missing
        VacationDaysOverride.objects.create(
            user=user, year=2026, days=5, type=VacationDaysOverride.Type.ABSOLUTE
        )
        factories.AbsenceFactory.create(
            user=user,
            starts_on=dt.date(2026, 12, 28),
            ends_on=dt.date(2026, 12, 31),
            days=4,
        )
        balance = self.expected_balance(user)
        self.assertEqual(balance["remaining"], 8)
        self.assertEqual(balance["without_further_hours"], 5 - 8)
        self.assertEqual(balance["expected"], 5)

    @travel("2026-12-23 12:00")
    def test_expected_balance_special_absences(self):
        """Nobody works during unpaid leave, corrections aren't absences"""
        user = self.december()
        factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=dt.date(2026, 12, 22), hours=16 * 8
        )
        factories.AbsenceFactory.create(
            user=user,
            starts_on=dt.date(2026, 12, 28),
            ends_on=dt.date(2026, 12, 31),
            days=4,
            reason=Absence.OTHER,
        )
        factories.AbsenceFactory.create(
            user=user,
            starts_on=dt.date(2026, 12, 31),
            days=-1,
            reason=Absence.CORRECTION,
        )
        balance = self.expected_balance(user)
        self.assertEqual(balance["remaining"], 2 * 8)
        self.assertEqual(balance["expected"], -4 * 8 - 8)

    def test_expected_balance_absence_across_holiday(self):
        """The days of absences don't include holidays, so nothing is left to
        work on the other days"""
        user = self.december()
        absence = factories.AbsenceFactory.create(
            user=user,
            starts_on=dt.date(2026, 12, 21),
            ends_on=dt.date(2026, 12, 31),
            days=8,
        )
        for reason in [Absence.VACATION, Absence.OTHER]:
            absence.reason = reason
            absence.save()
            for day, remaining in [(14, 5 * 8), (21, 0), (25, 0), (28, 0)]:
                with (
                    self.subTest(reason=reason, day=day),
                    travel(dt.datetime(2026, 12, day, 12)),
                ):
                    self.assertEqual(
                        self.expected_balance(user)["remaining"], remaining
                    )

    @travel("2026-12-23 12:00")
    def test_expected_balance_part_time(self):
        user = self.december(percentage=50)
        self.assertEqual(self.expected_balance(user)["remaining"], 6 * 4)

    def test_expected_balance_tile(self):
        user = self.december()
        url = "/report/annual-working-time/?year=2026"
        with travel("2026-12-23 12:00"):
            self.client.force_login(user)
            response = self.client.get(url)
            self.assertContains(response, "Expected balance")
            # The dialog shows the calculation
            self.assertContains(
                response, f'data-modal-show="expected-balance-{user.pk}"'
            )
            self.assertContains(response, "&minus;176.0h")
            self.assertContains(response, "+48.0h")
        # Past years are complete, and nobody is employed in November
        for day in ["2027-01-05 12:00", "2026-11-05 12:00"]:
            with travel(day):
                self.client.force_login(user)
                self.assertNotContains(self.client.get(url), "Expected balance")

    def test_balance_cutoff(self):
        """The balance is stated at the end of the last completed month"""
        today = dt.date(2026, 5, 13)
        self.assertEqual(balance_cutoff(2026, today=today), dt.date(2026, 4, 30))
        self.assertEqual(balance_cutoff(2025, today=today), dt.date(2025, 12, 31))
        self.assertIsNone(balance_cutoff(2027, today=today))
        self.assertIsNone(balance_cutoff(2026, today=dt.date(2026, 1, 20)))

    def test_vacation_meter(self):
        """Taken and planned vacation fill the bar, the excess is shown on top"""
        from workbench.awt.charts import vacation_meter

        def meter(available, taken, planned):
            return vacation_meter({
                "available_vacation_days": Decimal(available),
                "vacation_days_taken": Decimal(taken),
                "vacation_days_planned": Decimal(planned),
            })

        self.assertEqual(
            meter(20, 5, 5),
            {"taken": "25.00", "planned": "25.00", "excess": "0.00", "excess_days": 0},
        )
        self.assertEqual(
            meter(20, 15, 10),
            {"taken": "60.00", "planned": "20.00", "excess": "20.00", "excess_days": 5},
        )
        self.assertIsNone(meter(0, 0, 0))

    def test_admin_list(self):
        """The admin changelist of years contains the calculated sum of working days"""
        user = factories.UserFactory.create(is_admin=True)
        self.client.force_login(user)
        factories.YearFactory.create()
        response = self.client.get("/admin/awt/year/")
        self.assertContains(response, '<td class="field-days">360.00</td>')

    def test_absence_editing(self):
        """Creating and updating absences in the current year works"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": user.pk,
                "modal-starts_on": weekday().isoformat(),
                "modal-days": 1,
                "modal-description": "Sick",
                "modal-reason": "sickness",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        absence = Absence.objects.get()

        response = self.client.get(absence.urls["update"], headers=MODAL)
        self.assertEqual(response.status_code, 200)

        Absence.objects.update(starts_on=dt.date(2018, 1, 1))
        response = self.client.get(absence.urls["update"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Absences of past years are locked.")

        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": user.pk,
                "modal-starts_on": "2018-01-01",
                "modal-days": 3,
                "modal-description": "Sick",
                "modal-reason": "sickness",
            },
            headers=MODAL,
        )
        self.assertContains(
            response, "Creating absences for past years is not allowed."
        )

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_absences_of_others(self):
        """Only the person and people administrating personnel change
        absences"""
        absence = factories.AbsenceFactory.create(reason=Absence.VACATION)
        hr = factories.UserFactory.create()
        hr._features.append(FEATURES.PERSONNEL_ADMINISTRATION)
        hr.save()
        headers = MODAL

        self.client.force_login(factories.UserFactory.create())
        for url in [absence.urls["update"], absence.urls["delete"]]:
            with self.subTest(url=url):
                response = self.client.get(url, headers=headers)
                self.assertContains(
                    response, "You are not permitted to edit the absences of others."
                )

        for user in [absence.user, hr]:
            self.client.force_login(user)
            response = self.client.get(absence.urls["update"], headers=headers)
            self.assertNotContains(
                response, "You are not permitted to edit the absences of others."
            )

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_absences_of_others_undo(self):
        """Whoever entered an absence for someone else may change and delete
        it on the same day, as long as nobody else changed it"""
        user = factories.UserFactory.create()
        other = factories.UserFactory.create()
        headers = MODAL
        forbidden = "You are not permitted to edit the absences of others."

        self.client.force_login(user)
        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": other.pk,
                "modal-starts_on": weekday().isoformat(),
                "modal-days": 1,
                "modal-reason": "vacation",
            },
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        absence = Absence.objects.get()
        response = self.client.get(absence.urls["delete"], headers=headers)
        self.assertNotContains(response, forbidden)

        # Not on the next day
        actions = LoggedAction.objects.for_model(Absence).with_data(id=absence.id)
        actions.update(created_at=timezone.now() - dt.timedelta(days=1))
        response = self.client.get(absence.urls["delete"], headers=headers)
        self.assertContains(response, forbidden)
        actions.update(created_at=timezone.now())

        # Not after someone else changed it
        self.client.force_login(other)
        response = self.client.post(
            absence.urls["update"],
            {
                "modal-user": other.pk,
                "modal-starts_on": weekday().isoformat(),
                "modal-days": "0.5",
                "modal-reason": "vacation",
            },
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.client.force_login(user)
        response = self.client.get(absence.urls["delete"], headers=headers)
        self.assertContains(response, forbidden)

    def test_no_data_no_crash(self):
        """POSTing the absence form without any data does not crash the backend"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.post("/absences/create/", {}, headers=MODAL)
        self.assertEqual(response.status_code, 200)

    def test_planning_skills(self):
        """Creating absences in the far future requires impressive-planning-skills"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": user.pk,
                "modal-starts_on": "2100-01-01",
                "modal-days": 1,
                "modal-description": "Sick",
                "modal-reason": "sickness",
            },
            headers=MODAL,
        )
        self.assertContains(
            response,
            "Impressive planning skills or wrong date?"
            " Absence starts in more than one year.",
        )

        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": user.pk,
                "modal-starts_on": "2100-01-01",
                "modal-days": 1,
                "modal-description": "Sick",
                "modal-reason": "sickness",
                WarningsForm.ignore_warnings_id: "impressive-planning-skills",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    # Absences can't cross the end of the year
    @travel(dt.date(2021, 10, 15))
    def test_absence_outside_employment(self):
        """Absences outside employments are a warning, they would count as
        working time against a target of zero"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(
            user=user, date_from=in_days(-10), date_until=in_days(10)
        )
        self.client.force_login(user)

        def post(starts_on, days):
            return self.client.post(
                "/absences/create/",
                {
                    "modal-user": user.pk,
                    "modal-starts_on": starts_on.isoformat(),
                    "modal-ends_on": (starts_on + dt.timedelta(days=days)).isoformat(),
                    "modal-days": 1,
                    "modal-reason": "vacation",
                },
                headers=MODAL,
            )

        response = post(in_days(5), 10)
        self.assertContains(response, "outside-employment")
        response = post(in_days(-15), 1)
        self.assertContains(response, "outside-employment")
        response = post(in_days(-5), 10)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_superscript_ids(self):
        """Superscript digits are digits for Python, but no numbers"""
        self.client.force_login(
            factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        )
        response = self.client.get("/report/annual-working-time/?user=\u00b2")
        self.assertRedirects(response, "/report/annual-working-time/")
        response = self.client.get("/absences/create/?replaces=\u00b2", headers=MODAL)
        self.assertEqual(response.status_code, 200)

    def test_more_days_than_weekdays(self):
        """Absences with more days than the weekdays of their range warn,
        corrections don't"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        monday = dt.date(2021, 10, 4)

        def post(ends_on, days, reason="vacation", **kwargs):
            return self.client.post(
                "/absences/create/",
                {
                    "modal-user": user.pk,
                    "modal-starts_on": monday.isoformat(),
                    "modal-ends_on": ends_on.isoformat(),
                    "modal-days": days,
                    "modal-reason": reason,
                    **kwargs,
                },
                headers=MODAL,
            )

        with travel(dt.date(2021, 10, 1)):
            # Monday to Sunday has five weekdays
            response = post(monday + dt.timedelta(days=6), 6)
            self.assertContains(response, "more-days-than-weekdays")
            self.assertContains(
                response, "more days (6.00d) than its period has working days (5.00d)"
            )
            response = post(
                monday + dt.timedelta(days=6),
                6,
                **{WarningsForm.ignore_warnings_id: "more-days-than-weekdays"},
            )
            self.assertEqual(response.headers.get("HX-Refresh"), "true")
            response = post(monday + dt.timedelta(days=6), 5)
            self.assertEqual(response.headers.get("HX-Refresh"), "true")

            # Holidays aren't working days
            Holiday.objects.create(
                working_time_model=user.working_time_model,
                date=monday + dt.timedelta(days=7),
                name="Holiday",
            )
            response = post(
                monday + dt.timedelta(days=13),
                5,
                **{"modal-starts_on": (monday + dt.timedelta(days=7)).isoformat()},
            )
            self.assertContains(
                response, "more days (5.00d) than its period has working days (4.00d)"
            )

            user._features.append(FEATURES.PERSONNEL_ADMINISTRATION)
            user.save()
            response = post(monday, 3, reason="correction")
            self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_working_days_with_holidays_on_the_same_day(self):
        """Several holidays on the same day don't remove more than that day,
        like the suggested days count it"""
        from workbench.awt.forms import working_days

        user = factories.UserFactory.create()
        monday = dt.date(2026, 12, 21)
        for kind in Holiday.Kind:
            Holiday.objects.create(
                working_time_model=user.working_time_model,
                date=monday,
                name="Holiday",
                kind=kind,
            )
        self.assertEqual(working_days(user, monday, monday + dt.timedelta(days=4)), 4)

    def test_absence_in_open_ended_employment(self):
        """Employments without an end cover all absences after their start"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=user, date_from=in_days(-10))
        self.client.force_login(user)
        # A weekday, absences on weekends have no working days
        next_monday = in_days(7 - dt.date.today().weekday())
        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": user.pk,
                "modal-starts_on": next_monday.isoformat(),
                "modal-days": 1,
                "modal-reason": "vacation",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_suggested_absence_days(self):
        """The absence form suggests weekdays less holidays times the
        employment percentage of each day"""
        user = factories.UserFactory.create()
        # Monday 2026-03-02 until Friday 2026-03-13, 80% from 2026-03-09
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 1, 1), percentage=100
        )
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 3, 9), percentage=80
        )
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=dt.date(2026, 3, 12),
            fraction=Decimal("0.5"),
        )
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=dt.date(2026, 3, 12),
            kind=Holiday.Kind.COMPANY,
        )
        self.client.force_login(user)

        def suggest(**params):
            return {
                "days": self.client.get("/absences/suggested-days/", params).json()[
                    "days"
                ]
            }

        # 5 days at 100%, 4 days at 80% (the holiday counts once)
        self.assertEqual(
            suggest(user=user.pk, starts_on="2026-03-01", ends_on="2026-03-15"),
            {"days": "8.20"},
        )
        self.assertEqual(
            suggest(user=user.pk, starts_on="2026-03-10"), {"days": "0.80"}
        )
        self.assertEqual(
            suggest(user=user.pk, starts_on="2026-03-14", ends_on="2026-03-15"),
            {"days": "0.00"},
        )
        # Without employment or with invalid data there's no suggestion
        self.assertEqual(
            suggest(user=user.pk, starts_on="2025-12-01", ends_on="2025-12-05"),
            {"days": None},
        )
        self.assertEqual(
            suggest(user=user.pk, starts_on="2026-03-10", ends_on="2026-03-09"),
            {"days": None},
        )
        self.assertEqual(suggest(user="x", starts_on="2026-03-10"), {"days": None})
        # Absences can't span the year end, longer periods aren't computed
        self.assertEqual(
            suggest(user=user.pk, starts_on="2026-03-01", ends_on="9999-12-31"),
            {"days": None},
        )

        response = self.client.get("/absences/create/", headers=MODAL)
        self.assertContains(response, 'data-suggested-days="/absences/suggested-days/"')

        # "Enter hours" converts with the working time per day of the year
        factories.YearFactory.create(
            year=2026,
            working_time_model=user.working_time_model,
            working_time_per_day=Decimal("8.4"),
        )
        response = self.client.get(
            "/absences/suggested-days/", {"user": user.pk, "starts_on": "2026-03-10"}
        )
        self.assertEqual(response.json()["hours_per_day"], "8.4")

    def test_absence_days(self):
        """Absences have days, only corrections may be negative"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        def post(days, reason):
            return self.client.post(
                "/absences/create/",
                {
                    "modal-user": user.pk,
                    "modal-starts_on": in_days(5).isoformat(),
                    "modal-days": days,
                    "modal-reason": reason,
                },
                headers=MODAL,
            )

        for days in [0, -5]:
            response = post(days, "vacation")
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Absences need days")
        response = post(0, "correction")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post(-2, "correction").headers.get("HX-Refresh"), "true")
        self.assertFalse(
            Absence.objects
            .filter(days__lte=0)
            .exclude(reason=Absence.CORRECTION)
            .exists()
        )

    def test_employment_model(self):
        """Exercise the employment model"""
        factories.UserFactory.create()  # Additional instance for active_users()

        year = factories.YearFactory.create()
        user = factories.UserFactory.create()

        employment = Employment.objects.create(
            user=user, percentage=100, vacation_weeks=5, date_from=dt.date(2018, 1, 1)
        )
        self.assertEqual(employment.date_until, dt.date.max)
        self.assertEqual(str(employment), "since 01.01.2018")

        self.assertEqual(list(active_users(year.year)), [user])

        employment.date_until = dt.date(2018, 6, 30)
        employment.save()
        self.assertEqual(str(employment), "01.01.2018 - 30.06.2018")

        self.assertEqual(list(active_users(year.year)), [])

    def test_vacation_weeks_with_decimals(self):
        """Vacation weeks keep their decimals in the report, e.g. 27 days"""
        year = factories.YearFactory.create()
        user = factories.UserFactory.create(working_time_model=year.working_time_model)
        user.employments.create(
            date_from=dt.date(year.year, 1, 1),
            percentage=80,
            vacation_weeks=Decimal("5.40"),
        )
        self.client.force_login(user)
        response = self.client.get(f"/report/annual-working-time/?year={year.year}")
        self.assertContains(response, "<td>5.4</td>", html=True)

    def test_reported_moves(self):
        """Corrections within a week aren't reported, unless they change the
        balances of two years"""
        for old, new, reported in [
            ((2026, 12, 1), (2026, 12, 23), False),
            ((2026, 9, 30), (2026, 10, 1), False),
            ((2026, 9, 24), (2026, 10, 1), True),
            ((2026, 12, 31), (2027, 1, 1), True),
        ]:
            with self.subTest(old=old, new=new):
                self.assertIs(is_reported_move(dt.date(*old), dt.date(*new)), reported)

    def test_vacation_days_are_exact(self):
        """The vacation days of twelve months add up to the entitlement,
        nothing is left or missing after taking all of them"""
        year = factories.YearFactory.create(year=2026)
        for percentage, weeks, taken, left in [
            (100, 5, 25, 0),
            (70, 5, "17.5", 0),
            (80, 5, 20, 0),
            (80, 5, 15, 5),
        ]:
            with self.subTest(percentage=percentage, taken=taken):
                user = factories.UserFactory.create(
                    working_time_model=year.working_time_model
                )
                user.employments.create(
                    date_from=dt.date(2026, 1, 1),
                    percentage=percentage,
                    vacation_weeks=weeks,
                )
                user.absences.create(
                    starts_on=dt.date(2026, 7, 6),
                    ends_on=dt.date(2026, 7, 31),
                    days=Decimal(taken),
                    is_vacation=True,
                    reason=Absence.VACATION,
                )
                awt = annual_working_time(2026, users=[user])
                totals = awt["statistics"][0]["totals"]
                self.assertEqual(totals["vacation_days_correction"], 0)
                self.assertEqual(totals["vacation_days_credit"], left)
                self.assertEqual(str(totals["vacation_days_left"]), f"{left}.00")

    def test_vacation_across_months_is_exact(self):
        """Absences split between months add up to their days"""
        year = factories.YearFactory.create(year=2026)
        for percentage, days in [(70, ["8", "9.5"]), (80, ["10", "10"])]:
            with self.subTest(percentage=percentage):
                user = factories.UserFactory.create(
                    working_time_model=year.working_time_model
                )
                user.employments.create(
                    date_from=dt.date(2026, 1, 1),
                    percentage=percentage,
                    vacation_weeks=5,
                )
                for (start, end), taken in zip(
                    [((6, 29), (7, 1)), ((10, 5), (10, 30))], days, strict=True
                ):
                    user.absences.create(
                        starts_on=dt.date(2026, *start),
                        ends_on=dt.date(2026, *end),
                        days=Decimal(taken),
                        is_vacation=True,
                        reason=Absence.VACATION,
                    )
                awt = annual_working_time(2026, users=[user])
                totals = awt["statistics"][0]["totals"]
                self.assertEqual(totals["vacation_days_correction"], 0)
                self.assertEqual(totals["vacation_days_credit"], 0)
                self.assertEqual(str(totals["vacation_days_left"]), "0.00")

    def test_overview_without_balance(self):
        """No month has been completed yet in January, also in the total"""
        year = factories.YearFactory.create(year=2027)
        user = factories.UserFactory.create(working_time_model=year.working_time_model)
        user.employments.create(
            date_from=dt.date(2026, 1, 1), percentage=100, vacation_weeks=5
        )
        with travel("2027-01-05 12:00"):
            self.client.force_login(user)
            response = self.client.get("/report/annual-working-time/?user=active")
        self.assertIsNone(response.context["overall"]["balance_as_of"])
        self.assertContains(response, '<th class="text-end">–</th>', html=True)

    def test_report_view(self):
        """The export view produces individual PDFs or ZIP files containing PDFs"""
        year = factories.YearFactory.create()
        user = factories.UserFactory.create(
            _full_name="Fritz", working_time_model=year.working_time_model
        )
        inactive = factories.UserFactory.create(
            working_time_model=year.working_time_model
        )
        Employment.objects.create(user=user, percentage=50, vacation_weeks=5)

        # New user has a different working time model...
        self.client.force_login(factories.UserFactory.create(_full_name="Hans"))

        url = "/report/annual-working-time/"
        response = self.client.get(url)
        self.assertNotContains(response, str(user))
        self.assertNotContains(response, str(inactive))

        response = self.client.get(url + "?user=active")
        self.assertContains(response, str(user))
        self.assertNotContains(response, str(inactive))
        # The overview has one row per person, not their reports
        self.assertContains(response, "data-sortable")
        self.assertNotContains(response, "wb-vacation-meter")

        response = self.client.get(url + "?user=" + str(inactive.pk))
        self.assertContains(response, str(inactive))

        response = self.client.get(url + "?year=2018")
        self.assertEqual(
            messages(response),
            [
                (
                    "No annual working time defined for user Hans"
                    " with working time model Test."
                )
            ],
        )

        # Someone with the same name doesn't overwrite the PDF in the ZIP
        other = factories.UserFactory.create(
            _full_name="Fritz", working_time_model=year.working_time_model
        )
        Employment.objects.create(user=other, percentage=50, vacation_weeks=5)
        factories.AbsenceFactory.create(user=other)

        response = self.client.get(url + "?export=pdf&user=active")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/octet-stream")
        names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len([name for name in names if "fritz" in name]), 2)

        response = self.client.get(url + f"?export=pdf&user={user.pk}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

    def test_year_without_working_time_per_day(self):
        """A year without working time per day produces an error, not a crash"""
        year = factories.YearFactory.create(working_time_per_day=0)
        user = factories.UserFactory.create(
            _full_name="Fritz", working_time_model=year.working_time_model
        )
        Employment.objects.create(user=user, percentage=100, vacation_weeks=5)
        self.client.force_login(user)

        response = self.client.get(f"/report/annual-working-time/?year={year.year}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            messages(response),
            [
                (
                    f"The annual working time {year.year} of the working time model"
                    " Test is not configured correctly:"
                    " The working time per day is zero."
                )
            ],
        )

    def test_create_holidays_working_time_per_day(self):
        """Years are created with 8 hours per day unless a previous year exists"""
        wtm = factories.WorkingTimeModelFactory.create()
        create_holidays()
        self.assertEqual(
            {
                year.working_time_per_day
                for year in Year.objects.filter(working_time_model=wtm)
            },
            {Decimal("8.00")},
        )

        Year.objects.filter(working_time_model=wtm).update(
            working_time_per_day=Decimal("8.40")
        )
        Year.objects.filter(
            working_time_model=wtm, year=dt.date.today().year + 2
        ).delete()
        create_holidays()
        self.assertEqual(
            Year.objects.get(
                working_time_model=wtm, year=dt.date.today().year + 2
            ).working_time_per_day,
            Decimal("8.40"),
        )

    def test_list(self):
        """The absence list and its filters do not crash"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        code = check_code(self, "/absences/")
        code("")
        code("u=-1")
        code(f"u={user.pk}")
        code("reason=sickness")
        code("reason=nothing", 302)
        code("export=xlsx")

    def test_employment_edited_wins(self):
        """Saving an employment cuts the previous one off, the edited one stays
        as it is; overlapping a later employment is an error"""
        user = factories.UserFactory.create()
        earlier = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), date_until=dt.date(2022, 12, 31)
        )
        later = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2023, 1, 1)
        )

        # Moving the boundary later: the earlier employment can't overlap the
        # later one, the later one has to change first
        earlier.date_until = dt.date(2023, 6, 30)
        with self.assertRaises(ValidationError) as cm:
            earlier.full_clean()
        self.assertIn("date_until", dict(cm.exception))

        later.date_from = dt.date(2023, 7, 1)
        later.full_clean()
        later.save()
        earlier.full_clean()
        earlier.save()
        self.assertEqual(
            [(e.date_from, e.date_until) for e in user.employments.all()],
            [
                (dt.date(2020, 1, 1), dt.date(2023, 6, 30)),
                (dt.date(2023, 7, 1), dt.date.max),
            ],
        )

        # Moving the boundary earlier: the edited employment wins
        later.date_from = dt.date(2023, 3, 1)
        later.full_clean()
        later.save()
        self.assertEqual(
            [(e.date_from, e.date_until) for e in user.employments.all()],
            [
                (dt.date(2020, 1, 1), dt.date(2023, 2, 28)),
                (dt.date(2023, 3, 1), dt.date.max),
            ],
        )

        # Starting before an earlier employment overlaps it
        later.date_from = dt.date(2019, 1, 1)
        with self.assertRaises(ValidationError) as cm:
            later.full_clean()
        self.assertIn("date_until", dict(cm.exception))

    def test_two_consecutive_weeks(self):
        """Two weeks of vacation in one piece, also entered as adjacent
        absences (weekends in between and around count)"""

        def absence(starts_on, ends_on):
            return Absence(starts_on=starts_on, ends_on=ends_on)

        # Saturday to Friday
        self.assertTrue(
            two_consecutive_weeks([absence(dt.date(2026, 7, 4), dt.date(2026, 7, 17))])
        )
        # Monday to Friday of the next week, the weekends around count
        self.assertTrue(
            two_consecutive_weeks([absence(dt.date(2026, 7, 6), dt.date(2026, 7, 17))])
        )
        # Two absences of a week each, the weekend in between counts too
        self.assertTrue(
            two_consecutive_weeks([
                absence(dt.date(2026, 7, 13), dt.date(2026, 7, 17)),
                absence(dt.date(2026, 7, 6), dt.date(2026, 7, 10)),
            ])
        )
        # A working day in between
        self.assertFalse(
            two_consecutive_weeks([
                absence(dt.date(2026, 7, 6), dt.date(2026, 7, 10)),
                absence(dt.date(2026, 7, 14), dt.date(2026, 7, 17)),
            ])
        )
        # One week, single days without end
        self.assertFalse(
            two_consecutive_weeks([
                absence(dt.date(2026, 7, 6), dt.date(2026, 7, 10)),
                absence(dt.date(2026, 7, 13), None),
            ])
        )

    def test_employment_validation(self):
        """Test model validation of employments"""
        user = factories.UserFactory.create()
        kw = {"user": user, "percentage": 100, "vacation_weeks": 5, "notes": ""}
        Employment(**kw).full_clean()
        Employment(
            **kw, green_hours_target=20, hourly_labor_costs=Decimal(20)
        ).full_clean()

        msg = [
            (
                "__all__",
                [
                    (
                        "Either provide both hourly labor costs"
                        " and green hours target or none."
                    )
                ],
            )
        ]

        with self.assertRaises(ValidationError) as cm:
            Employment(**kw, green_hours_target=20).full_clean()
        self.assertEqual(list(cm.exception), msg)

        with self.assertRaises(ValidationError) as cm:
            Employment(**kw, hourly_labor_costs=20).full_clean()
        self.assertEqual(list(cm.exception), msg)

        # The labor costs report divides by the green hours target
        with self.assertRaises(ValidationError) as cm:
            Employment(
                **kw, green_hours_target=0, hourly_labor_costs=Decimal(20)
            ).full_clean()
        self.assertIn("green_hours_target", dict(cm.exception))

        msg = [("date_until", ["Employments cannot end before they began."])]

        with self.assertRaises(ValidationError) as cm:
            Employment(
                **kw, date_from=dt.date.today(), date_until=dt.date(2020, 1, 30)
            ).full_clean()
        self.assertEqual(list(cm.exception), msg)

    def test_calendar(self):
        """The absence calendar report does not crash"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        Absence.objects.create(
            user=user,
            starts_on=dt.date.today(),
            days=0,
            description="Test",
            reason=Absence.VACATION,
        )
        Absence.objects.create(
            user=user,
            starts_on=in_days(10),
            ends_on=in_days(20),
            days=0,
            description="Test",
            reason=Absence.VACATION,
        )

        code = check_code(self, "/report/absence-calendar/")
        code("")

        team = factories.TeamFactory.create()
        user.teams.add(team)
        code(f"team={team.pk}")
        code("team=abc", status_code=302)

    @travel("2026-12-13 12:00")
    def test_absence_calendar_year(self):
        """The calendar of a year shows the absences of that year, also those
        of its last days"""
        user = factories.UserFactory.create()
        user.employments.create(
            date_from=dt.date(2025, 1, 1), percentage=100, vacation_weeks=5
        )
        factories.YearFactory.create(
            year=2026, working_time_model=user.working_time_model
        )
        absences = [
            Absence.objects.create(
                user=user, starts_on=day, days=1, reason=Absence.VACATION
            )
            for day in [
                dt.date(2025, 12, 30),
                dt.date(2026, 6, 1),
                dt.date(2026, 12, 31),
            ]
        ]
        self.client.force_login(user)
        response = self.client.get("/report/absence-calendar/?year=2026")
        (person,) = [
            person
            for person in response.context["absences_data"]["absencesByPerson"]
            if person["id"] == user.id
        ]
        self.assertEqual(
            {absence["id"] for absence in person["absences"]},
            {absences[1].id, absences[2].id},
        )

    @travel("2026-12-13 12:00")
    def test_absence_calendar_past_year(self):
        """The calendar of a year lists the people employed that year, also
        those who left since"""
        left = factories.UserFactory.create(is_active=False)
        left.employments.create(
            date_from=dt.date(2025, 1, 1),
            date_until=dt.date(2025, 6, 30),
            percentage=100,
            vacation_weeks=5,
        )
        factories.YearFactory.create(
            year=2025, working_time_model=left.working_time_model
        )
        Absence.objects.create(
            user=left, starts_on=dt.date(2025, 3, 2), days=1, reason=Absence.VACATION
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/report/absence-calendar/?year=2025")
        self.assertEqual(response.status_code, 200, messages(response))
        self.assertIn(
            left.id,
            [p["id"] for p in response.context["absences_data"]["absencesByPerson"]],
        )

    def test_absence_validation(self):
        """Test model validation of absences"""
        user = factories.UserFactory.create()
        kw = {
            "user": user,
            "starts_on": dt.date(2020, 2, 1),
            "days": 0,
            "description": "Nothing",
            "reason": "vacation",
        }
        Absence(**kw).full_clean()
        Absence(**kw, ends_on=dt.date(2020, 2, 2)).full_clean()

        msg = [("ends_on", ["Absences cannot end before they began."])]

        with self.assertRaises(ValidationError) as cm:
            Absence(**kw, ends_on=dt.date(2020, 1, 30)).full_clean()
        self.assertEqual(list(cm.exception), msg)

        msg = [("ends_on", ["Start and end must be in the same year."])]

        with self.assertRaises(ValidationError) as cm:
            Absence(**kw, ends_on=dt.date(2022, 1, 30)).full_clean()
        self.assertEqual(list(cm.exception), msg)

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.NEVER})
    def test_correction(self):
        """Absences with reason "correction" only with PERSONNEL_ADMINISTRATION"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get(Absence.urls["create"], headers=MODAL)
        self.assertNotContains(response, 'value="correction"')

        absence = factories.AbsenceFactory.create(user=user, reason=Absence.CORRECTION)
        response = self.client.get(absence.urls["update"], headers=MODAL)
        self.assertContains(response, "You are not permitted to edit absences of type")

    def test_absences_with_late_logging(self):
        """Absences in past years with LATE_LOGGING"""
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()
        self.client.force_login(user)
        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": user.pk,
                "modal-starts_on": dt.date(2020, 1, 1).isoformat(),
                "modal-days": 1,
                "modal-description": "Sick",
                "modal-reason": "sickness",
            },
            headers=MODAL,
        )
        self.assertContains(response, "past-years-absences")

        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": user.pk,
                "modal-starts_on": dt.date(2020, 1, 1).isoformat(),
                "modal-days": 1,
                "modal-description": "Sick",
                "modal-reason": "sickness",
                WarningsForm.ignore_warnings_id: "past-years-absences",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        absence = Absence.objects.get()
        response = self.client.get(absence.urls["update"], headers=MODAL)
        self.assertContains(response, "<input")

    @travel("2026-01-07 12:00")
    def test_changing_absences_of_past_years(self):
        """Moving absences out of past years or changing their days warns,
        changing only the description doesn't"""
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()
        absence = factories.AbsenceFactory.create(
            user=user, starts_on=dt.date(2025, 12, 1), days=1
        )
        self.client.force_login(user)
        data = {
            "modal-user": user.pk,
            "modal-starts_on": "2025-12-01",
            "modal-days": "1.00",
            "modal-reason": absence.reason,
            "modal-description": "Changed",
        }
        headers = MODAL

        for changes in [{"modal-days": "2.00"}, {"modal-starts_on": "2026-01-05"}]:
            response = self.client.post(
                absence.urls["update"], data | changes, headers=headers
            )
            self.assertContains(response, "past-years-absences")
            self.assertContains(response, "Changing absences of past years")

        response = self.client.post(absence.urls["update"], data, headers=headers)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    @travel("2026-05-13 12:00")
    def test_replacing_absences_of_past_months(self):
        """Replacing an absence deletes it, which warns like deleting it"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        for day, code in [
            (dt.date(2026, 4, 20), "past-months-absences"),
            (dt.date(2025, 12, 1), "past-years-absences"),
        ]:
            with self.subTest(day=day):
                absence = factories.AbsenceFactory.create(
                    user=user, starts_on=day, days=1, reason=Absence.SICKNESS
                )
                with override_settings(
                    FEATURES=settings.FEATURES | {FEATURES.LATE_LOGGING: F.ALWAYS}
                ):
                    response = self.client.post(
                        f"/absences/create/?replaces={absence.pk}",
                        {
                            "modal-user": user.pk,
                            "modal-starts_on": "2026-05-13",
                            "modal-days": "1.00",
                            "modal-reason": Absence.OTHER,
                            "modal-description": "Doctor",
                        },
                        headers=MODAL,
                    )
                self.assertContains(response, code)
                self.assertTrue(Absence.objects.filter(pk=absence.pk).exists())

    @travel("2026-05-13 12:00")
    def test_changing_own_absences_of_past_months(self):
        """Changing your own absences in a month whose working time has been
        completed (before the logbook lock's month) warns, deleting them too;
        the description alone and the current month don't"""
        user = factories.UserFactory.create()
        absence = factories.AbsenceFactory.create(
            user=user, starts_on=dt.date(2026, 4, 20), days=1
        )
        self.client.force_login(user)
        data = {
            "modal-user": user.pk,
            "modal-starts_on": "2026-04-20",
            "modal-days": "1.00",
            "modal-reason": absence.reason,
            "modal-description": "Changed",
        }
        for changes in [{"modal-days": "2.00"}, {"modal-starts_on": "2026-05-11"}]:
            response = self.client.post(
                absence.urls["update"], data | changes, headers=MODAL
            )
            self.assertContains(response, "past-months-absences")

        response = self.client.post(absence.urls["update"], data, headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        # The confirmation says so
        response = self.client.get(absence.urls["delete"], headers=MODAL)
        self.assertContains(response, "month which has been completed already")

        current = factories.AbsenceFactory.create(
            user=user, starts_on=dt.date(2026, 5, 4), days=1
        )
        response = self.client.post(
            current.urls["update"],
            data
            | {
                "modal-starts_on": "2026-05-04",
                "modal-ends_on": "2026-05-05",
                "modal-days": "2.00",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_initialize_days(self):
        """Initialize values using query parameters"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.get("/absences/create/?days=2", headers=MODAL)
        self.assertContains(response, 'value="2"')

    @travel("2021-09-06 12:00")
    @override_settings(
        FEATURES={
            FEATURES.DISABLE_AWT_MONITORING: F.NEVER,
            FEATURES.AWT_WARNING_ALL: F.USER,
            FEATURES.AWT_WARNING_INDIVIDUAL: F.USER,
        }
    )
    def test_awt_warning(self):
        """Test the mail which is sent for annual working time warnings"""
        user = factories.UserFactory.create()
        factories.YearFactory.create(working_time_model=user.working_time_model)
        Employment.objects.create(
            user=user,
            percentage=100,
            vacation_weeks=5,
            date_from=dt.date(2018, 1, 1),
            date_until=dt.date.max,
        )
        user.loggedhours.create(
            service=factories.ServiceFactory.create(),
            created_by=user,
            hours=10,
            description="anything",
            rendered_on=dt.date(2021, 1, 1),
        )

        stats = annual_working_time_warnings()
        self.assertEqual(
            stats,
            {
                "month": dt.date(2021, 8, 31),
                "warnings": [
                    {
                        "user": user,
                        "running_sum": Decimal("-1910.000"),
                        "monthly_sum": Decimal("-240.0"),
                    }
                ],
            },
        )

        User.objects.update(_features=[])
        user._features = [FEATURES.AWT_WARNING_ALL, FEATURES.AWT_WARNING_INDIVIDUAL]
        user.save()

        annual_working_time_warnings_mails()
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(
            [msg.to for msg in mail.outbox],
            [[user.email], [user.email]],
        )

        self.assertEqual(
            [msg.subject for msg in mail.outbox],
            [
                "Annual working time warnings - August 2021",
                "Annual working time warning - August 2021",
            ],
        )
        # The link opens the year of the month (on January 1st December of
        # the year before)
        for msg in mail.outbox:
            self.assertIn(f"?year=2021&user={user.pk}", msg.body)
            self.assertIn(f"?year=2021&amp;user={user.pk}", html_mail(msg))

        # The individual warning is in the recipient's language
        mail.outbox = []
        user.language = "de"
        user.save()
        annual_working_time_warnings_mails()
        self.assertEqual(mail.outbox[1].subject, "Arbeitszeit-Warnung - August 2021")

    @travel("2021-09-06 12:00")
    @override_settings(
        FEATURES={
            FEATURES.DISABLE_AWT_MONITORING: F.NEVER,
            FEATURES.AWT_WARNING_ALL: F.USER,
            FEATURES.AWT_WARNING_INDIVIDUAL: F.USER,
        }
    )
    def test_awt_warning_failing_mail(self):
        """A failing warning mail doesn't keep the others from being sent"""
        User.objects.update(_features=[])
        for _i in range(2):
            user = factories.UserFactory.create(
                _features=[FEATURES.AWT_WARNING_ALL, FEATURES.AWT_WARNING_INDIVIDUAL]
            )
            factories.YearFactory.create(working_time_model=user.working_time_model)
            Employment.objects.create(
                user=user,
                percentage=100,
                vacation_weeks=5,
                date_from=dt.date(2018, 1, 1),
                date_until=dt.date.max,
            )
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
            annual_working_time_warnings_mails()
        # The mail to all failed, the individual warnings are sent
        self.assertEqual(len(failed[0]), 2)
        self.assertEqual(len(mail.outbox), 2)

    @travel("2021-09-06 12:00")
    @override_settings(FEATURES={FEATURES.DISABLE_AWT_MONITORING: F.NEVER})
    def test_awt_warning_after_leaving(self):
        """People who weren't employed in the reported month get no warning,
        their balance doesn't change anymore"""
        user = factories.UserFactory.create()
        factories.YearFactory.create(working_time_model=user.working_time_model)
        Employment.objects.create(
            user=user,
            percentage=100,
            vacation_weeks=5,
            date_from=dt.date(2021, 1, 1),
            date_until=dt.date(2021, 3, 31),
        )
        self.assertEqual(annual_working_time_warnings()["warnings"], [])

    def test_holiday_deduction(self):
        """Holidays on weekdays reduce target; weekends and totals are correct"""
        year = factories.YearFactory.create(year=2018)
        user = factories.UserFactory.create(working_time_model=year.working_time_model)
        Employment.objects.create(
            user=user, date_from=dt.date(2018, 1, 1), percentage=100, vacation_weeks=5
        )
        wtm = year.working_time_model
        # Tuesday — counts as 1 full public holiday day
        Holiday.objects.create(
            working_time_model=wtm,
            date=dt.date(2018, 1, 2),
            name="Public",
            fraction=Decimal(1),
            kind=Holiday.Kind.PUBLIC,
        )
        # Wednesday — counts as 0.5 company holiday day
        Holiday.objects.create(
            working_time_model=wtm,
            date=dt.date(2018, 1, 3),
            name="Company",
            fraction=Decimal("0.5"),
            kind=Holiday.Kind.COMPANY,
        )
        # Saturday — must not count
        Holiday.objects.create(
            working_time_model=wtm,
            date=dt.date(2018, 1, 6),
            name="Weekend",
            fraction=Decimal(1),
            kind=Holiday.Kind.PUBLIC,
        )

        awt = annual_working_time(2018, users=[user])["statistics"][0]

        # target_days is the raw Year.months sum, unchanged by holidays
        self.assertAlmostEqual(awt["totals"]["target_days"], Decimal(360))
        # holiday totals only count weekday holidays
        self.assertAlmostEqual(awt["totals"]["holiday_public"], Decimal(1))
        self.assertAlmostEqual(awt["totals"]["holiday_company"], Decimal("0.5"))
        # target hours: January reduced by 1.5 days, 11 months untouched
        # (30 - 1.5) * 8 + 11 * 30 * 8 = 228 + 2640 = 2868
        self.assertAlmostEqual(awt["totals"]["target"], Decimal(2868))

    def test_holidays_outside_employment(self):
        """Holidays only count inside employments, across gaps and partial months"""
        year = factories.YearFactory.create(year=2018)
        user = factories.UserFactory.create(working_time_model=year.working_time_model)
        # Two consecutive employments, a gap in July, and a final employment
        # ending in the middle of September.
        Employment.objects.create(
            user=user,
            date_from=dt.date(2018, 1, 1),
            date_until=dt.date(2018, 3, 31),
            percentage=100,
            vacation_weeks=5,
        )
        Employment.objects.create(
            user=user,
            date_from=dt.date(2018, 4, 1),
            date_until=dt.date(2018, 6, 30),
            percentage=80,
            vacation_weeks=5,
        )
        Employment.objects.create(
            user=user,
            date_from=dt.date(2018, 8, 1),
            date_until=dt.date(2018, 9, 15),
            percentage=50,
            vacation_weeks=5,
        )
        wtm = year.working_time_model
        for date, name, kind in [
            # Inside the first employment
            (dt.date(2018, 1, 2), "Tuesday", Holiday.Kind.PUBLIC),
            # Inside the second employment, the day after the first ended
            (dt.date(2018, 4, 2), "Monday", Holiday.Kind.PUBLIC),
            # Inside the gap between the second and the third employment
            (dt.date(2018, 7, 2), "Monday", Holiday.Kind.PUBLIC),
            # Inside the third employment, on its first day
            (dt.date(2018, 8, 1), "Wednesday", Holiday.Kind.PUBLIC),
            # Same month as the end of the third employment, but after it
            (dt.date(2018, 9, 20), "Thursday", Holiday.Kind.PUBLIC),
        ]:
            Holiday.objects.create(
                working_time_model=wtm,
                date=date,
                name=name,
                fraction=Decimal(1),
                kind=kind,
            )
        # Half a company holiday inside the second employment, one inside the gap
        Holiday.objects.create(
            working_time_model=wtm,
            date=dt.date(2018, 5, 2),
            name="Company",
            fraction=Decimal("0.5"),
            kind=Holiday.Kind.COMPANY,
        )
        Holiday.objects.create(
            working_time_model=wtm,
            date=dt.date(2018, 7, 3),
            name="Company in the gap",
            fraction=Decimal(1),
            kind=Holiday.Kind.COMPANY,
        )

        awt = annual_working_time(2018, users=[user])["statistics"][0]

        self.assertEqual(
            awt["months"]["holiday_public"],
            [Decimal(1), Z1, Z1, Decimal(1), Z1, Z1, Z1, Decimal(1), Z1, Z1, Z1, Z1],
        )
        self.assertEqual(
            awt["months"]["holiday_company"],
            [Z1, Z1, Z1, Z1, Decimal("0.5"), Z1, Z1, Z1, Z1, Z1, Z1, Z1],
        )
        self.assertAlmostEqual(awt["totals"]["holiday_public"], Decimal(3))
        self.assertAlmostEqual(awt["totals"]["holiday_company"], Decimal("0.5"))

        # target hours, with 30 target days per month and 8 hours per day:
        # 100%: (30 - 1) * 8 + 2 * 30 * 8 = 712
        #  80%: ((30 - 1) + (30 - 0.5) + 30) * 0.8 * 8 = 566.4
        #  50%: ((30 - 1) + 30 * 15/30) * 0.5 * 8 = 176
        self.assertAlmostEqual(awt["totals"]["target"], Decimal("1454.4"))

    def test_is_previous_month_locked_starting_today(self):
        """Examples of is_previous_month_locked_starting_today"""
        with travel(dt.date(2021, 1, 1)):
            self.assertTrue(is_previous_month_locked_starting_today())
        with travel(dt.date(2021, 1, 4)):  # Monday
            self.assertFalse(is_previous_month_locked_starting_today())
        with travel(dt.date(2021, 8, 2)):
            self.assertTrue(is_previous_month_locked_starting_today())
        with travel(dt.date(2021, 9, 6)):
            self.assertTrue(is_previous_month_locked_starting_today())
        with travel(dt.date(2021, 10, 4)):
            self.assertTrue(is_previous_month_locked_starting_today())
        with travel(dt.date(2021, 10, 5)):
            self.assertFalse(is_previous_month_locked_starting_today())
        with travel(dt.date(2021, 10, 11)):
            self.assertFalse(is_previous_month_locked_starting_today())

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_sickness_is_private(self):
        """Everyone sees that someone is sick, but only the absent person and
        people administrating personnel see the description"""
        user = factories.UserFactory.create()
        absence = Absence.objects.create(
            user=user,
            starts_on=dt.date.today(),
            days=1,
            description="Flu",
            reason=Absence.SICKNESS,
        )
        colleague = factories.UserFactory.create()
        hr = factories.UserFactory.create()
        hr._features.append(FEATURES.PERSONNEL_ADMINISTRATION)
        hr.save()

        def visible(viewer, url, text="Flu"):
            self.client.force_login(viewer)
            response = self.client.get(url, headers=MODAL)
            self.assertEqual(response.status_code, 200)
            return text in response.content.decode()

        for url in [
            absence.urls["detail"],
            "/absences/",
            "/report/absence-calendar/",
            "/api/absences/",
        ]:
            with self.subTest(url=url):
                self.assertTrue(visible(user, url))
                self.assertTrue(visible(hr, url))
                self.assertFalse(visible(colleague, url))
                # The reason and its color aren't private
                self.assertTrue(visible(colleague, url, "ickness"))
        for url in [absence.urls["detail"], "/absences/"]:
            with self.subTest(url=url):
                self.assertTrue(visible(colleague, url, "wb-absence--sickness"))

        # Filtering by the reason is complete
        link = f'href="{absence.urls["detail"]}"'
        self.assertTrue(visible(colleague, "/absences/?reason=sickness", link))
        self.assertTrue(
            visible(colleague, "/api/absences/?reason=sickness", user.get_short_name())
        )

        # History and the annual working time report
        history = f"/history/awt_absence/id/{absence.pk}/"
        self.assertFalse(visible(colleague, history))
        self.assertTrue(visible(hr, history))
        report = f"/report/annual-working-time/?user={user.pk}"
        self.assertFalse(visible(colleague, report, user.get_full_name()))
        self.assertTrue(visible(hr, report, user.get_full_name()))

        self.client.force_login(colleague)
        response = self.client.get(absence.urls["update"])
        self.assertRedirects(
            response, absence.urls["detail"], fetch_redirect_response=False
        )

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_corrections_are_private(self):
        """Working time corrections are only visible to the absent person and
        people administrating personnel"""
        user = factories.UserFactory.create()
        absence = Absence.objects.create(
            user=user,
            starts_on=dt.date.today(),
            days=-3,
            description="Overtime paid out",
            reason=Absence.CORRECTION,
        )
        colleague = factories.UserFactory.create()
        hr = factories.UserFactory.create()
        hr._features.append(FEATURES.PERSONNEL_ADMINISTRATION)
        hr.save()

        def visible(viewer, url, text="Overtime paid out"):
            self.client.force_login(viewer)
            response = self.client.get(url, headers=MODAL)
            if response.status_code == 404:
                return False
            self.assertEqual(response.status_code, 200)
            return text in response.content.decode()

        for url in [
            absence.urls["detail"],
            "/absences/",
            "/absences/?reason=correction",
            "/api/absences/",
            "/api/absences/?reason=correction",
        ]:
            with self.subTest(url=url):
                self.assertTrue(visible(user, url))
                self.assertTrue(visible(hr, url))
                self.assertFalse(visible(colleague, url))

        # They aren't absences anyone plans around, the calendar leaves them
        # out for everyone (also in its legend)
        for viewer in [user, hr]:
            self.assertFalse(visible(viewer, "/report/absence-calendar/"))
            self.assertFalse(
                visible(viewer, "/report/absence-calendar/", "Working time correction")
            )

        # Also in the history of the absence and of the user's absences
        for url in [
            f"/history/awt_absence/id/{absence.pk}/",
            f"/history/awt_absence/user_id/{user.pk}/",
        ]:
            with self.subTest(url=url):
                text = "Working time correction"
                self.assertTrue(visible(user, url, text))
                self.assertTrue(visible(hr, url, text))
                self.assertFalse(visible(colleague, url, text))

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_changed_into_correction_history(self):
        """Absences which became working time corrections are hidden in the
        history of others completely, also their versions before, also once
        deleted"""
        user = factories.UserFactory.create()
        absence = Absence.objects.create(
            user=user,
            starts_on=dt.date(2026, 3, 2),
            days=7,
            description="Skiferien",
            reason=Absence.VACATION,
        )
        absence.reason = Absence.CORRECTION
        absence.save()
        colleague = factories.UserFactory.create()
        self.client.force_login(colleague)

        response = self.client.get(f"/history/awt_absence/user_id/{user.pk}/")
        self.assertNotContains(response, f"awt_absence {absence.pk}")
        pk = absence.pk
        absence.delete()
        response = self.client.get(f"/history/awt_absence/id/{pk}/")
        self.assertNotContains(response, f"awt_absence {pk}", status_code=200)

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_everyone_sees_the_summary(self):
        """Everyone sees balances, vacations and planned absences of everyone,
        but neither sickness days nor the details of others"""
        user = factories.UserFactory.create()
        factories.YearFactory.create(working_time_model=user.working_time_model)
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2020, 1, 1))
        colleague = factories.UserFactory.create()
        hr = factories.UserFactory.create()
        hr._features.append(FEATURES.PERSONNEL_ADMINISTRATION)
        hr.save()

        overview = "/report/annual-working-time/?user=active"
        self.client.force_login(colleague)
        response = self.client.get(overview)
        self.assertContains(response, user.get_full_name())
        self.assertContains(response, "Other planned absences")
        self.assertNotContains(response, "Sickness days")
        self.assertNotContains(response, f"user={user.pk}")
        self.assertNotContains(response, "export=pdf")
        response = self.client.get(f"{overview}&export=pdf")
        self.assertEqual(response.status_code, 302)

        self.client.force_login(hr)
        response = self.client.get(overview)
        self.assertContains(response, "Sickness days")
        self.assertContains(response, f"user={user.pk}")
        response = self.client.get(f"{overview}&export=pdf")
        self.assertEqual(response.status_code, 200)

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_summary_of_older_years(self):
        """The summary of everyone goes back one year, it helps with
        planning; personnel administration sees all years"""
        this_year = dt.date.today().year
        colleague = factories.UserFactory.create()
        hr = factories.UserFactory.create()
        hr._features.append(FEATURES.PERSONNEL_ADMINISTRATION)
        hr.save()

        overview = "/report/annual-working-time/?user=active&year={}"
        self.client.force_login(colleague)
        response = self.client.get(overview.format(this_year - 1))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "active users")
        response = self.client.get(overview.format(this_year - 2))
        self.assertRedirects(
            response, f"/report/annual-working-time/?year={this_year - 2}"
        )
        response = self.client.get(f"/report/annual-working-time/?year={this_year - 2}")
        self.assertNotContains(response, "user=active")

        self.client.force_login(hr)
        response = self.client.get(overview.format(this_year - 2))
        self.assertEqual(response.status_code, 200)

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_sickness_description_when_changing_the_reason(self):
        """Changing the reason of a sickness absence with a description is an
        error: the description would become visible to everyone. A new
        absence without the description replaces it."""
        absence = factories.AbsenceFactory.create(
            starts_on=weekday(),
            reason=Absence.SICKNESS,
            description="Doctor's appointment",
        )
        headers = MODAL
        data = {
            "modal-user": absence.user.pk,
            "modal-starts_on": absence.starts_on.isoformat(),
            "modal-days": 1,
            "modal-description": "Doctor's appointment",
            "modal-reason": "paid",
        }

        self.client.force_login(absence.user)
        response = self.client.post(absence.urls["update"], data, headers=headers)
        self.assertContains(response, "would become visible to everyone")
        replace_url = (
            Absence.urls["create"]
            + f"?user={absence.user.pk}&amp;starts_on={absence.starts_on.isoformat()}"
            + f"&amp;days=1&amp;reason=paid&amp;replaces={absence.pk}"
        )
        self.assertContains(response, f'href="{replace_url}"')
        absence.refresh_from_db()
        self.assertEqual(absence.reason, Absence.SICKNESS)

        # The new absence starts without the description
        replace_url = replace_url.replace("&amp;", "&")
        response = self.client.get(replace_url, headers=headers)
        self.assertContains(response, '<option value="paid" selected>')
        self.assertNotContains(response, "Doctor&#x27;s appointment")

        # Others may not replace it
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            replace_url, data | {"modal-description": ""}, headers=headers
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Absence.objects.filter(pk=absence.pk).exists())

        self.client.force_login(absence.user)
        response = self.client.post(
            replace_url, data | {"modal-description": ""}, headers=headers
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(Absence.objects.filter(pk=absence.pk).exists())
        replacement = Absence.objects.get()
        self.assertEqual(
            (replacement.user, replacement.reason, replacement.days),
            (absence.user, "paid", 1),
        )

        # Clearing the description while changing the reason is fine
        sick = factories.AbsenceFactory.create(
            user=absence.user, reason=Absence.SICKNESS, description="Flu"
        )
        response = self.client.post(
            sick.urls["update"],
            data | {"modal-description": "", "modal-days": 1},
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_absence_without_description(self):
        """Descriptions are optional"""
        absence = Absence.objects.create(
            user=factories.UserFactory.create(),
            starts_on=dt.date.today(),
            days=1,
            reason=Absence.VACATION,
        )
        self.assertEqual(
            str(absence),
            f"Absence {absence.pretty_period} ({absence.user.get_short_name()})",
        )

    def test_clear_sickness_descriptions(self):
        """Descriptions of old sickness absences are cleared, their history too"""
        kwargs = {"user": factories.UserFactory.create(), "days": 1}
        old = Absence.objects.create(
            starts_on=in_days(-1200),
            reason=Absence.SICKNESS,
            description="Flu",
            **kwargs,
        )
        recent = Absence.objects.create(
            starts_on=in_days(-800),
            reason=Absence.SICKNESS,
            description="Cold",
            **kwargs,
        )
        vacation = Absence.objects.create(
            starts_on=in_days(-1200),
            reason=Absence.VACATION,
            description="Beach",
            **kwargs,
        )

        clear_sickness_descriptions()

        old.refresh_from_db()
        recent.refresh_from_db()
        vacation.refresh_from_db()
        self.assertEqual(old.description, "")
        self.assertEqual(recent.description, "Cold")
        self.assertEqual(vacation.description, "Beach")
        actions = LoggedAction.objects.for_model(Absence)
        self.assertFalse(actions.with_data(id=old.pk).exists())
        self.assertTrue(actions.with_data(id=recent.pk).exists())

    @override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
    def test_paid_leave_confirmation(self):
        """Paid leave entered by others counts, but is confirmed by people
        administrating personnel"""
        user = factories.UserFactory.create()
        hr = factories.UserFactory.create()
        hr._features.append(FEATURES.PERSONNEL_ADMINISTRATION)
        hr.save()

        def create(by, reason=Absence.PAID):
            self.client.force_login(by)
            response = self.client.post(
                Absence.urls["create"],
                {
                    "modal-user": user.pk,
                    "modal-starts_on": weekday().isoformat(),
                    "modal-days": 1,
                    "modal-reason": reason,
                    WarningsForm.ignore_warnings_id: "absence-of-others",
                },
                headers=MODAL,
            )
            self.assertEqual(response.headers.get("HX-Refresh"), "true")
            return Absence.objects.latest("pk")

        absence = create(user)
        self.assertTrue(absence.needs_confirmation)
        self.assertEqual(list(Absence.objects.unconfirmed()), [absence])
        self.assertFalse(create(user, Absence.VACATION).needs_confirmation)
        self.assertFalse(create(hr).needs_confirmation)

        # Only people administrating personnel confirm
        self.client.force_login(user)
        self.client.post(absence.urls["confirm"])
        absence.refresh_from_db()
        self.assertTrue(absence.needs_confirmation)

        self.client.force_login(hr)
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(response, "Unconfirmed paid leave")
        # Confirmed in the modal, the page behind it reloads
        response = self.client.post(absence.urls["confirm"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        absence.refresh_from_db()
        self.assertFalse(absence.needs_confirmation)
        self.assertEqual(absence.confirmed_by, hr)

        # Changes by others need another confirmation
        self.client.force_login(user)
        response = self.client.post(
            absence.urls["update"],
            {
                "modal-user": user.pk,
                "modal-starts_on": weekday().isoformat(),
                "modal-days": "0.5",
                "modal-reason": Absence.PAID,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        absence.refresh_from_db()
        self.assertTrue(absence.needs_confirmation)

        # Editing doesn't confirm, not even by people administrating personnel
        self.client.force_login(hr)
        response = self.client.post(
            absence.urls["update"],
            {
                "modal-user": user.pk,
                "modal-starts_on": weekday().isoformat(),
                "modal-days": "0.5",
                "modal-reason": Absence.PAID,
                "modal-description": "Typo fixed",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        absence.refresh_from_db()
        self.assertEqual(absence.description, "Typo fixed")
        self.assertTrue(absence.needs_confirmation)

    def test_weekend_absence_across_month_end_counts_in_its_start_month(self):
        """An absence only on a weekend isn't split between months"""
        year = factories.YearFactory.create(year=2018)
        user = factories.UserFactory.create(working_time_model=year.working_time_model)
        Employment.objects.create(
            user=user, date_from=dt.date(2018, 1, 1), percentage=100, vacation_weeks=5
        )
        user.absences.create(
            starts_on=dt.date(2018, 3, 31),  # Saturday
            ends_on=dt.date(2018, 4, 1),
            days=1,
            reason="vacation",
        )

        awt = annual_working_time(2018, users=[user])["statistics"][0]
        self.assertEqual(awt["months"]["absence_vacation"][2:4], [1, 0])

    def test_other_absences_in_the_working_time_chart(self):
        """Absences which aren't working time are split between months like
        the others and shown hatched in the chart, without changing the
        balance"""
        from workbench.awt.charts import working_time_chart

        year = factories.YearFactory.create(year=2018)
        user = factories.UserFactory.create(working_time_model=year.working_time_model)
        Employment.objects.create(
            user=user, date_from=dt.date(2018, 1, 1), percentage=100, vacation_weeks=5
        )
        before = annual_working_time(2018, users=[user])["statistics"][0]
        self.assertIsNone(
            next(
                (bar for bar in working_time_chart(before)["bars"] if bar["hatched"]),
                None,
            )
        )

        user.absences.create(
            starts_on=dt.date(2018, 4, 21),
            ends_on=dt.date(2018, 5, 10),
            days=10,
            reason=Absence.OTHER,
        )
        awt = annual_working_time(2018, users=[user])["statistics"][0]
        # 10 of 20 calendar days in April
        self.assertEqual(awt["months"]["absence_other"][3:5], [5, 5])
        self.assertEqual(awt["totals"]["balance"], before["totals"]["balance"])

        chart = working_time_chart(awt)
        self.assertEqual([bar["hatched"] for bar in chart["bars"]], [False, True])
        self.assertEqual(
            [item["kind"] for item in chart["legend"]], ["bar", "hatched", "line"]
        )
        self.assertIn(
            "Other absences (no working time): 40.0h", chart["columns"][3]["title"]
        )

    def test_vacation_days_taken_corrected(self):
        """Vacation beyond the available days doesn't count as taken"""
        year = factories.YearFactory.create(year=2018)
        user = factories.UserFactory.create(working_time_model=year.working_time_model)
        Employment.objects.create(
            user=user, date_from=dt.date(2018, 1, 1), percentage=100, vacation_weeks=5
        )
        user.absences.create(starts_on=dt.date(2018, 4, 2), days=30, reason="vacation")

        data = annual_working_time(2018, users=[user])
        self.assertAlmostEqual(
            data["statistics"][0]["totals"]["vacation_days_correction"], -5
        )
        self.assertAlmostEqual(data["overall"]["absence_vacation"], 25)

    def test_weekend_absence_counts_on_its_start_day(self):
        """An absence only on a weekend counts where it starts, like in
        squeeze and the planning"""
        user = factories.UserFactory.create()
        absence = user.absences.create(
            starts_on=dt.date(2018, 4, 7),  # Saturday
            ends_on=dt.date(2018, 4, 8),
            days=Decimal(1),
            reason="vacation",
        )
        absence.refresh_from_db()
        taken, planned = days_taken_and_planned([absence], today=dt.date(2018, 4, 7))
        self.assertEqual((taken, planned), (1, 0))

    def test_holidays_on_the_same_day(self):
        """A public and a company holiday on the same day count once"""
        year = factories.YearFactory.create(year=2018)
        user = factories.UserFactory.create(working_time_model=year.working_time_model)
        Employment.objects.create(
            user=user, date_from=dt.date(2018, 1, 1), percentage=100, vacation_weeks=5
        )
        for kind in [Holiday.Kind.PUBLIC, Holiday.Kind.COMPANY]:
            Holiday.objects.create(
                working_time_model=year.working_time_model,
                date=dt.date(2018, 1, 2),
                name=kind,
                fraction=Decimal(1),
                kind=kind,
            )

        awt = annual_working_time(2018, users=[user])["statistics"][0]
        self.assertAlmostEqual(
            awt["totals"]["holiday_public"] + awt["totals"]["holiday_company"], 1
        )
        self.assertAlmostEqual(awt["totals"]["target"], (360 - 1) * 8)

    def test_pdf_without_configured_year(self):
        """Exporting the annual working time without data doesn't crash"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.get("/report/annual-working-time/?export=pdf&year=2018")
        self.assertRedirects(response, "/report/annual-working-time/?year=2018")


@override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
class AbsenceChangesByOthersTest(TestCase):
    def test_changes_by_others_mail(self):
        """The weekly mail to personnel administration lists absences others
        entered, changed or deleted, except for working time corrections"""
        admin = factories.UserFactory.create(
            _features=[FEATURES.PERSONNEL_ADMINISTRATION]
        )
        colleague = factories.UserFactory.create()
        person = factories.UserFactory.create()
        next_monday = in_days(7 - dt.date.today().weekday())

        set_user_name(person)
        factories.AbsenceFactory.create(user=person, starts_on=dt.date(2026, 3, 2))
        changed = factories.AbsenceFactory.create(
            user=person, starts_on=dt.date(2026, 4, 6)
        )
        text_only = factories.AbsenceFactory.create(
            user=person, starts_on=dt.date(2026, 5, 4)
        )
        deleted = factories.AbsenceFactory.create(
            user=person, starts_on=dt.date(2026, 6, 1)
        )

        set_user_name(colleague)
        changed.days = 2
        changed.save()
        text_only.description = "Secret"
        text_only.save()
        deleted.delete()
        factories.AbsenceFactory.create(
            user=person,
            starts_on=dt.date(2026, 7, 6),
            reason=Absence.PAID,
            description="Secret too",
        )
        factories.AbsenceFactory.create(
            user=person, starts_on=dt.date(2026, 8, 3), reason=Absence.CORRECTION
        )
        # Entered for someone else by mistake and taken over right away
        mistake = factories.AbsenceFactory.create(
            user=person, starts_on=dt.date(2026, 9, 7)
        )
        mistake.user = colleague
        mistake.save()

        changes_by_others_mails(today=next_monday)
        [message] = mail.outbox
        self.assertEqual(message.to, [admin.email])
        body = message.body
        self.assertNotIn("02.03.2026", body)  # Entered by the person
        self.assertIn("06.04.2026", body)
        self.assertIn("1.00d → 2.00d", body)
        self.assertNotIn("04.05.2026", body)  # Only the description changed
        self.assertIn("01.06.2026", body)
        self.assertIn("06.07.2026", body)
        self.assertIn("Paid leave", body)
        self.assertNotIn("03.08.2026", body)  # Working time correction
        self.assertNotIn("07.09.2026", body)  # The colleague's own absence
        self.assertNotIn("Secret", body)
        html = html_mail(message)
        self.assertIn("1.00d → 2.00d", html)
        self.assertNotIn("Secret", html)

    def test_changes_by_others_moved_and_reason(self):
        """Moving an absence of a single day is listed once, changing its
        reason doesn't add whether it's vacation (follows from the reason)"""
        factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        person = factories.UserFactory.create()
        set_user_name(person)
        absence = factories.AbsenceFactory.create(
            user=person, starts_on=dt.date(2026, 4, 6)
        )
        set_user_name(factories.UserFactory.create())
        absence.starts_on = dt.date(2026, 6, 1)
        absence.reason = Absence.SICKNESS
        absence.save()

        changes_by_others_mails(today=in_days(7 - dt.date.today().weekday()))
        [message] = mail.outbox
        self.assertEqual(message.body.count("06.04.2026 → 01.06.2026"), 1)
        self.assertIn("vacation → sickness", message.body)
        self.assertNotIn("is vacation", message.body)

    def test_changes_by_others_mail_to_everyone(self):
        """Each recipient gets the mail in their language, the changes don't
        depend on the recipient (nothing to send for one is nothing for all)"""
        german = factories.UserFactory.create(
            _features=[FEATURES.PERSONNEL_ADMINISTRATION], language="de"
        )
        english = factories.UserFactory.create(
            _features=[FEATURES.PERSONNEL_ADMINISTRATION], language="en"
        )
        set_user_name(factories.UserFactory.create())
        factories.AbsenceFactory.create(
            user=factories.UserFactory.create(), starts_on=dt.date(2026, 3, 2)
        )

        changes_by_others_mails(today=in_days(7 - dt.date.today().weekday()))
        self.assertEqual(
            sorted(message.to for message in mail.outbox),
            sorted([[german.email], [english.email]]),
        )

    def test_changes_by_others_failing_mail(self):
        """A failing mail doesn't keep the others from being sent"""
        for _i in range(2):
            factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        colleague = factories.UserFactory.create()
        set_user_name(colleague)
        factories.AbsenceFactory.create(
            user=factories.UserFactory.create(), starts_on=dt.date(2026, 3, 2)
        )
        send = EmailMessage.send
        failed = []

        def fail_for_failed(message, *args, **kwargs):
            if not failed:
                failed.append(message.to)
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            mock.patch.object(EmailMessage, "send", fail_for_failed),
            self.assertRaises(OSError),
        ):
            changes_by_others_mails(today=in_days(7 - dt.date.today().weekday()))
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotEqual(mail.outbox[0].to, failed[0])

    def test_no_absences_of_anonymized_users(self):
        """Anonymized users can't get absences, the annual working time
        leaves them out"""
        hr = factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        anonymized = factories.UserFactory.create(is_active=False)
        User.objects.filter(pk=anonymized.pk).update(anonymized_on=dt.date.today())
        self.client.force_login(hr)
        response = self.client.post(
            "/absences/create/",
            {
                "modal-user": anonymized.pk,
                "modal-starts_on": weekday().isoformat(),
                "modal-days": "1",
                "modal-reason": "vacation",
                WarningsForm.ignore_warnings_id: "absence-of-others",
            },
            headers=MODAL,
        )
        self.assertContains(response, "Select a valid choice")
        self.assertFalse(Absence.objects.exists())

    def test_warning_changing_absences_of_others(self):
        """Changing someone else's absence warns that personnel administration
        is informed, except for working time corrections"""
        hr = factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        absence = factories.AbsenceFactory.create(starts_on=weekday())
        headers = MODAL
        data = {
            "modal-user": absence.user_id,
            "modal-starts_on": absence.starts_on.isoformat(),
            "modal-days": "0.5",
            "modal-reason": "vacation",
        }
        self.client.force_login(hr)

        response = self.client.post(absence.urls["update"], data, headers=headers)
        self.assertContains(response, "absence-of-others")

        response = self.client.post(
            absence.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "absence-of-others"},
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.post(
            "/absences/create/",
            data | {"modal-reason": "correction", "modal-days": "-1"},
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.get(absence.urls["delete"], headers=headers)
        self.assertContains(response, "alert-warning")

        self.client.force_login(absence.user)
        response = self.client.get(absence.urls["delete"], headers=headers)
        self.assertNotContains(response, "alert-warning")

    def test_holidays_and_employments_check_absences(self):
        """Holidays and employments saved afterwards warn about absences
        whose days the target counts differently now"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2026, 1, 1))
        absence = factories.AbsenceFactory.create(
            user=user,
            reason=Absence.SICKNESS,
            starts_on=dt.date(2026, 11, 2),
            ends_on=dt.date(2026, 11, 6),
            days=5,
        )
        admin = factories.UserFactory.create(is_admin=True)
        self.client.force_login(admin)

        response = self.client.post(
            "/admin/awt/holiday/add/",
            {
                "working_time_model": user.working_time_model_id,
                "date": "2026-11-04",
                "name": "Bridge day",
                "fraction": "1",
                "kind": "company",
            },
            follow=True,
        )
        self.assertContains(response, str(absence))
        self.assertContains(response, "5.00 days, the target counts 4.00")

        employment = user.employments.get()
        response = self.client.post(
            f"/admin/awt/employment/{employment.pk}/change/",
            {
                "user": user.pk,
                "date_from": "2026-01-01",
                "date_until": dt.date.max.isoformat(),
                "percentage": "50",
                "vacation_weeks": "5",
                "notes": "",
            },
            follow=True,
        )
        self.assertContains(response, "5.00 days, the target counts 2.00")

        # Absences ending up outside all employments, e.g. vacation entered
        # after the last day of someone leaving
        response = self.client.post(
            f"/admin/awt/employment/{employment.pk}/change/",
            {
                "user": user.pk,
                "date_from": "2026-01-01",
                "date_until": "2026-10-30",
                "percentage": "50",
                "vacation_weeks": "5",
                "notes": "",
            },
            follow=True,
        )
        self.assertContains(response, str(absence))
        self.assertContains(response, "outside employments now")

    def test_deleting_employments_warns_about_gaps(self):
        """Deleting an employment which cut the previous one off warns that
        the previous one isn't extended"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2026, 1, 1))
        later = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 7, 1), percentage=50
        )
        admin = factories.UserFactory.create(is_admin=True)
        self.client.force_login(admin)

        response = self.client.post(
            f"/admin/awt/employment/{later.pk}/delete/", {"post": "yes"}, follow=True
        )
        self.assertContains(response, "The employment 01.01.2026 - 30.06.2026 of")
        self.assertContains(response, "isn&#x27;t extended")

        # Deleting the last one doesn't
        response = self.client.post(
            f"/admin/awt/employment/{user.employments.get().pk}/delete/",
            {"post": "yes"},
            follow=True,
        )
        self.assertNotContains(response, "isn&#x27;t extended")

    def test_moving_employments_warns_about_gaps(self):
        """Moving the start of an employment which cut the previous one off
        later warns that the previous one isn't extended"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2026, 1, 1))
        later = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 7, 1), percentage=50
        )
        admin = factories.UserFactory.create(is_admin=True)
        self.client.force_login(admin)

        data = {
            "user": user.pk,
            "date_from": "2026-08-01",
            "date_until": later.date_until.isoformat(),
            "percentage": "50",
            "vacation_weeks": "5",
            "notes": "",
        }
        response = self.client.post(
            f"/admin/awt/employment/{later.pk}/change/", data, follow=True
        )
        self.assertContains(response, "The employment 01.01.2026 - 30.06.2026 of")
        self.assertContains(response, "isn&#x27;t extended")

    def test_adding_employments_in_user_admin_at_once(self):
        """Employments added in one submit of the user's page don't overlap,
        whatever their order"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2026, 1, 1))
        self.client.force_login(factories.UserFactory.create(is_admin=True))
        url = f"/admin/accounts/user/{user.pk}/change/"
        response = self.client.get(url)
        data = {
            key: value
            for key, value in response.context["adminform"].form.initial.items()
            if value is not None and not isinstance(value, (list, tuple))
        }
        for inline in response.context["inline_admin_formsets"]:
            formset = inline.formset
            total = formset.total_form_count()
            data[f"{formset.prefix}-INITIAL_FORMS"] = formset.initial_form_count()
            for form in formset.initial_forms:
                for name in form.fields:
                    value = form[name].value()
                    if value is not None:
                        data[form.add_prefix(name)] = value
            if formset.model is Employment:
                # The later one first
                for index, date_from in enumerate(["2026-10-01", "2026-07-01"]):
                    prefix = f"{formset.prefix}-{total + index}"
                    data |= {
                        f"{prefix}-user": user.pk,
                        f"{prefix}-date_from": date_from,
                        f"{prefix}-date_until": "9999-12-31",
                        f"{prefix}-percentage": "80",
                        f"{prefix}-vacation_weeks": "5",
                        f"{prefix}-notes": "",
                    }
                total += 2
            data[f"{formset.prefix}-TOTAL_FORMS"] = total

        self.client.post(url, data)
        self.assertEqual(
            [
                (e.date_from, e.date_until)
                for e in user.employments.order_by("date_from")
            ],
            [
                (dt.date(2026, 1, 1), dt.date(2026, 6, 30)),
                (dt.date(2026, 7, 1), dt.date(2026, 9, 30)),
                (dt.date(2026, 10, 1), dt.date.max),
            ],
        )

    def test_moving_boundary_in_user_admin_at_once(self):
        """The end of an employment and the start of the next one move later
        in one submit of the user's page, the overlap check sees both"""
        user = factories.UserFactory.create()
        first = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), date_until=dt.date(2025, 12, 31)
        )
        second = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 1, 1), percentage=50
        )
        self.client.force_login(factories.UserFactory.create(is_admin=True))
        url = f"/admin/accounts/user/{user.pk}/change/"
        response = self.client.get(url)
        data = {
            key: value
            for key, value in response.context["adminform"].form.initial.items()
            if value is not None and not isinstance(value, (list, tuple))
        }
        prefixes = {}
        for inline in response.context["inline_admin_formsets"]:
            formset = inline.formset
            data[f"{formset.prefix}-TOTAL_FORMS"] = formset.total_form_count()
            data[f"{formset.prefix}-INITIAL_FORMS"] = formset.initial_form_count()
            for form in formset.initial_forms:
                for name in form.fields:
                    if (value := form[name].value()) is not None:
                        data[form.add_prefix(name)] = value
                if formset.model is Employment:
                    prefixes[form.instance] = form.add_prefix

        response = self.client.post(
            url,
            data
            | {
                prefixes[first]("date_until"): "2026-02-28",
                prefixes[second]("date_from"): "2026-03-01",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            [
                (e.date_from, e.date_until)
                for e in user.employments.order_by("date_from")
            ],
            [
                (dt.date(2020, 1, 1), dt.date(2026, 2, 28)),
                (dt.date(2026, 3, 1), dt.date.max),
            ],
        )

        # Still refused when the next one doesn't move along
        response = self.client.post(
            url,
            data
            | {
                prefixes[first]("date_until"): "2026-04-30",
                prefixes[second]("date_from"): "2026-03-01",
            },
        )
        self.assertContains(response, "overlaps the one starting on 01.03.2026")

        # Moving only the next start earlier: the edited one wins and cuts the
        # previous one off, like everywhere else
        response = self.client.post(
            url,
            data
            | {
                prefixes[first]("date_until"): "2026-02-28",
                prefixes[second]("date_from"): "2026-02-01",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            [
                (e.date_from, e.date_until)
                for e in user.employments.order_by("date_from")
            ],
            [
                (dt.date(2020, 1, 1), dt.date(2026, 1, 31)),
                (dt.date(2026, 2, 1), dt.date.max),
            ],
        )

    def test_moving_employments_in_user_admin_warns_about_gaps(self):
        """Moving the start of an employment later in the user's page warns
        like the employment's page"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2026, 1, 1))
        later = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 7, 1), percentage=50
        )
        self.client.force_login(factories.UserFactory.create(is_admin=True))
        url = f"/admin/accounts/user/{user.pk}/change/"
        response = self.client.get(url)
        data = {
            key: value
            for key, value in response.context["adminform"].form.initial.items()
            if value is not None and not isinstance(value, (list, tuple))
        }
        for inline in response.context["inline_admin_formsets"]:
            formset = inline.formset
            data[f"{formset.prefix}-TOTAL_FORMS"] = formset.total_form_count()
            data[f"{formset.prefix}-INITIAL_FORMS"] = formset.initial_form_count()
            for form in formset.initial_forms:
                for name in form.fields:
                    value = form[name].value()
                    if value is not None:
                        data[form.add_prefix(name)] = value
                if form.instance == later:
                    data[form.add_prefix("date_from")] = "2026-08-01"

        response = self.client.post(url, data, follow=True)
        later.refresh_from_db()
        self.assertEqual(later.date_from, dt.date(2026, 8, 1))
        self.assertContains(response, "The employment 01.01.2026 - 30.06.2026 of")
        self.assertContains(response, "isn&#x27;t extended")

    @travel("2026-12-09 12:00")
    def test_leaving_warns_about_planned_work(self):
        """Ending an employment or deactivating someone warns about their
        planned work after the last day; nothing is deleted"""
        user = factories.UserFactory.create()
        employment = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 1, 1)
        )
        work = factories.PlannedWorkFactory.create(
            user=user, weeks=[dt.date(2026, 12, 14), dt.date(2027, 1, 11)]
        )
        admin = factories.UserFactory.create(is_admin=True)
        self.client.force_login(admin)

        data = {
            "user": user.pk,
            "date_from": "2026-01-01",
            "date_until": "2026-12-31",
            "percentage": "100",
            "vacation_weeks": "5",
            "notes": "",
        }
        url = f"/admin/awt/employment/{employment.pk}/change/"
        response = self.client.post(url, data, follow=True)
        self.assertContains(response, "has planned work after their last day")
        self.assertContains(response, str(work.project))
        self.assertEqual(len(work.__class__.objects.get(pk=work.pk).weeks), 2)

        # Not when the planned work ends before
        response = self.client.post(
            url, data | {"date_until": "2027-01-31"}, follow=True
        )
        self.assertNotContains(response, "has planned work after their last day")

        # Deactivated users have no work after today
        user.is_active = False
        user.save()
        self.assertEqual(
            planned_work_after_last_day(user), (dt.date(2026, 12, 9), [work])
        )

    def test_working_time_model_change_checks_absences(self):
        """Changing a user's working time model (other holidays) warns about
        their absences too"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2026, 1, 1))
        other = WorkingTimeModel.objects.create(name="Other")
        Holiday.objects.create(
            working_time_model=other, date=dt.date(2026, 11, 4), name="Bridge day"
        )
        absence = factories.AbsenceFactory.create(
            user=user,
            reason=Absence.SICKNESS,
            starts_on=dt.date(2026, 11, 2),
            ends_on=dt.date(2026, 11, 6),
            days=5,
        )
        self.client.force_login(factories.UserFactory.create(is_admin=True))
        url = f"/admin/accounts/user/{user.pk}/change/"
        data = {
            key: value
            for key, value in self.client
            .get(url)
            .context["adminform"]
            .form.initial.items()
            if value is not None and not isinstance(value, (list, tuple))
        }
        response = self.client.get(url)
        formsets = response.context["inline_admin_formsets"]
        for inline in formsets:
            formset = inline.formset
            data[f"{formset.prefix}-TOTAL_FORMS"] = formset.total_form_count()
            data[f"{formset.prefix}-INITIAL_FORMS"] = formset.initial_form_count()
            for form in formset.initial_forms:
                for name in form.fields:
                    value = form[name].value()
                    if value is not None:
                        data[form.add_prefix(name)] = value
        data["working_time_model"] = other.pk
        response = self.client.post(url, data, follow=True)
        user.refresh_from_db()
        self.assertEqual(user.working_time_model, other)
        self.assertContains(response, str(absence))
        self.assertContains(response, "5.00 days, the target counts 4.00")

    def test_absence_warnings_only_about_changes(self):
        """Only absences the change affected are listed, not deliberate
        half days; deleting holidays warns too"""
        user = factories.UserFactory.create()
        employment = factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2021, 1, 1)
        )
        half_day = factories.AbsenceFactory.create(
            user=user, starts_on=dt.date(2021, 5, 3), days=Decimal("0.5")
        )
        holiday = Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=dt.date(2026, 11, 4),
            name="Bridge day",
        )
        absence = factories.AbsenceFactory.create(
            user=user,
            reason=Absence.SICKNESS,
            starts_on=dt.date(2026, 11, 2),
            ends_on=dt.date(2026, 11, 6),
            days=4,
        )
        self.client.force_login(factories.UserFactory.create(is_admin=True))

        response = self.client.post(
            f"/admin/awt/employment/{employment.pk}/change/",
            {
                "user": user.pk,
                "date_from": "2021-01-01",
                "date_until": dt.date.max.isoformat(),
                "percentage": "100",
                "vacation_weeks": "5",
                "notes": "Only the notes",
            },
            follow=True,
        )
        self.assertNotContains(response, str(half_day))
        self.assertNotContains(response, "the target counts")

        response = self.client.post(
            f"/admin/awt/holiday/{holiday.pk}/delete/", {"post": "yes"}, follow=True
        )
        self.assertContains(response, str(absence))
        self.assertContains(response, "4.00 days, the target counts 5.00")
