from itertools import chain, takewhile

from django.core.management import BaseCommand
from django.utils.translation import gettext as _

from workbench.invoices.utils import recurring
from workbench.projects.reporting import hours_per_type_distribution
from workbench.tools.mails import xlsx_mail
from workbench.tools.validation import monday
from workbench.tools.xlsx import WorkbenchXLSXDocument


def weeks_range(start, end):
    end = end or start
    return list(takewhile(lambda x: x <= end, recurring(monday(start), "weekly")))


def hours_per_week_for_absence(absence):
    hours = absence.days * absence.user.planning_hours_per_day
    weeks = weeks_range(absence.starts_on, absence.ends_on)
    return {week: hours / len(weeks) for week in weeks}


def hours_per_week_for_planned_work(pw):
    return {week: pw.planned_hours / len(pw.weeks) for week in pw.weeks}


def chainify(iterable):
    return list(chain.from_iterable(iterable))


def average_workload(workloads):
    if None in workloads:
        return None
    return sum(workloads) / len(workloads)


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("year", type=int)
        parser.add_argument(
            "--mailto",
            type=str,
        )

    def handle(self, year, mailto="", **options):
        data = hours_per_type_distribution(year)

        xlsx = WorkbenchXLSXDocument()
        xlsx.add_sheet(_("internal types").replace(":", "_"))
        xlsx.table(None, data)

        filename = f"internal-types-{year}.xlsx"

        if mailto:
            xlsx_mail(
                _("internal types"),
                xlsx=xlsx,
                filename=filename,
                to=mailto.split(","),
            ).send()
        else:
            xlsx.workbook.save(filename)
