import datetime as dt
from collections import UserDict, defaultdict
from decimal import ROUND_UP, Decimal

from django.db.models import Q, Sum
from django.db.models.functions import ExtractMonth
from django.utils.datastructures import OrderedSet
from django.utils.translation import gettext as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.awt.models import (
    Absence,
    Employment,
    Holiday,
    VacationDaysOverride,
    Year,
)
from workbench.awt.utils import days_per_month, monthly_days
from workbench.logbook.models import LoggedHours
from workbench.tools.formats import Z1, Z2
from workbench.tools.validation import last_month_range, monday, month_range


class Months(UserDict):
    def __init__(self, *, year, users):
        # UserDict keeps its entries in self.data, which only exists once
        # UserDict.__init__ has run.
        super().__init__()
        self.year = year
        years = list(
            Year.objects.filter(year=year).select_related("working_time_model")
        )
        # Years without a working time per day cannot be used for any
        # calculation (everything would be zero, and dividing by it crashes).
        self.year_by_wtm = {
            y.working_time_model_id: y for y in years if y.working_time_per_day > 0
        }
        misconfigured_by_wtm = {
            y.working_time_model_id: y for y in years if y.working_time_per_day <= 0
        }
        self.users = users
        self.users_to_wtm = {user.id: user.working_time_model_id for user in users}
        self.users_with_wtm = [
            user for user in users if self.year_by_wtm.get(self.users_to_wtm[user.id])
        ]
        self.users_with_misconfigured_wtm = [
            user for user in users if self.users_to_wtm[user.id] in misconfigured_by_wtm
        ]
        self.misconfigured_years = [
            y
            for wtm_id, y in misconfigured_by_wtm.items()
            if wtm_id in set(self.users_to_wtm.values())
        ]
        self.users_without_wtm = [
            user
            for user in users
            if user not in self.users_with_wtm
            and user not in self.users_with_misconfigured_wtm
        ]

    def __getitem__(self, key):
        try:
            return super().__getitem__(key)
        except KeyError:
            pass

        year = self.year_for_user(key)
        self[key] = value = {
            "year": year,
            "months": [dt.date(year.year, i, 1) for i in range(1, 13)],
            "target_days": year.months,
            "percentage": [Z1 for i in range(12)],
            "available_vacation_days": [Z1 for i in range(12)],
            "absence_vacation": [Z1 for i in range(12)],
            "absence_sickness": [Z1 for i in range(12)],
            "absence_paid": [Z1 for i in range(12)],
            "absence_school": [Z1 for i in range(12)],
            "absence_correction": [Z1 for i in range(12)],
            "absence_other": [Z1 for i in range(12)],
            "vacation_days_correction": [Z1 for i in range(12)],
            "target": [Z1 for i in range(12)],
            "hours": [Z1 for i in range(12)],
            "holiday_public": [Z1 for i in range(12)],
            "holiday_company": [Z1 for i in range(12)],
            "employments": OrderedSet(),
        }
        return value

    def year_for_user(self, user_id):
        return self.year_by_wtm[self.users_to_wtm[user_id]]


def employed_in(year):
    return Employment.objects.filter(
        date_from__lte=dt.date(year, 12, 31),
        date_until__gte=dt.date(year, 1, 1),
    )


def active_users(year):
    """Users employed in the year, without anonymized users: their absences
    are gone, their figures would be wrong"""
    return User.objects.filter(
        id__in=employed_in(year).values("user"), anonymized_on=None
    )


def anonymized_users_count(year):
    """Anonymized users employed in the year, missing from its sums"""
    return (
        User.objects
        .filter(id__in=employed_in(year).values("user"))
        .exclude(anonymized_on=None)
        .count()
    )


def employment_percentages(*, until_year=False):
    user_months = defaultdict(lambda: defaultdict(lambda: Z1))
    this_year = dt.date.today().year
    until_year = until_year or this_year
    for employment in Employment.objects.select_related("user"):
        percentage_factor = Decimal(employment.percentage)
        for month, days in monthly_days(  # pragma: no branch
            employment.date_from, employment.date_until
        ):
            if month.year > until_year:
                break
            dpm = days_per_month(month.year)
            partial_month_factor = Decimal(days) / dpm[month.month - 1]
            user_months[employment.user][month] += (
                percentage_factor * partial_month_factor
            )
    return user_months


def full_time_equivalents_by_month():
    months = defaultdict(lambda: Z1)
    for user_data in employment_percentages().values():
        for month, percentage in user_data.items():
            months[month] += percentage / 100
    return months


def holidays_of_year(year, working_time_model_id):
    """The holiday calendar of a working time model, weekends included."""
    return list(
        Holiday.objects.filter(
            date__year=year, working_time_model_id=working_time_model_id
        ).order_by("date")
    )


def holiday_days_by_month(holidays, date_from, date_until):
    """
    Holiday days per kind and month, restricted to an employment period.

    Holidays outside the employment aren't free days anyone is entitled to, so
    they neither reduce the target time nor show up in the report.
    """
    result = {Holiday.Kind.PUBLIC: [Z1] * 12, Holiday.Kind.COMPANY: [Z1] * 12}
    # A day is free at most once, even with several holidays on the same date
    per_day = defaultdict(lambda: Z1)
    for h in holidays:
        if h.date.weekday() >= 5 or not (date_from <= h.date <= date_until):
            continue
        fraction = min(h.fraction, 1 - per_day[h.date])
        per_day[h.date] += fraction
        result[h.kind][h.date.month - 1] += fraction
    return result


def weekdays(date_from, date_until):
    day = date_from
    while day <= date_until:
        if day.weekday() < 5:
            yield day
        day += dt.timedelta(days=1)


def balance_cutoff(year, *, today=None):
    """The last day of the last completed month of the year, or ``None``

    The balance of the current month isn't final as long as hours may still
    be logged, so the report states it at the end of the last month."""
    today = today or dt.date.today()
    if year < today.year:
        return dt.date(year, 12, 31)
    if year == today.year and today.month > 1:
        return dt.date(year, today.month, 1) - dt.timedelta(days=1)
    return None


def absence_weekdays(absence):
    """The weekdays of an absence; absences only on a weekend (or without
    end) count on their start day"""
    ends_on = absence.ends_on or absence.starts_on
    return list(weekdays(absence.starts_on, ends_on)) or [absence.starts_on]


def days_taken_and_planned(absences, *, today=None):
    """Days of absences up to and including today, and after today

    An absence spanning today is split by weekdays."""
    today = today or dt.date.today()
    taken = planned = Z1
    for absence in absences:
        ends_on = absence.ends_on or absence.starts_on
        if ends_on <= today:
            taken += absence.days
        elif absence.starts_on > today:
            planned += absence.days
        else:
            days = absence_weekdays(absence)
            past = sum(1 for day in days if day <= today)
            part = absence.days * past / len(days)
            taken += part
            planned += absence.days - part
    return taken, planned


def absence_days_by_month(absence):
    """The days of an absence per month, as ``(month, days)`` pairs, split
    by calendar days when it spans months"""
    starts_on = absence.starts_on
    ends_on = absence.ends_on or starts_on

    # Absences only on a weekend count in their start month, like
    # everywhere else (absence_weekdays())
    if starts_on.month == ends_on.month or not any(weekdays(starts_on, ends_on)):
        days = [(absence.starts_on.month, absence.days)]
    else:
        total = Decimal((ends_on - starts_on).days + 1)

        calendar_days_per_month = [
            (
                m,
                Decimal(
                    (
                        # end of absence or last day of this month
                        min(ends_on, month_range(dt.date(ends_on.year, m, 1))[1])
                        # start of absence or first day of this month
                        - max(starts_on, dt.date(starts_on.year, m, 1))
                    ).days
                    # Always off by one
                    + 1
                ),
            )
            for m in range(starts_on.month, ends_on.month + 1)
        ]
        days = [(m, absence.days * d / total) for m, d in calendar_days_per_month]

    return days


def annual_working_time(year, *, users):  # noqa: C901
    absences = defaultdict(
        lambda: {
            "absence_vacation": [],
            "absence_sickness": [],
            "absence_paid": [],
            "absence_school": [],
            "absence_correction": [],
        }
    )
    months = Months(year=year, users=users)
    vacation_days_credit = defaultdict(lambda: Z1)
    dpm = days_per_month(year)

    overrides = {
        override.user_id: override
        for override in VacationDaysOverride.objects.filter(year=year, user__in=users)
    }

    # The holiday calendar is shared by all users of a working time model.
    holiday_list_by_wtm = {
        wtm_id: holidays_of_year(year, wtm_id)
        for wtm_id in {months.users_to_wtm[user.id] for user in months.users_with_wtm}
    }

    for employment in Employment.objects.filter(
        user__in=months.users_with_wtm
    ).order_by("-date_from"):
        percentage_factor = Decimal(employment.percentage) / 100
        available_vacation_days_per_month = (
            Decimal(employment.vacation_weeks) * 5 / 12 * percentage_factor
        )
        month_data = months[employment.user_id]
        wtm_id = month_data["year"].working_time_model_id
        holidays = holiday_days_by_month(
            holiday_list_by_wtm.get(wtm_id, []),
            employment.date_from,
            employment.date_until,
        )
        total_holiday_days = [
            holidays[Holiday.Kind.PUBLIC][i] + holidays[Holiday.Kind.COMPANY][i]
            for i in range(12)
        ]

        for month, days in monthly_days(employment.date_from, employment.date_until):
            if month.year < year:
                continue
            if month.year > year:
                break
            m = month.month - 1
            partial_month_factor = Decimal(days) / dpm[m]
            # Holidays are already restricted to the employment period, so they
            # must not be scaled by the partial month factor again.
            month_data["target"][m] += (
                (
                    month_data["year"].months[m] * partial_month_factor
                    - total_holiday_days[m]
                )
                * percentage_factor
                * month_data["year"].working_time_per_day
            )
            month_data["percentage"][m] += (
                100 * percentage_factor * partial_month_factor
            )
            month_data["available_vacation_days"][m] += (
                available_vacation_days_per_month * partial_month_factor
            )
            # Holiday day counts are per WTM — not scaled by employment %.
            month_data["holiday_public"][m] += holidays[Holiday.Kind.PUBLIC][m]
            month_data["holiday_company"][m] += holidays[Holiday.Kind.COMPANY][m]
            month_data["employments"].add(employment)

    for row in (
        LoggedHours.objects
        .order_by()
        .filter(rendered_by__in=months.users_with_wtm, rendered_on__year=year)
        .values("rendered_by")
        .annotate(month=ExtractMonth("rendered_on"))
        .values("rendered_by", "month")
        .annotate(Sum("hours"))
    ):
        month_data = months[row["rendered_by"]]
        month_data["hours"][row["month"] - 1] += row["hours__sum"]

    remaining = defaultdict(
        lambda: Z1,
        {
            # A twelfth of the year's days twelve times isn't exactly the
            # year's days, differences would show as 0.01 days
            user: round(sum(month_data["available_vacation_days"]), 6)
            for user, month_data in months.items()
        },
    )
    for user_id, override in overrides.items():
        if override.type == override.Type.ABSOLUTE:
            remaining[user_id] = override.days
        elif override.type == override.Type.RELATIVE:
            remaining[user_id] += override.days
        else:  # pragma: no cover
            raise Exception(f"Unknown override type {override.type}")
    available_vacation_days = defaultdict(lambda: Z1, remaining)

    for absence in Absence.objects.filter(
        user__in=months.users_with_wtm, starts_on__year=year, is_working_time=True
    ).order_by("starts_on"):
        month_data = months[absence.user_id]
        key = "absence_%s" % absence.reason
        absences[absence.user_id][key].append(absence)

        days = absence_days_by_month(absence)
        for month, d in days:
            month_data[key][month - 1] += d

        if absence.is_vacation:
            for m, d in days:
                # Rounded: the parts of absences spanning months don't add up
                # to their days exactly
                left = round(remaining[absence.user_id] - d, 6)
                if left < 0:
                    month_data["vacation_days_correction"][m - 1] += left
                remaining[absence.user_id] = max(Z1, left)

    for user_id, vacation_days in remaining.items():
        if vacation_days > 0:
            vacation_days_credit[user_id] = vacation_days

    other_absences = defaultdict(list)
    for absence in Absence.objects.filter(
        user__in=months.users_with_wtm, starts_on__year=year, is_working_time=False
    ):
        other_absences[absence.user_id].append(absence)
        # Not working time, only shown in the chart of the person
        for month, d in absence_days_by_month(absence):
            months[absence.user_id]["absence_other"][month - 1] += d

    def absences_time(data):
        return [
            sum(
                (
                    data["absence_vacation"][i],
                    data["absence_sickness"][i],
                    data["absence_paid"][i],
                    data["absence_school"][i],
                    data["absence_correction"][i],
                    data["vacation_days_correction"][i],
                ),
                Z1,
            )
            * data["year"].working_time_per_day
            for i in range(12)
        ]

    def working_time(data):
        at = absences_time(data)
        return [sum((data["hours"][i], at[i]), Z1) for i in range(12)]

    def monthly_sums(data):
        sums = [None] * 12
        wt = working_time(data)
        for i in range(12):
            sums[i] = wt[i] - data["target"][i]
        return sums

    as_of = balance_cutoff(year)
    statistics = []
    for user in months.users_with_wtm:
        month_data = months[user.id]
        wtm_id = month_data["year"].working_time_model_id
        sums = monthly_sums(month_data)
        vacation_taken, vacation_planned = days_taken_and_planned(
            absences[user.id]["absence_vacation"]
        )
        # Days of future absences other than vacation, e.g. planned surgery or
        # unpaid leave, which matter for planning like vacations
        _taken, absences_planned = days_taken_and_planned([
            *absences[user.id]["absence_sickness"],
            *absences[user.id]["absence_paid"],
            *absences[user.id]["absence_school"],
            *other_absences[user.id],
        ])
        at = absences_time(month_data)
        wt = working_time(month_data)
        balance = (
            sum(sums)
            + month_data["year"].working_time_per_day * vacation_days_credit[user.id]
        )
        statistics.append(
            vacation_planning_warnings({
                "user": user,
                "months": month_data,
                "absences": absences[user.id],
                "other_absences": other_absences[user.id],
                "employments": reversed(month_data["employments"]),
                "working_time": wt,
                "absences_time": at,
                "monthly_sums": sums,
                "running_sums": [sum(sums[:i], Z1) for i in range(1, 13)],
                "as_of": as_of,
                "holiday_list": holiday_list_by_wtm.get(wtm_id, []),
                "has_public_holidays": any(month_data["holiday_public"]),
                "has_company_holidays": any(month_data["holiday_company"]),
                "totals": {
                    "target_days": sum(month_data["target_days"]),
                    "percentage": sum(month_data["percentage"]) / 12,
                    "available_vacation_days": available_vacation_days[user.id],
                    "calculated_vacation_days": sum(
                        month_data["available_vacation_days"]
                    ),
                    "vacation_days_override": overrides.get(user.id),
                    "absence_vacation": sum(month_data["absence_vacation"]),
                    "vacation_days_correction": sum(
                        month_data["vacation_days_correction"]
                    ),
                    "vacation_days_credit": vacation_days_credit[user.id].quantize(
                        Z2, rounding=ROUND_UP
                    ),
                    "balance": balance,
                    "balance_days": (
                        balance / month_data["year"].working_time_per_day
                    ).quantize(Z2, rounding=ROUND_UP),
                    "absence_sickness": sum(month_data["absence_sickness"]),
                    "absence_paid": sum(month_data["absence_paid"]),
                    "absence_school": sum(month_data["absence_school"]),
                    "absence_correction": sum(month_data["absence_correction"]),
                    "holiday_public": sum(month_data["holiday_public"]),
                    "holiday_company": sum(month_data["holiday_company"]),
                    "target": sum(month_data["target"]),
                    "hours": sum(month_data["hours"]),
                    "absences_time": sum(at),
                    "working_time": sum(wt),
                    "running_sum": sum(sums).quantize(Z1),
                    # Hours and vacation days are separate figures, unused
                    # vacation days cannot be converted into hours.
                    "balance_as_of": sum(sums[: as_of.month], Z1) if as_of else None,
                    "vacation_days_taken": vacation_taken.quantize(Z2),
                    "vacation_days_planned": vacation_planned.quantize(Z2),
                    "vacation_days_left": (
                        available_vacation_days[user.id]
                        - vacation_taken
                        - vacation_planned
                    ).quantize(Z2),
                    "absences_planned": absences_planned.quantize(Z2),
                },
            })
        )

    overall = {
        key: sum((s["totals"][key] for s in statistics), Z1)
        for key in [
            "percentage",
            "available_vacation_days",
            "absence_vacation",
            "vacation_days_correction",
            "vacation_days_credit",
            "absence_sickness",
            "absence_paid",
            "absence_school",
            "absence_correction",
            "holiday_public",
            "holiday_company",
            "hours",
            "running_sum",
            "balance",
            "working_time",
            "vacation_days_taken",
            "vacation_days_planned",
            "vacation_days_left",
            "absences_planned",
        ]
    }
    overall["balance_as_of"] = (
        sum((s["totals"]["balance_as_of"] for s in statistics), Z1) if as_of else None
    )
    # The correction is zero or negative
    overall["absence_vacation"] += overall["vacation_days_correction"]
    overall["sickness_by_fte"] = (
        overall["absence_sickness"] / (overall["working_time"] / 250 / 8)
        if overall["working_time"]
        else None
    )

    # Modals and the holiday list are per working time model, not per user:
    # a user whose employment misses all holidays still links to the calendar.
    holidays_by_wtm = {}
    for wtm_id, holiday_list in holiday_list_by_wtm.items():
        counted = holiday_days_by_month(holiday_list, dt.date.min, dt.date.max)
        holidays_by_wtm[wtm_id] = {
            "holiday_list": holiday_list,
            "has_public_holidays": any(counted[Holiday.Kind.PUBLIC]),
            "has_company_holidays": any(counted[Holiday.Kind.COMPANY]),
        }

    has_public_holidays = any(s["has_public_holidays"] for s in statistics)
    has_company_holidays = any(s["has_company_holidays"] for s in statistics)
    return {
        "months": months,
        "as_of": as_of,
        "overall": overall,
        "statistics": statistics,
        "holidays_by_wtm": holidays_by_wtm,
        "has_holidays": has_public_holidays or has_company_holidays,
        "has_public_holidays": has_public_holidays,
        "has_company_holidays": has_company_holidays,
    }


def target_and_absences_by_week(user, first, last, *, default_per_day=None):
    """Target and absence hours per week (Monday) of the weekdays from
    ``first`` to ``last``

    The target is the working time per day (of the day's year, or
    ``default_per_day`` if the year isn't configured) times the employment
    percentage, less holidays. Absences which count as working time are
    spread evenly over the weekdays they span and valued at the working time
    per day, like in the annual working time."""
    per_day = {
        year.year: year.working_time_per_day
        for year in Year.objects.filter(
            working_time_model=user.working_time_model_id,
            year__range=[first.year, last.year],
            working_time_per_day__gt=0,
        )
    }

    def working_time_per_day(day):
        return per_day.get(day.year, default_per_day)

    holidays = defaultdict(lambda: Z1)
    for holiday in Holiday.objects.filter(
        working_time_model=user.working_time_model_id, date__range=[first, last]
    ):
        holidays[holiday.date] += holiday.fraction

    weeks = defaultdict(lambda: {"target": Z1, "absences": Z1})
    for employment in Employment.objects.filter(
        user=user, date_from__lte=last, date_until__gte=first
    ):
        for day in weekdays(
            max(first, employment.date_from), min(last, employment.date_until)
        ):
            if wtpd := working_time_per_day(day):
                weeks[monday(day)]["target"] += (
                    wtpd
                    * employment.percentage
                    / 100
                    * (1 - min(holidays.get(day, Z1), 1))
                )

    for absence in Absence.objects.filter(
        user=user, starts_on__lte=last, is_working_time=True
    ).filter(Q(ends_on__gte=first) | Q(ends_on__isnull=True, starts_on__gte=first)):
        days = absence_weekdays(absence)
        for day in days:
            if first <= day <= last and (wtpd := working_time_per_day(day)):
                weeks[monday(day)]["absences"] += absence.days / len(days) * wtpd
    return weeks


def _absence_days(absence, holidays):
    """An absence's days spread over its weekdays less holidays, which its
    days don't include (see ``suggested_absence_days()``)"""
    weights = {
        day: 1 - min(holidays.get(day, Z1), 1) for day in absence_weekdays(absence)
    }
    if not any(weights.values()):
        weights = dict.fromkeys(weights, 1)
    total = sum(weights.values())
    return [(day, absence.days * weight / total) for day, weight in weights.items()]


def expected_balance(row):
    """The running balance at the end of the current month of a person (a row
    of ``annual_working_time()`` of the current year)

    ``without_further_hours`` only counts what has been entered, ``expected``
    adds the target time remaining from today on: the target of the weekdays
    less absences and logged hours. Overtime today doesn't shorten the other
    days. ``None`` for people who aren't employed in this month."""
    today = dt.date.today()
    last = month_range(today)[1]
    months = row["months"]
    if not months["percentage"][today.month - 1]:
        return None
    per_day = months["year"].working_time_per_day

    holidays = defaultdict(lambda: Z1)
    for holiday in row["holiday_list"]:
        holidays[holiday.date] += holiday.fraction

    remaining = defaultdict(lambda: Z1)
    for employment in months["employments"]:
        for day in weekdays(
            max(today, employment.date_from), min(last, employment.date_until)
        ):
            remaining[day] += (
                per_day
                * employment.percentage
                / 100
                * (1 - min(holidays.get(day, Z1), 1))
            )

    def absence_hours(absence):
        for day, days in _absence_days(absence, holidays):
            if today <= day <= last:
                yield day, days * per_day

    # Not working time, e.g. days off for overtime or unpaid leave: nobody works on
    # these days, but the hours don't make up for other days either
    for absence in row["other_absences"]:
        for day, hours in absence_hours(absence):
            remaining[day] -= min(hours, max(remaining[day], Z1))
    for key, absences in row["absences"].items():
        # Corrections change the balance, not the days someone works
        if key != "absence_correction":
            for absence in absences:
                for day, hours in absence_hours(absence):
                    remaining[day] -= hours
    for day, hours in (
        LoggedHours.objects
        .filter(rendered_by=row["user"], rendered_on__range=[today, last])
        .order_by()
        .values_list("rendered_on")
        .annotate(Sum("hours"))
    ):
        remaining[day] -= hours

    remaining[today] = max(remaining[today], Z1)
    # Rounded: the days of absences don't always divide evenly
    total = max(round(sum(remaining.values(), Z1), 6), Z1)
    without_further_hours = row["running_sums"][today.month - 1]
    return {
        "date": last,
        "hours": months["hours"][today.month - 1],
        "absences_time": row["absences_time"][today.month - 1],
        "target": months["target"][today.month - 1],
        "remaining": total,
        "without_further_hours": without_further_hours,
        "expected": without_further_hours + total,
    }


def suggested_absence_days(user, starts_on, ends_on):
    """Days of an absence as the target counts them: weekdays less holidays
    times the employment percentage of each day

    Exact for full weeks; for partial weeks of part-time employments only if
    they work evenly on all weekdays. ``None`` without employments."""
    holidays = defaultdict(lambda: Z1)
    for holiday in Holiday.objects.filter(
        working_time_model=user.working_time_model_id,
        date__range=[starts_on, ends_on],
    ):
        holidays[holiday.date] += holiday.fraction

    days = None
    for employment in Employment.objects.filter(
        user=user, date_from__lte=ends_on, date_until__gte=starts_on
    ):
        if days is None:
            days = Z2
        for day in weekdays(
            max(starts_on, employment.date_from), min(ends_on, employment.date_until)
        ):
            days += (
                Decimal(employment.percentage)
                / 100
                * (1 - min(holidays.get(day, Z1), 1))
            )
    return None if days is None else days.quantize(Z2)


def working_time_by_week(year, *, user):
    """Target, logged hours and absences per week (starting on Monday) of the
    year until the current week

    The target is the working time per day times the employment percentage
    on weekdays, less holidays. Absences count like in the annual working
    time, spread evenly over the weekdays they span."""
    wtm_year = Year.objects.filter(
        year=year, working_time_model=user.working_time_model_id
    ).first()
    if not wtm_year or wtm_year.working_time_per_day <= 0:
        return []
    first, last = dt.date(year, 1, 1), min(dt.date(year, 12, 31), dt.date.today())
    if first > last:
        return []

    weeks = target_and_absences_by_week(user, first, last)
    hours = defaultdict(lambda: Z1)
    for row in (
        LoggedHours.objects
        .filter(rendered_by=user, rendered_on__range=[first, last])
        .order_by()
        .values("rendered_on")
        .annotate(Sum("hours"))
    ):
        hours[monday(row["rendered_on"])] += row["hours__sum"]

    running = Z1
    result = []
    for week in sorted({*weeks, *hours}):
        row = weeks[week] | {"hours": hours[week]}
        delta = row["hours"] + row["absences"] - row["target"]
        running += delta
        result.append({"week": week} | row | {"delta": delta, "running_delta": running})
    return result


def annual_working_time_warnings():
    first, month = last_month_range()

    awt = annual_working_time(month.year, users=active_users(month.year))
    # People who left before the month: their balance doesn't change anymore
    employed = set(
        Employment.objects.filter(
            date_from__lte=month, date_until__gte=first
        ).values_list("user", flat=True)
    )
    warnings = [
        {
            "user": row["user"],
            "running_sum": row["running_sums"][month.month - 1],
            "monthly_sum": row["monthly_sums"][month.month - 1],
        }
        for row in awt["statistics"]
        if row["user"].is_active
        and row["user"].pk in employed
        and not row["user"].features[FEATURES.DISABLE_AWT_MONITORING]
        and abs(row["running_sums"][month.month - 1]) > 40
    ]
    return {"month": month, "warnings": warnings}


def two_consecutive_weeks(absences):
    """Whether the absences contain two weeks in one piece (OR 329c), also
    entered as adjacent absences; weekends in between and around count.
    Absences don't span the year end, neither do the two weeks."""
    one_day = dt.timedelta(days=1)
    spans = []
    for absence in sorted(absences, key=lambda absence: absence.starts_on):
        starts_on, ends_on = absence.starts_on, absence.ends_on or absence.starts_on
        while (starts_on - one_day).weekday() >= 5 and (
            starts_on.month,
            starts_on.day,
        ) != (1, 1):
            starts_on -= one_day
        while (ends_on + one_day).weekday() >= 5 and (ends_on.month, ends_on.day) != (
            12,
            31,
        ):
            ends_on += one_day
        if spans and starts_on <= spans[-1][1] + one_day:
            spans[-1][1] = max(spans[-1][1], ends_on)
        else:
            spans.append([starts_on, ends_on])
    return any((ends_on - starts_on).days >= 13 for starts_on, ends_on in spans)


def vacation_planning_warnings(row):
    if not row["user"].is_active:
        return row | {"vacation_planning": {"fine": True}}

    available = row["totals"]["available_vacation_days"]
    vacation_absences = row["absences"]["absence_vacation"]
    planned = sum((absence.days for absence in vacation_absences), Z2)

    vacation_planning = {
        "ratio": planned / available if available else 1,
        # Only warn about two weeks if there's a vacation entitlement in at
        # least 7 months in the given year.
        "two_weeks": two_consecutive_weeks(vacation_absences)
        if sum(1 for days in row["months"]["available_vacation_days"] if days > 0) > 6
        else True,
    }
    vacation_planning["fine"] = (
        vacation_planning["ratio"] >= Decimal("0.5") and vacation_planning["two_weeks"]
    )

    return row | {"vacation_planning": vacation_planning}


def absence_suggestions(absences):
    """The days the target counts for each absence, ``{absence: days}``"""
    return {
        absence: suggested_absence_days(
            absence.user, absence.starts_on, absence.ends_on or absence.starts_on
        )
        for absence in absences.select_related("user")
    }


def changed_absences_message(before, after):
    """Warning about absences whose suggested days a change of holidays or
    employments altered away from their days: their days are fixed when they
    are entered (sickness would credit hours); also those which aren't in any
    employment anymore, they count as working time anyway. None if there are
    none. ``before`` and ``after`` are ``absence_suggestions()``."""
    rows = [
        (absence, suggested)
        for absence, suggested in after.items()
        if suggested is not None
        and suggested != before.get(absence)
        and suggested != absence.days
    ]
    outside = sorted(
        (
            absence
            for absence, suggested in after.items()
            if suggested is None and before.get(absence) is not None
        ),
        key=lambda absence: absence.starts_on,
    )
    messages = []
    if rows:
        messages.append(
            _(
                "These absences may need other days, their days are fixed when"
                " they are entered: %s"
            )
            % "; ".join(
                _("%(absence)s: %(days)s days, the target counts %(suggested)s")
                % {"absence": absence, "days": absence.days, "suggested": suggested}
                for absence, suggested in sorted(rows, key=lambda row: row[0].starts_on)
            )
        )
    if outside:
        messages.append(
            _(
                "These absences are outside employments now, they count as"
                " working time anyway: %s"
            )
            % "; ".join(str(absence) for absence in outside)
        )
    return " ".join(messages) or None
