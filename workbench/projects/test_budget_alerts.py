import datetime as dt
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.core import mail
from django.core.mail import EmailMessage
from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.offers.models import Offer
from workbench.projects.models import Project
from workbench.projects.tasks import send_budget_alerts
from workbench.tools.testing import html_mail


class BudgetAlertsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def log_cost(self, project, cost):
        service = factories.ServiceFactory.create(project=project)
        factories.LoggedCostFactory.create(service=service, cost=cost)

    def test_no_alert_without_threshold(self):
        """Projects without a threshold are never alerted about"""
        project = factories.ProjectFactory.create()
        self.log_cost(project, Decimal(1000))

        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 0)

    def test_alert_is_sent_once(self):
        """The alert fires when the threshold is reached, and only once"""
        project = factories.ProjectFactory.create(budget_alert_at=Decimal(500))
        self.log_cost(project, Decimal(400))

        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 0)

        self.log_cost(project, Decimal(150))
        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [project.owned_by.email])
        self.assertIn(project.get_absolute_url(), mail.outbox[0].body)

        project.refresh_from_db()
        self.assertIsNotNone(project.budget_alert_sent_at)

        # No second mail for the same threshold.
        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 1)

    def test_html(self):
        """The alert has an HTML version with the links of the plain text,
        projects' titles are escaped"""
        project = factories.ProjectFactory.create(
            budget_alert_at=Decimal(500), title="Relaunch <Beispiel AG>"
        )
        self.log_cost(project, Decimal(600))

        send_budget_alerts()
        (message,) = mail.outbox
        html = html_mail(message)
        self.assertIn(f"<title>{message.subject}</title>", html)
        self.assertIn(
            f'href="{settings.WORKBENCH.URL}{project.get_absolute_url()}"', html
        )
        self.assertIn("Relaunch &lt;Beispiel AG&gt;", html)
        # In the recipient's language
        self.assertIn(f'<html lang="{project.owned_by.language}">', html)
        self.assertNotIn("<Beispiel AG>", html)

    def test_failing_mail(self):
        """Alerts which have been mailed are marked as sent even if a later
        mail fails, so that the next run doesn't mail them again"""
        failed = factories.ProjectFactory.create(budget_alert_at=Decimal(500))
        sent = factories.ProjectFactory.create(budget_alert_at=Decimal(500))
        self.log_cost(sent, Decimal(600))
        self.log_cost(failed, Decimal(600))

        send = EmailMessage.send

        def fail_for_failed(message, *args, **kwargs):
            if message.to == [failed.owned_by.email]:
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            mock.patch.object(EmailMessage, "send", fail_for_failed),
            self.assertRaises(OSError),
        ):
            send_budget_alerts()
        self.assertEqual([m.to for m in mail.outbox], [[sent.owned_by.email]])

        send_budget_alerts()
        self.assertEqual(
            [m.to for m in mail.outbox],
            [[sent.owned_by.email], [failed.owned_by.email]],
        )

    def test_new_threshold_arms_the_alert_again(self):
        """Saving a new threshold clears the sent marker"""
        project = factories.ProjectFactory.create(budget_alert_at=Decimal(500))
        self.log_cost(project, Decimal(600))

        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 1)

        project = Project.objects.get(pk=project.pk)
        project.budget_alert_at = Decimal(1000)
        project.save()
        self.assertIsNone(project.budget_alert_sent_at)

        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 1)  # 600 < 1000

        self.log_cost(project, Decimal(500))
        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 2)

    def test_saving_something_else_keeps_the_sent_marker(self):
        """Unrelated changes do not re-arm the alert"""
        project = factories.ProjectFactory.create(budget_alert_at=Decimal(500))
        self.log_cost(project, Decimal(600))

        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 1)

        project = Project.objects.get(pk=project.pk)
        project.title = "Something else"
        project.save()
        self.assertIsNotNone(project.budget_alert_sent_at)

        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(
        FEATURES={FEATURES.BOOKKEEPING: F.USER, FEATURES.CONTROLLING: F.USER}
    )
    def test_owner_who_left(self):
        """Alerts of owners who left go to the active users with
        bookkeeping"""
        project = factories.ProjectFactory.create(
            budget_alert_at=Decimal(500),
            owned_by=factories.UserFactory.create(is_active=False),
        )
        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING], is_active=False)
        factories.UserFactory.create(_features=[FEATURES.CONTROLLING])
        self.log_cost(project, Decimal(600))

        send_budget_alerts()
        self.assertEqual([m.to for m in mail.outbox], [[bookkeeping.email]])
        self.assertIn(project.get_absolute_url(), mail.outbox[0].body)

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_failing_mail_to_one_of_several(self):
        """People who got an alert don't get it again every night because the
        mail to someone else keeps failing"""
        project = factories.ProjectFactory.create(
            budget_alert_at=Decimal(500),
            owned_by=factories.UserFactory.create(is_active=False),
        )
        failing, fine = (
            factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
            for _i in range(2)
        )
        self.log_cost(project, Decimal(600))
        send = EmailMessage.send

        def fail(message, *args, **kwargs):
            if message.to == [failing.email]:
                raise OSError("Mailbox unavailable")
            return send(message, *args, **kwargs)

        with mock.patch.object(EmailMessage, "send", fail):
            with self.assertRaises(OSError):
                send_budget_alerts()
            send_budget_alerts()
        self.assertEqual([m.to for m in mail.outbox], [[fine.email]])

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_owner_who_left_without_bookkeeping(self):
        """Without people with bookkeeping, alerts of owners who left go to
        the admins, who are told why; admins receiving only their own alerts
        aren't"""
        admin = factories.UserFactory.create(is_admin=True)
        own = factories.ProjectFactory.create(
            budget_alert_at=Decimal(500), owned_by=admin
        )
        self.log_cost(own, Decimal(600))
        send_budget_alerts()
        self.assertEqual([m.to for m in mail.outbox], [[admin.email]])
        self.assertNotIn("bookkeeping", mail.outbox[0].body)

        project = factories.ProjectFactory.create(
            budget_alert_at=Decimal(500),
            owned_by=factories.UserFactory.create(is_active=False),
        )
        self.log_cost(project, Decimal(600))
        send_budget_alerts()
        self.assertEqual([m.to for m in mail.outbox[1:]], [[admin.email]])
        self.assertIn("nobody has the feature bookkeeping", mail.outbox[1].body)
        self.assertIn(project.get_absolute_url(), mail.outbox[1].body)

    def test_alert_language(self):
        """Alerts are in the language of their recipient"""
        project = factories.ProjectFactory.create(
            budget_alert_at=Decimal(500),
            owned_by=factories.UserFactory.create(language="de"),
        )
        self.log_cost(project, Decimal(600))
        send_budget_alerts()
        self.assertEqual(mail.outbox[0].subject, "Budgetwarnung")
        self.assertIn("Kostendach", mail.outbox[0].body)
        self.assertIn(project.get_absolute_url(), mail.outbox[0].body)

    def test_closed_projects_are_skipped(self):
        """Closed projects do not produce alerts anymore"""
        project = factories.ProjectFactory.create(
            budget_alert_at=Decimal(500), closed_on=dt.date.today()
        )
        self.log_cost(project, Decimal(600))

        send_budget_alerts()
        self.assertEqual(len(mail.outbox), 0)

    def accepted_offer(self, project, cost, *, is_budget_retainer=False):
        offer = factories.OfferFactory.create(
            project=project,
            status=Offer.ACCEPTED,
            is_budget_retainer=is_budget_retainer,
        )
        # The offer total is derived from its services.
        factories.ServiceFactory.create(project=project, offer=offer, cost=cost)
        offer.save()
        offer.refresh_from_db()
        return offer

    def test_form_offers_percentages_of_the_cost_cap(self):
        """The form suggests percentages of the accepted offers total"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        # No accepted offers yet: only the currency hint, no shortcuts.
        response = self.client.get(project.urls["update"])
        self.assertContains(response, "the logged cost reaches (CHF)")
        self.assertNotContains(response, "Cost cap:")

        offer = self.accepted_offer(project, Decimal(20000))
        self.assertEqual(offer.total_excl_tax, Decimal(20000))
        self.accepted_offer(project, Decimal(5000), is_budget_retainer=True)

        response = self.client.get(project.urls["update"])
        # The budget retainer is added to the other accepted offers.
        self.assertContains(response, "Cost cap: 25’000.00")
        self.assertContains(response, 'data-field-value="18750.00">75%</a>')
        self.assertContains(response, 'data-field-value="20000.00">80%</a>')
        self.assertContains(response, 'data-field-value="22500.00">90%</a>')
