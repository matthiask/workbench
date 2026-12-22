import datetime as dt

from django.test import TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.invoices.models import Invoice
from workbench.invoices.test_invoices import invoice_to_dict
from workbench.reporting.models import FreezeDate
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL
from workbench.tools.validation import in_days


class FreezingTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_freezing(self):
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        FreezeDate.objects.create(up_to=dt.date(2024, 12, 31))
        url = project.urls["createinvoice"] + "?type=fixed"

        # Directly creating the invoice fails.
        response = self.client.post(
            url,
            {
                "invoiced_on": "2024-12-31",
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": 2500,
                "third_party_costs": 0,
            },
        )
        self.assertContains(
            response,
            "Cannot create an invoice with a date of 31.12.2024 or earlier anymore.",
        )

        response = self.client.post(
            url,
            {
                "invoiced_on": "2025-01-01",
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": 2500,
                "third_party_costs": 0,
            },
        )

        invoice = Invoice.objects.get()

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice) | {"invoiced_on": "2024-12-31"},
        )
        self.assertContains(
            response,
            "Cannot create an invoice with a date of 31.12.2024 or earlier anymore.",
        )

        person = project.contact
        response = self.client.post(
            f"/recurring-invoices/create/?contact={person.pk}",
            {
                "customer": person.organization_id,
                "contact": person.id,
                "title": "recur",
                "owned_by": person.primary_contact_id,
                "starts_on": "2024-12-31",
                "periodicity": "yearly",
                "create_invoice_on_day": -20,
                "subtotal": 500,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "third_party_costs": 0,
                "postal_address": "Anything\nStreet\nCity",
            },
        )
        self.assertContains(
            response,
            "Cannot create a recurring invoice with a start date of 31.12.2024 or earlier anymore.",
        )

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": "2024-12-31",
            },
        )
        self.assertContains(
            response,
            "Cannot close a project with a date of 31.12.2024 or earlier anymore.",
        )
        # print(response, response.content.decode("utf-8"))

        project.closed_on = dt.date(2024, 12, 31)
        project.save()

        # Reopening a frozen project needs a confirmation
        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "type": project.type,
            "closed_on": "",
        }
        response = self.client.post(project.urls["update"], data)
        self.assertContains(
            response,
            "This project has been closed on or before 31.12.2024. Reopening it"
            " or changing the closing date changes the statistics of frozen"
            " periods.",
        )
        response = self.client.post(
            project.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "reopen-frozen-project"},
        )
        self.assertRedirects(response, project.urls["detail"])
        project.refresh_from_db()
        self.assertIsNone(project.closed_on)

    def test_invoice_in_preparation_is_not_freezed(self):
        FreezeDate.objects.create(up_to=dt.date(2024, 12, 31))

        invoice = factories.InvoiceFactory.create(
            invoiced_on=dt.date(2024, 12, 15),
            postal_address="A\nB\nC",
        )

        self.client.force_login(invoice.owned_by)
        response = self.client.get(invoice.urls["update"])

        self.assertNotContains(
            response,
            "This invoice is freezed, only a small subset of fields are editable.",
        )

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice)
            | {
                "status": Invoice.SENT,
                "due_on": dt.date.today().isoformat(),
            },
        )
        self.assertContains(
            response,
            "Cannot create an invoice with a date of 31.12.2024 or earlier anymore.",
        )

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice)
            | {
                "status": Invoice.SENT,
                "invoiced_on": in_days(0).isoformat(),
                "due_on": in_days(15).isoformat(),
            },
        )
        self.assertRedirects(response, invoice.urls["detail"])

        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)
        self.assertEqual(invoice.invoiced_on, in_days(0))

    def test_freezed_invoice_update(self):
        FreezeDate.objects.create(up_to=dt.date(2024, 12, 31))

        invoice = factories.InvoiceFactory.create(
            invoiced_on=dt.date(2024, 12, 15),
            due_on=dt.date(2025, 1, 1),
            status=Invoice.SENT,
            postal_address="A\nB\nC",
        )

        self.client.force_login(invoice.owned_by)
        response = self.client.get(invoice.urls["update"])

        self.assertContains(
            response,
            "This invoice is freezed, only a small subset of fields are editable.",
        )

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice)
            | {
                "status": Invoice.PAID,
                "closed_on": in_days(0).isoformat(),
                "payment_notice": "Whatevs",
            },
        )
        self.assertRedirects(response, invoice.urls["detail"])

        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.PAID)
        self.assertEqual(invoice.closed_on, in_days(0))
        self.assertEqual(invoice.payment_notice, "Whatevs")

    def test_freezed_invoice_postpone_reminders(self):
        """Reminders of frozen invoices can still be postponed"""
        FreezeDate.objects.create(up_to=dt.date(2024, 12, 31))
        invoice = factories.InvoiceFactory.create(
            invoiced_on=dt.date(2024, 12, 15),
            due_on=dt.date(2025, 1, 1),
            status=Invoice.SENT,
            postal_address="A\nB\nC",
        )

        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["postpone_reminders"],
            {"modal-postpone_reminders_until": in_days(14).isoformat()},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        invoice.refresh_from_db()
        self.assertEqual(invoice.postpone_reminders_until, in_days(14))

    def test_sent_invoice_not_backdated_into_frozen_period(self):
        """Sent invoices cannot be moved into the frozen period either"""
        FreezeDate.objects.create(up_to=in_days(-30))
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-10),
            due_on=in_days(5),
            status=Invoice.SENT,
            subtotal=100,
            postal_address="A\nB\nC",
        )

        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice)
            | {
                "invoiced_on": in_days(-40).isoformat(),
                WarningsForm.ignore_warnings_id: "maybe-unintentional-invoice-change",
            },
        )
        self.assertContains(response, "Cannot create an invoice with a date of")
        invoice.refresh_from_db()
        self.assertEqual(invoice.invoiced_on, in_days(-10))

    def test_freezed_paid_or_archived_invoice_update(self):
        """Paid frozen invoices with a payment keep their status, closing date
        and payment notice (the API refuses changing them), only the subset of fields
        changes; archived invoices are frozen whatever their date"""
        FreezeDate.objects.create(up_to=dt.date(2024, 12, 31))
        paid = factories.InvoiceFactory.create(
            invoiced_on=dt.date(2024, 12, 15),
            due_on=dt.date(2025, 1, 1),
            status=Invoice.PAID,
            closed_on=dt.date(2024, 12, 20),
            payment_notice="Paid",
            subtotal=100,
            postal_address="A\nB\nC",
        )
        payment = factories.CreditEntryFactory.create(invoice=paid)
        self.client.force_login(paid.owned_by)
        response = self.client.post(
            paid.urls["update"],
            invoice_to_dict(paid)
            | {
                "title": "New title",
                "status": Invoice.SENT,
                "closed_on": "",
                "payment_notice": "",
                "subtotal": "999",
                WarningsForm.ignore_warnings_id: "maybe-unintentional-invoice-change",
            },
        )
        self.assertRedirects(response, paid.urls["detail"])
        paid.refresh_from_db()
        self.assertEqual(
            (
                paid.title,
                paid.status,
                paid.closed_on,
                paid.payment_notice,
                paid.subtotal,
            ),
            ("New title", Invoice.PAID, dt.date(2024, 12, 20), "Paid", 100),
        )
        response = self.client.patch(
            f"/api/invoices/{paid.pk}/",
            {"status": "sent"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        paid.refresh_from_db()
        self.assertEqual(paid.status, Invoice.PAID)

        # The payment was for another invoice: it's open again, amounts and
        # dates stay
        payment.invoice = None
        payment.save()
        url = f"/api/invoices/{paid.pk}/"
        response = self.client.patch(
            url, {"status": "sent"}, content_type="application/json"
        )
        warnings = ["status-unexpected", "status-change-but-already-closed"]
        self.assertEqual(
            [e["code"] for e in response.json()["detail"] if "code" in e], warnings
        )
        response = self.client.patch(
            url, {"status": "canceled"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        for data in [{"subtotal": "10"}, {"invoiced_on": "2024-12-16"}]:
            response = self.client.patch(url, data, content_type="application/json")
            self.assertEqual(response.status_code, 422, response.content)
        response = self.client.patch(
            f"{url}?" + "&".join(f"ignore_warnings={code}" for code in warnings),
            {"status": "sent"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        paid.refresh_from_db()
        self.assertEqual((paid.status, paid.closed_on), (Invoice.SENT, None))
        self.assertEqual(paid.invoiced_on, dt.date(2024, 12, 15))
        self.assertIn(paid, Invoice.objects.overdue())

        archived = factories.InvoiceFactory.create(
            invoiced_on=in_days(-5),
            due_on=in_days(25),
            status=Invoice.SENT,
            postal_address="A\nB\nC",
        )
        Invoice.objects.filter(pk=archived.pk).update(
            archived_at=dt.datetime.now(dt.UTC)
        )
        archived.refresh_from_db()
        self.assertTrue(archived.is_freezed)
        response = self.client.get(archived.urls["update"])
        self.assertContains(
            response,
            "This invoice is freezed, only a small subset of fields are editable.",
        )
