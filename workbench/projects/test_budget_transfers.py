import datetime as dt
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.invoices.models import Invoice
from workbench.logbook.models import LoggedHours
from workbench.offers.models import Offer
from workbench.projects.models import BudgetTransfer
from workbench.reporting.cash_data_api import cash_data
from workbench.reporting.models import Accruals
from workbench.reporting.project_budget_statistics import project_budget_statistics
from workbench.reporting.squeeze import project_gross_margin, squeeze_data
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, messages
from workbench.tools.validation import in_days


class BudgetTransferTest(TestCase):
    """
    The scenario: a campaign website project is invoiced and closed, and part of
    its budget was reserved for a later re-conception which happens on a new
    project. Closed projects cannot be reopened, so the hours land on a project
    without revenue.
    """

    def setUp(self):
        deactivate_all()

    def campaign_project(self, *, user, invoiced, hours):
        """A closed project with an invoice and some logged hours."""
        project = factories.ProjectFactory.create(owned_by=user)
        service = factories.ServiceFactory.create(
            project=project, effort_rate=100, effort_type="Any"
        )
        factories.LoggedHoursFactory.create(
            service=service, rendered_by=user, created_by=user, hours=hours
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            owned_by=user,
            type=Invoice.FIXED,
            subtotal=invoiced,
            status=Invoice.PAID,
            invoiced_on=in_days(-30),
            due_on=in_days(-15),
            closed_on=in_days(-10),
        )
        project.closed_on = dt.date.today()
        project.save()
        return project

    def reconception_project(self, *, user, hours):
        """An open project with hours but no revenue of its own."""
        project = factories.ProjectFactory.create(owned_by=user)
        service = factories.ServiceFactory.create(
            project=project, effort_rate=100, effort_type="Any"
        )
        factories.LoggedHoursFactory.create(
            service=service, rendered_by=user, created_by=user, hours=hours
        )
        return project

    def test_rates_without_a_transfer(self):
        """Without a transfer the source looks great and the target worthless"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        target = self.reconception_project(user=user, hours=40)

        self.assertEqual(project_gross_margin(source)["rate"], Decimal(300))
        self.assertEqual(project_gross_margin(target)["rate"], Decimal(0))

    def test_transfer_moves_the_rate_along(self):
        """Moving budget puts the money next to the hours it paid for"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        target = self.reconception_project(user=user, hours=40)

        BudgetTransfer.objects.create(
            from_project=source,
            to_project=target,
            title="Re-Konzeption",
            amount=Decimal(8000),
            created_by=user,
        )

        self.assertEqual(project_gross_margin(source)["rate"], Decimal(100))
        self.assertEqual(project_gross_margin(target)["rate"], Decimal(200))

    def test_reserving_without_a_target_already_helps(self):
        """Budget leaves the source even before a target project exists"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)

        transfer = BudgetTransfer.objects.create(
            from_project=source,
            title="Reserved for the re-conception",
            amount=Decimal(8000),
            created_by=user,
        )
        self.assertTrue(transfer.is_reserved)
        self.assertIn(transfer, BudgetTransfer.objects.reserved())

        # 12'000 - 8'000 reserved over its own 40 hours.
        self.assertEqual(project_gross_margin(source)["rate"], Decimal(100))

    def test_squeeze_report_agrees(self):
        """The squeeze report attributes the moved margin to the later project"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        target = self.reconception_project(user=user, hours=40)
        BudgetTransfer.objects.create(
            from_project=source,
            to_project=target,
            title="Re-Konzeption",
            amount=Decimal(8000),
            created_by=user,
        )

        data = squeeze_data([in_days(-7), in_days(7)])
        by_project = {row["project"]: row for row in data["projects"]}
        self.assertEqual(by_project[source]["gross_margin"], Decimal(4000))
        self.assertEqual(by_project[target]["gross_margin"], Decimal(8000))
        self.assertEqual(by_project[source]["rate"], Decimal(100))
        self.assertEqual(by_project[target]["rate"], Decimal(200))

    def test_project_budget_statistics_follows(self):
        """The moved budget changes the cost cap on both projects"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        target = self.reconception_project(user=user, hours=40)
        offer = factories.OfferFactory.create(
            project=source, status=factories.Offer.ACCEPTED
        )
        factories.ServiceFactory.create(
            project=source, offer=offer, cost=Decimal(12000)
        )
        offer.save()

        before = {
            s["project"]: s["sold"]
            for s in project_budget_statistics([source, target])["statistics"]
        }
        self.assertEqual(before[source], Decimal(12000))
        self.assertEqual(before[target], Decimal(0))

        BudgetTransfer.objects.create(
            from_project=source,
            to_project=target,
            title="Re-Konzeption",
            amount=Decimal(8000),
            created_by=user,
        )

        after = {
            s["project"]: s["sold"]
            for s in project_budget_statistics([source, target])["statistics"]
        }
        self.assertEqual(after[source], Decimal(4000))
        self.assertEqual(after[target], Decimal(8000))

    def test_delta_counts_transfers(self):
        """The invoices were sent on the source project, the target project's
        work is covered by them: neither is an accrual nor work not invoiced"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(10000), hours=60)
        source.closed_on = None
        source.save()
        target = self.reconception_project(user=user, hours=40)

        def deltas():
            return {
                s["project"]: (s["delta"], s["transferred"])
                for s in project_budget_statistics([source, target])["statistics"]
            }

        self.assertEqual(deltas(), {source: (-4000, 0), target: (4000, 0)})

        # Reserved budget stays an accrual on the source project until the
        # work is done somewhere
        transfer = BudgetTransfer.objects.create(
            from_project=source,
            title="Re-Konzeption",
            amount=Decimal(4000),
            created_by=user,
        )
        self.assertEqual(deltas(), {source: (-4000, 0), target: (4000, 0)})

        transfer.to_project = target
        transfer.save()
        self.assertEqual(deltas(), {source: (0, -4000), target: (0, 4000)})
        self.assertEqual(Accruals.objects.accruals(dt.date.today()), 0)
        self.assertEqual(
            cash_data(dt.date.today())["work_not_invoiced"]["total_excl_tax"], 0
        )

        self.client.force_login(user)
        response = self.client.get("/api/reports/budget/")
        rows = {row["project"]["id"]: row for row in response.json()["projects"]}
        self.assertEqual(
            (rows[source.id]["delta"], rows[source.id]["transferred"]),
            ("0.00", "-4000.00"),
        )
        self.assertEqual(
            (rows[target.id]["delta"], rows[target.id]["transferred"]),
            ("0.00", "4000.00"),
        )
        # The web table shows them below the delta
        response = self.client.get("/report/project-budget-statistics/")
        self.assertContains(response, "Budget transfers +4’000.00", html=False)

        # Transfers count from the day they were created
        LoggedHours.objects.update(rendered_on=in_days(-10))
        transfer.created_at = timezone.now() - dt.timedelta(days=3)
        transfer.save()
        for days, expected in [(-4, 4000), (-3, 0)]:
            statistics = project_budget_statistics(
                [source, target], cutoff_date=in_days(days)
            )["statistics"]
            self.assertEqual(
                {s["project"]: s["delta"] for s in statistics},
                {source: -expected, target: expected},
            )

    def test_delta_beyond_offers_counts_transfers(self):
        """Work beyond the budget left after a transfer is beyond the offers"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(10000), hours=120)
        source.closed_on = None
        source.save()
        offer = factories.OfferFactory.create(
            project=source, status=factories.Offer.ACCEPTED
        )
        factories.ServiceFactory.create(
            project=source, offer=offer, cost=Decimal(10000)
        )
        offer.save()
        target = factories.ProjectFactory.create(owned_by=user)
        BudgetTransfer.objects.create(
            from_project=source,
            to_project=target,
            title="Re-Konzeption",
            amount=Decimal(4000),
            created_by=user,
        )

        overall = project_budget_statistics([source])["overall"]
        self.assertEqual(overall["delta_positive"], 6000)
        self.assertEqual(overall["delta_beyond_offer"], 6000)

    def test_delta_beyond_offers_when_the_whole_offer_is_transferred(self):
        """Transferring exactly the accepted offers' total away leaves nothing
        sold, all work on the source is beyond the offers"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(10000), hours=120)
        source.closed_on = None
        source.save()
        offer = factories.OfferFactory.create(
            project=source, status=factories.Offer.ACCEPTED
        )
        factories.ServiceFactory.create(
            project=source, offer=offer, cost=Decimal(10000)
        )
        offer.save()
        BudgetTransfer.objects.create(
            from_project=source,
            to_project=factories.ProjectFactory.create(owned_by=user),
            title="Re-Konzeption",
            amount=Decimal(10000),
            created_by=user,
        )

        overall = project_budget_statistics([source])["overall"]
        self.assertEqual(overall["sold"], 0)
        self.assertEqual(overall["delta_positive"], 12000)
        self.assertEqual(overall["delta_beyond_offer"], 12000)

    def test_no_invoices_filter_leaves_out_covered_targets(self):
        """Projects whose work is covered by incoming budget transfers have
        nothing to invoice"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(10000), hours=20)
        covered = self.reconception_project(user=user, hours=40)
        partly = self.reconception_project(user=user, hours=40)
        plain = self.reconception_project(user=user, hours=10)
        for target, amount in [(covered, 4000), (partly, 3000)]:
            BudgetTransfer.objects.create(
                from_project=source,
                to_project=target,
                title="Re-Konzeption",
                amount=Decimal(amount),
                created_by=user,
            )

        self.client.force_login(user)
        response = self.client.get("/api/reports/budget/", {"filter": "no-invoices"})
        self.assertEqual(
            {row["project"]["id"] for row in response.json()["projects"]},
            {partly.id, plain.id},
        )

    def test_cannot_move_budget_to_the_same_project(self):
        """Moving budget onto its own project is rejected"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user)
        transfer = BudgetTransfer(
            from_project=project,
            to_project=project,
            title="Nonsense",
            amount=Decimal(100),
            created_by=user,
        )
        with self.assertRaises(ValidationError) as cm:
            transfer.clean_fields()
        self.assertIn("to_project", cm.exception.error_dict)

    def test_crud_from_the_project_page(self):
        """Transfers are created, edited and deleted from the source project"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        target = self.reconception_project(user=user, hours=40)
        self.client.force_login(user)

        # The project page opens these with data-modal, so the form views
        # have to answer with modal markup and not with a whole page.
        response = self.client.get(source.urls["createbudgettransfer"], headers=MODAL)
        self.assertContains(response, "Available: 12’000.00.")
        self.assertContains(response, '<div class="modal-dialog')
        self.assertNotContains(response, "<!DOCTYPE html>")

        # Reserve first, without naming a target project. The project has no
        # accepted offers (invoiced with a fixed amount), which is a warning.
        response = self.client.post(
            source.urls["createbudgettransfer"],
            {
                "modal-title": "Re-Konzeption",
                "modal-amount": "8000",
                "modal-notes": "",
                WarningsForm.ignore_warnings_id: "budget-transfer-beyond-offers",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        transfer = BudgetTransfer.objects.get()
        self.assertTrue(transfer.is_reserved)

        response = self.client.get(source.get_absolute_url(), headers=MODAL)
        self.assertContains(response, "reserved, no target project yet")
        self.assertContains(response, "8’000.00")

        # Later on, point it at the project which does the work.
        response = self.client.post(
            transfer.urls["update"],
            {
                "modal-to_project": target.pk,
                "modal-title": "Re-Konzeption",
                "modal-amount": "8000",
                "modal-notes": "",
                WarningsForm.ignore_warnings_id: "budget-transfer-beyond-offers",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        transfer.refresh_from_db()
        self.assertEqual(transfer.to_project, target)

        response = self.client.get(target.get_absolute_url(), headers=MODAL)
        self.assertContains(response, "Re-Konzeption")

        for url in (transfer.urls["update"], transfer.urls["delete"]):
            response = self.client.get(url, headers=MODAL)
            self.assertContains(response, '<div class="modal-dialog')
            self.assertNotContains(response, "<!DOCTYPE html>")

        # Deleting happens from inside the edit modal, and the row itself is
        # what opens that modal.
        response = self.client.get(transfer.urls["update"], headers=MODAL)
        self.assertContains(response, transfer.urls["delete"])
        response = self.client.get(source.urls["createbudgettransfer"], headers=MODAL)
        self.assertNotContains(response, "budget-transfer/")

        response = self.client.get(source.get_absolute_url(), headers=MODAL)
        self.assertContains(response, transfer.urls["update"])
        self.assertContains(response, "stretched-link")

        response = self.client.post(
            transfer.urls["delete"],
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(BudgetTransfer.objects.count(), 0)

    def test_warns_when_moving_more_than_the_project_has(self):
        """Emptying a project's budget (its gross margin) past zero has to be
        confirmed"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        factories.LoggedCostFactory.create(
            service=source.services.get(), cost=8000, third_party_costs=8000
        )
        self.client.force_login(user)

        response = self.client.post(
            source.urls["createbudgettransfer"],
            {
                "modal-title": "Too much",
                "modal-amount": "10000",
                "modal-notes": "",
            },
            headers=MODAL,
        )
        self.assertContains(response, "budget-transfer-too-large")
        self.assertEqual(BudgetTransfer.objects.count(), 0)

        response = self.client.post(
            source.urls["createbudgettransfer"],
            {
                "modal-title": "Too much",
                "modal-amount": "10000",
                "modal-notes": "",
                WarningsForm.ignore_warnings_id: (
                    "budget-transfer-too-large budget-transfer-beyond-offers"
                ),
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_only_invoiced_budget_moves(self):
        """Only what has been invoiced can be transferred, else projects
        could transfer budget they never had"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(1000), hours=4)
        self.client.force_login(user)

        def transfer(amount):
            return self.client.post(
                source.urls["createbudgettransfer"],
                {
                    "modal-title": "Later",
                    "modal-amount": str(amount),
                    "modal-notes": "",
                    WarningsForm.ignore_warnings_id: (
                        "budget-transfer-too-large budget-transfer-beyond-offers"
                    ),
                },
                headers=MODAL,
            )

        message = "has been invoiced on"
        self.assertContains(transfer(1200), message)
        self.assertEqual(transfer(600).headers.get("HX-Refresh"), "true")
        self.assertContains(transfer(500), message)

    def test_positive_amounts(self):
        """Transfers move positive amounts"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(1000), hours=4)
        self.client.force_login(user)
        for amount in ["-500", "0"]:
            with self.subTest(amount=amount):
                response = self.client.post(
                    source.urls["createbudgettransfer"],
                    {"modal-title": "Back", "modal-amount": amount, "modal-notes": ""},
                    headers=MODAL,
                )
                self.assertEqual(response.status_code, 200)
        self.assertFalse(BudgetTransfer.objects.exists())

    def test_no_chains(self):
        """Budget transferred to a project isn't transferred further, and
        projects transferring budget away don't receive any"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(1000), hours=4)
        middle = self.campaign_project(user=user, invoiced=Decimal(1000), hours=4)
        target = factories.ProjectFactory.create(owned_by=user)
        BudgetTransfer.objects.create(
            from_project=source,
            to_project=middle,
            title="First",
            amount=500,
            created_by=user,
        )
        self.client.force_login(user)
        message = "can't be chained"

        def transfer(project, **data):
            return self.client.post(
                f"/api/projects/{project.pk}/budget-transfers/"
                "?ignore_warnings=budget-transfer-beyond-offers",
                {"title": "Next", "amount": 100} | data,
                content_type="application/json",
            )

        response = transfer(middle, to_project=target.pk)
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn(message, response.json()["detail"][0]["msg"])
        giver = factories.ProjectFactory.create(owned_by=user)
        BudgetTransfer.objects.create(
            from_project=giver, title="Reserved", amount=100, created_by=user
        )
        response = transfer(target, to_project=giver.pk)
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn(message, response.json()["detail"][-1]["msg"])

    def test_hidden_without_controlling(self):
        """The project page shows transfers only to people who may open them"""
        user = factories.UserFactory.create()
        source, target = factories.ProjectFactory.create_batch(2, owned_by=user)
        BudgetTransfer.objects.create(
            from_project=source,
            to_project=target,
            title="Rest of the website",
            amount=5000,
            created_by=user,
        )
        self.client.force_login(user)
        for project in [source, target]:
            with self.subTest(project=project.pk):
                url = project.get_absolute_url()
                self.assertContains(self.client.get(url), "Rest of the website")
                with override_settings(FEATURES={FEATURES.CONTROLLING: F.NEVER}):
                    self.assertNotContains(self.client.get(url), "Rest of the website")

    def test_transferred_budget_stays_covered(self):
        """Cancelling the invoice of a project whose budget has been
        transferred away is refused, lower or delete the transfer first"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(1000), hours=4)
        transfer = BudgetTransfer.objects.create(
            from_project=source,
            to_project=factories.ProjectFactory.create(owned_by=user),
            title="First",
            amount=1000,
            created_by=user,
        )
        self.client.force_login(user)
        invoice = source.invoices.get()

        def cancel():
            return self.client.patch(
                f"/api/invoices/{invoice.pk}/"
                "?ignore_warnings=maybe-unintentional-invoice-change"
                "&ignore_warnings=status-unexpected"
                "&ignore_warnings=status-change-but-already-closed",
                {
                    "status": "canceled",
                    "payment_notice": "Wrong customer",
                    "postal_address": "Beispiel AG\nMusterweg 1\n8000 Zürich",
                },
                content_type="application/json",
            )

        response = cancel()
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("has been transferred", response.json()["detail"][0]["msg"])

        # The settle and send modals check it too
        headers = MODAL
        Invoice.objects.filter(pk=invoice.pk).update(status=Invoice.SENT)
        response = self.client.post(
            invoice.urls["settle"],
            {"modal-status": Invoice.CANCELED, "modal-payment_notice": "Wrong"},
            headers=headers,
        )
        self.assertContains(response, "has been transferred")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)

        credit = factories.InvoiceFactory.create(
            project=source,
            customer=source.customer,
            contact=source.contact,
            owned_by=user,
            type=Invoice.CREDIT,
            subtotal=-400,
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        response = self.client.post(
            credit.urls["send"],
            {
                "modal-email": "contact@example.com",
                "modal-invoiced_on": dt.date.today().isoformat(),
                "modal-due_on": in_days(15).isoformat(),
                "modal-subject": "Gutschrift",
                "modal-body": "Anbei die Gutschrift.",
            },
            headers=headers,
        )
        self.assertContains(response, "has been transferred")
        credit.refresh_from_db()
        self.assertEqual(credit.status, Invoice.IN_PREPARATION)
        # The invoice form shows credits positive, the check too
        response = self.client.patch(
            f"/api/invoices/{credit.pk}/",
            {
                "status": "sent",
                "invoiced_on": dt.date.today().isoformat(),
                "due_on": in_days(15).isoformat(),
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("has been transferred", response.json()["detail"][0]["msg"])
        # Allowed while what has been invoiced still covers the transfers
        transfer.amount = 600
        transfer.save()
        response = self.client.patch(
            f"/api/invoices/{credit.pk}/",
            {
                "status": "sent",
                "invoiced_on": dt.date.today().isoformat(),
                "due_on": in_days(15).isoformat(),
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        credit.delete()

        transfer.delete()
        self.assertEqual(cancel().status_code, 200)

    def test_warns_about_invoices_dated_later(self):
        """Budget backed by invoices dated after today warns: until then the
        budget statistics count it as work not invoiced"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(1000), hours=0)
        later = factories.InvoiceFactory.create(
            project=source,
            customer=source.customer,
            contact=source.contact,
            owned_by=user,
            type=Invoice.FIXED,
            subtotal=1000,
            status=Invoice.SENT,
            invoiced_on=in_days(10),
            due_on=in_days(40),
        )
        target = self.reconception_project(user=user, hours=10)
        self.client.force_login(user)

        def post(amount):
            return self.client.post(
                source.urls["createbudgettransfer"],
                {
                    "modal-to_project": target.pk,
                    "modal-title": "Reconception",
                    "modal-amount": amount,
                    "modal-notes": "",
                    WarningsForm.ignore_warnings_id: "budget-transfer-beyond-offers",
                },
                headers=MODAL,
            )

        response = post("1500")
        self.assertContains(response, "invoices-dated-later")
        self.assertContains(response, later.code)
        self.assertFalse(BudgetTransfer.objects.exists())
        response = post("900")
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_no_transfers_to_closed_projects(self):
        """Budget doesn't move to closed projects, transfers to projects
        closed later stay changeable"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        closed = factories.ProjectFactory.create(closed_on=in_days(-100))
        self.client.force_login(user)
        data = {
            "modal-to_project": closed.pk,
            "modal-title": "Too late",
            "modal-amount": "100",
            "modal-notes": "",
            WarningsForm.ignore_warnings_id: "budget-transfer-beyond-offers",
        }

        response = self.client.post(
            source.urls["createbudgettransfer"],
            data,
            headers=MODAL,
        )
        self.assertContains(response, "This project is already closed.")
        self.assertFalse(BudgetTransfer.objects.exists())

        transfer = BudgetTransfer.objects.create(
            from_project=source,
            to_project=closed,
            title="Earlier",
            amount=100,
            created_by=user,
        )
        response = self.client.post(
            transfer.urls["update"],
            data | {"modal-title": "Changed"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_warns_when_changing_to_more_than_the_project_has(self):
        """Changing a transfer which already empties the budget past zero
        compares with the budget without the transfer, not with zero"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(1000), hours=4)
        factories.LoggedCostFactory.create(
            service=source.services.get(), cost=600, third_party_costs=600
        )
        transfer = BudgetTransfer.objects.create(
            from_project=source, title="Too much", amount=900, created_by=user
        )
        self.client.force_login(user)

        response = self.client.post(
            transfer.urls["update"],
            {"modal-title": "Too much", "modal-amount": "800", "modal-notes": ""},
            headers=MODAL,
        )
        self.assertContains(response, "budget-transfer-too-large")

    def test_no_warnings_when_only_the_title_changes(self):
        """Confirmed warnings about the amount and the target don't come back
        when only the title or the notes change"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(1000), hours=4)
        factories.LoggedCostFactory.create(
            service=source.services.get(), cost=600, third_party_costs=600
        )
        target = factories.ProjectFactory.create()
        factories.ServiceFactory.create(project=target, effort_hours=10)
        transfer = BudgetTransfer.objects.create(
            from_project=source,
            to_project=target,
            title="Too much",
            amount=900,
            created_by=user,
        )
        self.client.force_login(user)

        response = self.client.post(
            transfer.urls["update"],
            {
                "modal-to_project": target.pk,
                "modal-title": "Renamed",
                "modal-amount": "900",
                "modal-notes": "Why",
            },
            headers=MODAL,
        )
        self.assertNotContains(response, "budget-transfer-", status_code=200)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_warns_when_moving_more_than_was_sold(self):
        """Moving more than the accepted offers (after other transfers) makes
        the sold amount negative, the budget statistics would count all work
        which isn't invoiced as beyond the offer"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user)
        offer = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        factories.ServiceFactory.create(project=project, offer=offer, cost=5000)
        offer.save()
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            subtotal=8000,
            status=Invoice.SENT,
            invoiced_on=in_days(-10),
            due_on=in_days(20),
        )
        self.client.force_login(user)

        def transfer(amount):
            return self.client.post(
                project.urls["createbudgettransfer"],
                {
                    "modal-title": "Later",
                    "modal-amount": str(amount),
                    "modal-notes": "",
                    WarningsForm.ignore_warnings_id: "budget-transfer-too-large",
                },
                headers=MODAL,
            )

        self.assertEqual(transfer(3000).headers.get("HX-Refresh"), "true")
        response = transfer(3000)
        self.assertContains(response, "budget-transfer-beyond-offers")
        self.assertEqual(BudgetTransfer.objects.count(), 1)

    def test_history_links_on_the_project_pages(self):
        """Both projects link to the transfer's history"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        target = self.reconception_project(user=user, hours=40)
        transfer = BudgetTransfer.objects.create(
            from_project=source,
            to_project=target,
            title="Re-Konzeption",
            amount=Decimal(8000),
            created_by=user,
        )
        self.client.force_login(user)
        url = f"/history/projects_budgettransfer/id/{transfer.pk}/"
        for project in [source, target]:
            with self.subTest(project=project):
                self.assertContains(self.client.get(project.get_absolute_url()), url)

    def test_warns_about_services_without_rate_on_the_target(self):
        """The budget statistics value hours without rate at 0, the transfer
        would turn into accruals of the target project"""
        user = factories.UserFactory.create()
        source = self.campaign_project(user=user, invoiced=Decimal(12000), hours=40)
        target = self.reconception_project(user=user, hours=40)
        service = factories.ServiceFactory.create(
            project=target, title="Weiterentwicklung", effort_rate=0
        )
        factories.LoggedHoursFactory.create(
            service=service, rendered_by=user, created_by=user, hours=5
        )
        self.client.force_login(user)

        def transfer():
            return self.client.post(
                source.urls["createbudgettransfer"],
                {
                    "modal-to_project": target.pk,
                    "modal-title": "Weiterentwicklung",
                    "modal-amount": "1000",
                    "modal-notes": "",
                    WarningsForm.ignore_warnings_id: "budget-transfer-beyond-offers",
                },
                headers=MODAL,
            )

        response = transfer()
        self.assertContains(response, "budget-transfer-services-without-rate")
        self.assertContains(response, "Weiterentwicklung")
        self.assertFalse(BudgetTransfer.objects.exists())

        service.effort_rate = 185
        service.save()
        self.assertEqual(transfer().headers.get("HX-Refresh"), "true")

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.NEVER})
    def test_requires_controlling(self):
        """The form shows the gross margin of the project, like the
        profitability modal it requires the controlling feature"""
        project = factories.ProjectFactory.create()
        transfer = BudgetTransfer.objects.create(
            from_project=project,
            title="Reserved",
            amount=100,
            created_by=project.owned_by,
        )
        self.client.force_login(project.owned_by)
        for url in [
            project.urls["createbudgettransfer"],
            transfer.urls["update"],
            transfer.urls["delete"],
        ]:
            with self.subTest(url=url):
                self.assertRedirects(
                    self.client.get(url), "/", fetch_redirect_response=False
                )


class BudgetTransferAPITest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_crud(self):
        """Budget transfers are listed, created, changed and deleted through
        the web interface's form, its warnings are errors with a code"""
        user = factories.UserFactory.create()
        source = BudgetTransferTest.campaign_project(
            self, user=user, invoiced=Decimal(12000), hours=40
        )
        target = BudgetTransferTest.reconception_project(self, user=user, hours=40)
        self.client.force_login(user)
        url = f"/api/projects/{source.code}/budget-transfers/"
        data = {"title": "Re-Konzeption", "amount": 8000}

        # The source has no accepted offers (invoiced with a fixed amount)
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["code"], "budget-transfer-beyond-offers"
        )

        url += "?ignore_warnings=budget-transfer-beyond-offers"
        response = self.client.post(
            url + "&dry_run=true", data, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.json()["id"])
        self.assertFalse(BudgetTransfer.objects.exists())

        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        transfer = BudgetTransfer.objects.get()
        created = response.json()
        self.assertEqual(created["id"], transfer.pk)
        self.assertEqual(created["amount"], "8000.00")
        self.assertEqual(created["from_project"]["id"], source.pk)
        self.assertIsNone(created["to_project"])
        self.assertTrue(created["is_reserved"])
        self.assertEqual(created["created_by"], user.get_short_name())
        self.assertEqual(transfer.created_by, user)

        # Listed on the projects they touch, the project shows them too
        for project, ids in [(source, [transfer.pk]), (target, [])]:
            response = self.client.get(f"/api/projects/{project.pk}/budget-transfers/")
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual([t["id"] for t in response.json()], ids)
        detail = self.client.get(f"/api/projects/{source.pk}/").json()
        self.assertEqual([t["id"] for t in detail["budget_transfers"]], [transfer.pk])
        self.assertEqual(detail["budget_adjustment"], "-8000.00")

        url = f"/api/budget-transfers/{transfer.pk}/"
        self.assertEqual(self.client.get(url).json(), created)

        # Pointing it at the project which does the work
        response = self.client.patch(
            url + "?ignore_warnings=budget-transfer-beyond-offers",
            {"to_project": target.code, "notes": "Phase 2"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        transfer.refresh_from_db()
        self.assertEqual((transfer.to_project, transfer.notes), (target, "Phase 2"))
        self.assertFalse(response.json()["is_reserved"])
        detail = self.client.get(f"/api/projects/{target.pk}/").json()
        self.assertEqual([t["id"] for t in detail["budget_transfers"]], [transfer.pk])
        self.assertEqual(detail["budget_adjustment"], "8000.00")

        # The form's rules
        for patch, loc, code in [
            # More than has been invoiced
            ({"amount": 20000}, ["body", "data", "amount"], None),
            ({"to_project": source.pk}, ["body", "data", "to_project"], None),
            ({"to_project": 0}, ["body", "data", "to_project"], None),
            ({"title": None}, ["body", "data", "title"], None),
            ({"from_project": target.pk}, ["body", "data", "from_project"], None),
        ]:
            with self.subTest(patch=patch):
                response = self.client.patch(
                    url + "?ignore_warnings=budget-transfer-beyond-offers",
                    patch,
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422)
                error = response.json()["detail"][0]
                self.assertEqual(error["loc"], loc)
                self.assertEqual(error.get("code"), code)

        response = self.client.delete(url + "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], transfer.pk)
        self.assertTrue(BudgetTransfer.objects.exists())
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(BudgetTransfer.objects.exists())
        self.assertEqual(self.client.delete(url).status_code, 404)

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.NEVER})
    def test_requires_controlling(self):
        """Like the web interface, budget transfers require the controlling
        feature; the project leaves them out"""
        project = factories.ProjectFactory.create()
        transfer = BudgetTransfer.objects.create(
            from_project=project,
            title="Reserved",
            amount=100,
            created_by=project.owned_by,
        )
        self.client.force_login(project.owned_by)
        url = f"/api/budget-transfers/{transfer.pk}/"
        for method, path in [
            ("get", f"/api/projects/{project.pk}/budget-transfers/"),
            ("post", f"/api/projects/{project.pk}/budget-transfers/"),
            ("get", url),
            ("patch", url),
            ("delete", url),
        ]:
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(
                    path, {}, content_type="application/json"
                )
                self.assertEqual(response.status_code, 403)
        detail = self.client.get(f"/api/projects/{project.pk}/").json()
        self.assertIsNone(detail["budget_transfers"])
        self.assertIsNone(detail["budget_adjustment"])

    def test_projects_with_transfers_are_not_deleted(self):
        """Deleting a project would delete or orphan its budget transfers"""
        user = factories.UserFactory.create()
        source = factories.ProjectFactory.create(owned_by=user)
        target = factories.ProjectFactory.create(owned_by=user)
        transfer = BudgetTransfer.objects.create(
            from_project=source, title="Reserved", amount=100, created_by=user
        )
        self.client.force_login(user)

        response = self.client.post(source.urls["delete"])
        self.assertRedirects(response, source.urls["detail"])
        self.assertEqual(
            messages(response),
            ["This project has budget transfers, it cannot be deleted."],
        )
        response = self.client.delete(f"/api/projects/{source.pk}/")
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(BudgetTransfer.objects.count(), 1)

        transfer.to_project = target
        transfer.save()
        response = self.client.post(target.urls["delete"])
        self.assertEqual(
            messages(response),
            ["This project has budget transfers, it cannot be deleted."],
        )
