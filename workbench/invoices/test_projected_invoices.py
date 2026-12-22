import datetime as dt
import types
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
from workbench.accounts.models import User
from workbench.invoices.models import Invoice
from workbench.invoices.tasks import send_unsent_projected_invoices_reminders
from workbench.offers.models import Offer
from workbench.projects.models import BudgetTransfer
from workbench.reporting.key_data import projected_gross_margin
from workbench.reporting.models import FreezeDate
from workbench.tools.testing import html_mail
from workbench.tools.validation import in_days


class ProjectedInvoicesTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_admin(self):
        """The admin has the same rules"""
        admin = factories.UserFactory.create(is_admin=True)
        self.client.force_login(admin)
        project = factories.ProjectFactory.create(closed_on=dt.date.today())
        FreezeDate.objects.create(up_to=in_days(-10))
        with override_settings(
            WORKBENCH=types.SimpleNamespace(
                **vars(settings.WORKBENCH) | {"READ_WRITE_ADMIN": True}
            )
        ):
            response = self.client.post(
                "/admin/invoices/projectedinvoice/add/",
                {
                    "project": project.pk,
                    "invoiced_on": in_days(-20).isoformat(),
                    "gross_margin": 100,
                },
            )
            self.assertEqual(
                set(response.context["adminform"].form.errors),
                {"project", "invoiced_on"},
            )
            # Existing ones stay editable
            old = factories.ProjectedInvoiceFactory.create(
                project=project, invoiced_on=in_days(-20), gross_margin=100
            )
            response = self.client.post(
                f"/admin/invoices/projectedinvoice/{old.pk}/change/",
                {
                    "project": project.pk,
                    "invoiced_on": in_days(-20).isoformat(),
                    "gross_margin": 100,
                    "description": "Corrected",
                },
            )
            self.assertEqual(response.status_code, 302)
            # but aren't moved to closed projects
            other = factories.ProjectedInvoiceFactory.create(
                project=factories.ProjectFactory.create(), invoiced_on=in_days(20)
            )
            response = self.client.post(
                f"/admin/invoices/projectedinvoice/{other.pk}/change/",
                {
                    "project": project.pk,
                    "invoiced_on": in_days(20).isoformat(),
                    "gross_margin": 100,
                },
            )
            self.assertEqual(
                set(response.context["adminform"].form.errors), {"project"}
            )

    @travel("2021-11-30")
    @override_settings(FEATURES={FEATURES.PRODUCTIVITY: F.USER})
    def test_projected_invoices(self):
        """Functionality around projected gross margin and reminder mails,
        replies reach the people with the productivity feature"""
        obj = factories.ProjectedInvoiceFactory.create(gross_margin=Decimal(1000))
        manager = factories.UserFactory.create(_features=[FEATURES.PRODUCTIVITY])
        factories.UserFactory.create(_features=[FEATURES.PRODUCTIVITY], is_active=False)
        pgm = projected_gross_margin()

        self.assertEqual(pgm["monthly_overall"][(2021, 11)], Decimal(1000))
        self.assertEqual(
            pgm["projects"],
            [
                {
                    "delta": Decimal("1000.00"),
                    "gross_margin": Decimal("0.00"),
                    "monthly": {(2021, 11): Decimal("1000.00")},
                    "project": obj.project,
                    "projected": [obj],
                    "projected_total": Decimal("1000.00"),
                }
            ],
        )

        send_unsent_projected_invoices_reminders()
        self.assertEqual(len(mail.outbox), 0)

        with travel("2021-12-01"):
            send_unsent_projected_invoices_reminders()
        self.assertEqual(len(mail.outbox), 0)

        with travel("2021-11-28"):
            send_unsent_projected_invoices_reminders()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [obj.project.owned_by.email])
        self.assertEqual(mail.outbox[0].reply_to, [manager.email])
        self.assertIn(obj.project.get_absolute_url(), html_mail(mail.outbox[0]))

    @travel("2021-11-28")
    def test_failing_reminder_mail(self):
        """A failing mail doesn't keep the other owners from their reminders,
        the task fails afterwards"""
        failed = factories.ProjectedInvoiceFactory.create(
            invoiced_on=dt.date(2021, 11, 15), gross_margin=1000
        )
        sent = factories.ProjectedInvoiceFactory.create(
            invoiced_on=dt.date(2021, 11, 15), gross_margin=1000
        )
        send = EmailMessage.send

        def fail_for_failed(message, *args, **kwargs):
            if message.to == [failed.project.owned_by.email]:
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            mock.patch.object(EmailMessage, "send", fail_for_failed),
            self.assertRaises(OSError),
        ):
            send_unsent_projected_invoices_reminders()
        self.assertEqual([m.to for m in mail.outbox], [[sent.project.owned_by.email]])

    @travel("2021-11-28")
    @override_settings(
        FEATURES={FEATURES.BOOKKEEPING: F.USER, FEATURES.CONTROLLING: F.USER}
    )
    def test_unsent_projected_invoices_of_owners_who_left(self):
        """Reminders of owners who left go to the people with bookkeeping"""
        project = factories.ProjectFactory.create(
            owned_by=factories.UserFactory.create(is_active=False)
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=dt.date(2021, 11, 15), gross_margin=1000
        )
        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        factories.UserFactory.create(_features=[FEATURES.CONTROLLING])
        send_unsent_projected_invoices_reminders()
        self.assertEqual([m.to for m in mail.outbox], [[bookkeeping.email]])

    @travel("2021-11-28")
    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_unsent_projected_invoices_of_owners_who_left_without_bookkeeping(self):
        """Without people with bookkeeping, reminders of owners who left go
        to the admins, who are told why in their language; admins receiving
        only their own projects aren't"""
        admin = factories.UserFactory.create(is_admin=True, language="de")
        own = factories.ProjectedInvoiceFactory.create(
            project=factories.ProjectFactory.create(owned_by=admin),
            invoiced_on=dt.date(2021, 11, 15),
            gross_margin=1000,
        )
        send_unsent_projected_invoices_reminders()
        self.assertEqual([m.to for m in mail.outbox], [[admin.email]])
        self.assertNotIn("Buchhaltung", mail.outbox[0].body)

        own.delete()
        project = factories.ProjectFactory.create(
            owned_by=factories.UserFactory.create(is_active=False)
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=dt.date(2021, 11, 15), gross_margin=1000
        )
        send_unsent_projected_invoices_reminders()
        self.assertEqual([m.to for m in mail.outbox[1:]], [[admin.email]])
        self.assertIn("niemand das Feature Buchhaltung", mail.outbox[1].body)

    @travel("2021-11-28")
    def test_unsent_projected_invoices_up_to_the_month_end(self):
        """Invoices dated up to the month end the reminder is about fulfil
        its projections, also when they're dated after today"""
        project = factories.ProjectFactory.create()
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=dt.date(2021, 11, 15), gross_margin=1000
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            invoiced_on=dt.date(2021, 11, 30),
            due_on=dt.date(2021, 12, 30),
            status=Invoice.SENT,
            subtotal=1000,
        )
        send_unsent_projected_invoices_reminders()
        self.assertEqual(len(mail.outbox), 0)

    def test_projected_invoices_form(self):
        """Projected invoices aren't added to closed projects nor dated on or
        before the freeze date; existing ones can still be changed"""
        project = factories.ProjectFactory.create()
        FreezeDate.objects.create(up_to=in_days(-30))
        self.client.force_login(project.owned_by)
        url = project.urls["projected_invoices"]

        def post(*rows, initial=0):
            data = {
                "projected_invoices-TOTAL_FORMS": len(rows),
                "projected_invoices-INITIAL_FORMS": initial,
            }
            for index, row in enumerate(rows):
                data |= {f"projected_invoices-{index}-{k}": v for k, v in row.items()}
            return self.client.post(url, data)

        response = post({"invoiced_on": in_days(-30), "gross_margin": 1000})
        self.assertContains(response, "or earlier anymore")
        response = post({"invoiced_on": in_days(-29), "gross_margin": 1000})
        self.assertRedirects(response, project.urls["detail"])
        pi = project.projected_invoices.get()

        project.closed_on = dt.date.today()
        project.save()
        response = post(
            {"id": pi.pk, "invoiced_on": in_days(-29), "gross_margin": 500},
            {"invoiced_on": in_days(10), "gross_margin": 1000},
            initial=1,
        )
        self.assertContains(response, "This project is already closed.")
        response = post(
            {"id": pi.pk, "invoiced_on": in_days(-29), "gross_margin": 500},
            initial=1,
        )
        self.assertRedirects(response, project.urls["detail"])
        pi.refresh_from_db()
        self.assertEqual(pi.gross_margin, 500)

    def test_logged_third_party_costs_reduce_invoiced_gross_margin(self):
        """Logged third party costs exceeding those on invoices are deducted"""
        service = factories.ServiceFactory.create()
        project = service.project
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(1000)
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            subtotal=1000,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service, cost=300, third_party_costs=300
        )

        [row] = projected_gross_margin()["projects"]
        self.assertEqual(row["gross_margin"], 700)
        self.assertEqual(row["delta"], 300)

    @travel("2021-11-30")
    def test_third_party_costs_logged_after_the_last_invoice(self):
        """Third party costs logged after the last invoice will be invoiced
        with the next one, they don't make earlier projections overdue"""
        service = factories.ServiceFactory.create()
        project = service.project
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=1000, invoiced_on="2021-09-30"
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=500, invoiced_on="2021-12-31"
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            invoiced_on="2021-09-30",
            subtotal=1100,
            third_party_costs=100,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service,
            rendered_on="2021-09-15",
            cost=100,
            third_party_costs=100,
        )
        factories.LoggedCostFactory.create(
            service=service,
            rendered_on="2021-10-15",
            cost=300,
            third_party_costs=300,
        )

        [row] = projected_gross_margin()["projects"]
        self.assertEqual(row["gross_margin"], 1000)
        self.assertEqual(row["monthly"], {(2021, 12): 500})

    @travel("2021-11-28")
    def test_reminder_explains_delta(self):
        """The reminder mail explains how the delta comes about"""
        service = factories.ServiceFactory.create()
        project = service.project
        factories.ProjectedInvoiceFactory.create(
            project=project,
            gross_margin=Decimal(1000),
            invoiced_on="2021-11-15",
        )
        factories.ProjectedInvoiceFactory.create(
            project=project,
            gross_margin=Decimal(500),
            invoiced_on="2022-01-15",
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            subtotal=1000,
            third_party_costs=100,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service, cost=300, third_party_costs=300
        )

        # German like the texts below, the mail is in its recipient's language
        User.objects.filter(pk=project.owned_by_id).update(language="de")
        send_unsent_projected_invoices_reminders()
        [message] = mail.outbox
        self.assertIn("Geplanter bereinigter Umsatz gesamt: 1’500.00", message.body)
        self.assertIn(
            "Geplanter bereinigter Umsatz bis 30.11.2021: 1’000.00", message.body
        )
        self.assertIn("Verrechnet exkl. MwSt.: 1’000.00", message.body)
        self.assertIn(
            "Fremdkosten: 300.00 (auf Rechnungen: 100.00, erfasst: 300.00)",
            message.body,
        )
        self.assertIn("Verrechneter bereinigter Umsatz: 700.00", message.body)
        self.assertIn("Delta: 300.00", message.body)

        # Third party costs exceeding the invoiced amount
        factories.LoggedCostFactory.create(
            service=service, cost=1200, third_party_costs=1200
        )
        mail.outbox.clear()
        send_unsent_projected_invoices_reminders()
        [message] = mail.outbox
        self.assertIn(
            "Fremdkosten: 1’500.00 (auf Rechnungen: 100.00, erfasst: 1’500.00)",
            message.body,
        )
        self.assertIn("Verrechneter bereinigter Umsatz: 0.00", message.body)

    def test_projected_warning_third_party_costs(self):
        """Projected invoices are compared to the gross margin of services"""
        service = factories.ServiceFactory.create(
            cost=Decimal(10000), third_party_costs=Decimal(5000)
        )
        project = service.project
        pi = factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(5000)
        )
        self.client.force_login(project.owned_by)

        def projected_warning():
            response = self.client.get(project.get_absolute_url())
            return response.context["projected_warning"]

        self.assertIsNone(projected_warning())

        pi.gross_margin = Decimal(2000)
        pi.save()
        self.assertEqual(projected_warning(), "incomplete")
        response = self.client.get(project.get_absolute_url())
        self.assertRegex(
            response.content.decode(),
            r"\(10’000.00\s+&minus; 5’000.00\s+third party costs\)",
        )

        self.assertRegex(
            response.content.decode(),
            r"budgeted work and costs without third party costs:\s+5’000.00",
        )

        pi.gross_margin = Decimal(6000)
        pi.save()
        self.assertEqual(projected_warning(), "exceeds_service_cost")
        response = self.client.get(project.get_absolute_url())
        self.assertContains(
            response, "Projected invoices exceed the budgeted work and costs"
        )

    def test_projected_warning_budget_retainer(self):
        """Projected invoices of projects with budget retainers are compared
        to what has been sold, how much has been released doesn't matter"""
        retainer = factories.OfferFactory.create(
            status=Offer.ACCEPTED, is_budget_retainer=True
        )
        project = retainer.project
        factories.ServiceFactory.create(
            project=project, offer=retainer, cost=Decimal(20000)
        )
        retainer.save()
        pi = factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(20000)
        )
        self.client.force_login(project.owned_by)

        def projected_warning():
            response = self.client.get(project.get_absolute_url())
            return response.context["projected_warning"]

        # Nothing released yet
        self.assertIsNone(projected_warning())
        factories.ServiceFactory.create(project=project, cost=Decimal(2000))
        self.assertIsNone(projected_warning())

        pi.gross_margin = Decimal(10000)
        pi.save()
        self.assertEqual(projected_warning(), "incomplete")
        response = self.client.get(project.get_absolute_url())
        self.assertRegex(
            response.content.decode(),
            r"accepted offers gross margin:\s+20’000.00",
        )

        pi.gross_margin = Decimal(25000)
        pi.save()
        self.assertEqual(projected_warning(), "exceeds_service_cost")
        response = self.client.get(project.get_absolute_url())
        self.assertContains(response, "Projected invoices exceed what has been sold")

    def test_projected_warning_invoiced_surplus(self):
        """Projected invoices may exceed the budgeted work by what has been
        invoiced beyond it"""
        offer = factories.OfferFactory.create(status=Offer.ACCEPTED)
        project = offer.project
        factories.ServiceFactory.create(
            project=project, offer=offer, cost=Decimal(1000)
        )
        offer.save()
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            subtotal=1500,
            status=Invoice.SENT,
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(1500)
        )
        self.client.force_login(project.owned_by)
        response = self.client.get(project.get_absolute_url())
        self.assertIsNone(response.context["projected_warning"])

    def test_projected_warning_discount(self):
        """Projected invoices are compared to the gross margin after discounts"""
        offer = factories.OfferFactory.create(status=Offer.ACCEPTED)
        factories.ServiceFactory.create(
            project=offer.project, offer=offer, cost=Decimal(20000)
        )
        offer.discount = Decimal(2000)
        offer.save()
        pi = factories.ProjectedInvoiceFactory.create(
            project=offer.project, gross_margin=Decimal(18000)
        )
        self.client.force_login(offer.project.owned_by)

        response = self.client.get(offer.project.get_absolute_url())
        self.assertIsNone(response.context["projected_warning"])

        pi.gross_margin = Decimal(16000)
        pi.save()
        response = self.client.get(offer.project.get_absolute_url())
        self.assertEqual(response.context["projected_warning"], "incomplete")
        self.assertRegex(
            response.content.decode(), r"\(20’000.00\s+&minus; 2’000.00\s+discount\)"
        )

    def test_projected_warning_unbudgeted_third_party_costs(self):
        """Logged work without budget is compared as gross margin with the
        invoiced gross margin and the projections"""
        project = factories.ProjectFactory.create()
        factories.LoggedCostFactory.create(
            service__project=project, cost=5000, third_party_costs=4500
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            invoiced_on=in_days(0),
            due_on=in_days(30),
            subtotal=5000,
            third_party_costs=4500,
            status=Invoice.SENT,
        )
        factories.ProjectedInvoiceFactory.create(project=project, gross_margin=500)
        self.client.force_login(project.owned_by)
        response = self.client.get(project.get_absolute_url())
        self.assertIsNone(response.context["projected_warning"])

    def test_projected_warning_budget_transfers(self):
        """Budget transferred in covers work like invoices, projections on
        top would count it twice; transfers out leave less"""
        source = factories.ProjectFactory.create()
        project = factories.ProjectFactory.create()
        transfer = BudgetTransfer.objects.create(
            from_project=source,
            to_project=project,
            title="Budget",
            amount=Decimal(5000),
            created_by=project.owned_by,
        )
        self.client.force_login(project.owned_by)

        def projected_warning(project):
            response = self.client.get(project.get_absolute_url())
            return response.context["projected_warning"]

        # Unbudgeted work
        factories.LoggedCostFactory.create(service__project=project, cost=Decimal(5000))
        self.assertIsNone(projected_warning(project))
        factories.LoggedCostFactory.create(service__project=source, cost=5000)
        self.assertEqual(projected_warning(source), "no_projected_unbudgeted")
        response = self.client.get(source.get_absolute_url())
        self.assertRegex(response.content.decode(), r"Budget transfers:\s+-5’000.00")

        # Budgeted work
        factories.ServiceFactory.create(project=project, cost=Decimal(5000))
        self.assertIsNone(projected_warning(project))
        transfer.amount = Decimal(2000)
        transfer.save()
        self.assertEqual(projected_warning(project), "no_projected")
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(3000)
        )
        self.assertIsNone(projected_warning(project))
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(2000)
        )
        self.assertEqual(projected_warning(project), "exceeds_service_cost")
        response = self.client.get(project.get_absolute_url())
        self.assertRegex(response.content.decode(), r"budget transfers:\s+2’000.00")
