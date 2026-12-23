import datetime as dt

from django.test import TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.credit_control.models import CreditEntry
from workbench.invoices.models import Invoice
from workbench.reporting.models import FreezeDate
from workbench.tools.testing import MODAL, loaded_form_data
from workbench.tools.validation import in_days


class DatesTest(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_dates_far_away(self):
        """Dates outside of 1900 to 2999 are typing errors (e.g. the year 26)
        and crash reports; stored ones don't keep the form from being saved"""
        project = factories.ProjectFactory.create(closed_on=in_days(-1))
        self.client.force_login(project.owned_by)
        url = project.urls["update"]
        for day in ["0026-12-01", "9999-12-31"]:
            with self.subTest(day=day):
                data = loaded_form_data(self.client.get(url, headers=MODAL))
                response = self.client.post(
                    url, data | {"closed_on": day}, headers=MODAL
                )
                self.assertContains(response, "Dates have to be between")
        project.__class__.objects.update(closed_on=dt.date(26, 12, 1))
        data = loaded_form_data(self.client.get(url, headers=MODAL))
        response = self.client.post(url, data, headers=MODAL)
        self.assertNotContains(response, "Dates have to be between")

    def test_archive_date(self):
        """Freezing in the year 26 is a typing error too"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/credit-control/export-debtors/", {"year": 2025, "archive": "0026-12-31"}
        )
        self.assertContains(response, "Dates have to be between")
        self.assertFalse(FreezeDate.objects.exists())

    def test_projected_invoices(self):
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.put(
            f"/api/projects/{project.pk}/projected-invoices/",
            {
                "projected_invoices": [
                    {"invoiced_on": "9999-12-31", "gross_margin": 100}
                ]
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_paid_with_invalid_date(self):
        """Invalid dates are errors of the form, not of the server"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            status=Invoice.SENT,
            invoiced_on=in_days(-20),
            due_on=in_days(-5),
            postal_address="Beispiel AG\nMusterweg 1\nBern",
        )
        self.client.force_login(invoice.owned_by)
        data = loaded_form_data(self.client.get(invoice.urls["update"]))
        response = self.client.post(
            invoice.urls["update"],
            data | {"status": Invoice.PAID, "closed_on": "20266-12-23"},
        )
        self.assertContains(response, "invalid-feedback")

    def test_renumber(self):
        """Codes too large for the database are errors of the form"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)
        url = offer.project.urls["renumber_offers"]
        response = self.client.get(url, headers=MODAL)
        [name] = [
            response.context["form"].add_prefix(name)
            for name in response.context["form"].fields
            if name.startswith("offer_")
        ]
        response = self.client.post(url, {name: "2147483648"}, headers=MODAL)
        self.assertContains(response, "2147483647")

    def test_payments_of_renamed_invoices(self):
        """Payments are found by the current title of their invoice"""
        invoice = factories.InvoiceFactory.create(title="Konzept")
        entry = factories.CreditEntryFactory.create(invoice=invoice)
        invoice.title = "Umsetzung"
        invoice.save()
        self.assertEqual(list(CreditEntry.objects.search("Umsetzung")), [entry])
        self.assertFalse(CreditEntry.objects.search("Konzept").exists())
