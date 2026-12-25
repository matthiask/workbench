import datetime as dt
from decimal import Decimal

from django.db import connection
from django.db.models import ProtectedError
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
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
from workbench.projects.models import Project
from workbench.reporting.squeeze import gross_margin_components
from workbench.templatetags.workbench import deal_group
from workbench.tools.formats import local_date_format
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, loaded_form_data
from workbench.tools.validation import in_days


class DealsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_new_deals_are_found_by_code(self):
        """The code is in the search text right after creating"""
        deal = factories.DealFactory.create()
        self.assertEqual(Deal.objects.search(deal.code).get(), deal)
        self.assertEqual(deal._fts, deal.fts_text())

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

    def test_accepted_deals_of_users(self):
        """The users filter counts the users' contributions, also to deals of
        others, not the deals they own"""
        a, b = factories.UserFactory.create(), factories.UserFactory.create()
        type = factories.ValueTypeFactory.create()
        for owner, value, weights in [(a, 1000, {a: 50, b: 50}), (b, 1000, {a: 100})]:
            deal = factories.DealFactory.create(owned_by=owner)
            deal.values.create(type=type, value=value)
            for user, weight in weights.items():
                deal.contributions.create(user=user, weight=weight)
            deal.status = Deal.ACCEPTED
            deal.closed_on = dt.date.today()
            deal.save()

        stats = accepted_deals([dt.date.today(), dt.date.today()], users=[a])
        self.assertEqual(
            [(row["user"], row["sum"]) for row in stats["by_user"]],
            [(a, Decimal(1500))],
        )
        self.assertEqual(stats["sum"], Decimal(1500))
        self.assertEqual(stats["by_valuetype"][0]["sum"], Decimal(1500))
        self.assertEqual(stats["count"], 2)

    def test_project_counted_on_own(self):
        """Linking a project whose accepted offers or invoiced maintenance
        count on their own in the accepted deals report warns: they count
        with the deal instead and leave their months"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
        offer.status = Offer.ACCEPTED
        offer.closed_on = dt.date.today() - dt.timedelta(days=60)
        offer.save()
        maintenance = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.InvoiceFactory.create(
            project=maintenance,
            customer=maintenance.customer,
            contact=maintenance.contact,
            status=Invoice.SENT,
            subtotal=500,
        )
        plain = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        data = {
            "title": "Follow-up",
            "probability": Deal.NORMAL,
            "owned_by": project.owned_by_id,
            f"user_{project.owned_by_id}_contribution": 100,
        }

        def post(project, **extra):
            return self.client.post(
                "/deals/create/",
                data
                | {
                    "customer": project.customer_id,
                    "contact": project.contact_id,
                    "project": project.pk,
                }
                | extra,
            )

        for counted in [project, maintenance]:
            with self.subTest(project=counted):
                response = post(counted)
                self.assertContains(response, 'value="counted-on-own"')
        self.assertEqual(post(plain).status_code, 302)

        response = post(project, **{WarningsForm.ignore_warnings_id: "counted-on-own"})
        self.assertEqual(response.status_code, 302)
        # Waiting for the open deal, the offers count on their own no more
        self.assertEqual(post(project).status_code, 302)

    def test_status_counted_on_own(self):
        """Reopening or accepting a declined deal of a project whose accepted
        offers count on their own warns like linking it, and so do declining
        an open deal (also by closing the project), moving it off a project
        whose offers then count on their own and deleting it"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
        offer.status = Offer.ACCEPTED
        offer.closed_on = in_days(-60)
        offer.save()
        deal = factories.DealFactory.create(
            project=project,
            customer=project.customer,
            status=Deal.DECLINED,
            closed_on=in_days(-70),
            closing_type=factories.ClosingTypeFactory.create(represents_a_win=False),
        )
        won = factories.ClosingTypeFactory.create(represents_a_win=True)
        self.client.force_login(deal.owned_by)

        for status, data in [
            (Deal.OPEN, {}),
            (
                Deal.ACCEPTED,
                {"closed_on": dt.date.today().isoformat(), "closing_type": won.pk},
            ),
        ]:
            with self.subTest(status=status):
                url = deal.urls["set_status"] + f"?status={status}"
                response = self.client.post(url, data)
                self.assertContains(response, 'value="counted-on-own"')
        response = self.client.post(
            deal.urls["set_status"] + f"?status={Deal.OPEN}",
            {WarningsForm.ignore_warnings_id: "counted-on-own"},
        )
        self.assertRedirects(response, deal.urls["detail"])

        # Declined, the offers waiting for the open deal count on their own,
        # also when closing the project declines it
        lost = factories.ClosingTypeFactory.create(represents_a_win=False)
        response = self.client.post(
            deal.urls["set_status"] + f"?status={Deal.DECLINED}",
            {"closed_on": dt.date.today().isoformat(), "closing_type": lost.pk},
        )
        self.assertContains(response, 'value="counted-on-own"')
        response = self.client.post(
            project.urls["update"],
            loaded_form_data(
                self.client.get(project.urls["update"]),
                closed_on=dt.date.today().isoformat(),
            ),
        )
        self.assertIn("counted-on-own", response.context["form"].warnings)

        # Moved off the project, the offers count on their own again
        deal.refresh_from_db()
        response = self.client.post(
            deal.urls["update"],
            loaded_form_data(
                self.client.get(deal.urls["update"]),
                project=factories.ProjectFactory.create(customer=project.customer).pk,
            ),
        )
        self.assertContains(response, 'value="counted-on-own"')

        # Deleted, likewise
        response = self.client.post(deal.urls["delete"], headers=MODAL)
        self.assertContains(response, 'value="counted-on-own"')
        self.assertTrue(Deal.objects.filter(pk=deal.pk).exists())
        response = self.client.delete(f"/api/deals/{deal.pk}/")
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["counted-on-own"]
        )

    def test_moving_accepted_deal_counted_on_own(self):
        """Moving an accepted deal to another project warns when the old
        project's accepted offers then count on their own"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
        offer.status = Offer.ACCEPTED
        offer.closed_on = in_days(-60)
        offer.save()
        deal = factories.DealFactory.create(
            project=project,
            customer=project.customer,
            status=Deal.ACCEPTED,
            closed_on=in_days(-70),
            value=1000,
            closing_type=factories.ClosingTypeFactory.create(represents_a_win=True),
        )
        self.client.force_login(deal.owned_by)
        other = factories.ProjectFactory.create(customer=project.customer)
        response = self.client.post(
            deal.urls["update"],
            loaded_form_data(self.client.get(deal.urls["update"]), project=other.pk),
        )
        self.assertIn("counted-on-own", response.context["form"].warnings)
        self.assertIn(project.code, response.context["form"].warnings["counted-on-own"])

        # Declined, likewise
        response = self.client.post(
            deal.urls["set_status"] + f"?status={Deal.DECLINED}",
            {
                "closed_on": dt.date.today().isoformat(),
                "closing_type": factories.ClosingTypeFactory.create(
                    represents_a_win=False
                ).pk,
            },
        )
        self.assertEqual(
            set(response.context["form"].warnings), {"deal-accepted", "counted-on-own"}
        )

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

        # The deal page compares the project's accepted offers with its deals
        deal.values.create(type=factories.ValueTypeFactory.create(), value=300)
        deal.save()
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
        offer.status = Offer.ACCEPTED
        offer.closed_on = dt.date.today()
        offer.save()
        comparison = deal.project_comparison()
        self.assertEqual(
            (comparison["offers"], comparison["offered"], comparison["deals"]),
            ([offer], Decimal(1000), Decimal(300)),
        )
        self.assertEqual(comparison["beyond"], Decimal(700))
        response = self.client.get(deal.get_absolute_url())
        self.assertContains(response, "Offers beyond the deals")
        self.assertContains(response, offer.code)

        Deal.objects.update(status=Deal.ACCEPTED, closed_on=dt.date.today())
        response = self.client.post(
            deal.urls["update"],
            data | {"project": "", WarningsForm.ignore_warnings_id: ""},
        )
        # The offers beyond the deal count on their own without it
        self.assertEqual(
            set(response.context["form"].warnings), {"deal-accepted", "counted-on-own"}
        )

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
        """Accepting a reopened deal again shows when it was accepted last"""
        offer = factories.OfferFactory.create(status=Offer.IN_PREPARATION)
        deal = factories.DealFactory.create(project=offer.project)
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
        """Accepted offers without deal are added to the accepted deals,
        those of the deal's project are covered by the deal"""
        deal = factories.DealFactory.create(
            status=Deal.ACCEPTED,
            closed_on=dt.date.today(),
            project=factories.ProjectFactory.create(),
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
        accepted_offer(project=deal.project)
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
        """Deals belong to one project: its accepted offers count where they
        exceed its accepted deals, in the month of the offer which goes over;
        projects with open deals wait"""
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

    def test_offers_beyond_deals_of_zero(self):
        """Accepted deals of zero (e.g. split by the migration) make the
        project's offers count beyond deals, not without deal"""
        project = factories.ProjectFactory.create()
        factories.DealFactory.create(
            project=project, status=Deal.ACCEPTED, closed_on=dt.date(2026, 1, 1)
        )
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=offer, cost=100)
        offer.status = Offer.ACCEPTED
        offer.closed_on = dt.date(2026, 2, 2)
        offer.save()

        stats = accepted_deals([dt.date(2026, 1, 1), dt.date(2026, 12, 31)])
        self.assertEqual(
            [(o, o.won, o.beyond_deals) for o in stats["offers"]],
            [(offer, Decimal(100), True)],
        )

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get(
            "/report/accepted-deals/deals/?date_from=2026-01-01"
            f"&date_until=2026-12-31&user={offer.owned_by.id}"
        )
        self.assertContains(response, "Offer beyond deals")

    def test_offers_with_negative_gross_margin(self):
        """Offers with a negative gross margin count nothing, they don't
        make later offers count twice"""
        project = factories.ProjectFactory.create()
        deal = factories.DealFactory.create(
            project=project, status=Deal.ACCEPTED, closed_on=dt.date(2026, 1, 1)
        )
        deal.values.create(type=factories.ValueTypeFactory.create(), value=1000)
        deal.save()
        for cost, day in [(800, 2), (800, 3), (-500, 4), (500, 5)]:
            offer = factories.OfferFactory.create(project=project)
            factories.ServiceFactory.create(project=project, offer=offer, cost=cost)
            offer.status = Offer.ACCEPTED
            offer.closed_on = dt.date(2026, 2, day)
            offer.save()

        stats = accepted_deals([dt.date(2026, 2, 1), dt.date(2026, 2, 28)])
        # 1600 - 500 + 500 offered, 1000 of it covered by the deal
        self.assertEqual(stats["offers_sum"], Decimal(600))

    def test_deal_page_follows_the_report(self):
        """The deal page counts the offers beyond the deals like the report:
        offers with a negative gross margin count nothing"""
        project = factories.ProjectFactory.create()
        deal = factories.DealFactory.create(
            project=project, status=Deal.ACCEPTED, closed_on=dt.date(2026, 1, 1)
        )
        deal.values.create(type=factories.ValueTypeFactory.create(), value=10)
        deal.save()
        for cost, day in [(100, 2), (-50, 3)]:
            offer = factories.OfferFactory.create(project=project)
            factories.ServiceFactory.create(project=project, offer=offer, cost=cost)
            offer.status = Offer.ACCEPTED
            offer.closed_on = dt.date(2026, 2, day)
            offer.save()

        stats = accepted_deals([dt.date(2026, 1, 1), dt.date(2026, 12, 31)])
        comparison = deal.project_comparison()
        self.assertEqual(stats["offers_sum"], Decimal(90))
        self.assertEqual(
            (comparison["offered"], comparison["deals"], comparison["beyond"]),
            (Decimal(50), Decimal(10), Decimal(90)),
        )

    def test_accepted_offers_of_open_and_declined_deals(self):
        """Offers of a project with an open deal wait for it, declined deals
        don't cover anything"""
        offer = factories.OfferFactory.create()
        factories.ServiceFactory.create(project=offer.project, offer=offer, cost=100)
        offer.status = Offer.ACCEPTED
        offer.closed_on = dt.date.today()
        offer.save()
        deal = factories.DealFactory.create(project=offer.project)
        today = [dt.date.today(), dt.date.today()]

        self.assertEqual(list(accepted_deals(today)["offers"]), [])
        deal.status = Deal.DECLINED
        deal.closing_type = factories.ClosingTypeFactory.create()
        deal.closed_on = dt.date.today()
        deal.save()
        self.assertEqual(list(accepted_deals(today)["offers"]), [offer])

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
        # Not counted: order projects, maintenance with an accepted offer or
        # with a deal
        invoiced(factories.ProjectFactory.create(type=Project.ORDER), 1000)
        offered = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.OfferFactory.create(
            project=offered, status=Offer.ACCEPTED, closed_on=in_days(-400)
        )
        invoiced(offered, 1000)
        linked = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.DealFactory.create(customer=linked.customer, project=linked)
        invoiced(linked, 1000)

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

    def test_maintenance_without_deal_credited_in_full(self):
        """A maintenance project whose invoice is credited in full is listed
        with 0 and counted once, for its owner and in the total alike"""
        project = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        for type, subtotal in [(Invoice.FIXED, 1000), (Invoice.CREDIT, -1000)]:
            factories.InvoiceFactory.create(
                project=project,
                customer=project.customer,
                status=Invoice.SENT,
                type=type,
                subtotal=subtotal,
                liable_to_vat=False,
            )

        stats = accepted_deals([dt.date.today(), dt.date.today()])
        self.assertEqual(
            [(row["project"], row["sum"]) for row in stats["maintenance"]],
            [(project, 0)],
        )
        self.assertEqual((stats["count"], stats["sum"]), (1, 0))
        self.assertEqual(
            [(row["user"], row["count"], row["sum"]) for row in stats["by_user"]],
            [(project.owned_by, 1, 0)],
        )

    def test_maintenance_with_declined_deals(self):
        """Declined deals don't cover maintenance, like accepted offers whose
        deals have all been declined"""
        project = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        factories.DealFactory.create(
            customer=project.customer, status=Deal.DECLINED, project=project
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
        factories.DealFactory.create(customer=project.customer, project=project)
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

    def test_maintenance_queries(self):
        """Long periods (or mistyped years) don't take queries per month, and
        the months agree with the invoiced gross margin of the project"""
        project = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        service = factories.ServiceFactory.create(project=project)
        for days, type, subtotal, third_party_costs in [
            (0, Invoice.DOWN_PAYMENT, 500, 200),
            (40, Invoice.FIXED, 100, 300),
            (100, Invoice.FIXED, 1000, 0),
            (430, Invoice.FIXED, 50, 100),
        ]:
            factories.InvoiceFactory.create(
                project=project,
                type=type,
                subtotal=subtotal,
                third_party_costs=third_party_costs,
                status=Invoice.SENT,
                invoiced_on=dt.date(2024, 1, 20) + dt.timedelta(days=days),
                due_on=dt.date(2026, 1, 1),
            )
        for day, cost in [(dt.date(2024, 1, 5), 50), (dt.date(2024, 9, 1), 700)]:
            factories.LoggedCostFactory.create(
                service=service, rendered_on=day, cost=cost, third_party_costs=cost
            )

        for date_range in [
            [dt.date(2024, 1, 1), dt.date(2025, 12, 31)],
            [dt.date(2024, 3, 1), dt.date(2024, 9, 15)],
        ]:
            before, after = (
                gross_margin_components([project.pk], invoiced_until=day)[project.pk][
                    "invoiced"
                ]
                for day in [date_range[0] - dt.timedelta(days=1), date_range[1]]
            )
            stats = accepted_deals(date_range)
            with self.subTest(date_range=date_range):
                self.assertTrue(after - before)
                self.assertEqual(stats["maintenance_sum"], after - before)
                self.assertEqual(
                    sum(m["maintenance"] for m in stats["by_month_and_valuetype"]),
                    after - before,
                )

        def queries(until):
            with CaptureQueriesContext(connection) as context:
                accepted_deals([dt.date(2024, 1, 1), dt.date(until, 12, 31)])
            return len(context)

        self.assertEqual(queries(2100), queries(2025))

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
