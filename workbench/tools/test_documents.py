from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer, OfferHeading
from workbench.tools import documents
from workbench.tools.validation import in_days


QRBILL = {
    "account": "CH9300762011623852957",
    "creditor": {
        "name": "Beispiel Agentur AG",
        "street": "Musterweg",
        "house_num": "1",
        "pcode": "8000",
        "city": "Zürich",
        "country": "CH",
    },
}
AGREEMENT = [
    "Die Kundschaft - %s",
    "Wir bestätigen die Offerte.",
    ["Ort, Datum", "Unterschriften"],
]


@mock.patch.object(settings.WORKBENCH, "QRBILL", QRBILL, create=True)
@mock.patch.object(settings.WORKBENCH, "PDF_OFFER_AGREEMENT", AGREEMENT)
class DocumentsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def offer_with_sections(self, *, headings=2):
        offer = factories.OfferFactory.create(title="Neue Website")
        for index in range(headings):
            OfferHeading.objects.create(
                offer=offer,
                title=f"Phase {index + 1}",
                description="Erste Zeile\nZweite Zeile",
                position=100 * index,
            )
            factories.ServiceFactory.create(
                project=offer.project,
                offer=offer,
                title=f"Konzept {index + 1}",
                effort_type="Beratung",
                effort_hours=10,
                effort_rate=150,
                position=100 * index + 10,
            )
            factories.ServiceFactory.create(
                project=offer.project,
                offer=offer,
                title=f"Extras {index + 1}",
                cost=500,
                is_optional=True,
                position=100 * index + 20,
            )
        offer.save()
        return offer

    def test_offer_sections(self):
        """Sections get subtotals without their optional services, when there
        are at least two of them"""
        offer = self.offer_with_sections()
        html = documents.offer_html(offer)
        self.assertIn("<h2>Phase 1</h2>", html)
        self.assertIn('<p class="description">Erste Zeile<br>Zweite Zeile</p>', html)
        self.assertIn("Total Phase 1", html)
        self.assertIn("Total Phase 2", html)
        # 10h × 150, the optional 500 left out
        self.assertEqual(html.count('<td class="amount">1’500.00</td>'), 4)
        for cell in [
            '<td class="hours">10.0h</td>',
            '<td class="rate">150.00</td>',
            '<p class="details">Beratung</p>',
            '<p class="details">Fixed costs</p>',
        ]:
            self.assertIn(cell, html)

        offer.show_service_details = False
        html = documents.offer_html(offer)
        self.assertNotIn('class="hours"', html)
        self.assertNotIn('class="details"', html)
        self.assertEqual(html.count('<td class="amount">1’500.00</td>'), 4)

        self.assertTrue(documents.render_offer(offer).startswith(b"%PDF"))

    def test_offer_section_with_only_optional_services(self):
        """No subtotal of 0.00"""
        offer = self.offer_with_sections()
        offer.services.filter(title="Konzept 2").update(is_optional=True)
        html = documents.offer_html(offer)
        self.assertIn("Total Phase 1", html)
        self.assertNotIn("Total Phase 2", html)

    def test_offer_one_section(self):
        """One heading, no subtotal"""
        html = documents.offer_html(self.offer_with_sections(headings=1))
        self.assertIn("<h2>Phase 1</h2>", html)
        self.assertNotIn("Total Phase 1", html)

    def test_offer_text_isnt_markup(self):
        """Titles and descriptions are text, not markup"""
        offer = factories.OfferFactory.create(
            title="R&D <b>", description="<script>", status=Offer.OFFERED
        )
        factories.ServiceFactory.create(
            project=offer.project, offer=offer, title="<i>Konzept</i>"
        )
        html = documents.offer_html(offer, signature_line=True)
        self.assertIn("R&amp;D &lt;b&gt;", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&lt;i&gt;Konzept&lt;/i&gt;", html)
        # Offered, no watermark
        self.assertNotIn('class="watermark"', html)
        self.assertIn('class="signatures"', html)
        self.assertIn("Die Kundschaft - ", html)
        self.assertNotIn('class="signatures"', documents.offer_html(offer))

    def test_invoice_qr_bill(self):
        """Invoices to be paid get a QR bill, credits and cancelled invoices
        don't"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            invoiced_on=in_days(-10),
            due_on=in_days(20),
            status=Invoice.SENT,
            postal_address="Beispiel AG\nMusterweg 1\n3000 Bern",
        )
        html = documents.invoice_html(invoice)
        self.assertIn('class="qr-bill"', html)
        self.assertIn("data:image/svg+xml;base64,", html)
        self.assertTrue(documents.render_invoice(invoice).startswith(b"%PDF"))

        invoice.status = Invoice.CANCELED
        self.assertNotIn('class="qr-bill"', documents.invoice_html(invoice))

        # Credits have negative totals, shown as positive amounts
        credit = factories.InvoiceFactory.create(
            type=Invoice.CREDIT, subtotal=-100, liable_to_vat=False
        )
        html = documents.invoice_html(credit)
        self.assertNotIn('class="qr-bill"', html)
        self.assertIn('<td class="amount">100.00</td>', html)
        self.assertNotIn("-100.00", html)

    def test_down_payments(self):
        """Down payment lines don't show the internal owner"""
        project = factories.ProjectFactory.create()
        down_payment = factories.InvoiceFactory.create(
            project=project,
            type=Invoice.DOWN_PAYMENT,
            subtotal=100,
            title="Anzahlung",
            invoiced_on=in_days(0),
            status=Invoice.SENT,
        )
        invoice = factories.InvoiceFactory.create(
            project=project, subtotal=1000, title="Schlussrechnung"
        )
        down_payment.down_payment_applied_to = invoice
        down_payment.save()
        invoice.down_payment_total = down_payment.total_excl_tax
        invoice.save()

        html = documents.invoice_html(invoice)
        self.assertIn(f"Down payment: {down_payment.code} Anzahlung", html)
        self.assertNotIn(down_payment.owned_by.get_short_name(), html)

    def test_stationery(self):
        """Installations add their stationery, the others get the base"""
        offer = factories.OfferFactory.create()
        self.assertNotIn("feinheit-wordmark", documents.offer_html(offer))
        with override_settings(NAMESPACE="feinheit"):
            html = documents.offer_html(offer)
            self.assertIn("feinheit-wordmark", html)
            self.assertIn("Inter-regular.ttf", html)
            # The footer is one CSS string, not broken by a formatter
            self.assertIn('www.feinheit.ch, beratung@feinheit.ch";', html)
            self.assertTrue(documents.render_offer(offer).startswith(b"%PDF"))

    def test_css_string(self):
        """Texts in the page's margin boxes are CSS strings"""
        self.assertEqual(
            documents.css_string('A "B" \\ C\nD'), '"A \\"B\\" \\\\ C\\A D"'
        )
        self.assertEqual(
            documents.page_numbers(),
            '"Page " counter(page) " of " counter(pages) ""',
        )

    def test_views(self):
        """The PDF views render with WeasyPrint when asked to"""
        offer = self.offer_with_sections()
        project = offer.project
        invoice = factories.InvoiceFactory.create(
            project=project,
            subtotal=Decimal(100),
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )
        self.client.force_login(project.owned_by)

        for url, params in [
            (offer.urls["pdf"], {"signature_line": "1"}),
            (project.urls["offers_pdf"], {"signature_line": "1"}),
            (invoice.urls["pdf"], {}),
            ("/invoices/", {"export": "pdf"}),
            (f"/invoices/reminders/{invoice.customer_id}/{invoice.contact_id}/", {}),
        ]:
            with self.subTest(url=url):
                response = self.client.get(url, {"renderer": "weasyprint"} | params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["content-type"], "application/pdf")
                self.assertTrue(response.content.startswith(b"%PDF"))
