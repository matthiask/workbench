import datetime as dt
from decimal import Decimal
from unittest import mock
from unittest.mock import ANY

from django.conf import settings
from django.core import mail
from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.offers.models import Offer
from workbench.reporting.models import FreezeDate
from workbench.services.models import ServiceType
from workbench.tools.formats import local_date_format
from workbench.tools.testing import MODAL, loaded_form_data
from workbench.tools.validation import in_days


ADDRESS = "Beispiel AG\nHans Muster\nMusterweg 1\n8000 Zürich"


class InvoicesAPITest(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_create_without_project_checks_dates_and_tax(self):
        """Invoices without project have the checks of the others"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)
        data = {
            "contact": person.pk,
            "title": "Test",
            "subtotal": "100",
            "postal_address": "Beispiel AG\nMusterweg 1\n8000 Zürich",
            "tax_rate": "7.70",
            "service_period_from": "2026-01-01",
            "service_period_until": "2026-02-01",
        }
        response = self.client.post(
            "/api/invoices/", data, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual([e["code"] for e in response.json()["detail"]], ["tax-rate"])

        # Only the web form has dates
        FreezeDate.objects.create(up_to=in_days(-10))
        for days, message in [
            (-20, "or earlier anymore"),
            (200, "invoiced-in-future"),
        ]:
            with self.subTest(days=days):
                response = self.client.post(
                    f"/invoices/create/?contact={person.pk}",
                    data
                    | {
                        "customer": person.organization_id,
                        "owned_by": person.primary_contact_id,
                        "discount": 0,
                        "tax_rate": "8.10",
                        "liable_to_vat": "1",
                        "invoiced_on": in_days(days).isoformat(),
                        "due_on": in_days(days + 14).isoformat(),
                    },
                )
                self.assertContains(response, message)
        self.assertEqual(Invoice.objects.count(), 0)

    def test_filter_id_zero(self):
        """There's nothing with the ID 0, the filter isn't ignored"""
        invoice = factories.InvoiceFactory.create()
        self.client.force_login(invoice.owned_by)
        for name in ["project", "customer"]:
            data = self.client.get(f"/api/invoices/?{name}=0").json()
            self.assertEqual(data["items"], [])
        factories.RecurringInvoiceFactory.create()
        data = self.client.get("/api/recurring-invoices/?site=0").json()
        self.assertEqual(data["items"], [])

    def test_create_warnings(self):
        """Switching between fixed amount and services invoices and writing
        off hours logged without rate warn, in the API like in the web form"""
        project = factories.ProjectFactory.create()
        factories.PostalAddressFactory.create(person=project.contact)
        self.client.force_login(project.owned_by)
        factories.InvoiceFactory.create(
            project=project,
            type=Invoice.FIXED,
            status=Invoice.SENT,
            invoiced_on=in_days(-10),
            subtotal=100,
        )
        service = factories.ServiceFactory.create(project=project, effort_rate=None)
        hours = factories.LoggedHoursFactory.create(
            service=service, hours=3, rendered_on=in_days(-5)
        )

        def create(query="", **kwargs):
            return self.client.post(
                f"/api/invoices/{query}",
                {"project": project.pk, "services": [service.pk]} | kwargs,
                content_type="application/json",
            )

        response = create()
        self.assertEqual(
            sorted(e["code"] for e in response.json()["detail"]),
            ["hours-without-rate", "type-change"],
        )
        # Not for hours after the logbook cutoff date or written off already
        response = create(logbook_cutoff_date=in_days(-10).isoformat())
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["type-change"]
        )
        hours.hours_for_invoicing = 0
        hours.save()
        response = create()
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["type-change"]
        )
        hours.hours_for_invoicing = None
        hours.save()
        response = create(
            "?ignore_warnings=hours-without-rate&ignore_warnings=type-change"
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_create_nothing_loaded(self):
        """The API loads no form: entries changed just before don't warn
        ``logbook-changed``, also when the database's clock is ahead"""
        project = factories.ProjectFactory.create()
        factories.PostalAddressFactory.create(person=project.contact)
        self.client.force_login(project.owned_by)
        hours = factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project, effort_rate=100),
            rendered_on=in_days(-5),
        )
        hours.hours = 5
        hours.save()

        # The application's clock a minute behind the database's
        with mock.patch(
            "django.utils.timezone.now",
            return_value=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1),
        ):
            response = self.client.post(
                "/api/invoices/",
                {"project": project.pk, "services": [hours.service_id]},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200, response.content)

    def test_invoice_without_project_discount(self):
        """Invoices without project don't take discounts larger than their
        subtotal either"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(factories.UserFactory.create())
        data = {
            "contact": person.pk,
            "title": "Advice",
            "postal_address": "Beispiel AG\nMusterweg 1\n8000 Zürich",
            "subtotal": "100.00",
            "third_party_costs": "0.00",
            "discount": "500.00",
        }
        response = self.client.post(
            "/api/invoices/", data, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "discount"]
        )
        response = self.client.post(
            "/api/invoices/",
            data | {"discount": "10.00"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_list_owned_by_and_type(self):
        """Invoices are filtered by their owner and their type"""
        user = factories.UserFactory.create(_short_name="ab")
        mine = factories.InvoiceFactory.create(owned_by=user, type=Invoice.FIXED)
        factories.InvoiceFactory.create(type=Invoice.FIXED)
        credit = factories.InvoiceFactory.create(
            owned_by=user, type=Invoice.CREDIT, subtotal=-10
        )
        self.client.force_login(user)

        def ids(**params):
            return [
                row["id"]
                for row in self.client.get("/api/invoices/", params).json()["items"]
            ]

        self.assertEqual(sorted(ids(owned_by="AB")), sorted([mine.pk, credit.pk]))
        self.assertEqual(ids(owned_by="ab", type="credit"), [credit.pk])

    def test_list(self):
        """Invoices can be filtered"""
        project = factories.ProjectFactory.create()
        sent = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.SENT,
            invoiced_on=in_days(-30),
            due_on=in_days(-20),
            subtotal=100,
        )
        draft = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            invoiced_on=None,
        )
        paid = factories.InvoiceFactory.create(
            status=Invoice.PAID,
            invoiced_on=dt.date(2025, 1, 1),
            closed_on=dt.date(2025, 2, 1),
        )
        self.client.force_login(project.owned_by)

        def ids(query=""):
            return {
                i["id"]
                for i in self.client.get(f"/api/invoices/{query}").json()["items"]
            }

        self.assertEqual(ids(), {sent.pk, draft.pk, paid.pk})
        self.assertEqual(ids(f"?project={project.pk}"), {sent.pk, draft.pk})
        self.assertEqual(ids("?open=true"), {sent.pk, draft.pk})
        self.assertEqual(ids("?overdue=true"), {sent.pk})
        self.assertEqual(ids("?status=paid"), {paid.pk})
        self.assertEqual(ids("?since=2026-01-01"), {sent.pk})
        self.assertEqual(ids(f"?q={paid.code}"), {paid.pk})
        self.assertEqual(self.client.get("/api/invoices/?status=nope").status_code, 422)

        data = self.client.get(f"/api/invoices/{sent.pk}/").json()
        self.assertEqual(data["code"], sent.code)
        self.assertEqual(data["project"]["code"], project.code)
        self.assertEqual(
            data["project"]["url"], f"http://testserver{project.get_absolute_url()}"
        )
        self.assertEqual(data["total_excl_tax"], "100.00")
        self.assertEqual(data["url"], f"http://testserver{sent.get_absolute_url()}")

    def test_detail_services(self):
        """Invoices for services list their services with the offers"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        service = factories.ServiceFactory.create(
            project=project,
            offer=offer,
            title="Design",
            effort_type="Design",
            effort_rate=200,
        )
        factories.LoggedHoursFactory.create(service=service, hours=3)
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([service])
        self.client.force_login(project.owned_by)

        data = self.client.get(f"/api/invoices/{invoice.pk}/").json()
        self.assertEqual(len(data["services"]), 1)
        line = data["services"][0]
        self.assertEqual(
            {
                key: line[key]
                for key in [
                    "title",
                    "effort_hours",
                    "effort_rate",
                    "service_cost",
                    "project_service_id",
                    "offer_id",
                    "offer",
                ]
            },
            {
                "title": "Design",
                "effort_hours": "3.0",
                "effort_rate": "200.00",
                "service_cost": "600.00",
                "project_service_id": service.pk,
                "offer_id": offer.pk,
                "offer": offer.code,
            },
        )

        fixed = factories.InvoiceFactory.create(subtotal=100)
        data = self.client.get(f"/api/invoices/{fixed.pk}/").json()
        self.assertEqual(data["services"], [])

    def test_projected_invoices(self):
        """The planned invoicing of a project"""
        project = factories.ProjectFactory.create()
        factories.ProjectedInvoiceFactory.create(
            project=project,
            invoiced_on=in_days(30),
            gross_margin=1000,
            description="Kick-off",
        )
        self.client.force_login(project.owned_by)

        data = self.client.get(f"/api/projected-invoices/?project={project.pk}")
        data = data.json()["items"]
        self.assertEqual(
            data,
            [
                {
                    "id": ANY,
                    "project": {
                        "id": project.pk,
                        "code": project.code,
                        "title": project.title,
                        "url": f"http://testserver{project.get_absolute_url()}",
                        "customer": {
                            "id": project.customer.pk,
                            "name": project.customer.name,
                        },
                    },
                    "invoiced_on": in_days(30).isoformat(),
                    "gross_margin": "1000.00",
                    "description": "Kick-off",
                }
            ],
        )

    def test_projected_invoices_search(self):
        """The planned invoicing of all projects can be filtered"""
        later = factories.ProjectedInvoiceFactory.create(
            invoiced_on=in_days(60), gross_margin=1000
        )
        sooner = factories.ProjectedInvoiceFactory.create(
            invoiced_on=in_days(30), gross_margin=2000
        )
        self.client.force_login(later.project.owned_by)

        def rows(query=""):
            return [
                (row["project"]["code"], row["gross_margin"])
                for row in self.client.get(f"/api/projected-invoices/{query}").json()[
                    "items"
                ]
            ]

        self.assertEqual(
            rows(),
            [(sooner.project.code, "2000.00"), (later.project.code, "1000.00")],
        )
        self.assertEqual(
            rows(f"?project={later.project.pk}"),
            [(later.project.code, "1000.00")],
        )
        self.assertEqual(
            rows(f"?customer={sooner.project.customer_id}"),
            [(sooner.project.code, "2000.00")],
        )
        self.assertEqual(
            rows(f"?since={in_days(45).isoformat()}"),
            [(later.project.code, "1000.00")],
        )
        self.assertEqual(
            rows(f"?until={in_days(45).isoformat()}"),
            [(sooner.project.code, "2000.00")],
        )

        # Projections of closed projects never count, unless asked for
        # explicitly by project
        later.project.closed_on = dt.date.today()
        later.project.save()
        self.assertEqual(rows(), [(sooner.project.code, "2000.00")])
        self.assertEqual(
            rows(f"?project={later.project.pk}"),
            [(later.project.code, "1000.00")],
        )

    def test_reminders(self):
        """Overdue invoices per customer and contact"""
        project = factories.ProjectFactory.create()
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.SENT,
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
            subtotal=100,
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.SENT,
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
            postpone_reminders_until=in_days(10),
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            status=Invoice.SENT,
            invoiced_on=in_days(-20),
            due_on=in_days(-10),
        )
        self.client.force_login(project.owned_by)

        [group] = self.client.get("/api/invoices/reminders/").json()
        self.assertEqual(group["customer"]["id"], project.customer_id)
        self.assertEqual(group["contact"]["id"], project.contact_id)
        self.assertEqual(group["total_excl_tax"], "100.00")
        [row] = group["invoices"]
        self.assertEqual(row["id"], invoice.id)
        self.assertEqual(row["days_overdue"], 30)
        self.assertIsNone(row["last_reminded_on"])

    def test_line_endings_are_no_changes(self):
        """Handing over a sent invoice created through the API doesn't warn
        about its texts, browsers submit other line endings"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.post(
            "/api/invoices/",
            {
                "project": project.pk,
                "title": "Website",
                "type": "fixed",
                "description": "January\nFebruary",
                "postal_address": "Beispiel AG\nMusterweg 1\n8000 Zürich",
                "subtotal": "100",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        invoice = Invoice.objects.get()
        Invoice.objects.update(
            status=Invoice.SENT, invoiced_on=in_days(0), due_on=in_days(15)
        )
        page = self.client.get(invoice.urls["update"])
        new_owner = factories.UserFactory.create()

        data = loaded_form_data(page, description="January\nMarch")
        response = self.client.post(invoice.urls["update"], data)
        self.assertContains(response, "change &#x27;Description&#x27;.")

        data = loaded_form_data(page, owned_by=new_owner.pk)
        response = self.client.post(invoice.urls["update"], data)
        self.assertRedirects(response, invoice.urls["detail"])
        invoice.refresh_from_db()
        # The texts aren't in the history either
        self.assertEqual(invoice.description, "January\nFebruary")
        self.assertEqual(invoice.owned_by, new_owner)

    def test_recurring_invoices(self):
        """Recurring invoices which still renew by default"""
        user = factories.UserFactory.create(_short_name="ab")
        hosting = factories.RecurringInvoiceFactory.create(
            title="Hosting", owned_by=user, subtotal=1200
        )
        ended = factories.RecurringInvoiceFactory.create(
            title="Support", starts_on=in_days(-400), ends_on=in_days(-10)
        )
        self.client.force_login(user)

        def ids(query=""):
            data = self.client.get(f"/api/recurring-invoices/{query}").json()
            return [row["id"] for row in data["items"]]

        self.assertEqual(ids(), [hosting.pk])
        self.assertEqual(set(ids("?include_closed=true")), {hosting.pk, ended.pk})
        self.assertEqual(ids("?include_closed=true&owned_by=AB"), [hosting.pk])
        self.assertEqual(
            ids(f"?include_closed=true&customer={ended.customer_id}"), [ended.pk]
        )
        self.assertEqual(ids("?q=hosting"), [hosting.pk])

        data = self.client.get("/api/recurring-invoices/").json()["items"][0]
        self.assertEqual(data["periodicity"], "yearly")
        self.assertEqual(data["owned_by"], "ab")

    def test_recurring_invoice_ends_before_it_starts(self):
        """Recurring invoices can't end before they start, they would never
        create an invoice"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(
                default_billing_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
            ),
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/api/recurring-invoices/",
            {
                "customer": person.organization_id,
                "contact": person.pk,
                "title": "Hosting",
                "periodicity": "yearly",
                "subtotal": "1200.00",
                "third_party_costs": "0.00",
                "starts_on": in_days(10).isoformat(),
                "ends_on": in_days(5).isoformat(),
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "ends_on"]
        )

    def test_recurring_invoice_update_fields(self):
        """Recurring invoices change all fields of the web interface's form,
        with its rules"""
        recurring = factories.RecurringInvoiceFactory.create(
            title="Hosting",
            subtotal=1200,
            postal_address=ADDRESS,
            starts_on=dt.date(2024, 1, 1),
        )
        self.client.force_login(recurring.owned_by)
        url = f"/api/recurring-invoices/{recurring.pk}/"

        def patch(data, query=""):
            return self.client.patch(
                f"{url}{query}", data, content_type="application/json"
            )

        # Quarterly since 2024 creates all those invoices at once
        response = patch(
            {
                "subtotal": "600.00",
                "discount": "50.00",
                "third_party_costs": "100.00",
                "periodicity": "quarterly",
                "create_invoice_on_day": -10,
                "liable_to_vat": False,
                "create_project": True,
                "postal_address": ADDRESS.replace("Hans", "Fritz"),
                "description": "Servers",
            },
            "?ignore_warnings=recurring-invoice-backlog",
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["subtotal"], "600.00")
        self.assertEqual(data["discount"], "50.00")
        self.assertEqual(data["third_party_costs"], "100.00")
        self.assertEqual(data["total_excl_tax"], "550.00")
        self.assertEqual(data["total"], "550.00")
        self.assertEqual(data["periodicity"], "quarterly")
        self.assertEqual(data["create_invoice_on_day"], -10)
        self.assertFalse(data["liable_to_vat"])
        self.assertTrue(data["create_project"])
        self.assertIn("Fritz", data["postal_address"])
        recurring.refresh_from_db()
        self.assertEqual(recurring.periodicity, "quarterly")
        self.assertEqual(recurring.description, "Servers")

        # The next period is computed, not entered
        response = patch({"next_period_starts_on": "2027-01-01"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"],
            ["body", "data", "next_period_starts_on"],
        )

        # The form's validation
        response = patch({"periodicity": "daily"})
        self.assertEqual(response.status_code, 422)
        FreezeDate.objects.create(up_to=in_days(-1))
        response = patch({"starts_on": in_days(-1).isoformat()})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "starts_on"]
        )

        # Ending a recurring invoice in the past creates the invoices for the
        # periods in between, which warns
        recurring.next_period_starts_on = dt.date(2025, 1, 1)
        recurring.ends_on = dt.date(2025, 6, 30)
        recurring.save()
        response = patch({"ends_on": None})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error.get("code") for error in response.json()["detail"]],
            ["recurring-invoice-backlog"],
        )
        response = patch(
            {"ends_on": None}, "?ignore_warnings=recurring-invoice-backlog&dry_run=1"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.json()["ends_on"])
        recurring.refresh_from_db()
        self.assertEqual(recurring.ends_on, dt.date(2025, 6, 30))

        # Once invoiced, the periods are fixed
        response = patch({"periodicity": "monthly"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "periodicity"]
        )

    def test_recurring_invoice_create(self):
        """Recurring invoices are created through the web interface's form,
        with its defaults"""
        user = factories.UserFactory.create(_short_name="ab")
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(
                name="Beispiel AG",
                default_billing_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
            ),
        )
        self.client.force_login(user)

        def post(data, query=""):
            return self.client.post(
                f"/api/recurring-invoices/{query}",
                data,
                content_type="application/json",
            )

        data = {
            "customer": person.organization_id,
            "contact": person.pk,
            "title": "Hosting",
            "periodicity": "yearly",
            "subtotal": "1200.00",
        }
        # Third party costs are required like in the web form, no default
        response = post(data)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "third_party_costs"]],
        )
        data["third_party_costs"] = "0.00"

        response = post(data, "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.json()["id"])
        self.assertFalse(RecurringInvoice.objects.exists())

        response = post(data)
        self.assertEqual(response.status_code, 200, response.content)
        created = response.json()
        recurring = RecurringInvoice.objects.get()
        self.assertEqual(created["id"], recurring.pk)
        self.assertEqual(created["owned_by"], "ab")
        self.assertEqual(created["starts_on"], dt.date.today().isoformat())
        self.assertEqual(created["new_invoices"], "prepare")
        self.assertIn("Musterweg 1", recurring.postal_address)
        self.assertEqual(recurring.customer, person.organization)
        self.assertEqual(recurring.contact, person)

        # The form's validation
        response = post(data | {"periodicity": None})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "periodicity"]
        )
        response = post(data | {"customer": None, "contact": None})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "customer"]
        )
        response = post(data | {"customer": 0})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "customer"]
        )
        response = post(data | {"customer": 0, "contact": None})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["body", "data", "customer"],
                    "msg": "Organization 0 doesn't exist.",
                }
            ],
        )
        response = post(data | {"next_period_starts_on": "2027-01-01"})
        self.assertEqual(response.status_code, 422)
        FreezeDate.objects.create(up_to=in_days(-1))
        response = post(data | {"starts_on": in_days(-1).isoformat()})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "starts_on"]
        )

        # The customer of the contact or of the site
        site = factories.SiteFactory.create(customer=person.organization)
        response = post(
            {
                "site": site.pk,
                "periodicity": "monthly",
                "subtotal": "100.00",
                "third_party_costs": "0.00",
                "new_invoices": "send",
                "send_to": "billing@example.com",
            },
            "?ignore_warnings=no-contact",
        )
        self.assertEqual(response.status_code, 200, response.content)
        created = response.json()
        self.assertEqual(created["customer"]["id"], person.organization_id)
        self.assertEqual(created["site"], {"id": site.pk, "title": site.title})
        self.assertEqual(created["title"], site.title)
        self.assertIn("{code}", created["mail_subject"])
        self.assertEqual(len(mail.outbox), 0)

        # The site's values also with a contact
        response = post({
            "site": site.pk,
            "contact": person.pk,
            "periodicity": "yearly",
            "subtotal": "100.00",
            "third_party_costs": "0.00",
        })
        self.assertEqual(response.status_code, 200, response.content)
        created = response.json()
        self.assertEqual(created["title"], site.title)
        self.assertEqual(created["contact"]["id"], person.pk)

        response = post({
            "contact": person.pk,
            "title": "Support",
            "periodicity": "yearly",
            "subtotal": "500.00",
            "third_party_costs": "0.00",
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["customer"]["id"], person.organization_id)

        # The site of a different organization
        response = post(data | {"site": factories.SiteFactory.create().pk})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["body", "data", "site"])

    def test_recurring_invoice_delete(self):
        """Recurring invoices are deleted like in the web interface, the
        invoices they created stay"""
        recurring = factories.RecurringInvoiceFactory.create(title="Hosting")
        invoice = factories.InvoiceFactory.create(recurring_invoice=recurring)
        self.client.force_login(recurring.owned_by)
        url = f"/api/recurring-invoices/{recurring.pk}/"

        response = self.client.delete(f"{url}?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], recurring.pk)
        self.assertTrue(RecurringInvoice.objects.filter(pk=recurring.pk).exists())

        response = self.client.delete(url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["title"], "Hosting")
        self.assertFalse(RecurringInvoice.objects.filter(pk=recurring.pk).exists())
        invoice.refresh_from_db()
        self.assertIsNone(invoice.recurring_invoice)

        self.assertEqual(self.client.delete(url).status_code, 404)

    @override_settings(FEATURES={FEATURES.HOSTING: F.NEVER})
    def test_recurring_invoice_site_needs_hosting(self):
        """The site of recurring invoices needs the hosting feature like in
        the web interface"""
        site = factories.SiteFactory.create()
        recurring = factories.RecurringInvoiceFactory.create(
            customer=site.customer, postal_address=ADDRESS
        )
        self.client.force_login(recurring.owned_by)
        response = self.client.patch(
            f"/api/recurring-invoices/{recurring.pk}/",
            {"site": site.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["body", "data", "site"])
        response = self.client.patch(
            f"/api/recurring-invoices/{recurring.pk}/",
            {"title": "Hosting"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    @override_settings(FEATURES={FEATURES.HOSTING: F.NEVER})
    def test_recurring_invoice_site_hidden_without_hosting(self):
        """Without the hosting feature the site of recurring invoices is null
        and can't be filtered by, like on the page"""
        site = factories.SiteFactory.create()
        recurring = factories.RecurringInvoiceFactory.create(
            customer=site.customer, site=site
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get(f"/api/recurring-invoices/{recurring.pk}/")
        self.assertIsNone(response.json()["site"])
        response = self.client.get(f"/api/recurring-invoices/?site={site.pk}")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["query", "site"])

    def test_postpone_reminders(self):
        """Reminders of sent invoices are postponed for up to 60 days, more
        than 30 days have to be confirmed"""
        invoice = factories.InvoiceFactory.create(
            status=Invoice.SENT, invoiced_on=in_days(-60), due_on=in_days(-30)
        )
        self.client.force_login(invoice.owned_by)
        url = f"/api/invoices/{invoice.pk}/postpone-reminders/"

        def post(data):
            return self.client.post(url, data, content_type="application/json")

        response = post({"until": in_days(10).isoformat()})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["postpone_reminders_until"], in_days(10).isoformat()
        )
        self.assertEqual(self.client.get("/api/invoices/reminders/").json(), [])

        response = post({"until": in_days(40).isoformat()})
        self.assertEqual(response.status_code, 422)
        self.assertIn("Are you sure?", response.content.decode())
        self.assertEqual(
            [error.get("code") for error in response.json()["detail"]],
            ["postpone-reminders-far-out"],
        )
        response = self.client.post(
            f"{url}?ignore_warnings=postpone-reminders-far-out&dry_run=1",
            {"until": in_days(40).isoformat()},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.postpone_reminders_until, in_days(10))
        # Older CLIs confirm instead
        response = post({"until": in_days(40).isoformat(), "confirm": True})
        self.assertEqual(response.status_code, 200, response.content)
        response = post({"until": in_days(70).isoformat(), "confirm": True})
        self.assertEqual(response.status_code, 422)

        response = post({"until": None})
        invoice.refresh_from_db()
        self.assertIsNone(invoice.postpone_reminders_until)

        invoice.status = Invoice.PAID
        invoice.closed_on = dt.date.today()
        invoice.save()
        self.assertEqual(post({"until": None}).status_code, 409)

    @mock.patch.object(
        settings.WORKBENCH, "BOOKKEEPING_EMAIL", "bookkeeping@example.com"
    )
    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.NEVER})
    def test_create_draft_without_private_address(self):
        """The default postal address isn't the contact's private address,
        unless the customer is a private person"""
        project = factories.ProjectFactory.create(title="Relaunch")
        factories.PostalAddressFactory.create(
            person=project.contact, type="Privat", street="Heimweg"
        )
        colleague = factories.PersonFactory.create(organization=project.customer)
        factories.PostalAddressFactory.create(person=colleague, street="Musterweg")
        self.client.force_login(project.owned_by)

        def create():
            response = self.client.post(
                "/api/invoices/?ignore_warnings=already-one-in-preparation",
                {"project": project.pk, "subtotal": 2500},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
            return Invoice.objects.get(pk=response.json()["id"]).postal_address

        self.assertIn("Musterweg", create())
        project.customer.is_private_person = True
        project.customer.save()
        self.assertIn("Heimweg", create())

    def test_create_drafts(self):
        """Invoices in preparation are created like in the web interface,
        with its defaults"""
        project = factories.ProjectFactory.create(title="Relaunch")
        factories.PostalAddressFactory.create(person=project.contact)
        self.client.force_login(project.owned_by)

        # Drafts are created one after the other, see below
        def create(data, query="?ignore_warnings=already-one-in-preparation"):
            return self.client.post(
                f"/api/invoices/{query}", data, content_type="application/json"
            )

        response = create({"project": project.pk, "subtotal": 2500}, "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], None)
        self.assertEqual(Invoice.objects.count(), 0)

        response = create({"project": project.pk, "subtotal": 2500})
        self.assertEqual(response.status_code, 200, response.content)
        invoice = Invoice.objects.get(pk=response.json()["id"])
        self.assertEqual(
            (invoice.status, invoice.type, invoice.title, invoice.subtotal),
            (Invoice.IN_PREPARATION, Invoice.FIXED, "Relaunch", 2500),
        )
        self.assertEqual(invoice.contact, project.contact)
        self.assertEqual(invoice.owned_by, project.owned_by)
        self.assertIn(project.contact.family_name, invoice.postal_address)

        # The offer's services
        offer = factories.OfferFactory.create(
            project=project, title="Phase 1", status=Offer.OFFERED
        )
        factories.ServiceFactory.create(
            project=project, offer=offer, title="Design", cost=1000
        )
        factories.ServiceFactory.create(
            project=project, offer=offer, title="Hosting", cost=500
        )
        # Like the web form, another invoice in preparation warns
        response = create({"offer": offer.pk}, "")
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]],
            ["already-one-in-preparation"],
        )
        response = create({"offer": offer.pk})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["title"], "Relaunch - Phase 1")
        self.assertEqual(data["total_excl_tax"], "1500.00")
        self.assertEqual([s["title"] for s in data["services"]], ["Design", "Hosting"])

        # Invoices of offers take their VAT setting (e.g. foreign customers)
        foreign = factories.OfferFactory.create(
            project=project, liable_to_vat=False, status=Offer.OFFERED
        )
        factories.ServiceFactory.create(project=project, offer=foreign, cost=100)
        self.client.force_login(project.owned_by)
        response = self.client.get(
            project.urls["createinvoice"] + f"?type=services&offer={foreign.pk}"
        )
        self.assertFalse(response.context["form"]["liable_to_vat"].value())
        response = create({"offer": foreign.pk})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total"], "100.00")
        Invoice.objects.filter(pk=response.json()["id"]).delete()
        response = create({"offer": foreign.pk, "liable_to_vat": True})
        self.assertEqual(response.json()["total"], "108.10")

        # Logged work which hasn't been invoiced yet
        consulting = factories.ServiceFactory.create(
            project=project, effort_type="Consulting", effort_rate=200
        )
        hours = factories.LoggedHoursFactory.create(service=consulting, hours=3)
        response = create({"project": project.pk, "services": [consulting.pk]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total_excl_tax"], "600.00")
        hours.refresh_from_db()
        self.assertTrue(hours.invoice_service)

        # Sources of single services of the project, offer or logbook
        factories.LoggedHoursFactory.create(service=consulting, hours=1)
        response = create({
            "project": project.pk,
            "services": [consulting.pk],
            "sources": {consulting.pk: "surplus"},
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"][:4],
            ["body", "data", "sources", str(consulting.pk)],
        )
        other = factories.ServiceFactory.create()
        response = create({
            "project": project.pk,
            "services": [consulting.pk],
            "sources": {other.pk: "offer"},
            "disable_logging": [other.pk],
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error["loc"] for error in response.json()["detail"]],
            [
                ["body", "data", "sources", str(other.pk)],
                ["body", "data", "disable_logging", 0],
            ],
        )
        # Services of the project which aren't invoiced aren't ignored silently
        not_invoiced = factories.ServiceFactory.create(project=project)
        response = create({
            "project": project.pk,
            "services": [consulting.pk],
            "disable_logging": [not_invoiced.pk],
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error["loc"] for error in response.json()["detail"]],
            [["body", "data", "disable_logging", 0]],
        )
        response = create({
            "project": project.pk,
            "services": [consulting.pk],
            "sources": {consulting.pk: "logbook"},
            "disable_logging": [consulting.pk],
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total_excl_tax"], "200.00")
        consulting.refresh_from_db()
        self.assertFalse(consulting.allow_logging)

        # Services invoices without offer need the services
        response = create({"project": project.pk, "type": "services"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "services"]
        )
        response = create({"project": project.pk, "subtotal": None})
        self.assertEqual(response.status_code, 422)

        # Invoices without project
        response = create({
            "contact": project.contact.pk,
            "subtotal": 300,
            "title": "Workshop",
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(Invoice.objects.get(pk=response.json()["id"]).project)
        response = create({"contact": project.contact.pk, "type": "credit"})
        self.assertEqual(response.status_code, 422)

        # Fields which don't apply to the type are errors, not ignored
        response = create({
            "project": project.pk,
            "type": "credit",
            "subtotal": 100,
            "discount": 10,
            "third_party_costs": 5,
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error["loc"] for error in response.json()["detail"]],
            [["body", "data", "third_party_costs"], ["body", "data", "discount"]],
        )
        response = create(
            {"project": project.pk, "type": "credit", "subtotal": 100},
            "?ignore_warnings=already-one-in-preparation",
        )
        self.assertEqual(response.status_code, 200, response.content)
        credit = Invoice.objects.get(pk=response.json()["id"])
        self.assertEqual(credit.type, Invoice.CREDIT)
        self.assertEqual(credit.subtotal, Decimal("-100.00"))
        # Also negative, as output
        response = create(
            {"project": project.pk, "type": "credit", "subtotal": -100},
            "?ignore_warnings=already-one-in-preparation",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["subtotal"], "-100.00")
        # Services invoices calculate their subtotal
        service = factories.ServiceFactory.create(project=project, cost=500)
        response = create(
            {"project": project.pk, "services": [service.pk], "subtotal": 999},
            "?ignore_warnings=already-one-in-preparation",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "subtotal"]
        )

        # Warnings are errors unless forced
        address = {"postal_address": "Short\nAddress"}
        response = create({"project": project.pk, "subtotal": 100} | address)
        self.assertEqual(response.status_code, 422)
        response = create(
            {"project": project.pk, "subtotal": 100} | address,
            "?ignore_warnings=short-postal-address"
            "&ignore_warnings=already-one-in-preparation",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_lowered_costs_cap_third_party_costs(self):
        """Lines with a lowered cost contain at most this cost as third party
        costs (like the form shows), else they'd be deducted again"""
        project = factories.ProjectFactory.create()
        factories.PostalAddressFactory.create(person=project.contact)
        self.client.force_login(project.owned_by)
        for logged, cost, expected in [
            (400, "0", 0),
            (400, "300", 300),
            (400, "450", 400),
            (400, "500", 400),
            # Logged like this and not lowered
            (600, "500", 600),
        ]:
            with self.subTest(logged=logged, cost=cost):
                service = factories.ServiceFactory.create(project=project)
                factories.LoggedCostFactory.create(
                    service=service, cost=500, third_party_costs=logged
                )
                response = self.client.post(
                    "/api/invoices/?ignore_warnings=already-one-in-preparation",
                    {
                        "project": project.pk,
                        "services": [service.pk],
                        "lines": {service.pk: {"cost": cost}},
                    },
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)
                invoice = Invoice.objects.get(pk=response.json()["id"])
                self.assertEqual(invoice.services.get().third_party_costs, expected)
                self.assertEqual(invoice.third_party_costs, expected)

        # Also when lowering the cost of an existing line
        line = invoice.services.get()
        line.third_party_costs = 400
        line.save()
        url = f"/api/invoices/services/{line.pk}/"
        for data, expected in [
            ({"cost": "450"}, 400),
            ({"cost": "300"}, 300),
            ({"cost": "100", "third_party_costs": "200"}, 200),
            ({"cost": "0"}, 0),
        ]:
            with self.subTest(data=data):
                response = self.client.patch(
                    f"{url}?ignore_warnings=third-party-costs-higher",
                    data,
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)
                line.refresh_from_db()
                self.assertEqual(line.third_party_costs, expected)

    def test_pdf(self):
        """Invoices are downloaded as PDF like in the web interface"""
        invoice = factories.InvoiceFactory.create(
            title="Relaunch", postal_address="Anything\nStreet\nCity"
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.get(f"/api/invoices/{invoice.pk}/pdf/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")
        self.assertIn("attachment", response["content-disposition"])
        self.assertTrue(b"".join(response).startswith(b"%PDF"))

    def test_create_errors(self):
        """Creating invoices refuses unknown and contradicting sources with
        an error at the field"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create()
        self.client.force_login(project.owned_by)

        def errors(data):
            response = self.client.post(
                "/api/invoices/", data, content_type="application/json"
            )
            self.assertEqual(response.status_code, 422, response.content)
            return [(e["loc"][-1], e["msg"]) for e in response.json()["detail"]]

        self.assertEqual(errors({"offer": 0}), [("offer", "Unknown offer 0.")])
        self.assertEqual(
            errors({"offer": offer.pk, "project": project.pk}),
            [("project", "The offer belongs to a different project.")],
        )
        self.assertEqual(
            errors({"offer": offer.pk, "type": "fixed"}),
            [("type", "Invoices of an offer are services invoices.")],
        )
        self.assertEqual(
            errors({"project": 0, "subtotal": 100}),
            [("project", "Unknown project 0.")],
        )
        self.assertEqual(
            errors({"subtotal": 100}),
            [("contact", "Invoices without project need a contact.")],
        )
        self.assertEqual(
            errors({"contact": 0, "subtotal": 100}),
            [("contact", "Unknown person 0.")],
        )
        self.assertEqual(
            errors({"type": "services", "contact": project.contact.pk}),
            [
                ("type", "Invoices without project are fixed amount invoices."),
            ],
        )
        self.assertEqual(
            errors({"project": project.pk, "subtotal": 100, "owned_by": "nobody"}),
            [("owned_by", "Unknown or inactive user 'nobody'.")],
        )
        self.assertFalse(Invoice.objects.exists())

    def test_create_draft_with_lines(self):
        """The lines of services invoices can differ from their services and
        sources, like in the web form; hours and costs left out come from
        the source"""
        project = factories.ProjectFactory.create(title="Relaunch")
        factories.PostalAddressFactory.create(person=project.contact)
        consulting = factories.ServiceFactory.create(
            project=project,
            title="Consulting",
            effort_type="Consulting",
            effort_rate=200,
        )
        factories.LoggedHoursFactory.create(service=consulting, hours=3)
        hosting = factories.ServiceFactory.create(project=project, cost=500)
        self.client.force_login(project.owned_by)

        def create(data, query=""):
            return self.client.post(
                f"/api/invoices/{query}", data, content_type="application/json"
            )

        response = create({
            "project": project.pk,
            "services": [consulting.pk, hosting.pk],
            "lines": {
                consulting.pk: {
                    "title": "Workshop",
                    "description": "Kick-off workshop",
                    "hours": "2.5",
                },
                hosting.pk: {"cost": "450.00"},
            },
        })
        self.assertEqual(response.status_code, 200, response.content)
        lines = {line["title"]: line for line in response.json()["services"]}
        self.assertEqual(lines["Workshop"]["description"], "Kick-off workshop")
        self.assertEqual(response.json()["total_excl_tax"], "950.00")

        # Given values count, also when they equal the source's total; the
        # cutoff date applies to the values left out
        factories.LoggedHoursFactory.create(
            service=consulting, hours=2, rendered_on=in_days(-10)
        )
        factories.LoggedHoursFactory.create(service=consulting, hours=3)
        response = create(
            {
                "project": project.pk,
                "services": [consulting.pk],
                "logbook_cutoff_date": in_days(-5).isoformat(),
                "lines": {consulting.pk: {"hours": "5.0"}},
            },
            "?ignore_warnings=already-one-in-preparation",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total_excl_tax"], "1000.00")

        # Only services which are invoiced
        other = factories.ServiceFactory.create(project=project)
        response = create({
            "project": project.pk,
            "services": [consulting.pk],
            "lines": {other.pk: {"title": "Other"}},
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"],
            ["body", "data", "lines", str(other.pk)],
        )

    def test_create_draft_with_down_payments(self):
        """Final invoices deduct the down payments given"""
        project = factories.ProjectFactory.create()
        factories.PostalAddressFactory.create(person=project.contact)
        down_payment = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            type=Invoice.DOWN_PAYMENT,
            subtotal=1000,
            status=Invoice.SENT,
        )
        self.client.force_login(project.owned_by)

        def create(data):
            return self.client.post(
                "/api/invoices/",
                {"project": project.pk, "subtotal": 5000} | data,
                content_type="application/json",
            )

        response = create({"down_payments": [down_payment.pk + 1000]})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "down_payments"]
        )
        response = create({"down_payments": [down_payment.pk]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total_excl_tax"], "4000.00")
        down_payment.refresh_from_db()
        self.assertEqual(down_payment.down_payment_applied_to_id, response.json()["id"])
        # The invoice shows its subtotal, discount and the deducted down
        # payments
        data = self.client.get(f"/api/invoices/{response.json()['id']}/").json()
        self.assertEqual(
            (data["subtotal"], data["discount"], data["down_payment_total"]),
            ("5000.00", "0.00", "1000.00"),
        )
        self.assertEqual(
            [(row["id"], row["code"]) for row in data["down_payments"]],
            [(down_payment.pk, down_payment.code)],
        )

    def test_update_sent_invoice(self):
        """Sent invoices change through the invoice form: changing anything
        but the owner, status, closing date, payment notice and third party
        costs is a warning, like in the web interface"""
        project = factories.ProjectFactory.create()
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.SENT,
            invoiced_on=in_days(-10),
            due_on=in_days(5),
            subtotal=1000,
            postal_address=ADDRESS,
        )
        other = factories.UserFactory.create(_short_name="zz")
        self.client.force_login(project.owned_by)
        url = f"/api/invoices/{invoice.code}/"

        def patch(data, query=""):
            return self.client.patch(url + query, data, content_type="application/json")

        response = patch({"owned_by": "zz", "title": "Handed over"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error.get("code") for error in response.json()["detail"]],
            ["maybe-unintentional-invoice-change"],
        )
        # Only the fields which trigger the warning are listed
        self.assertEqual(
            response.json()["detail"][0]["msg"],
            "You are attempting to change 'Title'."
            " I am trying to prevent unintentional changes. Are you sure?",
        )
        response = patch(
            {"title": "Handed over"},
            "?ignore_warnings=maybe-unintentional-invoice-change",
        )
        self.assertEqual(response.status_code, 200, response.content)

        # Handing it over to someone else doesn't warn
        response = patch({"owned_by": "zz"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["owned_by"], "zz")
        invoice.refresh_from_db()
        self.assertEqual((invoice.owned_by, invoice.title), (other, "Handed over"))

        # Amounts warn too
        response = patch({"subtotal": "500.00"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["code"], "maybe-unintentional-invoice-change"
        )

        response = patch({"owned_by": "nobody"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "owned_by"]
        )

        # Settling it
        settle = {
            "status": "paid",
            "closed_on": in_days(-1).isoformat(),
            "payment_notice": "Bank transfer",
        }
        response = patch(settle, "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["status"], "paid")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)

        response = patch(settle)
        self.assertEqual(response.status_code, 200, response.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.PAID)
        self.assertEqual(invoice.closed_on, in_days(-1))
        self.assertEqual(invoice.payment_notice, "Bank transfer")
        self.assertEqual(invoice.total_excl_tax, 1000)

    def test_update_status_sends_nothing(self):
        """Setting the status to sent records it, nothing is mailed"""
        invoice = factories.InvoiceFactory.create(
            due_on=in_days(15), postal_address=ADDRESS
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.patch(
            f"/api/invoices/{invoice.pk}/",
            {"status": "sent"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)
        self.assertEqual(mail.outbox, [])

    def test_negative_totals_are_not_sent(self):
        """Invoices in preparation may have a negative total (work in
        progress), they can't be sent; credits are negative on purpose"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        def invoice(**kwargs):
            return factories.InvoiceFactory.create(
                project=project,
                customer=project.customer,
                contact=project.contact,
                due_on=in_days(15),
                postal_address=ADDRESS,
                **kwargs,
            )

        def send(invoice, data=None, query=""):
            return self.client.patch(
                f"/api/invoices/{invoice.pk}/{query}",
                {"status": "sent"} | (data or {}),
                content_type="application/json",
            )

        down_payment = invoice(
            type=Invoice.DOWN_PAYMENT,
            subtotal=1000,
            status=Invoice.SENT,
            invoiced_on=in_days(-30),
        )
        final = invoice(subtotal=100)
        down_payment.down_payment_applied_to = final
        down_payment.save()
        final.down_payment_total = down_payment.total_excl_tax
        final.save()
        self.assertLess(final.total, 0)
        response = send(final)
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("negative", response.json()["detail"][0]["msg"])

        # Also with down payments selected when sending
        down_payment.down_payment_applied_to = None
        down_payment.save()
        other = invoice(subtotal=100)
        response = send(
            other,
            {"down_payments": [down_payment.pk]},
            "?ignore_warnings=down-payments-exceed-total",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("negative", response.json()["detail"][0]["msg"])

        credit = invoice(type=Invoice.CREDIT, subtotal=-100)
        response = send(credit)
        self.assertEqual(response.status_code, 200, response.content)

        # Sent invoices don't become negative later either (their down
        # payments don't change anymore, their amount does)
        sent = invoice(subtotal=1100, status=Invoice.SENT, invoiced_on=in_days(-5))
        down_payment.down_payment_applied_to = sent
        down_payment.save()
        sent.down_payment_total = down_payment.total_excl_tax
        sent.save()
        response = self.client.patch(
            f"/api/invoices/{sent.pk}/?ignore_warnings=down-payments-exceed-total"
            "&ignore_warnings=maybe-unintentional-invoice-change",
            {"subtotal": "100.00"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("negative", response.json()["detail"][0]["msg"])

    def test_short_postal_address(self):
        """Only new or changed postal addresses are checked"""
        invoice = factories.InvoiceFactory.create(
            due_on=in_days(15), postal_address="Beispiel AG\nMusterweg 1"
        )
        self.client.force_login(invoice.owned_by)

        def patch(data):
            return self.client.patch(
                f"/api/invoices/{invoice.pk}/", data, content_type="application/json"
            )

        response = patch({"title": "Changed"})
        self.assertEqual(response.status_code, 200, response.content)
        response = patch({"postal_address": "Hans Muster\nMusterweg 1"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e.get("code") for e in response.json()["detail"]],
            ["short-postal-address"],
        )

    def test_reopen_paid_invoice(self):
        """Reopening a paid invoice warns about its closing date even when
        the other warnings have been ignored"""
        invoice = factories.InvoiceFactory.create(
            status=Invoice.PAID,
            due_on=in_days(14),
            closed_on=in_days(-1),
            postal_address=ADDRESS,
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.patch(
            f"/api/invoices/{invoice.pk}/?ignore_warnings=status-unexpected",
            {"status": "sent"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn(
            "status-change-but-already-closed",
            [error.get("code") for error in response.json()["detail"]],
        )
        invoice.refresh_from_db()
        self.assertEqual(invoice.closed_on, in_days(-1))

    def test_update_freeze_date(self):
        """The freeze date refuses invoice dates and changes like the form"""
        FreezeDate.objects.create(up_to=in_days(-10))
        draft = factories.InvoiceFactory.create(
            invoiced_on=in_days(-20), due_on=in_days(-5), postal_address=ADDRESS
        )
        self.client.force_login(draft.owned_by)

        def patch(invoice, data, query=""):
            return self.client.patch(
                f"/api/invoices/{invoice.pk}/{query}",
                data,
                content_type="application/json",
            )

        response = patch(draft, {"status": "sent"}, "?ignore_warnings=invoiced-in-past")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["body", "data", "invoiced_on"],
                    "msg": "Cannot create an invoice with a date of"
                    f" {local_date_format(in_days(-10))} or earlier anymore.",
                }
            ],
        )
        response = patch(
            draft,
            {
                "status": "sent",
                "invoiced_on": in_days(0).isoformat(),
                "due_on": in_days(15).isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200, response.content)

        # Freezed invoices change only some fields
        freezed = factories.InvoiceFactory.create(
            status=Invoice.SENT,
            invoiced_on=in_days(-20),
            due_on=in_days(-5),
            subtotal=100,
            postal_address=ADDRESS,
        )
        response = patch(freezed, {"subtotal": "200.00", "due_on": None})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error["loc"] for error in response.json()["detail"]],
            [["body", "data", "due_on"], ["body", "data", "subtotal"]],
        )
        response = patch(freezed, {"status": "canceled", "payment_notice": "Twice"})
        self.assertEqual(response.status_code, 200, response.content)
        freezed.refresh_from_db()
        self.assertEqual(freezed.status, Invoice.CANCELED)

    def test_update_fields(self):
        """Invoices in preparation change most fields, those which don't
        apply to the type are refused"""
        project = factories.ProjectFactory.create()
        down_payment = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            type=Invoice.DOWN_PAYMENT,
            subtotal=1000,
            status=Invoice.SENT,
            postal_address=ADDRESS,
        )
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            subtotal=5000,
            postal_address=ADDRESS,
        )
        credit = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            type=Invoice.CREDIT,
            subtotal=-100,
            postal_address=ADDRESS,
        )
        self.client.force_login(project.owned_by)

        def patch(invoice, data):
            return self.client.patch(
                f"/api/invoices/{invoice.pk}/", data, content_type="application/json"
            )

        response = patch(
            invoice,
            {
                "subtotal": "4000.00",
                "discount": "100.00",
                "liable_to_vat": False,
                "description": "Phase 1",
                "service_period_from": "2026-10-01",
                "service_period_until": "2026-10-31",
                "down_payments": [down_payment.pk],
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total"], "2900.00")
        # What can be changed is output too, to check it before changing it
        data = response.json()
        self.assertEqual(data["contact"]["id"], project.contact.pk)
        self.assertEqual(
            {
                field: data[field]
                for field in [
                    "postal_address",
                    "payment_notice",
                    "tax_rate",
                    "liable_to_vat",
                    "show_service_details",
                ]
            },
            {
                "postal_address": ADDRESS,
                "payment_notice": invoice.payment_notice,
                "tax_rate": f"{invoice.tax_rate:.2f}",
                "liable_to_vat": False,
                "show_service_details": invoice.show_service_details,
            },
        )
        invoice.refresh_from_db()
        self.assertFalse(invoice.liable_to_vat)
        self.assertEqual(invoice.down_payment_total, 1000)

        response = self.client.patch(
            f"/api/invoices/{invoice.pk}/?ignore_warnings=down-payments-not-applied",
            {"down_payments": []},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total"], "3900.00")

        response = patch(invoice, {"tax_rate": 8.1, "liable_to_vat": True})
        self.assertEqual(response.status_code, 200, response.content)

        for data, field in [
            ({"tax_rate": 1e30}, "tax_rate"),
            ({"customer": factories.OrganizationFactory.create().pk}, "customer"),
            ({"status": "maybe"}, "status"),
            ({"type": "credit"}, "type"),
        ]:
            with self.subTest(data=data):
                response = patch(invoice, data)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["detail"][0]["loc"][-1], field)

        response = patch(credit, {"discount": "10.00"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["body", "data", "discount"],
                    "msg": "This field cannot be changed.",
                }
            ],
        )
        response = patch(credit, {"subtotal": "150.00"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total_excl_tax"], "-150.00")
        # Credits' subtotals are output negative and accepted like that too
        self.assertEqual(response.json()["subtotal"], "-150.00")
        response = patch(credit, {"subtotal": "-120.00"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["subtotal"], "-120.00")

        response = patch(invoice, {"status": "canceled"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["msg"],
            "Invoices which haven't been sent are deleted, not cancelled.",
        )

    def test_delete(self):
        """Invoices in preparation are deleted like in the web interface,
        the down payments and logged work they deducted are released"""
        project = factories.ProjectFactory.create()
        sent = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            type=Invoice.DOWN_PAYMENT,
            subtotal=1000,
            status=Invoice.SENT,
        )
        draft = factories.InvoiceFactory.create(
            project=project, customer=project.customer, subtotal=5000
        )
        sent.down_payment_applied_to = draft
        sent.save()
        self.client.force_login(project.owned_by)

        response = self.client.delete(f"/api/invoices/{sent.pk}/")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["path", "invoice_id"],
                    "msg": "Invoices in preparation may be deleted, others not.",
                }
            ],
        )

        url = f"/api/invoices/{draft.code}/"
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error.get("code") for error in response.json()["detail"]],
            ["release-down-payments"],
        )
        response = self.client.delete(
            f"{url}?ignore_warnings=release-down-payments&dry_run=true"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], draft.pk)
        self.assertTrue(Invoice.objects.filter(pk=draft.pk).exists())

        response = self.client.delete(f"{url}?ignore_warnings=release-down-payments")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["code"], draft.code)
        self.assertFalse(Invoice.objects.filter(pk=draft.pk).exists())
        sent.refresh_from_db()
        self.assertIsNone(sent.down_payment_applied_to)

    def test_delete_with_credit_entry(self):
        """Invoices with a payment can't be deleted, also when they have been
        put back into preparation"""
        invoice = factories.InvoiceFactory.create()
        factories.CreditEntryFactory.create(total=invoice.total, invoice=invoice)
        self.client.force_login(invoice.owned_by)

        response = self.client.delete(f"/api/invoices/{invoice.pk}/")
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("payment", response.json()["detail"][0]["msg"])
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())

        response = self.client.post(invoice.urls["delete"], headers=MODAL)
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())

    def test_delete_warnings(self):
        """Deleting invoices which have been sent, were created by recurring
        invoices or whose project is closed warns"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        def codes(invoice):
            response = self.client.delete(f"/api/invoices/{invoice.pk}/")
            self.assertEqual(response.status_code, 422, response.content)
            return [error.get("code") for error in response.json()["detail"]]

        sent = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            status=Invoice.SENT,
            invoiced_on=in_days(0),
            due_on=in_days(15),
        )
        sent.status = Invoice.IN_PREPARATION
        sent.save()
        self.assertEqual(codes(sent), ["invoice-was-sent"])

        recurring = factories.RecurringInvoiceFactory.create(customer=project.customer)
        created = factories.InvoiceFactory.create(
            customer=project.customer, recurring_invoice=recurring
        )
        self.assertEqual(codes(created), ["recurring-invoice-period"])

        # The project created for the invoice would stay empty
        recurring.create_project = True
        recurring.save()
        maintenance = factories.ProjectFactory.create(customer=project.customer)
        created.project = maintenance
        created.save()
        self.assertEqual(
            codes(created), ["recurring-invoice-period", "recurring-invoice-project"]
        )

        final = factories.InvoiceFactory.create(
            project=project, customer=project.customer
        )
        project.closed_on = in_days(0)
        project.save()
        self.assertEqual(codes(final), ["project-closed"])

    def test_services_create_update_delete(self):
        """Services of services invoices in preparation are created, changed
        and deleted with the form of the web interface"""
        ServiceType.objects.create(title="Consulting", hourly_rate=250)
        invoice = factories.InvoiceFactory.create(type=Invoice.SERVICES)
        self.client.force_login(invoice.owned_by)
        url = f"/api/invoices/{invoice.code}/services/"

        response = self.client.post(
            f"{url}?dry_run=true",
            {"title": "Support", "service_type": "Consulting", "effort_hours": 2},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(
            (data["id"], data["effort_type"], data["effort_rate"]),
            (None, "Consulting", "250.00"),
        )
        self.assertEqual(data["invoice"]["total_excl_tax"], "500.00")
        self.assertFalse(invoice.services.exists())

        response = self.client.post(
            url,
            {
                "title": "Support",
                "effort_type": "Support",
                "effort_hours": 3,
                "effort_rate": 200,
                "x": 1,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        response = self.client.post(
            url,
            {
                "title": "Support",
                "effort_type": "Support",
                "effort_hours": 3,
                "effort_rate": 200,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        service = invoice.services.get()
        self.assertEqual(response.json()["id"], service.pk)
        self.assertEqual(response.json()["invoice"]["total_excl_tax"], "600.00")

        url = f"/api/invoices/services/{service.pk}/"
        response = self.client.patch(
            url,
            {"effort_hours": 4, "cost": 50, "description": "Hotline"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["service_cost"], "850.00")
        self.assertEqual(response.json()["invoice"]["total_excl_tax"], "850.00")
        service.refresh_from_db()
        self.assertEqual(
            (service.title, service.description, service.effort_hours),
            ("Support", "Hotline", 4),
        )

        response = self.client.patch(
            url, {"title": None}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["body", "data", "title"])

        response = self.client.delete(f"{url}?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], service.pk)
        self.assertTrue(invoice.services.exists())
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            (response.json()["invoice"]["total_excl_tax"], response.json()["warnings"]),
            ("0.00", []),
        )
        self.assertFalse(invoice.services.exists())

    def test_services_without_negative_values(self):
        """Invoice lines have no negative hours, rates or costs, discounts
        reduce totals"""
        invoice = factories.InvoiceFactory.create(type=Invoice.SERVICES)
        self.client.force_login(invoice.owned_by)
        for data in [{"hours": "-1"}, {"hourly_rate": "-100"}, {"cost": "-50"}]:
            with self.subTest(data=data):
                response = self.client.post(
                    f"/api/invoices/{invoice.pk}/services/",
                    {"title": "Correction"} | data,
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422, response.content)

    def test_services_keep_discount_covered(self):
        """Changing or deleting lines can't make the discount larger than the
        subtotal, like in the web interface"""
        invoice = factories.InvoiceFactory.create(
            type=Invoice.SERVICES, discount=300, liable_to_vat=False
        )
        keep = invoice.services.create(title="Design", cost=200)
        drop = invoice.services.create(title="Development", cost=300)
        invoice.save()
        self.client.force_login(invoice.owned_by)
        message = "The discount would be larger than the subtotal."

        response = self.client.patch(
            f"/api/invoices/services/{drop.pk}/",
            {"cost": 0},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn(message, response.json()["detail"][0]["msg"])

        response = self.client.delete(f"/api/invoices/services/{drop.pk}/")
        self.assertEqual(response.status_code, 422)
        self.assertIn(message, response.json()["detail"][0]["msg"])

        response = self.client.patch(
            f"/api/invoices/services/{keep.pk}/",
            {"cost": 100},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.total_excl_tax, 100)

    def test_services_only_in_preparation(self):
        """Sent invoices keep their services, fixed amount invoices have none"""
        invoice = factories.InvoiceFactory.create(
            type=Invoice.SERVICES, status=Invoice.SENT
        )
        service = invoice.services.create(title="Support", cost=100)
        self.client.force_login(invoice.owned_by)
        message = (
            "Cannot modify a service bound to an invoice which is not in"
            " preparation anymore."
        )

        response = self.client.post(
            f"/api/invoices/{invoice.pk}/services/",
            {"title": "More"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"], [{"loc": ["body", "data"], "msg": message}]
        )
        response = self.client.patch(
            f"/api/invoices/services/{service.pk}/",
            {"cost": 50},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"], [{"loc": ["body", "data"], "msg": message}]
        )
        response = self.client.delete(f"/api/invoices/services/{service.pk}/")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [{"loc": ["path", "service_id"], "msg": message}],
        )
        self.assertTrue(invoice.services.exists())

        fixed = factories.InvoiceFactory.create(subtotal=100)
        response = self.client.post(
            f"/api/invoices/{fixed.pk}/services/",
            {"title": "More"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["path", "invoice_id"],
                    "msg": "Only services invoices have services.",
                }
            ],
        )

    def test_services_delete_service_period(self):
        """Deleting a service returns the consequences which the web
        interface shows as messages"""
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
        self.client.force_login(invoice.owned_by)

        service = invoice.services.get(project_service=late)
        response = self.client.delete(f"/api/invoices/services/{service.pk}/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["project_service_id"], late.pk)
        self.assertEqual(
            response.json()["warnings"],
            [
                (
                    "The logged hours and costs of this invoice now cover the service"
                    f" period {local_date_format(in_days(-20))} - "
                    f"{local_date_format(in_days(-20))}. Update the invoice's service"
                    " period if necessary."
                )
            ],
        )
        self.assertFalse(
            late.loggedhours.filter(invoice_service__isnull=False).exists()
        )
