from decimal import Decimal

from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.tools.testing import MODAL
from workbench.tools.validation import monday


class FeatureRequiredTest(TestCase):
    """Views and API routes require the features of their data, also where
    the menus already hide them"""

    def get(self, url):
        return self.client.get(url, headers=MODAL)

    @override_settings(FEATURES={FEATURES.PLANNING: F.NEVER})
    def test_planning(self):
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.client.force_login(pw.user)
        for url in [
            pw.project.urls["planning"],
            pw.urls["update"],
            reverse("planning_milestone_list"),
            pw.user.urls["planning"],
        ]:
            with self.subTest(url=url):
                self.assertRedirects(
                    self.client.get(url), "/", fetch_redirect_response=False
                )
        response = self.client.get(f"/api/projects/{pw.project.pk}/planning/context/")
        self.assertIn(response.status_code, {401, 403})

    @override_settings(FEATURES={FEATURES.PROJECTED_GROSS_MARGIN: F.NEVER})
    def test_projected_invoices(self):
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.get(project.urls["projected_invoices"])
        self.assertNotContains(response, "projected_invoices-TOTAL_FORMS")

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.NEVER})
    def test_offers_and_invoices(self):
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        for url in [project.urls["createoffer"], project.urls["createinvoice"]]:
            with self.subTest(url=url):
                self.assertNotContains(self.get(url), 'name="modal-title"')
                self.assertNotContains(self.get(url), 'name="title"')

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.NEVER})
    def test_project_statistics_without_controlling(self):
        """Without controlling, project statistics show hours but no rates
        or amounts"""
        service = factories.ServiceFactory.create(effort_rate=Decimal("987.65"))
        factories.LoggedHoursFactory.create(service=service)
        project = service.project
        self.client.force_login(project.owned_by)
        response = self.get(project.urls["statistics"])
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "987.65")
        self.assertNotContains(response, "cost-by-month-and-service-xlsx")
        response = self.client.get(project.urls["cost_by_month_and_service_xlsx"])
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    @override_settings(FEATURES={FEATURES.PLANNING: F.NEVER})
    def test_planning_histories(self):
        """The histories of planning require planning"""
        pw = factories.PlannedWorkFactory.create(
            title="Secret planning title", weeks=[monday()]
        )
        self.client.force_login(pw.user)
        for url in [
            f"/history/planning_plannedwork/id/{pw.pk}/",
            f"/history/planning_plannedwork/project_id/{pw.project_id}/",
            f"/history/planning_plannedwork/user_id/{pw.user_id}/",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.get(url).status_code, 404)
