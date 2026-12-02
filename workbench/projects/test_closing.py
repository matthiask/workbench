import datetime as dt
from decimal import Decimal

from django.core import mail
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.deals.models import ClosingType, Deal
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.projects.closing import (
    close_old_projects,
    keep_open,
    old_projects,
)
from workbench.projects.models import Project
from workbench.tools.testing import html_mail


LONG_AGO = timezone.make_aware(dt.datetime(2026, 1, 5, 9, 0))
# Mondays
MONDAY = dt.date(2026, 11, 2)
TWO_WEEKS_LATER = dt.date(2026, 11, 16)


def old_project(**kwargs):
    """A project created long ago with work logged in June"""
    project = factories.ProjectFactory.create(created_at=LONG_AGO, **kwargs)
    service = factories.ServiceFactory.create(project=project, effort_rate=100)
    factories.LoggedHoursFactory.create(
        service=service, hours=2, rendered_on=dt.date(2026, 6, 15)
    )
    return project


def offer(project, **kwargs):
    return factories.OfferFactory.create(
        project=project, owned_by=project.owned_by, created_at=LONG_AGO, **kwargs
    )


@travel("2026-11-02 08:00")
class OldProjectsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_old_projects(self):
        """Orders and maintenance projects without activity for 120 days are
        to be closed, unless something which closing would lose keeps them
        open"""
        old = old_project()
        maintenance = old_project(type=Project.MAINTENANCE)
        old_project(type=Project.INTERNAL)
        recent = old_project()
        factories.LoggedCostFactory.create(
            service=recent.services.get(), cost=10, rendered_on=dt.date(2026, 8, 1)
        )
        kept = old_project()
        keep_open(kept)

        in_preparation = old_project()
        factories.InvoiceFactory.create(
            project=in_preparation,
            customer=in_preparation.customer,
            contact=in_preparation.contact,
            invoiced_on=dt.date(2026, 5, 1),
            status=Invoice.IN_PREPARATION,
        )
        planned = old_project()
        factories.PlannedWorkFactory.create(
            project=planned, weeks=[MONDAY + dt.timedelta(days=7)]
        )
        not_invoiced = old_project()
        accepted = offer(
            not_invoiced,
            status=Offer.ACCEPTED,
            offered_on=dt.date(2026, 3, 1),
            valid_until=dt.date(2026, 3, 31),
            closed_on=dt.date(2026, 3, 10),
        )
        factories.ServiceFactory.create(project=not_invoiced, offer=accepted, cost=1000)
        accepted.save()

        rows = old_projects()
        self.assertEqual(
            {row["project"] for row in rows["to_close"]}, {old, maintenance}
        )
        stale = {row["project"]: row["reasons"] for row in rows["stale"]}
        self.assertEqual(set(stale), {in_preparation, planned, not_invoiced})
        self.assertEqual(stale[in_preparation], ["An invoice is in preparation."])
        self.assertIn("1’000.00 of accepted offers", stale[not_invoiced][0])
        # The work not invoiced, valued at the service's rate
        self.assertEqual(rows["to_close"][0]["work"]["value"], Decimal("200.00"))

    def test_accepted_offer_back_in_preparation(self):
        """An accepted offer put back into preparation keeps the project
        open: closing would accept it again without invoicing it"""
        project = old_project()
        accepted = offer(
            project,
            status=Offer.ACCEPTED,
            offered_on=dt.date(2026, 3, 1),
            valid_until=dt.date(2026, 3, 31),
            closed_on=dt.date(2026, 3, 10),
        )
        factories.ServiceFactory.create(project=project, offer=accepted, cost=1000)
        accepted.status = Offer.IN_PREPARATION
        accepted.closed_on = None
        accepted.save()

        rows = old_projects()
        self.assertEqual(rows["to_close"], [])
        self.assertEqual([row["project"] for row in rows["stale"]], [project])

    def test_page_only_while_to_be_closed(self):
        """The project page only announces the closing while the project is
        still to be closed"""
        project = old_project()
        self.client.force_login(project.owned_by)
        close_old_projects(today=MONDAY)
        self.assertContains(
            self.client.get(project.get_absolute_url()), "Will be closed on"
        )
        factories.PlannedWorkFactory.create(
            project=project, weeks=[dt.date(2026, 12, 7)]
        )
        self.assertNotContains(
            self.client.get(project.get_absolute_url()), "Will be closed on"
        )

    def test_announce_and_close(self):
        """Mondays announce old projects, two weeks later they are closed
        with their offers and deals; owners and the people with
        productivity are told"""
        project = old_project()
        sent = offer(
            project,
            status=Offer.OFFERED,
            offered_on=dt.date(2026, 5, 1),
            valid_until=dt.date(2026, 5, 31),
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        draft = offer(project)
        deal = factories.DealFactory.create(created_at=LONG_AGO)
        deal.related_offers.add(sent, draft)
        manager = factories.UserFactory.create(_features=[FEATURES.PRODUCTIVITY])

        with override_settings(FEATURES={FEATURES.PRODUCTIVITY: F.USER}):
            # Only on Mondays
            close_old_projects(today=MONDAY + dt.timedelta(days=1))
            self.assertEqual(len(mail.outbox), 0)

            close_old_projects(today=MONDAY)
            project.refresh_from_db()
            self.assertEqual(project.close_announced_on, MONDAY)
            (message,) = mail.outbox
            self.assertEqual(message.to, [project.owned_by.email])
            self.assertIn("16.11.2026", message.body)
            self.assertIn(str(sent), html_mail(message))

            # Not closed before two weeks have passed, announced only once
            mail.outbox.clear()
            close_old_projects(today=MONDAY + dt.timedelta(days=7))
            project.refresh_from_db()
            self.assertIsNone(project.closed_on)
            self.assertEqual(project.close_announced_on, MONDAY)

            mail.outbox.clear()
            close_old_projects(today=TWO_WEEKS_LATER)
            project.refresh_from_db()
            self.assertEqual(project.closed_on, TWO_WEEKS_LATER)
            sent.refresh_from_db()
            draft.refresh_from_db()
            deal.refresh_from_db()
            self.assertEqual(sent.status, Offer.DECLINED)
            self.assertEqual(draft.status, Offer.DISCARDED)
            self.assertEqual(deal.status, Deal.DECLINED)
            self.assertEqual(deal.closing_type.key, ClosingType.PROJECT_CLOSED)
            self.assertNotIn(deal.closing_type, ClosingType.objects.selectable())

            owner, digest = sorted(
                mail.outbox, key=lambda m: m.to != [project.owned_by.email]
            )
            self.assertEqual(digest.to, [manager.email])
            for message in [owner, digest]:
                self.assertIn(str(sent), message.body)
                self.assertIn("200.00", html_mail(message))

    def test_activity_and_keeping_open(self):
        """Activity after the announcement or keeping the project open stops
        the closing, it's announced again once it's old again"""
        project = old_project()
        close_old_projects(today=MONDAY)
        factories.LoggedHoursFactory.create(
            service=project.services.get(), rendered_on=dt.date(2026, 11, 3)
        )
        close_old_projects(today=TWO_WEEKS_LATER)
        project.refresh_from_db()
        self.assertIsNone(project.closed_on)

        other = old_project()
        close_old_projects(today=MONDAY)
        with travel("2026-11-05 12:00"):
            keep_open(other)
        close_old_projects(today=TWO_WEEKS_LATER)
        other.refresh_from_db()
        self.assertIsNone(other.closed_on)
        self.assertEqual(other.keep_open_until, dt.date(2027, 3, 5))

    def test_heads_up(self):
        """Work not invoiced from CHF 500 stands out"""
        project = old_project()
        factories.LoggedHoursFactory.create(
            service=project.services.get(), hours=5, rendered_on=dt.date(2026, 6, 16)
        )
        close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        self.assertIn("Invoice it by 16.11.2026", message.body)
        self.assertIn("700.00 not invoiced", html_mail(message))

    def test_heads_up_with_hours_without_rate(self):
        """Hours without rate are listed next to the heads-up too"""
        project = old_project()
        factories.LoggedHoursFactory.create(
            service=project.services.get(), hours=5, rendered_on=dt.date(2026, 6, 16)
        )
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            hours=3,
            rendered_on=dt.date(2026, 6, 16),
        )
        close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        self.assertIn("Not invoiced, without rate", message.body)
        self.assertIn("Not invoiced, without rate", html_mail(message))


@travel("2026-11-02 08:00")
class KeepOpenTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_project_page(self):
        """The project page shows the announced closing and keeps the project
        open"""
        project = old_project()
        self.client.force_login(project.owned_by)
        close_old_projects(today=MONDAY)

        response = self.client.get(project.get_absolute_url())
        self.assertContains(response, "Will be closed on 16.11.2026")
        self.assertContains(response, project.urls["keep_open"])
        response = self.client.get(Project.urls["list"] + "?s=to-be-closed")
        self.assertContains(response, project.get_absolute_url())

        response = self.client.post(project.urls["keep_open"])
        self.assertRedirects(response, project.get_absolute_url())
        project.refresh_from_db()
        self.assertEqual(project.keep_open_until, dt.date(2027, 3, 2))
        response = self.client.get(project.get_absolute_url())
        self.assertNotContains(response, "Will be closed on")
        self.assertContains(response, "Kept open until 02.03.2027")

    def test_api(self):
        """The API keeps projects open too, not closed ones"""
        project = old_project()
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.code}/keep-open/"

        response = self.client.post(url + "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["keep_open_until"], "2027-03-02")
        project.refresh_from_db()
        self.assertIsNone(project.keep_open_until)

        response = self.client.post(url)
        self.assertEqual(response.status_code, 200, response.content)
        project.refresh_from_db()
        self.assertEqual(project.keep_open_until, dt.date(2027, 3, 2))

        Project.objects.filter(pk=project.pk).update(closed_on=MONDAY)
        self.assertEqual(self.client.post(url).status_code, 422)
