import io
from collections import defaultdict
from unittest import mock

from django.conf import settings
from django.test import TestCase
from django.utils.translation import override
from reportlab.pdfgen.canvas import Canvas

from workbench import factories
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.tools.pdf import PDFDocument
from workbench.tools.test_documents import QRBILL
from workbench.tools.validation import in_days


def drawn(fn):
    """What's drawn on each page: ``fn`` gets the document and adds its
    content. The document is built several times, the last one counts."""
    builds = []

    def record(name):
        original = getattr(Canvas, name)

        def draw(canvas, x, y, text, *args, **kwargs):
            if not builds or builds[-1][0] is not canvas:
                builds.append((canvas, defaultdict(list)))
            builds[-1][1][canvas.getPageNumber()].append((name, text))
            return original(canvas, x, y, text, *args, **kwargs)

        return mock.patch.object(Canvas, name, draw)

    with (
        override(settings.WORKBENCH.PDF_LANGUAGE),
        record("drawCentredString"),
        record("drawRightString"),
    ):
        pdf = PDFDocument(io.BytesIO())
        fn(pdf)
        pdf.generate()
    pages = builds[-1][1]
    return [pages[number] for number in sorted(pages)]


def watermarks(pages):
    return [
        [text for name, text in page if name == "drawCentredString"] for page in pages
    ]


def page_numbers(pages):
    return [
        next(text for name, text in page if str(text).startswith("Seite "))
        for page in pages
    ]


class PDFTest(TestCase):
    def invoice(self, **kwargs):
        return factories.InvoiceFactory.create(
            **{
                "status": Invoice.SENT,
                "subtotal": 100,
                "invoiced_on": in_days(-60),
                "due_on": in_days(-30),
                "postal_address": "Beispiel AG\nMusterweg 1\n8000 Zürich",
            }
            | kwargs
        )

    def test_watermarks(self):
        """Each document has its own watermark, not the one of the last"""
        project = factories.ProjectFactory.create()
        offers = [
            factories.OfferFactory.create(
                project=project, status=status, offered_on=in_days(0)
            )
            for status in [Offer.IN_PREPARATION, Offer.OFFERED, Offer.DECLINED]
        ]
        pages = drawn(lambda pdf: pdf.offers_pdf(project=project, offers=offers))
        self.assertEqual(
            watermarks(pages)[:4],
            [[], ["In Vorbereitung"], [], ["Abgelehnt"]],
        )

    def test_invoices(self):
        """No empty pages between invoices without QR bill"""
        invoices = [
            self.invoice(status=status)
            for status in [Invoice.CANCELED, Invoice.SENT, Invoice.IN_PREPARATION]
        ]

        def build(pdf):
            for invoice in invoices:
                pdf.init_invoice_letter()
                pdf.process_invoice(invoice)
                pdf.restart()

        pages = drawn(build)
        self.assertEqual(
            watermarks(pages),
            [["Storniert"], [], ["In Vorbereitung"]],
        )
        self.assertEqual(page_numbers(pages), ["Seite 1"] * 3)

    @mock.patch.object(settings.WORKBENCH, "QRBILL", QRBILL, create=True)
    def test_dunning_letter(self):
        """The enclosed invoices are numbered from 1"""
        invoices = [self.invoice(), self.invoice()]
        pages = drawn(lambda pdf: pdf.dunning_letter(invoices=invoices))
        self.assertEqual(
            page_numbers(pages),
            ["Seite 1", "Seite 1", "Seite 2", "Seite 1", "Seite 2"],
        )

    def test_long_postal_address(self):
        """Addresses with many lines stay above the text instead of leaving
        the rest of the first page empty"""
        invoice = self.invoice(postal_address="\n".join(f"Line {i}" for i in range(12)))
        offer = factories.OfferFactory.create(
            postal_address=invoice.postal_address, offered_on=in_days(0)
        )

        def build(pdf):
            pdf.init_invoice_letter()
            pdf.process_invoice(invoice)

        self.assertEqual(len(drawn(build)), 1)
        for fn in [
            lambda pdf: pdf.offers_pdf(project=offer.project, offers=[offer]),
            lambda pdf: pdf.dunning_letter(invoices=[invoice]),
        ]:
            self.assertEqual(len(drawn(fn)), 2)

    @mock.patch.object(settings.WORKBENCH, "QRBILL", QRBILL, create=True)
    def test_long_invoice(self):
        """Later pages use the whole page, the QR bill has its own however
        long the text is"""
        for lines, expected in [(10, 2), (60, 3), (90, 4), (145, 4)]:
            with self.subTest(lines=lines):
                invoice = self.invoice(description="\n".join(["Text"] * lines))

                def build(pdf, invoice=invoice):
                    pdf.init_invoice_letter()
                    pdf.process_invoice(invoice)

                pages = drawn(build)
                self.assertEqual(len(pages), expected)
