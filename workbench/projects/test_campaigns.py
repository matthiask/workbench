import datetime as dt

from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.projects.models import Campaign, Project
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import check_code
from workbench.tools.validation import monday


class CampaignsTest(TestCase):
    def test_crud(self):
        """Campaign CRUD"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        organization = factories.OrganizationFactory.create()

        response = self.client.get(Campaign.urls["create"] + "?customer=bla")
        self.assertEqual(response.status_code, 200)

        response = self.client.get(
            Campaign.urls["create"] + f"?customer={organization.id}"
        )
        self.assertContains(response, 'value="The Organization Ltd"')

        response = self.client.post(
            Campaign.urls["create"],
            {
                "customer": organization.pk,
                "title": "Test campaign",
                "owned_by": user.pk,
            },
        )
        campaign = Campaign.objects.get()
        self.assertEqual(campaign.customer, organization)
        self.assertRedirects(response, campaign.urls["detail"])

        response = self.client.get(campaign.urls["delete"])
        self.assertNotContains(response, WarningsForm.ignore_warnings_id)

        project = factories.ProjectFactory.create(campaign=campaign)

        response = self.client.get(campaign.urls["delete"])
        self.assertContains(response, WarningsForm.ignore_warnings_id)

        response = self.client.post(
            campaign.urls["delete"],
            {WarningsForm.ignore_warnings_id: "release-projects"},
        )
        self.assertRedirects(response, Campaign.urls["list"])

        project.refresh_from_db()
        self.assertIs(project.campaign, None)

    def test_create_project_with_campaign(self):
        """Preselecting the campaign when creating a project works"""
        campaign = factories.CampaignFactory.create()
        self.client.force_login(campaign.owned_by)

        response = self.client.get(Project.urls["create"] + f"?campaign={campaign.pk}")
        self.assertContains(response, f'value="{campaign!s}"')

    def test_statistics(self):
        """Campaign statistics do not crash"""
        campaign = factories.CampaignFactory.create()
        factories.ProjectFactory.create(campaign=campaign)
        factories.ProjectFactory.create(campaign=campaign)

        self.assertEqual(len(campaign.statistics["statistics"]), 2)
        self.assertIs(campaign.statistics["overall"]["gross_margin_per_hour"], None)

        self.client.force_login(campaign.owned_by)
        response = self.client.get(campaign.urls["statistics"])
        self.assertEqual(response.status_code, 200)

    def test_planning(self):
        """The campaign planning works with and without projects"""
        campaign = factories.CampaignFactory.create()
        self.client.force_login(campaign.owned_by)
        urls = [
            reverse("projects_campaign_planning", args=[campaign.pk]),
        ]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200)

        project = factories.ProjectFactory.create(campaign=campaign)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200)

        # The weeks start with the earliest planned work
        week = monday() - dt.timedelta(days=70)
        factories.PlannedWorkFactory.create(project=project, weeks=[week])
        for url in urls:
            self.assertContains(self.client.get(url), f'"monday": "{week}"')

    def test_gross_margin_per_hour(self):
        """Third party costs on invoices are deducted from the gross margin"""
        campaign = factories.CampaignFactory.create()
        project = factories.ProjectFactory.create(campaign=campaign)
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            subtotal=1000,
            third_party_costs=600,
            status=Invoice.SENT,
        )
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project), hours=4
        )

        self.assertEqual(campaign.statistics["overall"]["gross_margin_per_hour"], 100)
        self.assertEqual(project.customer.statistics["gross_margin_per_hour"], 100)

    def test_statistics_future_dated_invoices(self):
        """Statistics are as of today like the hours: invoices dated in the
        future don't count yet, also those without project"""
        campaign = factories.CampaignFactory.create()
        project = factories.ProjectFactory.create(campaign=campaign)
        later = dt.date.today() + dt.timedelta(days=10)
        for invoice_project in [project, None]:
            factories.InvoiceFactory.create(
                project=invoice_project,
                customer=project.customer,
                contact=project.contact,
                type=Invoice.FIXED,
                subtotal=1000,
                status=Invoice.SENT,
                invoiced_on=later,
                due_on=later + dt.timedelta(days=30),
            )
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project), hours=4
        )

        overall = campaign.statistics["overall"]
        self.assertEqual(overall["invoiced"], 0)
        self.assertEqual(overall["gross_margin_per_hour"], 0)
        statistics = project.customer.statistics
        self.assertEqual(statistics["invoiced"], 0)
        self.assertEqual(statistics["gross_margin_per_hour"], 0)

    def test_organization_sold(self):
        """The organization shows the accepted offers like campaigns"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
        offer.save()
        user = factories.UserFactory.create()
        user._features.append(FEATURES.CONTROLLING)
        user.save()
        self.client.force_login(user)
        response = self.client.get(project.customer.urls["detail"])
        self.assertContains(response, '<div class="wb-stat-value">1’000.00</div>')

    def test_lists(self):
        """Filter form smoke test"""
        campaign = factories.CampaignFactory.create()
        self.client.force_login(campaign.owned_by)

        code = check_code(self, Campaign.urls["list"])
        code("")
        code("q=test")
        code("s=")
        code("s=all")
        code("s=closed")
        code(f"org={campaign.customer_id}")
        code(f"owned_by={campaign.owned_by_id}")
        code("owned_by=-1")  # mine
        code("owned_by=0")  # only inactive

        code("invalid=3", 302)

    def test_autocomplete(self):
        """Test the autocomplete endpoints of contacts and projects"""
        campaign = factories.CampaignFactory.create()
        self.client.force_login(campaign.owned_by)

        self.assertEqual(
            self.client.get(Campaign.urls["autocomplete"] + "?q=campa").json(),
            {"results": [{"label": str(campaign), "value": campaign.id}]},
        )

    def test_copy(self):
        """Copying campaigns works"""
        campaign = factories.CampaignFactory.create()
        self.client.force_login(campaign.owned_by)

        response = self.client.get(
            campaign.urls["create"] + "?copy=" + str(campaign.pk)
        )
        self.assertContains(response, f'value="{campaign.title}"')

        response = self.client.get(campaign.urls["create"] + "?copy=blub")
        self.assertEqual(response.status_code, 200)  # No crash

    def test_new_campaigns_are_found_by_code(self):
        """The code is in the search text right after creating"""
        campaign = factories.CampaignFactory.create()
        self.assertEqual(Campaign.objects.search(campaign.code).get(), campaign)
        self.assertEqual(campaign._fts, campaign.fts_text())

    @override_settings(FEATURES={FEATURES.CAMPAIGNS: F.NEVER})
    def test_feature_required(self):
        """Campaign views require the CAMPAIGNS feature, like the API"""
        campaign = factories.CampaignFactory.create()
        self.client.force_login(campaign.owned_by)

        for name in ["list", "autocomplete", "create"]:
            with self.subTest(name=name):
                response = self.client.get(Campaign.urls[name])
                self.assertRedirects(response, "/", fetch_redirect_response=False)

        for name in [
            "detail",
            "statistics",
            "update",
            "delete",
            "planning",
        ]:
            with self.subTest(name=name):
                url = reverse(f"projects_campaign_{name}", kwargs={"pk": campaign.pk})
                response = self.client.get(url)
                self.assertRedirects(response, "/", fetch_redirect_response=False)

        response = self.client.post(campaign.urls["delete"])
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertTrue(Campaign.objects.filter(pk=campaign.pk).exists())
