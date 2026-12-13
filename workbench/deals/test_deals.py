import datetime as dt
import importlib
from decimal import Decimal

from django.apps import apps
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import factories
from workbench.audit.models import LoggedAction
from workbench.deals.models import Deal
from workbench.deals.reporting import accepted_deals
from workbench.invoices.models import Invoice
from workbench.management.commands.analyze_deals import gross_margin_projection
from workbench.offers.models import Offer
from workbench.planning.models import PlannedWork
from workbench.projects.models import Project
from workbench.templatetags.workbench import deal_group
from workbench.tools.formats import local_date_format
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, loaded_form_data
from workbench.tools.validation import in_days, monday


class DealsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_create_prefills_contact_and_customer(self):
        """New deals take the customer and contact of the link they were
        created from, invalid IDs are ignored"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)

        def initial(query):
            response = self.client.get(f"/deals/create/?{query}")
            form = response.context["form"]
            return form.initial.get("customer"), form.initial.get("contact")

        self.assertEqual(initial(f"contact={person.pk}"), (person.organization, person))
        self.assertEqual(
            initial(f"customer={person.organization.pk}"),
            (person.organization, None),
        )
        self.assertEqual(initial("contact=0"), (None, None))
        self.assertEqual(initial("contact=x"), (None, None))
        self.assertEqual(initial("customer=x"), (None, None))

    def test_project(self):
        """Deals belong to one project: created from a project, they take its
        customer and contact. Internal projects are refused, projects of
        other customers and changing the project of accepted deals warn."""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.get(f"/deals/create/?project={project.pk}")
        initial = response.context["form"].initial
        self.assertEqual(
            (initial["project"], initial["customer"], initial["contact"]),
            (project, project.customer, project.contact),
        )

        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "project": project.pk,
            "title": "Some deal",
            "probability": Deal.NORMAL,
            "owned_by": project.owned_by_id,
            f"user_{project.owned_by_id}_contribution": 100,
        }
        internal = factories.ProjectFactory.create(type=Project.INTERNAL)
        response = self.client.post("/deals/create/", data | {"project": internal.pk})
        self.assertContains(
            response, "Internal projects can&#x27;t be linked to deals."
        )
        other = factories.ProjectFactory.create()
        response = self.client.post("/deals/create/", data | {"project": other.pk})
        self.assertContains(response, 'value="other-customer"')

        response = self.client.post("/deals/create/", data)
        self.assertEqual(response.status_code, 302)
        deal = Deal.objects.get()
        self.assertEqual(deal.project, project)
        response = self.client.get(project.urls["detail"])
        self.assertContains(response, deal.get_absolute_url())
        self.assertContains(response, f"/deals/create/?project={project.pk}")

        Deal.objects.update(status=Deal.ACCEPTED, closed_on=dt.date.today())
        response = self.client.post(
            deal.urls["update"],
            data | {"project": "", WarningsForm.ignore_warnings_id: ""},
        )
        self.assertContains(response, 'value="deal-accepted"')

    @travel(dt.datetime(2026, 11, 28, 23, 30, tzinfo=dt.UTC))
    def test_dates_after_midnight(self):
        """Creation dates are local: after midnight it's the next day"""
        deal = factories.DealFactory.create()
        deal.refresh_from_db()
        self.assertEqual(deal.pretty_status, "Open since 29.11.2026")

    def test_list(self):
        """Filtering smoke test"""
        deal = factories.DealFactory.create()
        self.client.force_login(deal.owned_by)

        self.assertEqual(self.client.get("/deals/").status_code, 200)
        self.assertEqual(self.client.get("/deals/?s=").status_code, 200)
        self.assertEqual(self.client.get("/deals/?s=all").status_code, 200)
        self.assertEqual(self.client.get("/deals/?s=20").status_code, 200)
        self.assertEqual(self.client.get("/deals/?s=30").status_code, 200)

        self.assertEqual(self.client.get("/deals/?s=42").status_code, 302)

    def test_owner_contributes(self):
        """The owner of a deal contributes to it"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        other = factories.UserFactory.create()
        self.client.force_login(person.primary_contact)
        data = {
            "customer": person.organization.id,
            "contact": person.id,
            "title": "Some deal",
            "probability": Deal.NORMAL,
            "owned_by": other.pk,
            f"user_{person.primary_contact_id}_contribution": 100,
        }

        response = self.client.post("/deals/create/", data)
        self.assertContains(response, "The owner has to contribute to the deal.")
        self.assertFalse(Deal.objects.exists())

        data[f"user_{other.pk}_contribution"] = 50
        response = self.client.post("/deals/create/", data)
        self.assertEqual(response.status_code, 302)

    def test_changing_the_owner_moves_the_contribution(self):
        """A new owner takes over the old owner's contribution unless the
        contributions are changed too"""
        old = factories.UserFactory.create()
        new = factories.UserFactory.create()
        deal = factories.DealFactory.create(owned_by=old, probability=Deal.NORMAL)
        deal.contributions.create(user=old, weight=50)
        self.client.force_login(old)
        data = {
            "customer": deal.customer_id,
            "contact": deal.contact_id or "",
            "title": deal.title,
            "probability": deal.probability,
            "owned_by": new.pk,
            f"user_{old.pk}_contribution": 50,
            f"user_{new.pk}_contribution": 0,
        }
        response = self.client.post(deal.urls["update"], data)
        self.assertRedirects(response, deal.urls["detail"])
        self.assertEqual(
            dict(deal.contributions.values_list("user", "weight")), {new.pk: 50}
        )

    def test_contributor_filter(self):
        """Deals can be filtered by their contributors, not just the owner"""
        deal = factories.DealFactory.create(title="Contributed")
        other = factories.DealFactory.create(title="Not contributed")
        user = factories.UserFactory.create()
        deal.contributions.create(user=user, weight=50)
        self.client.force_login(user)

        for query in [f"?contributor={user.pk}", "?contributor=-1"]:
            with self.subTest(query=query):
                response = self.client.get(f"/deals/{query}")
                self.assertContains(response, deal.title)
                self.assertNotContains(response, other.title)
        inactive = factories.DealFactory.create(
            title="Handed over", owned_by=factories.UserFactory.create(is_active=False)
        )
        response = self.client.get("/deals/?contributor=0")
        self.assertContains(response, inactive.title)
        self.assertNotContains(response, deal.title)

    def test_detail(self):
        """Deals detail view"""
        deal = factories.DealFactory.create()
        deal.values.create(type=factories.ValueTypeFactory.create(), value=42)
        deal.save()

        self.client.force_login(deal.owned_by)
        response = self.client.get(deal.urls["detail"])
        # print(response, response.content.decode("utf-8"))
        self.assertContains(response, "42.00")

    def test_crud(self):
        """CRUD of deals incl. reopening etc."""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)

        response = self.client.post(
            "/deals/create/",
            {
                "customer": person.organization.id,
                "contact": person.id,
                "title": "Some deal",
                "probability": Deal.NORMAL,
                "owned_by": person.primary_contact_id,
                f"user_{person.primary_contact_id}_contribution": 100,
            },
        )
        self.assertEqual(response.status_code, 302)
        deal = Deal.objects.get()
        self.assertIsNone(deal.closed_on)
        self.assertEqual(
            deal.pretty_status,
            f"Open since {local_date_format(dt.date.today())}",
        )
        self.assertEqual(list(deal.contributors.all()), [person.primary_contact])

        response = self.client.post(
            deal.urls["set_status"] + f"?status={Deal.DECLINED}",
            {
                "closed_on": in_days(300).isoformat(),
                "closing_type": factories.ClosingTypeFactory.create(
                    represents_a_win=False
                ).pk,
            },
        )
        self.assertContains(response, "closed-in-future")

        response = self.client.post(
            deal.urls["set_status"] + f"?status={Deal.DECLINED}",
            {
                "closed_on": in_days(300).isoformat(),
                "closing_type": factories.ClosingTypeFactory.create(
                    represents_a_win=False
                ).pk,
                WarningsForm.ignore_warnings_id: "closed-in-future",
            },
        )
        self.assertRedirects(response, deal.urls["detail"])

        response = self.client.get(deal.urls["update"])
        self.assertContains(response, "This deal is already closed.")

        deal.refresh_from_db()
        self.assertEqual(deal.closed_on, in_days(300))
        self.assertEqual(
            deal.pretty_status,
            f"Declined on {local_date_format(in_days(300))}",
        )

        response = self.client.post(
            deal.urls["set_status"] + f"?status={Deal.OPEN}",
        )
        self.assertRedirects(response, deal.urls["detail"])

        deal.refresh_from_db()
        self.assertIsNone(deal.closed_on)
        self.assertEqual(
            deal.pretty_status,
            f"Open since {local_date_format(dt.date.today())}",
        )

    def test_reopening_accepted_deals_warns(self):
        """Reopening an accepted deal changes the accepted deals of its month,
        also past ones; it warns like deleting it"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED,
            closed_on=in_days(-40),
            closing_type=factories.ClosingTypeFactory.create(),
        )
        self.client.force_login(deal.owned_by)
        url = deal.urls["set_status"] + f"?status={Deal.OPEN}"

        response = self.client.post(url)
        self.assertContains(response, 'value="deal-accepted"')
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.ACCEPTED)

        response = self.client.post(
            url, {WarningsForm.ignore_warnings_id: "deal-accepted"}
        )
        self.assertRedirects(response, deal.urls["detail"])
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.OPEN)

    def test_declining_accepted_deals_warns_and_dates_today(self):
        """Declining an accepted deal removes it from the accepted deals of
        its month, also past ones; it warns, and a change between accepted
        and declined happens today"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED,
            closed_on=in_days(-40),
            closing_type=factories.ClosingTypeFactory.create(
                title="Won", represents_a_win=True
            ),
        )
        lost = factories.ClosingTypeFactory.create(title="Lost", represents_a_win=False)
        self.client.force_login(deal.owned_by)
        url = deal.urls["set_status"] + f"?status={Deal.DECLINED}"

        response = self.client.get(url)
        self.assertEqual(response.context["form"]["closed_on"].value(), dt.date.today())

        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {"status": "declined", "closing_type": lost.title},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["detail"][0]["code"], "deal-accepted")

        response = self.client.post(
            f"/api/deals/{deal.pk}/status/?ignore_warnings=deal-accepted",
            {"status": "declined", "closing_type": lost.title},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.DECLINED)
        self.assertEqual(deal.closed_on, dt.date.today())

        # Accepting the declined deal again happens today too, no warning
        deal.closed_on = in_days(-40)
        deal.save()
        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {"status": "accepted", "closing_type": "Won"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.ACCEPTED)
        self.assertEqual(deal.closed_on, dt.date.today())

    def test_protected_m2m(self):
        """Deleting an attribute group where attributes exist already does not work"""
        deal = factories.DealFactory.create()
        group = factories.AttributeGroupFactory.create()
        value = group.attributes.create(title="Test", position=0)
        deal.attributes.add(value)

        with self.assertRaises(ProtectedError):
            group.delete()

    def test_values_and_attributes(self):
        """Test creating and updating deals with values and attributes"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        type1 = factories.ValueTypeFactory.create()
        type2 = factories.ValueTypeFactory.create(title="programming")
        type3 = factories.ValueTypeFactory.create(title="foo")

        group1 = factories.AttributeGroupFactory.create(title="G1")
        self.assertEqual(str(group1), "G1")
        attribute1_1 = group1.attributes.create(title="A1.1")
        group1.attributes.create(title="A1.2")
        group1.attributes.create(title="A1.3", is_archived=True)

        group2 = factories.AttributeGroupFactory.create(is_required=False)
        group2.attributes.create(title="A2.1")
        group2.attributes.create(title="A2.2")

        group3 = factories.AttributeGroupFactory.create(is_archived=True)
        group3.attributes.create(title="A3.1")

        response = self.client.get(Deal.urls["create"])
        self.assertContains(response, type1.title)
        self.assertContains(response, "A1.1")
        self.assertNotContains(response, "A1.3")
        self.assertContains(response, "A2.1")
        self.assertNotContains(response, "A3.1")

        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)

        response = self.client.post(
            "/deals/create/",
            {
                "customer": person.organization.id,
                "contact": person.id,
                "title": "Some deal",
                "probability": Deal.NORMAL,
                "owned_by": person.primary_contact_id,
                f"value_{type1.id}": 200,
                f"value_{type2.id}": "",
                f"value_{type3.id}": 0,
                f"attribute_{group1.pk}": attribute1_1.pk,
                f"attribute_{group2.pk}": "",
                f"user_{person.primary_contact_id}_contribution": 100,
            },
        )
        self.assertEqual(response.status_code, 302)

        deal = Deal.objects.get()
        self.assertEqual(deal.value, 200)
        self.assertEqual(deal.values.count(), 1)

        # Deal has been saved once
        actions = LoggedAction.objects.for_model(deal).with_data(id=deal.id)
        self.assertEqual([action.action for action in actions], ["I"])

        da = deal.dealattribute_set.get()
        self.assertEqual(da.attribute, attribute1_1)
        self.assertEqual(
            str(da),
            f"Some deal - {person.primary_contact.get_short_name()} - A1.1",
        )

        response = self.client.get(deal.urls["update"])
        self.assertContains(
            response,
            f'<input class="form-check-input" type="radio" name="attribute_{attribute1_1.group_id}" value="{attribute1_1.id}" class="my-2" required id="id_attribute_{attribute1_1.group_id}_0" checked>',
            html=True,
        )

    def test_reopened_deal_last_closing(self):
        """Accepting a reopened deal again shows when it was accepted last,
        offers put back into preparation for editing are preselected with a
        note"""
        deal = factories.DealFactory.create()
        offer = factories.OfferFactory.create(status=Offer.IN_PREPARATION)
        deal.related_offers.add(offer)
        accepted_on = dt.date.today() - dt.timedelta(days=30)
        deal.status = Deal.ACCEPTED
        deal.closed_on = accepted_on
        deal.closing_type = factories.ClosingTypeFactory.create(represents_a_win=True)
        deal.save()
        offer.status = Offer.ACCEPTED
        offer.closed_on = accepted_on
        offer.save()
        # Reopened for changing the offer, which is revised
        deal.status = Deal.OPEN
        deal.closed_on = None
        deal.save()
        offer.status = Offer.IN_PREPARATION
        offer.closed_on = None
        offer.save()
        self.client.force_login(deal.owned_by)

        response = self.client.get(deal.urls["set_status"] + f"?status={Deal.ACCEPTED}")
        self.assertContains(
            response, f"Last accepted on {local_date_format(accepted_on)}."
        )
        self.assertContains(response, f'data-field-value="{accepted_on.isoformat()}"')
        self.assertContains(response, "accepted before and put back into preparation")
        form = response.context["form"]
        self.assertEqual(form["related_offers"].value(), [offer.pk])

    def test_closed_before_offers_were_sent(self):
        """Closing a deal before its offers were sent warns"""
        deal = factories.DealFactory.create()
        offer = factories.OfferFactory.create(
            title="Website",
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
            status=Offer.OFFERED,
            offered_on=in_days(-5),
            valid_until=in_days(30),
        )
        deal.related_offers.add(offer)
        self.client.force_login(deal.owned_by)
        data = {
            "closed_on": in_days(-10).isoformat(),
            "closing_type": factories.ClosingTypeFactory.create(
                represents_a_win=True
            ).pk,
            "related_offers": [offer.pk],
        }
        url = deal.urls["set_status"] + f"?status={Deal.ACCEPTED}"
        response = self.client.post(url, data)
        self.assertContains(response, 'value="closed-before-offered"')

        response = self.client.post(
            url, data | {WarningsForm.ignore_warnings_id: "closed-before-offered"}
        )
        self.assertRedirects(response, deal.urls["detail"])

    def test_accepting_an_offer_and_its_copy(self):
        """Accepting both an offer and its copy (a revision keeps the title
        and joins the original's open deal) warns, sold would count twice"""
        address = "Beispiel AG\nMusterweg 1\n8000 Zürich"
        offer = factories.OfferFactory.create(title="Website", postal_address=address)
        deal = factories.DealFactory.create()
        deal.related_offers.add(offer)
        copy = offer.copy_to(project=offer.project, owned_by=offer.owned_by)
        # Another offer of the same project with another title
        other = factories.OfferFactory.create(
            project=offer.project, title="Hosting", postal_address=address
        )
        deal.related_offers.add(other)
        self.client.force_login(deal.owned_by)

        url = deal.urls["set_status"] + f"?status={Deal.ACCEPTED}"
        response = self.client.get(url)
        self.assertEqual(
            set(response.context["form"]["related_offers"].value()),
            {offer.pk, copy.pk, other.pk},
        )
        data = {
            "closed_on": dt.date.today().isoformat(),
            "closing_type": factories.ClosingTypeFactory.create(
                represents_a_win=True
            ).pk,
            "related_offers": [offer.pk, copy.pk, other.pk],
        }
        response = self.client.post(url, data)
        self.assertContains(response, 'value="offer-and-copy"')
        self.assertContains(response, "Website")

        # Also when the original has been accepted before and stays accepted
        Offer.objects.filter(pk=offer.pk).update(
            status=Offer.ACCEPTED,
            offered_on=dt.date.today(),
            closed_on=dt.date.today(),
            valid_until=dt.date.today(),
        )
        data["related_offers"] = [copy.pk, other.pk]
        response = self.client.post(url, data)
        self.assertContains(response, 'value="offer-and-copy"')

        response = self.client.post(
            url, data | {WarningsForm.ignore_warnings_id: "offer-and-copy"}
        )
        self.assertRedirects(response, deal.urls["detail"])
        copy.refresh_from_db()
        self.assertEqual(copy.status, Offer.ACCEPTED)

    def test_declining_keeps_accepted_offers(self):
        """Declining a deal whose accepted offers stay accepted warns, they
        count as accepted offers without deal afterwards"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED,
            closed_on=in_days(-40),
            closing_type=factories.ClosingTypeFactory.create(represents_a_win=True),
        )
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED,
            offered_on=in_days(-50),
            valid_until=in_days(-20),
            closed_on=in_days(-40),
        )
        deal.related_offers.add(offer)
        self.client.force_login(deal.owned_by)

        url = deal.urls["set_status"] + f"?status={Deal.DECLINED}"
        data = {
            "closed_on": dt.date.today().isoformat(),
            "closing_type": factories.ClosingTypeFactory.create(
                represents_a_win=False
            ).pk,
        }
        response = self.client.post(url, data)
        self.assertContains(response, 'value="accepted-offers-stay deal-accepted"')
        self.assertContains(response, str(offer))

        response = self.client.post(
            url,
            data
            | {WarningsForm.ignore_warnings_id: "accepted-offers-stay deal-accepted"},
        )
        self.assertRedirects(response, deal.urls["detail"])
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.ACCEPTED)

    def test_settling_offers_names_their_errors(self):
        """Offers which can't be settled with the deal name the field, e.g. a
        copy without postal address"""
        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        offer = factories.OfferFactory.create(
            title="Website", postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich"
        )
        copy = offer.copy_to(
            project=factories.ProjectFactory.create(), owned_by=offer.owned_by
        )
        self.assertEqual(copy.postal_address, "")
        deal = factories.DealFactory.create()
        deal.related_offers.add(copy)
        self.client.force_login(deal.owned_by)

        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {"status": "accepted", "closing_type": "Won"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn(
            "Postal address: This field cannot be blank.",
            response.json()["detail"][0]["msg"],
        )

    def test_resaving_accepted_deal_keeps_offers(self):
        """Changing the closing of an accepted deal doesn't preselect offers
        linked to it later, they keep their status"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED,
            closed_on=in_days(-40),
            closing_type=factories.ClosingTypeFactory.create(represents_a_win=True),
        )
        offer = factories.OfferFactory.create(
            status=Offer.OFFERED, offered_on=in_days(-10), valid_until=in_days(20)
        )
        deal.related_offers.add(offer)
        self.client.force_login(deal.owned_by)

        response = self.client.get(deal.urls["set_status"] + f"?status={Deal.ACCEPTED}")
        self.assertEqual(response.context["form"]["related_offers"].value(), [])

    def test_delete_accepted_deal(self):
        """Deleting accepted deals warns, they count in the reports"""
        deal = factories.DealFactory.create(status=Deal.ACCEPTED)
        self.client.force_login(deal.owned_by)
        response = self.client.post(deal.urls["delete"])
        self.assertContains(response, 'value="deal-accepted"')
        self.assertTrue(Deal.objects.filter(pk=deal.pk).exists())

        response = self.client.post(
            deal.urls["delete"], {WarningsForm.ignore_warnings_id: "deal-accepted"}
        )
        self.assertRedirects(response, Deal.urls["list"])
        self.assertFalse(Deal.objects.filter(pk=deal.pk).exists())

        # Open deals are deleted without warning
        deal = factories.DealFactory.create()
        response = self.client.post(deal.urls["delete"])
        self.assertRedirects(response, Deal.urls["list"])

    def test_open_deal_accepted_offers_count_on_own(self):
        """Deleting an open deal or unlinking an accepted offer from it warns
        when the offer then counts on its own, also in a past month"""
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED, closed_on=in_days(-40)
        )
        deal = factories.DealFactory.create(customer=offer.project.customer)
        deal.related_offers.add(offer)
        self.client.force_login(deal.owned_by)
        ignore = {WarningsForm.ignore_warnings_id: "offers-count-on-own"}
        xhr = MODAL

        response = self.client.post(deal.urls["delete"])
        self.assertContains(response, 'value="offers-count-on-own"')
        # The deal's page unlinks accepted offers in a modal
        response = self.client.get(deal.urls["detail"])
        self.assertContains(
            response, f"{deal.urls['remove_offer']}?modal-offer={offer.pk}"
        )
        response = self.client.get(
            f"{deal.urls['remove_offer']}?modal-offer={offer.pk}", headers=xhr
        )
        self.assertContains(response, 'value="offers-count-on-own"')
        response = self.client.post(
            deal.urls["remove_offer"], {"modal-offer": offer.pk}, headers=xhr
        )
        self.assertContains(response, 'value="offers-count-on-own"')
        self.assertEqual(deal.related_offers.get(), offer)

        # Not while another deal covers it, e.g. by linking its project
        other = factories.DealFactory.create(customer=offer.project.customer)
        other.related_projects.add(offer.project)
        response = self.client.post(
            deal.urls["remove_offer"], {"modal-offer": offer.pk}
        )
        self.assertRedirects(response, deal.urls["detail"])
        other.delete()

        deal.related_offers.add(offer)
        response = self.client.post(
            deal.urls["remove_offer"], {"modal-offer": offer.pk} | ignore, headers=xhr
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        deal.related_offers.add(offer)
        response = self.client.post(deal.urls["delete"], ignore)
        self.assertRedirects(response, Deal.urls["list"])

    def test_set_status(self):
        """The deal status modal works"""
        deal = factories.DealFactory.create()
        self.client.force_login(deal.owned_by)

        response = self.client.get(deal.urls["set_status"] + "?status=10")
        self.assertNotContains(response, "closing_type")
        self.assertNotContains(response, "closing_notice")

        response = self.client.get(deal.urls["set_status"] + "?status=20")
        self.assertContains(response, "Award of contract")

        response = self.client.get(deal.urls["set_status"] + "?status=30")
        self.assertContains(response, "Reason for losing")

        response = self.client.get(deal.urls["set_status"] + "?status=40")
        self.assertEqual(response.status_code, 400)
        response = self.client.get(deal.urls["set_status"] + "?status=abc")
        self.assertEqual(response.status_code, 400)

        response = self.client.post(deal.urls["set_status"] + "?status=20")
        self.assertContains(response, "This field is required when closing a deal.")

    def test_closing_with_unsent_offers(self):
        """Offers in preparation may have been sent as drafts, they are
        preselected and settled like offers which have been sent, dated
        with the closing of the deal; declining service groups discards
        them"""
        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        factories.ClosingTypeFactory.create(title="Lost", represents_a_win=False)
        details = {"title": "Offer", "postal_address": "A\nStreet\nCity"}

        for status, closing_type, offer_status in [
            ("declined", "Lost", Offer.DECLINED),
            ("accepted", "Won", Offer.ACCEPTED),
        ]:
            with self.subTest(status=status):
                deal = factories.DealFactory.create()
                offered = factories.OfferFactory.create(
                    status=Offer.OFFERED,
                    offered_on=in_days(-10),
                    valid_until=in_days(20),
                    **details,
                )
                draft = factories.OfferFactory.create(**details)
                group = factories.OfferFactory.create(
                    status=Offer.SERVICE_GROUP, **details
                )
                deal.related_offers.add(offered, draft, group)
                self.client.force_login(deal.owned_by)

                response = self.client.post(
                    f"/api/deals/{deal.pk}/status/",
                    {
                        "status": status,
                        "closing_type": closing_type,
                        "closed_on": in_days(-2).isoformat(),
                    },
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)
                for offer in [offered, draft, group]:
                    offer.refresh_from_db()
                self.assertEqual(
                    (offered.status, draft.status, group.status),
                    (offer_status, offer_status, Offer.SERVICE_GROUP),
                )
                self.assertEqual(offered.offered_on, in_days(-10))
                self.assertEqual(
                    (draft.offered_on, draft.valid_until), (in_days(-2), in_days(-2))
                )

        deal = factories.DealFactory.create()
        group = factories.OfferFactory.create(status=Offer.SERVICE_GROUP, **details)
        deal.related_offers.add(group)
        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {"status": "declined", "closing_type": "Lost", "offers": [group.pk]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        group.refresh_from_db()
        self.assertEqual(group.status, Offer.DISCARDED)

        # Service groups haven't been offered, the customer can't accept them
        deal = factories.DealFactory.create()
        group = factories.OfferFactory.create(status=Offer.SERVICE_GROUP, **details)
        deal.related_offers.add(group)
        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {"status": "accepted", "closing_type": "Won", "offers": [group.pk]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("service group", response.json()["detail"][0]["msg"])
        group.refresh_from_db()
        self.assertEqual(group.status, Offer.SERVICE_GROUP)

    def test_closing_deals_leaves_settled_offers_alone(self):
        """Closing a deal only preselects offers which aren't settled yet:
        Offers settled elsewhere (another deal, the offer form) or before
        reopening the deal have to be selected explicitly"""
        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        factories.ClosingTypeFactory.create(title="Lost", represents_a_win=False)
        deal = factories.DealFactory.create()
        offer = factories.OfferFactory.create(
            status=Offer.OFFERED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
            title="Offer",
            postal_address="A\nStreet\nCity",
        )
        deal.related_offers.add(offer)
        self.client.force_login(deal.owned_by)

        def close(status, closing_type, **kwargs):
            response = self.client.post(
                # Declining warns about the accepted offers staying accepted
                f"/api/deals/{deal.pk}/status/?ignore_warnings=accepted-offers-stay",
                {"status": status, "closing_type": closing_type} | kwargs,
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
            offer.refresh_from_db()
            return offer.status

        # Accepted directly, the customer said yes after all
        offer.status = Offer.ACCEPTED
        offer.save()
        self.assertEqual(close("declined", "Lost"), Offer.ACCEPTED)

        # Reopening and closing again only settles them when asked to
        self.assertEqual(close("open", None), Offer.ACCEPTED)
        self.assertEqual(close("declined", "Lost", offers=[offer.code]), Offer.DECLINED)
        self.assertEqual(close("open", None), Offer.DECLINED)
        self.assertEqual(close("accepted", "Won"), Offer.DECLINED)

        # Unknown offers are errors
        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {"status": "accepted", "closing_type": "Won", "offers": ["nope"]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)

    def test_settled_offers_are_closed_with_the_deal(self):
        """Offers settled with a deal are closed on the deal's closing date"""
        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        deal = factories.DealFactory.create()
        offer = factories.OfferFactory.create(
            status=Offer.OFFERED,
            offered_on=in_days(-60),
            valid_until=in_days(20),
            title="Offer",
            postal_address="A\nStreet\nCity",
        )
        deal.related_offers.add(offer)
        self.client.force_login(deal.owned_by)

        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {
                "status": "accepted",
                "closing_type": "Won",
                "closed_on": in_days(-30).isoformat(),
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.ACCEPTED)
        self.assertEqual(offer.closed_on, in_days(-30))

    def test_update_ignores_initial_customer_and_contact(self):
        """Query parameters for initial values only apply to new deals"""
        deal = factories.DealFactory.create()
        self.client.force_login(deal.owned_by)
        for param, pk in [("contact", deal.contact_id), ("customer", deal.customer_id)]:
            with self.subTest(param=param):
                response = self.client.get(deal.urls["update"] + f"?{param}={pk}")
                self.assertEqual(response.status_code, 200)

    def test_status_api_refuses_the_query_string(self):
        """The API takes the status from the body only, the web interface's
        query parameter is refused"""
        deal = factories.DealFactory.create()
        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        self.client.force_login(deal.owned_by)
        response = self.client.post(
            f"/api/deals/{deal.pk}/status/?status={Deal.DECLINED}",
            {"status": "accepted", "closing_type": "Won"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "unknown_parameter")
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.OPEN)

    def test_closed_deals_keep_their_closing_date(self):
        """Editing the closing of a closed deal keeps its date"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED, closed_on=in_days(-30)
        )
        self.client.force_login(deal.owned_by)

        response = self.client.get(deal.urls["set_status"] + f"?status={Deal.ACCEPTED}")
        self.assertContains(response, in_days(-30).isoformat())

        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {"status": "accepted", "closing_type": "Won"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        deal.refresh_from_db()
        self.assertEqual(deal.closed_on, in_days(-30))

    @travel("2020-02-18 12:00:00")
    def test_badge(self):
        """The deal badge contains expected informations"""
        self.assertEqual(
            factories.DealFactory.create().status_badge,
            '<span class="badge text-bg-info">Open since 18.02.2020</span>',
        )
        self.assertEqual(
            factories.DealFactory.create(
                status=Deal.ACCEPTED, closed_on=dt.date.today()
            ).pretty_status,
            "Accepted on 18.02.2020",
        )
        self.assertEqual(
            factories.DealFactory.create(
                status=Deal.OPEN,
                probability=Deal.LOW,
            ).status_badge,
            '<span class="badge text-bg-info">Open since 18.02.2020</span>',
        )

    def test_xlsx(self):
        """Smoke test of the deals XLSX export"""
        deal = factories.DealFactory.create()

        group = factories.AttributeGroupFactory.create()
        attribute = group.attributes.create(title="Test", position=0)
        deal.attributes.add(attribute)

        deal.values.create(type=factories.ValueTypeFactory.create(), value=42)
        deal.save()

        self.client.force_login(deal.owned_by)
        response = self.client.get("/deals/?export=xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["content-type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def test_decision_expected_on_conditionally_required(self):
        """The "decision expected on" field is required when probability is high"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)

        response = self.client.post(
            "/deals/create/",
            {
                "customer": person.organization.id,
                "contact": person.id,
                "title": "Some deal",
                "probability": Deal.HIGH,
                "owned_by": person.primary_contact_id,
                f"user_{person.primary_contact_id}_contribution": 100,
            },
        )
        self.assertContains(response, "This field is required when probability is high")

    def test_decision_expected_on_status(self):
        """The status of a deal depends on the "decision expected on" field"""
        today = dt.date.today()
        deal = Deal(decision_expected_on=today)
        self.assertEqual(
            deal.pretty_status,
            f"Decision expected on {local_date_format(today)}",
        )
        self.assertIn("bg-info", deal.status_badge)

        deal = Deal(decision_expected_on=in_days(-1))

        self.assertEqual(
            deal.pretty_status,
            f"Decision expected on {local_date_format(in_days(-1))}",
        )
        self.assertIn("bg-warning", deal.status_badge)

    def test_caveat_status(self):
        """The status changes after some days for inactive deals"""
        self.assertIn(
            "bg-info",
            Deal(created_at=timezone.now() - dt.timedelta(days=30)).status_badge,
        )
        self.assertIn(
            "bg-caveat",
            Deal(created_at=timezone.now() - dt.timedelta(days=360)).status_badge,
        )

    def test_update_with_archived_valuetype(self):
        """Deals using archived value types can be updated"""
        vt = factories.ValueTypeFactory.create(is_archived=True)
        deal = factories.DealFactory.create()
        deal.values.create(type=vt, value=200)
        deal.save()

        deal.refresh_from_db()
        self.assertEqual(deal.value, 200)

        self.client.force_login(deal.owned_by)
        response = self.client.get(deal.urls["update"])

        self.assertContains(response, f'name="value_{vt.id}"')
        self.assertContains(response, 'value="200.00"')

        self.assertNotContains(
            self.client.get(deal.urls["create"]), f'name="value_{vt.id}"'
        )

        # Deal has been saved twice (insert, and update with value)
        actions = LoggedAction.objects.for_model(deal).with_data(id=deal.id)
        self.assertEqual([action.action for action in actions], ["I", "U"])

        response = self.client.post(
            deal.urls["update"],
            {
                "customer": deal.customer_id,
                "contact": deal.contact_id,
                "title": deal.title,
                "probability": Deal.NORMAL,
                "owned_by": deal.owned_by_id,
                f"value_{vt.id}": 500,
                f"user_{deal.owned_by_id}_contribution": 100,
            },
        )
        self.assertRedirects(response, deal.urls["detail"])
        deal.refresh_from_db()
        self.assertEqual(deal.value, 500)

        # Deal has been saved _one_ additional time
        actions = LoggedAction.objects.for_model(deal).with_data(id=deal.id)
        self.assertEqual([action.action for action in actions], ["I", "U", "U"])

    def test_changed_since_loaded(self):
        """Saving a form which has been opened before the deal's values have
        been changed elsewhere warns instead of putting back the old values"""
        deal = factories.DealFactory.create()
        vt = factories.ValueTypeFactory.create()
        deal.values.create(type=vt, value=200)
        deal.save()
        deal.contributions.create(user=deal.owned_by, weight=100)
        self.client.force_login(deal.owned_by)

        response = self.client.get(deal.urls["update"])
        data = loaded_form_data(response)
        deal.values.update(value=300)
        deal.save()

        response = self.client.post(deal.urls["update"], data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["form"].warnings), ["changed-since-loaded"]
        )
        deal.refresh_from_db()
        self.assertEqual(deal.value, 300)

    def test_changing_values_of_accepted_deals_warns(self):
        """Values and contributions of accepted deals count in the accepted
        deals report, also in past months: changing them warns"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED,
            closed_on=in_days(-40),
            closing_type=factories.ClosingTypeFactory.create(),
        )
        vt = factories.ValueTypeFactory.create()
        deal.values.create(type=vt, value=200)
        deal.save()
        deal.contributions.create(user=deal.owned_by, weight=100)
        self.client.force_login(deal.owned_by)

        response = self.client.get(deal.urls["update"])
        data = loaded_form_data(response)

        # Other fields don't warn
        response = self.client.post(deal.urls["update"], data | {"title": "New"})
        self.assertRedirects(response, deal.urls["detail"])

        response = self.client.get(deal.urls["update"])
        data = loaded_form_data(response, **{f"value_{vt.id}": "300"})
        response = self.client.post(deal.urls["update"], data)
        self.assertContains(response, 'value="deal-accepted"')

        response = self.client.patch(
            f"/api/deals/{deal.pk}/",
            {"contributions": {deal.owned_by.get_short_name(): 50}},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["detail"][0]["code"], "deal-accepted")

        response = self.client.post(
            deal.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "deal-accepted"},
        )
        self.assertRedirects(response, deal.urls["detail"])
        deal.refresh_from_db()
        self.assertEqual(deal.value, 300)

    def test_update_with_archived_attribute(self):
        """Creating deals does not show archived attributes, but updating does"""
        group = factories.AttributeGroupFactory.create()
        group.attributes.create(title="ACTIVE")
        attribute = group.attributes.create(title="ARCHIVED", is_archived=True)

        deal = factories.DealFactory.create()

        self.client.force_login(deal.owned_by)
        response = self.client.get(deal.urls["update"])
        self.assertNotContains(response, "ARCHIVED")

        deal.attributes.add(attribute)
        response = self.client.get(deal.urls["update"])
        self.assertContains(response, "ARCHIVED")

        response = self.client.get(deal.urls["create"])
        self.assertNotContains(response, "ARCHIVED")

    def test_deal_group(self):
        """Deals are grouped according to their probability and how far off the
        decision is expected to come"""

        def idx(**kwargs):
            return deal_group(Deal(**kwargs))[0]

        self.assertEqual(idx(probability=Deal.UNKNOWN), 5)
        self.assertEqual(idx(), 4)
        self.assertEqual(idx(probability=Deal.NORMAL), 4)
        self.assertEqual(idx(probability=Deal.HIGH), 3)
        self.assertEqual(
            idx(probability=Deal.HIGH, decision_expected_on=in_days(90)),
            3,
        )
        self.assertEqual(
            idx(probability=Deal.HIGH, decision_expected_on=in_days(30)),
            2,
        )
        self.assertEqual(
            idx(probability=Deal.HIGH, decision_expected_on=in_days(20)),
            1,
        )

    @travel("2026-10-31 12:00")
    def test_accepted_deals_chart(self):
        """Accepted deals per month and value type, with the target"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED, closed_on=dt.date(2026, 9, 15)
        )
        vt = factories.ValueTypeFactory.create(weekly_target=70)
        deal.values.create(type=vt, value=400)
        deal.save()
        self.client.force_login(deal.owned_by)

        def chart(date_from, date_until):
            return self.client.get(
                f"/report/accepted-deals/?date_from={date_from}&date_until={date_until}"
            ).context["chart"]

        # A week across the end of a month, a single month
        self.assertIsNone(chart("2026-10-26", "2026-11-01"))
        self.assertIsNone(chart("2026-09-01", "2026-09-30"))

        [_august, september, october] = chart("2026-08-01", "2026-10-15")["columns"]
        self.assertIn(f"{vt}: 400.00", september["title"])
        # Cumulative, 10 per day, October is cut off by the date range
        self.assertIn("Target: 610.00", september["title"])
        self.assertIn("Target: 760.00", october["title"])
        self.assertIn(f"{vt}: 400.00", october["title"])

    @travel("2026-10-31 12:00")
    def test_accepted_deals_chart_colors(self):
        """More value types than colors reuse the colors"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED, closed_on=dt.date(2026, 9, 15)
        )
        for _i in range(9):
            factories.ValueTypeFactory.create(weekly_target=70)
        self.client.force_login(deal.owned_by)
        response = self.client.get(
            "/report/accepted-deals/?date_from=2026-08-01&date_until=2026-10-15"
        )
        self.assertContains(response, "wb-series-8")
        self.assertNotContains(response, "wb-series-9")

    def test_deal_reporting(self):
        """Deal reporting: Accepted and declined deals, history of deals"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED, closed_on=dt.date.today()
        )
        deal.contributions.create(user=deal.owned_by)
        vt1 = factories.ValueTypeFactory.create(position=1)
        vt2 = factories.ValueTypeFactory.create(position=0)
        deal.values.create(type=vt1, value=200)
        deal.values.create(type=vt2, value=400)
        deal.save()

        self.client.force_login(deal.owned_by)

        response = self.client.get(
            "/report/accepted-deals/?date_from=2020-01-01&date_until=2099-01-01"
        )
        self.assertContains(response, "Accepted deals")
        # Too many months for a chart
        self.assertIsNone(response.context["chart"])

        stats = accepted_deals([dt.date(2020, 1, 1), dt.date(2099, 1, 1)])
        self.assertEqual(
            stats["by_valuetype"],
            [
                {"type": vt2, "target": None, "sum": Decimal(400)},
                {"type": vt1, "target": None, "sum": Decimal(200)},
            ],
        )
        self.assertEqual(len(stats["by_user"]), 1)
        self.assertEqual(stats["count"], 1)
        self.assertEqual(stats["sum"], Decimal(600))

        stats = accepted_deals([dt.date(2020, 1, 1), dt.date(2099, 1, 1)], users=[])
        self.assertEqual(stats["sum"], Decimal(0))

        # Several contributors and none at all, the totals count deals
        deal.contributions.create(user=factories.UserFactory.create())
        deal.contributions.create(user=factories.UserFactory.create())
        other = factories.DealFactory.create(
            status=Deal.ACCEPTED, closed_on=dt.date.today()
        )
        other.values.create(type=vt1, value=100)
        other.save()
        stats = accepted_deals([dt.date(2020, 1, 1), dt.date(2099, 1, 1)])
        self.assertEqual(len(stats["by_user"]), 3)
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["sum"], Decimal(700))

        response = self.client.get("/report/declined-deals/")
        self.assertContains(response, "Declined deals")

        response = self.client.get("/report/deal-history/")
        self.assertContains(response, "Deal history")

    def test_accepted_offers_without_deal(self):
        """Accepted offers without deal are added to the accepted deals"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED, closed_on=dt.date.today()
        )
        deal.values.create(type=factories.ValueTypeFactory.create(), value=600)
        deal.save()

        def accepted_offer(**kwargs):
            offer = factories.OfferFactory.create(**kwargs)
            factories.ServiceFactory.create(
                project=offer.project, offer=offer, cost=100
            )
            offer.status = Offer.ACCEPTED
            offer.closed_on = dt.date.today()
            offer.save()
            return offer

        offer = accepted_offer()
        deal.related_offers.add(accepted_offer())
        accepted_offer(project=factories.ProjectFactory.create(type="internal"))

        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(list(stats["offers"]), [offer])
        self.assertEqual(stats["count"], 2)
        self.assertEqual(stats["sum"], Decimal(700))
        self.assertEqual(stats["by_month_and_valuetype"][0]["sum"], Decimal(700))
        self.assertEqual(
            [(row["user"], row["sum"]) for row in stats["by_user"]],
            [(offer.owned_by, Decimal(100))],
        )

        self.client.force_login(deal.owned_by)
        response = self.client.get("/report/accepted-deals/")
        self.assertContains(response, "Offers without deal")
        self.assertContains(response, offer.code)
        response = self.client.get(
            f"/report/accepted-deals/deals/?user={offer.owned_by.id}"
        )
        self.assertContains(response, offer.code)
        data = self.client.get("/api/deals/stats/").json()["accepted"]
        self.assertEqual(data["sum"], "700.00")
        self.assertEqual([o["code"] for o in data["offers_without_deal"]], [offer.code])
        self.assertEqual(data["by_month"][0]["offers_without_deal"], "100.00")

    @travel("2027-04-15 12:00")
    def test_offers_beyond_deals(self):
        """From 2027 on, deals belong to one project: its accepted offers count
        where they exceed its accepted deals, in the month of the offer which
        goes over; projects with open deals wait; old links still cover"""
        value_type = factories.ValueTypeFactory.create()

        def deal(project, value, status=Deal.ACCEPTED, closed_on=None):
            deal = factories.DealFactory.create(
                project=project, status=status, closed_on=closed_on
            )
            deal.values.create(type=value_type, value=value)
            deal.save()
            return deal

        def accepted_offer(project, cost, closed_on):
            offer = factories.OfferFactory.create(project=project)
            factories.ServiceFactory.create(project=project, offer=offer, cost=cost)
            offer.status = Offer.ACCEPTED
            offer.closed_on = closed_on
            offer.save()
            return offer

        project = factories.ProjectFactory.create()
        deal(project, 1000, closed_on=dt.date(2027, 2, 1))
        accepted_offer(project, 600, dt.date(2027, 1, 10))
        beyond = accepted_offer(project, 700, dt.date(2027, 3, 10))
        # Without deal: counts in full
        without = accepted_offer(
            factories.ProjectFactory.create(), 200, dt.date(2027, 3, 1)
        )
        # Open deals make their project's offers wait
        waiting = factories.ProjectFactory.create()
        deal(waiting, 100, status=Deal.OPEN)
        accepted_offer(waiting, 500, dt.date(2027, 3, 1))
        # Old links still cover
        old = factories.DealFactory.create(
            status=Deal.ACCEPTED, closed_on=dt.date(2026, 12, 20)
        )
        old.related_offers.add(
            accepted_offer(factories.ProjectFactory.create(), 300, dt.date(2027, 1, 5))
        )
        # A deal of December covers its project's offers of January
        december = factories.ProjectFactory.create()
        deal(december, 400, closed_on=dt.date(2026, 12, 15))
        accepted_offer(december, 400, dt.date(2027, 1, 5))

        stats = accepted_deals([dt.date(2027, 1, 1), dt.date(2027, 3, 31)])
        self.assertEqual(
            [(offer, offer.won, offer.beyond_deals) for offer in stats["offers"]],
            [(without, Decimal(200), False), (beyond, Decimal(300), True)],
        )
        self.assertEqual(stats["sum"], Decimal(1500))
        months = {
            row["month"]: row["offers"] for row in stats["by_month_and_valuetype"]
        }
        self.assertEqual(months[dt.date(2027, 3, 1)], Decimal(500))

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get(
            "/report/accepted-deals/?date_from=2027-01-01&date_until=2027-03-31"
        )
        self.assertContains(response, "Offer beyond deals")
        data = self.client.get("/api/deals/stats/?period=2027-Q1").json()["accepted"]
        self.assertEqual(
            [(o["code"], o["won"]) for o in data["offers_without_deal"]],
            [(without.code, "200.00"), (beyond.code, "300.00")],
        )

    def test_migration_open_deals_get_a_project(self):
        """Open deals get the directly linked project, else the project of
        their largest accepted offers, else of their largest offers; closed
        deals keep their old links only"""
        forwards = importlib.import_module(
            "workbench.deals.migrations.0015_open_deals_project"
        ).forwards
        first, second = factories.ProjectFactory.create_batch(2)

        def offer(project, total, status=Offer.OFFERED):
            offer = factories.OfferFactory.create(project=project)
            # Saving computes the totals from the services
            Offer.objects.filter(pk=offer.pk).update(
                total_excl_tax=total, status=status
            )
            return offer

        direct = factories.DealFactory.create()
        direct.related_projects.add(second)
        direct.related_offers.add(offer(first, 1000))
        accepted = factories.DealFactory.create()
        accepted.related_offers.add(
            offer(first, 1000), offer(second, 100, status=Offer.ACCEPTED)
        )
        largest = factories.DealFactory.create()
        largest.related_offers.add(offer(first, 100), offer(second, 1000))
        closed = factories.DealFactory.create(status=Deal.DECLINED)
        closed.related_projects.add(first)
        nothing = factories.DealFactory.create()

        forwards(apps, None)
        for deal, project in [
            (direct, second),
            (accepted, second),
            (largest, second),
            (closed, None),
            (nothing, None),
        ]:
            deal.refresh_from_db()
            self.assertEqual(deal.project, project)

    @travel("2026-12-20 12:00")
    def test_deal_projects_before_the_switch(self):
        """Before 2027 the old rule counts; deals of a project (Deal.project)
        created before then without old links cover its offers like projects
        linked directly. Later deals and the project chosen for deals with old
        links leave past months alone."""
        december = factories.ProjectFactory.create()
        factories.DealFactory.create(
            project=december, status=Deal.ACCEPTED, closed_on=dt.date.today()
        )
        migrated = factories.ProjectFactory.create()
        factories.DealFactory.create(
            project=migrated, status=Deal.OPEN
        ).related_offers.add(factories.OfferFactory.create(project=migrated))
        later = factories.ProjectFactory.create()

        def accepted_offer(project):
            offer = factories.OfferFactory.create(project=project)
            factories.ServiceFactory.create(project=project, offer=offer, cost=100)
            offer.status = Offer.ACCEPTED
            offer.closed_on = dt.date.today()
            offer.save()
            return offer

        accepted_offer(december)
        counted = [accepted_offer(migrated), accepted_offer(later)]
        with travel("2027-02-01 12:00"):
            factories.DealFactory.create(project=later, status=Deal.OPEN)

        self.assertEqual(
            list(
                accepted_deals([dt.date(2026, 12, 1), dt.date(2026, 12, 31)])["offers"]
            ),
            counted,
        )

    def test_accepted_offers_of_directly_linked_projects(self):
        """Offers accepted on a project which an open or accepted deal links
        directly count with that deal, not on their own; declined deals
        don't cover them"""
        offer = factories.OfferFactory.create()
        factories.ServiceFactory.create(project=offer.project, offer=offer, cost=100)
        offer.status = Offer.ACCEPTED
        offer.closed_on = dt.date.today()
        offer.save()
        deal = factories.DealFactory.create()
        deal.related_projects.add(offer.project)
        today = [dt.date.today(), dt.date.today()]

        self.assertEqual(list(accepted_deals(today)["offers"]), [])
        deal.status = Deal.DECLINED
        deal.closing_type = factories.ClosingTypeFactory.create()
        deal.closed_on = dt.date.today()
        deal.save()
        self.assertEqual(list(accepted_deals(today)["offers"]), [offer])

    def test_accepted_offers_of_declined_deals(self):
        """Accepted offers whose deals have all been declined count like offers
        without deal"""
        offer = factories.OfferFactory.create()
        factories.ServiceFactory.create(project=offer.project, offer=offer, cost=100)
        offer.status = Offer.ACCEPTED
        offer.closed_on = dt.date.today()
        offer.save()
        declined = factories.DealFactory.create(status=Deal.DECLINED)
        declined.related_offers.add(offer)

        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(list(stats["offers"]), [offer])

        # Another deal which isn't declined covers it
        factories.DealFactory.create().related_offers.add(offer)
        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(list(stats["offers"]), [])

    def test_without_third_party_costs(self):
        """Offers and maintenance without deal count their in-house work:
        after the discount, without third party costs"""
        offer = factories.OfferFactory.create()
        factories.ServiceFactory.create(
            project=offer.project, offer=offer, cost=1000, third_party_costs=600
        )
        factories.ServiceFactory.create(
            project=offer.project,
            offer=offer,
            cost=500,
            third_party_costs=500,
            is_optional=True,
        )
        offer.status = Offer.ACCEPTED
        offer.closed_on = dt.date.today()
        offer.discount = 100
        offer.save()

        project = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.SENT,
            subtotal=300,
            third_party_costs=100,
            liable_to_vat=False,
        )

        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(offer.gross_margin, Decimal(300))
        self.assertEqual(stats["offers_sum"], Decimal(300))
        self.assertEqual(stats["maintenance_sum"], Decimal(200))
        self.assertEqual(stats["sum"], Decimal(500))

    def test_maintenance_without_deal(self):
        """Invoices of maintenance projects without deal are added to the
        accepted deals, credited to the project owner"""

        def invoiced(project, amount):
            return factories.InvoiceFactory.create(
                project=project,
                customer=project.customer,
                contact=project.contact,
                status=Invoice.SENT,
                subtotal=amount,
                liable_to_vat=False,
            )

        maintenance = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        invoiced(maintenance, 300)
        # Not counted: order projects, maintenance with an accepted offer,
        # linked to a deal directly or through an offer
        invoiced(factories.ProjectFactory.create(type=Project.ORDER), 1000)
        offered = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.OfferFactory.create(project=offered, status=Offer.ACCEPTED)
        invoiced(offered, 1000)
        linked = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.DealFactory.create(customer=linked.customer).related_projects.add(
            linked
        )
        invoiced(linked, 1000)
        via_offer = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.DealFactory.create(customer=via_offer.customer).related_offers.add(
            factories.OfferFactory.create(project=via_offer)
        )
        invoiced(via_offer, 1000)

        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(
            [(row["project"], row["sum"]) for row in stats["maintenance"]],
            [(maintenance, Decimal(300))],
        )
        self.assertEqual(stats["sum"], Decimal(300))
        self.assertEqual(stats["by_month_and_valuetype"][0]["maintenance"], 300)
        self.assertEqual(
            [(row["user"], row["sum"]) for row in stats["by_user"]],
            [(maintenance.owned_by, Decimal(300))],
        )
        stats = accepted_deals([dt.date.today(), dt.date.today()], users=[])
        self.assertEqual(stats["sum"], 0)

        self.client.force_login(maintenance.owned_by)
        response = self.client.get("/report/accepted-deals/")
        self.assertContains(response, "Maintenance without deal")
        self.assertContains(response, maintenance.code)
        response = self.client.get(
            f"/report/accepted-deals/deals/?user={maintenance.owned_by.id}"
        )
        self.assertContains(response, maintenance.code)
        data = self.client.get("/api/deals/stats/").json()["accepted"]
        self.assertEqual(data["sum"], "300.00")
        self.assertEqual(
            [row["project"]["code"] for row in data["maintenance_without_deal"]],
            [maintenance.code],
        )
        self.assertEqual(data["by_month"][0]["maintenance_without_deal"], "300.00")

    def test_maintenance_with_declined_deals(self):
        """Declined deals don't cover maintenance, like accepted offers whose
        deals have all been declined"""
        project = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.DealFactory.create(
            customer=project.customer, status=Deal.DECLINED
        ).related_projects.add(project)
        factories.DealFactory.create(
            customer=project.customer, status=Deal.DECLINED
        ).related_offers.add(
            factories.OfferFactory.create(project=project, status=Offer.DECLINED)
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            status=Invoice.SENT,
            subtotal=300,
            liable_to_vat=False,
        )

        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(
            [(row["project"], row["sum"]) for row in stats["maintenance"]],
            [(project, Decimal(300))],
        )

        # An open deal covers it
        factories.DealFactory.create(customer=project.customer).related_projects.add(
            project
        )
        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(stats["maintenance"], [])

    def test_maintenance_without_deal_third_party_costs(self):
        """Third party costs repeated on the final invoice and its down
        payment are deducted once"""
        project = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        common = {
            "project": project,
            "customer": project.customer,
            "status": Invoice.SENT,
            "liable_to_vat": False,
            "third_party_costs": 200,
        }
        down_payment = factories.InvoiceFactory.create(
            **common, type=Invoice.DOWN_PAYMENT, subtotal=1000
        )
        final = factories.InvoiceFactory.create(
            **common, subtotal=3000, down_payment_total=1000
        )
        down_payment.down_payment_applied_to = final
        down_payment.save()

        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(stats["maintenance_sum"], Decimal(2800))
        self.assertEqual(stats["maintenance"][0]["sum"], Decimal(2800))
        self.assertEqual(stats["by_month_and_valuetype"][0]["maintenance"], 2800)

        self.client.force_login(project.owned_by)
        [row] = self.client.get("/api/deals/stats/").json()["accepted"][
            "maintenance_without_deal"
        ]
        self.assertEqual(row["gross_margin"], "2800.00")

    def test_maintenance_without_deal_costs_without_invoice(self):
        """Logged third party costs count in periods without invoice too, the
        months add up to the whole period"""
        project = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        for day in [dt.date(2026, 9, 15), dt.date(2026, 11, 15)]:
            factories.InvoiceFactory.create(
                project=project,
                customer=project.customer,
                status=Invoice.SENT,
                invoiced_on=day,
                subtotal=1000,
                liable_to_vat=False,
            )
        factories.LoggedCostFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_on=dt.date(2026, 10, 10),
            cost=300,
            third_party_costs=300,
        )

        # Costs the invoiced third party costs cover change nothing
        covered = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.InvoiceFactory.create(
            project=covered,
            customer=covered.customer,
            status=Invoice.SENT,
            invoiced_on=dt.date(2026, 9, 15),
            subtotal=1000,
            third_party_costs=500,
            liable_to_vat=False,
        )
        factories.LoggedCostFactory.create(
            service=factories.ServiceFactory.create(project=covered),
            rendered_on=dt.date(2026, 10, 10),
            cost=300,
            third_party_costs=300,
        )

        october = accepted_deals([dt.date(2026, 10, 1), dt.date(2026, 10, 31)])
        self.assertEqual(october["maintenance_sum"], Decimal(-300))
        self.assertEqual([row["project"] for row in october["maintenance"]], [project])
        quarter = accepted_deals([dt.date(2026, 9, 1), dt.date(2026, 11, 30)])
        self.assertEqual(quarter["maintenance_sum"], Decimal(1700 + 500))

    def test_related_offers(self):
        """Offers can be linked to deals"""
        offer = factories.OfferFactory.create(
            title="Test",
            postal_address="Test\nTest street\nTest",
            # offered_on=in_days(0),
            # valid_until=in_days(60),
        )
        deal = factories.DealFactory.create(customer=offer.project.customer)

        self.client.force_login(deal.owned_by)

        # No related offers, field should not exist at all
        response = self.client.get(deal.urls["set_status"] + "?status=20")
        self.assertNotContains(response, "related_offers")

        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": ""}, headers=MODAL
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": offer.pk}, headers=MODAL
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        self.assertEqual(deal.related_offers.get(), offer)

        # Related offers should now appear in the form
        response = self.client.get(deal.urls["set_status"] + "?status=20")
        self.assertContains(response, "related_offers")
        self.assertContains(response, offer.code)

        # Accept the deal, and accept related offers while doing this
        closing_type = factories.ClosingTypeFactory.create(represents_a_win=True)
        response = self.client.post(
            deal.urls["set_status"] + "?status=20",
            {"closing_type": closing_type.pk, "related_offers": [offer.pk]},
            headers=MODAL,
        )
        self.assertContains(response, "Offered on date missing for selected state.")
        self.assertContains(response, "Valid until date missing for selected state.")
        # print(response, response.content.decode("utf-8"))

        offer.offered_on = in_days(0)
        offer.valid_until = in_days(60)
        offer.save()

        response = self.client.post(
            deal.urls["set_status"] + "?status=20",
            {
                "closed_on": dt.date.today().isoformat(),
                "closing_type": closing_type.pk,
                "related_offers": [offer.pk],
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        offer.refresh_from_db()
        self.assertEqual(offer.status, offer.ACCEPTED)
        self.assertTrue(offer.closed_on is not None)

        # Closed deals keep their offers
        response = self.client.post(
            deal.urls["remove_offer"],
            {"modal-offer": offer.pk},
            follow=True,
        )
        self.assertEqual(deal.related_offers.get(), offer)
        self.assertContains(response, "only be linked to and unlinked from open")
        # Accepted deals only take accepted offers
        self.assertContains(response, deal.urls["add_offer"])
        self.assertNotContains(response, deal.urls["remove_offer"])

    def test_related_offer_rules(self):
        """Only offers which aren't closed yet are linked to open deals, offers
        of other customers are a warning"""
        offer = factories.OfferFactory.create()
        deal = factories.DealFactory.create(customer=offer.project.customer)
        self.client.force_login(deal.owned_by)

        response = self.client.post(
            deal.urls["remove_offer"],
            {"modal-offer": offer.pk},
            follow=True,
        )
        self.assertContains(response, "isn&#x27;t linked to this deal")

        self.client.post(
            deal.urls["add_offer"], {"modal-offer": offer.pk}, headers=MODAL
        )
        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": offer.pk}, headers=MODAL
        )
        self.assertContains(response, "is already linked to this deal")

        response = self.client.post(
            deal.urls["remove_offer"], {"modal-offer": offer.pk}
        )
        self.assertRedirects(response, deal.urls["detail"])
        self.assertFalse(deal.related_offers.exists())

        declined = factories.OfferFactory.create(
            project=offer.project, status=Offer.DECLINED
        )
        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": declined.pk}, headers=MODAL
        )
        self.assertContains(response, "only offers which are in preparation")

        # Service groups are never sent, neither to open nor accepted deals
        group = factories.OfferFactory.create(
            project=offer.project, status=Offer.SERVICE_GROUP
        )
        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": group.pk}, headers=MODAL
        )
        self.assertContains(response, "only offers which are in preparation")
        Deal.objects.filter(pk=deal.pk).update(
            status=Deal.ACCEPTED, closed_on=in_days(-1)
        )
        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": group.pk}, headers=MODAL
        )
        self.assertContains(response, "service groups can")
        Deal.objects.filter(pk=deal.pk).update(status=Deal.OPEN, closed_on=None)

        other = factories.OfferFactory.create()
        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": other.pk}, headers=MODAL
        )
        self.assertContains(response, "belongs to a project of")
        self.assertFalse(deal.related_offers.exists())

        form = response.context["form"]
        response = self.client.post(
            deal.urls["add_offer"],
            {
                "modal-offer": other.pk,
                form.ignore_warnings_id: form.ignore_warnings_value,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(deal.related_offers.get(), other)

    def test_link_offers_to_accepted_deals(self):
        """Offers which haven't been declined can be linked to accepted deals
        later, e.g. so that the accepted deals report doesn't count them
        twice, or the detailed offer of a contract the deal sums up"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED, closed_on=in_days(-10)
        )
        offer = factories.OfferFactory.create(
            project=factories.ProjectFactory.create(customer=deal.customer),
            status=Offer.ACCEPTED,
            closed_on=in_days(-12),
        )
        offered = factories.OfferFactory.create(
            project=offer.project, status=Offer.OFFERED
        )
        declined = factories.OfferFactory.create(
            project=offer.project, status=Offer.DECLINED
        )
        self.client.force_login(deal.owned_by)

        response = self.client.get(deal.urls["detail"])
        self.assertContains(response, deal.urls["add_offer"])

        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": declined.pk}, headers=MODAL
        )
        self.assertContains(response, "declined and discarded offers and")

        # Sent offers stay sent, the deal stays accepted
        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": offered.pk}, headers=MODAL
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        offered.refresh_from_db()
        self.assertEqual(offered.status, Offer.OFFERED)
        deal.related_offers.remove(offered)

        response = self.client.post(
            deal.urls["add_offer"],
            {
                "modal-offer": offer.pk,
                WarningsForm.ignore_warnings_id: "counted-on-own",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(deal.related_offers.get(), offer)
        offer.refresh_from_db()
        self.assertEqual(offer.closed_on, in_days(-12))

        # Unlinking still needs an open deal, declined deals stay closed
        response = self.client.post(
            deal.urls["remove_offer"],
            {"modal-offer": offer.pk},
            follow=True,
        )
        self.assertEqual(deal.related_offers.get(), offer)
        Deal.objects.filter(pk=deal.pk).update(status=Deal.DECLINED)
        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": offered.pk}, headers=MODAL
        )
        self.assertContains(response, "only be linked to")

    def test_related_projects(self):
        """Projects are linked to open and accepted deals, e.g. maintenance
        sold without offer, so that the accepted deals report doesn't count
        their invoices on their own"""
        deal = factories.DealFactory.create(status=Deal.ACCEPTED, closed_on=in_days(-1))
        project = factories.ProjectFactory.create(
            customer=deal.customer, type=Project.MAINTENANCE
        )
        self.client.force_login(deal.owned_by)

        response = self.client.get(deal.urls["detail"])
        self.assertContains(response, deal.urls["add_project"])

        response = self.client.post(
            deal.urls["add_project"], {"modal-project": project.pk}, headers=MODAL
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(deal.related_projects.get(), project)
        response = self.client.post(
            deal.urls["add_project"], {"modal-project": project.pk}, headers=MODAL
        )
        self.assertContains(response, "is already linked to this deal")

        internal = factories.ProjectFactory.create(
            customer=deal.customer, type=Project.INTERNAL
        )
        response = self.client.post(
            deal.urls["add_project"], {"modal-project": internal.pk}, headers=MODAL
        )
        self.assertContains(response, "Internal projects")

        other = factories.ProjectFactory.create()
        response = self.client.post(
            deal.urls["add_project"], {"modal-project": other.pk}, headers=MODAL
        )
        self.assertContains(response, "belongs to")

        # Accepted deals warn (test_unlink_project_from_accepted_deal)
        response = self.client.post(
            deal.urls["remove_project"],
            {
                "modal-project": project.pk,
                WarningsForm.ignore_warnings_id: "deal-accepted",
            },
        )
        self.assertRedirects(response, deal.urls["detail"])
        self.assertFalse(deal.related_projects.exists())

        Deal.objects.filter(pk=deal.pk).update(status=Deal.DECLINED)
        response = self.client.post(
            deal.urls["add_project"], {"modal-project": project.pk}, headers=MODAL
        )
        self.assertContains(response, "open or accepted deals")

    def test_related_offers_counted_on_their_own(self):
        """Linking an accepted offer the accepted deals report counts on its
        own to an accepted deal warns, it moves to the deal, also out of a
        past month"""
        deal = factories.DealFactory.create(status=Deal.ACCEPTED, closed_on=in_days(-1))
        offer = factories.OfferFactory.create(
            project__customer=deal.customer,
            status=Offer.ACCEPTED,
            closed_on=in_days(-60),
        )
        self.client.force_login(deal.owned_by)

        response = self.client.post(
            deal.urls["add_offer"], {"modal-offer": offer.pk}, headers=MODAL
        )
        self.assertContains(response, 'value="counted-on-own"')
        self.assertFalse(deal.related_offers.exists())

        response = self.client.post(
            f"/api/deals/{deal.pk}/offers/",
            {"offers": [offer.pk]},
            content_type="application/json",
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["detail"][0]["code"], "counted-on-own")

        response = self.client.post(
            f"/api/deals/{deal.pk}/offers/?ignore_warnings=counted-on-own",
            {"offers": [offer.pk]},
            content_type="application/json",
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(deal.related_offers.get(), offer)

        # Offers covered by another deal don't count on their own
        other = factories.DealFactory.create(
            customer=deal.customer, status=Deal.ACCEPTED, closed_on=in_days(-1)
        )
        response = self.client.post(
            other.urls["add_offer"], {"modal-offer": offer.pk}, headers=MODAL
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_related_projects_counted_on_their_own(self):
        """Linking a project whose accepted offers or invoiced maintenance the
        accepted deals report counts on their own warns, they move to the
        deal, also out of past months"""
        deal = factories.DealFactory.create(status=Deal.ACCEPTED, closed_on=in_days(-1))
        project = factories.ProjectFactory.create(
            customer=deal.customer, type=Project.MAINTENANCE
        )
        self.client.force_login(deal.owned_by)

        def link():
            return self.client.post(
                deal.urls["add_project"], {"modal-project": project.pk}, headers=MODAL
            )

        # Invoices in preparation don't count yet
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            subtotal=100,
            third_party_costs=0,
        )
        response = link()
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        deal.related_projects.clear()

        Invoice.objects.filter(pk=invoice.pk).update(
            status=Invoice.SENT, invoiced_on=in_days(-60)
        )
        response = link()
        self.assertContains(response, "on their own. Linked")
        form = response.context["form"]
        response = self.client.post(
            deal.urls["add_project"],
            {
                "modal-project": project.pk,
                form.ignore_warnings_id: form.ignore_warnings_value,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        deal.related_projects.clear()

        # Accepted offers too, also on orders; not when the offers are
        # covered by a deal already
        project.type = Project.ORDER
        project.save()
        offer = factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, closed_on=in_days(-60)
        )
        response = link()
        self.assertContains(response, "on their own. Linked")
        other = factories.DealFactory.create(customer=deal.customer)
        other.related_offers.add(offer)
        response = link()
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_decline_related_offer_with_planned_work(self):
        """Declining a related offer through a deal forces a decision about
        its planning entries"""
        closing_type = factories.ClosingTypeFactory.create(represents_a_win=False)
        self.client.force_login(factories.UserFactory.create())

        def declined_offer_with_planned_work():
            offer = factories.OfferFactory.create(
                title="Test",
                postal_address="Test\nTest street\nTest",
                offered_on=in_days(0),
                valid_until=in_days(60),
            )
            deal = factories.DealFactory.create(customer=offer.project.customer)
            factories.PlannedWorkFactory.create(
                project=offer.project, offer=offer, weeks=[in_days(7)]
            )
            self.client.post(deal.urls["add_offer"], {"modal-offer": offer.pk})
            self.assertEqual(deal.related_offers.get(), offer)
            return deal, offer

        # No decision about the linked planning entries yet -- rejected
        deal, offer = declined_offer_with_planned_work()
        response = self.client.post(
            deal.urls["set_status"] + "?status=30",
            {
                "closed_on": dt.date.today().isoformat(),
                "closing_type": closing_type.pk,
                "related_offers": [offer.pk],
            },
        )
        self.assertContains(
            response,
            "Please decide whether the linked planning entries should be deleted.",
        )
        self.assertEqual(offer.planned_work.count(), 1)

        # Deciding to keep the planning entries succeeds and leaves them be
        deal, offer = declined_offer_with_planned_work()
        response = self.client.post(
            deal.urls["set_status"] + "?status=30",
            {
                "closed_on": dt.date.today().isoformat(),
                "closing_type": closing_type.pk,
                "related_offers": [offer.pk],
                "delete_planned_work": "0",
            },
        )
        self.assertRedirects(response, deal.urls["detail"])
        offer.refresh_from_db()
        self.assertEqual(offer.status, offer.DECLINED)
        self.assertEqual(offer.planned_work.count(), 1)

        # Deciding to delete the planning entries removes them
        deal, offer = declined_offer_with_planned_work()
        response = self.client.post(
            deal.urls["set_status"] + "?status=30",
            {
                "closed_on": dt.date.today().isoformat(),
                "closing_type": closing_type.pk,
                "related_offers": [offer.pk],
                "delete_planned_work": "1",
            },
        )
        self.assertRedirects(response, deal.urls["detail"])
        offer.refresh_from_db()
        self.assertEqual(offer.status, offer.DECLINED)
        self.assertEqual(offer.planned_work.count(), 0)

    def test_decline_deal_keeps_past_planned_work(self):
        """Declining a deal only deletes the planned work of its offers after
        the current week"""
        closing_type = factories.ClosingTypeFactory.create(represents_a_win=False)
        offer = factories.OfferFactory.create(
            status=Offer.OFFERED,
            title="Offer",
            postal_address="A\nStreet\nCity",
            offered_on=in_days(0),
            valid_until=in_days(60),
        )
        deal = factories.DealFactory.create(customer=offer.project.customer)
        deal.related_offers.add(offer)
        this_week = monday()
        past = factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, weeks=[this_week - dt.timedelta(days=7)]
        )
        future = factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, weeks=[this_week + dt.timedelta(days=7)]
        )
        self.client.force_login(deal.owned_by)
        response = self.client.post(
            deal.urls["set_status"] + "?status=30",
            {
                "closed_on": dt.date.today().isoformat(),
                "closing_type": closing_type.pk,
                "related_offers": [offer.pk],
                "delete_planned_work": "1",
            },
        )
        self.assertRedirects(response, deal.urls["detail"])
        self.assertEqual(list(offer.planned_work.all()), [past])
        self.assertFalse(PlannedWork.objects.filter(pk=future.pk).exists())

    def test_all_contributions(self):
        """The contributions calculation works as expected"""
        deal = factories.DealFactory.create()
        deal.values.create(type=factories.ValueTypeFactory.create(), value=42)
        deal.save()

        c1 = deal.contributions.create(user=deal.owned_by, weight=75)
        other = factories.UserFactory.create()
        c2 = deal.contributions.create(user=other, weight=25)

        self.assertEqual(
            deal.all_contributions,
            [
                {"user": deal.owned_by, "value": Decimal("31.50"), "pretty": None},
                {"user": other, "value": Decimal("10.50"), "pretty": None},
            ],
        )

        self.assertEqual(str(c1), f"{deal.owned_by}: 75")
        self.assertEqual(str(c2), f"{other}: 25")

    def test_gross_margin_projection_third_party_costs(self):
        """Third party costs on invoices and logged ones are deducted once"""
        service = factories.ServiceFactory.create()
        project = service.project
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            subtotal=1000,
            third_party_costs=600,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service, cost=600, third_party_costs=600
        )

        self.assertEqual(gross_margin_projection([project.id])[project.id], 400)

    def test_link_offer_of_internal_project(self):
        """Offers of internal projects can't be linked to deals, like the
        internal projects themselves"""
        offer = factories.OfferFactory.create(
            project=factories.ProjectFactory.create(type=Project.INTERNAL)
        )
        deal = factories.DealFactory.create(customer=offer.project.customer)
        self.client.force_login(deal.owned_by)
        response = self.client.post(deal.urls["add_offer"], {"modal-offer": offer.pk})
        self.assertContains(
            response, "Offers of internal projects can&#x27;t be linked"
        )
        self.assertFalse(deal.related_offers.exists())

    def test_unlink_project_accepted_offers_count_on_own(self):
        """Unlinking a project from an open deal warns when its accepted
        offers then count on their own, in a modal"""
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED, closed_on=in_days(-40)
        )
        deal = factories.DealFactory.create(customer=offer.project.customer)
        deal.related_projects.add(offer.project)
        self.client.force_login(deal.owned_by)

        xhr = MODAL
        response = self.client.get(deal.urls["detail"])
        self.assertContains(
            response, f"{deal.urls['remove_project']}?modal-project={offer.project.pk}"
        )
        response = self.client.post(
            deal.urls["remove_project"],
            {"modal-project": offer.project.pk},
            headers=xhr,
        )
        self.assertContains(response, 'value="offers-count-on-own"')
        self.assertContains(response, offer.code)
        self.assertTrue(deal.related_projects.exists())

    def test_declining_open_deal_project_accepted_offers_count_on_own(self):
        """Declining an open deal linking a project directly warns when the
        project's accepted offers then count on their own"""
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED, closed_on=in_days(-40)
        )
        deal = factories.DealFactory.create(customer=offer.project.customer)
        deal.related_projects.add(offer.project)
        self.client.force_login(deal.owned_by)

        url = deal.urls["set_status"] + f"?status={Deal.DECLINED}"
        data = {
            "closed_on": dt.date.today().isoformat(),
            "closing_type": factories.ClosingTypeFactory.create(
                represents_a_win=False
            ).pk,
        }
        response = self.client.post(url, data)
        self.assertContains(response, 'value="offers-count-on-own"')
        self.assertContains(response, offer.code)
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.OPEN)

        response = self.client.post(
            url, data | {WarningsForm.ignore_warnings_id: "offers-count-on-own"}
        )
        self.assertRedirects(response, deal.urls["detail"])

    def test_unlink_project_from_accepted_deal(self):
        """Unlinking a project from an accepted deal warns: its accepted
        offers or invoiced maintenance count on their own again, also in past
        months; open deals unlink at once"""
        project = factories.ProjectFactory.create()
        accepted = factories.DealFactory.create(status=Deal.ACCEPTED)
        accepted.related_projects.add(project)
        self.client.force_login(project.owned_by)
        url = accepted.urls["remove_project"]
        modal = MODAL

        # The modal shows the warning
        response = self.client.get(f"{url}?modal-project={project.pk}", headers=modal)
        self.assertContains(response, "This deal has been accepted")
        response = self.client.post(url, {"modal-project": project.pk}, headers=modal)
        self.assertContains(response, "This deal has been accepted")
        self.assertTrue(accepted.related_projects.exists())

        response = self.client.post(
            url,
            {
                "modal-project": project.pk,
                WarningsForm.ignore_warnings_id: "deal-accepted",
            },
            headers=modal,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(accepted.related_projects.exists())

        open = factories.DealFactory.create(status=Deal.OPEN)
        open.related_projects.add(project)
        response = self.client.post(
            open.urls["remove_project"], {"modal-project": project.pk}
        )
        self.assertRedirects(response, open.urls["detail"])
        self.assertFalse(open.related_projects.exists())
