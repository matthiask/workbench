import datetime as dt

from django.core.management import BaseCommand, CommandError
from django.utils.dateparse import parse_date

from workbench.reporting.models import FreezeDate
from workbench.tools.validation import last_month_range


# The last month is closed on the 9th. A missed cronjob which runs right away
# (e.g. after its schedule changed) mustn't freeze it earlier.
LAST_MONTH_FROM_DAY = 9


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument(
            "--last-month",
            action="store_true",
            help=f"Freeze up to the end of the last month, not before the {LAST_MONTH_FROM_DAY}th",
        )
        parser.add_argument("--day", type=str)

    def handle(self, day, last_month, **kwargs):
        if day:
            try:
                parsed = parse_date(day)
            except ValueError:
                parsed = None
            if not parsed:
                raise CommandError(f"Invalid date value {day!r}")
            day = parsed
        if not day and last_month:
            if dt.date.today().day < LAST_MONTH_FROM_DAY:
                raise CommandError(
                    f"Not freezing the last month before the {LAST_MONTH_FROM_DAY}th,"
                    " use --day to freeze earlier"
                )
            day = last_month_range()[1]
        if not day:
            raise CommandError("Pass --day or --last-month")
        FreezeDate.objects.create(up_to=day)
