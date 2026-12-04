import argparse
import datetime as dt
import re

from django.core.management import BaseCommand
from django.utils.translation import activate

from workbench.reporting.squeeze import build_xlsx, squeeze_data, too_far_back
from workbench.tools.formats import local_date_format
from workbench.tools.mails import xlsx_mail
from workbench.tools.validation import last_month_range


def range_type(arg_value):
    if matches := re.match(r"(\d{4})(\d{2})(\d{2})-(\d{4})(\d{2})(\d{2})", arg_value):
        groups = [int(group) for group in matches.groups()]
        return [dt.date(*groups[:3]), dt.date(*groups[3:])]
    raise argparse.ArgumentTypeError("invalid value")


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument(
            "--last-month",
            action="store_true",
        )
        parser.add_argument(
            "--year",
            type=int,
            default=None,
        )
        parser.add_argument(
            "--range",
            type=range_type,
            help="Specify as YYYYMMDD-YYYYMMDD",
        )
        parser.add_argument(
            "--mailto",
            type=str,
        )

    def handle(self, **options):
        activate("de")

        last_month_end = last_month_range()[1]
        date_range = options["range"] or (
            [
                dt.date(options["year"], 1, 1),
                min(last_month_end, dt.date(options["year"], 12, 31)),
            ]
            if options["year"]
            else [
                dt.date(last_month_end.year, 1, 1),
                min(last_month_end, dt.date(last_month_end.year, 12, 31)),
            ]
        )

        if options["last_month"]:
            date_range = [
                date_range[1].replace(day=1),
                date_range[1],
            ]

        if date_range[0] >= date_range[1]:
            self.stderr.write("Date range empty.")
            return

        if error := too_far_back(date_range):
            self.stderr.write(error)
            return

        data = squeeze_data(date_range)
        xlsx = build_xlsx(data)

        filename = f"squeeze-{date_range[0]}-{date_range[1]}.xlsx"
        body = f"Squeeze {local_date_format(date_range[0])} - {local_date_format(date_range[1])}"

        if options["mailto"]:
            xlsx_mail(
                "Squeeze",
                xlsx=xlsx,
                filename=filename,
                text=body,
                to=options["mailto"].split(","),
            ).send()
        else:
            xlsx.workbook.save(filename)
