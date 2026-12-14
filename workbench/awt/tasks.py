import datetime as dt
from decimal import Decimal

from django.utils.translation import override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.audit.models import LoggedAction
from workbench.awt.holidays import (
    get_public_holidays,
    get_zurich_holidays,
    weekdays_per_month,
)
from workbench.awt.models import Absence, Holiday, WorkingTimeModel, Year
from workbench.awt.reporting import annual_working_time_warnings
from workbench.tools.mails import render_mail
from workbench.tools.validation import in_days, logbook_lock


def create_holidays():
    today = dt.date.today()
    for wtm in WorkingTimeModel.objects.all():
        prev_year = (
            Year.objects.filter(working_time_model=wtm).order_by("-year").first()
        )
        # Zero hours per day isn't a usable configuration (the annual working
        # time report skips such years) -- default to 8 hours instead.
        working_time_per_day = (
            prev_year.working_time_per_day if prev_year else None
        ) or Decimal(8)

        for year in range(today.year, today.year + 3):
            weekdays = weekdays_per_month(year)
            Year.objects.get_or_create(
                year=year,
                working_time_model=wtm,
                defaults={
                    "working_time_per_day": working_time_per_day,
                    **{month: weekdays[i] for i, month in enumerate(Year.MONTHS)},
                },
            )

            days = get_public_holidays(year)
            days.update(get_zurich_holidays(year))
            Holiday.objects.bulk_create(
                [
                    Holiday(
                        date=date,
                        name=name,
                        fraction=fraction,
                        working_time_model=wtm,
                    )
                    for date, (name, fraction) in days.items()
                ],
                ignore_conflicts=True,
            )


def is_previous_month_locked_starting_today():
    day = dt.date.today()
    if day != logbook_lock():
        return False
    if day == logbook_lock() and day.month == 1 and day.day != 1:
        return False
    return not day.day > 7


def annual_working_time_warnings_mails():
    if not is_previous_month_locked_starting_today():
        return

    stats = annual_working_time_warnings()
    if not stats["warnings"]:
        return

    active_users = User.objects.active()

    warning_all = [
        user for user in active_users if user.features[FEATURES.AWT_WARNING_ALL]
    ]
    warning_individual = [
        user for user in active_users if user.features[FEATURES.AWT_WARNING_INDIVIDUAL]
    ]

    error = None
    if warning_all:
        try:
            render_mail(
                "awt/awt_warning_mail",
                {"stats": stats},
                to=[user.email for user in warning_all],
                reply_to=[user.email for user in warning_all],
            ).send()
        except Exception as exc:  # noqa: BLE001
            # Mail the others, fail afterwards
            error = exc

    for row in stats["warnings"]:
        if row["user"] in warning_individual:
            # In the recipient's language, like the notes digest
            with override(row["user"].language):
                try:
                    render_mail(
                        "awt/individual_awt_warning_mail",
                        row | {"month": stats["month"]},
                        to=[row["user"].email],
                        reply_to=[user.email for user in warning_all],
                    ).send()
                except Exception as exc:  # noqa: BLE001
                    error = error or exc
    if error:
        raise error


def clear_sickness_descriptions():
    """Descriptions of sickness absences may be health data and aren't needed
    once the year is closed. The history of these absences contains them too
    (also the update clearing them), it is removed as well."""
    absences = Absence.objects.filter(
        reason=Absence.SICKNESS, starts_on__lt=in_days(-3 * 366)
    ).exclude(description="")
    ids = [str(pk) for pk in absences.values_list("id", flat=True)]
    if not ids:
        return
    absences.update(description="")
    LoggedAction.objects.for_model(Absence).filter(row_data__id__in=ids).delete()
