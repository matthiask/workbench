import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.middleware import set_user_name
from workbench.accounts.models import APIToken, SpecialistField
from workbench.audit.models import LoggedAction
from workbench.awt.models import VacationDaysOverride
from workbench.expenses.models import ExpenseReport
from workbench.planning.models import ExternalWork
from workbench.projects.models import (
    BudgetTransfer,
    InternalType,
    InternalTypeUser,
    Project,
)
from workbench.tools.history import EVERYTHING, Prettifier
from workbench.tools.validation import monday


class HistoryTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_header(self):
        """Headings of versions contain users' names or primary keys"""
        set_user_name("ballabla")
        user1 = factories.UserFactory.create(_full_name="foo")
        set_user_name("user-%d-%s" % (user1.id, user1.get_short_name()))
        user2 = factories.UserFactory.create(_full_name="bar")
        set_user_name("user-%d-%s" % (user2.id, user2.get_short_name()))
        user3 = factories.UserFactory.create()

        self.client.force_login(user1)

        response = self.client.get(f"/history/accounts_user/id/{user1.pk}/")
        self.assertContains(response, f"INSERT accounts_user {user1.pk}")

        response = self.client.get(f"/history/accounts_user/id/{user2.pk}/")
        self.assertContains(response, f"INSERT accounts_user {user2.pk}")

        response = self.client.get(f"/history/accounts_user/id/{user3.pk}/")
        self.assertContains(response, f"INSERT accounts_user {user3.pk}")

    def test_api_badge(self):
        """Changes made with API tokens are marked in the history"""
        project = factories.ProjectFactory.create()
        user = project.owned_by
        token, _secret = APIToken.create_for(user=user, title="CLI", access="write")
        set_user_name(user, token=token)
        project.title = "Changed"
        project.save()

        self.client.force_login(user)
        response = self.client.get(f"/history/projects_project/id/{project.pk}/")
        self.assertContains(
            response, '<span class="badge text-bg-secondary">API</span>', count=1
        )

    def test_history(self):
        """Initial values and changed values"""
        project = factories.ProjectFactory.create()
        project.owned_by = factories.UserFactory.create()
        project.type = Project.INTERNAL
        project.closed_on = dt.date(2019, 1, 1)
        project.save()

        self.client.force_login(project.owned_by)
        response = self.client.get(f"/history/projects_project/id/{project.pk}/")
        # print(response, response.content.decode("utf-8"))
        self.assertContains(response, "Initial value of 'Customer' was")
        self.assertContains(response, "The Organization Ltd")

        person = factories.PersonFactory.create()
        person.is_archived = True
        person.save()
        self.client.force_login(person.primary_contact)
        response = self.client.get(f"/history/contacts_person/id/{person.pk}/")
        # print(response, response.content.decode("utf-8"))
        self.assertContains(response, "New value of 'Is archived' was 'yes'.")

    def test_related_history(self):
        """Filtering history by a relation works"""
        pa = factories.PostalAddressFactory.create()
        self.client.force_login(pa.person.primary_contact)
        response = self.client.get(
            f"/history/contacts_postaladdress/person_id/{pa.person_id}/"
        )
        # print(response, response.content.decode("utf-8"))
        self.assertContains(response, f"INSERT contacts_postaladdress {pa.pk}")

    @override_settings(
        FEATURES={FEATURES.CONTROLLING: F.ALWAYS, FEATURES.LABOR_COSTS: F.NEVER}
    )
    def test_history_attributes(self):
        """Histories are filtered by relations the user may see, not by
        lookups or hidden fields"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        for attribute in ["cost_center_id", "description__contains", "title"]:
            with self.subTest(attribute=attribute):
                response = self.client.get(f"/history/projects_project/{attribute}/1/")
                self.assertEqual(response.status_code, 404)
        response = self.client.get(
            f"/history/projects_project/customer_id/{project.customer_id}/"
        )
        self.assertEqual(response.status_code, 200)

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS})
    def test_project_related_budget_transfers(self):
        """The project's history links the budget transfers away from it and
        to it, the history of either relation alone or of hidden fields
        isn't available"""
        project = factories.ProjectFactory.create()
        transfers = [
            BudgetTransfer.objects.create(
                from_project=from_project,
                to_project=to_project,
                title=title,
                amount=1000,
                created_by=project.owned_by,
            )
            for from_project, to_project, title in [
                (project, None, "Weggeschoben"),
                (factories.ProjectFactory.create(), project, "Hergeschoben"),
                (factories.ProjectFactory.create(), None, "Anderswo"),
            ]
        ]
        self.client.force_login(project.owned_by)
        url = f"/history/projects_budgettransfer/from_project_id+to_project_id/{project.pk}/"
        response = self.client.get(f"/history/projects_project/id/{project.pk}/")
        self.assertContains(response, f'href="{url}"')

        response = self.client.get(url)
        self.assertContains(response, "Weggeschoben")
        self.assertContains(response, "Hergeschoben")
        self.assertNotContains(response, "Anderswo")

        # Moving the transfer elsewhere stays in the history
        transfers[1].to_project = transfers[2].from_project
        transfers[1].save()
        self.assertContains(self.client.get(url), "Hergeschoben")

        for attribute in ["from_project_id+title", "from_project_id+"]:
            with self.subTest(attribute=attribute):
                response = self.client.get(
                    f"/history/projects_budgettransfer/{attribute}/{project.pk}/"
                )
                self.assertEqual(response.status_code, 404)

    def test_project_related_planning(self):
        """The project's history links the history of its planning"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.get(f"/history/projects_project/id/{project.pk}/")
        self.assertContains(
            response, f'href="/history/planning_plannedwork/project_id/{project.pk}/"'
        )
        self.assertContains(
            response, f'href="/history/planning_milestone/project_id/{project.pk}/"'
        )
        self.assertContains(
            response, f'href="/history/planning_externalwork/project_id/{project.pk}/"'
        )

    def test_offer_related_services(self):
        """The offer's history links the history of its services"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)
        response = self.client.get(f"/history/offers_offer/id/{offer.pk}/")
        self.assertContains(
            response, f'href="/history/projects_service/offer_id/{offer.pk}/"'
        )

    def test_hosting_related_history(self):
        """People link the history of their site contacts, organizations of
        their sites and servers of the sites moving to and from them"""
        from workbench.hosting.models import SiteContact

        site = factories.SiteFactory.create()
        person = factories.PersonFactory.create()
        contact = SiteContact.objects.create(
            site=site, person=person, role=SiteContact.OUTAGE
        )
        server = site.server
        site.server = factories.ServerFactory.create(title="other")
        site.save()
        self.client.force_login(person.primary_contact)

        for url, related in [
            (
                f"/history/contacts_person/id/{person.pk}/",
                f"/history/hosting_sitecontact/person_id/{person.pk}/",
            ),
            (
                f"/history/contacts_organization/id/{site.customer_id}/",
                f"/history/hosting_site/customer_id/{site.customer_id}/",
            ),
            (
                f"/history/hosting_server/id/{server.pk}/",
                f"/history/hosting_site/server_id/{server.pk}/",
            ),
        ]:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), f'href="{related}"')
                with override_settings(FEATURES={FEATURES.HOSTING: F.NEVER}):
                    # Servers have no history without the feature
                    self.assertNotIn(related, self.client.get(url).content.decode())

        response = self.client.get(
            f"/history/hosting_sitecontact/person_id/{person.pk}/"
        )
        self.assertContains(response, f"INSERT hosting_sitecontact {contact.pk}")
        # The site moved away from the server
        response = self.client.get(f"/history/hosting_site/server_id/{server.pk}/")
        self.assertContains(response, f"UPDATE hosting_site {site.pk}")

    def test_external_work_history(self):
        """External work is audited"""
        project = factories.ProjectFactory.create()
        work = ExternalWork.objects.create(
            project=project,
            provided_by=factories.OrganizationFactory.create(),
            created_by=project.owned_by,
            title="Printing",
            weeks=[monday()],
        )
        self.client.force_login(project.owned_by)
        response = self.client.get(
            f"/history/planning_externalwork/project_id/{project.pk}/"
        )
        self.assertContains(response, f"INSERT planning_externalwork {work.pk}")

    def test_db_column(self):
        """Fields with their own column name show their history"""
        work = factories.PlannedWorkFactory.create(weeks=[monday()], total_hours=20)
        work.total_hours = 33
        work.save()

        self.client.force_login(work.user)
        response = self.client.get(f"/history/planning_plannedwork/id/{work.pk}/")
        self.assertContains(response, "Initial value of 'Total hours'")
        self.assertContains(response, "New value of 'Total hours' was '33.0'")

    def test_project_related_deals(self):
        """The project's history links the history of its deals"""
        project = factories.ProjectFactory.create()
        deal = factories.DealFactory.create(project=project)
        self.client.force_login(deal.owned_by)

        response = self.client.get(f"/history/projects_project/id/{project.pk}/")
        self.assertContains(
            response, f'href="/history/deals_deal/project_id/{project.pk}/"'
        )
        response = self.client.get(f"/history/deals_deal/project_id/{project.pk}/")
        self.assertContains(response, f"INSERT deals_deal {deal.pk}")

    def test_nothing(self):
        """History modal of a PK without any history entries"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/history/contacts_person/id/0/")
        # print(response, response.content.decode("utf-8"))
        self.assertContains(response, "No history found")

    def test_deleted(self):
        """Foreign keys pointing to deleted instances still link their history"""
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        person.organization = None
        person.save()
        pk = organization.pk
        organization.delete()

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get(f"/history/contacts_person/id/{person.pk}/")
        self.assertContains(
            response,
            f'<a href="/history/contacts_organization/id/{pk}/" data-modal>'
            "Deleted organization instance</a>",
        )

        response = self.client.get(f"/history/contacts_organization/id/{pk}/")
        self.assertContains(
            response, "Final value of 'Name' was 'The Organization Ltd'."
        )
        # print(response, response.content.decode("utf-8"))

    def test_exclusion_in_trigger(self):
        """Changes to excluded fields do not generate logged action entries"""
        service = factories.ServiceFactory.create()
        service.position += 1
        service.save()
        service.position += 1
        service.save()
        service.title += " test"
        service.save()

        self.client.force_login(service.project.owned_by)
        response = self.client.get(f"/history/projects_service/id/{service.id}/")
        self.assertContains(response, "INSERT")
        # Only two versions -- position changes are excluded
        self.assertContains(response, "UPDATE", 1)

        actions = LoggedAction.objects.for_model(service).with_data(id=service.id)
        self.assertEqual(len(actions), 2)  # Position updates not logged by trigger

    def test_exclusion_in_python(self):
        """Versions with only hidden fields (in Python) are not shown in the modal"""
        employment = factories.EmploymentFactory.create()
        employment.hourly_labor_costs = 100
        employment.green_hours_target = 50
        employment.save()

        self.client.force_login(employment.user)
        response = self.client.get(f"/history/awt_employment/id/{employment.id}/")
        self.assertContains(response, "INSERT", 1)
        self.assertNotContains(response, "UPDATE")  # Logged but not shown

        actions = LoggedAction.objects.for_model(employment).with_data(id=employment.id)
        self.assertEqual(len(actions), 2)
        self.assertEqual(actions[0].changed_fields, None)
        self.assertEqual(
            actions[1].changed_fields,
            {"green_hours_target": "50", "hourly_labor_costs": "100.00"},
        )

    def test_prettifier_details(self):
        """Special values are prettified as expected"""
        # Do not crash when encountering invalid values.
        prettifier = Prettifier()
        f = SimpleNamespace(attname="x")

        self.assertEqual(prettifier.handle_bool({"x": "stuff"}, f), "stuff")
        self.assertEqual(prettifier.handle_date({"x": "stuff"}, f), "stuff")

        self.assertEqual(prettifier.handle_bool({"x": None}, f), "<no value>")
        self.assertEqual(prettifier.handle_date({"x": None}, f), "<no value>")

    def test_choices_prettification(self):
        """Prettifying fields with choices shows the prettified value or the
        fallback if the choice has been removed in the meantime"""
        field = factories.Invoice._meta.get_field("status")
        prettifier = Prettifier()

        values = {"status": "10"}  # Stringified Invoice.IN_PREPARATION
        self.assertEqual(prettifier.handle_choice(values, field), "In preparation")
        self.assertEqual(values["status"], 10)  # Not "10"

        values = {"status": "15"}  # Does not exist
        self.assertEqual(prettifier.handle_choice(values, field), "15")
        self.assertEqual(values["status"], "15")

        values = {"status": None}
        self.assertEqual(prettifier.handle_choice(values, field), "<no value>")
        self.assertEqual(values["status"], None)

    def test_404(self):
        """History of not registered tables should return a 404"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/history/not_exists/id/3/")
        self.assertEqual(response.status_code, 404)

    def assert_only_visible_with(self, url, text, feature):
        """Helper for verifying that some values are only visisble with FEATURES"""
        with override_settings(FEATURES={feature: F.ALWAYS}):
            response = self.client.get(url)
            self.assertContains(response, text)

        with override_settings(FEATURES={feature: F.NEVER}):
            response = self.client.get(url)
            self.assertNotContains(response, text)

    def test_offer_total_visibility(self):
        """Offer totals are only visible with CONTROLLING"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)
        url = f"/history/offers_offer/id/{offer.pk}/"
        self.assert_only_visible_with(url, "'Total'", FEATURES.CONTROLLING)

    def test_budget_transfer_visibility(self):
        """Budget transfers are only visible with CONTROLLING"""
        project = factories.ProjectFactory.create()
        transfer = BudgetTransfer.objects.create(
            from_project=project,
            to_project=factories.ProjectFactory.create(),
            title="Transfer",
            amount=1000,
            notes="Umbuchung",
            created_by=project.owned_by,
        )
        self.client.force_login(project.owned_by)
        url = f"/history/projects_budgettransfer/id/{transfer.pk}/"
        with override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS}):
            self.assertContains(self.client.get(url), "Umbuchung")
        with override_settings(FEATURES={FEATURES.CONTROLLING: F.NEVER}):
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_awt_visibility(self):
        """Others' employments and vacation days overrides are only visible
        with PERSONNEL_ADMINISTRATION"""
        user = factories.UserFactory.create()
        other = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=other, notes="Unbezahlt")
        VacationDaysOverride.objects.create(
            user=other,
            year=2026,
            type=VacationDaysOverride.Type.ABSOLUTE,
            days=10,
            notes="Familie",
        )
        self.client.force_login(user)
        for url, text in [
            (f"/history/awt_employment/user_id/{other.pk}/", "Unbezahlt"),
            (f"/history/awt_vacationdaysoverride/user_id/{other.pk}/", "Familie"),
        ]:
            with self.subTest(url=url):
                self.assert_only_visible_with(
                    url, text, FEATURES.PERSONNEL_ADMINISTRATION
                )

        # Their own are visible
        self.client.force_login(other)
        with override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.NEVER}):
            self.assertContains(
                self.client.get(f"/history/awt_employment/user_id/{other.pk}/"),
                "Unbezahlt",
            )

    def test_logged_cost_visibility(self):
        """Foreign currency cost fields are only visible with FOREIGN_CURRENCIES"""
        cost = factories.LoggedCostFactory.create()
        self.client.force_login(cost.rendered_by)
        url = f"/history/logbook_loggedcost/id/{cost.pk}/"
        self.assert_only_visible_with(url, "'Archived at'", FEATURES.CONTROLLING)
        self.assert_only_visible_with(
            url, "'Original cost'", FEATURES.FOREIGN_CURRENCIES
        )

    def test_expense_report_related_logged_costs(self):
        """Expense reports link to the history of their logged costs only
        with EXPENSES, without the logged costs' history has no such field"""
        cost = factories.LoggedCostFactory.create(
            third_party_costs=10, are_expenses=True
        )
        report = ExpenseReport.objects.create(
            created_by=cost.rendered_by, owned_by=cost.rendered_by
        )
        cost.expense_report = report
        cost.save()
        self.client.force_login(cost.rendered_by)
        self.assert_only_visible_with(
            f"/history/expenses_expensereport/id/{report.pk}/",
            f"/history/logbook_loggedcost/expense_report_id/{report.pk}/",
            FEATURES.EXPENSES,
        )

    def test_logged_hours_visibility(self):
        """Logged hours archival is only visible with CONTROLLING"""
        hours = factories.LoggedHoursFactory.create()
        self.client.force_login(hours.rendered_by)
        url = f"/history/logbook_loggedhours/id/{hours.pk}/"
        self.assert_only_visible_with(url, "'Archived at'", FEATURES.CONTROLLING)

    def test_dates_and_hours_for_invoicing(self):
        """Changes of the hours for invoicing, of the announced closing and of
        the deactivation are in the history"""
        hours = factories.LoggedHoursFactory.create()
        hours.hours_for_invoicing = Decimal("0.5")
        hours.save()
        project = hours.service.project
        project.close_announced_on = dt.date.today()
        project.save()
        user = hours.rendered_by
        user.is_active = False
        user.save()
        self.client.force_login(project.owned_by)

        response = self.client.get(f"/history/logbook_loggedhours/id/{hours.pk}/")
        self.assertContains(response, "Hours for invoicing")
        response = self.client.get(f"/history/projects_project/id/{project.pk}/")
        self.assertContains(response, "Closing announced on")
        response = self.client.get(f"/history/accounts_user/id/{user.pk}/")
        self.assertContains(response, "Deactivated on")

    def test_project_visibility(self):
        """Project flat rates are only visible with CONTROLLING"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        url = f"/history/projects_project/id/{project.pk}/"
        self.assert_only_visible_with(url, "'Flat rate'", FEATURES.CONTROLLING)

    def test_project_budget_alert_history(self):
        """Budget alert changes show up in the project history"""
        project = factories.ProjectFactory.create()
        project.budget_alert_at = 5000
        project.save()

        self.client.force_login(project.owned_by)
        response = self.client.get(f"/history/projects_project/id/{project.pk}/")
        self.assertContains(response, "Send a mail when the logged cost reaches")
        self.assertContains(response, "5000")

    def test_project_service_visibility(self):
        """Services have various fields which are only visible with some feature"""
        service = factories.ServiceFactory.create()
        self.client.force_login(service.project.owned_by)
        url = f"/history/projects_service/id/{service.pk}/"
        self.assert_only_visible_with(url, "'Cost'", FEATURES.CONTROLLING)

    def test_features_prettification(self):
        """Features are shown with their labels, sorted by label"""
        user = factories.UserFactory.create(
            _features=[
                FEATURES.PERSONNEL_ADMINISTRATION,
                FEATURES.CONTROLLING,
                FEATURES.BOOKKEEPING,
            ]
        )
        self.client.force_login(user)
        response = self.client.get(f"/history/accounts_user/id/{user.pk}/")
        self.assertContains(
            response,
            "Initial value of 'Features' was"
            " 'Bookkeeping, Controlling, Personnel administration'.",
        )

        values = {"_features": '{OBSOLETE,"WEIRD, STUFF",DEALS}'}
        field = factories.User._meta.get_field("_features")
        self.assertEqual(
            Prettifier().format(values, field), "Deals, OBSOLETE, WEIRD, STUFF"
        )

        values = {"_features": "{}"}
        self.assertEqual(Prettifier().format(values, field), "<no value>")

    def test_accounts_user_visibility(self):
        """PLanned work of users is only visible with PLANNING"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        url = f"/history/accounts_user/id/{user.pk}/"
        self.assert_only_visible_with(url, "Planned work", FEATURES.PLANNING)

    def test_targets_visibility(self):
        """Expected hourly rates and the internal percentages of people are
        only visible with PRODUCTIVITY"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        field = SpecialistField.objects.create(
            name="Design", expected_hourly_rate="171.35"
        )
        internal = InternalTypeUser.objects.create(
            user=user,
            internal_type=InternalType.objects.create(name="Admin", percentage=20),
            _percentage="37.65",
        )
        for url, what in [
            (f"/history/accounts_specialistfield/id/{field.pk}/", "171.35"),
            (f"/history/projects_internaltypeuser/id/{internal.pk}/", "37.65"),
        ]:
            self.assert_only_visible_with(url, what, FEATURES.PRODUCTIVITY)

    def test_accounts_user_portrait(self):
        """Changes of the portrait, which mails to customers show"""
        user = factories.UserFactory.create()
        user.portrait_url = "https://example.com/portrait.jpg"
        user.save()
        self.client.force_login(user)
        self.assertContains(
            self.client.get(f"/history/accounts_user/id/{user.pk}/"), "portrait.jpg"
        )

    def assert_404_without_feature(self, url, *, feature):
        """Helper for checking that some models even 404 with a missing FEATURE"""
        with override_settings(FEATURES={feature: F.ALWAYS}):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)

        with override_settings(FEATURES={feature: F.NEVER}):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 404)

    def test_credit_entry_visibility(self):
        """Credit entries are invisible without CONTROLLING"""
        self.client.force_login(factories.UserFactory.create())
        entry = factories.CreditEntryFactory.create()
        url = f"/history/credit_control_creditentry/id/{entry.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.CONTROLLING)

    def test_invoice_visibility(self):
        """Invoices are invisible without CONTROLLING"""
        invoice = factories.InvoiceFactory.create()
        self.client.force_login(invoice.owned_by)
        url = f"/history/invoices_invoice/id/{invoice.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.CONTROLLING)

    def test_invoice_service_visibility(self):
        """Invoice services are invisible without CONTROLLING"""
        invoice = factories.InvoiceFactory.create()
        self.client.force_login(invoice.owned_by)
        service = invoice.services.create()
        url = f"/history/invoices_service/id/{service.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.CONTROLLING)

    def test_recurring_invoice_visibility(self):
        """Recurring invoices are invisible without CONTROLLING"""
        invoice = factories.RecurringInvoiceFactory.create()
        self.client.force_login(invoice.owned_by)
        url = f"/history/invoices_recurringinvoice/id/{invoice.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.CONTROLLING)

    def test_campaign_visibility(self):
        """Campaigns are invisible without CAMPAIGNS"""
        campaign = factories.CampaignFactory.create()
        self.client.force_login(campaign.owned_by)
        url = f"/history/projects_campaign/id/{campaign.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.CAMPAIGNS)

    def test_deal_visibility(self):
        """Deals are invisible without DEALS"""
        deal = factories.DealFactory.create()
        self.client.force_login(deal.owned_by)
        url = f"/history/deals_deal/id/{deal.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.DEALS)

        url = f"/history/deals_contribution/deal_id/{deal.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.DEALS)

        url = f"/history/deals_value/deal_id/{deal.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.DEALS)

        type = factories.ValueTypeFactory.create()
        url = f"/history/deals_valuetype/id/{type.pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.DEALS)

    def test_deal_contribution_related(self):
        """Contributions don't link the values of a deal with their ID"""
        deal = factories.DealFactory.create()
        contribution = deal.contributions.create(user=deal.owned_by)
        self.client.force_login(deal.owned_by)
        response = self.client.get(f"/history/deals_contribution/id/{contribution.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "/history/deals_value/")

    def test_costcenter_visibility(self):
        """Cost centers are invisible without LABOR_COSTS"""
        self.client.force_login(factories.UserFactory.create())
        url = f"/history/reporting_costcenter/id/{factories.CostCenterFactory.create().pk}/"
        self.assert_404_without_feature(url, feature=FEATURES.LABOR_COSTS)

    def test_everything(self):
        """The EVERYTHING object truly contains everything"""
        self.assertIn(object(), EVERYTHING)
        self.assertIn("blub", EVERYTHING)

    def test_fallback(self):
        """Accessing a project which has been deleted in the meantime opens the
        history modal"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        url = project.get_absolute_url()
        pk = project.pk

        project.delete()

        response = self.client.get(url)
        # print(response, response.content.decode("utf-8"))
        self.assertContains(
            response, f"/history/projects_project/id/{pk}/", status_code=404
        )
