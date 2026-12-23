import datetime as dt
from unittest import mock

from django.core import mail
from django.core.mail import EmailMessage
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.translation import override

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.awt.models import Absence
from workbench.cleanup import (
    _offer,
    down_payment_missing,
    maintenance_not_invoiced,
    projections_missing,
    projections_overdue,
    ready_to_close,
    sections,
    send_cleanup_mails,
    without_budget,
    without_email,
    work_started,
)
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.planning.models import PlannedWork
from workbench.projects.models import BudgetTransfer, InternalType, Project
from workbench.tools.formats import local_date_format
from workbench.tools.testing import MODAL, html_mail
from workbench.tools.validation import in_days, monday, month_range


def transfer_budget(*, to_project, amount):
    return BudgetTransfer.objects.create(
        from_project=factories.ProjectFactory.create(),
        to_project=to_project,
        title="Budget",
        amount=amount,
        created_by=to_project.owned_by,
    )


class CleanupTest(TestCase):
    @override_settings(
        FEATURES={FEATURES.DEALS: F.ALWAYS, FEATURES.CONTROLLING: F.ALWAYS}
    )
    def test_page(self):
        """The dashboard counts the recommendations, the page lists them with
        their actions, also those of others and of people who left"""
        user = factories.UserFactory.create()
        deal = factories.DealFactory.create(owned_by=user)
        offer = factories.OfferFactory.create(
            owned_by=user,
            status=Offer.OFFERED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
        )
        self.client.force_login(user)

        response = self.client.get("/")
        self.assertContains(response, ">2</span>")
        self.assertContains(response, "clean-up actions")

        # The start page's count is cached, the user's page refreshes it
        factories.DealFactory.create(owned_by=user)
        self.assertContains(self.client.get("/"), ">2</span>")

        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(self.client.get("/"), ">3</span>")
        self.assertContains(response, f"{deal.urls['set_status']}?status=20")
        self.assertContains(response, f"{offer.urls['set_status']}?status=30")
        self.assertContains(response, f"{offer.urls['set_status']}?status=40")

        other = factories.UserFactory.create()
        response = self.client.get(f"/cleanup/?user={other.pk}")
        self.assertContains(response, "Nothing to clean up.")
        self.client.force_login(other)
        response = self.client.get("/")
        self.assertNotContains(response, "clean-up action")
        self.assertContains(response, "Clean-up")
        response = self.client.get(f"/cleanup/?user={user.pk}")
        self.assertContains(response, offer.get_absolute_url())

        user.is_active = False
        user.save()
        response = self.client.get("/cleanup/?user=0")
        self.assertContains(response, deal.get_absolute_url())
        # Offers go to the owner of their project
        self.assertNotContains(response, offer.get_absolute_url())
        response = self.client.get(f"/cleanup/?user={offer.project.owned_by.pk}")
        self.assertContains(response, offer.get_absolute_url())
        self.assertEqual(self.client.get(f"/cleanup/?user={user.pk}").status_code, 404)
        self.assertEqual(self.client.get("/cleanup/?user=x").status_code, 404)

        # Everyone: each object once
        response = self.client.get("/cleanup/?user=")
        self.assertContains(response, f'href="{deal.get_absolute_url()}"', count=1)
        self.assertContains(response, f'href="{offer.get_absolute_url()}"', count=1)
        self.assertRedirects(self.client.get("/needs-action/"), "/cleanup/")
        self.assertContains(self.client.get("/"), "/cleanup/?user=-1")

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
        # The project owner too, also if they don't want mails about changes
        work.project.suppress_planning_update_mails = True
        work.project.save()
        self.assertEqual(
            list(PlannedWork.objects.maybe_actionable(user=work.project.owned_by)),
            [work],
        )
        self.client.force_login(user)

        offer = factories.OfferFactory.create(
            project=work.project, status=Offer.DECLINED
        )
        work.offer = offer
        work.save()
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(response, work.get_absolute_url())
        self.assertContains(response, '<span class="badge text-bg-danger">Declined')

        work.project.closed_on = dt.date.today()
        work.project.save()
        response = self.client.get("/cleanup/?user=-1")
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

    def test_offer_actions(self):
        """Offers which have been sent are declined, not discarded, also while
        they're being revised"""
        offer = factories.OfferFactory.create()
        url = offer.urls["set_status"]
        self.assertEqual(
            [a["url"] for a in _offer(offer)["actions"]],
            [f"{url}?status={Offer.OFFERED}", f"{url}?status={Offer.DISCARDED}"],
        )
        offer.offered_on = in_days(-10)
        self.assertEqual(
            [a["url"] for a in _offer(offer)["actions"]],
            [f"{url}?status={Offer.OFFERED}", f"{url}?status={Offer.DECLINED}"],
        )

        # Offers accepted before and put back into preparation for editing
        # are accepted again, on the date they were accepted
        offer.status = Offer.ACCEPTED
        offer.valid_until = in_days(50)
        offer.closed_on = in_days(-5)
        offer.save()
        offer.status = Offer.IN_PREPARATION
        offer.closed_on = None
        offer.save()
        entry = _offer(offer)
        self.assertEqual(
            [a["url"] for a in entry["actions"]],
            [f"{url}?status={Offer.ACCEPTED}", f"{url}?status={Offer.DECLINED}"],
        )
        self.assertIn(local_date_format(in_days(-5)), entry["note"])
        self.client.force_login(offer.owned_by)
        response = self.client.get(f"{url}?status={Offer.ACCEPTED}", headers=MODAL)
        self.assertEqual(response.context["form"]["closed_on"].value(), in_days(-5))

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

        # Decisions long overdue are listed too, whatever their probability:
        # the deal has to be closed or its decision postponed
        long_overdue = factories.DealFactory.create(
            owned_by=user, probability=Deal.LOW, decision_expected_on=in_days(-200)
        )
        self.assertEqual(
            list(Deal.objects.maybe_actionable(user=user)),
            [long_overdue, overdue, newer, later],
        )
        long_overdue.delete()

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
        deal = factories.DealFactory.create(owned_by=user, project=offer.project)
        self.assertEqual(list(Offer.objects.maybe_actionable(user=user)), [])

        # The deal of somebody else isn't listed
        deal.owned_by = factories.UserFactory.create()
        deal.save()
        self.assertEqual(list(Offer.objects.maybe_actionable(user=user)), [offer])

    @override_settings(FEATURES={FEATURES.DEALS: F.ALWAYS})
    def test_deals_of_closed_projects(self):
        """Open deals whose project is closed need a decision, also when they
        wouldn't be listed otherwise; they're listed once"""
        user = factories.UserFactory.create()
        closed = factories.ProjectFactory.create(closed_on=in_days(-1))
        stale = factories.DealFactory.create(
            owned_by=user,
            probability=Deal.LOW,
            decision_expected_on=in_days(-200),
            project=closed,
        )
        own = factories.DealFactory.create(owned_by=user, project=closed)
        # Still something to win
        running = factories.DealFactory.create(
            owned_by=user, project=factories.ProjectFactory.create()
        )
        # No project at all
        empty = factories.DealFactory.create(owned_by=user)

        self.assertEqual(set(Deal.objects.projects_closed()), {stale, own})
        self.client.force_login(user)
        rows = {
            section["key"]: {item["object"] for item in section["items"]}
            for section in self.client.get("/cleanup/?user=-1").context["sections"]
        }
        self.assertEqual(rows["deals-closed-projects"], {stale, own})
        self.assertEqual(rows["deals"], {running, empty})

        # wb me and wb deals list them too
        deals = self.client.get("/api/me/overview/").json()["deals"]
        self.assertEqual(
            {deal["id"] for deal in deals},
            {stale.pk, running.pk, empty.pk, own.pk},
        )

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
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

    def test_invoices_in_preparation_of_inactive_users_without_open_project(self):
        """Invoices in preparation of people who left without open project
        (e.g. of their recurring invoices) are on "People who left" and go to
        bookkeeping like overdue ones"""
        inactive = factories.UserFactory.create(is_active=False)
        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        invoice = factories.InvoiceFactory.create(subtotal=100, owned_by=inactive)
        self.assertEqual(invoice.status, Invoice.IN_PREPARATION)
        with override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER}):
            self.assertEqual(
                list(Invoice.objects.maybe_actionable(user=bookkeeping)), [invoice]
            )
        self.assertEqual(list(Invoice.objects.maybe_actionable()), [invoice])

    def test_invoices_of_inactive_users_on_their_open_projects(self):
        """Invoices of people who left on open projects of people who left
        (e.g. the projects of their recurring invoices) nobody active worked
        on recently are on "People who left" and go to bookkeeping"""
        inactive = factories.UserFactory.create(is_active=False)
        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        project = factories.ProjectFactory.create(owned_by=inactive)
        invoice = factories.InvoiceFactory.create(
            project=project, subtotal=100, owned_by=inactive
        )
        overdue = factories.InvoiceFactory.create(
            project=project,
            subtotal=100,
            owned_by=inactive,
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
            status=Invoice.SENT,
        )
        with override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER}):
            self.assertEqual(
                set(Invoice.objects.maybe_actionable(user=bookkeeping)),
                {invoice, overdue},
            )
        self.assertEqual(set(Invoice.objects.maybe_actionable()), {invoice, overdue})

        # Someone active working on the project takes care of them
        service = factories.ServiceFactory.create(project=project)
        hours = factories.LoggedHoursFactory.create(service=service)
        self.assertEqual(set(Invoice.objects.maybe_actionable()), set())
        self.assertEqual(
            set(Invoice.objects.maybe_actionable(user=hours.rendered_by)),
            {invoice, overdue},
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
    def test_others_respect_the_viewers_features(self):
        """The recommendations of others only show what the viewer may see"""
        boss = factories.UserFactory.create(
            _features=[
                FEATURES.CONTROLLING,
                FEATURES.PERSONNEL_ADMINISTRATION,
                FEATURES.DEALS,
            ]
        )
        factories.OfferFactory.create(owned_by=boss, title="Secret offer title")
        absence = factories.AbsenceFactory.create(reason=Absence.PAID)
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get(f"/cleanup/?user={boss.pk}")
        self.assertNotContains(response, "Secret offer title")
        self.assertNotContains(response, absence.get_absolute_url())

        self.client.force_login(boss)
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(response, "Secret offer title")
        # Paid leave is confirmed by personnel administration
        self.assertContains(response, absence.get_absolute_url())

    @override_settings(
        FEATURES={
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.DEALS: F.ALWAYS,
        }
    )
    def test_people_who_left(self):
        """What people who left leave behind is listed on its own, not for
        everyone"""
        inactive = factories.UserFactory.create(is_active=False)
        deal = factories.DealFactory.create(owned_by=inactive)
        recurring = factories.RecurringInvoiceFactory.create(owned_by=inactive)
        self.client.force_login(factories.UserFactory.create())

        response = self.client.get("/cleanup/?user=-1")
        self.assertNotContains(response, deal.get_absolute_url())
        response = self.client.get("/cleanup/?user=0")
        for obj in [deal, recurring]:
            self.assertContains(response, f'href="{obj.get_absolute_url()}"', count=1)

    def test_provisional_work_of_people_who_left(self):
        """Provisional work nobody active is responsible for goes to the
        people who left"""
        left = factories.UserFactory.create(is_active=False)
        work = factories.PlannedWorkFactory.create(
            project=factories.ProjectFactory.create(owned_by=left),
            user=left,
            created_by=left,
            is_provisional=True,
            weeks=[monday()],
        )
        # Still someone's: its creator
        kept = factories.PlannedWorkFactory.create(
            project=factories.ProjectFactory.create(owned_by=left),
            user=left,
            created_by=factories.UserFactory.create(),
            is_provisional=True,
            weeks=[monday()],
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/cleanup/?user=0")
        self.assertContains(response, work.get_absolute_url())
        self.assertNotContains(response, kept.get_absolute_url())

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS})
    def test_down_payment_missing(self):
        """Open orders with an accepted offer or logged hours and no invoice
        get a down payment invoice"""
        user = factories.UserFactory.create()
        accepted = factories.ProjectFactory.create(owned_by=user, title="Accepted")
        factories.OfferFactory.create(
            project=accepted, status=Offer.ACCEPTED, offered_on=in_days(-5)
        )
        accepted.offers.update(total_excl_tax=1000)
        logged = factories.ProjectFactory.create(owned_by=user, title="Logged")
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=logged, effort_rate=100),
            hours=3,
        )
        # Nothing to invoice yet
        factories.ProjectFactory.create(owned_by=user)
        # Maintenance is invoiced periodically, internal projects never
        for type in [Project.MAINTENANCE, Project.INTERNAL]:
            project = factories.ProjectFactory.create(owned_by=user, type=type)
            factories.LoggedHoursFactory.create(
                service=factories.ServiceFactory.create(project=project)
            )
        # Invoiced already, also with a cancelled invoice
        invoiced = factories.ProjectFactory.create(owned_by=user)
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=invoiced)
        )
        factories.InvoiceFactory.create(
            project=invoiced, customer=invoiced.customer, owned_by=user
        )
        factories.InvoiceFactory.create(
            project=logged,
            customer=logged.customer,
            owned_by=user,
            status=Invoice.CANCELED,
        )

        self.assertEqual(list(down_payment_missing(user)), [accepted, logged])

        # Budget transferred to the project pays for its work, if it covers
        # 90% of the logged work
        transfer = transfer_budget(to_project=logged, amount=269)
        self.assertEqual(list(down_payment_missing(user)), [accepted, logged])
        transfer.amount = 270
        transfer.save()
        self.assertEqual(list(down_payment_missing(user)), [accepted])
        transfer.delete()

        self.client.force_login(user)
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(response, "Accepted offers: 1’000.00, logged: 0.0h")
        self.assertContains(
            response,
            "3.0h logged without accepted offer. Acquisition work belongs on an"
            " internal project.",
        )
        self.assertContains(response, logged.urls["update"])

        # Acquisition is outreach
        InternalType.objects.create(name="Outreach", percentage=10, is_outreach=True)
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(
            response,
            "Acquisition work belongs on an internal project, internal type"
            " Outreach. Ongoing work invoiced by effort is of type"
            " &quot;Maintenance&quot;.",
        )
        self.assertContains(
            response, f"{accepted.urls['createinvoice']}?type=down-payment"
        )
        self.assertEqual(response.context["sections"][0]["key"], "down-payments")

        accepted.closed_on = in_days(0)
        accepted.save()
        self.assertEqual(list(down_payment_missing(user)), [logged])

    @override_settings(
        FEATURES={FEATURES.CONTROLLING: F.ALWAYS, FEATURES.DEALS: F.ALWAYS}
    )
    def test_work_started(self):
        """Offers with logged hours which haven't been accepted are listed
        on their own, also when their deal is listed"""
        user = factories.UserFactory.create()
        offer = factories.OfferFactory.create(
            owned_by=user,
            status=Offer.OFFERED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
        )
        service = factories.ServiceFactory.create(project=offer.project, offer=offer)
        other = factories.OfferFactory.create(owned_by=user)
        factories.DealFactory.create(owned_by=user, project=offer.project)
        self.assertEqual(list(work_started(user)), [])

        factories.LoggedHoursFactory.create(service=service, hours=2)
        self.assertEqual(list(work_started(user)), [offer])

        self.client.force_login(user)
        response = self.client.get("/cleanup/?user=-1")
        rows = {
            section["key"]: [item["object"] for item in section["items"]]
            for section in response.context["sections"]
        }
        self.assertEqual(rows["work-started"], [offer])
        self.assertEqual(rows["offers"], [other])
        self.assertContains(response, "2.0h logged")
        self.assertContains(response, f"{offer.urls['set_status']}?status=30")

        offer.status = Offer.ACCEPTED
        offer.closed_on = in_days(0)
        offer.save()
        self.assertEqual(list(work_started(user)), [])

    @override_settings(
        FEATURES={
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.PROJECTED_GROSS_MARGIN: F.ALWAYS,
        }
    )
    def test_projected_invoices_overdue_on_internal_projects(self):
        """Projections overdue on internal projects are listed too, like in
        the reminder of unsent projected invoices"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user, type=Project.INTERNAL)
        project.projected_invoices.create(invoiced_on=in_days(-40), gross_margin=1000)
        self.assertEqual(
            [(p, p.overdue) for p in projections_overdue(user)], [(project, 1000)]
        )

    @override_settings(
        FEATURES={
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.PROJECTED_GROSS_MARGIN: F.ALWAYS,
        }
    )
    def test_projected_invoices(self):
        """Accepted offers' gross margin neither invoiced nor projected, and
        projections of past months not invoiced; small differences don't
        count"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user)
        offer = factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, offered_on=in_days(-60)
        )
        factories.ServiceFactory.create(
            project=project, offer=offer, effort_rate=100, effort_hours=50
        )
        offer.save()
        self.assertEqual(offer.total_excl_tax, 5000)

        self.assertEqual(
            [(p, p.missing) for p in projections_missing(user)], [(project, 5000)]
        )
        self.assertEqual(projections_overdue(user), [])

        last_month = in_days(-40)
        project.projected_invoices.create(invoiced_on=last_month, gross_margin=3000)
        self.assertEqual(
            [(p, p.missing) for p in projections_missing(user)], [(project, 2000)]
        )
        self.assertEqual(
            [(p, p.overdue) for p in projections_overdue(user)], [(project, 3000)]
        )

        # Invoices dated later this month count, like in the key data and the
        # reminder at the end of the month
        later = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            owned_by=user,
            type=Invoice.FIXED,
            status=Invoice.SENT,
            invoiced_on=month_range()[1],
            due_on=month_range()[1] + dt.timedelta(days=30),
            subtotal=2700,
        )
        self.assertEqual(projections_overdue(user), [])
        later.subtotal = 5000
        later.save()
        self.assertEqual(projections_missing(user), [])
        Invoice.objects.filter(pk=later.pk).delete()

        # Invoicing uses up the projection
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            owned_by=user,
            type=Invoice.FIXED,
            status=Invoice.SENT,
            invoiced_on=in_days(-10),
            subtotal=2700,
        )
        self.assertEqual(projections_overdue(user), [])
        project.projected_invoices.create(invoiced_on=in_days(30), gross_margin=1700)
        self.assertEqual(projections_missing(user), [])

        self.client.force_login(user)
        response = self.client.get("/cleanup/?user=-1")
        self.assertNotContains(response, "Projected invoices")
        project.projected_invoices.filter(invoiced_on=last_month).update(
            gross_margin=3500
        )
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(response, "Projected invoices overdue")
        self.assertContains(response, project.urls["projected_invoices"])

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS})
    def test_ready_to_close(self):
        """Projects without hours for three weeks and nothing left to invoice
        are ready to close"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user)
        Project.objects.filter(pk=project.pk).update(
            created_at=timezone.now() - dt.timedelta(days=30)
        )
        service = factories.ServiceFactory.create(project=project, effort_rate=150)
        hours = factories.LoggedHoursFactory.create(
            service=service, rendered_on=in_days(-10), hours=2
        )
        self.assertEqual(ready_to_close(user), [])

        hours.rendered_on = in_days(-22)
        hours.save()
        # Logged work which hasn't been invoiced keeps it open
        self.assertEqual(ready_to_close(user), [])
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            owned_by=user,
            type=Invoice.FIXED,
            subtotal=hours.hours * service.effort_rate,
        )
        # Invoices in preparation too
        self.assertEqual(ready_to_close(user), [])
        invoice.status = Invoice.SENT
        invoice.save()
        self.assertEqual(ready_to_close(user), [project])
        # Also when dated later this month (like in the key data)
        invoice.invoiced_on = month_range()[1]
        invoice.due_on = invoice.invoiced_on + dt.timedelta(days=30)
        invoice.save()
        self.assertEqual(ready_to_close(user), [project])

        # Projections not invoiced, planned work ahead and offers waiting for
        # a decision keep it open
        projected = project.projected_invoices.create(
            invoiced_on=in_days(10), gross_margin=10000
        )
        self.assertEqual(ready_to_close(user), [])
        projected.delete()
        work = factories.PlannedWorkFactory.create(project=project, weeks=[in_days(14)])
        self.assertEqual(ready_to_close(user), [])
        work.delete()
        offer = factories.OfferFactory.create(project=project)
        self.assertEqual(ready_to_close(user), [])
        offer.delete()

        # Open deals with their decision ahead too (closing them would decline
        # the deal), like the task closing old projects
        deal = factories.DealFactory.create(
            customer=project.customer,
            decision_expected_on=in_days(14),
            project=project,
        )
        self.assertEqual(ready_to_close(user), [])
        deal.delete()
        self.assertEqual(ready_to_close(user), [project])

        self.client.force_login(user)
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(response, "Ready to close")
        self.assertContains(response, project.urls["close"])

        # Old projects are listed on their own
        hours.rendered_on = in_days(-61)
        hours.save()
        self.assertEqual(ready_to_close(user), [])

        # Maintenance runs on
        hours.rendered_on = in_days(-22)
        hours.save()
        project.type = Project.MAINTENANCE
        project.save()
        self.assertEqual(ready_to_close(user), [])

    def test_ready_to_close_with_work_owed(self):
        """Accepted offers not invoiced and down payments not worked off yet
        keep a project open, also without hours"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user)
        Project.objects.filter(pk=project.pk).update(
            created_at=timezone.now() - dt.timedelta(days=30)
        )
        self.assertEqual(ready_to_close(user), [project])

        offer = factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, offered_on=in_days(-25)
        )
        factories.ServiceFactory.create(
            project=project, offer=offer, effort_rate=150, effort_hours=10
        )
        offer.save()
        self.assertEqual(ready_to_close(user), [])
        offer.delete()

        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            owned_by=user,
            type=Invoice.DOWN_PAYMENT,
            subtotal=1500,
            status=Invoice.SENT,
        )
        self.assertEqual(ready_to_close(user), [])
        # Worked off
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project, effort_rate=150),
            rendered_on=in_days(-22),
            hours=10,
        )
        self.assertEqual(ready_to_close(user), [project])

    def test_ready_to_close_with_hours_without_rate(self):
        """Hours on services with an empty rate keep an order off "Ready to
        close" until it has an invoice (the rate is missing); 0.00 means
        paid elsewhere"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user)
        Project.objects.filter(pk=project.pk).update(
            created_at=timezone.now() - dt.timedelta(days=40)
        )
        service = factories.ServiceFactory.create(project=project, effort_rate=0)
        factories.LoggedHoursFactory.create(
            service=service, rendered_on=in_days(-30), hours=20
        )
        self.assertEqual(ready_to_close(user), [project])

        service.effort_rate = None
        service.save()
        self.assertEqual(ready_to_close(user), [])

        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            owned_by=user,
            subtotal=100,
            status=Invoice.SENT,
        )
        self.assertEqual(ready_to_close(user), [project])

    def test_ready_to_close_with_budget_transferred(self):
        """Budget transferred in pays for the work like an invoice, only
        accepted offers have to be invoiced"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user)
        Project.objects.filter(pk=project.pk).update(
            created_at=timezone.now() - dt.timedelta(days=30)
        )
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project, effort_rate=100),
            rendered_on=in_days(-22),
            hours=40,
        )
        self.assertEqual(ready_to_close(user), [])
        transfer_budget(to_project=project, amount=4000)
        self.assertEqual(ready_to_close(user), [project])

    def test_ready_to_close_internal(self):
        """Internal projects are ready to close after six weeks without hours"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user, type=Project.INTERNAL)
        Project.objects.filter(pk=project.pk).update(
            created_at=timezone.now() - dt.timedelta(days=100)
        )
        hours = factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_on=in_days(-30),
        )
        self.assertEqual(ready_to_close(user), [])
        hours.rendered_on = in_days(-43)
        hours.save()
        self.assertEqual(ready_to_close(user), [project])
        # Costs are activity too
        cost = factories.LoggedCostFactory.create(
            service=hours.service, rendered_on=in_days(-30)
        )
        self.assertEqual(ready_to_close(user), [])
        cost.rendered_on = in_days(-43)
        cost.save()
        self.assertEqual(ready_to_close(user), [project])

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS})
    def test_without_budget(self):
        """Orders with hours but without budgeted hours or costs"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(owned_by=user)
        service = factories.ServiceFactory.create(project=project, effort_rate=100)
        self.assertEqual(list(without_budget(user)), [])

        factories.LoggedHoursFactory.create(service=service, hours=4)
        self.assertEqual(list(without_budget(user)), [project])

        transfer = transfer_budget(to_project=project, amount=359)
        self.assertEqual(list(without_budget(user)), [project])
        transfer.amount = 360
        transfer.save()
        self.assertEqual(list(without_budget(user)), [])
        transfer.delete()

        # Optional services aren't a budget
        budget = factories.ServiceFactory.create(
            project=project, effort_hours=10, is_optional=True
        )
        self.assertEqual(list(without_budget(user)), [project])

        self.client.force_login(user)
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(response, "4.0h logged, nothing budgeted.")
        self.assertContains(response, project.urls["createservice"])

        budget.is_optional = False
        budget.save()
        self.assertEqual(list(without_budget(user)), [])

        budget.effort_hours = None
        budget.cost = 500
        budget.save()
        self.assertEqual(list(without_budget(user)), [])

        project.type = Project.INTERNAL
        project.save()
        budget.delete()
        self.assertEqual(list(without_budget(user)), [])

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS})
    def test_maintenance_not_invoiced(self):
        """Maintenance with work older than 90 days not invoiced"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(
            owned_by=user, type=Project.MAINTENANCE
        )
        service = factories.ServiceFactory.create(project=project, effort_rate=150)
        hours = factories.LoggedHoursFactory.create(
            service=service, hours=4, rendered_on=in_days(-60)
        )
        self.assertEqual(maintenance_not_invoiced(user), [])

        hours.rendered_on = in_days(-91)
        hours.save()
        self.assertEqual(maintenance_not_invoiced(user), [project])

        self.client.force_login(user)
        response = self.client.get("/cleanup/?user=-1")
        self.assertContains(response, "Maintenance not invoiced")
        self.assertContains(response, f"{project.urls['createinvoice']}?type=services")

        # Invoiced with a fixed amount, which doesn't link the entries, also
        # when dated later this month (like in the key data)
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            owned_by=user,
            type=Invoice.FIXED,
            status=Invoice.SENT,
            subtotal=600,
            invoiced_on=month_range()[1],
            due_on=month_range()[1] + dt.timedelta(days=30),
        )
        self.assertEqual(maintenance_not_invoiced(user), [])

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS})
    def test_reminders_without_email(self):
        """Overdue invoices whose reminder can't be mailed"""
        user = factories.UserFactory.create()
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            owned_by=user,
            status=Invoice.SENT,
            invoiced_on=in_days(-60),
            due_on=in_days(-30),
        )
        invoice.customer.email = ""
        invoice.customer.accounts_payable_email = ""
        invoice.customer.save()
        self.assertEqual(list(without_email(user)), [invoice])

        self.client.force_login(user)
        response = self.client.get("/cleanup/?user=-1")
        rows = {
            section["key"]: [item["object"] for item in section["items"]]
            for section in response.context["sections"]
        }
        self.assertEqual(rows["reminders-without-email"], [invoice])
        self.assertNotIn("invoices", rows)
        self.assertContains(response, invoice.contact.urls["update"])

        invoice.contact.emailaddresses.create(email="hans@example.com")
        self.assertEqual(list(without_email(user)), [])
        invoice.contact.emailaddresses.all().delete()
        invoice.customer.accounts_payable_email = "ap@example.com"
        invoice.customer.save()
        self.assertEqual(list(without_email(user)), [])

        invoice.contact = None
        invoice.save()
        self.assertEqual(list(without_email(user)), [invoice])

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS})
    def test_mails(self):
        """Mondays everyone with recommendations gets them by mail; old
        projects have their own mail"""
        user = factories.UserFactory.create()
        offer = factories.OfferFactory.create(owned_by=user, title="Website")
        factories.UserFactory.create()  # Nothing to clean up
        tuesday = monday() + dt.timedelta(days=1)

        send_cleanup_mails(today=tuesday)
        self.assertEqual(len(mail.outbox), 0)

        send_cleanup_mails(today=monday())
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [user.email])
        self.assertEqual(message.subject, "Clean-up")
        self.assertIn("Workbench found something to clean up:", message.body)
        self.assertIn(offer.get_absolute_url(), message.body)
        html = html_mail(message)
        self.assertIn("Website", html)
        self.assertIn("/cleanup/?user=-1", html)

        offer.delete()
        project = factories.ProjectFactory.create(owned_by=user)
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_on=in_days(-100),
        )
        self.assertEqual(
            [section["key"] for section in sections(user, viewer=user)],
            ["down-payments", "without-budget", "old-projects"],
        )
        mail.outbox.clear()
        send_cleanup_mails(today=monday())
        self.assertNotIn("Old projects", mail.outbox[0].body)

    @override_settings(
        FEATURES={FEATURES.CONTROLLING: F.ALWAYS, FEATURES.BOOKKEEPING: F.USER}
    )
    def test_mails_of_people_who_left(self):
        """Bookkeeping (else the admins) also gets what people who left leave
        behind"""
        inactive = factories.UserFactory.create(is_active=False)
        project = factories.ProjectFactory.create(owned_by=inactive)
        offer = factories.OfferFactory.create(
            project=project, owned_by=inactive, title="Left behind"
        )
        admin = factories.UserFactory.create(is_admin=True)
        factories.UserFactory.create()

        send_cleanup_mails(today=monday())
        self.assertEqual([message.to for message in mail.outbox], [[admin.email]])
        body = mail.outbox[0].body
        self.assertIn("People who left leave something behind:", body)
        self.assertIn(offer.get_absolute_url(), body)
        self.assertIn("nobody has the feature bookkeeping", body)
        self.assertIn("/cleanup/?user=0", html_mail(mail.outbox[0]))

        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        mail.outbox.clear()
        send_cleanup_mails(today=monday())
        self.assertEqual([message.to for message in mail.outbox], [[bookkeeping.email]])
        self.assertNotIn("nobody has the feature", mail.outbox[0].body)

    @override_settings(FEATURES={FEATURES.CONTROLLING: F.ALWAYS})
    def test_mails_in_the_recipients_language(self):
        """The sections are in the recipient's language, not the task's"""
        user = factories.UserFactory.create(language="en")
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(
                project=factories.ProjectFactory.create(owned_by=user)
            ),
            rendered_on=in_days(-1),
        )
        with override("de"):
            send_cleanup_mails(today=monday())
        self.assertIn("Down payment missing", mail.outbox[0].body)

    def test_failing_mail(self):
        """A failing mail doesn't keep the others from being sent"""
        failed = factories.OfferFactory.create().owned_by
        sent = factories.OfferFactory.create().owned_by
        send = EmailMessage.send

        def fail_for_failed(message, *args, **kwargs):
            if message.to == [failed.email]:
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            mock.patch.object(EmailMessage, "send", fail_for_failed),
            self.assertRaises(OSError),
        ):
            send_cleanup_mails(today=monday())
        self.assertEqual([message.to for message in mail.outbox], [[sent.email]])
