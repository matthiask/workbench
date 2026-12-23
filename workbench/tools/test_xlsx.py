import io
import warnings

from django.test import TestCase
from django.utils.translation import override
from openpyxl import load_workbook

from workbench import factories
from workbench.deals.models import Deal
from workbench.tools.xlsx import WorkbenchXLSXDocument


class XLSXTest(TestCase):
    def test_sheets(self):
        """Names of sheets are cut to what Excel allows, tables leave out the
        search index"""
        factories.DealFactory.create(title="Relaunch")
        xlsx = WorkbenchXLSXDocument()
        with override("en"), warnings.catch_warnings():
            warnings.simplefilter("error")
            xlsx.add_sheet("ledger-with-a-name-which-is-much-too-long")
            xlsx.add_sheet("ledger-with-a-name-which-is-much-too-long-2")
            xlsx.table_from_queryset(
                Deal.objects.all(), additional=[("X", lambda d: 5)]
            )
        with io.BytesIO() as f:
            xlsx.workbook.save(f)
            workbook = load_workbook(f)
        *ledgers, deals = workbook.sheetnames
        self.assertLessEqual(max(len(ledger) for ledger in ledgers), 31)
        self.assertEqual(len(set(ledgers)), 2)
        titles, row = workbook[deals].iter_rows(values_only=True)
        self.assertIn("Title", titles)
        self.assertFalse({"fts", "Fts"} & set(titles))
        self.assertIn("Relaunch", row)
        self.assertEqual((titles[-1], row[-1]), ("X", 5))
