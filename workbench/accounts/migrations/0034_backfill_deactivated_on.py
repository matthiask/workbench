import datetime as dt

from django.db import migrations
from django.db.models import Max
from django.utils import timezone


def backfill(apps, schema_editor):
    """Deactivations weren't recorded: the users inactive already count from
    the latest of their last login (recorded since 2019), their last logged
    hours or costs and the end of their last employment. Users without any
    of these are due right away, announced by the first notice."""
    User = apps.get_model("accounts", "User")
    Employment = apps.get_model("awt", "Employment")
    LoggedCost = apps.get_model("logbook", "LoggedCost")
    LoggedHours = apps.get_model("logbook", "LoggedHours")

    def latest(queryset, user_field, date_field):
        return dict(
            queryset.order_by().values_list(user_field).annotate(latest=Max(date_field))
        )

    hours = latest(LoggedHours.objects, "rendered_by", "rendered_on")
    costs = latest(LoggedCost.objects, "rendered_by", "rendered_on")
    employments = latest(
        Employment.objects.exclude(date_until=dt.date.max), "user", "date_until"
    )
    today = dt.date.today()
    # February 29th has no counterpart in most years
    fallback = dt.date(
        today.year - 10,
        today.month,
        28 if (today.month, today.day) == (2, 29) else today.day,
    )

    for user in User.objects.filter(is_active=False, deactivated_on=None):
        dates = [
            day
            for day in [
                timezone.localdate(user.last_login) if user.last_login else None,
                hours.get(user.pk),
                costs.get(user.pk),
                employments.get(user.pk),
            ]
            if day
        ]
        User.objects.filter(pk=user.pk).update(
            deactivated_on=max(dates) if dates else fallback
        )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0033_user_anonymization"),
        ("awt", "0024_absence_days_max_digits"),
        ("logbook", "0024_rename_hours_for_invoicing"),
    ]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
