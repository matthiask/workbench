from django.core.management import BaseCommand
from django.utils.translation import gettext as _

from workbench.projects.reporting import hours_per_type_distribution
from workbench.tools.mails import xlsx_mail
from workbench.tools.xlsx import WorkbenchXLSXDocument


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
