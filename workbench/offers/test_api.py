import datetime as dt
from decimal import Decimal
from unittest.mock import ANY, patch

from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer, OfferHeading, item_keys
from workbench.projects.models import Project, Service
from workbench.tools.validation import in_days, monday


class OffersAPITest(TestCase):
    def tearDown(self):
        deactivate_all()

    def offer(self, **kwargs):
        return {
            "title": "Relaunch",
            "description": "Everything new",
            "services": [
                {
                    "title": "Concept",
                    "service_type": "consulting",
                    "hours": 10,
                },
                {
                    "title": "Hosting",
                    "cost": 500,
                    "third_party_costs": 300,
                },
                {
                    "title": "Extra",
                    "service_type": "production",
                    "hours": 4,
                    "hourly_rate": 100,
                    "is_optional": True,
                },
            ],
        } | kwargs

    def test_context(self):
        """The context contains the project, offers and service types"""
        factories.service_types()
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=offer, title="Design")

        url = f"/api/projects/{project.pk}/offers/context/"
        self.assertEqual(self.client.get(url).status_code, 401)

        self.client.force_login(project.owned_by)
        data = self.client.get(url).json()
        self.assertEqual(data["project"]["code"], project.code)
        self.assertEqual(data["offers"][0]["code"], offer.code)
        self.assertEqual(data["offers"][0]["project"]["id"], offer.project_id)
        self.assertEqual(data["offers"][0]["owned_by"], offer.owned_by.get_short_name())
        self.assertEqual(data["offers"][0]["services"][0]["title"], "Design")
        self.assertEqual(
            data["service_types"][0],
            {"id": ANY, "title": "consulting", "hourly_rate": "250.00"},
        )
        self.assertNotIn("@", str(data))

        service = data["import_schema"]["$defs"]["ServiceIn"]["properties"]
        self.assertEqual(
            service["service_type"]["anyOf"][0]["enum"],
            ["consulting", "production", "administration"],
        )

    def test_project_and_offers(self):
        """Projects and their offers can be shown"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=offer, title="Design")
        self.client.force_login(project.owned_by)

        data = self.client.get(f"/api/projects/{project.pk}/").json()
        self.assertEqual(data["code"], project.code)
        self.assertEqual(data["url"], f"http://testserver{project.get_absolute_url()}")

        data = self.client.get(f"/api/offers/?project={project.pk}").json()["items"]
        self.assertEqual([o["code"] for o in data], [offer.code])
        self.assertEqual(data[0]["services"][0]["title"], "Design")
        self.assertEqual(data[0]["url"], f"http://testserver{offer.get_absolute_url()}")

        self.assertEqual(self.client.get("/api/projects/0/").status_code, 404)

    def test_create(self):
        """Creating adds an offer in preparation with its services"""
        factories.service_types()
        project = factories.ProjectFactory.create()
        factories.PostalAddressFactory.create(person=project.contact)
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/offers/"

        response = self.client.post(
            f"{url}?dry_run=true", self.offer(), content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIsNone(data["id"])
        self.assertEqual(data["subtotal"], "3000.00")
        self.assertFalse(Offer.objects.exists())
        self.assertFalse(Service.objects.exists())

        data = self.client.post(
            url, self.offer(), content_type="application/json"
        ).json()
        offer = Offer.objects.get()
        self.assertEqual(data["id"], offer.pk)
        self.assertEqual(data["code"], offer.code)
        self.assertEqual(offer.status, Offer.IN_PREPARATION)
        self.assertEqual(offer.owned_by, project.owned_by)
        self.assertEqual(offer.subtotal, Decimal("3000.00"))
        self.assertNotEqual(offer.postal_address, "")
        # What can be changed is output too, to check it before changing it
        self.assertEqual(
            (
                data["postal_address"],
                data["is_budget_retainer"],
                data["show_service_details"],
            ),
            (offer.postal_address, False, offer.show_service_details),
        )
        self.assertEqual(
            [
                (s.title, s.effort_type, s.effort_rate, s.service_cost)
                for s in offer.services.all()
            ],
            [
                ("Concept", "consulting", Decimal("250.00"), Decimal("2500.00")),
                ("Hosting", "", None, Decimal("500.00")),
                ("Extra", "production", Decimal("100.00"), Decimal("400.00")),
            ],
        )

    def test_create_with_budget_retainer(self):
        """New offers on projects with a budget retainer warn like the offer
        form"""
        factories.service_types()
        retainer = factories.OfferFactory.create(is_budget_retainer=True)
        project = retainer.project
        factories.PostalAddressFactory.create(person=project.contact)
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/offers/"

        response = self.client.post(url, self.offer(), content_type="application/json")
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [error.get("code") for error in response.json()["detail"]],
            ["budget-retainer"],
        )

        response = self.client.post(
            f"{url}?ignore_warnings=budget-retainer",
            self.offer(),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_create_errors(self):
        """Nothing is saved when anything is invalid"""
        factories.service_types()
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            f"/api/projects/{project.pk}/offers/",
            self.offer(
                services=[
                    {"title": "Unknown", "service_type": "magic", "hours": 1},
                    {"title": "No type", "hours": 1},
                    {"title": "Nothing"},
                    {"title": "No rate", "effort_type": "Design", "hours": 1},
                ]
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error["loc"] for error in response.json()["detail"]],
            [
                ["body", "data", "postal_address"],
                ["body", "data", "services", 0, "service_type"],
                ["body", "data", "services", 1, "hours"],
                ["body", "data", "services", 3, "hourly_rate"],
            ],
        )
        self.assertFalse(Offer.objects.exists())

    def test_create_refuses_more_decimal_places(self):
        """Hours and amounts with more decimal places are refused like the
        services' route does, not rounded"""
        factories.service_types()
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            f"/api/projects/{project.pk}/offers/",
            self.offer(
                postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
                services=[
                    {
                        "title": "Concept",
                        "service_type": "consulting",
                        "hours": "2.25",
                        "cost": "10.005",
                        "hourly_rate": "150.001",
                    }
                ],
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [
                (error["loc"][-1], "decimal place" in error["msg"])
                for error in response.json()["detail"]
            ],
            [("hours", True), ("hourly_rate", True), ("cost", True)],
        )
        self.assertFalse(Offer.objects.exists())

    def test_no_service_groups_on_closed_projects(self):
        """Declined offers of closed projects can't become service groups,
        which would budget their services again"""
        offer = factories.OfferFactory.create(
            status=Offer.DECLINED, closed_on=in_days(-5)
        )
        factories.ServiceFactory.create(project=offer.project, offer=offer)
        offer.project.closed_on = in_days(-5)
        offer.project.save()
        self.client.force_login(offer.owned_by)

        response = self.client.patch(
            f"/api/offers/{offer.pk}/?ignore_warnings=status-change-but-already-closed",
            {"status": "service_group"},
            content_type="application/json",
        )
        self.assertContains(response, "The project is closed.", status_code=422)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.DECLINED)

    def test_create_service_group(self):
        """Service groups may be created without services, with references"""
        project = factories.ProjectFactory.create()
        factories.PostalAddressFactory.create(person=project.contact)
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/offers/"
        milestone = "https://github.com/example/repo/milestone/3"

        response = self.client.post(
            url, {"title": "Tranche 2"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "services"]
        )

        data = self.client.post(
            url,
            {
                "title": "Tranche 2",
                "status": "service_group",
                "external_reference": f" {milestone} \n",
            },
            content_type="application/json",
        ).json()
        offer = Offer.objects.get()
        self.assertEqual(data["id"], offer.pk)
        self.assertEqual(offer.status, Offer.SERVICE_GROUP)
        self.assertEqual(offer.external_reference, milestone)
        self.assertFalse(offer.services.exists())

        response = self.client.post(
            url,
            {"title": "Sent", "status": "accepted"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)

        # Their title and description can be changed, there's nothing else
        response = self.client.patch(
            f"/api/offers/{offer.pk}/",
            {"title": "Tranche 3", "description": "Later"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        offer.refresh_from_db()
        self.assertEqual((offer.title, offer.description), ("Tranche 3", "Later"))

    def test_effort_type(self):
        """Service types only suggest the effort type and the hourly rate"""
        factories.service_types()
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        data = self.client.post(
            f"/api/projects/{project.pk}/offers/",
            self.offer(
                postal_address="A\nB\nC",
                services=[
                    {
                        "title": "Design",
                        "effort_type": "Design",
                        "hourly_rate": 200,
                        "hours": 3,
                    },
                    {
                        "title": "Workshop",
                        "service_type": "consulting",
                        "effort_type": "Workshop",
                        "hours": 2,
                    },
                ],
            ),
            content_type="application/json",
        ).json()
        self.assertEqual(
            [(s["effort_type"], s["effort_rate"]) for s in data["services"]],
            [("Design", "200.00"), ("Workshop", "250.00")],
        )

    def test_flat_rate(self):
        """Projects with a flat rate use it for all services"""
        factories.service_types()
        project = factories.ProjectFactory.create(flat_rate=160)
        self.client.force_login(project.owned_by)

        data = self.client.post(
            f"/api/projects/{project.pk}/offers/",
            self.offer(postal_address="A\nB\nC"),
            content_type="application/json",
        ).json()
        self.assertEqual([s["effort_rate"] for s in data["services"]], ["160.00"] * 3)

    def test_headings(self):
        """Offers are created and replaced with headings between their
        services"""
        factories.service_types()
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        offer = self.offer(
            postal_address="A\nB\nC",
            headings=[
                {"title": "Concept phase", "description": "Ideas", "before": 0},
                {"title": "Operation", "before": 1},
                {"title": "Options", "before": 2},
            ],
        )
        url = f"/api/projects/{project.pk}/offers/"

        data = self.client.post(
            f"{url}?dry_run=true", offer, content_type="application/json"
        ).json()
        self.assertEqual(
            [(h["id"], h["title"], h["position"]) for h in data["headings"]],
            [
                (None, "Concept phase", 10),
                (None, "Operation", 30),
                (None, "Options", 50),
            ],
        )
        self.assertEqual([s["position"] for s in data["services"]], [20, 40, 60])
        self.assertFalse(OfferHeading.objects.exists())

        data = self.client.post(url, offer, content_type="application/json").json()
        instance = Offer.objects.get()
        self.assertEqual(
            [str(item) for item in instance.items()],
            ["Concept phase", "Concept", "Operation", "Hosting", "Options", "Extra"],
        )
        self.assertEqual(instance.headings.first().description, "Ideas")
        detail = self.client.get(f"/api/offers/{instance.code}/").json()
        self.assertEqual(len(detail["headings"]), 3)

        response = self.client.put(
            f"/api/offers/{instance.pk}/",
            self.offer(
                postal_address="A\nB\nC",
                headings=[{"title": "Everything", "before": 0}],
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [str(item) for item in instance.items()],
            ["Everything", "Concept", "Hosting", "Extra"],
        )

        response = self.client.put(
            f"/api/offers/{instance.pk}/",
            self.offer(
                postal_address="A\nB\nC",
                headings=[{"title": "Too far", "before": 4}],
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"],
            ["body", "data", "headings", 0, "before"],
        )

    def test_single_headings(self):
        """Headings are added in front of services or at the end, changed,
        moved and deleted one by one"""
        offer = factories.OfferFactory.create()
        first = factories.ServiceFactory.create(offer=offer, project=offer.project)
        second = factories.ServiceFactory.create(offer=offer, project=offer.project)
        other = factories.ServiceFactory.create(project=offer.project)
        self.client.force_login(offer.owned_by)

        def send(method, url, data=None, query=""):
            return getattr(self.client, method)(
                f"{url}{query}", data, content_type="application/json"
            )

        url = f"/api/offers/{offer.code}/headings/"
        response = send(
            "post", url, {"title": "Second", "before": second.pk}, "?dry_run=1"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["headings"][0]["id"], None)
        self.assertFalse(OfferHeading.objects.exists())

        response = send("post", url, {"title": "Second", "before": second.pk})
        heading = OfferHeading.objects.get()
        self.assertEqual(response.json()["headings"][0]["id"], heading.pk)
        self.assertEqual(offer.items(), [first, heading, second])

        response = send("post", url, {"title": "End", "description": "Last"})
        end = OfferHeading.objects.get(title="End")
        self.assertEqual(offer.items(), [first, heading, second, end])

        response = send("post", url, {"title": "X", "before": other.pk})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "before"]
        )

        url = f"/api/offers/headings/{heading.pk}/"
        response = send("patch", url, {"title": "First", "before": first.pk})
        self.assertEqual(response.status_code, 200, response.content)
        heading.refresh_from_db()
        self.assertEqual(heading.title, "First")
        self.assertEqual(offer.items(), [heading, first, second, end])

        response = send("patch", url, {"before": None})
        self.assertEqual(offer.items(), [first, second, end, heading])

        response = send("patch", url, {"title": ""})
        self.assertEqual(response.status_code, 422)
        # Text is emptied with "", null isn't empty text
        response = send("patch", url, {"description": None})
        self.assertEqual(response.json()["detail"][0]["code"], "null")

        response = send("delete", url, query="?dry_run=1")
        self.assertEqual(len(response.json()["headings"]), 1)
        self.assertTrue(OfferHeading.objects.filter(pk=heading.pk).exists())
        response = send("delete", url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(offer.items(), [first, second, end])
        # The history compares the order of the items
        offer.refresh_from_db()
        self.assertEqual(offer.item_order, item_keys([first, second, end]))

        Offer.objects.filter(pk=offer.pk).update(
            status=Offer.OFFERED,
            offered_on=dt.date.today(),
            valid_until=dt.date.today(),
        )
        response = send("delete", f"/api/offers/headings/{end.pk}/")
        self.assertEqual(response.status_code, 409)
        response = send("post", f"/api/offers/{offer.pk}/headings/", {"title": "X"})
        self.assertEqual(response.status_code, 409)

    def test_replace(self):
        """Offers in preparation can be replaced"""
        factories.service_types()
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        data = self.client.post(
            f"/api/projects/{project.pk}/offers/",
            self.offer(postal_address="A\nB\nC"),
            content_type="application/json",
        ).json()
        url = f"/api/offers/{data['id']}/"

        replacement = self.offer(
            title="Smaller relaunch",
            services=[{"title": "Concept", "service_type": "consulting", "hours": 2}],
        )
        response = self.client.put(url, replacement, content_type="application/json")
        self.assertEqual(response.json()["subtotal"], "500.00")
        offer = Offer.objects.get()
        self.assertEqual(offer.title, "Smaller relaunch")
        self.assertEqual(offer.postal_address, "A\nB\nC")
        self.assertEqual([s.title for s in offer.services.all()], ["Concept"])
        self.assertEqual(self.client.get(url).json()["subtotal"], "500.00")

        factories.LoggedHoursFactory.create(service=offer.services.get())
        response = self.client.put(url, replacement, content_type="application/json")
        self.assertEqual(response.status_code, 422)

        offer.status = Offer.OFFERED
        offer.offered_on = offer.valid_until = offer.created_at.date()
        offer.save()
        response = self.client.put(url, replacement, content_type="application/json")
        self.assertEqual(response.status_code, 409)

    def test_replace_keeps_discount_covered(self):
        """Replacing the services can't make the discount larger than the
        subtotal"""
        factories.service_types()
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        data = self.client.post(
            f"/api/projects/{project.pk}/offers/",
            self.offer(postal_address="A\nB\nC"),
            content_type="application/json",
        ).json()
        Offer.objects.filter(pk=data["id"]).update(discount=1000)
        response = self.client.put(
            f"/api/offers/{data['id']}/",
            self.offer(
                services=[
                    {"title": "Concept", "service_type": "consulting", "hours": 2}
                ],
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "discount"]
        )
        self.assertEqual(Offer.objects.get().discount, 1000)
        self.assertEqual(Offer.objects.get().services.count(), 3)

    def test_flat_rates_keep_discounts_covered(self):
        """Copying an offer to a project with a lower flat rate or setting a
        flat rate can't make the discount larger than the subtotal"""
        offer = factories.OfferFactory.create(discount=1000)
        factories.ServiceFactory.create(
            project=offer.project,
            offer=offer,
            effort_type="Design",
            effort_rate=150,
            effort_hours=10,
        )
        offer.save()
        cheap = factories.ProjectFactory.create(flat_rate=50)
        self.client.force_login(offer.owned_by)

        response = self.client.post(
            f"/api/offers/{offer.pk}/copy/",
            {"project": cheap.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("larger than", response.json()["detail"][0]["msg"])
        self.assertEqual(cheap.offers.count(), 0)

        response = self.client.patch(
            f"/api/projects/{offer.project.pk}/"
            "?ignore_warnings=flat-rate-but-already-services",
            {"flat_rate": "50"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("larger than", response.json()["detail"][0]["msg"])
        offer.refresh_from_db()
        self.assertEqual(offer.subtotal, 1500)

    def test_flat_rate_keeps_discounts_covered_on_every_save(self):
        """Every save applies the flat rate to editable services (e.g. of an
        offer sent before the flat rate was set and put back into
        preparation), the discount check too"""
        project = factories.ProjectFactory.create(flat_rate=50)
        offer = factories.OfferFactory.create(project=project, discount=2000)
        factories.ServiceFactory.create(
            project=project,
            offer=offer,
            effort_type="Design",
            effort_rate=250,
            effort_hours=10,
        )
        offer.save()
        self.client.force_login(project.owned_by)

        response = self.client.patch(
            f"/api/projects/{project.pk}/",
            {"title": "Another title"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertIn("larger than", response.json()["detail"][0]["msg"])
        offer.refresh_from_db()
        self.assertEqual(offer.subtotal, 2500)

    def test_discount_and_tax_of_sent_offers_stay(self):
        """Like their services, the discount and tax settings of offers which
        have been sent stay as they were sent"""
        offer = factories.OfferFactory.create(
            status=Offer.OFFERED,
            offered_on=in_days(0),
            valid_until=in_days(30),
            title="Website",
            postal_address="Beispiel AG\nHans Muster\nMusterweg 1\n8000 Zürich",
            liable_to_vat=True,
        )
        factories.ServiceFactory.create(project=offer.project, offer=offer, cost=1000)
        offer.save()
        self.client.force_login(offer.owned_by)

        for field, value in [
            ("discount", "300.00"),
            ("liable_to_vat", False),
            ("tax_rate", "7.70"),
        ]:
            with self.subTest(field=field):
                response = self.client.patch(
                    f"/api/offers/{offer.pk}/",
                    {field: value},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422, response.content)
                self.assertEqual(
                    response.json()["detail"],
                    [
                        {
                            "loc": ["body", "data", field],
                            "msg": "This field cannot be changed.",
                        }
                    ],
                )

    def test_replace_hours_logged_meanwhile(self):
        """Hours logged after the check but before the services are deleted
        are refused like those logged before"""
        factories.service_types()
        offer = factories.OfferFactory.create()
        service = factories.ServiceFactory.create(project=offer.project, offer=offer)
        factories.LoggedHoursFactory.create(service=service)
        self.client.force_login(offer.owned_by)

        with patch("workbench.offers.api._has_logbook", return_value=False):
            response = self.client.put(
                f"/api/offers/{offer.pk}/",
                self.offer(postal_address="A\nB\nC"),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["path", "offer_id"],
                    "msg": "Services of this offer already have logged hours"
                    " or costs, they cannot be replaced.",
                }
            ],
        )
        self.assertEqual(list(offer.services.all()), [service])

    def test_search(self):
        """Offers can be searched and filtered"""
        user = factories.UserFactory.create(_short_name="ab")
        relaunch = factories.OfferFactory.create(
            title="Website relaunch", owned_by=user
        )
        other = factories.OfferFactory.create(title="Hosting", status=Offer.DECLINED)
        self.client.force_login(user)

        def ids(query=""):
            return [
                o["id"] for o in self.client.get(f"/api/offers/{query}").json()["items"]
            ]

        self.assertEqual(ids(), [other.pk, relaunch.pk])
        self.assertEqual(ids("?q=relaunch"), [relaunch.pk])
        self.assertEqual(ids(f"?q={other.project.code}"), [other.pk])
        self.assertEqual(ids("?status=declined"), [other.pk])
        discarded = factories.OfferFactory.create(status=Offer.DISCARDED)
        self.assertEqual(ids("?status=discarded"), [discarded.pk])
        discarded.delete()
        self.assertEqual(ids("?owned_by=AB"), [relaunch.pk])
        self.assertEqual(ids(f"?project={other.project_id}"), [other.pk])
        self.assertEqual(
            ids(f"?customer={relaunch.project.customer_id}"), [relaunch.pk]
        )
        self.assertEqual(self.client.get("/api/offers/?status=nope").status_code, 422)
        deal = factories.DealFactory.create(project=other.project)
        self.assertEqual(ids("?without_deal=true"), [relaunch.pk])
        # Declined deals don't count, like in the accepted deals report
        deal.status = Deal.DECLINED
        deal.closed_on = dt.date.today()
        deal.save()
        self.assertEqual(ids("?without_deal=true"), [other.pk, relaunch.pk])
        # Deals of the project cover its offers, internal projects have no
        # deals, like in the accepted deals report
        factories.DealFactory.create(project=relaunch.project)
        self.assertEqual(ids("?without_deal=true"), [other.pk])
        other.project.type = Project.INTERNAL
        other.project.save()
        self.assertEqual(ids("?without_deal=true"), [])
        # Deals are a feature of their own
        with override_settings(FEATURES={}):
            response = self.client.get("/api/offers/?without_deal=true")
            self.assertEqual(response.status_code, 422)
            self.assertEqual(
                response.json()["detail"][0]["loc"], ["query", "without_deal"]
            )

        relaunch.offered_on = dt.date(2026, 9, 10)
        relaunch.save()
        self.assertEqual(ids("?period=2026-09"), [relaunch.pk])
        self.assertEqual(ids("?until=2026-08-31"), [])

    def test_dates(self):
        """Offers have their dates, closed_on is the date of the acceptance"""
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED,
            offered_on=dt.date(2026, 9, 1),
            valid_until=dt.date(2026, 9, 30),
            closed_on=dt.date(2026, 9, 15),
            work_completed_on=dt.date(2026, 10, 31),
        )
        self.client.force_login(offer.owned_by)
        data = self.client.get(f"/api/offers/{offer.pk}/").json()
        self.assertEqual(
            {key: data[key] for key in data if key.endswith(("_on", "_until"))},
            {
                "offered_on": "2026-09-01",
                "valid_until": "2026-09-30",
                "closed_on": "2026-09-15",
                "work_completed_on": "2026-10-31",
            },
        )
        self.assertTrue(data["created_at"].startswith(str(offer.created_at.year)))


class OfferServicesAPITest(TestCase):
    """Editing single services of offers in preparation"""

    def tearDown(self):
        deactivate_all()

    def setUp(self):
        factories.service_types()
        self.project = factories.ProjectFactory.create()
        factories.PostalAddressFactory.create(person=self.project.contact)
        self.client.force_login(self.project.owned_by)
        response = self.client.post(
            f"/api/projects/{self.project.pk}/offers/",
            {
                "title": "Relaunch",
                "services": [
                    {"title": "Concept", "service_type": "consulting", "hours": 10},
                    {"title": "Hosting", "cost": 500},
                ],
            },
            content_type="application/json",
        )
        self.offer = Offer.objects.get(pk=response.json()["id"])
        self.concept, self.hosting = self.offer.services.all()
        self.url = f"/api/offers/{self.offer.pk}/"

    def send(self, method, path="", data=None, **params):
        query = "?dry_run=true" if params.get("dry_run") else ""
        return getattr(self.client, method)(
            f"{self.url}{path}{query}", data, content_type="application/json"
        )

    def test_replace_keeps_references(self):
        """The output of an offer contains everything replacing it needs, lost
        references and services reopened for logging are pointed out"""
        self.concept.external_reference = "https://example.com/issues/1"
        self.concept.allow_logging = False
        self.concept.save()
        output = self.client.get(self.url).json()["services"][0]
        self.assertEqual(output["external_reference"], "https://example.com/issues/1")
        self.assertFalse(output["allow_logging"])

        service = {"title": "Concept", "service_type": "consulting", "hours": 10}
        kept = service | {
            "external_reference": output["external_reference"],
            "allow_logging": output["allow_logging"],
        }
        response = self.send("put", data={"title": "Relaunch", "services": [kept]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["warnings"], [])
        concept = self.offer.services.get()
        self.assertEqual(concept.external_reference, "https://example.com/issues/1")
        self.assertFalse(concept.allow_logging)

        response = self.send(
            "put", data={"title": "Relaunch", "services": [service]}, dry_run=True
        )
        self.assertEqual(
            [warning["msg"] for warning in response.json()["warnings"]],
            [
                (
                    "Concept: The external reference https://example.com/issues/1"
                    " gets lost."
                ),
                "Concept: Doesn't allow logging, the new services do.",
            ],
        )

        service = {"title": "Printing", "cost": 100, "third_party_costs": 1000}
        response = self.send(
            "put", data={"title": "Relaunch", "services": [service]}, dry_run=True
        )
        self.assertIn(
            "Third party costs shouldn't be higher than costs: Printing.",
            [warning["msg"] for warning in response.json()["warnings"]],
        )

        # Each reopened service, also when others stay closed
        self.offer.services.create(
            project=self.project, title="Extra", cost=1, allow_logging=False
        )
        for services, warned in [
            ([kept, {"title": "Extra", "cost": 1}], ["Extra"]),
            ([service | {"title": "Idea"}, {"title": "X", "cost": 1}], None),
            # One is renamed and stays closed, the other one is reopened
            ([kept | {"title": "Idea"}, {"title": "Extra", "cost": 1}], ["Extra"]),
        ]:
            response = self.send(
                "put", data={"title": "Relaunch", "services": services}, dry_run=True
            )
            self.assertEqual(
                [
                    warning["msg"].split(":")[0]
                    for warning in response.json()["warnings"]
                    if "logging" in warning["msg"]
                ],
                warned or ["Concept", "Extra"],
            )

    def test_output(self):
        """Services have their position and their service type"""
        data = self.client.get(self.url).json()
        self.assertEqual(
            [(s["position"], s["service_type"]) for s in data["services"]],
            [(10, "consulting"), (20, None)],
        )
        self.concept.effort_rate = 200
        self.concept.save()
        data = self.client.get(self.url).json()
        self.assertIsNone(data["services"][0]["service_type"])

    def test_numbers_out_of_range(self):
        """Infinity, NaN and numbers too large for the database are rejected"""
        services = f"/api/projects/{self.project.pk}/offers/"
        for value in [float("inf"), float("nan"), 1e30, -1e30, 5e9, -5e9]:
            for method, url, data in [
                (
                    "post",
                    services,
                    {
                        "title": "X",
                        "services": [
                            {
                                "title": "Concept",
                                "service_type": "consulting",
                                "hours": value,
                            }
                        ],
                    },
                ),
                (
                    "post",
                    services,
                    {"title": "X", "services": [{"title": "Hosting", "cost": value}]},
                ),
                ("patch", self.url, {"discount": value}),
                ("patch", f"/api/services/{self.hosting.pk}/", {"cost": value}),
                (
                    "post",
                    "/api/services/",
                    {"offer": self.offer.pk, "title": "X", "hourly_rate": value},
                ),
            ]:
                response = getattr(self.client, method)(
                    url, data, content_type="application/json"
                )
                self.assertEqual(response.status_code, 422, (method, url, data))

    def test_update_offer(self):
        """The title, the description and the postal address are changed
        separately"""
        response = self.send("patch", data={"title": "Website"}, dry_run=True)
        self.assertEqual(response.json()["title"], "Website")
        self.assertEqual(response.json()["id"], self.offer.pk)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.title, "Relaunch")

        response = self.send("patch", data={"description": "New"})
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(
            (self.offer.title, self.offer.description), ("Relaunch", "New")
        )

        response = self.send("patch", data={"title": ""})
        self.assertEqual(response.status_code, 422)

        response = self.send("patch", data={"discount": 500})
        self.assertEqual(response.json()["total_excl_tax"], "2500.00")
        response = self.send("patch", data={"discount": None})
        self.assertEqual(response.json()["total_excl_tax"], "3000.00")

    def test_owned_by(self):
        """Offers are handed over to another active user, e.g. when someone
        leaves"""
        user = factories.UserFactory.create(_short_name="Hm")
        factories.UserFactory.create(_short_name="xy", is_active=False)

        response = self.send("patch", data={"owned_by": "hm"}, dry_run=True)
        self.assertEqual(response.json()["owned_by"], "Hm")
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.owned_by, self.project.owned_by)

        response = self.send("patch", data={"owned_by": "hm"})
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.owned_by, user)

        for short_name in ["xy", "nobody"]:
            with self.subTest(short_name=short_name):
                response = self.send("patch", data={"owned_by": short_name})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(
                    response.json()["detail"][0]["loc"],
                    ["body", "data", "owned_by"],
                )

        self.offer.status = Offer.SERVICE_GROUP
        self.offer.save()
        owner = self.project.owned_by.get_short_name()
        response = self.send("patch", data={"owned_by": owner})
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.owned_by, self.project.owned_by)

        self.offer.status = Offer.OFFERED
        self.offer.offered_on = self.offer.valid_until = dt.date.today()
        self.offer.save()
        response = self.send("patch", data={"owned_by": "hm"})
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.owned_by, user)

    def test_external_reference(self):
        """External references are changed for offers in any state and
        searched line by line"""
        self.offer.status = Offer.ACCEPTED
        self.offer.offered_on = dt.date.today()
        self.offer.valid_until = dt.date.today()
        self.offer.save()
        urls = "https://example.com/issues/1\n\n https://example.com/issues/12"
        response = self.send("patch", data={"external_reference": urls}, dry_run=True)
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.external_reference, "")

        response = self.send("patch", data={"external_reference": urls})
        self.assertEqual(
            response.json()["external_reference"],
            "https://example.com/issues/1\nhttps://example.com/issues/12",
        )
        other = factories.OfferFactory.create(
            external_reference="https://example.com/issues/12"
        )

        def ids(url):
            data = self.client.get("/api/offers/", {"external_reference": url}).json()
            return {o["id"] for o in data["items"]}

        self.assertEqual(ids("https://example.com/issues/1"), {self.offer.pk})
        self.assertEqual(
            ids("https://example.com/issues/12"), {self.offer.pk, other.pk}
        )
        self.assertEqual(ids("https://example.com/issues"), set())

        response = self.send("patch", data={"external_reference": None})
        self.assertEqual(response.json()["detail"][0]["code"], "null")
        response = self.send("patch", data={"external_reference": ""})
        self.assertEqual(response.json()["external_reference"], "")

    def test_external_reference_validation(self):
        """External references of offers are URLs separated by whitespace"""
        response = self.send(
            "patch",
            data={"external_reference": "https://example.com/1 https://example.com/2"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["external_reference"],
            "https://example.com/1\nhttps://example.com/2",
        )

        for data in [
            {"external_reference": "https://example.com/1 issue 2"},
            {"external_reference": "issue 2", "title": "Test"},
        ]:
            with self.subTest(data=data):
                response = self.send("patch", data=data)
                self.assertEqual(response.status_code, 422, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(
            self.offer.external_reference,
            "https://example.com/1\nhttps://example.com/2",
        )

    def test_invoiced_services(self):
        """Offers with services which have been invoiced aren't replaced"""
        project = self.offer.project
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_offer([self.hosting])

        response = self.client.put(
            f"/api/offers/{self.offer.pk}/",
            {"title": "Website", "services": [{"title": "Concept", "hours": 2}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("invoiced", response.content.decode())
        self.assertEqual(self.offer.services.count(), 2)

    def patch(self, data, *, ignore_warnings=()):
        query = "&".join(f"ignore_warnings={code}" for code in ignore_warnings)
        return self.client.patch(
            f"{self.url}?{query}", data, content_type="application/json"
        )

    def items(self):
        """The services and headings of the offer, to check they stay"""
        return [
            *Service.objects
            .filter(project=self.project)
            .order_by("pk")
            .values_list("pk", "offer", "position", "title", "effort_hours"),
            *OfferHeading.objects.order_by("pk").values_list(
                "pk", "offer", "position", "title"
            ),
        ]

    def test_update_keeps_services_and_headings(self):
        """Changing an offer through its form leaves its services and
        headings alone, also when the offer has been sent"""
        self.send("post", "headings/", {"title": "Phase 1", "before": self.concept.pk})
        # A service without offer, which the web form could add
        factories.ServiceFactory.create(project=self.project, title="Without")
        items = self.items()
        self.assertEqual(len(items), 4)

        response = self.patch({"title": "Website", "discount": 100})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["total_excl_tax"], "2900.00")
        self.assertEqual(len(response.json()["services"]), 2)
        self.assertEqual(self.items(), items)

        today = dt.date.today().isoformat()
        response = self.patch({
            "status": "offered",
            "offered_on": today,
            "valid_until": today,
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["status"], "offered")
        self.assertEqual(self.items(), items)

        response = self.patch({"title": "Website 2", "description": "Sent"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.items(), items)
        self.assertEqual(response.json()["total_excl_tax"], "2900.00")

    def test_accept_offer_of_open_deal(self):
        """Accepting an offer whose project's deal is still open warns: the
        offer counts nowhere until the deal is closed"""
        today = dt.date.today()
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = self.offer.valid_until = today
        self.offer.save()
        other = factories.DealFactory.create(project=self.offer.project)
        response = self.patch({"status": "accepted"})
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual([e["code"] for e in response.json()["detail"]], ["open-deal"])
        self.assertIn(other.code, response.content.decode())
        response = self.patch({"status": "accepted"}, ignore_warnings=["open-deal"])
        self.assertEqual(response.status_code, 200, response.content)

    def test_accept_offer_of_maintenance_without_deal(self):
        """Accepting the first offer of a maintenance project without deal
        warns: its invoiced maintenance leaves the accepted deals report's
        months, also past ones"""
        today = dt.date.today()
        project = self.offer.project
        project.type = Project.MAINTENANCE
        project.save()
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = self.offer.valid_until = today
        self.offer.save()
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            subtotal=300,
            status=Invoice.SENT,
            invoiced_on=today - dt.timedelta(days=60),
            due_on=today - dt.timedelta(days=30),
        )
        response = self.patch({"status": "accepted"})
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["counted-on-own"]
        )
        response = self.patch(
            {"status": "accepted"}, ignore_warnings=["counted-on-own"]
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_accept_revised_offer_again(self):
        """Accepting an offer again without a closing date warns with the date
        it was last accepted on, the web form shows it as a hint"""
        accepted_on = dt.date.today() - dt.timedelta(days=30)
        self.offer.status = Offer.ACCEPTED
        self.offer.offered_on = self.offer.valid_until = accepted_on
        self.offer.closed_on = accepted_on
        self.offer.save()
        self.offer.status = Offer.IN_PREPARATION
        self.offer.closed_on = None
        self.offer.save()

        response = self.patch({"status": "accepted"})
        self.assertEqual(response.status_code, 422, response.content)
        detail = response.json()["detail"]
        self.assertEqual([e["code"] for e in detail], ["last-closed"])
        self.assertIn(accepted_on.isoformat(), detail[0]["msg"])

        response = self.patch({
            "status": "accepted",
            "closed_on": accepted_on.isoformat(),
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["closed_on"], accepted_on.isoformat())

    def test_sent_offer(self):
        """Sent offers change their owner and status, not their services"""
        today = dt.date.today()
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = self.offer.valid_until = today
        self.offer.save()
        user = factories.UserFactory.create(_short_name="hm")

        response = self.patch({"owned_by": "hm", "status": "accepted"})
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.owned_by, user)
        self.assertEqual(self.offer.status, Offer.ACCEPTED)
        self.assertEqual(self.offer.closed_on, today)

        response = self.client.patch(
            f"/api/services/{self.concept.pk}/",
            {"title": "Changed"},
            content_type="application/json",
        )
        self.assertNotEqual(response.status_code, 200)
        self.concept.refresh_from_db()
        self.assertEqual(self.concept.title, "Concept")

        response = self.patch({"status": "nonsense"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "status"]
        )

    def test_closed_in_future(self):
        """Accepting an offer more than three months ahead warns, like deals:
        the accepted deals report counts it in that month"""
        today = dt.date.today()
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = today
        self.offer.valid_until = today + dt.timedelta(days=60)
        self.offer.save()

        data = {"status": "accepted", "closed_on": in_days(400).isoformat()}
        response = self.patch(data)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e.get("code") for e in response.json()["detail"]], ["closed-in-future"]
        )
        response = self.patch(data, ignore_warnings=["closed-in-future"])
        self.assertEqual(response.status_code, 200, response.content)
        response = self.patch({
            "status": "accepted",
            "closed_on": in_days(30).isoformat(),
        })
        self.assertEqual(response.status_code, 200, response.content)

    def test_sent_offer_into_service_group(self):
        """Sent offers made service groups warn: they don't count as offered
        anymore and their services can be changed again"""
        today = dt.date.today()
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = today
        self.offer.valid_until = today + dt.timedelta(days=60)
        self.offer.save()

        response = self.patch({"status": "service_group"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e.get("code") for e in response.json()["detail"]],
            ["service-group-but-sent"],
        )
        response = self.patch(
            {"status": "service_group"}, ignore_warnings=["service-group-but-sent"]
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.status, Offer.SERVICE_GROUP)

    def test_back_into_preparation(self):
        """Accepted offers are put back into preparation to revise them,
        the warning about the closing date is ignored explicitly"""
        today = dt.date.today()
        self.send("post", "headings/", {"title": "Phase 1"})
        items = self.items()
        self.offer.status = Offer.ACCEPTED
        self.offer.offered_on = self.offer.valid_until = self.offer.closed_on = today
        self.offer.save()

        response = self.patch({"status": "in_preparation"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e.get("code") for e in response.json()["detail"]],
            ["status-change-but-already-closed"],
        )

        response = self.patch(
            {"status": "in_preparation"},
            ignore_warnings=["status-change-but-already-closed"],
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.status, Offer.IN_PREPARATION)
        self.assertIsNone(self.offer.closed_on)
        self.assertEqual(self.items(), items)

        # Services are changeable again
        response = self.client.patch(
            f"/api/services/{self.concept.pk}/",
            {"title": "Changed"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_decline_with_planned_work(self):
        """Declining an offer with planned work after this week asks whether
        to delete it"""
        today = dt.date.today()
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = self.offer.valid_until = today
        self.offer.save()
        factories.PlannedWorkFactory.create(
            project=self.project,
            offer=self.offer,
            weeks=[monday() + dt.timedelta(days=7)],
        )

        response = self.patch({"status": "declined"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [(e["loc"], e.get("code")) for e in response.json()["detail"]],
            [
                (["body", "data", "delete_planned_work"], None),
                (["body", "data"], "yes-please-decline"),
            ],
        )

        response = self.patch(
            {"status": "declined", "delete_planned_work": True},
            ignore_warnings=["yes-please-decline"],
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.status, Offer.DECLINED)
        self.assertFalse(self.offer.planned_work.exists())
        self.assertEqual(self.offer.services.count(), 2)

    def test_declined_with_kept_planned_work(self):
        """The planned work of declined offers is only asked about when
        declining, not on later changes"""
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = self.offer.valid_until = dt.date.today()
        self.offer.save()
        factories.PlannedWorkFactory.create(
            project=self.project,
            offer=self.offer,
            weeks=[monday() + dt.timedelta(days=7)],
        )
        response = self.patch(
            {"status": "declined", "delete_planned_work": False},
            ignore_warnings=["yes-please-decline"],
        )
        self.assertEqual(response.status_code, 200, response.content)

        response = self.patch(
            {"title": "Declined"}, ignore_warnings=["yes-please-decline"]
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.offer.planned_work.count(), 1)

    def test_decline_without_planned_work(self):
        """Answering the planned work question which isn't asked is fine"""
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = self.offer.valid_until = dt.date.today()
        self.offer.save()

        response = self.patch(
            {"status": "declined", "delete_planned_work": False},
            ignore_warnings=["yes-please-decline"],
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.offer.refresh_from_db()
        self.assertEqual(self.offer.status, Offer.DECLINED)

    def test_short_postal_address(self):
        """Only new or changed postal addresses are checked, old offers with
        short addresses still change without ignoring the warning"""
        self.offer.postal_address = "Beispiel AG\nMusterweg 1"
        self.offer.save()

        response = self.patch({"title": "Website"})
        self.assertEqual(response.status_code, 200, response.content)

        response = self.patch({"postal_address": "Hans Muster\nMusterweg 1"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e.get("code") for e in response.json()["detail"]],
            ["short-postal-address"],
        )

    def test_update_all_fields(self):
        """Every field of the offer form can be changed"""
        response = self.patch({
            "liable_to_vat": False,
            "tax_rate": 7.7,
            "show_service_details": False,
            "is_budget_retainer": True,
            "work_completed_on": dt.date.today().isoformat(),
            "postal_address": "Beispiel AG\nMusterweg 1\n8000 Zürich",
        })
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(
            (data["liable_to_vat"], data["tax_rate"], data["total"]),
            (False, "7.70", data["total_excl_tax"]),
        )
        self.offer.refresh_from_db()
        self.assertFalse(self.offer.show_service_details)
        self.assertTrue(self.offer.is_budget_retainer)
        self.assertEqual(self.offer.work_completed_on, dt.date.today())

        response = self.patch({"work_completed_on": None, "tax_rate": 5})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "tax_rate"]
        )
        response = self.patch({
            "work_completed_on": None,
            "valid_until": dt.date.today().isoformat(),
        })
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.json()["work_completed_on"])

    def test_pdf(self):
        """Offers are downloaded as PDF like in the web interface"""
        response = self.client.get(f"/api/offers/{self.offer.pk}/pdf/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")
        self.assertTrue(b"".join(response).startswith(b"%PDF"))
        response = self.client.get(
            f"/api/offers/{self.offer.pk}/pdf/?signature_line=true"
        )
        self.assertEqual(response.status_code, 200)


class OfferCopyDeleteRenumberAPITest(TestCase):
    """Copying, deleting and renumbering offers like in the web interface"""

    def tearDown(self):
        deactivate_all()

    def setUp(self):
        self.project = factories.ProjectFactory.create()
        self.offer = factories.OfferFactory.create(
            project=self.project, title="Relaunch"
        )
        self.service = factories.ServiceFactory.create(
            project=self.project, offer=self.offer, title="Concept", effort_hours=10
        )
        self.client.force_login(self.project.owned_by)

    def copy(self, data, *, query=""):
        return self.client.post(
            f"/api/offers/{self.offer.pk}/copy/?{query}",
            data,
            content_type="application/json",
        )

    def test_copy(self):
        """Offers are copied with their services to another project, the
        copy belongs to the user copying it like in the web interface"""
        other = factories.ProjectFactory.create()

        response = self.copy({"project": other.code}, query="dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(
            (data["id"], data["code"], data["url"], data["project"]["id"]),
            (None, None, None, other.pk),
        )
        self.assertEqual([s["id"] for s in data["services"]], [None])
        self.assertFalse(other.offers.exists())

        response = self.copy({"project": other.pk})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        offer = other.offers.get()
        self.assertEqual(data["id"], offer.pk)
        self.assertEqual(data["title"], "Relaunch")
        self.assertEqual(data["status"], "in_preparation")
        self.assertEqual(data["owned_by"], self.project.owned_by.get_short_name())
        self.assertEqual(
            [(s["title"], s["effort_hours"]) for s in data["services"]],
            [("Concept", "10.0")],
        )

    def test_copy_budget_retainer(self):
        """Copies warn about budget retainers like the offer form: a copy is
        added to the target's retainer, a copied retainer takes the target's
        other offers"""
        with_retainer = factories.ProjectFactory.create()
        factories.OfferFactory.create(project=with_retainer, is_budget_retainer=True)
        response = self.copy({"project": with_retainer.pk})
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [error.get("code") for error in response.json()["detail"]],
            ["budget-retainer"],
        )

        self.offer.is_budget_retainer = True
        self.offer.save()
        with_offers = factories.ProjectFactory.create()
        factories.OfferFactory.create(project=with_offers)
        response = self.copy({"project": with_offers.pk})
        self.assertEqual(response.status_code, 422, response.content)
        response = self.copy(
            {"project": with_offers.pk}, query="ignore_warnings=budget-retainer"
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_copy_invoiced(self):
        """Copying an offer whose services have been invoiced to its project
        (e.g. replacing it) warns, the copy would be invoiced again"""
        invoice = factories.InvoiceFactory.create(
            project=self.project,
            customer=self.project.customer,
            contact=self.project.contact,
            type=Invoice.SERVICES,
        )
        invoice.services.create(project_service=self.service, title="Concept")
        response = self.copy(
            {"project": self.project.pk}, query="ignore_warnings=same-project"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e.get("code") for e in response.json()["detail"]], ["offer-invoiced"]
        )
        self.assertIn(invoice.code, response.content.decode())
        response = self.copy(
            {"project": self.project.pk},
            query="ignore_warnings=same-project&ignore_warnings=offer-invoiced",
        )
        self.assertEqual(response.status_code, 200, response.content)

        # Cancelled invoices don't count, other projects aren't concerned
        invoice.status = Invoice.CANCELED
        invoice.save()
        response = self.copy(
            {"project": self.project.pk}, query="ignore_warnings=same-project"
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_copy_errors(self):
        """Copying to the same project warns, closed projects are refused"""
        response = self.copy({"project": self.project.pk})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [(e["loc"], e.get("code")) for e in response.json()["detail"]],
            [(["body", "data"], "same-project")],
        )
        response = self.copy(
            {"project": self.project.pk}, query="ignore_warnings=same-project"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.project.offers.count(), 2)

        closed = factories.ProjectFactory.create(closed_on=dt.date.today())
        for project in [closed.pk, "nonsense", 0]:
            response = self.copy({"project": project})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(
                [e["loc"] for e in response.json()["detail"]],
                [["body", "data", "project"]],
            )
        self.assertFalse(closed.offers.exists())

        response = self.copy({"project": closed.pk, "title": "Copy"})
        self.assertEqual(response.status_code, 422)

    def delete(self, offer=None, *, query=""):
        return self.client.delete(f"/api/offers/{(offer or self.offer).pk}/?{query}")

    def test_delete(self):
        """Offers in preparation are deleted, their services stay on the
        project unless they are deleted too"""
        response = self.delete(query="dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["code"], self.offer.code)
        self.assertTrue(Offer.objects.filter(pk=self.offer.pk).exists())

        response = self.client.delete(f"/api/offers/{self.offer.code}/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], self.offer.pk)
        self.assertFalse(Offer.objects.filter(pk=self.offer.pk).exists())
        self.service.refresh_from_db()
        self.assertIsNone(self.service.offer)

        offer = factories.OfferFactory.create(project=self.project)
        service = factories.ServiceFactory.create(project=self.project, offer=offer)
        response = self.delete(offer, query="delete_services=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Service.objects.filter(pk=service.pk).exists())

    def test_delete_refused(self):
        """Sent offers aren't deleted, services with logged hours aren't
        deleted with their offer"""
        self.offer.status = Offer.OFFERED
        self.offer.offered_on = self.offer.valid_until = dt.date.today()
        self.offer.save()
        response = self.delete()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["path", "offer_id"],
                    "msg": "Offers which have been sent or accepted cannot be deleted.",
                }
            ],
        )

        offer = factories.OfferFactory.create(project=self.project)
        service = factories.ServiceFactory.create(project=self.project, offer=offer)
        factories.LoggedHoursFactory.create(service=service)
        response = self.delete(offer, query="delete_services=true")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["query", "delete_services"]],
        )
        response = self.delete(offer, query="delete_services=false")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(Service.objects.filter(pk=service.pk, offer=None).exists())

    def test_delete_planned_work(self):
        """Planned work of the offer has to be deleted with it"""
        work = factories.PlannedWorkFactory.create(
            project=self.project, offer=self.offer, weeks=[monday()]
        )
        for query in ["", "delete_planned_work=false"]:
            response = self.delete(query=query)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(
                [e["loc"] for e in response.json()["detail"]],
                [["query", "delete_planned_work"]],
            )
        response = self.delete(query="delete_planned_work=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Offer.objects.filter(pk=self.offer.pk).exists())
        self.assertFalse(type(work).objects.filter(pk=work.pk).exists())

    def renumber(self, data, *, query=""):
        return self.client.post(
            f"/api/projects/{self.project.pk}/offers/renumber/?{query}",
            data,
            content_type="application/json",
        )

    def test_renumber(self):
        """Offers are renumbered by ID or code, the others keep theirs"""
        second = factories.OfferFactory.create(project=self.project)
        third = factories.OfferFactory.create(project=self.project)
        self.assertEqual([self.offer._code, second._code, third._code], [1, 2, 3])

        response = self.renumber(
            {"codes": {str(self.offer.pk): 2, second.code: 1}}, query="dry_run=true"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [offer["id"] for offer in response.json()],
            [second.pk, self.offer.pk, third.pk],
        )
        self.offer.refresh_from_db()
        self.assertEqual(self.offer._code, 1)

        response = self.renumber({"codes": {str(self.offer.pk): 2, second.code: 1}})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [offer["code"] for offer in response.json()],
            [f"{self.project.code}-o01", f"{self.project.code}-o02", third.code],
        )
        second.refresh_from_db()
        self.assertEqual(second._code, 1)

    def test_renumber_errors(self):
        """Codes stay unique, offers of other projects are unknown"""
        second = factories.OfferFactory.create(project=self.project)
        other = factories.OfferFactory.create()

        response = self.renumber({"codes": {str(self.offer.pk): 2}})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]], [["body", "data"]]
        )
        response = self.renumber({
            "codes": {str(other.pk): 3, "nonsense": 4, str(second.pk): 0}
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [
                ["body", "data", "codes", str(other.pk)],
                ["body", "data", "codes", "nonsense"],
            ],
        )
        response = self.renumber({"codes": {str(second.pk): 0}})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "codes", str(second.pk)]],
        )
        self.offer.refresh_from_db()
        self.assertEqual(self.offer._code, 1)
