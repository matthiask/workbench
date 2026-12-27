import datetime as dt
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.mail import EmailMessage
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.translation import deactivate_all, override
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.audit.models import LoggedAction
from workbench.deals.models import ClosingType, Deal
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.projects.closing import (
    close,
    close_old_projects,
    old_project_ids,
    old_projects,
    work_not_invoiced,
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
        service=service,
        hours=2,
        rendered_on=dt.date(2026, 6, 15),
        created_at=timezone.make_aware(dt.datetime(2026, 6, 15, 17, 0)),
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
        cache.clear()

    def test_accepted_deals_are_activity(self):
        """Accepting a deal of the project is activity, like accepting an
        offer"""
        project = old_project()
        factories.DealFactory.create(
            project=project, status=Deal.ACCEPTED, closed_on=dt.date(2026, 10, 30)
        )
        self.assertNotIn(project.id, old_project_ids(MONDAY)["to_close"])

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
        stale = {
            row["project"]: [str(reason) for reason in row["reasons"]]
            for row in rows["stale"]
        }
        self.assertEqual(set(stale), {in_preparation, planned, not_invoiced})
        self.assertEqual(stale[in_preparation], ["An invoice is in preparation."])
        self.assertIn("1’000.00 of accepted offers", stale[not_invoiced][0])
        # The work not invoiced, valued at the service's rate
        self.assertEqual(rows["to_close"][0]["work"]["value"], Decimal("200.00"))

    def test_created_after_midnight(self):
        """Creation times count on their local date, not on the day before in
        UTC"""
        after_midnight = timezone.make_aware(dt.datetime(2026, 7, 5, 0, 30))
        project = factories.ProjectFactory.create(created_at=after_midnight)
        offer(project)
        Offer.objects.filter(project=project).update(created_at=after_midnight)
        rows = old_projects(dt.date(2026, 11, 1))
        self.assertEqual(rows["to_close"], [])
        self.assertEqual(
            old_projects(dt.date(2026, 11, 2))["to_close"][0]["last_activity"],
            dt.date(2026, 7, 5),
        )

    def test_projected_invoices(self):
        """Projected invoices not invoiced yet keep projects open, also
        overdue ones; those used up by invoices don't"""
        overdue = old_project()
        factories.ProjectedInvoiceFactory.create(
            project=overdue, invoiced_on=dt.date(2026, 5, 31), gross_margin=1000
        )
        invoiced = old_project()
        factories.ProjectedInvoiceFactory.create(
            project=invoiced, invoiced_on=dt.date(2026, 5, 31), gross_margin=1000
        )
        factories.InvoiceFactory.create(
            project=invoiced,
            customer=invoiced.customer,
            contact=invoiced.contact,
            subtotal=1000,
            invoiced_on=dt.date(2026, 5, 31),
            due_on=dt.date(2026, 6, 30),
            status=Invoice.SENT,
        )
        rows = old_projects()
        self.assertEqual([row["project"] for row in rows["stale"]], [overdue])
        self.assertEqual([row["project"] for row in rows["to_close"]], [invoiced])

    def test_work_not_invoiced_after_fixed_amounts(self):
        """Work not invoiced is the logbook minus what has been invoiced, like
        the cash data: invoices of a fixed amount cover logged work"""
        project = old_project()
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            subtotal=150,
            invoiced_on=dt.date(2026, 6, 20),
            due_on=dt.date(2026, 7, 20),
            status=Invoice.SENT,
        )
        (row,) = old_projects()["to_close"]
        self.assertEqual(row["work"]["value"], Decimal("50.00"))

    def test_half_cents(self):
        """Half cents are rounded up like everywhere"""
        service = factories.ServiceFactory.create(effort_type="Any", effort_rate=133.25)
        factories.LoggedHoursFactory.create(service=service, hours=Decimal("0.5"))
        self.assertEqual(
            work_not_invoiced([service.project])[service.project_id]["value"],
            Decimal("66.63"),
        )

    def test_offers_still_valid(self):
        """Sent offers still valid keep the project open, closing would decline
        them"""
        project = old_project()
        offer(
            project,
            status=Offer.OFFERED,
            offered_on=dt.date(2026, 5, 1),
            valid_until=dt.date(2026, 11, 30),
        )
        rows = old_projects()
        self.assertEqual(rows["to_close"], [])
        ((reason,),) = [
            [str(reason) for reason in row["reasons"]] for row in rows["stale"]
        ]
        self.assertIn("30.11.2026", reason)

    def test_revised_offers_still_valid(self):
        """Sent offers put back into preparation to revise them keep the
        project open while they're valid, like sent ones; drafts never sent
        don't"""
        project = old_project()
        offer(
            project,
            status=Offer.IN_PREPARATION,
            offered_on=dt.date(2026, 6, 1),
            valid_until=dt.date(2027, 3, 31),
        )
        rows = old_projects()
        self.assertEqual(rows["to_close"], [])
        ((reason,),) = [
            [str(reason) for reason in row["reasons"]] for row in rows["stale"]
        ]
        self.assertIn("31.03.2027", reason)

        draft = old_project()
        offer(draft, status=Offer.IN_PREPARATION, valid_until=dt.date(2027, 3, 31))
        self.assertIn(draft, [row["project"] for row in old_projects()["to_close"]])

    def test_paid_service_periods(self):
        """Projects paid in advance for a service period (e.g. by recurring
        invoices) stay open while it runs and are old as soon as it ended"""
        project = factories.ProjectFactory.create(
            created_at=LONG_AGO, type=Project.MAINTENANCE
        )
        down_payment = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.DOWN_PAYMENT,
            subtotal=5000,
            invoiced_on=dt.date(2026, 1, 5),
            due_on=dt.date(2026, 2, 4),
            service_period_from=dt.date(2026, 1, 1),
            service_period_until=dt.date(2026, 12, 31),
            status=Invoice.PAID,
            closed_on=dt.date(2026, 1, 20),
        )
        self.assertEqual(old_projects()["to_close"], [])
        self.assertEqual(old_projects()["stale"], [])

        # Ended a week ago, nothing happened since
        down_payment.service_period_until = dt.date(2026, 10, 26)
        down_payment.save()
        self.assertEqual(
            [row["project"] for row in old_projects()["to_close"]], [project]
        )

        # Activity after the period: old after 120 days again
        down_payment.service_period_until = dt.date(2026, 3, 31)
        down_payment.save()
        service = factories.ServiceFactory.create(project=project)
        hours = factories.LoggedHoursFactory.create(
            service=service, rendered_on=dt.date(2026, 4, 15), created_at=LONG_AGO
        )
        self.assertEqual(
            [row["project"] for row in old_projects()["to_close"]], [project]
        )
        hours.rendered_on = dt.date(2026, 10, 1)
        hours.save()
        self.assertEqual(old_projects()["to_close"], [])

    def test_deals_of_project_decided_later(self):
        """An open deal of the project with its decision ahead keeps the
        project open, the cache is cleared"""
        project = old_project()
        deal = factories.DealFactory.create(
            created_at=LONG_AGO, decision_expected_on=dt.date(2026, 12, 15)
        )
        self.assertEqual(set(old_project_ids(MONDAY)["to_close"]), {project.id})
        deal.project = project
        deal.save()
        self.assertEqual(set(old_project_ids(MONDAY)["stale"]), {project.id})

    def test_maintenance_deals_decided_later(self):
        """An open deal of the project (e.g. maintenance) with its decision
        ahead keeps the project open until then, declined deals don't"""
        project = old_project(type=Project.MAINTENANCE)
        deal = factories.DealFactory.create(
            created_at=LONG_AGO,
            project=project,
            decision_expected_on=dt.date(2026, 12, 15),
        )
        self.assertEqual(set(old_project_ids(MONDAY)["stale"]), {project.id})
        ((reason,),) = [
            [str(reason) for reason in row["reasons"]]
            for row in old_projects()["stale"]
        ]
        self.assertIn(str(deal), reason)

        deal.decision_expected_on = dt.date(2026, 10, 1)
        deal.save()
        self.assertEqual(
            [row["project"] for row in old_projects()["to_close"]], [project]
        )
        deal.decision_expected_on = dt.date(2026, 12, 15)
        deal.status = Deal.DECLINED
        deal.closing_type = factories.ClosingTypeFactory.create()
        deal.closed_on = dt.date(2026, 11, 1)
        deal.save()
        self.assertEqual(
            [row["project"] for row in old_projects()["to_close"]], [project]
        )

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
        deal = factories.DealFactory.create(created_at=LONG_AGO, project=project)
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

    def test_deals_of_the_project_are_declined(self):
        """Closing declines the project's open deals, also without offers
        (e.g. maintenance)"""
        project = old_project()
        deal = factories.DealFactory.create(created_at=LONG_AGO, project=project)

        settled = close(project, MONDAY)
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.DECLINED)
        self.assertEqual(settled["deals"], [deal])

    def test_activity(self):
        """Activity after the announcement stops the closing, the project is
        announced again once it's old again"""
        project = old_project()
        close_old_projects(today=MONDAY)
        factories.LoggedHoursFactory.create(
            service=project.services.get(), rendered_on=dt.date(2026, 11, 3)
        )
        close_old_projects(today=TWO_WEEKS_LATER)
        project.refresh_from_db()
        self.assertIsNone(project.closed_on)
        self.assertIsNone(project.close_announced_on)

    def test_new_deals_are_activity(self):
        """Creating a deal after the announcement stops the closing like
        creating an offer, the announcement didn't list it"""
        project = old_project()
        close_old_projects(today=MONDAY)
        with travel("2026-11-12 10:00"):
            deal = factories.DealFactory.create(project=project)
        close_old_projects(today=TWO_WEEKS_LATER)
        project.refresh_from_db()
        deal.refresh_from_db()
        self.assertIsNone(project.closed_on)
        self.assertEqual(deal.status, Deal.OPEN)

    def test_late_logging_is_activity(self):
        """Hours and costs entered after the announcement are activity, also
        when dated earlier (forgotten work)"""
        for factory in [factories.LoggedHoursFactory, factories.LoggedCostFactory]:
            with self.subTest(factory=factory):
                project = old_project()
                close_old_projects(today=MONDAY)
                with travel("2026-11-12 10:00"):
                    factory.create(
                        service=project.services.get(),
                        rendered_on=dt.date(2026, 6, 20),
                    )
                close_old_projects(today=TWO_WEEKS_LATER)
                project.refresh_from_db()
                self.assertIsNone(project.closed_on)

    def test_cancelled_invoices_arent_activity(self):
        """Cancelled invoices don't keep projects open, also when dated in
        the future (e.g. a recurring invoice created ahead)"""
        project = old_project()
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.CANCELED,
            invoiced_on=dt.date(2026, 12, 1),
            closed_on=dt.date(2026, 10, 1),
            payment_notice="Created too early",
        )
        self.assertEqual(
            [row["project"] for row in old_projects(MONDAY)["to_close"]], [project]
        )

    def test_heads_up(self):
        """Work not invoiced from CHF 500 stands out"""
        project = old_project()
        factories.LoggedHoursFactory.create(
            service=project.services.get(),
            hours=5,
            rendered_on=dt.date(2026, 6, 16),
            created_at=LONG_AGO,
        )
        close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        self.assertIn("Invoice it by 16.11.2026", message.body)
        self.assertIn("700.00 not invoiced", html_mail(message))

    def test_heads_up_with_hours_without_rate(self):
        """Hours without rate are listed next to the heads-up too"""
        project = old_project()
        factories.LoggedHoursFactory.create(
            service=project.services.get(),
            hours=5,
            rendered_on=dt.date(2026, 6, 16),
            created_at=LONG_AGO,
        )
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            hours=3,
            rendered_on=dt.date(2026, 6, 16),
            created_at=LONG_AGO,
        )
        close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        self.assertIn("Not invoiced, without rate", message.body)
        self.assertIn("Not invoiced, without rate", html_mail(message))


@travel("2026-11-02 08:00")
class ClosingMailsTest(TestCase):
    def setUp(self):
        deactivate_all()
        cache.clear()

    def test_no_mail_without_content(self):
        """Owners without old projects get no mail"""
        factories.LoggedHoursFactory.create()
        close_old_projects(today=MONDAY)
        self.assertEqual(mail.outbox, [])

    @override_settings(FEATURES={FEATURES.PRODUCTIVITY: F.USER})
    def test_failing_mail(self):
        """A failing mail doesn't keep the others from being sent, also not
        the digest of closed projects"""
        factories.UserFactory.create(_features=[FEATURES.PRODUCTIVITY])
        old_project()
        old_project()
        close_old_projects(today=MONDAY)
        self.assertEqual(len(mail.outbox), 2)
        mail.outbox.clear()

        send = EmailMessage.send
        failed = []

        def fail_once(message, *args, **kwargs):
            if not failed:
                failed.append(message.to)
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            mock.patch.object(EmailMessage, "send", fail_once),
            self.assertRaises(OSError),
        ):
            close_old_projects(today=TWO_WEEKS_LATER)
        self.assertEqual(Project.objects.closed().count(), 2)
        # One of the owners and the digest
        self.assertEqual(len(mail.outbox), 2)

    def test_links_to_be_closed_filter(self):
        """The mail links the project list filtered by "To be closed" too"""
        old_project()
        close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        url = Project.urls["list"] + "?s=to-be-closed"
        self.assertIn(url, message.body)
        self.assertIn(url, html_mail(message))

    def test_announcement_lists_deals(self):
        """The announcement lists the deals closing will decline too"""
        project = old_project()
        factories.DealFactory.create(
            created_at=LONG_AGO, title="Wartung Beispiel AG", project=project
        )
        close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        self.assertIn("Deals which will be declined: ", message.body)
        self.assertIn("Wartung Beispiel AG", message.body)
        self.assertIn("Wartung Beispiel AG", html_mail(message))

    def test_announcement_of_paid_service_periods(self):
        """Projects paid in advance are announced when their period ended,
        the mail says so instead of 120 days without activity"""
        project = factories.ProjectFactory.create(
            created_at=LONG_AGO, type=Project.MAINTENANCE
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.DOWN_PAYMENT,
            subtotal=5000,
            invoiced_on=dt.date(2026, 1, 5),
            due_on=dt.date(2026, 2, 4),
            service_period_from=dt.date(2026, 1, 1),
            service_period_until=dt.date(2026, 10, 26),
            status=Invoice.PAID,
            closed_on=dt.date(2026, 1, 20),
        )
        old_project(owned_by=project.owned_by)
        close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        for body in [message.body, html_mail(message)]:
            self.assertNotIn("no activity for 120 days", body)
            self.assertEqual(body.lower().count("paid until"), 1)
            self.assertIn("26.10.2026", body)

    def test_closing_type_in_installations_language(self):
        """The closing type of closed projects is created in the
        installation's language, also when someone closing a project by
        hand needs it first"""
        with override("en"):
            closing_type = ClosingType.objects.project_closed()
        self.assertEqual(closing_type.title, "Projekt ohne Antwort geschlossen")

    def test_reasons_in_owners_language(self):
        """The reasons keeping projects open are in the owner's language,
        also when the task runs in the installation's language"""
        project = old_project()
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.IN_PREPARATION,
            invoiced_on=dt.date(2026, 6, 1),
        )
        with override("de"):
            close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        self.assertIn("An invoice is in preparation.", message.body)

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_owners_who_left(self):
        """Old projects of owners who left go to the people with bookkeeping,
        else to the admins, who are told why"""
        project = old_project(owned_by=factories.UserFactory.create(is_active=False))
        admin = factories.UserFactory.create(is_admin=True)
        close_old_projects(today=MONDAY)
        (message,) = mail.outbox
        self.assertEqual(message.to, [admin.email])
        self.assertIn("nobody has the feature bookkeeping", message.body)
        self.assertIn(str(project), message.body)

        mail.outbox.clear()
        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        close_old_projects(today=MONDAY + dt.timedelta(days=7))
        (message,) = mail.outbox
        self.assertEqual(message.to, [bookkeeping.email])
        self.assertNotIn("nobody has the feature bookkeeping", message.body)

    def test_runs_twice_and_missed_mondays(self):
        """A second run on the same Monday neither announces nor closes again;
        a missed Monday is caught up on the next one"""
        project = old_project()
        close_old_projects(today=MONDAY)
        close_old_projects(today=MONDAY)
        project.refresh_from_db()
        self.assertEqual(project.close_announced_on, MONDAY)

        # Not run two weeks later, the Monday after closes it
        close_old_projects(today=TWO_WEEKS_LATER + dt.timedelta(days=7))
        project.refresh_from_db()
        self.assertEqual(project.closed_on, TWO_WEEKS_LATER + dt.timedelta(days=7))
        closed_on = project.closed_on
        close_old_projects(today=TWO_WEEKS_LATER + dt.timedelta(days=7))
        project.refresh_from_db()
        self.assertEqual(project.closed_on, closed_on)

    def test_offers_sent_before_are_declined(self):
        """Offers in preparation which have been sent before are declined,
        not discarded, like when closing by hand"""
        project = old_project()
        revised = offer(
            project,
            status=Offer.OFFERED,
            offered_on=dt.date(2026, 4, 1),
            valid_until=dt.date(2026, 4, 30),
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        revised.status = Offer.IN_PREPARATION
        revised.save()
        Offer.objects.filter(pk=revised.pk).update(created_at=LONG_AGO)
        close_old_projects(today=MONDAY)
        close_old_projects(today=TWO_WEEKS_LATER)
        revised.refresh_from_db()
        self.assertEqual(revised.status, Offer.DECLINED)

    @override_settings(FEATURES={FEATURES.PRODUCTIVITY: F.USER})
    def test_digest_only_lists_closed_projects(self):
        """The digest lists what has been closed, not the stale projects"""
        closed = old_project()
        stale = old_project()
        factories.InvoiceFactory.create(
            project=stale,
            customer=stale.customer,
            contact=stale.contact,
            invoiced_on=dt.date(2026, 5, 1),
            status=Invoice.IN_PREPARATION,
        )
        manager = factories.UserFactory.create(_features=[FEATURES.PRODUCTIVITY])
        close_old_projects(today=MONDAY)
        mail.outbox.clear()
        close_old_projects(today=TWO_WEEKS_LATER)
        (digest,) = [m for m in mail.outbox if m.to == [manager.email]]
        self.assertIn(str(closed), digest.body)
        self.assertNotIn(str(stale), digest.body)
        self.assertNotIn(str(stale), html_mail(digest))

    @override_settings(
        FEATURES={FEATURES.PRODUCTIVITY: F.USER, FEATURES.CONTROLLING: F.USER}
    )
    def test_digest_lists_late_due_dates_once(self):
        """Invoices due more than 31 days after their date are in the digest
        of the week after their dates were set, also without closed projects"""

        def logged(*days):
            """The database's clock doesn't travel"""
            for action, day in zip(
                LoggedAction.objects.for_model(Invoice), days, strict=True
            ):
                LoggedAction.objects.filter(pk=action.pk).update(
                    created_at=timezone.make_aware(
                        dt.datetime.combine(day, dt.time(12))
                    )
                )

        def digest(day):
            mail.outbox.clear()
            close_old_projects(today=day)
            return [m for m in mail.outbox if m.to == [manager.email]]

        manager = factories.UserFactory.create(
            _features=[FEATURES.PRODUCTIVITY, FEATURES.CONTROLLING]
        )
        create = factories.InvoiceFactory.create
        late = create(title="Late", invoiced_on=MONDAY, due_on=dt.date(2027, 1, 31))
        usual = create(title="Usual", invoiced_on=MONDAY, due_on=dt.date(2026, 12, 3))
        tuesday = MONDAY + dt.timedelta(days=1)
        logged(tuesday, tuesday)

        self.assertEqual(digest(MONDAY), [])
        (message,) = digest(MONDAY + dt.timedelta(days=7))
        for text in [message.body, html_mail(message)]:
            self.assertIn(str(late), text)
            self.assertIn("31.01.2027", text)
            self.assertIn("?s=late-due-date", text)
            self.assertNotIn(str(usual), text)
        self.assertEqual(digest(TWO_WEEKS_LATER), [])

        # Again when the dates change, not with other changes
        usual.due_on = dt.date(2027, 1, 15)
        usual.save()
        late.title = "Changed"
        late.save()
        later = TWO_WEEKS_LATER + dt.timedelta(days=1)
        logged(tuesday, tuesday, later, later)
        (message,) = digest(TWO_WEEKS_LATER + dt.timedelta(days=7))
        self.assertIn(str(usual), message.body)
        self.assertNotIn(str(late), message.body)

    @override_settings(
        FEATURES={FEATURES.PRODUCTIVITY: F.USER, FEATURES.CONTROLLING: F.USER}
    )
    def test_digest_lists_old_drafts_weekly(self):
        """Invoices in preparation for more than 30 days are in the digest
        until they're sent or deleted"""
        manager = factories.UserFactory.create(
            _features=[FEATURES.PRODUCTIVITY, FEATURES.CONTROLLING]
        )
        create = factories.InvoiceFactory.create
        # May not open invoices, gets no mail without closed projects
        factories.UserFactory.create(_features=[FEATURES.PRODUCTIVITY])
        old = create(title="Old", subtotal=1234, created_at=LONG_AGO)
        new = create(title="New")
        for day in [MONDAY, MONDAY + dt.timedelta(days=7)]:
            mail.outbox.clear()
            close_old_projects(today=day)
            (message,) = mail.outbox
            self.assertEqual(message.to, [manager.email])
            for text in [message.body, html_mail(message)]:
                self.assertIn(str(old), text)
                self.assertIn("1’234.00", text)
                self.assertIn("05.01.2026", text)
                self.assertIn("?s=old-drafts", text)
                self.assertNotIn(str(new), text)

        old.delete()
        mail.outbox.clear()
        close_old_projects(today=MONDAY)
        self.assertEqual(mail.outbox, [])


@travel("2026-11-02 08:00")
class ProjectPageTest(TestCase):
    def setUp(self):
        deactivate_all()
        cache.clear()

    def test_cached(self):
        """The project page uses the cached old projects, logged hours count
        live"""
        project = old_project()
        self.client.force_login(project.owned_by)
        close_old_projects(today=MONDAY)
        with mock.patch(
            "workbench.projects.closing.old_projects",
            side_effect=AssertionError("Not cached"),
        ):
            for _ in range(2):
                self.assertContains(
                    self.client.get(project.get_absolute_url()), "Will be closed on"
                )
            factories.LoggedHoursFactory.create(service=project.services.get())
            self.assertNotContains(
                self.client.get(project.get_absolute_url()), "Will be closed on"
            )

    def test_filter_checks_activity(self):
        """The "To be closed" filter leaves out projects with activity since
        the cached computation, like the project page"""
        project = old_project()
        self.client.force_login(project.owned_by)
        close_old_projects(today=MONDAY)
        url = Project.urls["list"] + "?s=to-be-closed"
        self.assertContains(self.client.get(url), project.get_absolute_url())
        factories.LoggedHoursFactory.create(service=project.services.get())
        self.assertNotContains(self.client.get(url), project.get_absolute_url())

    def test_project_page(self):
        """The project page shows the announced closing, the project list
        filters projects to be closed"""
        project = old_project()
        self.client.force_login(project.owned_by)
        close_old_projects(today=MONDAY)

        response = self.client.get(project.get_absolute_url())
        self.assertContains(response, "Will be closed on 16.11.2026")
        response = self.client.get(Project.urls["list"] + "?s=to-be-closed")
        self.assertContains(response, project.get_absolute_url())
