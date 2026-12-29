import datetime as dt
import io
from decimal import Decimal
from unittest import mock

from authlib.email import render_to_mail
from django.conf import settings
from django.contrib.messages import get_messages
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.db.models import ProtectedError
from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import deactivate_all, get_language
from time_machine import travel

from workbench import factories
from workbench.contacts.models import Person
from workbench.credit_control.models import CreditEntry
from workbench.invoices import sending
from workbench.invoices.models import Invoice
from workbench.invoices.tasks import autodunning
from workbench.logbook.models import LoggedHours
from workbench.offers.models import Offer
from workbench.reporting.models import FreezeDate
from workbench.reporting.utils import effort_cost_by_project
from workbench.tools import pdf
from workbench.tools.formats import currency, local_date_format
from workbench.tools.forms import WarningsForm
from workbench.tools.pdf import PDFDocument
from workbench.tools.testing import (
    MODAL,
    check_code,
    html_mail,
    loaded_form_data,
    messages,
)
from workbench.tools.validation import in_days


def pdf_text(flowables):
    def walk(item):
        if isinstance(item, (list, tuple)):
            for child in item:
                yield from walk(child)
        elif hasattr(item, "_cellvalues"):
            yield from walk(item._cellvalues)
        elif hasattr(item, "_content"):  # KeepTogether
            yield from walk(item._content)
        elif hasattr(item, "text"):
            yield item.text
        elif isinstance(item, str):
            yield item

    return " ".join(walk(flowables))


def invoice_to_dict(invoice, **kwargs):
    return {
        "customer": invoice.customer_id or "",
        "contact": invoice.contact_id or "",
        "title": invoice.title,
        "description": invoice.description,
        "owned_by": invoice.owned_by_id,
        "subtotal": invoice.subtotal,
        "discount": invoice.discount,
        "third_party_costs": invoice.third_party_costs,
        "liable_to_vat": invoice.liable_to_vat,
        "initial-tax_rate": invoice.tax_rate,
        "tax_rate": invoice.tax_rate,
        "postal_address": invoice.postal_address,
        "status": invoice.status,
        "type": invoice.type,
        "closed_on": invoice.closed_on and invoice.closed_on.isoformat() or "",
        "invoiced_on": invoice.invoiced_on and invoice.invoiced_on.isoformat() or "",
        "due_on": invoice.due_on and invoice.due_on.isoformat() or "",
        "show_service_details": invoice.show_service_details,
        **kwargs,
    }


class InvoicesTest(TestCase):
    fixtures = ["exchangerates.json"]

    def setUp(self):
        deactivate_all()

    @travel(dt.datetime(2026, 11, 28, 23, 30, tzinfo=dt.UTC))
    def test_dates_after_midnight(self):
        """Creation dates are local: after midnight it's the next day"""
        invoice = factories.InvoiceFactory.create()
        invoice.refresh_from_db()
        self.assertEqual(invoice.pretty_status, "In preparation since 29.11.2026")

    def test_down_payment_invoice(self):
        """Down payment invoices do not have service details and validate the
        postal address (as any other invoice too)"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        url = project.urls["createinvoice"] + "?type=down-payment"
        response = self.client.get(url)
        self.assertContains(response, "Down payment")
        self.assertNotContains(response, "id_show_service_details")

        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Street\nCity",
                "subtotal": 2500,
                "third_party_costs": 0,
            },
        )
        self.assertContains(response, 'value="short-postal-address"')

        response = self.client.post(
            url,
            {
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
        self.assertRedirects(response, invoice.urls["detail"])
        self.assertAlmostEqual(invoice.subtotal, Decimal(2500))

    def test_requests_are_atomic(self):
        """A request failing halfway leaves nothing behind (ATOMIC_REQUESTS):
        no invoice without its lines"""
        service = factories.ServiceFactory.create(
            effort_type="Design", effort_rate=100, effort_hours=10
        )
        project = service.project
        self.client.force_login(project.owned_by)
        data = {
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
            "selected_services": [service.pk],
            f"source_{service.pk}": "logbook",
        }
        with (
            mock.patch(
                "workbench.invoices.models.Invoice.create_services",
                side_effect=RuntimeError("boom"),
            ),
            self.assertRaises(RuntimeError),
        ):
            self.client.post(project.urls["createinvoice"] + "?type=services", data)
        self.assertEqual(Invoice.objects.count(), 0)

    def test_accepted_offers_help_text(self):
        """The help text uses the accepted offers like the reports, budget
        retainers included"""
        project = factories.ProjectFactory.create()
        for total, retainer in [(10000, True), (3000, False)]:
            offer = factories.OfferFactory.create(
                project=project, status=Offer.ACCEPTED, is_budget_retainer=retainer
            )
            factories.ServiceFactory.create(project=project, offer=offer, cost=total)
            offer.save()
        self.client.force_login(project.owned_by)
        response = self.client.get(project.urls["createinvoice"] + "?type=fixed")
        self.assertContains(response, "Accepted offers: 13’000.00")

    def test_liable_to_vat_like_the_accepted_offers(self):
        """New invoices without offer are liable to VAT like the project's
        accepted offers if they all agree (e.g. foreign customers)"""
        project = factories.ProjectFactory.create()
        factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, liable_to_vat=False
        )
        factories.OfferFactory.create(project=project, status=Offer.DECLINED)
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"]

        for type in ["down-payment", "fixed", "services"]:
            response = self.client.get(f"{url}?type={type}")
            self.assertFalse(response.context["form"].instance.liable_to_vat, type)

        factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        response = self.client.get(f"{url}?type=down-payment")
        self.assertTrue(response.context["form"].instance.liable_to_vat)

    def test_amount_helpers(self):
        """Down payments and fixed amount invoices show the accepted offers,
        what has been invoiced so far and offer percentages of both bases;
        the rest is only filled in by fixed amount invoices, whose down
        payments are deducted when they're applied"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, discount=2000
        )
        factories.ServiceFactory.create(
            project=project, offer=offer, cost=22000, third_party_costs=2000
        )
        offer.save()
        common = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "status": Invoice.SENT,
        }
        factories.InvoiceFactory.create(
            **common, type=Invoice.FIXED, subtotal=6000, discount=1000
        )
        factories.InvoiceFactory.create(
            **common, type=Invoice.DOWN_PAYMENT, subtotal=3000
        )
        factories.InvoiceFactory.create(
            **{**common, "status": Invoice.CANCELED},
            type=Invoice.FIXED,
            subtotal=9999,
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["createinvoice"] + "?type=fixed")
        self.assertContains(
            response,
            "Accepted offers: 20’000.00 (without third party costs: 18’000.00)."
            " Invoiced so far: 5’000.00, down payments: 3’000.00"
            " (not applied yet: 3’000.00).",
        )
        self.assertContains(
            response,
            '<a href="#" data-field-value="15000.00">Fill in the rest: 15’000.00</a>',
        )
        self.assertContains(response, 'data-percentage="#id_subtotal"')
        self.assertContains(response, '<option value="20000.00">')
        self.assertContains(response, '<option value="18000.00">')
        self.assertContains(response, 'data-field-value="10000.00">50%</a>')

        response = self.client.get(project.urls["createinvoice"] + "?type=down-payment")
        self.assertContains(response, "Invoiced so far: 5’000.00")
        self.assertNotContains(response, "Fill in the rest")
        self.assertContains(response, 'data-percentage="#id_subtotal"')

        # Editing an invoice in preparation leaves itself out
        invoice = factories.InvoiceFactory.create(
            **{**common, "status": Invoice.IN_PREPARATION},
            type=Invoice.FIXED,
            subtotal=4000,
        )
        response = self.client.get(invoice.urls["update"])
        self.assertContains(response, "Invoiced so far: 5’000.00")
        self.assertContains(response, 'data-field-value="15000.00"')

        # Down payments in preparation can't be applied yet
        factories.InvoiceFactory.create(
            **{**common, "status": Invoice.IN_PREPARATION},
            type=Invoice.DOWN_PAYMENT,
            subtotal=1000,
        )
        response = self.client.get(project.urls["createinvoice"] + "?type=fixed")
        # Invoices in preparation are listed separately, they haven't been
        # invoiced yet
        self.assertContains(
            response,
            "Invoiced so far: 5’000.00, down payments: 3’000.00"
            " (not applied yet: 3’000.00). Invoices in preparation: 5’000.00.",
        )
        self.assertContains(response, 'data-field-value="15000.00"')

        # Credits lower what has been invoiced, like in the reports
        factories.InvoiceFactory.create(**common, type=Invoice.CREDIT, subtotal=-2000)
        response = self.client.get(project.urls["createinvoice"] + "?type=fixed")
        self.assertContains(response, "Invoiced so far: 3’000.00")
        self.assertContains(response, 'data-field-value="17000.00"')

        # Percentages are rounded to 5 cents
        factories.ServiceFactory.create(
            project=project, offer=offer, cost=Decimal("0.05")
        )
        offer.save()
        response = self.client.get(project.urls["createinvoice"] + "?type=fixed")
        self.assertContains(response, 'data-field-value="10000.05">50%</a>')

        # Projects without accepted offers have nothing to show
        other = factories.ProjectFactory.create(owned_by=project.owned_by)
        response = self.client.get(other.urls["createinvoice"] + "?type=fixed")
        self.assertNotContains(response, "Accepted offers")
        self.assertNotContains(response, "data-percentage")

    def test_services_invoiced_already(self):
        """Invoicing services again is a warning"""
        service = factories.ServiceFactory.create(
            title="Design", effort_type="Design", effort_rate=100, effort_hours=10
        )
        project = service.project
        factories.LoggedHoursFactory.create(service=service, hours=4)
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook(project.services.all())
        self.client.force_login(project.owned_by)

        data = {
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
            "selected_services": [service.pk],
            # Another one is in preparation
            WarningsForm.ignore_warnings_id: "already-one-in-preparation",
        }
        # Services which have been invoiced completely are hidden, but may
        # be selected
        url = project.urls["createinvoice"] + "?type=services"
        offer = {f"source_{service.pk}": "offer"}
        logbook = {f"source_{service.pk}": "logbook"}
        response = self.client.post(url, data | offer)
        self.assertContains(response, "services-invoiced-already")
        self.assertContains(
            response, "Some services have been invoiced already: Design"
        )
        response = self.client.post(
            url,
            data
            | offer
            | {
                WarningsForm.ignore_warnings_id: "already-one-in-preparation services-invoiced-already"
            },
        )
        self.assertEqual(response.status_code, 302)

        from_offer = Invoice.objects.latest("pk")

        # Invoicing new work from the logbook again is the normal case
        from_offer.delete()
        factories.LoggedHoursFactory.create(service=service, hours=2)
        response = self.client.post(url, data | logbook)
        self.assertEqual(response.status_code, 302)

        # After invoicing the offer, the logbook has the surplus: what has
        # been logged afterwards
        response = self.client.post(
            url,
            data
            | offer
            | {
                WarningsForm.ignore_warnings_id: "already-one-in-preparation services-invoiced-already"
            },
        )
        self.assertEqual(response.status_code, 302)
        factories.LoggedHoursFactory.create(service=service, hours=1)
        response = self.client.post(url, data | logbook)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Invoice.objects.latest("pk").subtotal, 100)

    def test_services_invoice_released_retainer(self):
        """Services releasing an accepted budget retainer default to the
        logbook, the retainer's services have been invoiced as offered"""
        project = factories.ProjectFactory.create()
        retainer = factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, is_budget_retainer=True
        )
        retained = factories.ServiceFactory.create(
            project=project, offer=retainer, effort_rate=100, effort_hours=20
        )
        released = factories.ServiceFactory.create(
            project=project, effort_rate=100, effort_hours=5
        )
        self.client.force_login(project.owned_by)
        form = self.client.get(
            project.urls["createinvoice"] + "?type=services"
        ).context["form"]
        self.assertEqual(form[f"source_{retained.pk}"].value(), "offer")
        self.assertEqual(form[f"source_{released.pk}"].value(), "logbook")

    def test_services_invoice_mixing_sources(self):
        """One invoice may contain services as offered and as logged, and
        disable logging only on some of them. After invoicing the offer,
        everything logged afterwards is the surplus"""
        project = factories.ProjectFactory.create()
        capped = factories.ServiceFactory.create(
            project=project,
            title="Capped",
            effort_type="Design",
            effort_rate=100,
            effort_hours=10,
        )
        maintenance = factories.ServiceFactory.create(
            project=project, title="Maintenance", effort_type="Dev", effort_rate=200
        )
        factories.LoggedHoursFactory.create(service=capped, hours=3)
        factories.LoggedHoursFactory.create(service=maintenance, hours=2)
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=services"
        data = {
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
            "selected_services": [capped.pk, maintenance.pk],
            f"disable_logging_{capped.pk}": "on",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        first = Invoice.objects.get()
        self.assertEqual(first.subtotal, 1000 + 400)
        self.assertEqual(
            [(line.title, line.effort_hours) for line in first.services.all()],
            [("Capped", 10), ("Maintenance", 2)],
        )
        capped.refresh_from_db()
        maintenance.refresh_from_db()
        self.assertFalse(capped.allow_logging)
        self.assertTrue(maintenance.allow_logging)

        # 3h logged when invoicing the offer, everything logged afterwards is
        # the surplus, also if the offered hours haven't been used up
        capped.allow_logging = True
        capped.save()
        factories.LoggedHoursFactory.create(service=capped, hours=4)
        factories.LoggedHoursFactory.create(service=maintenance, hours=1)

        response = self.client.get(url)
        # What has been logged and invoiced, with links to the invoices
        form = response.context["form"]
        rows = {
            row["service"]: row
            for group in form.service_groups
            for row in group["rows"]
        }
        self.assertEqual(
            (rows[capped]["logged_hours"], rows[capped]["logged"]), (7, 700)
        )
        self.assertEqual(rows[capped]["invoiced"], 1000)
        self.assertEqual(rows[capped]["invoices"], [first])
        self.assertContains(response, f'href="{first.get_absolute_url()}"')
        self.assertEqual(form[f"source_{capped.pk}"].value(), "logbook")
        self.assertEqual(form[f"source_{maintenance.pk}"].value(), "logbook")

        response = self.client.post(
            url,
            data | {WarningsForm.ignore_warnings_id: "already-one-in-preparation"},
        )
        self.assertEqual(response.status_code, 302)
        second = Invoice.objects.latest("pk")
        self.assertEqual(
            [(line.title, line.effort_hours) for line in second.services.all()],
            [("Capped", 4), ("Maintenance", 1)],
        )
        self.assertFalse(
            LoggedHours.objects.filter(
                service__project=project, archived_at__isnull=True
            ).exists()
        )

    def services_invoice_data(self, project, **kwargs):
        return {
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
        } | kwargs

    def test_offer_discount_only_once(self):
        """The offer's discount is only proposed when invoicing it the first
        time"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project, discount=100, status=Offer.OFFERED
        )
        service = factories.ServiceFactory.create(
            project=project, offer=offer, cost=1000
        )
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + f"?type=services&offer={offer.pk}"
        self.assertEqual(self.client.get(url).context["form"]["discount"].value(), 100)
        response = self.client.post(
            url,
            self.services_invoice_data(
                project, discount="100", selected_services=[service.pk]
            ),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(url).context["form"]["discount"].value(), 0)

    def test_offer_discount_until_given(self):
        """Invoicing an offer proposes its discount until an invoice of its
        services carries a discount, also after a partial invoice without
        one; cancelled invoices don't count"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project, discount=100, status=Offer.OFFERED
        )
        first, _second = [
            factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
            for _i in range(2)
        ]
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + f"?type=services&offer={offer.pk}"

        def invoice(service, discount):
            response = self.client.post(
                project.urls["createinvoice"] + "?type=services",
                self.services_invoice_data(
                    project, discount=discount, selected_services=[service.pk]
                ),
            )
            self.assertEqual(response.status_code, 302)
            return Invoice.objects.latest("pk")

        partial = invoice(first, "0")
        self.assertEqual(self.client.get(url).context["form"]["discount"].value(), 100)

        partial.delete()
        discounted = invoice(first, "100")
        self.assertEqual(self.client.get(url).context["form"]["discount"].value(), 0)

        discounted.status = Invoice.CANCELED
        discounted.save()
        self.assertEqual(self.client.get(url).context["form"]["discount"].value(), 100)

        # Invoices on the project start without discount
        response = self.client.get(project.urls["createinvoice"] + "?type=services")
        self.assertEqual(response.context["form"]["discount"].value(), 0)

    def test_discount_help(self):
        """Services invoices show the discounts of the offers, what the
        invoices gave so far and fill in the rest or a percentage of the
        services excl. third party costs; the rows know their third party
        costs"""
        project = factories.ProjectFactory.create()
        concept = factories.OfferFactory.create(
            project=project, title="Konzept", status=Offer.ACCEPTED, discount=2000
        )
        design = factories.ServiceFactory.create(
            project=project, offer=concept, cost=22000, third_party_costs=2000
        )
        concept.save()
        build = factories.OfferFactory.create(
            project=project, title="Umsetzung", status=Offer.OFFERED, discount=2000
        )
        factories.ServiceFactory.create(project=project, offer=build, cost=40000)
        build.save()
        draft = factories.OfferFactory.create(
            project=project, title="Phase 2", discount=300
        )
        factories.ServiceFactory.create(project=project, offer=draft, cost=1000)
        draft.save()
        common = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
        }
        factories.InvoiceFactory.create(
            **common, status=Invoice.SENT, subtotal=5000, discount=500
        )
        factories.InvoiceFactory.create(
            **common, status=Invoice.CANCELED, subtotal=5000, discount=900
        )
        # The final invoice deducts the down payment after its discount, the
        # customer doesn't get it
        factories.InvoiceFactory.create(
            **common,
            type=Invoice.DOWN_PAYMENT,
            status=Invoice.SENT,
            subtotal=1000,
            discount=100,
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["createinvoice"] + "?type=services")
        self.assertContains(
            response,
            f"Offer {concept.code} Konzept: discount 2’000.00 (10.0% of the"
            " services excl. third party costs).",
        )
        self.assertContains(
            response,
            f"Offer {build.code} Umsetzung (not accepted yet): discount"
            " 2’000.00 (5.0% of the services excl. third party costs).",
        )
        self.assertContains(
            response,
            f"Offer {draft.code} Phase 2 (in preparation): discount"
            " 300.00 (30.0% of the services excl. third party costs).",
        )
        self.assertContains(
            response,
            "The accepted offers granted discounts of 2’000.00, the invoices"
            " so far gave 500.00.",
        )
        # Offers in preparation are only an information
        self.assertNotContains(response, 'data-percentage-value="30.0"')
        self.assertContains(
            response,
            '<a href="#" data-field-value="1500.00" data-field-target="#id_discount">'
            "Remaining discount: 1’500.00</a>",
        )
        self.assertContains(response, 'data-percentage-value="10.0"')
        self.assertContains(response, 'data-percentage-value="5.0"')
        self.assertContains(response, 'data-percentage="#id_discount"')
        self.assertContains(response, 'data-third-party-costs="2000.00"')

        # Editing an invoice in preparation: its own lines are the base, its
        # own discount doesn't count as given
        invoice = factories.InvoiceFactory.create(
            **common, type=Invoice.SERVICES, discount=300
        )
        invoice.create_services_from_offer([design])
        response = self.client.get(invoice.urls["update"])
        self.assertContains(response, "the invoices so far gave 500.00.")
        self.assertContains(response, 'data-percentage-base="20000.00"')

        # Invoices in preparation are listed separately
        response = self.client.get(project.urls["createinvoice"] + "?type=services")
        self.assertContains(
            response,
            "the invoices so far gave 500.00, invoices in preparation 300.00.",
        )
        self.assertContains(response, 'data-field-value="1500.00"')

        # Without discounted offers there's nothing to show
        concept.discount = build.discount = draft.discount = 0
        concept.save()
        build.save()
        draft.save()
        response = self.client.get(project.urls["createinvoice"] + "?type=services")
        self.assertNotContains(response, "granted discounts")
        self.assertNotContains(response, 'data-percentage="#id_discount"')

    def test_declined_services_default_to_logbook(self):
        """Declined offers aren't a budget, their services are invoiced as
        logged"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, status=Offer.DECLINED)
        service = factories.ServiceFactory.create(
            project=project,
            offer=offer,
            effort_type="Dev",
            effort_rate=100,
            effort_hours=10,
        )
        factories.LoggedHoursFactory.create(service=service, hours=2)
        self.client.force_login(project.owned_by)
        form = self.client.get(
            project.urls["createinvoice"] + "?type=services"
        ).context["form"]
        self.assertEqual(form[f"source_{service.pk}"].value(), "logbook")

    def test_nothing_offered_isnt_invoiced_as_offered(self):
        """Services without offered hours or costs can't be invoiced as
        offered, that would archive the logged work without invoicing it"""
        service = factories.ServiceFactory.create(effort_type="Dev", effort_rate=100)
        project = service.project
        factories.LoggedHoursFactory.create(service=service, hours=3)
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=services"
        form = self.client.get(url).context["form"]
        self.assertEqual(
            [value for value, _label in form.fields[f"source_{service.pk}"].choices],
            ["logbook"],
        )
        response = self.client.post(
            url,
            self.services_invoice_data(
                project,
                selected_services=[service.pk],
                **{f"source_{service.pk}": "offer"},
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Invoice.objects.exists())

    def test_hidden_services_with_errors_are_shown(self):
        """Services without anything to invoice are hidden, but not when
        they have errors"""
        service = factories.ServiceFactory.create(effort_type="Dev", effort_rate=100)
        project = service.project
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=services"

        def hidden(form):
            return [
                row["hidden"] for group in form.service_groups for row in group["rows"]
            ]

        self.assertEqual(hidden(self.client.get(url).context["form"]), [True])
        response = self.client.post(
            url,
            self.services_invoice_data(
                project, **{f"effort_hours_{service.pk}": "abc"}
            ),
        )
        self.assertEqual(hidden(response.context["form"]), [False])

    def test_logged_work_not_offered(self):
        """Invoicing as offered doesn't invoice logged work of another kind
        than offered (costs instead of hours or the other way round), which
        may be intentional; the row says so"""
        hours_offered = factories.ServiceFactory.create(
            title="Design", effort_type="Dev", effort_rate=100, effort_hours=10
        )
        project = hours_offered.project
        cost_offered = factories.ServiceFactory.create(
            project=project, title="Freelancer", cost=1000, effort_rate=100
        )
        factories.LoggedCostFactory.create(service=hours_offered, cost=200)
        factories.LoggedHoursFactory.create(service=cost_offered, hours=3)
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=services"
        form = self.client.get(url).context["form"]
        self.assertEqual(
            {
                row["service"]: [str(hint) for hint in row["offer_hints"]]
                for group in form.service_groups
                for row in group["rows"]
            },
            {
                hours_offered: ["Logged costs of 200.00 aren't invoiced as offered."],
                cost_offered: ["Logged hours (3.0h) aren't invoiced as offered."],
            },
        )
        response = self.client.post(
            url,
            self.services_invoice_data(
                project, selected_services=[hours_offered.pk, cost_offered.pk]
            ),
        )
        self.assertEqual(response.status_code, 302)

    def test_lines_overridden_to_zero(self):
        """Selected services are invoiced, also with 0 (their entries are
        written off)"""
        service = factories.ServiceFactory.create(effort_type="Dev", effort_rate=100)
        project = service.project
        factories.LoggedHoursFactory.create(service=service, hours=3)
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["createinvoice"] + "?type=services",
            self.services_invoice_data(
                project,
                selected_services=[service.pk],
                **{
                    f"effort_hours_{service.pk}": "0",
                },
            ),
        )
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get()
        self.assertEqual(
            [(line.effort_hours, line.service_cost) for line in invoice.services.all()],
            [(0, 0)],
        )
        self.assertFalse(
            LoggedHours.objects.filter(
                service=service, archived_at__isnull=True
            ).exists()
        )

        # Also without anything to invoice
        nothing = factories.ServiceFactory.create(project=project, title="Nothing")
        response = self.client.post(
            project.urls["createinvoice"] + "?type=services",
            self.services_invoice_data(
                project,
                selected_services=[nothing.pk],
                **{WarningsForm.ignore_warnings_id: "already-one-in-preparation"},
            ),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            [line.title for line in Invoice.objects.latest("pk").services.all()],
            ["Nothing"],
        )

    def test_discount_with_logbook_cutoff_date(self):
        """The discount can't be larger than the lines actually invoiced, the
        logbook cutoff date applies"""
        service = factories.ServiceFactory.create(effort_type="Dev", effort_rate=100)
        project = service.project
        factories.LoggedHoursFactory.create(
            service=service, hours=2, rendered_on=in_days(-10)
        )
        factories.LoggedHoursFactory.create(
            service=service, hours=3, rendered_on=in_days(0)
        )
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["createinvoice"] + "?type=services",
            self.services_invoice_data(
                project,
                selected_services=[service.pk],
                discount="300",
                logbook_cutoff_date=in_days(-5).isoformat(),
                **{f"effort_hours_{service.pk}": "5.0", f"cost_{service.pk}": "0.00"},
            ),
        )
        self.assertContains(response, "The discount is larger than the subtotal.")
        self.assertEqual(Invoice.objects.count(), 0)

    def test_lines_without_negative_values(self):
        """The lines of a new services invoice have no negative values"""
        service = factories.ServiceFactory.create(effort_type="Dev", effort_rate=100)
        project = service.project
        factories.LoggedHoursFactory.create(service=service, hours=2)
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["createinvoice"] + "?type=services",
            self.services_invoice_data(
                project,
                selected_services=[service.pk],
                **{f"effort_hours_{service.pk}": "-2", f"cost_{service.pk}": "0.00"},
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Invoice.objects.count(), 0)

    def test_line_form_without_negative_values(self):
        """Invoice lines have no negative values in the web form either"""
        invoice = factories.InvoiceFactory.create(type=Invoice.SERVICES)
        invoice.services.create(title="Design", cost=1000)
        invoice.save()
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["createservice"],
            {
                "title": "Correction",
                "effort_type": "Design",
                "effort_hours": "-1",
                "effort_rate": "100",
            },
            headers=MODAL,
        )
        self.assertContains(response, "greater than or equal to 0")
        self.assertEqual(invoice.services.count(), 1)

    def test_unchanged_amounts_follow_the_source(self):
        """The form fills in the source's hours and costs; unless they have
        been changed, the source's are invoiced (the cutoff date applies),
        without entries logged after loading the form"""
        service = factories.ServiceFactory.create(effort_type="Dev", effort_rate=100)
        project = service.project
        factories.LoggedHoursFactory.create(
            service=service, hours=2, rendered_on=in_days(-10)
        )
        factories.LoggedHoursFactory.create(
            service=service, hours=3, rendered_on=in_days(0)
        )
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=services"
        form = self.client.get(url).context["form"]
        self.assertEqual(form[f"effort_hours_{service.pk}"].value(), 5)
        data = self.services_invoice_data(
            project,
            selected_services=[service.pk],
            **{f"effort_hours_{service.pk}": "5.0", f"cost_{service.pk}": "0.00"},
        )
        response = self.client.post(
            url, data | {"logbook_cutoff_date": in_days(-5).isoformat()}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Invoice.objects.get().services.get().effort_hours, 2)

        # Entries logged after loading the form weren't shown, they stay for
        # the next invoice
        factories.LoggedHoursFactory.create(service=service, hours=1)
        form = self.client.get(url).context["form"]
        self.assertEqual(form[f"effort_hours_{service.pk}"].value(), 4)
        loaded_at = form["loaded_at"].value()
        later = factories.LoggedHoursFactory.create(
            service=service,
            hours=5,
            created_at=timezone.now() + dt.timedelta(seconds=1),
        )
        response = self.client.post(
            url,
            data
            | {
                "loaded_at": loaded_at,
                f"effort_hours_{service.pk}": "4.0",
                WarningsForm.ignore_warnings_id: "already-one-in-preparation",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Invoice.objects.latest("pk").services.get().effort_hours, 4)
        later.refresh_from_db()
        self.assertIsNone(later.archived_at)

    def test_logbook_changed_since_loaded(self):
        """Entries changed, deleted or moved onto a service after loading the
        form would be linked as they are now, but the line shows the hours of
        then: warn"""
        service = factories.ServiceFactory.create(effort_type="Dev", effort_rate=100)
        project = service.project
        other = factories.ServiceFactory.create(project=project)
        entry = factories.LoggedHoursFactory.create(service=service, hours=2)
        elsewhere = factories.LoggedHoursFactory.create(service=other, hours=7)
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=services"
        form = self.client.get(url).context["form"]
        data = self.services_invoice_data(
            project,
            selected_services=[service.pk],
            loaded_at=form["loaded_at"].value(),
            **{f"effort_hours_{service.pk}": "2.0", f"cost_{service.pk}": "0.00"},
        )

        for change in [
            lambda: LoggedHours.objects.filter(pk=entry.pk).update(hours=4),
            lambda: LoggedHours.objects.filter(pk=elsewhere.pk).update(service=service),
            lambda: LoggedHours.objects.filter(pk=entry.pk).delete(),
        ]:
            with self.subTest(change=change):
                change()
                response = self.client.post(url, data)
                self.assertContains(response, 'value="logbook-changed"')

    def test_offered_lines_respect_the_cutoff_date(self):
        """Lines invoiced as offered only take the entries up to the logbook
        cutoff date, later ones stay for the next invoice"""
        service = factories.ServiceFactory.create(
            effort_type="Dev", effort_rate=100, effort_hours=10
        )
        project = service.project
        early = factories.LoggedHoursFactory.create(
            service=service, hours=2, rendered_on=in_days(-10)
        )
        late = factories.LoggedHoursFactory.create(
            service=service, hours=3, rendered_on=in_days(0)
        )
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["createinvoice"] + "?type=services",
            self.services_invoice_data(
                project,
                selected_services=[service.pk],
                logbook_cutoff_date=in_days(-5).isoformat(),
            ),
        )
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.services.get().effort_hours, 10)
        early.refresh_from_db()
        late.refresh_from_db()
        self.assertEqual(early.invoice_service.invoice, invoice)
        self.assertIsNone(late.invoice_service)
        self.assertEqual(invoice.service_period_until, in_days(-10))

    def test_services_invoice_edited_lines(self):
        """The lines' texts and amounts may be changed when creating the
        invoice, empty fields are taken from the service and the source"""
        project = factories.ProjectFactory.create()
        design = factories.ServiceFactory.create(
            project=project,
            title="Design",
            description="Screens",
            effort_type="Design",
            effort_rate=100,
            effort_hours=10,
        )
        hosting = factories.ServiceFactory.create(
            project=project, title="Hosting", cost=500
        )
        hours = factories.LoggedHoursFactory.create(service=design, hours=3)
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=services"
        response = self.client.get(url)
        form = response.context["form"]
        self.assertEqual(form[f"effort_hours_{design.pk}"].value(), 10)
        self.assertContains(response, 'data-hours="3.0"')

        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "8.10",
                "postal_address": "Anything\nStreet\nCity",
                "selected_services": [design.pk, hosting.pk],
                f"source_{design.pk}": "logbook",
                f"title_{design.pk}": "Design, first part",
                f"description_{design.pk}": "",
                f"effort_hours_{design.pk}": "2.5",
                f"effort_rate_{design.pk}": "90",
                f"effort_type_{design.pk}": "Visual design",
                f"cost_{hosting.pk}": "450",
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get()
        self.assertEqual(
            [
                (line.title, line.description, line.effort_hours, line.service_cost)
                for line in invoice.services.all()
            ],
            [
                # The description has been cleared
                ("Design, first part", "", 2.5, 225),
                ("Hosting", "", None, 450),
            ],
        )
        self.assertEqual(invoice.services.first().effort_type, "Visual design")
        # The source still decides which entries the line takes
        hours.refresh_from_db()
        self.assertEqual(hours.invoice_service.title, "Design, first part")

    def test_services_invoice_totals(self):
        """The services table has the totals with the discount and the down
        payments, which the browser computes from their amounts"""
        service = factories.ServiceFactory.create(cost=1000)
        project = service.project
        down_payment = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.DOWN_PAYMENT,
            subtotal=300,
            invoiced_on=in_days(0),
            due_on=in_days(15),
            status=Invoice.SENT,
            postal_address="Anything\nStreet\nCity",
        )
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=services"
        response = self.client.get(url)
        self.assertContains(response, "data-invoice-form")
        self.assertContains(response, 'data-down-payment="300.00"')
        self.assertContains(response, 'name="discount"')

        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "discount": "100",
                "liable_to_vat": "1",
                "tax_rate": "8.10",
                "postal_address": "Anything\nStreet\nCity",
                "selected_services": [service.pk],
                "apply_down_payment": [down_payment.pk],
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.latest("pk")
        self.assertEqual(
            (invoice.subtotal, invoice.total_excl_tax, invoice.total),
            (1000, 600, Decimal("648.60")),
        )

    def test_services_of_offers_in_preparation_default_to_logbook(self):
        """Offers which haven't been sent haven't been offered: their
        services default to the logbook; service groups are budgets like
        services without offer"""
        project = factories.ProjectFactory.create()
        draft = factories.OfferFactory.create(
            project=project, status=Offer.IN_PREPARATION
        )
        offered = factories.OfferFactory.create(project=project, status=Offer.OFFERED)
        in_draft = factories.ServiceFactory.create(
            project=project, offer=draft, cost=100
        )
        sent = factories.ServiceFactory.create(project=project, offer=offered, cost=100)
        without_offer = factories.ServiceFactory.create(project=project, cost=100)
        in_group = factories.ServiceFactory.create(
            project=project,
            offer=factories.OfferFactory.create(
                project=project, status=Offer.SERVICE_GROUP
            ),
            cost=100,
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["createinvoice"] + "?type=services")
        f = response.context["form"]
        self.assertEqual(f[f"source_{in_draft.pk}"].value(), "logbook")
        self.assertEqual(f[f"source_{sent.pk}"].value(), "offer")
        self.assertEqual(f[f"source_{without_offer.pk}"].value(), "offer")
        self.assertEqual(f[f"source_{in_group.pk}"].value(), "offer")

        # Offers put back into preparation for editing have been sent
        draft.offered_on = in_days(-10)
        draft.save()
        response = self.client.get(project.urls["createinvoice"] + "?type=services")
        f = response.context["form"]
        self.assertEqual(f[f"source_{in_draft.pk}"].value(), "offer")

    def test_invoice_offer_in_preparation(self):
        """Invoicing an offer which hasn't been sent preselects the services
        with something logged, the others have nothing to invoice"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        logged = factories.ServiceFactory.create(project=project, offer=offer, cost=100)
        factories.LoggedCostFactory.create(service=logged, cost=50)
        nothing = factories.ServiceFactory.create(
            project=project, offer=offer, cost=100
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(
            project.urls["createinvoice"] + f"?type=services&offer={offer.pk}"
        )
        f = response.context["form"]
        self.assertEqual(f[f"source_{nothing.pk}"].value(), "logbook")
        self.assertEqual(f["selected_services"].value(), [logged.pk])

    def test_create_service_invoice_for_one_offer(self):
        """The menu of an offer creates invoices with its title, description and
        services with something to invoice, each with its default source"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project,
            title="Phase 2",
            description="Scope of phase 2",
            status=Offer.OFFERED,
            offered_on=in_days(-1),
            valid_until=in_days(30),
        )
        logged = factories.ServiceFactory.create(
            project=project, offer=offer, effort_type="Programming", effort_rate=180
        )
        factories.LoggedHoursFactory.create(service=logged, hours=2)
        nothing_logged = factories.ServiceFactory.create(
            project=project, offer=offer, cost=100
        )
        # Nothing offered, nothing logged
        factories.ServiceFactory.create(project=project, offer=offer)
        other = factories.ServiceFactory.create(
            project=project, effort_type="Programming", effort_rate=180
        )
        factories.LoggedHoursFactory.create(service=other, hours=1)
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["detail"])
        self.assertContains(response, f"?type=services&amp;offer={offer.pk}")

        def form(query):
            response = self.client.get(project.urls["createinvoice"] + query)
            self.assertEqual(response.status_code, 200)
            return response.context["form"]

        f = form(f"?type=services&offer={offer.pk}")
        self.assertEqual(f.offer_filter, [(offer, True)])
        self.assertEqual(f["title"].value(), f"{project.title} - Phase 2")
        self.assertEqual(f["description"].value(), "Scope of phase 2")
        self.assertEqual(f["selected_services"].value(), [logged.pk, nothing_logged.pk])
        # Nothing offered means invoicing the logbook
        self.assertEqual(f[f"source_{logged.pk}"].value(), "logbook")
        self.assertEqual(f[f"source_{nothing_logged.pk}"].value(), "offer")

        # With an offer, only its services with something to invoice are
        # visible, all others are hidden until they're wanted
        def visible(f):
            return [
                row["service"].id
                for group in f.service_groups
                for row in group["rows"]
                if not row["hidden"]
            ]

        self.assertEqual(visible(f), [logged.pk, nothing_logged.pk])
        self.assertTrue(f.has_hidden_services)
        self.assertIn(
            other.pk,
            [
                value
                for _group, options in f.fields["selected_services"].choices
                for value, _label in options
            ],
        )
        self.assertContains(
            self.client.get(
                project.urls["createinvoice"] + f"?type=services&offer={offer.pk}"
            ),
            "data-show-hidden-services",
        )

        # The filter offers all offers with services, also those without
        # anything to invoice
        empty = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=empty)
        f = form(f"?type=services&offer={empty.pk}")
        self.assertEqual(f.offer_filter, [(offer, False), (empty, True)])
        self.assertFalse(f["selected_services"].value())

        # Offers of other projects and garbage are ignored
        for value in [factories.OfferFactory.create().pk, "abc", "%C2%B2"]:
            f = form(f"?type=services&offer={value}")
            self.assertEqual(f["title"].value(), project.title)
            self.assertFalse(f["selected_services"].value())

    def test_invoice_offer_without_optional_services(self):
        """Invoicing an offer doesn't preselect its optional services, unless
        work has been logged on them; they're invoiced as offered (maybe the
        customer ordered the option) with a hint that they're optional"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, offered_on=in_days(-10)
        )
        service = factories.ServiceFactory.create(
            project=project, offer=offer, cost=100
        )
        optional = factories.ServiceFactory.create(
            project=project, offer=offer, cost=50, is_optional=True
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(
            project.urls["createinvoice"] + f"?type=services&offer={offer.pk}"
        )
        form = response.context["form"]
        self.assertEqual(form["selected_services"].value(), [service.pk])
        self.assertIn(
            optional.pk,
            [
                value
                for _group, options in form.fields["selected_services"].choices
                for value, _label in options
            ],
        )

        factories.LoggedCostFactory.create(service=optional, cost=10)
        form = self.client.get(
            project.urls["createinvoice"] + f"?type=services&offer={offer.pk}"
        ).context["form"]
        self.assertEqual(form["selected_services"].value(), [service.pk, optional.pk])
        self.assertEqual(form[f"source_{optional.pk}"].value(), Invoice.OFFER)
        self.assertEqual(
            {
                row["service"]: [str(hint) for hint in row["offer_hints"]]
                for group in form.service_groups
                for row in group["rows"]
            },
            {
                service: [],
                optional: [
                    (
                        "Optional service: the customer may not have ordered it,"
                        " it isn't in the offer's total."
                    )
                ],
            },
        )

    def test_invoice_offer_discount(self):
        """Invoicing an offer starts with its discount"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, discount=100)
        factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
        self.client.force_login(project.owned_by)

        response = self.client.get(
            project.urls["createinvoice"] + f"?type=services&offer={offer.pk}"
        )
        self.assertEqual(response.context["form"]["discount"].value(), 100)

    def test_create_service_invoice_from_offer(self):
        """Service invoice creation from offers (services) works and results in
        the expected invoice total"""
        service = factories.ServiceFactory.create(cost=100, allow_logging=True)
        url = service.project.urls["createinvoice"] + "?type=services"
        self.client.force_login(service.project.owned_by)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "id_show_service_details")

        response = self.client.post(
            url,
            {
                "contact": service.project.contact_id,
                "title": service.project.title,
                "owned_by": service.project.owned_by_id,
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "selected_services": [service.pk],
                f"disable_logging_{service.pk}": "on",
            },
        )
        # print(response, response.content.decode("utf-8"))

        invoice = Invoice.objects.get()
        self.assertRedirects(response, invoice.urls["detail"])
        self.assertEqual(invoice.subtotal, 100)
        self.assertEqual(invoice.service_period, None)

        service.refresh_from_db()
        self.assertFalse(service.allow_logging)

        service = invoice.services.get()
        response = self.client.post(
            service.urls["update"],
            {
                "title": service.title,
                "description": service.description,
                "effort_type": service.effort_type,
                "effort_rate": service.effort_rate or "",
                "effort_hours": service.effort_hours or "",
                "cost": service.cost or "",
                "third_party_costs": service.third_party_costs or "",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        self.assertRedirects(
            self.client.post(invoice.urls["delete"]), invoice.urls["list"]
        )
        self.assertEqual(Invoice.objects.count(), 0)

    def test_hours_for_invoicing(self):
        """Invoiced hours replace the hours when valuing and invoicing logged
        work, the hours themselves stay the time spent"""
        service = factories.ServiceFactory.create(effort_rate=200)
        project = service.project
        factories.LoggedHoursFactory.create(service=service, hours=1)
        factories.LoggedHoursFactory.create(
            service=service, hours=Decimal("0.5"), hours_for_invoicing=2
        )

        gs = project.grouped_services
        self.assertEqual(gs["logged_hours"], Decimal("1.5"))
        self.assertEqual(gs["total_logged_cost"], 600)
        self.assertEqual(
            effort_cost_by_project(LoggedHours.objects.all())[project.id],
            {
                "cost": 600,
                "time_cost": 300,
                "hours_rate_undefined": 0,
                "hours": Decimal("1.5"),
            },
        )

        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([service])
        invoice.refresh_from_db()
        self.assertEqual(invoice.subtotal, 600)
        self.assertEqual(invoice.services.get().effort_hours, 3)

        self.client.force_login(project.owned_by)
        self.assertEqual(self.client.get(invoice.urls["xlsx"]).status_code, 200)
        self.assertEqual(
            self.client.get(
                reverse(
                    "projects_project_cost_by_month_and_service_xlsx",
                    args=(project.pk,),
                )
            ).status_code,
            200,
        )

    def test_create_service_invoice_from_logbook(self):
        """Service invoice creation from the logbook works and results in the
        expected invoice total"""
        project = factories.ProjectFactory.create()
        service1 = factories.ServiceFactory.create(
            project=project, title="cost-only", cost=100
        )
        service2 = factories.ServiceFactory.create(project=project, title="no-rate")
        service3 = factories.ServiceFactory.create(
            project=project,
            title="with-rate",
            effort_type="Consulting",
            effort_rate=200,
        )
        service4 = factories.ServiceFactory.create(project=project, title="nothing")

        cost = factories.LoggedCostFactory.create(
            service=service1,
            cost=10,
            description="Test",
            rendered_on=dt.date(2020, 3, 18),
        )
        hours = factories.LoggedHoursFactory.create(
            service=service1,
            hours=1,
            description="Test",
            rendered_on=dt.date(2020, 3, 20),
        )
        factories.LoggedHoursFactory.create(
            service=service2, hours=2, rendered_on=dt.date(2020, 3, 20)
        )
        factories.LoggedHoursFactory.create(
            service=service3, hours=3, rendered_on=dt.date(2020, 3, 22)
        )

        url = project.urls["createinvoice"] + "?type=services"
        self.client.force_login(project.owned_by)
        response = self.client.get(url)
        # print(response, response.content.decode("utf-8"))

        self.assertContains(
            response,
            'as logged: 10.00 <small class="bg-warning px-1">1.0h logged but no'
            " hourly rate defined.</small>",
        )
        self.assertContains(
            response,
            'as logged: 0.00 <small class="bg-warning px-1">2.0h logged but no'
            " hourly rate defined.</small>",
        )
        self.assertContains(response, "as logged: 600.00 (3.0h)")
        self.assertContains(response, "id_show_service_details")
        self.assertEqual(
            [
                row["service"]
                for group in response.context["form"].service_groups
                for row in group["rows"]
                if row["hidden"]
            ],
            [service4],
        )

        cost.service = service1
        cost.save()

        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "selected_services": [
                    service1.pk,
                    # service2.pk,  not available,
                    service3.pk,
                ],
                # Offered, invoiced as logged anyway
                f"source_{service1.pk}": "logbook",
                # service1 has hours without rate, written off
                WarningsForm.ignore_warnings_id: "hours-without-rate",
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get()
        self.assertRedirects(response, invoice.urls["detail"])
        self.assertEqual(invoice.subtotal, 610)
        self.assertEqual(invoice.service_period, "18.03.2020 - 22.03.2020")

        cost.refresh_from_db()
        self.assertEqual(cost.invoice_service.invoice, invoice)
        hours.refresh_from_db()
        self.assertEqual(hours.invoice_service.invoice, invoice)

        self.assertEqual(service1.invoice_services.get().invoice, invoice)
        self.assertFalse(service2.invoice_services.exists())
        self.assertEqual(service3.invoice_services.get().invoice, invoice)
        self.assertEqual(service4.invoice_services.count(), 0)

        # Invoiced services are hidden, their entries aren't invoiced again
        response = self.client.get(url)
        self.assertEqual(
            {
                row["service"]
                for group in response.context["form"].service_groups
                for row in group["rows"]
                if not row["hidden"]
            },
            {service2},
        )
        self.assertNotContains(response, "1.0h logged but no hourly rate defined.")
        self.assertContains(response, "2.0h logged but no hourly rate defined.")

        response = self.client.post(
            cost.urls["update"],
            {
                "service": cost.service_id,
                "rendered_on": cost.rendered_on.isoformat(),
                "third_party_costs": cost.third_party_costs or "",
                "cost": 2 * cost.cost,
                "description": cost.description,
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This entry is already part of an invoice.")

        response = self.client.post(
            hours.urls["update"],
            {
                "service": hours.service_id,
                "rendered_on": hours.rendered_on.isoformat(),
                "rendered_by": hours.rendered_by_id,
                "hours": hours.hours,
                "description": hours.description,
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This entry is already part of an invoice.")

        response = self.client.post(
            cost.urls["update"],
            {
                "modal-service": cost.service_id,
                "modal-rendered_by": cost.rendered_by_id,
                "modal-rendered_on": cost.rendered_on.isoformat(),
                "modal-third_party_costs": cost.third_party_costs or "",
                "modal-cost": 2 * cost.cost,
                "modal-description": cost.description,
                WarningsForm.ignore_warnings_id: "part-of-invoice",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        self.assertContains(
            self.client.get("/"),
            "Logged cost &#x27;Test&#x27; has been updated successfully.",
        )

        # Invoiced costs keep their amount, like invoiced hours
        cost.refresh_from_db()
        self.assertAlmostEqual(cost.cost, Decimal(10))
        invoice.refresh_from_db()
        self.assertAlmostEqual(invoice.subtotal, 610)  # unchanged

        response = self.client.get(invoice.urls["pdf"])
        self.assertEqual(response.status_code, 200)  # No crash

        response = self.client.get(invoice.urls["xlsx"])
        self.assertEqual(response.status_code, 200)  # No crash

        # Deleting invoices with linked logbook entries fails ...
        with self.assertRaises(ProtectedError):
            invoice.delete()

        # ... but the InvoiceDeleteForm knows how to cut those ties.
        response = self.client.post(
            invoice.urls["delete"],
            {WarningsForm.ignore_warnings_id: "release-logged-services"},
        )
        self.assertRedirects(response, invoice.urls["list"])
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertEqual(
            messages(response),
            [f"Invoice '{invoice}' has been deleted successfully."],
        )

    def test_delete_service_invoice_with_logs(self):
        """Deleting service invoices with related logbook entries unarchives
        those entries"""
        service = factories.ServiceFactory.create()
        cost = factories.LoggedCostFactory.create(
            cost=150, service=service, description="this"
        )

        url = service.project.urls["createinvoice"] + "?type=services"
        self.client.force_login(service.project.owned_by)
        response = self.client.post(
            url,
            {
                "contact": service.project.contact_id,
                "title": service.project.title,
                "owned_by": service.project.owned_by_id,
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "selected_services": [service.pk],
            },
        )

        invoice = Invoice.objects.get()
        self.assertRedirects(response, invoice.urls["detail"])
        self.assertAlmostEqual(invoice.subtotal, Decimal(150))

        cost.refresh_from_db()
        self.assertEqual(cost.invoice_service.invoice, invoice)
        self.assertEqual(cost.invoice_service.project_service, service)

        response = self.client.get(invoice.urls["delete"])
        self.assertContains(response, WarningsForm.ignore_warnings_id)

        response = self.client.post(invoice.urls["delete"])
        self.assertContains(response, "Logged services are linked with this invoice.")
        self.assertEqual(Invoice.objects.count(), 1)
        cost.refresh_from_db()
        self.assertTrue(cost.invoice_service)

        response = self.client.post(
            invoice.urls["delete"],
            {WarningsForm.ignore_warnings_id: "release-logged-services"},
        )
        self.assertRedirects(response, invoice.urls["list"])
        self.assertEqual(
            messages(response),
            [f"Invoice '{invoice}' has been deleted successfully."],
        )

        cost.refresh_from_db()
        self.assertEqual(cost.invoice_service, None)

        # Creating the invoice again succeeds.
        response = self.client.post(
            url,
            {
                "contact": service.project.contact_id,
                "title": service.project.title,
                "owned_by": service.project.owned_by_id,
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "selected_services": [service.pk],
            },
        )
        invoice = Invoice.objects.get()
        self.assertRedirects(response, invoice.urls["detail"])
        self.assertAlmostEqual(invoice.subtotal, Decimal(150))

    def test_pre_form(self):
        """Creating invoices directly shows a pre-form allowing selection of
        customer/contact combinations"""
        self.client.force_login(factories.UserFactory.create())

        # pre_form does not have these fields
        response = self.client.get(Invoice.urls["create"])
        self.assertContains(response, 'method="GET"')
        self.assertNotContains(response, 'id="id_title"')
        self.assertNotContains(response, 'id="id_description"')

        # Nonexistant entries
        response = self.client.get(Invoice.urls["create"] + "?contact=0")
        self.assertContains(response, 'method="GET"')
        self.assertNotContains(response, 'id="id_title"')
        self.assertNotContains(response, 'id="id_description"')

        response = self.client.get(Invoice.urls["create"] + "?customer=0")
        self.assertContains(response, 'method="GET"')
        self.assertNotContains(response, 'id="id_title"')
        self.assertNotContains(response, 'id="id_description"')

    def test_create_update_person_invoice(self):
        """Test creating and updating invoices not linked to projects"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)

        url = Invoice.urls["create"] + f"?contact={person.pk}"
        response = self.client.get(url)
        self.assertContains(response, 'method="POST"')
        self.assertNotContains(response, 'data-field-value="')
        postal_address = factories.PostalAddressFactory.create(person=person)
        response = self.client.get(url)
        self.assertContains(response, 'data-field-value="', 1)

        person.organization.default_billing_address = "Default"
        person.organization.save()
        response = self.client.get(url)
        self.assertContains(response, 'data-field-value="', 2)

        response = self.client.post(
            url,
            {
                "customer": person.organization_id,
                "contact": person.id,
                "title": "Stuff",
                "owned_by": person.primary_contact_id,
                "subtotal": "110",
                "discount": "10",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": postal_address.postal_address,
                "third_party_costs": 0,
            },
        )
        invoice = Invoice.objects.get()
        self.assertRedirects(response, invoice.urls["detail"])
        self.assertAlmostEqual(invoice.total_excl_tax, Decimal(100))
        self.assertAlmostEqual(invoice.total, Decimal("107.7"))

    def test_customer_create_invoice(self):
        """Creating invoices for organizations shows the postal address selector too"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)
        response = self.client.get(
            f"/invoices/create/?customer={person.organization.id}"
        )
        self.assertContains(
            response, 'value="The Organization Ltd" placeholder="Organization"'
        )
        self.assertContains(response, 'id="id_postal_address"')
        self.assertNotContains(response, 'data-field-value="')
        self.assertNotContains(response, "id_show_service_details")

        person.organization.default_billing_address = "Default"
        person.organization.save()

        response = self.client.get(
            f"/invoices/create/?customer={person.organization.id}"
        )
        self.assertContains(response, 'id="id_postal_address"')
        self.assertContains(response, 'data-field-value="')

    def test_changed_since_loaded(self):
        """Saving a form which has been opened before the invoice has been
        changed elsewhere warns instead of overwriting the changes"""
        invoice = factories.InvoiceFactory.create(postal_address="Test\nStreet\nCity")
        self.client.force_login(invoice.owned_by)

        response = self.client.get(invoice.urls["update"])
        data = loaded_form_data(response, description="Mine")
        Invoice.objects.filter(pk=invoice.pk).update(title="Theirs")

        response = self.client.post(invoice.urls["update"], data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["form"].warnings), ["changed-since-loaded"]
        )
        invoice.refresh_from_db()
        self.assertEqual(invoice.title, "Theirs")

        response = self.client.post(
            invoice.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "changed-since-loaded"},
        )
        self.assertRedirects(response, invoice.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.description, "Mine")

    def test_update_invoice(self):
        """Updating invoices produces a variety of errors and warnings"""
        invoice = factories.InvoiceFactory.create(
            contact=None, postal_address="Test\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.post(invoice.urls["update"], invoice_to_dict(invoice))
        self.assertContains(response, "No contact selected.")

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, **{WarningsForm.ignore_warnings_id: "no-contact"}),
        )
        self.assertRedirects(response, invoice.urls["detail"])

        response = self.client.get(invoice.urls["delete"])
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            invoice.urls["update"], invoice_to_dict(invoice, status=Invoice.SENT)
        )
        self.assertContains(
            response, "Invoice and/or due date missing for selected state."
        )

        person = factories.PersonFactory.create(organization=invoice.customer)
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(
                invoice,
                contact=person.id,
                status=Invoice.SENT,
                invoiced_on=dt.date.today().isoformat(),
                due_on=dt.date.today().isoformat(),
            ),
        )
        self.assertRedirects(response, invoice.urls["detail"])

        invoice.refresh_from_db()
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, closed_on=dt.date.today().isoformat()),
        )
        self.assertContains(response, "Invalid status when closed on is already set.")

        response = self.client.get(invoice.urls["delete"])
        self.assertRedirects(response, invoice.urls["detail"])
        self.assertEqual(
            messages(response), ["Invoices in preparation may be deleted, others not."]
        )

        invoice.refresh_from_db()
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, postal_address=invoice.postal_address + " hello"),
        )
        # print(response, response.content.decode("utf-8"))
        self.assertContains(
            response,
            "You are attempting to change &#x27;Postal address&#x27;."
            " I am trying to prevent unintentional changes. Are you sure?",
        )

        response = self.client.post(
            invoice.urls["update"], invoice_to_dict(invoice, status=Invoice.PAID)
        )
        self.assertContains(response, "Please provide a short payment notice")
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, status=Invoice.PAID, payment_notice="Cash"),
        )
        self.assertRedirects(response, invoice.urls["detail"])

        invoice.refresh_from_db()
        self.assertEqual(invoice.closed_on, dt.date.today())

    def test_list(self):
        """Filter form smoke test"""
        factories.InvoiceFactory.create()
        user = factories.UserFactory.create()
        self.client.force_login(user)

        code = check_code(self, "/invoices/")
        code("")
        code("q=test")
        code("s=open")
        code("s=due")
        code("s=40")  # PAID
        code(f"org={factories.OrganizationFactory.create().pk}")
        code(f"owned_by={user.id}")
        code("owned_by=-1")  # mine
        code("owned_by=0")  # only inactive

        factories.InvoiceFactory.create(title="Übersicht", status=Invoice.SENT)
        response = self.client.get("/invoices/?export=xlsx")
        content = response.getvalue().decode()
        self.assertTrue(content.startswith("\ufeff"))
        self.assertIn("Übersicht", content)
        # Labels instead of stored values, local times, no search index
        self.assertIn('"Fixed amount"', content)
        self.assertNotIn("+00:00", content)
        # The tax rate is a number
        self.assertIn('"7.70"', content)
        self.assertNotIn("fts", content.splitlines()[0])

    @override_settings(BATCH_MAX_ITEMS=5)
    def test_too_many_invoices(self):
        """Creating a PDF with too many invoices fails"""
        invoice = factories.InvoiceFactory.create()

        for _i in range(5):
            factories.InvoiceFactory.create(
                customer=invoice.customer,
                contact=invoice.contact,
                owned_by=invoice.owned_by,
            )

        self.client.force_login(invoice.owned_by)
        response = self.client.get("/invoices/?export=pdf")
        self.assertRedirects(
            response, "/invoices/?error=1", fetch_redirect_response=False
        )
        self.assertEqual(
            messages(response), ["6 invoices in selection, that's too many."]
        )

    def test_list_pdfs(self):
        """Various checks when exporting PDFs of lists"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get("/invoices/?export=pdf")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(messages(response), ["No invoices found."])

        factories.InvoiceFactory.create(
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )
        response = self.client.get("/invoices/?export=pdf")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

    def test_model_validation(self):
        """Invoice model validation"""
        invoice = Invoice(
            title="Test",
            customer=factories.OrganizationFactory.create(),
            owned_by=factories.UserFactory.create(),
            type=Invoice.FIXED,
            _code=0,
            status=Invoice.SENT,
            postal_address="Test\nStreet\nCity",
        )
        msg = ["Invoice and/or due date missing for selected state."]

        with self.assertRaises(ValidationError) as cm:
            invoice.clean_fields(exclude=["status"])
        self.assertEqual(list(cm.exception), msg)

        with self.assertRaises(ValidationError) as cm:
            invoice.clean_fields()
        self.assertEqual(list(cm.exception), [("status", msg)])

        with self.assertRaises(ValidationError) as cm:
            Invoice(
                title="Test",
                customer=factories.OrganizationFactory.create(),
                owned_by=factories.UserFactory.create(),
                type=Invoice.FIXED,
                _code=0,
                status=Invoice.SENT,
                postal_address="Test\nStreet\nCity",
                invoiced_on=dt.date.today(),
                due_on=in_days(-1),
            ).full_clean()
        self.assertEqual(
            list(cm.exception), [("due_on", ["Due date has to be after invoice date."])]
        )

        with self.assertRaises(ValidationError) as cm:
            Invoice(
                title="Test",
                customer=factories.OrganizationFactory.create(),
                owned_by=factories.UserFactory.create(),
                type=Invoice.DOWN_PAYMENT,
                _code=0,
                status=Invoice.IN_PREPARATION,
                postal_address="Test\nStreet\nCity",
            ).full_clean()
        self.assertEqual(
            list(cm.exception),
            [("__all__", ["Invoices of type Down payment require a project."])],
        )

        with self.assertRaises(ValidationError) as cm:
            Invoice(
                title="Test",
                customer=factories.OrganizationFactory.create(),
                owned_by=factories.UserFactory.create(),
                type=Invoice.FIXED,
                _code=0,
                status=Invoice.SENT,
                postal_address="Test\nStreet\nCity",
                invoiced_on=dt.date.today(),
                due_on=in_days(0),
                service_period_from=in_days(0),
                service_period_until=None,
            ).full_clean()
        self.assertEqual(
            list(cm.exception),
            [
                ("service_period_from", ["Either fill in both fields or none."]),
                ("service_period_until", ["Either fill in both fields or none."]),
            ],
        )

        with self.assertRaises(ValidationError) as cm:
            Invoice(
                title="Test",
                customer=factories.OrganizationFactory.create(),
                owned_by=factories.UserFactory.create(),
                type=Invoice.FIXED,
                _code=0,
                status=Invoice.SENT,
                postal_address="Test\nStreet\nCity",
                invoiced_on=dt.date.today(),
                due_on=in_days(0),
                service_period_from=in_days(0),
                service_period_until=in_days(-1),
            ).full_clean()
        self.assertEqual(
            list(cm.exception),
            [("service_period_until", ["Until date has to be after from date."])],
        )

    def test_unlock_sent_invoice(self):
        """Unlocking sent invoices is possible after ignoring a warning"""
        invoice = factories.InvoiceFactory.create(
            title="Test",
            subtotal=20,
            invoiced_on=in_days(-1),
            due_on=dt.date.today(),
            status=Invoice.SENT,
        )
        self.client.force_login(invoice.owned_by)

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, status=Invoice.IN_PREPARATION),
        )
        self.assertContains(
            response,
            "Moving status from &#x27;Sent&#x27; to &#x27;In preparation&#x27;."
            " Are you sure?",
        )

    def test_send_invoice_with_past_invoice_date(self):
        """Advancing the status from in preparation with a past invoice date
        emits a warning"""
        invoice = factories.InvoiceFactory.create(
            title="Test",
            subtotal=20,
            invoiced_on=in_days(-7),
            due_on=dt.date.today(),
            status=Invoice.IN_PREPARATION,
        )
        self.client.force_login(invoice.owned_by)

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, status=Invoice.SENT),
        )
        self.assertContains(response, "with an invoice date in the past")

    def test_change_paid_invoice(self):
        """Changing paid invoices is possible too"""
        invoice = factories.InvoiceFactory.create(
            title="Test",
            subtotal=20,
            invoiced_on=in_days(-1),
            due_on=dt.date.today(),
            closed_on=dt.date.today(),
            status=Invoice.PAID,
            postal_address="Test\nStreet\nCity",
        )
        self.client.force_login(invoice.owned_by)

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, status=Invoice.IN_PREPARATION),
        )
        self.assertContains(
            response,
            "Moving status from &#x27;Paid&#x27; to &#x27;In preparation&#x27;."
            " Are you sure?",
        )
        self.assertContains(
            response,
            "You are attempting to set status to &#x27;In preparation&#x27;,"
            f" but the invoice has already been closed on {local_date_format(dt.date.today())}."
            " Are you sure?",
        )

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(
                invoice,
                status=Invoice.IN_PREPARATION,
                **{
                    WarningsForm.ignore_warnings_id: (
                        "status-unexpected status-change-but-already-closed"
                    )
                },
            ),
        )
        # print(response, response.content.decode("utf-8"))
        self.assertRedirects(response, invoice.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)
        self.assertIsNone(invoice.closed_on)

    def test_short_postal_address_unchanged(self):
        """Existing short postal addresses don't warn when they stay as they
        are, changed ones do"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(0),
            due_on=in_days(14),
            postal_address="Street\nCity",
        )
        self.client.force_login(invoice.owned_by)

        response = self.client.post(
            invoice.urls["update"], invoice_to_dict(invoice, title="Changed")
        )
        self.assertRedirects(response, invoice.urls["detail"])

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, postal_address="Other street\nCity"),
        )
        self.assertContains(response, 'value="short-postal-address"')

    def test_reopen_paid_invoice_warns_about_closed_on(self):
        """The closing date is only reset after its own warning has been
        shown and ignored, not because the other warnings have"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-1),
            due_on=in_days(14),
            closed_on=in_days(-1),
            status=Invoice.PAID,
            postal_address="Test\nStreet\nCity",
        )
        self.client.force_login(invoice.owned_by)

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(
                invoice,
                status=Invoice.SENT,
                **{WarningsForm.ignore_warnings_id: "status-unexpected"},
            ),
        )
        self.assertContains(response, "but the invoice has already been closed on")
        invoice.refresh_from_db()
        self.assertEqual(invoice.closed_on, in_days(-1))

    def test_reopen_invoice_with_payment(self):
        """Paid invoices with an assigned payment warn when leaving PAID,
        they'd be overdue and dunned although they've been paid"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-1),
            due_on=in_days(14),
            closed_on=in_days(-1),
            status=Invoice.PAID,
            postal_address="Test\nStreet\nCity",
        )
        self.client.force_login(invoice.owned_by)
        ignore = "status-unexpected status-change-but-already-closed"

        def post():
            return self.client.post(
                invoice.urls["update"],
                invoice_to_dict(
                    invoice,
                    status=Invoice.SENT,
                    **{WarningsForm.ignore_warnings_id: ignore},
                ),
            )

        factories.CreditEntryFactory.create(invoice=invoice)
        response = post()
        self.assertContains(response, "A payment has been assigned to this invoice.")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.PAID)

        # The API too
        response = self.client.patch(
            f"/api/invoices/{invoice.pk}/?ignore_warnings=status-unexpected"
            "&ignore_warnings=status-change-but-already-closed",
            {"status": "sent"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error.get("code") for error in response.json()["detail"]],
            ["has-payment"],
        )

        ignore += " has-payment"
        self.assertRedirects(post(), invoice.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)

        # Cancelling it warns too, the payment stays assigned
        response = self.client.post(
            invoice.urls["settle"],
            {
                "modal-status": Invoice.CANCELED,
                "modal-closed_on": "",
                "modal-payment_notice": "Duplicate",
            },
            headers=MODAL,
        )
        self.assertContains(response, 'value="has-payment"')
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(
                invoice,
                status=Invoice.CANCELED,
                payment_notice="Duplicate",
                **{WarningsForm.ignore_warnings_id: ignore.replace(" has-payment", "")},
            ),
        )
        self.assertContains(response, 'value="has-payment"')
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)

    def test_hand_over_sent_invoice(self):
        """Changing the owner of a sent invoice doesn't warn, other changes
        in the same submit still do"""
        invoice = factories.InvoiceFactory.create(
            title="Test",
            subtotal=20,
            invoiced_on=in_days(-1),
            due_on=in_days(14),
            status=Invoice.SENT,
            postal_address="Test\nStreet\nCity",
        )
        other = factories.UserFactory.create()
        self.client.force_login(invoice.owned_by)

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, owned_by=other.pk, title="Changed"),
        )
        self.assertContains(response, 'value="maybe-unintentional-invoice-change"')

        response = self.client.post(
            invoice.urls["update"], invoice_to_dict(invoice, owned_by=other.pk)
        )
        self.assertRedirects(response, invoice.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.owned_by, other)

    def test_down_payments_larger_than_invoice(self):
        """Down payments larger than the invoice they are applied to (with a
        negative total) are a warning"""
        project = factories.ProjectFactory.create()
        down_payment = factories.InvoiceFactory.create(
            project=project,
            type=Invoice.DOWN_PAYMENT,
            subtotal=3000,
            invoiced_on=in_days(0),
            status=Invoice.SENT,
        )
        self.client.force_login(project.owned_by)
        data = {
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "discount": 0,
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
            "subtotal": 2500,
            "third_party_costs": 0,
            "apply_down_payment": [down_payment.pk],
        }
        url = project.urls["createinvoice"] + "?type=fixed"
        response = self.client.post(url, data)
        self.assertContains(response, 'value="down-payments-exceed-total"')

        response = self.client.post(url, data | {"subtotal": 3000})
        self.assertEqual(response.status_code, 302)

    def test_down_payments_larger_than_new_services_invoice(self):
        """New services invoices warn about larger down payments too"""
        project = factories.ProjectFactory.create()
        down_payment = factories.InvoiceFactory.create(
            project=project,
            type=Invoice.DOWN_PAYMENT,
            subtotal=3000,
            invoiced_on=in_days(0),
            status=Invoice.SENT,
        )
        service = factories.ServiceFactory.create(project=project, effort_rate=100)
        factories.LoggedHoursFactory.create(service=service, hours=2)
        self.client.force_login(project.owned_by)
        data = {
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "discount": 0,
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
            "selected_services": [service.pk],
            "apply_down_payment": [down_payment.pk],
        }
        url = project.urls["createinvoice"] + "?type=services"
        response = self.client.post(url, data)
        self.assertContains(response, 'value="down-payments-exceed-total"')

        # The hours of the line count
        response = self.client.post(url, data | {f"effort_hours_{service.pk}": 30})
        self.assertEqual(response.status_code, 302)

    def test_unique_codes(self):
        """Invoice codes are unique per project and without project, also if
        two invoices were created at the same time"""
        from django.db import IntegrityError, transaction

        project = factories.ProjectFactory.create()
        first = factories.InvoiceFactory.create(project=project)
        second = factories.InvoiceFactory.create(project=project)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Invoice.objects.filter(pk=second.pk).update(_code=first._code)

        first = factories.InvoiceFactory.create(project=None)
        second = factories.InvoiceFactory.create(project=None)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Invoice.objects.filter(pk=second.pk).update(_code=first._code)

    def test_down_payment_line_on_pdf(self):
        """Down payment lines on the customer's PDF don't show the internal
        owner"""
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

        texts = []
        original = pdf.MarkupParagraph

        def capture(text, *args, **kwargs):
            texts.append(text)
            return original(text, *args, **kwargs)

        document = pdf.PDFDocument(io.BytesIO())
        document.init_letter()
        with mock.patch.object(pdf, "MarkupParagraph", capture):
            document.table_total(invoice)
        (line,) = [text for text in texts if "Anzahlung" in text]
        self.assertIn(down_payment.code, line)
        self.assertNotIn(down_payment.owned_by.get_short_name(), line)

    def test_cancelled_invoice_pdf_down_payments(self):
        """Cancelling releases the down payments, the PDF still shows the
        deduction it was sent with"""
        project = factories.ProjectFactory.create()
        down_payment = factories.InvoiceFactory.create(
            project=project,
            type=Invoice.DOWN_PAYMENT,
            subtotal=100,
            invoiced_on=in_days(0),
            status=Invoice.SENT,
        )
        invoice = factories.InvoiceFactory.create(
            project=project, subtotal=1000, liable_to_vat=False
        )
        down_payment.down_payment_applied_to = invoice
        down_payment.save()
        invoice.down_payment_total = down_payment.total_excl_tax
        invoice.status = Invoice.CANCELED
        invoice.payment_notice = "Wrong"
        invoice.save()
        invoice._unlink_down_payments()

        rows = []
        document = pdf.PDFDocument(io.BytesIO())
        document.init_letter()
        original = document.table

        def capture(data, *args, **kwargs):
            rows.extend(data)
            return original(data, *args, **kwargs)

        document.table = capture
        document.table_total(invoice)
        self.assertIn(("Down payments", "-100.00"), [tuple(map(str, r)) for r in rows])
        self.assertEqual(str(rows[-1][1]), "900.00")

    def test_down_payment(self):
        """Down payment invoices can be linked to invoices"""
        project = factories.ProjectFactory.create()
        down_payment = factories.InvoiceFactory.create(
            project=project,
            type=Invoice.DOWN_PAYMENT,
            subtotal=100,
            invoiced_on=in_days(0),
            status=Invoice.SENT,
        )

        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=fixed"
        response = self.client.get(url)
        # print(response, response.content.decode("utf-8"))
        self.assertContains(response, down_payment.code)
        self.assertContains(response, down_payment.pretty_total_excl)
        self.assertContains(response, down_payment.pretty_status)

        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "description": "bla",
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": 2500,
                "third_party_costs": 0,
                "apply_down_payment": [down_payment.pk],
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice = project.invoices.latest("pk")
        self.assertRedirects(response, invoice.urls["detail"])

        self.assertAlmostEqual(invoice.subtotal, 2500)
        self.assertAlmostEqual(invoice.total_excl_tax, 2400)
        self.assertEqual(self.client.get(invoice.urls["pdf"]).status_code, 200)

        response = self.client.post(
            invoice.urls["update"],
            {
                "contact": project.contact_id,
                "title": project.title,
                "description": "bla",
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": 2500,
                "third_party_costs": 0,
                "apply_down_payment": [],
                "status": Invoice.IN_PREPARATION,
                WarningsForm.ignore_warnings_id: "down-payments-not-applied",
            },
        )
        self.assertRedirects(response, invoice.urls["detail"])

        invoice.refresh_from_db()
        self.assertAlmostEqual(invoice.subtotal, 2500)
        self.assertAlmostEqual(invoice.total_excl_tax, 2500)
        self.assertEqual(invoice.down_payment_applied_to, None)

        down_payment.down_payment_applied_to = invoice
        down_payment.save(update_fields=["down_payment_applied_to"])
        invoice.save()

        response = self.client.post(invoice.urls["delete"])
        self.assertContains(response, "release-down-payments")

        response = self.client.post(
            invoice.urls["delete"],
            {WarningsForm.ignore_warnings_id: "release-down-payments"},
        )
        self.assertRedirects(response, invoice.urls["list"])

    def test_change_contact(self):
        """Selecting contacts belonging to different customers fails"""
        invoice = factories.InvoiceFactory.create(title="Test", subtotal=20)
        self.client.force_login(invoice.owned_by)

        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, contact=factories.PersonFactory.create().pk),
        )
        # print(response.content.decode("utf-8"))
        self.assertContains(
            response,
            "The contact Vorname Nachname does not belong to The Organization Ltd.",
        )

    def test_status(self):
        """Test various results of the status badge"""
        today = dt.date.today()
        yesterday = in_days(-1)
        due = in_days(-5)
        fmt = local_date_format(today)
        self.assertEqual(
            Invoice(status=Invoice.IN_PREPARATION).pretty_status,
            f"In preparation since {fmt}",
        )
        self.assertEqual(
            Invoice(status=Invoice.SENT, invoiced_on=today).pretty_status,
            f"Sent on {fmt}",
        )
        self.assertEqual(
            Invoice(
                status=Invoice.SENT,
                invoiced_on=yesterday,
                due_on=in_days(-5),
            ).pretty_status,
            f"Sent on {local_date_format(yesterday)}, due on {local_date_format(due)}",
        )
        self.assertIn(
            "bg-warning",
            Invoice(
                status=Invoice.SENT,
                invoiced_on=yesterday,
                due_on=in_days(-5),
            ).status_badge,
        )
        self.assertEqual(
            Invoice(
                status=Invoice.SENT, invoiced_on=yesterday, last_reminded_on=today
            ).pretty_status,
            f"Sent on {local_date_format(yesterday)}, reminded on {fmt}",
        )
        self.assertEqual(
            Invoice(status=Invoice.PAID, closed_on=today).pretty_status,
            f"Paid on {fmt}",
        )
        self.assertEqual(Invoice(status=Invoice.CANCELED).pretty_status, "Canceled")

    def test_status_badge_tooltip(self):
        """The status badge shows all dates and the service period as tooltip"""
        day = dt.date(2026, 9, 1)
        invoice = Invoice(
            status=Invoice.PAID,
            created_at=timezone.make_aware(dt.datetime(2026, 8, 28, 12)),
            invoiced_on=day,
            due_on=dt.date(2026, 9, 30),
            last_reminded_on=dt.date(2026, 10, 7),
            closed_on=dt.date(2026, 10, 10),
            service_period_from=dt.date(2026, 8, 1),
            service_period_until=dt.date(2026, 8, 31),
        )
        self.assertEqual(invoice.pretty_status, "Paid on 10.10.2026")
        self.assertEqual(
            invoice.status_details,
            "Created on 28.08.2026\n"
            "Invoiced on 01.09.2026\n"
            "Due on 30.09.2026\n"
            "Last reminded on 07.10.2026\n"
            "Paid on 10.10.2026\n"
            "Service period 01.08.2026 - 31.08.2026",
        )
        self.assertIn('data-bs-toggle="tooltip"', invoice.status_badge)
        self.assertIn('title="Created on 28.08.2026', invoice.status_badge)

    def test_service_update(self):
        """Updating invoice services"""
        project = factories.ProjectFactory.create()
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )

        service = invoice.services.create(title="Test", cost=50)

        self.client.force_login(project.owned_by)
        response = self.client.get(service.urls["update"], headers=MODAL)
        self.assertEqual(response.status_code, 200)

        invoice.status = Invoice.SENT
        invoice.save()

        response = self.client.get(service.urls["update"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Cannot modify a service bound to an invoice which is not in"
            " preparation anymore.",
        )

    def test_pdf_filenames(self):
        """PDF filenames contain the project number, customer, title and type"""
        project = factories.ProjectFactory.create(title="Relaunch")
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.DOWN_PAYMENT,
        )
        self.client.force_login(invoice.owned_by)

        response = self.client.get(invoice.urls["pdf"] + "?disposition=attachment")
        self.assertEqual(
            response["content-disposition"],
            f'attachment; filename="{invoice.code}_The-Organization-Ltd_Relaunch'
            '_Anzahlungsrechnung.pdf"',
        )

        invoice = factories.InvoiceFactory.create(title="Hosting 2027")
        response = self.client.get(invoice.urls["pdf"])
        self.assertEqual(
            response["content-disposition"],
            f'inline; filename="{invoice.code}_The-Organization-Ltd_Hosting-2027'
            '_Rechnung.pdf"',
        )

    def test_person_invoice_without_vat(self):
        """Test another branch in workbench/tools/pdf.py"""

        invoice = factories.InvoiceFactory.create(liable_to_vat=False)
        self.client.force_login(invoice.owned_by)
        response = self.client.get(invoice.urls["pdf"])
        self.assertEqual(response.status_code, 200)

    def test_pdf_external_reference_of_services(self):
        """Invoice lines contain the external reference of the project's
        services in their description, later changes don't change invoices"""
        service = factories.ServiceFactory.create(
            external_reference="https://github.com/example/repo/issues/1"
        )
        factories.LoggedHoursFactory.create(service=service, hours=4)
        project = service.project
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook(project.services.all())

        for show_details in [False, True]:
            with self.subTest(show_details=show_details):
                pdf = PDFDocument(io.BytesIO())
                pdf.init_invoice_letter()
                pdf.table_services(invoice.services.all(), show_details=show_details)
                text = pdf_text(pdf.story)
                self.assertIn(service.title, text)
                self.assertIn("https://github.com/example/repo/issues/1", text)

        service.external_reference = "https://github.com/example/repo/issues/2"
        service.save()
        pdf = PDFDocument(io.BytesIO())
        pdf.init_invoice_letter()
        pdf.table_services(invoice.services.all(), show_details=True)
        text = pdf_text(pdf.story)
        self.assertIn("https://github.com/example/repo/issues/1", text)
        self.assertNotIn("https://github.com/example/repo/issues/2", text)

        # The form proposes it in the description, where it can be changed
        self.client.force_login(project.owned_by)
        response = self.client.get(project.urls["createinvoice"] + "?type=services")
        self.assertEqual(
            response.context["form"][f"description_{service.pk}"].value(),
            "\n".join(
                filter(
                    None,
                    [service.description, "https://github.com/example/repo/issues/2"],
                )
            ),
        )

    def test_migration_copies_external_references(self):
        """Lines of invoices created since the PDFs showed the external
        references get them into their description, older ones stay"""
        from importlib import import_module

        from django.apps import apps

        migration = import_module(
            "workbench.invoices.migrations.0038_external_reference_in_description"
        )
        service = factories.ServiceFactory.create(
            description="Design", external_reference="https://example.com/1"
        )
        project = service.project
        lines = {}
        for created_at in [dt.datetime(2026, 11, 9), dt.datetime(2026, 11, 11)]:
            invoice = factories.InvoiceFactory.create(
                project=project,
                customer=project.customer,
                contact=project.contact,
                type=Invoice.SERVICES,
                created_at=timezone.make_aware(created_at),
            )
            lines[created_at.day] = invoice.services.create(
                project_service=service, title="Design", description="Design"
            )

        migration.copy_external_references(apps, None)
        migration.copy_external_references(apps, None)
        for line in lines.values():
            line.refresh_from_db()
        self.assertEqual(lines[9].description, "Design")
        self.assertEqual(lines[11].description, "Design\nhttps://example.com/1")

    def test_cancel_applied_down_payment(self):
        """Down payments applied to an invoice are cancelled after it"""
        project = factories.ProjectFactory.create()
        kwargs = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "postal_address": "Anything\nStreet\nCity",
            "invoiced_on": in_days(0),
            "due_on": in_days(15),
            "status": Invoice.SENT,
        }
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=100, **kwargs
        )
        final = factories.InvoiceFactory.create(subtotal=2500, **kwargs)
        down_payment.down_payment_applied_to = final
        down_payment.save()
        final.down_payment_total = down_payment.total_excl_tax
        final.save()
        self.client.force_login(project.owned_by)

        for status in [Invoice.CANCELED, Invoice.IN_PREPARATION]:
            with self.subTest(status=status):
                response = self.client.post(
                    down_payment.urls["update"],
                    invoice_to_dict(
                        down_payment,
                        status=status,
                        payment_notice="Wrong amount",
                        **{WarningsForm.ignore_warnings_id: "on"},
                    ),
                )
                self.assertContains(
                    response,
                    "This down payment has been applied to an invoice, cancel"
                    " that invoice first:",
                )

        # The amount deducted can't change either
        for field, value in [("subtotal", 200), ("discount", 10)]:
            with self.subTest(field=field):
                response = self.client.post(
                    down_payment.urls["update"],
                    invoice_to_dict(
                        down_payment,
                        **{field: value, WarningsForm.ignore_warnings_id: "on"},
                    ),
                )
                self.assertContains(
                    response,
                    "This down payment has been applied to an invoice, cancel"
                    " that invoice first:",
                )

        final.status = Invoice.CANCELED
        final.payment_notice = "Wrong down payment"
        final.save()
        response = self.client.post(
            down_payment.urls["update"],
            invoice_to_dict(
                down_payment,
                status=Invoice.CANCELED,
                payment_notice="Wrong amount",
            ),
        )
        self.assertRedirects(response, down_payment.urls["detail"])

        # The final invoice doesn't deduct the down payment anymore
        response = self.client.post(
            final.urls["update"],
            invoice_to_dict(
                final,
                status=Invoice.SENT,
                **{WarningsForm.ignore_warnings_id: "status-unexpected"},
            ),
        )
        self.assertContains(
            response,
            "The down payments of this invoice have been released when it was"
            " cancelled, create a new invoice instead.",
        )

    def test_sent_final_invoice_keeps_its_down_payments(self):
        """A sent final invoice deducts the same down payments until it is
        back in preparation, also through the API"""
        project = factories.ProjectFactory.create()
        kwargs = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "postal_address": "Anything\nStreet\nCity",
            "invoiced_on": in_days(0),
            "due_on": in_days(15),
            "status": Invoice.SENT,
        }
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=1000, **kwargs
        )
        other = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=500, **kwargs
        )
        final = factories.InvoiceFactory.create(subtotal=2500, **kwargs)
        down_payment.down_payment_applied_to = final
        down_payment.save()
        final.down_payment_total = down_payment.total_excl_tax
        final.save()
        self.client.force_login(project.owned_by)
        ignore = {WarningsForm.ignore_warnings_id: "maybe-unintentional-invoice-change"}

        for applied in [[], [down_payment.pk, other.pk]]:
            with self.subTest(applied=applied):
                response = self.client.post(
                    final.urls["update"],
                    invoice_to_dict(final, apply_down_payment=applied, **ignore),
                )
                self.assertContains(
                    response,
                    "The down payments of a sent invoice can only change when"
                    " it is back in preparation.",
                )
                response = self.client.patch(
                    f"/api/invoices/{final.pk}/"
                    "?ignore_warnings=maybe-unintentional-invoice-change",
                    {"down_payments": applied},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422)
        final.refresh_from_db()
        self.assertEqual(final.down_payment_total, 1000)
        self.assertEqual(list(final.down_payment_invoices.all()), [down_payment])

        # Back in preparation, they change
        response = self.client.post(
            final.urls["update"],
            invoice_to_dict(
                final,
                status=Invoice.IN_PREPARATION,
                apply_down_payment=[other.pk],
                **{
                    WarningsForm.ignore_warnings_id: (
                        "maybe-unintentional-invoice-change status-unexpected"
                    )
                },
            ),
        )
        self.assertRedirects(response, final.urls["detail"])
        final.refresh_from_db()
        self.assertEqual(list(final.down_payment_invoices.all()), [other])

    def test_warn_about_down_payments_not_applied(self):
        """Fixed amount and services invoices warn when none of the project's
        invoiced down payments which haven't been applied yet is ticked"""
        project = factories.ProjectFactory.create()
        down_payment = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            type=Invoice.DOWN_PAYMENT,
            subtotal=1000,
            status=Invoice.SENT,
        )
        self.client.force_login(project.owned_by)
        data = {
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "discount": 0,
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
            "subtotal": 2500,
            "third_party_costs": 0,
        }
        url = project.urls["createinvoice"] + "?type=fixed"

        response = self.client.post(url, data)
        self.assertContains(response, 'value="down-payments-not-applied"')

        response = self.client.post(
            "/api/invoices/",
            {"project": project.pk, "subtotal": 5000, "postal_address": "A\nB\nC"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["code"], "down-payments-not-applied"
        )

        response = self.client.post(url, data | {"apply_down_payment": down_payment.pk})
        invoice = Invoice.objects.get(type=Invoice.FIXED)
        self.assertRedirects(response, invoice.urls["detail"])

        # Unticking it again warns too, other changes of the draft don't
        response = self.client.post(
            invoice.urls["update"], invoice_to_dict(invoice, apply_down_payment=[])
        )
        self.assertContains(response, 'value="down-payments-not-applied"')
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(
                invoice,
                apply_down_payment=[],
                **{WarningsForm.ignore_warnings_id: "down-payments-not-applied"},
            ),
        )
        self.assertRedirects(response, invoice.urls["detail"])
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice, title="Phase 2", apply_down_payment=[]),
        )
        self.assertRedirects(response, invoice.urls["detail"])

    def test_pdf_without_amount_due(self):
        """Invoices whose down payments cover the total don't ask for
        payment in their PDF"""
        project = factories.ProjectFactory.create()
        kwargs = {
            "project": project,
            "customer": project.customer,
            "status": Invoice.SENT,
            "invoiced_on": in_days(0),
            "due_on": in_days(15),
        }
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=1000, **kwargs
        )
        final = factories.InvoiceFactory.create(subtotal=1000, **kwargs)
        down_payment.down_payment_applied_to = final
        down_payment.save()
        final.down_payment_total = down_payment.total_excl_tax
        final.save()
        self.client.force_login(project.owned_by)

        paragraphs = []
        original = PDFDocument.p

        def p(self, text, *args, **kwargs):
            paragraphs.append(text)
            return original(self, text, *args, **kwargs)

        with (
            mock.patch.object(
                settings.WORKBENCH,
                "PDF_INVOICE_PAYMENT",
                "Please pay %(code)s by %(due)s.",
            ),
            mock.patch.object(PDFDocument, "p", p),
        ):
            for invoice, asks in [(down_payment, True), (final, False)]:
                with self.subTest(code=invoice.code):
                    paragraphs.clear()
                    response = self.client.get(invoice.urls["pdf"])
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(
                        f"Please pay {invoice.code} by"
                        f" {local_date_format(invoice.due_on)}." in paragraphs,
                        asks,
                    )

    def test_cancel_sent_final_invoice_keeps_its_down_payments(self):
        """Cancelling a sent final invoice doesn't drop its down payments,
        reopened it would ask for the whole amount"""
        project = factories.ProjectFactory.create()
        kwargs = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "postal_address": "Anything\nStreet\nCity",
            "invoiced_on": in_days(0),
            "due_on": in_days(15),
            "status": Invoice.SENT,
        }
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=1000, **kwargs
        )
        final = factories.InvoiceFactory.create(subtotal=5000, **kwargs)
        down_payment.down_payment_applied_to = final
        down_payment.save()
        final.down_payment_total = down_payment.total_excl_tax
        final.save()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            final.urls["update"],
            invoice_to_dict(
                final,
                status=Invoice.CANCELED,
                closed_on=in_days(0).isoformat(),
                payment_notice="Wrong amount",
                apply_down_payment=[],
                **{
                    WarningsForm.ignore_warnings_id: (
                        "maybe-unintentional-invoice-change status-unexpected"
                    )
                },
            ),
        )
        self.assertContains(
            response,
            "The down payments of a sent invoice can only change when"
            " it is back in preparation.",
        )
        final.refresh_from_db()
        self.assertEqual(final.status, Invoice.SENT)
        self.assertEqual(final.down_payment_total, 1000)

    def test_change_cancelled_invoice_with_down_payment(self):
        """Changing a cancelled invoice keeps the down payments it deducted,
        it can't be reopened"""
        project = factories.ProjectFactory.create()
        kwargs = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "postal_address": "Anything\nStreet\nCity",
            "invoiced_on": in_days(0),
            "due_on": in_days(15),
            "status": Invoice.SENT,
        }
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=1000, **kwargs
        )
        final = factories.InvoiceFactory.create(
            subtotal=5000,
            down_payment_total=1000,
            **kwargs | {"status": Invoice.CANCELED},
            payment_notice="Wrong",
        )
        self.assertEqual(final.total_excl_tax, 4000)
        self.client.force_login(project.owned_by)

        response = self.client.post(
            final.urls["update"],
            invoice_to_dict(
                final,
                payment_notice="Wrong amount",
                **{WarningsForm.ignore_warnings_id: "on"},
            ),
        )
        self.assertRedirects(response, final.urls["detail"])
        final.refresh_from_db()
        self.assertEqual(final.down_payment_total, 1000)
        self.assertEqual(final.total_excl_tax, 4000)
        down_payment.refresh_from_db()
        self.assertIsNone(down_payment.down_payment_applied_to)

        response = self.client.post(
            final.urls["update"],
            invoice_to_dict(
                final,
                status=Invoice.SENT,
                closed_on="",
                **{WarningsForm.ignore_warnings_id: "on"},
            ),
        )
        self.assertContains(
            response,
            "The down payments of this invoice have been released when it was"
            " cancelled, create a new invoice instead.",
        )

    def test_reopen_cancelled_services_invoice(self):
        """Cancelling a services invoice releases its logged entries, it
        can't be reopened anymore"""
        service = factories.ServiceFactory.create()
        project = service.project
        hours = factories.LoggedHoursFactory.create(service=service, hours=4)
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
            postal_address="Anything\nStreet\nCity",
        )
        invoice.create_services_from_logbook(project.services.all())
        invoice.status = Invoice.CANCELED
        invoice.payment_notice = "Oops"
        invoice.save()
        hours.refresh_from_db()
        self.assertIsNone(hours.invoice_service)

        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(
                invoice,
                status=Invoice.SENT,
                **{WarningsForm.ignore_warnings_id: "on"},
            ),
        )
        self.assertContains(
            response,
            "The logged hours and costs of this invoice have been released when"
            " it was cancelled, create a new invoice instead.",
        )

    def test_cancelled_invoice_releases_services(self):
        """Services of cancelled invoices count as not invoiced: they may be
        repriced, moved and deleted again"""
        service = factories.ServiceFactory.create(effort_type="Design", effort_rate=100)
        project = service.project
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_offer([service])
        self.assertTrue(service.is_invoiced)

        invoice.status = Invoice.CANCELED
        invoice.payment_notice = "Oops"
        invoice.save()
        self.assertFalse(service.is_invoiced)

        self.client.force_login(project.owned_by)
        response = self.client.post(service.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(project.services.exists())

    def test_deleting_lines_service_period(self):
        """Deleting lines doesn't change the service period silently, it
        warns when the logbook's period has changed"""
        project = factories.ProjectFactory.create()
        early, late = factories.ServiceFactory.create_batch(2, project=project)
        factories.LoggedHoursFactory.create(service=early, rendered_on=in_days(-20))
        factories.LoggedHoursFactory.create(service=late, rendered_on=in_days(-2))
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([early, late])
        self.assertEqual(
            (invoice.service_period_from, invoice.service_period_until),
            (in_days(-20), in_days(-2)),
        )

        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.services.get(project_service=late).urls["delete"],
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(
            messages(response)[-1],
            "The logged hours and costs of this invoice now cover the service"
            f" period {local_date_format(in_days(-20))} - "
            f"{local_date_format(in_days(-20))}. Update the invoice's service"
            " period if necessary.",
        )
        invoice.refresh_from_db()
        self.assertEqual(invoice.service_period_until, in_days(-2))

    def test_no_new_lines_on_sent_invoices(self):
        """Lines can only be added to invoices in preparation"""
        invoice = factories.InvoiceFactory.create(
            type=Invoice.SERVICES, status=Invoice.SENT
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["createservice"],
            {"title": "Extra", "cost": "500"},
            headers=MODAL,
        )
        self.assertContains(
            response,
            "Cannot modify a service bound to an invoice which is not in"
            " preparation anymore.",
        )
        self.assertEqual(invoice.services.count(), 0)

    def test_lines_only_on_services_invoices(self):
        """Only services invoices have lines, the others' totals don't
        include them"""
        invoice = factories.InvoiceFactory.create(type=Invoice.FIXED, subtotal=100)
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["createservice"],
            {"title": "Extra", "effort_hours": "2", "effort_rate": "100"},
            headers=MODAL,
        )
        self.assertContains(response, "Only services invoices have services.")
        self.assertEqual(invoice.services.count(), 0)

    def test_change_down_payment_of_invoice_in_preparation(self):
        """Final invoices in preparation follow changes of their down
        payments"""
        project = factories.ProjectFactory.create()
        kwargs = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "postal_address": "Anything\nStreet\nCity",
            "invoiced_on": in_days(0),
            "due_on": in_days(15),
        }
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=100, status=Invoice.SENT, **kwargs
        )
        final = factories.InvoiceFactory.create(subtotal=2500, **kwargs)
        down_payment.down_payment_applied_to = final
        down_payment.save()
        final.down_payment_total = down_payment.total_excl_tax
        final.save()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            down_payment.urls["update"],
            invoice_to_dict(
                down_payment,
                subtotal=200,
                **{
                    WarningsForm.ignore_warnings_id: (
                        "maybe-unintentional-invoice-change"
                    )
                },
            ),
        )
        self.assertRedirects(response, down_payment.urls["detail"])
        final.refresh_from_db()
        self.assertEqual(final.down_payment_total, 200)
        self.assertEqual(final.total_excl_tax, 2300)

        down_payment.refresh_from_db()
        response = self.client.post(
            down_payment.urls["update"],
            invoice_to_dict(
                down_payment,
                status=Invoice.CANCELED,
                payment_notice="Wrong amount",
                **{
                    WarningsForm.ignore_warnings_id: (
                        "maybe-unintentional-invoice-change"
                    )
                },
            ),
        )
        self.assertRedirects(response, down_payment.urls["detail"])
        down_payment.refresh_from_db()
        self.assertIsNone(down_payment.down_payment_applied_to)
        final.refresh_from_db()
        self.assertEqual(final.down_payment_total, 0)
        self.assertEqual(final.total_excl_tax, 2500)

    def test_settle_down_payment_of_invoice_in_preparation(self):
        """Cancelling a down payment in the settle modal releases it from
        the final invoice in preparation too"""
        project = factories.ProjectFactory.create()
        kwargs = {"project": project, "customer": project.customer}
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT,
            subtotal=100,
            status=Invoice.SENT,
            invoiced_on=in_days(0),
            due_on=in_days(15),
            **kwargs,
        )
        final = factories.InvoiceFactory.create(subtotal=2500, **kwargs)
        down_payment.down_payment_applied_to = final
        down_payment.save()
        final.down_payment_total = down_payment.total_excl_tax
        final.save()

        self.client.force_login(project.owned_by)
        response = self.client.post(
            down_payment.urls["settle"],
            {"modal-status": Invoice.CANCELED, "modal-payment_notice": "Oops"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        down_payment.refresh_from_db()
        self.assertIsNone(down_payment.down_payment_applied_to)
        final.refresh_from_db()
        self.assertEqual(final.down_payment_total, 0)

    def test_settle_down_payment_of_sent_invoice(self):
        """Down payments deducted by a sent final invoice can't be cancelled
        in the settle modal, the final invoice has to be cancelled first"""
        project = factories.ProjectFactory.create()
        kwargs = {"project": project, "customer": project.customer}
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT,
            subtotal=100,
            status=Invoice.SENT,
            invoiced_on=in_days(0),
            due_on=in_days(15),
            **kwargs,
        )
        final = factories.InvoiceFactory.create(
            subtotal=2500,
            status=Invoice.SENT,
            invoiced_on=in_days(0),
            due_on=in_days(15),
            **kwargs,
        )
        down_payment.down_payment_applied_to = final
        down_payment.save()

        self.client.force_login(project.owned_by)
        response = self.client.post(
            down_payment.urls["settle"],
            {"modal-status": Invoice.CANCELED, "modal-payment_notice": "Oops"},
            headers=MODAL,
        )
        self.assertContains(response, "cancel that invoice first")
        down_payment.refresh_from_db()
        self.assertEqual(down_payment.status, Invoice.SENT)
        self.assertEqual(down_payment.down_payment_applied_to, final)

    def test_settle_paid_long_ago(self):
        """Payment dates over six months ago warn"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            status=Invoice.SENT,
            invoiced_on=in_days(-300),
            due_on=in_days(-270),
        )
        self.client.force_login(invoice.owned_by)
        data = {
            "modal-status": Invoice.PAID,
            "modal-closed_on": in_days(-200).isoformat(),
            "modal-payment_notice": "Paid in cash",
        }
        response = self.client.post(invoice.urls["settle"], data, headers=MODAL)
        self.assertContains(response, 'value="paid-in-past"')
        response = self.client.post(
            invoice.urls["settle"],
            data | {WarningsForm.ignore_warnings_id: "paid-in-past"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        invoice.refresh_from_db()
        self.assertEqual(
            (invoice.status, invoice.closed_on), (Invoice.PAID, in_days(-200))
        )

    def test_services_invoice_with_ineligible_down_payment(self):
        """Saving releases down payments which can't be applied anymore"""
        project = factories.ProjectFactory.create()
        kwargs = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "postal_address": "Anything\nStreet\nCity",
        }
        down_payment = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=100, **kwargs
        )
        invoice = factories.InvoiceFactory.create(
            type=Invoice.SERVICES, down_payment_total=100, **kwargs
        )
        Invoice.objects.filter(pk=down_payment.pk).update(
            down_payment_applied_to=invoice
        )
        self.client.force_login(project.owned_by)

        response = self.client.post(
            invoice.urls["update"], invoice_to_dict(invoice, title="Changed")
        )
        self.assertRedirects(response, invoice.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.down_payment_total, 0)
        down_payment.refresh_from_db()
        self.assertIsNone(down_payment.down_payment_applied_to)

    def test_invoices_in_preparation_are_deleted(self):
        """Invoices which haven't been sent are deleted, not cancelled"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=dt.date.today(),
            due_on=dt.date.today(),
            postal_address="Test\nStreet\nCity",
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(
                invoice, status=Invoice.CANCELED, payment_notice="Wrong customer"
            ),
        )
        self.assertContains(
            response,
            "Invoices which haven&#x27;t been sent are deleted, not cancelled.",
        )
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)

    def test_delete_invoice_with_credit_entry(self):
        """Invoices in preparation with a payment aren't deleted, those
        without are"""
        invoice = factories.InvoiceFactory.create()
        factories.CreditEntryFactory.create(invoice=invoice)
        without = factories.InvoiceFactory.create()
        self.client.force_login(invoice.owned_by)

        response = self.client.get(invoice.urls["delete"])
        self.assertRedirects(response, invoice.urls["detail"])
        self.assertEqual(
            messages(response),
            [
                (
                    "A payment has been assigned to this invoice, it cannot be"
                    " deleted. Cancel it or unassign the payment first."
                )
            ],
        )

        response = self.client.get(without.urls["delete"])
        self.assertEqual(response.status_code, 200)

    def test_cancellation_with_payment_notice(self):
        """Canceling invoices requires entering a payment notice"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=dt.date.today(),
            due_on=dt.date.today(),
            postal_address="Test\nStreet\nCity",
            status=Invoice.CANCELED,
        )

        msg = [
            (
                "payment_notice",
                ["Please provide a short reason for the invoice cancellation."],
            )
        ]

        with self.assertRaises(ValidationError) as cm:
            invoice.clean_fields()
        self.assertEqual(list(cm.exception), msg)

    def test_reminders(self):
        """The reminders view allows exporting dunning letters"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )
        factories.InvoiceFactory.create(
            subtotal=100,
            customer=invoice.customer,
            contact=invoice.contact,
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/invoices/reminders/")
        self.assertContains(response, "Not reminded yet", 2)

        # Only sending reminders marks invoices as reminded
        response = self.client.post("/invoices/reminders/", {"invoice": invoice.pk})
        self.assertEqual(response.status_code, 405)
        invoice.refresh_from_db()
        self.assertIsNone(invoice.last_reminded_on)

        response = self.client.get(
            f"/invoices/reminders/{invoice.customer_id}/{invoice.contact_id}/"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

        invoice.refresh_from_db()
        self.assertIs(invoice.last_reminded_on, None)

        invoice.last_reminded_on = dt.date.today()
        invoice.save()
        self.assertEqual(invoice.payment_reminders_sent_at(), [dt.date.today()])

        response = self.client.get("/invoices/reminders/")
        self.assertContains(response, "Not reminded yet", 1)

    def test_send_reminder_without_overdue_invoices(self):
        """Sending a reminder for invoices paid since the form was loaded is
        an error, not a crash"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-60), due_on=in_days(-45), status=Invoice.SENT
        )
        self.client.force_login(factories.UserFactory.create())
        url = f"/invoices/reminders/{invoice.customer_id}/{invoice.contact_id}/send/"
        invoice.status = Invoice.PAID
        invoice.closed_on = in_days(0)
        invoice.save()

        response = self.client.post(
            url,
            {"email": "a@example.com"},
            headers=MODAL,
        )
        self.assertContains(response, "No overdue invoices for this contact.")
        self.assertEqual(len(mail.outbox), 0)

    @mock.patch.object(
        settings.WORKBENCH, "BOOKKEEPING_EMAIL", "bookkeeping@example.com"
    )
    def test_send_reminder_recipients_once(self):
        """Owners sending their own reminder get it once (in Cc), like the
        recipient and the bookkeeping, regardless of the case"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )
        self.client.force_login(invoice.owned_by)
        self.client.post(
            f"/invoices/reminders/{invoice.customer_id}/{invoice.contact_id}/send/",
            {"email": "Bookkeeping@example.com"},
            headers=MODAL,
        )
        (message,) = mail.outbox
        self.assertEqual(message.to, ["Bookkeeping@example.com"])
        self.assertEqual(message.cc, [invoice.owned_by.email])
        self.assertEqual(message.bcc, [])

    def test_dunning_letter_address(self):
        """Dunning letters use the address of the newest overdue invoice"""
        old = factories.InvoiceFactory.create(
            subtotal=100,
            invoiced_on=in_days(-90),
            due_on=in_days(-60),
            status=Invoice.SENT,
            postal_address="Old\nStreet\nCity",
        )
        factories.InvoiceFactory.create(
            subtotal=100,
            customer=old.customer,
            contact=old.contact,
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
            postal_address="New\nStreet\nCity",
        )
        with mock.patch.object(PDFDocument, "p", autospec=True) as p:
            PDFDocument(io.BytesIO()).dunning_letter(
                invoices=Invoice.objects.overdue().filter(customer=old.customer)
            )
        self.assertEqual(p.call_args_list[0].args[1], "New\nStreet\nCity")

    def test_dunning_letter_markup(self):
        """Titles are text, not markup, also those of down payments"""
        project = factories.ProjectFactory.create()
        down_payment = factories.InvoiceFactory.create(
            project=project,
            type=Invoice.DOWN_PAYMENT,
            subtotal=100,
            title="R&D <b>",
            invoiced_on=in_days(-90),
            status=Invoice.SENT,
        )
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            subtotal=1000,
            title="R&D <b>",
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )
        down_payment.down_payment_applied_to = invoice
        down_payment.save()
        invoice.down_payment_total = down_payment.total_excl_tax
        invoice.save()

        document = PDFDocument(io.BytesIO())
        document.dunning_letter(invoices=[invoice])
        document.generate()

    def test_dunning_letter_invoice_numbers(self):
        """The dunning letter's table lists the invoices with their numbers,
        customers pay by number"""
        invoice = factories.InvoiceFactory.create(
            subtotal=1000,
            title="Relaunch",
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )
        document = PDFDocument(io.BytesIO())
        tables = []
        table = document.table
        with mock.patch.object(
            document,
            "table",
            side_effect=lambda rows, *a, **kw: (
                tables.append(rows),
                table(rows, *a, **kw),
            ),
        ):
            document.dunning_letter(invoices=[invoice])
        cell = tables[0][1][0]
        self.assertIn(invoice.code, cell.text)
        self.assertIn("Relaunch", cell.text)

    def test_send_reminder_language(self):
        """Dunning letters sent by mail are in the language of PDFs, not in
        the sender's"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )
        user = factories.UserFactory.create(language="en")
        self.client.force_login(user)
        languages = []
        original = PDFDocument.dunning_letter

        def capture(self, **kwargs):
            languages.append(get_language())
            return original(self, **kwargs)

        with mock.patch.object(PDFDocument, "dunning_letter", capture):
            self.client.post(
                f"/invoices/reminders/{invoice.customer_id}/{invoice.contact_id}/send/",
                {"email": "a@example.com"},
                headers=MODAL,
            )
        self.assertEqual(languages, [settings.WORKBENCH.PDF_LANGUAGE])

    def test_reminders_of_a_contact_who_moved(self):
        """Reminders are per customer and contact, a contact who moved gets
        separate reminders for the invoices of each organization"""
        old = factories.OrganizationFactory.create(
            accounts_payable_email="kreditoren@alt.example.com"
        )
        new = factories.OrganizationFactory.create(
            accounts_payable_email="kreditoren@neu.example.com"
        )
        person = factories.PersonFactory.create(organization=old)
        overdue = {
            "contact": person,
            "invoiced_on": in_days(-60),
            "due_on": in_days(-45),
            "status": Invoice.SENT,
        }
        old_invoice = factories.InvoiceFactory.create(
            subtotal=100, customer=old, **overdue
        )
        person.organization = new
        person.save()
        new_invoice = factories.InvoiceFactory.create(
            subtotal=100, customer=new, **overdue
        )
        self.client.force_login(factories.UserFactory.create())

        url = f"/invoices/reminders/{old.pk}/{person.pk}/"
        response = self.client.get(f"{url}send/")
        self.assertContains(response, old_invoice.code)
        self.assertNotContains(response, new_invoice.code)
        self.assertContains(response, "kreditoren@alt.example.com")
        self.assertNotContains(response, "kreditoren@neu.example.com")
        self.assertEqual(self.client.get(url)["content-type"], "application/pdf")
        response = self.client.get("/invoices/reminders/")
        self.assertContains(response, f'href="{url}"')
        self.assertContains(
            response, f'href="/invoices/reminders/{new.pk}/{person.pk}/"'
        )

    def test_send_to_the_customer_of_a_contact_who_moved(self):
        """Sending invoices suggests the addresses of the invoice's customer,
        not those of the organization its contact moved to, like reminders
        (also the proposal of recurring invoices)"""
        old = factories.OrganizationFactory.create(
            accounts_payable_email="kreditoren@alt.example.com"
        )
        new = factories.OrganizationFactory.create(
            accounts_payable_email="kreditoren@neu.example.com"
        )
        person = factories.PersonFactory.create(organization=old)
        invoice = factories.InvoiceFactory.create(
            customer=old, contact=person, subtotal=100, postal_address="A\nB\nC"
        )
        person.organization = new
        person.save()
        self.client.force_login(invoice.owned_by)

        response = self.client.get(invoice.urls["send"], headers=MODAL)
        self.assertContains(response, 'value="kreditoren@alt.example.com"')
        self.assertNotContains(response, "kreditoren@neu.example.com")
        data = self.client.get(
            "/recurring-invoices/mail-proposal/",
            {"customer": old.pk, "contact": person.pk, "title": "Hosting"},
        ).json()
        self.assertEqual(data["send_to"], "kreditoren@alt.example.com")

    def test_everything_requires_signing_in(self):
        """Pages everyone may open still need signing in"""
        entry = factories.CreditEntryFactory.create()
        invoice = factories.InvoiceFactory.create()
        offer = factories.OfferFactory.create()
        for url in [
            "/credit-control/",
            entry.get_absolute_url(),
            "/invoices/",
            "/invoices/autocomplete/?q=a",
            invoice.get_absolute_url(),
            invoice.urls["pdf"],
            "/recurring-invoices/",
            offer.urls["pdf"],
            offer.urls["update"],
            offer.project.urls["profitability"],
            "/report/key-data/",
            "/report/open-items-list/",
            f"/history/invoices_invoice/id/{invoice.pk}/",
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/accounts/login/", response["Location"])

    @travel("2026-11-24 08:00")  # A Tuesday
    def test_autodunning_payments_of_friday(self):
        """Payments of the last three weekdays are recent enough, weekends
        don't count"""
        factories.UserFactory.create()
        factories.CreditEntryFactory.create(value_date=dt.date(2026, 11, 20))
        autodunning()
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("Please update the list", mail.outbox[0].body)

        mail.outbox.clear()
        CreditEntry.objects.update(value_date=dt.date(2026, 11, 18))
        autodunning()
        self.assertIn("Please update the list", mail.outbox[0].body)
        self.assertIn("Please update the list", html_mail(mail.outbox[0]))

    @travel("2026-11-24 08:00")
    def test_autodunning_payment_dated_in_the_future(self):
        """A mistyped value date doesn't make outdated payments recent"""
        factories.UserFactory.create()
        factories.CreditEntryFactory.create(value_date=dt.date(2026, 6, 20))
        factories.CreditEntryFactory.create(value_date=dt.date(2062, 11, 20))
        autodunning()
        self.assertIn("Please update the list", mail.outbox[0].body)

    def test_autodunning_total_of_the_reminder(self):
        """The mail shows what the reminder asks for: all overdue invoices of
        the contact, also those reminded recently. Contacts whose invoices
        have all been reminded recently aren't listed."""
        factories.UserFactory.create()
        factories.CreditEntryFactory.create(notes="Note")
        kwargs = {
            "invoiced_on": in_days(-60),
            "due_on": in_days(-40),
            "status": Invoice.SENT,
            "liable_to_vat": False,
        }
        invoice = factories.InvoiceFactory.create(subtotal=100, **kwargs)
        kwargs["last_reminded_on"] = in_days(-10)
        factories.InvoiceFactory.create(
            customer=invoice.customer, contact=invoice.contact, subtotal=20, **kwargs
        )
        factories.InvoiceFactory.create(subtotal=777, **kwargs)
        autodunning()
        body = mail.outbox[0].body
        self.assertIn("\n120.00", body)
        self.assertNotIn("777", body)
        self.assertNotIn("assigned", body)

    def test_autodunning_pending_payments(self):
        """Payments not assigned yet may belong to the invoices listed"""
        factories.UserFactory.create()
        for _i in range(2):
            factories.CreditEntryFactory.create()
        factories.CreditEntryFactory.create(notes="Not for an invoice")
        factories.InvoiceFactory.create(
            invoiced_on=in_days(-60),
            due_on=in_days(-40),
            status=Invoice.SENT,
            subtotal=100,
        )
        autodunning()
        (message,) = mail.outbox
        self.assertIn("2 payments haven't been assigned", message.body)
        self.assertIn("2 payments haven", html_mail(message))

    def test_third_party_costs_higher(self):
        """Third party costs above the amount they're contained in warn, as
        for logged costs, once"""
        invoice = factories.InvoiceFactory.create(
            type=Invoice.FIXED,
            subtotal=100,
            third_party_costs=50,
            postal_address="A\nB\nC",
        )
        self.client.force_login(invoice.owned_by)
        data = loaded_form_data(self.client.get(invoice.urls["update"]))
        warning = "Third party costs shouldn&#x27;t be higher than costs."
        response = self.client.post(
            invoice.urls["update"], data | {"third_party_costs": 150}
        )
        self.assertContains(response, warning)
        response = self.client.post(
            invoice.urls["update"],
            data
            | {
                "third_party_costs": 150,
                WarningsForm.ignore_warnings_id: "third-party-costs-higher",
            },
        )
        self.assertEqual(response.status_code, 302, response.context)
        # Saving something else doesn't warn again
        data = loaded_form_data(self.client.get(invoice.urls["update"]))
        response = self.client.post(invoice.urls["update"], data | {"title": "Other"})
        self.assertEqual(response.status_code, 302)

    def test_third_party_costs_higher_on_lines(self):
        """Lines of services invoices warn too"""
        project = factories.ProjectFactory.create()
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        self.client.force_login(invoice.owned_by)
        data = {"title": "Print", "cost": 100, "third_party_costs": 150}
        url = invoice.urls["createservice"]
        self.assertContains(
            self.client.post(url, data, headers=MODAL),
            "Third party costs shouldn&#x27;t be higher than costs.",
        )
        response = self.client.post(url, data | {"cost": 150}, headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_autodunning_without_contact(self):
        """Auto dunning lists overdue invoices without a contact (e.g. after
        the person has been deleted) under their customer"""
        factories.UserFactory.create()
        factories.CreditEntryFactory.create()
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-60),
            due_on=in_days(-40),
            status=Invoice.SENT,
            contact=None,
            subtotal=100,
        )
        autodunning()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(invoice.customer.name, mail.outbox[0].body)
        # Amounts customers owe, like the reminders and the dunning letter
        self.assertIn(currency(invoice.total), mail.outbox[0].body)
        self.assertNotEqual(invoice.total, invoice.total_excl_tax)
        self.assertIn(currency(invoice.total), html_mail(mail.outbox[0]))

    def test_postpone_reminders(self):
        """Postponing reminders removes invoices from the reminders list"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/invoices/reminders/")
        self.assertContains(response, "Not reminded yet", 1)

        invoice.postpone_reminders_until = in_days(15)
        invoice.save()
        self.assertTrue(invoice.reminders_are_postponed)
        self.assertNotIn(invoice, Invoice.objects.overdue())
        self.assertNotIn(invoice, Invoice.objects.autodunning())

        response = self.client.get("/invoices/reminders/")
        self.assertNotContains(response, "Not reminded yet")

        # The invoice reappears once the postponement has run out.
        invoice.postpone_reminders_until = dt.date.today()
        invoice.save()
        self.assertFalse(invoice.reminders_are_postponed)
        self.assertIn(invoice, Invoice.objects.overdue())

        response = self.client.get("/invoices/reminders/")
        self.assertContains(response, "Not reminded yet", 1)

    def test_credits_are_not_overdue(self):
        """Customers aren't reminded of credits"""
        credit = factories.InvoiceFactory.create(
            type=Invoice.CREDIT,
            subtotal=Decimal(-100),
            invoiced_on=in_days(-40),
            due_on=in_days(-30),
            status=Invoice.SENT,
        )
        self.assertNotIn(credit, Invoice.objects.overdue())
        self.assertNotIn(credit, Invoice.objects.maybe_actionable(user=credit.owned_by))
        # Due (the list filter, the key data) means sent and due, credits
        # included: they're netted like the open totals
        self.assertIn(credit, Invoice.objects.due())
        self.client.force_login(credit.owned_by)
        response = self.client.get("/invoices/?s=due")
        self.assertContains(response, credit.get_absolute_url())

    def test_defined_searches(self):
        """The defined searches of the list each find their invoice only"""
        create = factories.InvoiceFactory.create
        today = dt.date.today()
        sent = {
            "status": Invoice.SENT,
            "subtotal": 100,
            "invoiced_on": today,
            "due_on": in_days(15),
        }
        old = {"invoiced_on": in_days(-60), "due_on": in_days(-45)}

        def down_payment(**kwargs):
            project = factories.ProjectFactory.create(**kwargs)
            return create(
                **sent,
                type=Invoice.DOWN_PAYMENT,
                project=project,
                customer=project.customer,
                contact=project.contact,
            )

        invoices = {
            "": create(**sent),
            "overdue": create(**sent | old),
            "reminders-postponed": create(
                **sent | old, postpone_reminders_until=in_days(10)
            ),
            "late-due-date": create(**sent | {"due_on": in_days(32)}),
            "sent-dated-in-future": create(
                **sent | {"invoiced_on": in_days(5), "due_on": in_days(35)}
            ),
            "old-drafts": create(created_at=timezone.now() - dt.timedelta(days=31)),
            "down-payments-not-applied": down_payment(),
        }
        # Cancelled invoices and the down payments of closed projects are done
        create(
            status=Invoice.CANCELED,
            invoiced_on=today,
            due_on=in_days(90),
            closed_on=today,
            payment_notice="Mistake",
        )
        down_payment(closed_on=today)
        # Never deducted by design
        invoice = down_payment()
        invoice.recurring_invoice = factories.RecurringInvoiceFactory.create(
            create_project=True
        )
        invoice.save()

        self.client.force_login(invoices[""].owned_by)
        for search, invoice in invoices.items():
            if not search:
                continue
            with self.subTest(search=search):
                response = self.client.get(f"/invoices/?s={search}")
                self.assertEqual(list(response.context["object_list"]), [invoice])

    def test_nothing_to_pay_is_not_overdue(self):
        """Customers aren't reminded of invoices whose down payments cover
        the total"""
        invoice = factories.InvoiceFactory.create(
            subtotal=Decimal(1000),
            down_payment_total=Decimal(1000),
            invoiced_on=in_days(-40),
            due_on=in_days(-30),
            status=Invoice.SENT,
        )
        self.assertEqual(invoice.total, 0)
        self.assertNotIn(invoice, Invoice.objects.overdue())

    def test_postpone_reminders_limit(self):
        """Reminders cannot be postponed indefinitely"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
        )

        invoice.postpone_reminders_until = in_days(
            Invoice.MAX_POSTPONE_REMINDERS_DAYS + 1
        )
        with self.assertRaises(ValidationError) as cm:
            invoice.clean_fields(exclude={"postal_address"})
        self.assertIn("postpone_reminders_until", cm.exception.error_dict)

        invoice.postpone_reminders_until = in_days(Invoice.MAX_POSTPONE_REMINDERS_DAYS)
        invoice.clean_fields(exclude={"postal_address"})

    def test_detail_total_incl_tax(self):
        """The detail page marks the total incl. tax with a badge, the PDF
        keeps its title"""
        invoice = factories.InvoiceFactory.create(
            type=Invoice.DOWN_PAYMENT, subtotal=100, liable_to_vat=True
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.get(invoice.get_absolute_url())
        self.assertContains(
            response, '<div class="wb-stat-label">Down payment total</div>'
        )
        self.assertContains(response, "wb-tax-badge", count=2)
        self.assertNotContains(response, invoice.total_title)

    def test_detail_dates(self):
        """The detail page shows all dates, not only the badge's tooltip"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=dt.date(2026, 11, 30),
            due_on=dt.date(2026, 12, 31),
            closed_on=dt.date(2026, 12, 20),
            created_at=timezone.make_aware(dt.datetime(2026, 11, 25, 9, 0)),
            postpone_reminders_until=in_days(10),
            status=Invoice.PAID,
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.get(invoice.get_absolute_url())
        for html in [
            '<div class="wb-stat-value">30.11.2026</div>',
            '<div class="wb-stat-value">31.12.2026</div>',
            '<div class="wb-stat-note">31 days after the invoice date</div>',
            "<dd>25.11.2026</dd>",
            "<dd>20.12.2026</dd>",
        ]:
            self.assertContains(response, html, html=True)
        # Only sent invoices get reminders
        postponed = f"<dd>{local_date_format(in_days(10))}</dd>"
        self.assertNotContains(response, postponed, html=True)
        Invoice.objects.update(status=Invoice.SENT, closed_on=None)
        response = self.client.get(invoice.get_absolute_url())
        self.assertContains(response, postponed, html=True)

        # Drafts may not have dates yet
        invoice = factories.InvoiceFactory.create(invoiced_on=None, due_on=None)
        response = self.client.get(invoice.get_absolute_url())
        self.assertNotContains(response, "after the invoice date")

    def test_postpone_reminders_warning(self):
        """Reminders are postponed in a modal of their own (not in the invoice
        form), postponing far out warns before saving"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-60),
            due_on=in_days(-45),
            status=Invoice.SENT,
            postal_address="Test\nStreet\nCity",
        )
        self.client.force_login(invoice.owned_by)
        headers = MODAL

        response = self.client.get(invoice.urls["update"])
        self.assertNotContains(response, "postpone_reminders_until")
        response = self.client.get(invoice.get_absolute_url())
        self.assertContains(response, invoice.urls["postpone_reminders"])

        def post(days):
            return self.client.post(
                invoice.urls["postpone_reminders"],
                {"modal-postpone_reminders_until": in_days(days).isoformat()},
                headers=headers,
            )

        response = post(Invoice.UNEXPECTED_POSTPONE_REMINDERS_DAYS + 1)
        self.assertContains(response, "postpone-reminders-far-out")
        response = post(Invoice.MAX_POSTPONE_REMINDERS_DAYS + 1)
        self.assertContains(response, "Reminders cannot be postponed")

        response = post(Invoice.UNEXPECTED_POSTPONE_REMINDERS_DAYS)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        invoice.refresh_from_db()
        self.assertEqual(
            invoice.postpone_reminders_until,
            in_days(Invoice.UNEXPECTED_POSTPONE_REMINDERS_DAYS),
        )

        invoice.status = Invoice.PAID
        invoice.closed_on = dt.date.today()
        invoice.save()
        response = post(10)
        self.assertContains(
            response, "Reminders can only be postponed for sent invoices."
        )

    def send_data(self, **kwargs):
        return {
            "modal-email": "contact@example.com",
            "modal-invoiced_on": dt.date.today().isoformat(),
            "modal-due_on": in_days(15).isoformat(),
            "modal-subject": "Rechnung",
            "modal-body": "Anbei die Rechnung.",
        } | {f"modal-{key}": value for key, value in kwargs.items()}

    def test_send_changed_since_opened(self):
        """The proposed text states the total of when the dialog has been
        opened: changes since then (e.g. in another tab) warn"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.get(invoice.urls["send"], headers=MODAL)
        Invoice.objects.filter(pk=invoice.pk).update(subtotal=200)

        response = self.client.post(
            invoice.urls["send"], loaded_form_data(response), headers=MODAL
        )
        self.assertContains(response, 'value="changed-since-loaded"')
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)

    @mock.patch.object(
        settings.WORKBENCH, "BOOKKEEPING_EMAIL", "bookkeeping@example.com"
    )
    def test_send(self):
        """Invoices in preparation are released and mailed to the customer
        with the PDF, the owner in Cc, the owner and the sender in Reply-To; invoiced today, due in
        14 days; the proposed subject and text can be edited"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-10),
            subtotal=100,
            postal_address="Test\nStreet\nCity",
        )
        invoice.contact.emailaddresses.create(email="contact@example.com")
        invoice.customer.email = "info@example.com"
        invoice.customer.accounts_payable_email = "creditors@example.com"
        invoice.customer.save()
        self.client.force_login(invoice.owned_by)
        headers = MODAL

        response = self.client.get(invoice.get_absolute_url())
        self.assertContains(response, invoice.urls["send"])
        # The accounts payable address is shown with the organization's notes
        self.assertContains(
            response, '<a href="mailto:creditors@example.com">creditors@example.com</a>'
        )
        response = self.client.get(invoice.urls["send"], headers=headers)
        self.assertContains(
            response,
            "[&quot;creditors@example.com&quot;, &quot;contact@example.com&quot;,"
            " &quot;info@example.com&quot;]",
        )
        self.assertContains(response, 'value="creditors@example.com"')
        self.assertContains(response, f'value="{in_days(14).isoformat()}"')
        # The proposal
        self.assertContains(response, f"Rechnung {invoice.code} von")
        self.assertContains(response, "Sehr geehrte Damen und Herren")
        due_on = local_date_format(in_days(14))
        self.assertContains(response, f"zahlbar bis {due_on}")
        self.assertContains(response, currency(invoice.total))

        response = self.client.post(
            invoice.urls["send"],
            self.send_data(
                due_on=in_days(20).isoformat(),
                subject="Ihre Rechnung",
                body="Hallo\r\n\r\nZahlbar bis {due_on}, {unknown}.",
            ),
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)
        self.assertEqual(invoice.invoiced_on, dt.date.today())
        self.assertEqual(invoice.due_on, in_days(20))

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["contact@example.com"])
        self.assertEqual(message.cc, [invoice.owned_by.email])
        # Replies reach the owner and the bookkeeping
        self.assertEqual(
            message.reply_to, [invoice.owned_by.email, "bookkeeping@example.com"]
        )
        self.assertEqual(message.subject, "Ihre Rechnung")
        # The due date is replaced, unknown placeholders stay
        self.assertEqual(
            message.body,
            f"Hallo\n\nZahlbar bis {local_date_format(in_days(20))}, {{unknown}}.",
        )
        ((filename, content, mimetype),) = message.attachments
        self.assertTrue(filename.endswith(".pdf"))
        self.assertEqual(mimetype, "application/pdf")
        self.assertTrue(content.startswith(b"%PDF"))

        # Only invoices in preparation
        response = self.client.get(invoice.get_absolute_url())
        self.assertNotContains(response, invoice.urls["send"])
        response = self.client.post(
            invoice.urls["send"], self.send_data(), headers=headers
        )
        self.assertContains(response, "Only invoices in preparation can be sent.")
        self.assertEqual(len(mail.outbox), 1)

    def test_send_proposes_due_date_of_invoice(self):
        """The dialog and its text take over the invoice's due date. Invoices
        dated earlier are dated today: their terms of payment start today too
        if less than 14 days would remain"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        for invoiced_on, due_on, expected in [
            (0, 14, 14),
            (0, 30, 30),
            (0, 7, 7),
            (-3, 20, 20),
            (-3, 11, 14),
            (-30, -20, 10),
            (3, 10, 10),
            (None, None, 14),
        ]:
            with self.subTest(invoiced_on=invoiced_on, due_on=due_on):
                Invoice.objects.filter(pk=invoice.pk).update(
                    invoiced_on=None if invoiced_on is None else in_days(invoiced_on),
                    due_on=None if due_on is None else in_days(due_on),
                )
                response = self.client.get(invoice.urls["send"], headers=MODAL)
                form = response.context["form"]
                self.assertEqual(form["invoiced_on"].value(), dt.date.today())
                self.assertEqual(form["due_on"].value(), in_days(expected))
                self.assertIn(
                    f"zahlbar bis {local_date_format(in_days(expected))}.",
                    form["body"].value(),
                )
                # Finds the due date in the text when it changes
                self.assertRegex(
                    form.fields["body"].widget.attrs["data-template"],
                    r"zahlbar bis \{due_on\}\.",
                )

    def test_send_negative_total(self):
        """Invoices with a negative total can't be sent"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, down_payment_total=300, postal_address="A\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["send"],
            self.send_data(),
            headers=MODAL,
        )
        self.assertContains(response, "The total of the invoice is negative")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_dates(self):
        """Sending with an invoice date in the past warns, due dates before
        the invoice date are refused"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["send"],
            self.send_data(invoiced_on=in_days(-10).isoformat()),
            headers=MODAL,
        )
        self.assertContains(response, 'value="invoiced-in-past"')
        response = self.client.post(
            invoice.urls["send"],
            self.send_data(due_on=in_days(-1).isoformat()),
            headers=MODAL,
        )
        self.assertContains(response, "Due date has to be after invoice date.")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)
        self.assertEqual(len(mail.outbox), 0)

    def test_send_down_payments_not_applied(self):
        """Sending warns when the project's invoiced down payments stay
        unapplied, like the invoice form"""
        project = factories.ProjectFactory.create()
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            type=Invoice.DOWN_PAYMENT,
            subtotal=1000,
            status=Invoice.SENT,
        )
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            subtotal=3000,
            postal_address="A\nStreet\nCity",
        )
        self.client.force_login(invoice.owned_by)
        headers = MODAL
        response = self.client.post(
            invoice.urls["send"], self.send_data(), headers=headers
        )
        self.assertContains(response, 'value="down-payments-not-applied"')
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)
        self.assertEqual(len(mail.outbox), 0)

        response = self.client.post(
            invoice.urls["send"],
            self.send_data()
            | {WarningsForm.ignore_warnings_id: "down-payments-not-applied"},
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(len(mail.outbox), 1)

    def test_send_proposal_without_amount_due(self):
        """Credits and invoices without an amount due aren't payable"""
        credit = factories.InvoiceFactory.create(type=Invoice.CREDIT, subtotal=-100)
        self.client.force_login(credit.owned_by)
        headers = MODAL

        response = self.client.get(credit.urls["send"], headers=headers)
        self.assertContains(response, f"unsere Gutschrift {credit.code}")
        self.assertContains(response, f"über CHF {currency(-credit.total)}.")
        self.assertNotContains(response, "zahlbar bis")

        invoice = factories.InvoiceFactory.create(subtotal=0)
        response = self.client.get(invoice.urls["send"], headers=headers)
        self.assertContains(response, f"unsere Rechnung {invoice.code}")
        self.assertNotContains(response, "zahlbar bis")

    def test_plain_text_mails_not_escaped(self):
        """Mails to customers are plain text: titles and names aren't HTML
        escaped"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, title="Wartung & Support <2026>"
        )
        _subject, body = sending.proposal(invoice, "")
        self.assertIn("«Wartung & Support <2026>»", body)

        mail = render_to_mail(
            "invoices/reminder_mail", {"WORKBENCH": {"PDF_COMPANY": "Muster & Co."}}
        )
        self.assertEqual(mail.subject, "Zahlungserinnerung von Muster & Co.")
        self.assertIn("Muster & Co.", mail.body)

    def test_fill_credit_total(self):
        """{total} of credits is the amount credited, like in the proposal"""
        credit = factories.InvoiceFactory.create(type=Invoice.CREDIT, subtotal=-100)
        self.assertEqual(sending.fill("{total}", credit), currency(-credit.total))

    def test_send_salutation_and_failure(self):
        """The proposal uses the contact's salutation and Du or Sie only for
        their own addresses; invoices stay in preparation when the mail
        can't be sent"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        invoice.contact.salutation = "Liebe Anna"
        invoice.contact.address_on_first_name_terms = True
        invoice.contact.save()
        invoice.contact.emailaddresses.create(email="anna@example.com")
        self.client.force_login(invoice.owned_by)
        headers = MODAL

        response = self.client.get(invoice.urls["send"], headers=headers)
        self.assertContains(response, "Liebe Anna")
        self.assertContains(response, "Im Anhang findest du")
        Person.objects.filter(pk=invoice.contact.pk).update(salutation="")
        response = self.client.get(invoice.urls["send"], headers=headers)
        self.assertContains(response, f"Hallo {invoice.contact.given_name}")
        invoice.customer.accounts_payable_email = "creditors@example.com"
        invoice.customer.save()
        response = self.client.get(invoice.urls["send"], headers=headers)
        self.assertContains(response, "Sehr geehrte Damen und Herren")
        self.assertContains(response, "Im Anhang finden Sie")
        self.assertNotContains(response, "Liebe Anna")

        with mock.patch.object(
            EmailMultiAlternatives, "send", side_effect=OSError("Connection refused")
        ):
            response = self.client.post(
                invoice.urls["send"], self.send_data(), headers=headers
            )
        self.assertContains(response, "Unable to send the invoice: Connection refused")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)

    @mock.patch.object(
        settings.WORKBENCH, "BOOKKEEPING_EMAIL", "bookkeeping@example.com"
    )
    def test_send_with_cc_case_insensitive(self):
        """Addresses in Cc are duplicates regardless of their case, also of
        the recipient, the owner and the bookkeeping (in Bcc otherwise)"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        invoice.contact.emailaddresses.create(email="contact@example.com")
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["send"],
            self.send_data(
                cc=(
                    f"Contact@Example.com, a@example.com, A@example.com,"
                    f" {invoice.owned_by.email.upper()}, BOOKKEEPING@example.com"
                )
            ),
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        (message,) = mail.outbox
        self.assertEqual(
            message.cc,
            ["a@example.com", "BOOKKEEPING@example.com", invoice.owned_by.email],
        )
        self.assertEqual(message.bcc, [])

    def test_send_to_owner(self):
        """Invoices sent to their owner list them once (in To)"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["send"],
            self.send_data(email=invoice.owned_by.email.upper()),
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        (message,) = mail.outbox
        self.assertEqual(message.to, [invoice.owned_by.email.upper()])
        self.assertEqual(message.cc, [])

    def test_send_with_cc(self):
        """Further recipients get the invoice in Cc with the owner, separated
        by commas or semicolons (duplicates once), each of them validated"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        invoice.contact.emailaddresses.create(email="contact@example.com")
        self.client.force_login(invoice.owned_by)

        response = self.client.get(invoice.urls["send"], headers=MODAL)
        self.assertContains(response, 'name="modal-cc"')
        self.assertContains(response, "data-suggestions-multiple")

        response = self.client.post(
            invoice.urls["send"],
            self.send_data(cc="a@example.com, nonsense"),
            headers=MODAL,
        )
        self.assertContains(response, "Enter a valid email address: nonsense")
        self.assertEqual(len(mail.outbox), 0)

        response = self.client.post(
            invoice.urls["send"],
            self.send_data(
                cc="a@example.com, b@example.com;a@example.com ;contact@example.com"
            ),
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        (message,) = mail.outbox
        self.assertEqual(message.to, ["contact@example.com"])
        self.assertEqual(
            message.cc, ["a@example.com", "b@example.com", invoice.owned_by.email]
        )
        self.assertEqual(
            [m.message for m in get_messages(response.wsgi_request)],
            [
                (
                    "The invoice has been sent to contact@example.com, a@example.com,"
                    " b@example.com."
                )
            ],
        )

    def test_send_requires_dates_after_freeze(self):
        """Invoices can't be sent with a frozen invoice date"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        FreezeDate.objects.create(up_to=in_days(-5))
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["send"],
            self.send_data(invoiced_on=in_days(-10).isoformat()),
            headers=MODAL,
        )
        self.assertContains(response, "Cannot create an invoice with a date of")
        self.assertEqual(len(mail.outbox), 0)

    def test_send_warns_about_future_dates(self):
        """Sending warns about invoice dates more than three months ahead,
        like the invoice form"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["send"],
            self.send_data(
                invoiced_on=in_days(100).isoformat(), due_on=in_days(115).isoformat()
            ),
            headers=MODAL,
        )
        self.assertContains(response, "invoiced-in-future")
        self.assertEqual(len(mail.outbox), 0)

    def test_send_concurrently(self):
        """An invoice sent from two tabs at the same moment is mailed once:
        the second request waits for the first one's lock and re-reads the
        status (simulated by a copy loaded before the first one was sent)"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        stale = Invoice.objects.get(pk=invoice.pk)
        self.client.force_login(invoice.owned_by)
        headers = MODAL

        response = self.client.post(
            invoice.urls["send"], self.send_data(), headers=headers
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        with mock.patch(
            "workbench.invoices.views.SendInvoiceView.get_object", return_value=stale
        ):
            response = self.client.post(
                invoice.urls["send"], self.send_data(), headers=headers
            )
        self.assertContains(response, "Only invoices in preparation can be sent.")
        self.assertEqual(len(mail.outbox), 1)

    def test_settle_in_the_future(self):
        """Payments and cancellations can't be dated after today, the
        invoice would stay open until then"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
            subtotal=100,
            status=Invoice.SENT,
            postal_address="Test\nStreet\nCity",
        )
        self.client.force_login(invoice.owned_by)
        for status in [Invoice.PAID, Invoice.CANCELED]:
            response = self.client.post(
                invoice.urls["settle"],
                {
                    "modal-status": status,
                    "modal-closed_on": in_days(1).isoformat(),
                    "modal-payment_notice": "Notice",
                },
                headers=MODAL,
            )
            self.assertContains(response, "can&#x27;t be after today")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)

    def test_settle(self):
        """Sent invoices are marked as paid or cancelled in a modal with only
        the closing date, the status and the payment notice"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
            subtotal=100,
            status=Invoice.SENT,
            postal_address="Test\nStreet\nCity",
        )
        self.client.force_login(invoice.owned_by)
        headers = MODAL
        response = self.client.get(invoice.get_absolute_url())
        self.assertContains(response, invoice.urls["settle"])

        response = self.client.get(
            f"{invoice.urls['settle']}?status={Invoice.CANCELED}", headers=headers
        )
        self.assertContains(response, 'id="id_modal-status_1" checked')

        response = self.client.post(
            invoice.urls["settle"],
            {"modal-status": Invoice.CANCELED, "modal-closed_on": ""},
            headers=headers,
        )
        self.assertContains(
            response, "Please provide a short reason for the invoice cancellation."
        )

        # Payments need a notice too
        response = self.client.post(
            invoice.urls["settle"],
            {"modal-status": Invoice.PAID, "modal-closed_on": ""},
            headers=headers,
        )
        self.assertContains(response, "Please provide a short payment notice")

        response = self.client.post(
            invoice.urls["settle"],
            {
                "modal-status": Invoice.PAID,
                "modal-closed_on": "",
                "modal-payment_notice": "Paid in cash",
            },
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        invoice.refresh_from_db()
        self.assertEqual(
            (invoice.status, invoice.closed_on, invoice.payment_notice),
            (Invoice.PAID, dt.date.today(), "Paid in cash"),
        )

        # Only sent invoices
        response = self.client.post(
            invoice.urls["settle"],
            {"modal-status": Invoice.CANCELED, "modal-payment_notice": "Oops"},
            headers=headers,
        )
        self.assertContains(response, "Only sent invoices can be settled here.")

    def test_reset_last_invoiced_on(self):
        """last_reminded_on < invoiced_on values are silently corrected/dropped"""
        invoice = factories.InvoiceFactory.create(
            invoiced_on=in_days(0), last_reminded_on=in_days(-15)
        )
        self.assertIsNone(invoice.last_reminded_on)

    def test_invoice_in_preparation_message(self):
        """More than one project invoice in preparation produces a warning"""
        project = factories.ProjectFactory.create()
        factories.InvoiceFactory.create(project=project)
        self.client.force_login(project.owned_by)

        url = project.urls["createinvoice"] + "?type=fixed"
        response = self.client.get(url)
        self.assertContains(
            response, "This project already has an invoice in preparation."
        )

    def test_credit(self):
        """CREDIT invoices"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        url = project.urls["createinvoice"] + "?type=credit"

        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "description": "bla",
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": 2500,
                "third_party_costs": 0,
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice = project.invoices.latest("pk")
        self.assertRedirects(response, invoice.urls["detail"])

        self.assertAlmostEqual(invoice.subtotal, -2500)
        self.assertEqual(self.client.get(invoice.urls["pdf"]).status_code, 200)

        response = self.client.get(
            invoice.urls["update"],
        )
        self.assertContains(response, 'value="2500.00"')

        response = self.client.get(invoice.urls["pdf"])
        self.assertEqual(response.status_code, 200)  # No crash

    def test_no_negative_invoices(self):
        """Invoice subtotals and totals should not be negative"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        url = project.urls["createinvoice"] + "?type=credit"
        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "description": "bla",
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": -2500,
                "third_party_costs": 0,
            },
        )
        self.assertContains(
            response, "A negative subtotal is almost certainly an error."
        )

        url = project.urls["createinvoice"] + "?type=fixed"
        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "description": "bla",
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": -2500,
                "third_party_costs": 0,
            },
        )
        self.assertContains(
            response, "A negative subtotal is almost certainly an error."
        )

        # Neither through the discount
        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "description": "bla",
                "owned_by": project.owned_by_id,
                "discount": 500,
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": 100,
                "third_party_costs": 0,
            },
        )
        self.assertContains(response, "The discount is larger than the subtotal.")

        # Invoices without project are fixed amount invoices too
        url = f"/invoices/create/?contact={project.contact_id}"
        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "title": "Without project",
            "owned_by": project.owned_by_id,
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
            "third_party_costs": 0,
        }
        response = self.client.post(url, data | {"subtotal": -2500, "discount": 0})
        self.assertContains(
            response, "A negative subtotal is almost certainly an error."
        )
        response = self.client.post(url, data | {"subtotal": 100, "discount": 500})
        self.assertContains(response, "The discount is larger than the subtotal.")
        self.assertEqual(Invoice.objects.count(), 0)
        response = self.client.post(url, data | {"subtotal": 100, "discount": 0})
        self.assertEqual(response.status_code, 302)

    def test_tax_rate_by_service_period(self):
        """The old tax rate for service periods extending into 2024 and the
        new one for those ending before warn"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100, postal_address="Test\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        for tax_rate, until, warns in [
            ("7.70", "2024-01-31", True),
            ("8.10", "2024-01-31", False),
            ("8.10", "2023-12-31", True),
            ("7.70", "2023-12-31", False),
        ]:
            with self.subTest(tax_rate=tax_rate, until=until):
                response = self.client.post(
                    invoice.urls["update"],
                    invoice_to_dict(
                        invoice,
                        tax_rate=tax_rate,
                        service_period_from="2023-12-01",
                        service_period_until=until,
                    ),
                )
                if warns:
                    self.assertContains(response, 'value="tax-rate"')
                else:
                    self.assertRedirects(response, invoice.urls["detail"])

    def test_tax_rate_when_sending(self):
        """The send dialog warns like the invoice form, the service period of
        services invoices is only known after creating them"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            tax_rate=Decimal("8.10"),
            service_period_from=dt.date(2023, 12, 1),
            service_period_until=dt.date(2023, 12, 31),
        )
        self.client.force_login(invoice.owned_by)
        data = {
            "modal-email": "kunde@example.com",
            "modal-invoiced_on": dt.date.today().isoformat(),
            "modal-due_on": in_days(14).isoformat(),
            "modal-subject": "Rechnung",
            "modal-body": "Rechnung",
        }
        response = self.client.post(invoice.urls["send"], data, headers=MODAL)
        self.assertContains(response, 'value="tax-rate"')
        self.assertEqual(mail.outbox, [])

        Invoice.objects.update(service_period_until=dt.date(2024, 1, 31))
        response = self.client.post(invoice.urls["send"], data, headers=MODAL)
        self.assertNotContains(response, 'value="tax-rate"')

    def test_invoice_date_validation(self):
        """Warn when invoice date is too far in the future"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        url = project.urls["createinvoice"] + "?type=fixed"
        response = self.client.post(
            url,
            {
                "contact": project.contact_id,
                "title": project.title,
                "description": "bla",
                "owned_by": project.owned_by_id,
                "discount": 0,
                "liable_to_vat": "1",
                "tax_rate": "8.10",
                "postal_address": "Anything\nStreet\nCity",
                "subtotal": 2500,
                "third_party_costs": 0,
                "invoiced_on": in_days(360).isoformat(),
                "due_on": in_days(360).isoformat(),
            },
        )
        self.assertContains(response, "invoiced-in-future")

        # Only when the date changes, like the other warnings
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            postal_address="Anything\nStreet\nCity",
            invoiced_on=in_days(360),
            due_on=in_days(390),
        )
        response = self.client.post(
            invoice.urls["update"], invoice_to_dict(invoice, title="Changed")
        )
        self.assertRedirects(response, invoice.urls["detail"])

    def test_due_long_after_invoice_date(self):
        """Terms of payment longer than a month (e.g. from November 30 to
        December 31) have to be confirmed"""
        invoice = factories.InvoiceFactory.create(postal_address="Test\nStreet\nCity")
        self.client.force_login(invoice.owned_by)
        today = dt.date.today()

        def post(days, **kwargs):
            return self.client.post(
                invoice.urls["update"],
                invoice_to_dict(
                    invoice,
                    invoiced_on=today.isoformat(),
                    due_on=(today + dt.timedelta(days=days)).isoformat(),
                    **kwargs,
                ),
            )

        self.assertRedirects(post(31), invoice.urls["detail"])
        warning = "due-long-after-invoice-date"
        self.assertContains(post(32), f'value="{warning}"')
        response = post(100, **{WarningsForm.ignore_warnings_id: warning})
        self.assertRedirects(response, invoice.urls["detail"])

        # Only when the dates change
        invoice.refresh_from_db()
        self.assertRedirects(post(100, title="Changed"), invoice.urls["detail"])

    def test_send_invoice_due_long_after_invoice_date(self):
        """Sending invoices warns about long terms of payment too"""
        invoice = factories.InvoiceFactory.create(postal_address="Test\nStreet\nCity")
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["send"],
            {
                "modal-email": "test@example.com",
                "modal-invoiced_on": dt.date.today().isoformat(),
                "modal-due_on": in_days(32).isoformat(),
                "modal-subject": "Invoice",
                "modal-body": "Invoice",
            },
            headers=MODAL,
        )
        self.assertContains(response, 'value="due-long-after-invoice-date"')

        # Also if dating the invoice today makes them long, accepting the
        # proposed dates; not if they have been as long before
        for invoiced_on, due_on, warns in [
            (30, 60, True),
            (None, 90, True),
            (0, 60, False),
            (-10, 60, False),
        ]:
            with self.subTest(invoiced_on=invoiced_on, due_on=due_on):
                invoice = factories.InvoiceFactory.create(
                    postal_address="Test\nStreet\nCity",
                    invoiced_on=None if invoiced_on is None else in_days(invoiced_on),
                    due_on=in_days(due_on),
                )
                form = self.client.get(invoice.urls["send"], headers=MODAL).context[
                    "form"
                ]
                response = self.client.post(
                    invoice.urls["send"],
                    {
                        f"modal-{name}": form[name].value()
                        for name in ["invoiced_on", "due_on", "subject", "body"]
                    }
                    | {"modal-email": "test@example.com"},
                    headers=MODAL,
                )
                invoice.refresh_from_db()
                self.assertEqual(
                    b'value="due-long-after-invoice-date"' in response.content, warns
                )
                self.assertEqual(invoice.status == Invoice.SENT, not warns)

    def test_invoice_closed_on_in_past(self):
        """Warn when invoice payment date is too far in the past"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        invoice = factories.InvoiceFactory.create(postal_address="Test\nStreet\nCity")
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(invoice)
            | {
                "status": Invoice.PAID,
                "closed_on": in_days(-200).isoformat(),
            },
        )
        self.assertContains(response, "paid-in-past")
        # print(response, response.content.decode("utf-8"))
