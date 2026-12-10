import datetime as dt

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext, override_settings

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.awt.models import Absence
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.planning.models import PlannedWork
from workbench.tools.validation import in_days, monday
from workbench.views import NEEDS_ACTION_SHOWN


class NeedsActionTest(TestCase):
    @override_settings(FEATURES={FEATURES.DEALS: F.ALWAYS})
    def test_long_categories(self):
        """Long categories show their first entries, the others on request"""
        user = factories.UserFactory.create()
        deals = [
            factories.DealFactory.create(owned_by=user, title=f"Deal {i}")
            for i in range(NEEDS_ACTION_SHOWN + 2)
        ]
        self.client.force_login(user)

        response = self.client.get("/")
        self.assertContains(response, "Show 2 more")
        self.assertContains(response, "wb-more", count=2)
        for deal in deals:
            self.assertContains(response, deal.get_absolute_url())

        # "Show 1 more" would take as much space as the entry itself
        deals[0].delete()
        response = self.client.get("/")
        self.assertNotContains(response, "wb-more")
        self.assertContains(response, deals[-1].get_absolute_url())

    def test_provisional_planned_work(self):
        """Provisional work of closed projects isn't actionable anymore, work
        of declined offers is marked"""
        user = factories.UserFactory.create()
        work = factories.PlannedWorkFactory.create(
            user=user, is_provisional=True, weeks=[monday()]
        )
        self.assertEqual(
            list(PlannedWork.objects.maybe_actionable(user=user)),
            [work],
        )
        self.client.force_login(user)

        offer = factories.OfferFactory.create(
            project=work.project, status=Offer.DECLINED
        )
        work.offer = offer
        work.save()
        response = self.client.get("/")
        self.assertContains(response, work.get_absolute_url())
        self.assertContains(response, '<span class="badge text-bg-danger">Declined')

        work.project.closed_on = dt.date.today()
        work.project.save()
        response = self.client.get("/")
        self.assertNotContains(response, work.get_absolute_url())

    def test_offers(self):
        """Offers in preparation on closed projects can't lead anywhere, the
        others are sorted by what needs to be done first"""
        user = factories.UserFactory.create()
        closed = factories.OfferFactory.create(owned_by=user)
        closed.project.closed_on = dt.date.today()
        closed.project.save()
        preparing = factories.OfferFactory.create(owned_by=user)
        expired = factories.OfferFactory.create(
            owned_by=user,
            status=Offer.OFFERED,
            offered_on=in_days(-60),
            valid_until=in_days(-30),
        )
        valid = factories.OfferFactory.create(
            owned_by=user,
            status=Offer.OFFERED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
        )

        self.assertEqual(
            list(Offer.objects.maybe_actionable(user=user)),
            [expired, valid, preparing],
        )

    def test_order(self):
        """Deals by their expected decision, invoices overdue first"""
        user = factories.UserFactory.create()
        overdue = factories.DealFactory.create(
            owned_by=user, decision_expected_on=in_days(-10)
        )
        later = factories.DealFactory.create(
            owned_by=user, decision_expected_on=in_days(20)
        )
        newer = factories.DealFactory.create(
            owned_by=user, decision_expected_on=in_days(10)
        )
        self.assertEqual(
            list(Deal.objects.maybe_actionable(user=user)), [overdue, newer, later]
        )

        for probability in [Deal.NORMAL, Deal.HIGH]:
            factories.DealFactory.create(
                owned_by=user,
                probability=probability,
                decision_expected_on=in_days(210),
            )
        self.assertEqual(
            list(Deal.objects.maybe_actionable(user=user)), [overdue, newer, later]
        )

        sent = factories.InvoiceFactory.create(
            subtotal=100,
            owned_by=user,
            status=Invoice.SENT,
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
        )
        # Invoices in preparation have a due date too
        preparing = factories.InvoiceFactory.create(
            subtotal=100, owned_by=user, invoiced_on=in_days(-90), due_on=in_days(-60)
        )
        self.assertEqual(
            list(Invoice.objects.maybe_actionable(user=user)), [sent, preparing]
        )

    def test_postponed_reminders(self):
        """Overdue invoices whose reminders have been postponed aren't
        listed until the postponement is over"""
        user = factories.UserFactory.create()
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            owned_by=user,
            status=Invoice.SENT,
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
            postpone_reminders_until=in_days(10),
        )
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=user)), [])

        invoice.postpone_reminders_until = dt.date.today()
        invoice.save()
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=user)), [invoice])

    @override_settings(FEATURES={FEATURES.DEALS: F.ALWAYS})
    def test_offers_of_listed_deals(self):
        """Offers of deals listed already don't need to be listed again"""
        user = factories.UserFactory.create()
        offer = factories.OfferFactory.create(owned_by=user)
        deal = factories.DealFactory.create(owned_by=user)
        deal.related_offers.add(offer)
        self.assertEqual(list(Offer.objects.maybe_actionable(user=user)), [])

        # The deal of somebody else isn't listed
        deal.owned_by = factories.UserFactory.create()
        deal.save()
        self.assertEqual(list(Offer.objects.maybe_actionable(user=user)), [offer])

    @override_settings(FEATURES={FEATURES.DEALS: F.ALWAYS})
    def test_deals_of_closed_projects(self):
        """Open deals whose projects are all closed (e.g. after closing
        declined their other offers) need a decision, also when they
        wouldn't be listed otherwise; they're listed once"""
        user = factories.UserFactory.create()
        closed = factories.ProjectFactory.create(closed_on=in_days(-1))
        accepted = factories.OfferFactory.create(project=closed, status=Offer.ACCEPTED)
        stale = factories.DealFactory.create(
            owned_by=user,
            probability=Deal.LOW,
            decision_expected_on=in_days(-200),
        )
        stale.related_offers.add(accepted)
        # Projects linked directly count too
        maintenance = factories.DealFactory.create(owned_by=user)
        maintenance.related_projects.add(closed)
        # Still something to win
        running = factories.DealFactory.create(owned_by=user)
        running.related_offers.add(factories.OfferFactory.create(status=Offer.OFFERED))
        running.related_projects.add(closed)
        # No projects at all
        empty = factories.DealFactory.create(owned_by=user)

        self.assertEqual(set(Deal.objects.projects_closed()), {stale, maintenance})
        self.client.force_login(user)
        rows = {
            row["verbose_name_plural"]: set(row["objects"])
            for row in self.client.get("/").context["needs_action"]
        }
        self.assertEqual(rows["Deals of closed projects"], {stale, maintenance})
        self.assertEqual(rows["deals"], {running, empty})

        # wb me and wb deals list them too
        deals = self.client.get("/api/me/overview/").json()["deals"]
        self.assertEqual(
            {deal["id"] for deal in deals},
            {stale.pk, maintenance.pk, running.pk, empty.pk},
        )

    def test_invoices_of_inactive_users(self):
        """Invoices of people who left are listed for those who worked on
        the open project during the last 30 days, not for everyone"""
        user = factories.UserFactory.create()
        inactive = factories.UserFactory.create(is_active=False)
        project = factories.ProjectFactory.create(owned_by=inactive)
        invoice = factories.InvoiceFactory.create(
            owned_by=inactive, project=project, customer=project.customer
        )
        factories.InvoiceFactory.create(owned_by=inactive)
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=user)), [])

        hours = factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_by=user,
            rendered_on=in_days(-31),
        )
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=user)), [])

        hours.rendered_on = in_days(-30)
        hours.save()
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=user)), [invoice])

        project.closed_on = dt.date.today()
        project.save()
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=user)), [])

    def test_overdue_invoices_of_inactive_users_without_open_project(self):
        """Overdue invoices of people who left without open project go to
        the active owner of the closed project, else to bookkeeping"""
        inactive = factories.UserFactory.create(is_active=False)
        owner = factories.UserFactory.create()
        user = factories.UserFactory.create()
        controlling = factories.UserFactory.create(_features=[FEATURES.CONTROLLING])
        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        project = factories.ProjectFactory.create(
            owned_by=owner, closed_on=dt.date.today()
        )
        overdue = {
            "owned_by": inactive,
            "status": Invoice.SENT,
            "invoiced_on": in_days(-60),
            "due_on": in_days(-30),
        }
        on_project = factories.InvoiceFactory.create(
            subtotal=100, **overdue, project=project, customer=project.customer
        )
        without_project = factories.InvoiceFactory.create(subtotal=100, **overdue)

        with override_settings(
            FEATURES={FEATURES.BOOKKEEPING: F.USER, FEATURES.CONTROLLING: F.USER}
        ):
            self.assertEqual(list(Invoice.objects.maybe_actionable(user=user)), [])
            self.assertEqual(
                list(Invoice.objects.maybe_actionable(user=controlling)), []
            )
            self.assertEqual(
                list(Invoice.objects.maybe_actionable(user=owner)), [on_project]
            )
            self.assertEqual(
                list(Invoice.objects.maybe_actionable(user=bookkeeping)),
                [without_project],
            )

            project.owned_by = inactive
            project.save()
            self.assertEqual(
                set(Invoice.objects.maybe_actionable(user=bookkeeping)),
                {on_project, without_project},
            )

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_overdue_invoices_of_inactive_users_without_bookkeeping(self):
        """Without people with bookkeeping, overdue invoices of people who
        left without open project go to the admins"""
        admin = factories.UserFactory.create(is_admin=True)
        user = factories.UserFactory.create()
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            owned_by=factories.UserFactory.create(is_active=False),
            status=Invoice.SENT,
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
        )
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=user)), [])
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=admin)), [invoice])

        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        self.assertEqual(list(Invoice.objects.maybe_actionable(user=admin)), [])
        self.assertEqual(
            list(Invoice.objects.maybe_actionable(user=bookkeeping)), [invoice]
        )

    @override_settings(
        FEATURES={
            FEATURES.CONTROLLING: F.USER,
            FEATURES.PERSONNEL_ADMINISTRATION: F.USER,
            FEATURES.DEALS: F.USER,
        }
    )
    def test_everyone_respects_the_viewers_features(self):
        """The list of everyone only shows what the viewer may see"""
        boss = factories.UserFactory.create(
            _features=[
                FEATURES.CONTROLLING,
                FEATURES.PERSONNEL_ADMINISTRATION,
                FEATURES.DEALS,
            ]
        )
        factories.OfferFactory.create(owned_by=boss, title="Secret offer title")
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/needs-action/")
        self.assertNotContains(response, "Secret offer title")

        self.client.force_login(boss)
        response = self.client.get("/needs-action/")
        self.assertContains(response, "Secret offer title")

    @override_settings(
        FEATURES={
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.DEALS: F.ALWAYS,
            FEATURES.PERSONNEL_ADMINISTRATION: F.ALWAYS,
            FEATURES.PLANNING: F.ALWAYS,
        }
    )
    def test_everyone_lists_shared_items_once(self):
        """What everyone with a feature sees is listed and computed once, not
        for every user"""
        inactive = factories.UserFactory.create(is_active=False)
        deal = factories.DealFactory.create(owned_by=inactive)
        recurring = factories.RecurringInvoiceFactory.create(owned_by=inactive)
        absence = factories.AbsenceFactory.create(reason=Absence.PAID)
        factories.UserFactory.create_batch(2)
        self.client.force_login(absence.user)

        response = self.client.get("/needs-action/")
        self.assertContains(response, "Deals of people who left", count=1)
        for obj in [deal, recurring, absence]:
            self.assertContains(response, obj.get_absolute_url(), count=1)

        def queries():
            with CaptureQueriesContext(connection) as context:
                self.client.get("/needs-action/")
            return len(context)

        before = queries()
        factories.UserFactory.create_batch(4)
        # Planned work, deals, deals of closed projects, offers, invoices
        # and old projects per user
        self.assertEqual(queries() - before, 4 * 6)
