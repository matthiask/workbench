"""Pages don't offer what the installation or the person has no access to"""

import datetime as dt

from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.models import Team
from workbench.invoices.models import Invoice
from workbench.tools.testing import messages
from workbench.tools.validation import in_days


def without(*features):
    """All features except for the given ones"""
    return override_settings(
        FEATURES=dict.fromkeys((feature.value for feature in FEATURES), F.ALWAYS)
        | dict.fromkeys((feature.value for feature in features), F.NEVER)
    )


class MissingFeaturesTest(TestCase):
    def tearDown(self):
        deactivate_all()

    def links(self, url, links):
        """Those of the links which are on the page"""
        content = self.client.get(url).content.decode()
        return [link for link in links if f'href="{link}"' in content]

    def test_bookkeeping(self):
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            status=Invoice.SENT,
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
        )
        entry = factories.CreditEntryFactory.create()
        self.client.force_login(invoice.owned_by)
        ids = [invoice.customer_id, invoice.contact_id]
        pages = {
            "/": [reverse("credit_control_export_debtors")],
            "/invoices/reminders/": [
                reverse("invoices_dunning_letter", args=ids),
                reverse("invoices_send_reminder", args=ids),
            ],
            "/credit-control/": [entry.urls["create"]],
            entry.urls["detail"]: [entry.urls["update"], entry.urls["delete"]],
        }
        for url, links in pages.items():
            with self.subTest(url=url):
                self.assertEqual(self.links(url, links), links)
                with without(FEATURES.BOOKKEEPING):
                    self.assertEqual(self.links(url, links), [])

    def test_planning(self):
        team = Team.objects.create(name="Design")
        self.client.force_login(factories.UserFactory.create())
        links = [team.urls["planning"], team.urls["retrospective"]]
        self.assertEqual(self.links(team.urls["detail"], links), links)
        with without(FEATURES.PLANNING):
            self.assertEqual(self.links(team.urls["detail"], links), [])

    def test_reports_without_data(self):
        """Reports which only show something with a feature"""
        self.client.force_login(factories.UserFactory.create())
        for feature, name in [
            (FEATURES.INTERNAL_TYPES, "report_hours_per_type"),
            (FEATURES.PLANNING, "report_planning_vs_logbook"),
            (FEATURES.PROJECTED_GROSS_MARGIN, "report_projected_gross_margin"),
        ]:
            with self.subTest(name=name):
                link = f'href="{reverse(name)}'
                self.assertContains(self.client.get("/"), link)
                with without(feature):
                    self.assertNotContains(self.client.get("/"), link)

    def test_working_time_of_others(self):
        """Links to someone else's working time (e.g. in the warnings mail)
        say that it's your own which is shown"""
        year = factories.YearFactory.create(year=dt.date.today().year)
        user, other = (
            factories.UserFactory.create(working_time_model=year.working_time_model)
            for _i in range(2)
        )
        self.client.force_login(user)
        url = "/report/annual-working-time/?user={}"
        message = "Only personnel administration sees the working time of others."
        with without(FEATURES.PERSONNEL_ADMINISTRATION):
            self.assertIn(message, messages(self.client.get(url.format(other.pk))))
            self.assertNotIn(message, messages(self.client.get(url.format(user.pk))))
        self.assertNotIn(message, messages(self.client.get(url.format(other.pk))))
