import datetime as dt

from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.deals.models import AttributeGroup, Deal, Value
from workbench.offers.models import Offer
from workbench.tools.validation import in_days


class DealsAPITest(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_deals(self):
        """Deals can be listed and filtered"""
        user = factories.UserFactory.create(_short_name="ab")
        deal = factories.DealFactory.create(
            title="Relaunch", owned_by=user, decision_expected_on=dt.date(2026, 12, 1)
        )
        Value.objects.create(
            deal=deal,
            type=factories.ValueTypeFactory.create(title="Design"),
            value=5000,
        )
        deal.save()
        declined = factories.DealFactory.create(status=Deal.DECLINED)
        self.client.force_login(user)

        data = self.client.get("/api/deals/").json()["items"]
        self.assertEqual([d["id"] for d in data], [deal.pk, declined.pk])
        self.assertEqual(data[0]["value"], "5000.00")
        self.assertEqual(data[0]["values"], [{"type": "Design", "value": "5000.00"}])
        self.assertEqual(data[0]["owned_by"], "ab")

        def ids(query):
            return [
                d["id"] for d in self.client.get(f"/api/deals/{query}").json()["items"]
            ]

        self.assertEqual(ids("?status=open"), [deal.pk])
        self.assertEqual(ids("?owned_by=AB"), [deal.pk])
        declined.contributions.create(user=user, weight=100)
        self.assertEqual(ids("?status=declined&contributor=AB"), [declined.pk])
        self.assertEqual(ids("?status=open&contributor=AB"), [])
        self.assertEqual(ids(f"?customer={declined.customer_id}"), [declined.pk])
        self.assertEqual(ids("?q=relaunch"), [deal.pk])
        # Open deals by their expected decision, closed deals by closing date
        declined.closed_on = dt.date(2026, 11, 15)
        declined.save()
        self.assertEqual(ids("?period=2026-11"), [declined.pk])
        self.assertEqual(ids("?since=2026-11-20"), [deal.pk])

        data = self.client.get(f"/api/deals/{deal.pk}/").json()
        self.assertEqual(data["code"], deal.code)
        self.assertEqual(data["contact"]["id"], deal.contact_id)

    def test_stats_with_value_types_of_the_same_title(self):
        """The values per month add up to their sum"""
        deal = factories.DealFactory.create()
        for value in [100, 250]:
            type = factories.ValueTypeFactory.create(title="Design")
            Value.objects.create(deal=deal, type=type, value=value)
        deal.contributions.create(user=deal.owned_by)
        deal.status = Deal.ACCEPTED
        deal.closed_on = dt.date.today()
        deal.save()
        self.client.force_login(deal.owned_by)
        data = self.client.get("/api/deals/stats/").json()["accepted"]
        [month] = data["by_month"]
        self.assertEqual(month["sum"], "350.00")
        self.assertEqual(month["values"], {"Design": "350.00"})

    def test_stats(self):
        """Accepted and declined deals of a period, and their history"""
        user = factories.UserFactory.create(_short_name="ab")
        accepted = factories.DealFactory.create(title="Relaunch", owned_by=user)
        Value.objects.create(
            deal=accepted,
            type=factories.ValueTypeFactory.create(title="Design"),
            value=5000,
        )
        accepted.contributions.create(user=user)
        accepted.status = Deal.ACCEPTED
        accepted.closed_on = dt.date.today()
        accepted.save()
        declined = factories.DealFactory.create(
            status=Deal.DECLINED,
            closed_on=dt.date.today(),
            closing_type=factories.ClosingTypeFactory.create(title="Too expensive"),
        )
        self.client.force_login(user)

        data = self.client.get("/api/deals/stats/").json()
        self.assertEqual(data["accepted"]["sum"], "5000.00")
        self.assertEqual(
            data["accepted"]["by_user"], [{"user": "ab", "count": 1, "sum": "5000.00"}]
        )
        self.assertEqual(data["accepted"]["by_value_type"][0]["type"], "Design")
        self.assertEqual(data["accepted"]["deals"][0]["id"], accepted.pk)
        self.assertEqual(data["declined"]["deals"][0]["id"], declined.pk)
        self.assertEqual(
            data["declined"]["by_closing_type"],
            {"Too expensive": {"count": 1, "sum": "0.00"}},
        )

        data = self.client.get("/api/deals/stats/", {"user": "ab"}).json()
        self.assertEqual(data["accepted"]["count"], 1)
        self.assertEqual(data["declined"]["deals"], [])
        data = self.client.get("/api/deals/stats/", {"period": "2020"}).json()
        self.assertEqual(data["accepted"]["deals"], [])

        data = self.client.get("/api/deals/history/").json()
        relaunch = [c for c in data["changes"] if c["deal"]["id"] == accepted.pk]
        self.assertTrue(relaunch)
        self.assertTrue(
            any("Relaunch" in text for c in relaunch for text in c["changes"])
        )

    def test_history_project_and_owner(self):
        """The deal history lists changes of the project and the owner, they
        change what the accepted deals report counts and for whom"""
        deal = factories.DealFactory.create()
        project = factories.ProjectFactory.create(customer=deal.customer)
        owner = factories.UserFactory.create(_full_name="Hans Muster")
        self.client.force_login(owner)
        customer = factories.OrganizationFactory.create(name="Beispiel AG")
        Deal.objects.filter(pk=deal.pk).update(
            project=project, owned_by=owner, customer=customer
        )
        data = self.client.get("/api/deals/history/").json()
        texts = [
            text
            for change in data["changes"]
            if change["deal"]["id"] == deal.pk
            for text in change["changes"]
        ]
        self.assertTrue(any(project.title in text for text in texts), texts)
        self.assertTrue(any("Hans Muster" in text for text in texts), texts)
        self.assertTrue(any("Beispiel AG" in text for text in texts), texts)

    @override_settings(FEATURES={FEATURES.DEALS: F.NEVER})
    def test_feature(self):
        """Deals require the deals feature"""
        self.client.force_login(factories.UserFactory.create())
        self.assertEqual(self.client.get("/api/deals/").status_code, 403)
        self.assertEqual(self.client.get("/api/deals/stats/").status_code, 403)
        self.assertEqual(self.client.get("/api/deals/history/").status_code, 403)
        response = self.client.post("/api/deals/", {}, content_type="application/json")
        self.assertEqual(response.status_code, 403)

    def test_delete(self):
        """Deals are deleted like in the web interface, their project stays"""
        offer = factories.OfferFactory.create(status=Offer.ACCEPTED)
        deal = factories.DealFactory.create(status=Deal.ACCEPTED, project=offer.project)
        self.client.force_login(deal.owned_by)

        # Accepted deals count in the reports, deleting them warns
        response = self.client.delete(f"/api/deals/{deal.code}/?dry_run=true")
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["detail"][0]["code"], "deal-accepted")

        ignore = "ignore_warnings=deal-accepted"
        response = self.client.delete(f"/api/deals/{deal.code}/?dry_run=true&{ignore}")
        self.assertEqual(response.json()["project"]["id"], offer.project_id)
        self.assertTrue(Deal.objects.filter(pk=deal.pk).exists())

        response = self.client.delete(f"/api/deals/{deal.pk}/?{ignore}")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Deal.objects.filter(pk=deal.pk).exists())
        self.assertTrue(Offer.objects.filter(pk=offer.pk).exists())

        response = self.client.delete(f"/api/deals/{deal.pk}/")
        self.assertEqual(response.status_code, 404)

    def test_create(self):
        """Deals are created like in the web interface"""
        user = factories.UserFactory.create(_short_name="ab")
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        factories.ValueTypeFactory.create(title="Design")
        group = factories.AttributeGroupFactory.create(title="Source")
        group.attributes.create(title="Referral")
        self.client.force_login(user)

        deal = {
            "title": "Relaunch",
            "contact": person.pk,
            "probability": "normal",
            "values": {"design": 5000},
            "attributes": {"Source": "referral"},
        }
        response = self.client.post(
            "/api/deals/?dry_run=true", deal, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], None)
        self.assertEqual(response.json()["value"], "5000.00")
        self.assertFalse(Deal.objects.exists())

        response = self.client.post(
            "/api/deals/", deal, content_type="application/json"
        )
        created = Deal.objects.get()
        self.assertEqual(response.json()["code"], created.code)
        self.assertEqual(created.customer, person.organization)
        self.assertEqual(created.owned_by, user)
        self.assertEqual(created.value, 5000)
        self.assertEqual([a.title for a in created.attributes.all()], ["Referral"])
        self.assertEqual(list(created.contributors.all()), [user])
        # Output like the input, so that other deals can copy them
        self.assertEqual(response.json()["attributes"], {"Source": "Referral"})

        # Deals created for others: the owner contributes
        other = factories.UserFactory.create(_short_name="cd")
        response = self.client.post(
            "/api/deals/", deal | {"owned_by": "cd"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        created = Deal.objects.get(pk=response.json()["id"])
        self.assertEqual(list(created.contributors.all()), [other])

    def test_project(self):
        """Deals get their project by ID or code, also changed and removed;
        unknown projects are refused, the form's warnings apply"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        deal = {
            "title": "Relaunch",
            "customer": project.customer_id,
            "contact": project.contact_id,
            "project": project.code,
            "probability": "normal",
        }
        response = self.client.post(
            "/api/deals/",
            deal | {"project": "2099-9999"},
            content_type="application/json",
        )
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "project"]
        )

        response = self.client.post(
            "/api/deals/", deal, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["project"]["id"], project.pk)
        created = Deal.objects.get()
        self.assertEqual(created.project, project)

        other = factories.ProjectFactory.create()
        url = f"/api/deals/{created.pk}/"
        response = self.client.patch(
            url, {"project": other.pk}, content_type="application/json"
        )
        self.assertEqual(response.json()["detail"][0]["code"], "other-customer")
        response = self.client.patch(
            f"{url}?ignore_warnings=other-customer",
            {"project": other.pk},
            content_type="application/json",
        )
        self.assertEqual(response.json()["project"]["id"], other.pk)
        response = self.client.patch(
            url, {"project": None}, content_type="application/json"
        )
        self.assertIsNone(response.json()["project"])

        # Changing the customer of a deal keeping its project warns too
        Deal.objects.filter(pk=created.pk).update(project=project)
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        response = self.client.patch(
            url,
            {"customer": person.organization.pk, "contact": person.pk},
            content_type="application/json",
        )
        self.assertEqual(response.json()["detail"][0]["code"], "other-customer")

    def test_create_unarchives_contact(self):
        """Archived customers and contacts are unarchived when they're used
        again"""
        organization = factories.OrganizationFactory.create(is_archived=True)
        person = factories.PersonFactory.create(
            organization=organization, is_archived=True
        )
        factories.ValueTypeFactory.create(title="Design")
        self.client.force_login(factories.UserFactory.create())

        deal = {
            "title": "Relaunch",
            "contact": person.pk,
            "probability": "normal",
            "values": {"design": 1},
        }
        response = self.client.post(
            "/api/deals/?dry_run=true", deal, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        organization.refresh_from_db()
        self.assertTrue(organization.is_archived)

        response = self.client.post(
            "/api/deals/", deal, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        organization.refresh_from_db()
        person.refresh_from_db()
        self.assertFalse(organization.is_archived)
        self.assertFalse(person.is_archived)

    def test_create_errors(self):
        """Unknown value types and missing attributes list the choices"""
        group = factories.AttributeGroupFactory.create(title="Source")
        group.attributes.create(title="Referral")
        customer = factories.OrganizationFactory.create()
        self.client.force_login(factories.UserFactory.create())

        response = self.client.post(
            "/api/deals/",
            {
                "title": "Relaunch",
                "customer": customer.pk,
                "probability": "high",
                "values": {"Nope": 100},
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [(e["loc"][2:], e["msg"]) for e in response.json()["detail"]],
            [
                (["values", "Nope"], "Unknown value type. Choices: "),
                (
                    ["attributes", "Source"],
                    "This field is required. Choices: 'Referral'",
                ),
            ],
        )

        # Errors of the form
        response = self.client.post(
            "/api/deals/",
            {
                "title": "Relaunch",
                "customer": customer.pk,
                "probability": "high",
                "attributes": {"Source": "Referral"},
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"][2:], ["decision_expected_on"]
        )
        self.assertFalse(Deal.objects.exists())

    def test_update_ignore_warnings(self):
        """Warnings of the web interface are errors unless ignored"""
        deal = factories.DealFactory.create(contact=None, probability=Deal.NORMAL)
        deal.contributions.create(user=deal.owned_by, weight=100)
        self.client.force_login(deal.owned_by)
        url = f"/api/deals/{deal.pk}/"

        response = self.client.patch(
            url, {"probability": "low"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["msg"], "No contact selected.")

        response = self.client.patch(
            f"{url}?ignore_warnings=no-contact",
            {"probability": "low"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        deal.refresh_from_db()
        self.assertEqual(deal.probability, Deal.LOW)

    def test_update_with_default_probability(self):
        """Deals with the default probability can be updated without
        choosing one"""
        deal = factories.DealFactory.create()
        self.client.force_login(deal.owned_by)
        response = self.client.patch(
            f"/api/deals/{deal.pk}/",
            {"title": "Renamed"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["probability"], "normal")

    def test_update_archived_value_types_and_attributes(self):
        """Values of archived value types and attributes of archived groups
        which the deal has can be changed and removed, like in the web form"""
        deal = factories.DealFactory.create()
        old = factories.ValueTypeFactory.create(title="Old", is_archived=True)
        deal.values.create(type=old, value=500)
        group = AttributeGroup.objects.create(title="Gone", is_archived=True)
        fax = group.attributes.create(title="Fax", is_archived=True)
        phone = group.attributes.create(title="Phone")
        deal.attributes.add(fax)
        self.client.force_login(deal.owned_by)

        response = self.client.patch(
            f"/api/deals/{deal.pk}/",
            {"values": {"old": 800}, "attributes": {"gone": "fax"}},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(deal.values.get().value, 800)

        response = self.client.patch(
            f"/api/deals/{deal.pk}/",
            {"values": {"old": None}, "attributes": {"gone": "phone"}},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(deal.values.exists())
        self.assertEqual(list(deal.attributes.all()), [phone])

        # Other deals don't get them
        other = factories.DealFactory.create(owned_by=deal.owned_by)
        response = self.client.patch(
            f"/api/deals/{other.pk}/",
            {"values": {"old": 100}},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)

    def test_value_types_and_attributes(self):
        """Value types and attribute groups are listed with the titles the
        other endpoints take, archived ones are left out"""
        design = factories.ValueTypeFactory.create(title="Design", position=1)
        factories.ValueTypeFactory.create(title="Old", is_archived=True)
        group = AttributeGroup.objects.create(title="Source", is_required=True)
        referral = group.attributes.create(title="Referral")
        group.attributes.create(title="Fax", is_archived=True)
        AttributeGroup.objects.create(title="Gone", is_archived=True)
        self.client.force_login(factories.UserFactory.create())

        self.assertEqual(
            self.client.get("/api/deals/value-types/").json(),
            [{"id": design.pk, "title": "Design"}],
        )
        won = factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        self.assertEqual(
            self.client.get("/api/deals/closing-types/").json(),
            [{"id": won.pk, "title": "Won", "represents_a_win": True}],
        )
        self.assertEqual(
            self.client.get("/api/deals/attributes/").json(),
            [
                {
                    "id": group.pk,
                    "title": "Source",
                    "is_required": True,
                    "attributes": [{"id": referral.pk, "title": "Referral"}],
                }
            ],
        )

    def test_update_contributions(self):
        """Contributions are changed by the short names of the users, a
        new owner takes over the contribution of the old owner unless
        contributions are given too"""
        owner = factories.UserFactory.create(_short_name="ab")
        other = factories.UserFactory.create(_short_name="cd")
        deal = factories.DealFactory.create(owned_by=owner)
        deal.contributions.create(user=owner, weight=100)
        self.client.force_login(owner)
        url = f"/api/deals/{deal.pk}/"

        def patch(data):
            return self.client.patch(url, data, content_type="application/json")

        response = patch({"owned_by": "cd"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["contributions"], [{"user": "cd", "weight": 100}]
        )
        response = patch({"owned_by": "ab", "contributions": {"ab": 50}})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["contributions"],
            [{"user": "ab", "weight": 50}, {"user": "cd", "weight": 100}],
        )
        response = patch({"owned_by": "cd"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["contributions"], [{"user": "cd", "weight": 100}]
        )

        response = patch({"contributions": {"AB": 0, "cd": 50}})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["contributions"], [{"user": "cd", "weight": 50}]
        )

        # The owner has to contribute, unknown users are errors
        response = patch({"contributions": {"cd": 0}})
        self.assertEqual(response.status_code, 422)
        response = patch({"contributions": {"xy": 50}})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "contributions", "xy"]
        )
        response = patch({"contributions": {"ab": 30}})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            dict(deal.contributions.values_list("user", "weight")), {other.pk: 50}
        )

    def test_update(self):
        """Deals are changed field by field like in the web interface"""
        user = factories.UserFactory.create(_short_name="ab")
        design = factories.ValueTypeFactory.create(title="Design")
        hosting = factories.ValueTypeFactory.create(title="Hosting")
        deal = factories.DealFactory.create(
            owned_by=user, title="Relaunch", probability=Deal.NORMAL
        )
        Value.objects.create(deal=deal, type=design, value=5000)
        Value.objects.create(deal=deal, type=hosting, value=1000)
        deal.contributions.create(user=user, weight=100)
        deal.save()
        self.client.force_login(user)
        url = f"/api/deals/{deal.pk}/"

        def patch(data, query=""):
            return self.client.patch(
                f"{url}{query}", data, content_type="application/json"
            )

        response = patch({"title": "Website"}, "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["title"], "Website")
        deal.refresh_from_db()
        self.assertEqual(deal.title, "Relaunch")

        response = patch({"values": {"design": 6000, "Hosting": None}})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["values"], [{"type": "Design", "value": "6000.00"}]
        )
        deal.refresh_from_db()
        self.assertEqual((deal.title, deal.value), ("Relaunch", 6000))
        # Contributions stay as they were
        self.assertEqual(list(deal.contributors.all()), [user])

        # A new owner takes over the contribution
        factories.UserFactory.create(_short_name="cd")
        response = patch({"owned_by": "cd"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(sorted(u._short_name for u in deal.contributors.all()), ["cd"])
        response = patch({"owned_by": "ab"})
        self.assertEqual(response.status_code, 200, response.content)

        # Text is emptied with "", null isn't empty text
        response = patch({"description": None})
        self.assertEqual(response.json()["detail"][0]["code"], "null")

        response = patch({"probability": "high", "decision_expected_on": None})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "decision_expected_on"]],
        )
        # null empties fields, the form decides
        response = patch({"owned_by": None, "probability": None})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "probability"], ["body", "data", "owned_by"]],
        )
        response = patch({"owned_by": "nobody", "values": {"Nope": 1}})
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "owned_by"], ["body", "data", "values", "Nope"]],
        )

    def test_nothing_is_dropped(self):
        """Input which can't be used is refused, not dropped: the contact 0,
        titles and short names given twice, closing fields when reopening"""
        user = factories.UserFactory.create(_short_name="ab")
        factories.ValueTypeFactory.create(title="Design")
        organization = factories.OrganizationFactory.create()
        deal = factories.DealFactory.create(owned_by=user, status=Deal.DECLINED)
        self.client.force_login(user)

        def errors(method, url, data):
            response = getattr(self.client, method)(
                f"/api/deals/{url}", data, content_type="application/json"
            )
            self.assertEqual(response.status_code, 422, response.content)
            return [
                (".".join(map(str, error["loc"][2:])), error["msg"])
                for error in response.json()["detail"]
            ]

        new = {
            "title": "Relaunch",
            "customer": organization.pk,
            "probability": "normal",
        }
        self.assertIn(
            "contact",
            dict(errors("post", "?ignore_warnings=no-contact", new | {"contact": 0})),
        )
        self.assertIn(
            ("values.design", "Listed twice."),
            errors("post", "", new | {"values": {"Design": "1", "design": "2"}}),
        )
        self.assertEqual(
            errors("patch", f"{deal.pk}/", {"contributions": {"ab": 100, "AB": 50}}),
            [("contributions.AB", "Listed twice.")],
        )
        self.assertEqual(
            errors(
                "post",
                f"{deal.pk}/status/",
                {
                    "status": "open",
                    "closing_type": "nonsense",
                    "closing_notice": "Lost",
                    "closed_on": "2026-12-01",
                },
            ),
            [
                (field, "Only when closing the deal.")
                for field in ["closing_type", "closing_notice", "closed_on"]
            ],
        )

    def test_reopen_deal_of_closed_project(self):
        """Reopening a deal of a closed project warns, like linking an open
        deal to one"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(closed_on=dt.date.today())
        factories.ClosingTypeFactory.create(title="Too expensive")
        deal = factories.DealFactory.create(
            owned_by=user,
            probability=Deal.NORMAL,
            project=project,
            status=Deal.DECLINED,
            closed_on=dt.date.today(),
        )
        self.client.force_login(user)
        url = f"/api/deals/{deal.pk}/status/"
        response = self.client.post(
            url, {"status": "open"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["project-closed"]
        )
        response = self.client.post(
            f"{url}?ignore_warnings=project-closed",
            {"status": "open"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_status(self):
        """Deals are closed and reopened, their offers keep their status"""
        user = factories.UserFactory.create()
        offer = factories.OfferFactory.create(
            title="Relaunch",
            postal_address="Customer\nStreet\nCity",
            status=Offer.OFFERED,
            offered_on=dt.date.today(),
            valid_until=in_days(30),
        )
        deal = factories.DealFactory.create(
            owned_by=user, probability=Deal.NORMAL, project=offer.project
        )
        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        factories.ClosingTypeFactory.create(title="Too expensive")
        self.client.force_login(user)
        url = f"/api/deals/{deal.pk}/status/"

        def post(data, query=""):
            return self.client.post(
                f"{url}{query}", data, content_type="application/json"
            )

        response = post({"status": "accepted", "closing_type": "Too expensive"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("'Won'", response.content.decode())

        response = post({"status": "accepted", "closing_type": "won"}, "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["status"], "accepted")
        deal.refresh_from_db()
        offer.refresh_from_db()
        self.assertEqual((deal.status, offer.status), (Deal.OPEN, Offer.OFFERED))

        response = post({"status": "accepted", "closing_type": "won"})
        self.assertEqual(response.status_code, 200, response.content)
        deal.refresh_from_db()
        offer.refresh_from_db()
        self.assertEqual((deal.status, offer.status), (Deal.ACCEPTED, Offer.OFFERED))
        self.assertEqual(deal.closed_on, dt.date.today())

        # Offers aren't settled with the deal anymore
        response = post({"status": "open", "offers": [offer.pk]})
        self.assertEqual(response.status_code, 422)

        response = post({"status": "open"})
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["deal-accepted"]
        )
        response = post({"status": "open"}, "?ignore_warnings=deal-accepted")
        self.assertEqual(response.status_code, 200, response.content)
        deal.refresh_from_db()
        self.assertEqual((deal.status, deal.closed_on), (Deal.OPEN, None))

        response = post({
            "status": "declined",
            "closing_type": "Too expensive",
            "closing_notice": "Cheaper offer",
        })
        self.assertEqual(response.status_code, 200, response.content)
        deal.refresh_from_db()
        offer.refresh_from_db()
        self.assertEqual((deal.status, offer.status), (Deal.DECLINED, Offer.OFFERED))
        self.assertEqual(deal.closing_notice, "Cheaper offer")

        # Closing again keeps the notice unless another one is given
        factories.ClosingTypeFactory.create(title="Timing")
        response = post({"status": "declined", "closing_type": "Timing"})
        self.assertEqual(response.status_code, 200, response.content)
        deal.refresh_from_db()
        self.assertEqual(
            (deal.closing_type.title, deal.closing_notice), ("Timing", "Cheaper offer")
        )
        response = post({
            "status": "declined",
            "closing_type": "Timing",
            "closing_notice": "",
        })
        deal.refresh_from_db()
        self.assertEqual(deal.closing_notice, "")
