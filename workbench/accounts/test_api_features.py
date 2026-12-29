from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F


class APIFeaturesTest(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_everything_requires_signing_in(self):
        """Routes without a feature aren't open to everyone, the static token
        is only for key data and cash data"""
        offer = factories.OfferFactory.create()
        invoice = factories.InvoiceFactory.create()
        for method, url in [
            ("get", "/api/offers/"),
            ("get", f"/api/offers/{offer.pk}/pdf/"),
            ("put", f"/api/offers/{offer.pk}/"),
            ("post", f"/api/projects/{offer.project.pk}/offers/"),
            ("get", f"/api/projects/{offer.project.pk}/budget-transfers/"),
            ("get", f"/api/projects/stats/?ids={offer.project.pk}"),
            ("get", "/api/invoices/"),
            ("get", f"/api/invoices/{invoice.pk}/"),
            ("get", "/api/recurring-invoices/"),
            ("get", "/api/reports/budget/"),
            ("get", "/api/reports/open-items/"),
            ("get", "/api/reports/logging/"),
        ]:
            for headers in [{}, {"authorization": "Bearer secret"}]:
                with (
                    self.subTest(method=method, url=url, headers=headers),
                    override_settings(KEY_DATA_API_TOKEN="secret"),
                ):
                    response = getattr(self.client, method)(
                        url, {}, content_type="application/json", headers=headers
                    )
                    self.assertEqual(response.status_code, 401)

    def test_projected_gross_margin(self):
        """Projected invoices require the feature of their web view"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        url = "/api/projected-invoices/"
        with override_settings(
            FEATURES={
                FEATURES.PROJECTED_GROSS_MARGIN: F.NEVER,
            }
        ):
            self.assertEqual(self.client.get(url).status_code, 403)
        with override_settings(
            FEATURES={
                FEATURES.PROJECTED_GROSS_MARGIN: F.ALWAYS,
            }
        ):
            self.assertEqual(self.client.get(url).status_code, 200)
