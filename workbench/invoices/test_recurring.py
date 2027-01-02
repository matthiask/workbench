import datetime as dt
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.core import mail
from django.core.mail import EmailMessage
from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.invoices.forms import recurring_mail_proposal
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.invoices.tasks import create_recurring_invoices_and_notify
from workbench.invoices.utils import recurring
from workbench.reporting.models import FreezeDate
from workbench.tools.api import form_data
from workbench.tools.formats import currency, local_date_format
from workbench.tools.forms import WarningsForm
from workbench.tools.models import default_tax_rate
from workbench.tools.testing import (
    MODAL,
    check_code,
    html_mail,
    loaded_form_data,
    messages,
)
from workbench.tools.validation import in_days


class RecurringTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_dates_and_days_far_away(self):
        """Dates and days beyond the calendar are refused, the periods of a
        start in 9999 were searched for forever"""
        r = factories.RecurringInvoiceFactory.create(postal_address="A\nB\nC")
        self.client.force_login(r.owned_by)
        for data in [
            {"starts_on": "9999-12-31"},
            {"starts_on": "1500-01-01"},
            {"ends_on": "9999-12-31"},
            {"create_invoice_on_day": 999999999},
            {"create_invoice_on_day": -999999999},
        ]:
            with self.subTest(data=data):
                response = self.client.patch(
                    f"/api/recurring-invoices/{r.pk}/",
                    data,
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422, response.content)
                self.assertEqual(
                    [e["loc"][-1] for e in response.json()["detail"]], list(data)
                )

        days = recurring(dt.date(9999, 12, 31), "yearly")
        self.assertEqual(next(days), dt.date(9999, 12, 31))
        with self.assertRaises(ValueError):
            next(days)

    def test_list_ordering(self):
        """The list is ordered unambiguously, pages don't skip or repeat
        recurring invoices with the same customer and title"""
        self.client.force_login(factories.UserFactory.create())
        queryset = self.client.get("/recurring-invoices/").context["object_list"]
        ordering = queryset.query.order_by or queryset.model._meta.ordering
        self.assertEqual(ordering[-1], "pk")

    def test_link_to_recurring_invoice(self):
        """Invoices link to their recurring invoice, which lists them"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2018, 1, 1), periodicity="yearly"
        )
        with travel("2019-01-01 12:00"):
            invoice = ri.create_invoices()[0]
        self.assertEqual(invoice.recurring_invoice, ri)

        self.client.force_login(ri.owned_by)
        response = self.client.get(invoice.get_absolute_url())
        self.assertContains(response, ri.get_absolute_url())
        response = self.client.get(ri.get_absolute_url())
        self.assertContains(response, invoice.get_absolute_url())

    def test_link_existing_invoices(self):
        """The migration links existing invoices of the same customer with
        the same title in the periods created so far, covering exactly a
        period, or with the same title and subtotal before the start;
        unambiguous ones only"""
        from importlib import import_module

        from django.apps import apps

        migration = import_module(
            "workbench.invoices.migrations.0041_link_recurring_invoices"
        )

        ri = factories.RecurringInvoiceFactory.create(
            title="Hosting",
            starts_on=dt.date(2020, 1, 1),
            next_period_starts_on=dt.date(2022, 1, 1),
            subtotal=100,
        )
        other = factories.RecurringInvoiceFactory.create(
            customer=ri.customer,
            title="Hosting",
            starts_on=dt.date(2021, 1, 1),
            next_period_starts_on=dt.date(2022, 1, 1),
            subtotal=200,
        )

        def invoice(day, **kwargs):
            return factories.InvoiceFactory.create(
                customer=ri.customer,
                title=kwargs.pop("title", "Hosting"),
                service_period_from=day,
                service_period_until=kwargs.pop("until", day),
                **kwargs,
            )

        linked = invoice(dt.date(2020, 1, 1), subtotal=100)
        by_subtotal = invoice(dt.date(2021, 1, 1), subtotal=200)
        ambiguous = invoice(dt.date(2021, 1, 1), subtotal=300)
        not_yet = invoice(dt.date(2022, 1, 1), subtotal=100)
        other_title = invoice(dt.date(2020, 1, 1), subtotal=100, title="Domains")
        period = invoice(
            dt.date(2020, 1, 1),
            until=dt.date(2020, 12, 31),
            subtotal=90,
            title="hosting.example.com",
        )
        unrelated = invoice(
            dt.date(2020, 1, 1),
            until=dt.date(2020, 12, 31),
            subtotal=90,
            title="Kitchen",
        )
        edited_period = invoice(dt.date(2019, 6, 1), subtotal=100)
        before = invoice(dt.date(2019, 6, 1), subtotal=90)

        migration.link_recurring_invoices(apps, None)

        def recurring(invoice):
            invoice.refresh_from_db()
            return invoice.recurring_invoice

        self.assertEqual(recurring(linked), ri)
        self.assertEqual(recurring(by_subtotal), other)
        self.assertIsNone(recurring(ambiguous))
        self.assertIsNone(recurring(not_yet))
        self.assertIsNone(recurring(other_title))
        self.assertEqual(recurring(period), ri)
        self.assertIsNone(recurring(unrelated))
        self.assertEqual(recurring(edited_period), ri)
        self.assertIsNone(recurring(before))

    def test_recurring_invoice(self):
        """Creating recurring invoices and invoices from a RI works as expected"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        pa = factories.PostalAddressFactory.create(person=person)

        ri = RecurringInvoice.objects.create(
            customer=person.organization,
            contact=person,
            title="Recurring invoice",
            description="",
            owned_by=person.primary_contact,
            postal_address=pa.postal_address,
            starts_on=dt.date(2018, 1, 1),
            ends_on=dt.date(2018, 12, 31),
            periodicity="monthly",
            subtotal=200,
        )

        self.assertEqual(ri.next_period_starts_on, None)

        with travel("2019-01-01 12:00"):
            self.assertEqual(len(ri.create_invoices()), 12)

        ri.ends_on = None
        ri.save()

        with travel("2019-01-01 12:00"):
            self.assertEqual(len(ri.create_invoices()), 1)

        # Continue generating invoices after January '19
        invoices = []
        for ri in RecurringInvoice.objects.renewal_candidates():
            invoices.extend(ri.create_invoices())
        self.assertTrue(len(invoices) > 1)
        self.assertEqual({invoice.type for invoice in invoices}, {Invoice.FIXED})

    def test_creation(self):
        """Creation of recurring invoices, with the customer/contaact pre-form"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )

        self.client.force_login(person.primary_contact)

        response = self.client.get("/recurring-invoices/create/")
        self.assertNotContains(response, 'name="title"')

        response = self.client.get(f"/recurring-invoices/create/?contact={person.pk}")
        self.assertContains(
            response,
            # No value!
            '<input type="number" name="third_party_costs" step="0.01" class="form-control" required aria-describedby="id_third_party_costs_helptext" id="id_third_party_costs">',
            html=True,
        )
        # print(response, response.content.decode("utf-8"))

        response = self.client.post(
            f"/recurring-invoices/create/?contact={person.pk}",
            {
                "customer": person.organization_id,
                # "contact": person.id,
                "title": "recur",
                "owned_by": person.primary_contact_id,
                "starts_on": dt.date.today().isoformat(),
                "periodicity": "yearly",
                "create_invoice_on_day": -20,
                "subtotal": 500,
                "discount": 0,
                "liable_to_vat": "1",
                "third_party_costs": 0,
                "new_invoices": "prepare",
            },
        )
        self.assertContains(response, "No contact selected.")

        response = self.client.post(
            f"/recurring-invoices/create/?contact={person.pk}",
            {
                "customer": person.organization_id,
                "contact": person.id,
                "title": "recur",
                "owned_by": person.primary_contact_id,
                "starts_on": dt.date.today().isoformat(),
                "periodicity": "yearly",
                "create_invoice_on_day": -20,
                "subtotal": 500,
                "discount": 0,
                "liable_to_vat": "1",
                "third_party_costs": 0,
                "new_invoices": "prepare",
                "postal_address": "Anything",
            },
        )
        self.assertContains(response, 'value="short-postal-address"')

        response = self.client.post(
            f"/recurring-invoices/create/?contact={person.pk}",
            {
                "customer": person.organization_id,
                "contact": person.id,
                "title": "recur",
                "owned_by": person.primary_contact_id,
                "starts_on": dt.date.today().isoformat(),
                "periodicity": "yearly",
                "create_invoice_on_day": -20,
                "subtotal": 500,
                "discount": 0,
                "liable_to_vat": "1",
                "third_party_costs": 0,
                "new_invoices": "prepare",
                "postal_address": "Anything\nStreet\nCity",
            },
        )

        ri = RecurringInvoice.objects.get()
        self.assertRedirects(response, ri.urls["detail"])

        factories.PostalAddressFactory.create(person=person)
        response = self.client.get(ri.urls["update"])
        self.assertContains(response, 'name="postal_address"')
        self.assertContains(response, 'data-field-value="')

        response = self.client.post(ri.urls["create_invoices"])
        self.assertRedirects(response, Invoice.urls["list"])
        self.assertEqual(messages(response), ["Created 1 invoice."])

        response = self.client.post(ri.urls["create_invoices"])
        self.assertRedirects(response, ri.urls["detail"])
        self.assertEqual(messages(response), ["Created 0 invoices."])

    def test_periods_keep_the_start_day(self):
        """Periods stay on the day of the month the recurring invoice starts
        on, also after a shorter month and however often invoices are
        created"""
        expected = [
            (dt.date(2026, 1, 30), dt.date(2026, 2, 28)),
            (dt.date(2026, 3, 1), dt.date(2026, 3, 29)),
            (dt.date(2026, 3, 30), dt.date(2026, 4, 29)),
            (dt.date(2026, 4, 30), dt.date(2026, 5, 29)),
        ]

        def periods(ri):
            return [
                (invoice.service_period_from, invoice.service_period_until)
                for invoice in ri.invoices.order_by("service_period_from")
            ]

        at_once, monthly = factories.RecurringInvoiceFactory.create_batch(
            2,
            starts_on=dt.date(2026, 1, 30),
            periodicity="monthly",
            create_invoice_on_day=0,
            subtotal=100,
            postal_address="Name\nStreet\nCity",
        )
        with travel("2026-05-15 12:00"):
            at_once.create_invoices()
        for day in ["2026-01-30", "2026-03-01", "2026-03-30", "2026-04-30"]:
            with travel(f"{day} 12:00"):
                monthly.create_invoices()

        self.assertEqual(periods(at_once), expected)
        self.assertEqual(periods(monthly), expected)

    def test_periods_fixed_once_invoiced(self):
        """The start date and the periodicity can't be changed once invoices
        have been created, the periods would get out of step with the
        invoiced ones"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2026, 1, 1),
            periodicity="monthly",
            subtotal=100,
            postal_address="Name\nStreet\nCity",
        )
        self.client.force_login(ri.owned_by)
        data = {
            "customer": ri.customer_id,
            "contact": ri.contact_id,
            "title": ri.title,
            "owned_by": ri.owned_by_id,
            "postal_address": ri.postal_address,
            "starts_on": "2026-01-15",
            "periodicity": "yearly",
            "create_invoice_on_day": -20,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }
        with travel("2026-01-01 12:00"):
            # Not invoiced yet
            response = self.client.post(ri.urls["update"], data)
            self.assertRedirects(response, ri.urls["detail"])
            ri.refresh_from_db()
            self.assertEqual(ri.periodicity, "yearly")
            self.assertEqual(ri.starts_on, dt.date(2026, 1, 15))

            ri.periodicity = "monthly"
            ri.starts_on = dt.date(2026, 1, 1)
            ri.save()
            ri.create_invoices()

            response = self.client.post(ri.urls["update"], data | {"title": "Changed"})
            self.assertRedirects(response, ri.urls["detail"])
            ri.refresh_from_db()
            self.assertEqual(ri.title, "Changed")
            self.assertEqual(ri.periodicity, "monthly")
            self.assertEqual(ri.starts_on, dt.date(2026, 1, 1))

    def test_periodicity_change_after_start(self):
        """The periodicity can't be changed once invoices have been created:
        the periods recur from the start date and a shorter next period
        would be invoiced in full"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2025, 1, 1),
            periodicity="monthly",
            subtotal=100,
            postal_address="Name\nStreet\nCity",
        )
        with travel("2025-03-15 12:00"):
            ri.create_invoices()
        self.client.force_login(ri.owned_by)
        data = {
            "customer": ri.customer_id,
            "contact": ri.contact_id,
            "title": ri.title,
            "owned_by": ri.owned_by_id,
            "postal_address": ri.postal_address,
            "starts_on": ri.starts_on.isoformat(),
            "ends_on": "",
            "periodicity": "yearly",
            "create_invoice_on_day": -20,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }
        with travel("2025-04-15 12:00"):
            response = self.client.post(ri.urls["update"], data)
            self.assertRedirects(response, ri.urls["detail"])
            ri.refresh_from_db()
            self.assertEqual(ri.periodicity, "monthly")

            response = self.client.patch(
                f"/api/recurring-invoices/{ri.pk}/",
                {"periodicity": "yearly"},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 422, response.content)
            self.assertEqual(
                response.json()["detail"][0]["loc"], ["body", "data", "periodicity"]
            )

    def test_reactivation_backlog(self):
        """Reactivating a recurring invoice which has ended warns about the
        invoices of the past periods it would create"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2025, 1, 1),
            ends_on=dt.date(2025, 3, 31),
            periodicity="monthly",
            subtotal=100,
            postal_address="Name\nStreet\nCity",
        )
        with travel("2025-04-01 12:00"):
            self.assertEqual(len(ri.create_invoices()), 3)
        self.client.force_login(ri.owned_by)

        data = {
            "customer": ri.customer_id,
            "contact": ri.contact_id,
            "title": ri.title,
            "owned_by": ri.owned_by_id,
            "postal_address": ri.postal_address,
            "starts_on": ri.starts_on.isoformat(),
            "ends_on": "",
            "periodicity": "monthly",
            "create_invoice_on_day": -20,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }
        with travel("2025-07-15 12:00"):
            response = self.client.post(ri.urls["update"], data)
            self.assertContains(response, "recurring-invoice-backlog")
            self.assertContains(response, "5 invoices for the periods since")

            # Extending it to the current period is fine
            response = self.client.post(
                ri.urls["update"], data | {"ends_on": "2025-04-30"}
            )
            self.assertRedirects(response, ri.urls["detail"])

    @travel("2026-06-20 12:00")
    def test_reactivating_for_a_single_past_period(self):
        """A single period which started long ago is no backlog, but its
        invoice would be overdue when it's sent automatically"""
        r = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2024, 7, 1),
            ends_on=dt.date(2025, 6, 30),
            next_period_starts_on=dt.date(2025, 7, 1),
            periodicity="yearly",
            subtotal=100,
            new_invoices="prepare",
            create_invoice_on_day=0,
            postal_address="Name\nStreet\nCity",
        )
        r.contact.emailaddresses.create(email="anna@example.com")
        self.client.force_login(r.owned_by)

        def patch(**data):
            return self.client.patch(
                f"/api/recurring-invoices/{r.pk}/?dry_run=true",
                {"ends_on": None} | data,
                content_type="application/json",
            )

        self.assertEqual(patch().status_code, 200)
        response = patch(new_invoices="send")
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]],
            ["recurring-invoice-overdue"],
        )

    def test_new_recurring_invoice_backlog(self):
        """New recurring invoices starting in the past warn about the invoices
        of the past periods they create at once"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)
        url = f"/recurring-invoices/create/?contact={person.pk}"
        data = {
            "customer": person.organization_id,
            "contact": person.id,
            "title": "recur",
            "owned_by": person.primary_contact_id,
            "postal_address": "Name\nStreet\nCity",
            "starts_on": "2025-01-01",
            "periodicity": "monthly",
            "create_invoice_on_day": -20,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }
        with travel("2025-07-15 12:00"):
            response = self.client.post(url, data)
            self.assertContains(response, "recurring-invoice-backlog")
            self.assertContains(response, "8 invoices for the periods since")
            self.assertNotContains(response, "overdue")
            # Sent ones of past periods are overdue at once
            response = self.client.post(url, data | {"new_invoices": "mark_as_sent"})
            self.assertContains(response, "recurring-invoice-backlog")
            self.assertContains(response, "overdue at once")

            # One invoice for the current period is fine
            response = self.client.post(url, data | {"starts_on": "2025-07-01"})
            self.assertEqual(response.status_code, 302)

    def test_discount_larger_than_subtotal(self):
        """Recurring invoices don't create invoices with negative totals"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)
        response = self.client.post(
            f"/recurring-invoices/create/?contact={person.pk}",
            {
                "customer": person.organization_id,
                "contact": person.id,
                "title": "recur",
                "owned_by": person.primary_contact_id,
                "postal_address": "Name\nStreet\nCity",
                "starts_on": dt.date.today().isoformat(),
                "periodicity": "yearly",
                "create_invoice_on_day": -20,
                "subtotal": 100,
                "discount": 500,
                "liable_to_vat": "1",
                "third_party_costs": 0,
                "new_invoices": "prepare",
            },
        )
        self.assertContains(response, "The discount is larger than the subtotal.")

    def test_create_invoice_on_day_backlog(self):
        """Creating invoices earlier warns about the invoices it creates at
        once"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2025, 1, 1),
            periodicity="monthly",
            subtotal=100,
            postal_address="Name\nStreet\nCity",
        )
        with travel("2025-04-01 12:00"):
            self.assertEqual(len(ri.create_invoices()), 4)
        self.client.force_login(ri.owned_by)

        data = {
            "customer": ri.customer_id,
            "contact": ri.contact_id,
            "title": ri.title,
            "owned_by": ri.owned_by_id,
            "postal_address": ri.postal_address,
            "starts_on": ri.starts_on.isoformat(),
            "ends_on": "",
            "periodicity": "monthly",
            "create_invoice_on_day": -100,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }
        with travel("2025-04-01 12:00"):
            response = self.client.post(ri.urls["update"], data)
            self.assertContains(response, "recurring-invoice-backlog")
            self.assertContains(response, "3 invoices for the periods since")

            # Creating them later is fine
            response = self.client.post(
                ri.urls["update"], data | {"create_invoice_on_day": 0}
            )
            self.assertRedirects(response, ri.urls["detail"])

    def test_sent_invoices_overdue_at_once(self):
        """Invoices are due 15 days after their period starts: sending or
        marking them as sent on day 15 or later warns that they're overdue
        at once"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2025, 1, 1),
            periodicity="monthly",
            subtotal=100,
            postal_address="Name\nStreet\nCity",
        )
        self.client.force_login(ri.owned_by)

        data = {
            "customer": ri.customer_id,
            "contact": ri.contact_id,
            "title": ri.title,
            "owned_by": ri.owned_by_id,
            "postal_address": ri.postal_address,
            "starts_on": ri.starts_on.isoformat(),
            "ends_on": "",
            "periodicity": "monthly",
            "create_invoice_on_day": 15,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "mark_as_sent",
        }
        with travel("2024-12-01 12:00"):
            response = self.client.post(ri.urls["update"], data)
            self.assertContains(response, "recurring-invoice-overdue")

            # Created in preparation or earlier is fine
            response = self.client.post(
                ri.urls["update"], data | {"new_invoices": "prepare"}
            )
            self.assertRedirects(response, ri.urls["detail"])
            response = self.client.post(
                ri.urls["update"], data | {"create_invoice_on_day": 14}
            )
            self.assertRedirects(response, ri.urls["detail"])

            # Unchanged, saving it again doesn't warn
            response = self.client.post(
                ri.urls["update"],
                data
                | {
                    "new_invoices": "send",
                    "send_to": "hans@example.com",
                    WarningsForm.ignore_warnings_id: "recurring-invoice-overdue",
                },
            )
            self.assertRedirects(response, ri.urls["detail"])
            response = self.client.post(
                ri.urls["update"],
                data
                | {
                    "new_invoices": "send",
                    "send_to": "hans@example.com",
                    "title": "Hosting",
                },
            )
            self.assertRedirects(response, ri.urls["detail"])

            # The API too
            response = self.client.patch(
                f"/api/recurring-invoices/{ri.pk}/",
                {"create_invoice_on_day": 20},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 422)
            self.assertEqual(
                [error.get("code") for error in response.json()["detail"]],
                ["recurring-invoice-overdue"],
            )

            # Sent invoices created more than three months before their
            # period are dated more than three months ahead
            response = self.client.post(
                ri.urls["update"], data | {"create_invoice_on_day": -91}
            )
            self.assertContains(response, 'value="invoiced-in-future"')
            response = self.client.post(
                ri.urls["update"],
                data | {"create_invoice_on_day": -91, "new_invoices": "prepare"},
            )
            self.assertRedirects(response, ri.urls["detail"])

    def test_site_of_new_customer(self):
        """Sites are validated against the customer posted, not the one the
        recurring invoice had before"""
        old_site = factories.SiteFactory.create()
        new_site = factories.SiteFactory.create()
        ri = factories.RecurringInvoiceFactory.create(
            customer=old_site.customer,
            site=old_site,
            subtotal=100,
            postal_address="Name\nStreet\nCity",
        )
        self.client.force_login(ri.owned_by)
        data = {
            "customer": new_site.customer_id,
            "contact": factories.PersonFactory.create(
                organization=new_site.customer
            ).pk,
            "title": ri.title,
            "owned_by": ri.owned_by_id,
            "postal_address": ri.postal_address,
            "starts_on": ri.starts_on.isoformat(),
            "periodicity": ri.periodicity,
            "create_invoice_on_day": -20,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }
        response = self.client.post(ri.urls["update"], data | {"site": old_site.pk})
        self.assertContains(response, "The site belongs to a different organization.")

        response = self.client.post(
            ri.urls["update"],
            data | {"site": new_site.pk, "postal_address": "Other\nStreet\nCity"},
        )
        self.assertRedirects(response, ri.urls["detail"])
        ri.refresh_from_db()
        self.assertEqual((ri.customer, ri.site), (new_site.customer, new_site))

        # Sites moved to another organization later don't block changes, e.g.
        # ending the recurring invoice
        new_site.customer = old_site.customer
        new_site.save()
        response = self.client.post(
            ri.urls["update"],
            data | {"site": new_site.pk, "ends_on": dt.date.today().isoformat()},
        )
        self.assertRedirects(response, ri.urls["detail"])

    @travel("2026-12-15 08:00")
    def test_invoices_created_in_advance(self):
        """Ending a recurring invoice or changing its amounts warns about the
        invoices which have been created for later periods already"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2026, 1, 1),
            periodicity="monthly",
            create_invoice_on_day=-20,
            subtotal=100,
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        ri.create_invoices()
        january = ri.invoices.get(service_period_from=dt.date(2027, 1, 1))
        self.client.force_login(ri.owned_by)
        data = {
            "customer": ri.customer_id,
            "contact": ri.contact_id,
            "title": ri.title,
            "owned_by": ri.owned_by_id,
            "postal_address": ri.postal_address,
            "starts_on": ri.starts_on.isoformat(),
            "periodicity": ri.periodicity,
            "create_invoice_on_day": -20,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }

        response = self.client.post(ri.urls["update"], data | {"ends_on": "2026-12-31"})
        self.assertContains(response, "recurring-invoice-created-already")
        self.assertContains(response, str(january))
        response = self.client.post(ri.urls["update"], data | {"subtotal": 120})
        self.assertContains(response, "recurring-invoice-created-already")
        response = self.client.post(ri.urls["update"], data | {"liable_to_vat": ""})
        self.assertContains(response, "recurring-invoice-created-already")

        # Also when an end date after them is set at the same time
        response = self.client.post(
            ri.urls["update"], data | {"subtotal": 120, "ends_on": "2027-01-31"}
        )
        self.assertContains(response, "recurring-invoice-created-already")

        # Not for periods which haven't been invoiced yet
        response = self.client.post(ri.urls["update"], data | {"ends_on": "2027-01-31"})
        self.assertRedirects(response, ri.urls["detail"])
        # Nor for the period which has started on the end date: the end date
        # cancels the auto-renewal, the last period is invoiced in full
        response = self.client.post(ri.urls["update"], data | {"ends_on": "2027-01-15"})
        self.assertRedirects(response, ri.urls["detail"])
        # Nor for cancelled invoices
        january.status = Invoice.CANCELED
        january.payment_notice = "Ended"
        january.closed_on = dt.date.today()
        january.save()
        response = self.client.post(ri.urls["update"], data | {"ends_on": "2026-12-31"})
        self.assertRedirects(response, ri.urls["detail"])

    @travel("2026-12-15 08:00")
    def test_changing_the_owner(self):
        """Changing the owner offers changing the owner of the invoices in
        preparation too, else warns that they keep theirs"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2026, 11, 1),
            periodicity="monthly",
            subtotal=100,
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        old_owner = ri.owned_by
        ri.create_invoices()
        sent, preparing, *_rest = ri.invoices.order_by("service_period_from")
        sent.status = Invoice.SENT
        sent.save()
        new_owner = factories.UserFactory.create()
        self.client.force_login(old_owner)
        data = {
            "customer": ri.customer_id,
            "contact": ri.contact_id,
            "title": ri.title,
            "owned_by": new_owner.pk,
            "postal_address": ri.postal_address,
            "starts_on": ri.starts_on.isoformat(),
            "periodicity": ri.periodicity,
            "create_invoice_on_day": ri.create_invoice_on_day,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }
        response = self.client.get(ri.urls["update"])
        self.assertContains(response, 'name="change_invoices_owner"')
        self.assertContains(response, str(preparing))

        # A question to answer, not a warning
        response = self.client.post(ri.urls["update"], data)
        self.assertContains(
            response,
            "Please decide whether the invoices in preparation should change"
            " their owner too.",
        )
        self.assertNotContains(response, "recurring-invoice-owner")

        response = self.client.post(
            ri.urls["update"], data | {"change_invoices_owner": "0"}
        )
        self.assertRedirects(response, ri.urls["detail"])
        preparing.refresh_from_db()
        self.assertEqual(preparing.owned_by, old_owner)

        ri.refresh_from_db()
        ri.owned_by = old_owner
        ri.save()
        response = self.client.post(
            ri.urls["update"], data | {"change_invoices_owner": "1"}
        )
        self.assertRedirects(response, ri.urls["detail"])
        preparing.refresh_from_db()
        sent.refresh_from_db()
        self.assertEqual((preparing.owned_by, sent.owned_by), (new_owner, old_owner))

        # Not asked when the owner stays
        response = self.client.post(ri.urls["update"], data)
        self.assertRedirects(response, ri.urls["detail"])

        # Nothing to ask without invoices in preparation
        ri.invoices.update(status=Invoice.SENT)
        response = self.client.get(ri.urls["update"])
        self.assertNotContains(response, 'name="change_invoices_owner"')

    @travel("2026-12-15 08:00")
    def test_changing_the_customer(self):
        """Changing the customer warns while the recipient or the postal
        address are still the previous customer's, and about invoices of
        later periods created for the previous customer already"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2026, 1, 1),
            periodicity="monthly",
            create_invoice_on_day=-20,
            subtotal=100,
            postal_address="Alte AG\nMusterweg 1\n8000 Zürich",
            send_to="kreditoren@alt.example.com",
        )
        ri.create_invoices()
        other = factories.OrganizationFactory.create(name="Neue AG")
        self.client.force_login(ri.owned_by)
        data = {
            "customer": other.pk,
            "title": ri.title,
            "owned_by": ri.owned_by_id,
            "postal_address": ri.postal_address,
            "send_to": ri.send_to,
            "starts_on": ri.starts_on.isoformat(),
            "periodicity": ri.periodicity,
            "create_invoice_on_day": -20,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "prepare",
        }
        response = self.client.post(ri.urls["update"], data)
        self.assertContains(response, "recurring-invoice-customer-changed")
        self.assertContains(response, "kreditoren@alt.example.com")
        self.assertContains(response, "recurring-invoice-created-already")

        response = self.client.post(
            ri.urls["update"],
            data
            | {
                "postal_address": "Neue AG\nMusterweg 2\n8000 Zürich",
                "send_to": "kreditoren@neu.example.com",
                WarningsForm.ignore_warnings_id: (
                    "recurring-invoice-created-already no-contact"
                ),
            },
        )
        self.assertRedirects(response, ri.urls["detail"])

    def test_total_after_change_of_tax_rate(self):
        """The stored total follows the current tax rate, except of recurring
        invoices which ended before"""
        with travel("2023-12-01 08:00"):
            running, ended = [
                factories.RecurringInvoiceFactory.create(
                    subtotal=1000, starts_on=dt.date(2023, 6, 1), ends_on=ends_on
                )
                for ends_on in [None, dt.date(2023, 12, 31)]
            ]
            self.assertEqual(running.total, Decimal("1077.00"))
        with travel("2024-01-02 08:00"):
            create_recurring_invoices_and_notify()
            running.refresh_from_db()
            ended.refresh_from_db()
            self.assertEqual(running.total, Decimal("1081.00"))
            self.assertEqual(ended.total, Decimal("1077.00"))

    def test_create_and_notify_failing_mail(self):
        """A failing mail doesn't keep the other owners from hearing about
        their invoices, the task fails afterwards"""
        failed = factories.RecurringInvoiceFactory.create()
        sent = factories.RecurringInvoiceFactory.create()
        send = EmailMessage.send

        def fail_for_failed(message, *args, **kwargs):
            if message.to == [failed.owned_by.email]:
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            mock.patch.object(EmailMessage, "send", fail_for_failed),
            self.assertRaises(OSError),
        ):
            create_recurring_invoices_and_notify()
        self.assertEqual([m.to for m in mail.outbox], [[sent.owned_by.email]])

    def test_create_and_notify_failing_recurring_invoice(self):
        """A recurring invoice failing to create its invoices doesn't keep
        the others from being created and their owners from hearing about
        them, the task fails afterwards"""
        failed = factories.RecurringInvoiceFactory.create()
        created = factories.RecurringInvoiceFactory.create()
        create = RecurringInvoice.create_single_invoice

        def fail_for_failed(self, **kwargs):
            if self.pk == failed.pk:
                raise ValueError("Broken")
            return create(self, **kwargs)

        with (
            mock.patch.object(
                RecurringInvoice, "create_single_invoice", fail_for_failed
            ),
            self.assertRaises(ValueError),
        ):
            create_recurring_invoices_and_notify()
        self.assertEqual((failed.invoices.count(), created.invoices.count()), (0, 1))
        self.assertEqual([m.to for m in mail.outbox], [[created.owned_by.email]])

    def test_create_and_notify_failing_later_period(self):
        """Owners hear about the invoices of the periods created before a
        later period failed"""
        recurring = factories.RecurringInvoiceFactory.create(
            periodicity="monthly", starts_on=in_days(-70)
        )
        create, calls = RecurringInvoice.create_single_invoice, []

        def fail_second(self, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise ValueError("Broken")
            return create(self, **kwargs)

        with (
            mock.patch.object(RecurringInvoice, "create_single_invoice", fail_second),
            self.assertRaises(ValueError),
        ):
            create_recurring_invoices_and_notify()
        first = recurring.invoices.get()
        [message] = mail.outbox
        self.assertIn(first.get_absolute_url(), message.body)

    @override_settings(RECURRING_INVOICES_CC=["hosting@example.com"])
    def test_create_and_notify(self):
        """The recurring invoices task notifies owners, replies reach the
        owner and the addresses in Cc"""
        r = factories.RecurringInvoiceFactory.create()

        create_recurring_invoices_and_notify()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, "recurring invoices")
        self.assertEqual(mail.outbox[0].cc, ["hosting@example.com"])
        self.assertEqual(
            mail.outbox[0].reply_to, [r.owned_by.email, "hosting@example.com"]
        )
        invoice = r.invoices.get()
        self.assertIn(invoice.get_absolute_url(), mail.outbox[0].body)
        self.assertIn(invoice.get_absolute_url(), html_mail(mail.outbox[0]))

        create_recurring_invoices_and_notify()
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_create_and_notify_owner_who_left(self):
        """Invoices of owners who left are announced to the people with
        bookkeeping"""
        factories.RecurringInvoiceFactory.create(
            owned_by=factories.UserFactory.create(is_active=False)
        )
        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        factories.UserFactory.create()
        create_recurring_invoices_and_notify()
        self.assertEqual([m.to for m in mail.outbox], [[bookkeeping.email]])

    @override_settings(
        FEATURES={FEATURES.BOOKKEEPING: F.USER},
        RECURRING_INVOICES_CC=["hosting@example.com"],
    )
    def test_create_and_notify_owner_who_left_without_bookkeeping(self):
        """Without people with bookkeeping, invoices of owners who left are
        announced to the admins, who are told why; admins receiving only
        their own invoices aren't"""
        factories.RecurringInvoiceFactory.create(
            owned_by=factories.UserFactory.create(is_active=False)
        )
        admin = factories.UserFactory.create(is_admin=True)
        factories.UserFactory.create(is_admin=True, is_active=False)
        factories.UserFactory.create()
        create_recurring_invoices_and_notify()
        self.assertEqual([m.to for m in mail.outbox], [[admin.email]])
        self.assertEqual(mail.outbox[0].cc, ["hosting@example.com"])
        self.assertIn("nobody has the feature bookkeeping", mail.outbox[0].body)

        factories.RecurringInvoiceFactory.create(owned_by=admin)
        create_recurring_invoices_and_notify()
        self.assertEqual([m.to for m in mail.outbox[1:]], [[admin.email]])
        self.assertNotIn("bookkeeping", mail.outbox[1].body)

    def test_list(self):
        """Filter form smoke test"""
        factories.RecurringInvoiceFactory.create()

        user = factories.UserFactory.create()
        self.client.force_login(user)

        code = check_code(self, "/recurring-invoices/")
        code("")
        code("q=test")
        code("s=all")
        code("s=closed")
        code(f"org={factories.OrganizationFactory.create().pk}")
        code(f"owned_by={user.id}")
        code("owned_by=-1")  # mine
        code("owned_by=0")  # only inactive
        code("new_invoices=send")

    def test_list_new_invoices(self):
        """The list filters by how new invoices are created and sent"""
        prepare = factories.RecurringInvoiceFactory.create(title="Prepare")
        send = factories.RecurringInvoiceFactory.create(
            title="Send", new_invoices=RecurringInvoice.SEND
        )
        self.client.force_login(prepare.owned_by)

        response = self.client.get("/recurring-invoices/?new_invoices=send")
        self.assertEqual(list(response.context["object_list"]), [send])
        response = self.client.get("/recurring-invoices/?new_invoices=prepare")
        self.assertEqual(list(response.context["object_list"]), [prepare])

    def test_pretty_status(self):
        """Recurring invoice status badge"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )

        ri = RecurringInvoice.objects.create(
            customer=person.organization,
            contact=person,
            title="Recurring invoice",
            owned_by=person.primary_contact,
            starts_on=dt.date(2018, 1, 1),
            ends_on=dt.date(2050, 12, 31),
            periodicity="monthly",
            subtotal=200,
        )
        self.assertEqual(
            ri.pretty_status,
            "monthly from 01.01.2018, auto-renewal cancelled on 31.12.2050",
        )
        self.assertEqual(
            ri.pretty_next_period,
            "Next period starts on 01.01.2018, invoice will be created on 12.12.2017",
        )

        ri = RecurringInvoice.objects.create(
            customer=person.organization,
            contact=person,
            title="Recurring invoice",
            owned_by=person.primary_contact,
            starts_on=dt.date(2018, 1, 1),
            ends_on=None,
            periodicity="monthly",
            subtotal=200,
        )
        self.assertEqual(ri.pretty_status, "monthly from 01.01.2018")
        self.assertEqual(
            ri.pretty_next_period,
            "Next period starts on 01.01.2018, invoice will be created on 12.12.2017",
        )

        ri = RecurringInvoice.objects.create(
            customer=person.organization,
            contact=person,
            title="Recurring invoice",
            owned_by=person.primary_contact,
            starts_on=dt.date(2018, 1, 1),
            ends_on=dt.date(2018, 1, 31),
            next_period_starts_on=dt.date(2018, 2, 1),
            periodicity="monthly",
            subtotal=200,
        )
        self.assertEqual(
            ri.pretty_status,
            "monthly from 01.01.2018, auto-renewal cancelled on 31.01.2018",
        )
        self.assertEqual(ri.pretty_next_period, "")

    def test_pre_form(self):
        """Pre-form branch coverage"""
        self.client.force_login(factories.UserFactory.create())

        # pre_form does not have these fields
        response = self.client.get(RecurringInvoice.urls["create"])
        self.assertContains(response, 'method="GET"')
        self.assertNotContains(response, 'id="id_title"')
        self.assertNotContains(response, 'id="id_description"')

        # Nonexistant entries
        response = self.client.get(RecurringInvoice.urls["create"] + "?contact=0")
        self.assertContains(response, 'method="GET"')
        self.assertNotContains(response, 'id="id_title"')
        self.assertNotContains(response, 'id="id_description"')

        response = self.client.get(RecurringInvoice.urls["create"] + "?customer=0")
        self.assertContains(response, 'method="GET"')
        self.assertNotContains(response, 'id="id_title"')
        self.assertNotContains(response, 'id="id_description"')

        # Existing
        organization = factories.OrganizationFactory.create()
        response = self.client.get(
            RecurringInvoice.urls["create"] + f"?customer={organization.pk}"
        )
        self.assertContains(response, 'method="POST"')

        person = factories.PersonFactory.create()
        response = self.client.get(
            RecurringInvoice.urls["create"] + f"?contact={person.pk}"
        )
        self.assertContains(response, 'method="POST"')

    def test_copy(self):
        """Copying recurring invoices"""
        invoice = factories.RecurringInvoiceFactory.create()
        self.client.force_login(invoice.owned_by)

        response = self.client.get(invoice.urls["create"] + "?copy=" + str(invoice.pk))
        self.assertContains(response, f'value="{invoice.title}"')
        # print(response, response.content.decode("utf-8"))

        response = self.client.get(invoice.urls["create"] + "?copy=blub")
        self.assertEqual(response.status_code, 200)  # No crash

    def test_copy_owner_and_site(self):
        """Copies keep the owner, except for one who left, the site and
        whether projects are created"""
        user = factories.UserFactory.create()
        site = factories.SiteFactory.create()
        invoice = factories.RecurringInvoiceFactory.create(
            site=site, customer=site.customer, contact=None, create_project=True
        )
        self.client.force_login(user)
        url = f"{invoice.urls['create']}?copy={invoice.pk}"

        form = self.client.get(url).context["form"]
        self.assertEqual(form["owned_by"].value(), invoice.owned_by_id)
        self.assertEqual(form["site"].value(), site.pk)
        self.assertIn(site, form.fields["site"].queryset)
        self.assertTrue(form["create_project"].value())

        invoice.owned_by.is_active = False
        invoice.owned_by.save()
        site.is_archived = True
        site.save()
        form = self.client.get(url).context["form"]
        self.assertEqual(form["owned_by"].value(), user.pk)
        self.assertNotIn(site, form.fields["site"].queryset)

    def test_copy_mail(self):
        """Copies are sent like the original; the proposed mail is proposed
        again (another owner signs it), a changed one is kept"""
        invoice = factories.RecurringInvoiceFactory.create(
            customer=factories.OrganizationFactory.create(email="info@example.com"),
            contact=None,
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        user = factories.UserFactory.create()
        self.client.force_login(user)
        _to, subject, body = recurring_mail_proposal(
            {
                "customer": invoice.customer,
                "title": invoice.title,
                "owned_by": invoice.owned_by,
            },
            user=user,
        )
        RecurringInvoice.objects.update(
            new_invoices=RecurringInvoice.SEND,
            send_to="info@example.com",
            mail_subject=subject,
            mail_body=body.replace("\n", "\r\n"),
        )
        url = f"{invoice.urls['create']}?copy={invoice.pk}"

        form = self.client.get(url).context["form"]
        self.assertEqual(form["new_invoices"].value(), RecurringInvoice.SEND)
        self.assertFalse(form["mail_subject"].value())
        self.assertFalse(form["mail_body"].value())

        RecurringInvoice.objects.update(
            send_to="copy@example.com",
            mail_body=f"Hello\n\n{invoice.owned_by.get_full_name()}",
        )
        page = self.client.get(url)
        self.assertEqual(page.context["form"]["send_to"].value(), "copy@example.com")
        data = loaded_form_data(page, starts_on=in_days(0).isoformat())
        response = self.client.post(url, data | {"owned_by": user.pk})
        self.assertContains(response, "recurring-invoice-mail-outdated")
        data[WarningsForm.ignore_warnings_id] = "no-contact"
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        copy = RecurringInvoice.objects.latest("pk")
        self.assertEqual(copy.send_to, "copy@example.com")
        self.assertIn(invoice.owned_by.get_full_name(), copy.mail_body)

    def test_copy_for_another_customer(self):
        """Copies for another customer warn like changing the customer: the
        invoices would be sent to the previous one"""
        old = factories.OrganizationFactory.create(email="info@alt.example")
        contact = factories.PersonFactory.create(organization=old)
        # Not the first suggestion, which would be proposed again
        contact.emailaddresses.create(email="contact@alt.example", type="Work")
        contact.emailaddresses.create(email="billing@alt.example", type="Work")
        new = factories.OrganizationFactory.create(email="info@neu.example")
        new_contact = factories.PersonFactory.create(organization=new)
        invoice = factories.RecurringInvoiceFactory.create(
            customer=old,
            contact=contact,
            title="Hosting alt.example",
            postal_address="Alt AG\nMusterweg 1\n8000 Zürich",
            new_invoices=RecurringInvoice.SEND,
            send_to="billing@alt.example",
            mail_subject="Hosting alt.example",
            mail_body="Dear Alt\n\nThe invoice.",
        )
        self.client.force_login(invoice.owned_by)
        url = f"{invoice.urls['create']}?copy={invoice.pk}"
        page = self.client.get(url)
        data = loaded_form_data(page, starts_on=in_days(0).isoformat())

        # Unchanged copies don't warn
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)

        data |= {
            "customer": new.pk,
            "contact": new_contact.pk,
            "title": "Hosting neu.example",
        }
        response = self.client.post(url, data)
        self.assertContains(
            response,
            "previous values: Hosting alt.example, Dear Alt, billing@alt.example.",
        )
        self.assertContains(
            response, "billing@alt.example; Alt AG, Musterweg 1, 8000 Zürich"
        )

        # Everything adapted
        response = self.client.post(
            url,
            data
            | {
                "postal_address": "Neu AG\nNeuweg 1\n8000 Zürich",
                "send_to": "info@neu.example",
                "mail_subject": "Hosting neu.example",
                "mail_body": "Dear Neu\n\nThe invoice.",
            },
        )
        self.assertEqual(response.status_code, 302)

    def test_renewal_candidates(self):
        """Renewal candidates depends on start date and the day of period when
        the invoice is created"""
        r1 = factories.RecurringInvoiceFactory.create(
            starts_on=in_days(10),
            periodicity="monthly",
        )
        r2 = factories.RecurringInvoiceFactory.create(
            starts_on=in_days(30),
            periodicity="monthly",
        )

        self.assertEqual(set(RecurringInvoice.objects.renewal_candidates()), {r1})

        r3 = factories.RecurringInvoiceFactory.create(
            starts_on=in_days(-250),
            periodicity="yearly",
            create_invoice_on_day=300,
        )
        r4 = factories.RecurringInvoiceFactory.create(
            starts_on=in_days(-350),
            periodicity="yearly",
            create_invoice_on_day=300,
        )

        self.assertEqual(set(RecurringInvoice.objects.renewal_candidates()), {r1, r4})

        _ = r2, r3

    def test_positive_create_invoice_on_day(self):
        """Invoice creation can be moved within the period"""
        r1 = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date.today(),
            periodicity="monthly",
        )
        r2 = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date.today(),
            periodicity="monthly",
            # Wait with invoice creation until 10 days into the period:
            create_invoice_on_day=10,
        )

        self.assertEqual(len(r1.create_invoices()), 1)
        self.assertEqual(len(r2.create_invoices()), 0)

    def test_create_project(self):
        """Recurring invoices may optionally create projects"""
        r = factories.RecurringInvoiceFactory.create(create_project=True)

        invoices = r.create_invoices()
        self.assertIsNotNone(invoices[0].project)
        self.assertEqual(invoices[0].type, invoices[0].DOWN_PAYMENT)
        # Work of the next period belongs to the next period's project
        self.assertIsNotNone(invoices[0].service_period_until)
        self.assertEqual(
            invoices[0].project.logging_until, invoices[0].service_period_until
        )

    def test_mark_as_sent(self):
        """Recurring invoices may optionally create sent invoices; invoice
        dates in the frozen period move to the day after the freeze date, also
        for invoices in preparation"""
        r = factories.RecurringInvoiceFactory.create(
            starts_on=in_days(-70),
            periodicity="monthly",
            create_invoice_on_day=0,
            subtotal=100,
            postal_address="Name\nStreet\nCity",
        )
        self.assertEqual(r.new_invoices, RecurringInvoice.PREPARE)
        FreezeDate.objects.create(up_to=in_days(-50))
        [invoice, *_rest] = r.create_invoices()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)
        self.assertEqual(invoice.invoiced_on, in_days(-49))
        self.assertEqual(invoice.service_period_from, in_days(-70))
        Invoice.objects.all().delete()

        r.new_invoices = RecurringInvoice.MARK_AS_SENT
        r.next_period_starts_on = None
        r.save()
        invoices = r.create_invoices()
        self.assertEqual(
            [invoice.status for invoice in invoices],
            [Invoice.SENT, Invoice.SENT, Invoice.SENT],
        )
        self.assertEqual(invoices[0].invoiced_on, in_days(-49))
        self.assertEqual(invoices[0].due_on, in_days(-49 + 15))
        self.assertEqual(invoices[0].service_period_from, in_days(-70))

    @mock.patch.object(
        settings.WORKBENCH, "BOOKKEEPING_EMAIL", "bookkeeping@example.com"
    )
    def test_send_automatically(self):
        """Recurring invoices may send their invoices to the first suggested
        address; frozen invoice dates move to the day after the freeze date"""
        r = factories.RecurringInvoiceFactory.create(
            starts_on=in_days(-70),
            periodicity="monthly",
            create_invoice_on_day=0,
            subtotal=100,
            postal_address="Name\nStreet\nCity",
            new_invoices="send",
        )
        FreezeDate.objects.create(up_to=in_days(-50))

        # Without an address nothing is sent
        invoices = r.create_invoices()
        self.assertEqual(
            {invoice.status for invoice in invoices}, {Invoice.IN_PREPARATION}
        )
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(
            [invoice.sending for invoice in invoices],
            ["Not sent: No email address."] * 3,
        )

        Invoice.objects.all().delete()
        r.contact.emailaddresses.create(email="contact@example.com")
        r.next_period_starts_on = None
        r.save()
        invoices = r.create_invoices()
        self.assertEqual({invoice.status for invoice in invoices}, {Invoice.SENT})
        self.assertEqual(invoices[1].sending, "Sent to contact@example.com")
        self.assertEqual(len(mail.outbox), 3)
        invoices[0].refresh_from_db()
        self.assertEqual(invoices[0].invoiced_on, in_days(-49))
        self.assertEqual(invoices[0].due_on, in_days(-49 + 15))
        self.assertEqual(invoices[0].service_period_from, in_days(-70))
        message = mail.outbox[1]
        self.assertEqual(message.to, ["contact@example.com"])
        self.assertEqual(message.cc, [r.owned_by.email])
        self.assertEqual(
            message.reply_to, [r.owned_by.email, "bookkeeping@example.com"]
        )
        self.assertIn(invoices[1].code, message.subject)
        self.assertIn(local_date_format(invoices[1].due_on), message.body)
        self.assertEqual(len(message.attachments), 1)

    def test_send_automatically_configured(self):
        """The recipient, subject and text are configured on the recurring
        invoice; the placeholders are replaced for each invoice"""
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100,
            postal_address="Name\nStreet\nCity",
            new_invoices="send",
            send_to="other@example.com",
            mail_subject="Rechnung {code}",
            mail_body="{total} für {service_period}, bis {due_on}.",
        )
        r.contact.emailaddresses.create(email="contact@example.com")
        [invoice] = r.create_invoices()
        self.assertEqual(invoice.status, Invoice.SENT)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["other@example.com"])
        self.assertEqual(message.subject, f"Rechnung {invoice.code}")
        self.assertEqual(
            message.body,
            f"{currency(invoice.total)} für {invoice.service_period},"
            f" bis {local_date_format(invoice.due_on)}.",
        )

    def test_send_automatically_detail(self):
        """The detail page shows the mail which is sent automatically, the
        proposal if nothing is configured"""
        self.client.force_login(factories.UserFactory.create())
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100, postal_address="Name\nStreet\nCity", new_invoices="send"
        )
        response = self.client.get(r.get_absolute_url())
        self.assertContains(response, "No email address.")

        r.contact.emailaddresses.create(email="contact@example.com")
        response = self.client.get(r.get_absolute_url())
        self.assertContains(response, "contact@example.com")
        self.assertContains(response, "{due_on}")

        r.mail_subject = "Rechnung {code}"
        r.mail_body = "Zahlbar bis {due_on}.\nGruss"
        r.save()
        response = self.client.get(r.get_absolute_url())
        self.assertContains(response, "Rechnung {code}")
        self.assertContains(response, "Zahlbar bis {due_on}.<br>Gruss")

    def test_mail_follows_owner_and_contact(self):
        """The proposed mail isn't signed by the previous owner nor sent to
        the previous contact after handing the recurring invoice over, a
        changed one warns"""
        old = factories.UserFactory.create(_full_name="Erika Alt")
        new = factories.UserFactory.create(_full_name="Nora Neu")
        self.client.force_login(old)

        def create(**kwargs):
            r = factories.RecurringInvoiceFactory.create(
                owned_by=old,
                subtotal=100,
                title="Hosting alt",
                postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
                starts_on=in_days(100),
                **kwargs,
            )
            r.contact.emailaddresses.create(email="alice@example.com")
            other = factories.PersonFactory.create(organization=r.customer)
            other.emailaddresses.create(email="bob@example.com")
            return r, {
                "owned_by": new.get_short_name(),
                "contact": other.pk,
                "title": "Hosting neu",
            }

        def patch(r, data, params=""):
            return self.client.patch(
                f"/api/recurring-invoices/{r.pk}/{params}",
                data,
                content_type="application/json",
            )

        # Nobody configured a mail, none is stored
        r, changes = create()
        for data in [{"subtotal": "200"}, changes]:
            self.assertEqual(patch(r, data).status_code, 200)
            r.refresh_from_db()
            self.assertEqual((r.send_to, r.mail_subject, r.mail_body), ("", "", ""))

        # The proposal is stored for sending
        r, changes = create()
        self.assertEqual(patch(r, {"new_invoices": "send"}).status_code, 200)
        r.refresh_from_db()
        self.assertEqual(r.send_to, "alice@example.com")
        self.assertIn("Erika Alt", r.mail_body)
        self.assertEqual(patch(r, changes).status_code, 200)
        r.refresh_from_db()
        self.assertEqual(r.send_to, "bob@example.com")
        self.assertIn("Nora Neu", r.mail_body)
        self.assertIn("Hosting neu", r.mail_body)
        self.assertNotIn("alt", r.mail_body.lower().replace("gestaltung", ""))

        # Changed texts stay
        r, changes = create()
        response = patch(
            r, {"new_invoices": "send", "mail_body": "Hallo\n\nErika Alt, {total}"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        response = patch(r, changes)
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]],
            ["recurring-invoice-mail-outdated"],
        )
        self.assertIn("Erika Alt", response.json()["detail"][0]["msg"])
        response = patch(r, changes, "?ignore_warnings=recurring-invoice-mail-outdated")
        self.assertEqual(response.status_code, 200, response.content)
        r.refresh_from_db()
        self.assertEqual(r.mail_body, "Hallo\n\nErika Alt, {total}")

        # Extended titles and equal greetings are no previous values
        r, changes = create()
        self.assertEqual(patch(r, {"new_invoices": "send"}).status_code, 200)
        response = patch(r, {"title": "Hosting alt und Wartung"})
        self.assertEqual(response.status_code, 200, response.content)
        response = patch(r, {"contact": changes["contact"]})
        self.assertEqual(response.status_code, 200, response.content)

        # A recipient given explicitly stays
        r, changes = create()
        response = patch(
            r, {"contact": changes["contact"], "send_to": "alice@example.com"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["send_to"], "alice@example.com")

        # A changed text greets the previous contact
        r, changes = create()
        type(r.contact).objects.filter(pk=r.contact_id).update(
            given_name="Alice", salutation="", address_on_first_name_terms=True
        )
        self.assertEqual(patch(r, {"new_invoices": "send"}).status_code, 200)
        r.refresh_from_db()
        self.assertIn("Hallo Alice", r.mail_body)
        self.assertEqual(
            patch(r, {"mail_body": f"{r.mail_body}\n\nPS"}).status_code, 200
        )
        response = patch(r, {"contact": changes["contact"]})
        self.assertEqual(response.status_code, 422, response.content)
        [error] = response.json()["detail"]
        self.assertEqual(error["code"], "recurring-invoice-mail-outdated")
        self.assertIn("Hallo Alice", error["msg"])

        # Adding something in the same step doesn't hide the old signature
        r, changes = create(new_invoices="send")
        r.refresh_from_db()
        self.assertEqual(patch(r, {"subtotal": "150"}).status_code, 200)
        r.refresh_from_db()
        response = patch(
            r,
            {
                "owned_by": changes["owned_by"],
                "mail_body": f"{r.mail_body}\n\nPS: Danke",
            },
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("Erika Alt", response.json()["detail"][0]["msg"])

        # Neither does the new owner's name elsewhere in the text, nor a
        # shorter new title
        for title, body, data, previous in [
            (
                "Hosting",
                "Guten Tag\n\nFragen beantwortet Nora Neu.\n\nErika Alt",
                {"owned_by": changes["owned_by"]},
                "Erika Alt",
            ),
            (
                "Hosting und Wartung",
                "Guten Tag\n\nHosting und Wartung\n\nErika",
                {"title": "Hosting"},
                "Hosting und Wartung",
            ),
        ]:
            r, _changes = create()
            self.assertEqual(
                patch(
                    r, {"title": title, "new_invoices": "send", "mail_body": body}
                ).status_code,
                200,
            )
            response = patch(r, data)
            self.assertEqual(response.status_code, 422, response.content)
            self.assertTrue(
                response.json()["detail"][0]["msg"].endswith(
                    f"{previous}. Change it or propose it again."
                )
            )
            # Neutral greetings fit everyone, and without sending
            # automatically the dialog shows the text
            r.refresh_from_db()
            other = factories.PersonFactory.create(organization=r.customer)
            other.emailaddresses.create(email="bob@example.com")
            self.assertEqual(patch(r, {"contact": other.pk}).status_code, 200)
            self.assertEqual(
                patch(r, data | {"new_invoices": "prepare"}).status_code, 200
            )

        # Moved to another customer together with the address
        r, _changes = create(new_invoices="send")
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        person.emailaddresses.create(email="carl@example.com")
        response = patch(
            r,
            {
                "customer": person.organization_id,
                "contact": person.pk,
                "postal_address": "Muster AG\nMusterweg 2\n3000 Bern",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["send_to"], "carl@example.com")

    def test_previous_address_with_other_line_breaks(self):
        """Addresses stored through the API have LF, browsers send CRLF: the
        untouched address of the previous customer still warns"""
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100, postal_address="A\nB\nC", starts_on=in_days(100)
        )
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(r.owned_by)
        form = self.client.get(r.urls["update"]).context["form"]
        response = self.client.post(
            r.urls["update"],
            form_data(form)
            | {
                "customer": person.organization_id,
                "contact": person.pk,
                "postal_address": "A\r\nB\r\nC",
            },
        )
        self.assertContains(response, "recurring-invoice-customer-changed")

    def test_send_automatically_form(self):
        """The form proposes the recipient and the mail with placeholders"""
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100,
            postal_address="Name\nStreet\nCity",
            starts_on=in_days(10),
        )
        r.contact.salutation = "Liebe Anna"
        r.contact.address_on_first_name_terms = True
        r.contact.save()
        r.contact.emailaddresses.create(email="anna@example.com")
        self.client.force_login(r.owned_by)

        response = self.client.get(r.urls["update"])
        self.assertContains(response, 'value="anna@example.com"')
        self.assertContains(response, "Rechnung {code} von")
        self.assertContains(response, "Liebe Anna")
        self.assertContains(response, "über CHF {total}, zahlbar bis {due_on}")

        data = {
            "customer": r.customer_id,
            "contact": r.contact_id,
            "title": r.title,
            "owned_by": r.owned_by_id,
            "postal_address": r.postal_address,
            "starts_on": r.starts_on.isoformat(),
            "periodicity": "yearly",
            "create_invoice_on_day": -20,
            "subtotal": 100,
            "discount": 0,
            "liable_to_vat": "1",
            "third_party_costs": 0,
            "new_invoices": "send",
        }
        response = self.client.post(r.urls["update"], data)
        self.assertRedirects(response, r.urls["detail"])
        r.refresh_from_db()
        self.assertEqual(r.send_to, "anna@example.com")
        self.assertContains(self.client.get(r.urls["detail"]), "anna@example.com")
        self.assertIn("{code}", r.mail_subject)
        self.assertIn("Liebe Anna", r.mail_body)

        # Without any address
        r.contact.emailaddresses.all().delete()
        response = self.client.post(r.urls["update"], data | {"send_to": ""})
        self.assertContains(response, "No email address.")

    def test_mail_proposal(self):
        """The form proposes the mail again, e.g. after the contact's mode of
        address changed, for the recipient, contact and title in the form"""
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100,
            new_invoices="send",
            mail_subject="Rechnung {code}",
            mail_body="Sehr geehrte Frau Muster\nIm Anhang finden Sie",
        )
        r.contact.salutation = "Liebe Anna"
        r.contact.address_on_first_name_terms = True
        r.contact.save()
        r.contact.emailaddresses.create(email="anna@example.com")
        self.client.force_login(r.owned_by)

        response = self.client.get(r.urls["update"])
        self.assertContains(response, "data-mail-proposal=")

        params = {
            "customer": r.customer_id,
            "contact": r.contact_id,
            "owned_by": r.owned_by_id,
            "title": "Hosting",
            "send_to": "anna@example.com",
        }
        url = "/recurring-invoices/mail-proposal/"
        data = self.client.get(url, params).json()
        self.assertIn("Rechnung {code} von", data["subject"])
        self.assertIn("Liebe Anna", data["body"])
        self.assertIn("Im Anhang findest du", data["body"])
        self.assertIn("«Hosting»", data["body"])
        self.assertIn("{total}, zahlbar bis {due_on}", data["body"])

        # Other addresses aren't personal, the first suggestion without one
        data = self.client.get(url, params | {"send_to": "info@example.com"}).json()
        self.assertIn("Sehr geehrte Damen und Herren", data["body"])
        data = self.client.get(url, params | {"send_to": ""}).json()
        self.assertIn("Liebe Anna", data["body"])

        self.assertEqual(self.client.get(url, {"customer": "x"}).status_code, 400)

    def test_send_by_hand_configured(self):
        """Invoices which weren't sent automatically are sent by hand with
        the recipient, subject and text of their recurring invoice"""
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100,
            postal_address="Name\nStreet\nCity",
            new_invoices="send",
            send_to="other@example.com",
            mail_subject="Rechnung {code}",
            mail_body="Bis {due_on}.",
        )
        r.contact.emailaddresses.create(email="contact@example.com")
        invoice = r.create_single_invoice(
            period_starts_on=in_days(0), period_ends_on=in_days(30)
        )
        self.client.force_login(r.owned_by)
        response = self.client.get(invoice.urls["send"], headers=MODAL)
        form = response.context["form"]
        self.assertEqual(form["email"].value(), "other@example.com")
        # With the values of the invoice
        self.assertEqual(form["subject"].value(), f"Rechnung {invoice.code}")
        self.assertEqual(
            form["body"].value(), f"Bis {local_date_format(invoice.due_on)}."
        )

    def test_send_by_hand_period_dates(self):
        """Invoices sent by hand keep the dates of their period, like those
        sent automatically"""
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100, postal_address="Name\nStreet\nCity"
        )
        invoice = r.create_single_invoice(
            period_starts_on=in_days(10), period_ends_on=in_days(40)
        )
        self.client.force_login(r.owned_by)
        response = self.client.get(invoice.urls["send"], headers=MODAL)
        form = response.context["form"]
        self.assertEqual(form["invoiced_on"].value(), in_days(10))
        self.assertEqual(form["due_on"].value(), in_days(25))

    def test_send_automatically_manually(self):
        """Creating the invoices by hand shows what has been sent"""
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100, postal_address="Name\nStreet\nCity", new_invoices="send"
        )
        r.contact.emailaddresses.create(email="contact@example.com")
        self.client.force_login(r.owned_by)
        response = self.client.post(r.urls["create_invoices"])
        invoice = Invoice.objects.get()
        self.assertEqual(
            messages(response),
            ["Created 1 invoice.", f"{invoice}: Sent to contact@example.com"],
        )

    def test_send_automatically_notification(self):
        """The owners' mail says whether new invoices have been sent"""
        r = factories.RecurringInvoiceFactory.create(
            subtotal=100, postal_address="Name\nStreet\nCity", new_invoices="send"
        )
        r.contact.emailaddresses.create(email="contact@example.com")
        create_recurring_invoices_and_notify()
        self.assertEqual(
            [message.subject for message in mail.outbox][-1], "recurring invoices"
        )
        self.assertIn("Sent to contact@example.com", mail.outbox[-1].body)

    def test_current_tax_rate(self):
        """Recurring invoices have no tax rate of their own, they and their
        invoices use the current one"""
        self.assertNotIn(
            "tax_rate", {field.name for field in RecurringInvoice._meta.get_fields()}
        )
        ri = factories.RecurringInvoiceFactory.create(subtotal=100)
        self.assertEqual(ri.tax_rate, default_tax_rate())
        self.assertEqual(ri.total, Decimal("108.10"))

    @travel("2023-12-15 12:00")
    def test_tax_rate_of_invoice_date(self):
        """Invoices created before a rate change for a period after it get the
        rate of their invoice date"""
        ri = factories.RecurringInvoiceFactory.create(
            subtotal=100, starts_on=dt.date(2024, 1, 1), periodicity="yearly"
        )
        (invoice,) = ri.create_invoices()
        self.assertEqual(invoice.invoiced_on, dt.date(2024, 1, 1))
        self.assertEqual(invoice.tax_rate, Decimal("8.10"))

    def test_tax_rate_of_the_service_period(self):
        """The freeze date moves the invoice's date, not its tax rate"""
        FreezeDate.objects.create(up_to=dt.date(2024, 1, 31))
        with travel("2023-12-02 08:00"):
            ri = factories.RecurringInvoiceFactory.create(
                subtotal=100, starts_on=dt.date(2023, 12, 1), periodicity="monthly"
            )
            invoice = ri.create_invoices()[0]
        self.assertEqual(invoice.invoiced_on, dt.date(2024, 2, 1))
        self.assertEqual(invoice.tax_rate, Decimal("7.70"))

    @travel("2023-07-02 08:00")
    def test_tax_rate_of_periods_spanning_a_rate_change(self):
        """The higher rate applies to the whole period (specs/mixed-vat.md)"""
        ri = factories.RecurringInvoiceFactory.create(
            subtotal=100, starts_on=dt.date(2023, 7, 1), periodicity="yearly"
        )
        (invoice,) = ri.create_invoices()
        self.assertEqual(invoice.invoiced_on, dt.date(2023, 7, 1))
        self.assertEqual(invoice.tax_rate, Decimal("8.10"))

    def test_concurrent_runs_create_each_period_once(self):
        """A second run which loaded the recurring invoice before the first
        one finished (the button clicked twice, the button and the fairy
        task) creates nothing again"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2018, 1, 1), periodicity="monthly"
        )
        stale = RecurringInvoice.objects.get()
        with travel("2018-03-15 12:00"):
            self.assertEqual(len(ri.create_invoices()), 4)
            self.assertEqual(stale.create_invoices(), [])
        self.assertEqual(Invoice.objects.count(), 4)

    def test_failure_keeps_the_periods_done(self):
        """A failure midway doesn't create the periods done again"""
        ri = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date(2018, 1, 1), periodicity="monthly"
        )
        create = RecurringInvoice.create_single_invoice
        calls = []

        def failing(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise RuntimeError("Boom")
            return create(self, **kwargs)

        with (
            travel("2018-03-15 12:00"),
            mock.patch.object(RecurringInvoice, "create_single_invoice", failing),
            self.assertRaises(RuntimeError),
        ):
            ri.create_invoices()

        ri = RecurringInvoice.objects.get()
        self.assertEqual(ri.next_period_starts_on, dt.date(2018, 2, 1))
        with travel("2018-03-15 12:00"):
            self.assertEqual(len(ri.create_invoices()), 3)
        self.assertEqual(
            sorted(Invoice.objects.values_list("service_period_from", flat=True)),
            [dt.date(2018, month, 1) for month in range(1, 5)],
        )

    def test_create_invoices_needs_post(self):
        """Creating invoices is a POST, a GET (e.g. the old link, a crawler,
        the browser's history) creates nothing"""
        ri = factories.RecurringInvoiceFactory.create()
        self.client.force_login(ri.owned_by)
        url = ri.urls["create_invoices"]

        response = self.client.get(ri.urls["detail"])
        self.assertContains(response, f'action="{url}"')

        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.get(ri.urls["detail"] + "?create_invoices=1")
        self.assertEqual(Invoice.objects.count(), 0)

        response = self.client.post(url)
        self.assertRedirects(response, Invoice.urls["list"])
        self.assertEqual(messages(response), ["Created 1 invoice."])
        self.assertEqual(Invoice.objects.count(), 1)


@travel("2027-01-02 12:00")
class CreateInAdvanceTest(TestCase):
    """The invoices of later periods, e.g. of a full year, created at once"""

    def setUp(self):
        self.ri = factories.RecurringInvoiceFactory.create(
            title="Hosting",
            subtotal=100,
            starts_on=dt.date(2026, 1, 1),
            next_period_starts_on=dt.date(2027, 2, 1),
            periodicity="monthly",
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        self.url = self.ri.urls["create_in_advance"]
        self.client.force_login(self.ri.owned_by)

    def tearDown(self):
        deactivate_all()

    def post(self, *, confirm=True, **data):
        data = {
            "modal-count": "",
            "modal-next_period": "2027-02-01",
        } | {f"modal-{key}": value for key, value in data.items()}
        if confirm:
            data[WarningsForm.ignore_warnings_id] = "create-in-advance"
        return self.client.post(self.url, data, headers=MODAL)

    def starts(self):
        return list(
            Invoice.objects.order_by("service_period_from").values_list(
                "service_period_from", flat=True
            )
        )

    def test_dialog(self):
        """The dialog proposes a year, opening it creates nothing"""
        self.assertContains(
            self.client.get(self.ri.urls["detail"]), f'href="{self.url}"'
        )
        response = self.client.get(self.url, headers=MODAL)
        self.assertEqual(response.context["form"]["count"].value(), 12)
        self.assertEqual(self.starts(), [])

    def test_count(self):
        """The number of invoices, after a summary has been confirmed"""
        response = self.post(count=12, confirm=False)
        self.assertContains(response, "This creates 12 invoices")
        self.assertEqual(self.starts(), [])

        response = self.post(count=12)
        self.assertEqual(response.headers["HX-Redirect"], self.ri.get_absolute_url())
        self.assertEqual(
            self.starts(),
            [dt.date(2027, month, 1) for month in range(2, 13)] + [dt.date(2028, 1, 1)],
        )
        invoice = Invoice.objects.order_by("service_period_from").last()
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)
        self.assertEqual(invoice.invoiced_on, dt.date(2028, 1, 1))
        self.assertEqual(invoice.due_on, dt.date(2028, 1, 16))
        self.assertEqual(invoice.service_period_until, dt.date(2028, 1, 31))

        # The daily run continues afterwards
        create_recurring_invoices_and_notify()
        self.assertEqual(len(self.starts()), 12)
        with travel("2028-01-15 12:00"):
            create_recurring_invoices_and_notify()
        self.assertEqual(self.starts()[12:], [dt.date(2028, 2, 1)])

    def test_refused(self):
        """At least one invoice and not decades of them"""
        for count, message in [
            ("", "This field is required."),
            (0, "greater than or equal to 1"),
            (151, "less than or equal to 150"),
        ]:
            with self.subTest(count=count):
                self.assertContains(self.post(count=count), message)
        self.assertEqual(self.starts(), [])

    def test_submitted_twice(self):
        """A dialog submitted twice doesn't create two years"""
        self.post(count=3)
        self.assertContains(self.post(count=3), "have been created in the meantime")
        self.assertEqual(len(self.starts()), 3)

    def test_cancelled_auto_renewal(self):
        """No periods after the end date"""
        RecurringInvoice.objects.update(ends_on=dt.date(2027, 3, 15))
        self.assertContains(self.post(count=12, confirm=False), "creates 2 invoices")
        self.post(count=12)
        self.assertEqual(self.starts(), [dt.date(2027, 2, 1), dt.date(2027, 3, 1)])
        self.assertContains(
            self.post(count=12, next_period="2027-04-01"), "has been cancelled"
        )

    def test_sending(self):
        """The invoices are sent like all new ones, the dialog says so before"""
        RecurringInvoice.objects.update(new_invoices="send")
        self.assertContains(self.post(count=2), "No email address")
        self.ri.contact.emailaddresses.create(email="contact@example.com")
        response = self.post(count=2, confirm=False)
        self.assertContains(response, "2 emails are sent to contact@example.com")
        self.assertEqual(mail.outbox, [])

        # The second mail fails
        original = EmailMessage.send

        def send(message, *args, **kwargs):
            if mail.outbox:
                raise OSError("Boom")
            return original(message, *args, **kwargs)

        with mock.patch.object(EmailMessage, "send", send):
            self.post(count=2)
        self.assertEqual([m.to for m in mail.outbox], [["contact@example.com"]])
        sent, unsent = Invoice.objects.order_by("service_period_from")
        self.assertEqual(sent.status, Invoice.SENT)
        self.assertEqual(unsent.status, Invoice.IN_PREPARATION)
        # The page lists the status of the others
        self.assertEqual(
            messages(self.client.get(self.ri.urls["detail"])),
            ["Created 2 invoices.", f"{unsent}: Not sent: Boom"],
        )

        RecurringInvoice.objects.update(new_invoices="mark_as_sent")
        response = self.post(count=1, next_period="2027-04-01", confirm=False)
        self.assertContains(response, "They are marked as sent.")

    def test_not_in_the_clean_up_ahead_of_time(self):
        """Invoices in preparation are listed from the day they would have
        been created without doing so in advance"""
        self.post(count=12)
        user = self.ri.owned_by
        # 20 days before the period
        for day, actionable, old in [
            ("2027-01-02", 0, 0),
            ("2027-01-12", 1, 0),
            ("2027-02-08", 1, 0),
            ("2027-02-12", 2, 1),
            ("2028-03-01", 12, 12),
        ]:
            with self.subTest(day=day), travel(f"{day} 12:00"):
                self.assertEqual(
                    Invoice.objects.maybe_actionable(user=user).count(), actionable
                )
                self.assertEqual(Invoice.objects.old_drafts().count(), old)
