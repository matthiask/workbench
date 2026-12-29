import datetime as dt
from unittest.mock import ANY

from django.test import TestCase
from django.utils import timezone
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.audit.models import LoggedAction
from workbench.contacts.models import Group, Organization, Person
from workbench.projects.models import Project


class ContactsAPITest(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_null(self):
        """null isn't empty text (that's ""), it's refused instead of being
        ignored silently"""
        organization = factories.OrganizationFactory.create(notes="Alte Notiz")
        person = factories.PersonFactory.create(
            organization=organization, job_title="CEO"
        )
        address = person.postaladdresses.create(
            type="Work", street="Musterweg", postal_code="8000", city="Zürich"
        )
        group = Group.objects.create(title="Weihnachtskarten")
        self.client.force_login(factories.UserFactory.create())

        def patch(url, data):
            return self.client.patch(
                f"/api/contacts/{url}", data, content_type="application/json"
            )

        for url, field in [
            (f"organizations/{organization.pk}/", "notes"),
            (f"people/{person.pk}/", "job_title"),
            (f"people/{person.pk}/", "primary_contact"),
            (f"people/{person.pk}/postal-addresses/{address.pk}/", "address_suffix"),
            (f"groups/{group.pk}/", "title"),
        ]:
            with self.subTest(url=url, field=field):
                response = patch(url, {field: None})
                self.assertEqual(response.status_code, 422, response.content)
                self.assertEqual(
                    response.json()["detail"][0]["loc"], ["body", "data", field]
                )

        self.assertEqual(
            patch(f"organizations/{organization.pk}/", {"notes": ""}).status_code, 200
        )
        self.assertEqual(
            patch(f"people/{person.pk}/", {"job_title": ""}).status_code, 200
        )
        organization.refresh_from_db()
        person.refresh_from_db()
        self.assertEqual((organization.notes, person.job_title), ("", ""))

        # Also when creating: null for the primary contact isn't "not given"
        for url, data in [
            ("organizations/", {"name": "Beispiel AG"}),
            (
                "people/",
                {
                    "given_name": "Hans",
                    "family_name": "Muster",
                    "salutation": "Lieber Hans",
                },
            ),
        ]:
            with self.subTest(url=url):
                response = self.client.post(
                    f"/api/contacts/{url}",
                    data | {"primary_contact": None},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422, response.content)
                self.assertEqual(
                    response.json()["detail"][0]["loc"],
                    ["body", "data", "primary_contact"],
                )

        # Text and choices too, with the code null like when changing
        for url, data in [
            ("organizations/", {"name": "Beispiel AG", "notes": None}),
            ("organizations/", {"name": None}),
            ("groups/", {"title": None}),
            (
                "people/",
                {
                    "given_name": "Hans",
                    "family_name": "Muster",
                    "salutation": "Lieber Hans",
                    "job_title": None,
                },
            ),
        ]:
            with self.subTest(url=url, data=data):
                response = self.client.post(
                    f"/api/contacts/{url}", data, content_type="application/json"
                )
                self.assertEqual(response.status_code, 422, response.content)
                [error] = response.json()["detail"]
                self.assertEqual(error["code"], "null", error)
                self.assertEqual(error["msg"], "This field cannot be null.")

    def test_search(self):
        """Organizations and people can be searched"""
        organization = factories.OrganizationFactory.create(name="Beispiel")
        factories.OrganizationFactory.create(name="Beispiel alt", is_archived=True)
        person = factories.PersonFactory.create(
            given_name="Hans", family_name="Muster", organization=organization
        )
        self.client.force_login(factories.UserFactory.create())

        data = self.client.get("/api/contacts/organizations/?q=beispiel").json()[
            "items"
        ]
        self.assertEqual([o["id"] for o in data], [organization.pk])
        self.assertEqual(
            data[0]["url"], f"http://testserver{organization.get_absolute_url()}"
        )
        data = self.client.get(
            "/api/contacts/organizations/?q=beispiel&include_archived=true"
        ).json()["items"]
        self.assertEqual(len(data), 2)

        data = self.client.get("/api/contacts/people/?q=muster").json()["items"]
        self.assertEqual(data[0]["id"], person.pk)
        self.assertEqual(data[0]["full_name"], "Hans Muster")
        self.assertEqual(
            (data[0]["given_name"], data[0]["family_name"]), ("Hans", "Muster")
        )
        self.assertEqual(
            data[0]["url"], f"http://testserver{person.get_absolute_url()}"
        )
        self.assertEqual(data[0]["organization"]["name"], "Beispiel")
        self.assertEqual(
            data[0]["organization"]["url"],
            f"http://testserver{organization.get_absolute_url()}",
        )
        data = self.client.get(
            f"/api/contacts/people/?organization={organization.pk}"
        ).json()["items"]
        self.assertEqual([p["id"] for p in data], [person.pk])

    def test_people_filters(self):
        """People are filtered like in the web interface: by group (also
        through their organization), without any active group and by primary
        contact"""
        mailing = Group.objects.create(title="Mailing")
        industry = Group.objects.create(title="Industry", applies_to_organizations=True)
        old = Group.objects.create(title="Old", is_archived=True)
        organization = factories.OrganizationFactory.create()
        organization.groups.add(industry)
        member = factories.PersonFactory.create(given_name="Anna")
        member.groups.add(mailing)
        factories.PersonFactory.create(given_name="Bea", organization=organization)
        only_archived = factories.PersonFactory.create(given_name="Cleo")
        only_archived.groups.add(old)
        archived_member = factories.PersonFactory.create(
            given_name="Dora", is_archived=True
        )
        archived_member.groups.add(mailing)
        user = factories.UserFactory.create()
        self.client.force_login(user)

        def names(**params):
            response = self.client.get("/api/contacts/people/", params)
            self.assertEqual(response.status_code, 200, response.content)
            return [p["full_name"].split()[0] for p in response.json()["items"]]

        self.assertEqual(names(group="Mailing"), ["Anna"])
        self.assertEqual(
            names(group="mailing", include_archived="true"), ["Anna", "Dora"]
        )
        self.assertEqual(names(group=str(industry.pk)), ["Bea"])
        self.assertEqual(names(without_groups="true"), ["Cleo"])
        self.assertEqual(
            self.client.get("/api/contacts/people/", {"group": "Nope"}).status_code,
            422,
        )

        member.primary_contact = user
        member.save()
        self.assertEqual(names(primary_contact=user.get_short_name()), ["Anna"])

        data = self.client.get("/api/contacts/people/", {"group": "Mailing"}).json()
        self.assertEqual(data["items"][0]["groups"], ["Mailing"])
        self.assertEqual(data["items"][0]["primary_contact"], user.get_short_name())
        data = self.client.get("/api/contacts/people/", {"group": "Industry"}).json()
        self.assertEqual(data["items"][0]["groups"], ["Industry"])

    def test_groups_by_id_or_title(self):
        """Groups are found by their title first, then by their ID"""
        first = Group.objects.create(title="First")
        numeric = Group.objects.create(title=str(first.pk))
        year = Group.objects.create(title="2026")
        factories.PersonFactory.create(given_name="Anna").groups.add(first)
        factories.PersonFactory.create(given_name="Bea").groups.add(numeric)
        factories.PersonFactory.create(given_name="Cleo").groups.add(year)
        person = factories.PersonFactory.create(given_name="Dora")
        self.client.force_login(factories.UserFactory.create())

        def names(group):
            response = self.client.get("/api/contacts/people/", {"group": group})
            self.assertEqual(response.status_code, 200, response.content)
            return [p["full_name"].split()[0] for p in response.json()["items"]]

        self.assertEqual(names("First"), ["Anna"])
        self.assertEqual(names(str(first.pk)), ["Bea"])
        self.assertEqual(names(str(numeric.pk)), ["Bea"])
        self.assertEqual(names("2026"), ["Cleo"])

        for value in ["²", "99999999999999999999"]:
            response = self.client.get("/api/contacts/people/", {"group": value})
            self.assertEqual(response.status_code, 422, value)
            response = self.client.patch(
                f"/api/contacts/people/{person.pk}/",
                {"add_groups": [value]},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 422, value)

    def test_people_postal_address(self):
        """The list has the postal address like the XLSX export: the first
        one, the primary one"""
        person = factories.PersonFactory.create()
        person.postaladdresses.create(
            type="home",
            street="Nebenweg",
            house_number="2",
            postal_code="3000",
            city="Bern",
        )
        person.postaladdresses.create(
            type="work",
            street="Hauptstrasse",
            house_number="1",
            postal_code="8000",
            city="Zürich",
            country="CH",
            postal_address_override="Override",
        ).move_to(1)
        other = factories.PersonFactory.create()
        self.client.force_login(factories.UserFactory.create())
        items = {
            p["id"]: p for p in self.client.get("/api/contacts/people/").json()["items"]
        }
        address = items[person.pk]["postal_address"]
        self.assertEqual(
            (address["street"], address["city"], address["country"]),
            ("Hauptstrasse", "Zürich", "CH"),
        )
        self.assertEqual(address["postal_address_override"], "Override")
        self.assertIsNone(items[other.pk]["postal_address"])

    def test_people_with_recent_projects_or_deals(self):
        """People who are the contact of projects or deals created since a
        date, like the defined search of the web interface"""
        project = factories.ProjectFactory.create()
        deal = factories.DealFactory.create(contact=factories.PersonFactory.create())
        old = factories.ProjectFactory.create()
        Project.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - dt.timedelta(days=1000)
        )
        factories.PersonFactory.create()
        self.client.force_login(factories.UserFactory.create())

        def ids(since):
            response = self.client.get(
                "/api/contacts/people/", {"projects_or_deals_since": since}
            )
            self.assertEqual(response.status_code, 200, response.content)
            return {p["id"] for p in response.json()["items"]}

        recent = dt.date.today() - dt.timedelta(days=365)
        self.assertEqual(ids(recent), {project.contact_id, deal.contact_id})
        self.assertEqual(
            ids(recent - dt.timedelta(days=1000)),
            {project.contact_id, deal.contact_id, old.contact_id},
        )

    def test_move_person_groups(self):
        """Moving a person carries the groups which apply to organizations over
        to the new organization, like the person form"""
        industry = Group.objects.create(title="Industry", applies_to_organizations=True)
        removed = Group.objects.create(title="Removed", applies_to_organizations=True)
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        old = person.organization
        old.groups.add(industry, removed)
        new = factories.OrganizationFactory.create()
        # The new organization keeps the groups it has already
        new.groups.add(removed)
        self.client.force_login(person.primary_contact)

        response = self.client.patch(
            f"/api/contacts/people/{person.pk}/",
            {"organization": new.pk, "remove_groups": ["Removed"]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        # Through the new organization
        self.assertEqual(response.json()["groups"], ["Industry", "Removed"])
        self.assertEqual(set(new.groups.all()), {industry, removed})
        # The previous organization keeps its groups
        self.assertEqual(set(old.groups.all()), {industry, removed})

    def test_move_person_without_organization_groups(self):
        """A person without organization moving into one hands their groups
        which apply to organizations over to it, like the person form"""
        industry = Group.objects.create(title="Industry", applies_to_organizations=True)
        person = factories.PersonFactory.create(organization=None)
        person.groups.add(industry)
        organization = factories.OrganizationFactory.create()
        self.client.force_login(factories.UserFactory.create())

        response = self.client.patch(
            f"/api/contacts/people/{person.pk}/",
            {"organization": organization.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(organization.groups.all()), [industry])
        self.assertEqual(list(person.groups.all()), [])

    def test_shared_accounts_payable_email(self):
        """The accounts payable address may be the one of a person, only
        several people with it are listed"""
        organization = factories.OrganizationFactory.create(
            accounts_payable_email="Kreditoren@example.com"
        )
        person = factories.PersonFactory.create(organization=organization)
        person.emailaddresses.create(email="kreditoren@example.com")
        self.client.force_login(person.primary_contact)

        url = "/api/contacts/people/shared-email-addresses/"
        self.assertEqual(self.client.get(url).json()["items"], [])

        other = factories.PersonFactory.create(organization=organization)
        other.emailaddresses.create(email="kreditoren@example.com")
        self.assertEqual(
            [
                (row["email"], row["is_organization_email"])
                for row in self.client.get(url).json()["items"]
            ],
            [("kreditoren@example.com", False)],
        )

        # Adding it to one of the organization's people doesn't warn
        person.emailaddresses.all().delete()
        other.emailaddresses.all().delete()
        response = self.client.post(
            f"/api/contacts/people/{person.pk}/details/",
            {"email_addresses": [{"email": "kreditoren@example.com"}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_archive_outage_contact(self):
        """Archiving the last outage contact of an active site warns"""
        from workbench.hosting.models import SiteContact

        person = factories.PersonFactory.create()
        site = factories.SiteFactory.create()
        SiteContact.objects.create(site=site, person=person, role=SiteContact.OUTAGE)
        self.client.force_login(person.primary_contact)
        url = f"/api/contacts/people/{person.pk}/"

        response = self.client.patch(
            url, {"is_archived": True}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["last-outage-contact"]
        )

        # Another active outage contact takes over
        other = factories.PersonFactory.create()
        SiteContact.objects.create(site=site, person=other, role=SiteContact.OUTAGE)
        response = self.client.patch(
            url, {"is_archived": True}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_archive_recurring_invoice_contact(self):
        """Archiving the contact of a running recurring invoice warns, its
        invoices keep going to them"""
        recurring = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date.today() - dt.timedelta(days=30)
        )
        person = recurring.contact
        self.client.force_login(person.primary_contact)
        url = f"/api/contacts/people/{person.pk}/"

        response = self.client.patch(
            url, {"is_archived": True}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["archive-running"]
        )
        self.assertIn(recurring.title, response.json()["detail"][0]["msg"])

        response = self.client.patch(
            f"{url}?ignore_warnings=archive-running",
            {"is_archived": True},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_update_person(self):
        """People get a primary contact, are added to and removed from groups
        with the rules of the person form (groups which apply to organizations
        go to the organization) and archived"""
        mailing = Group.objects.create(title="Mailing")
        industry = Group.objects.create(title="Industry", applies_to_organizations=True)
        old = Group.objects.create(title="Old", is_archived=True)
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        user = factories.UserFactory.create(_short_name="xy")
        self.client.force_login(user)
        url = f"/api/contacts/people/{person.pk}/"

        def patch(data, query=""):
            return self.client.patch(
                f"{url}{query}", data, content_type="application/json"
            )

        response = patch(
            {"primary_contact": "XY", "add_groups": ["Mailing", str(industry.pk)]},
            "?dry_run=true",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["groups"], ["Industry", "Mailing"])
        self.assertEqual(list(person.groups.all()), [])

        response = patch({
            "primary_contact": "XY",
            "add_groups": ["Mailing", str(industry.pk)],
        })
        self.assertEqual(response.json()["primary_contact"], "xy")
        self.assertEqual(list(person.groups.all()), [mailing])
        self.assertEqual(list(organization.groups.all()), [industry])

        response = patch({"remove_groups": ["Mailing", "Industry"]})
        self.assertEqual(response.json()["groups"], [])
        self.assertEqual(list(organization.groups.all()), [])

        for data, loc in [
            ({"add_groups": ["Old"]}, ["body", "data", "add_groups", 0]),
            ({"add_groups": ["Nope"]}, ["body", "data", "add_groups", 0]),
            ({"primary_contact": "nobody"}, ["body", "data", "primary_contact"]),
        ]:
            response = patch(data)
            self.assertEqual(response.status_code, 422, data)
            self.assertEqual([e["loc"] for e in response.json()["detail"]], [loc])

        # Archived groups can be removed if the person is in them
        person.groups.add(old)
        response = patch({"remove_groups": ["Old"], "is_archived": True})
        self.assertEqual(response.status_code, 200, response.content)
        person.refresh_from_db()
        self.assertTrue(person.is_archived)
        self.assertEqual(list(person.groups.all()), [])
        # Archiving the last person archived the organization
        organization.refresh_from_db()
        self.assertTrue(organization.is_archived)
        patch({"is_archived": False})
        organization.refresh_from_db()
        self.assertFalse(organization.is_archived)

    def test_update_person_warnings_at_once(self):
        """The person API reports all its warnings at once, like the forms"""
        factories.PersonFactory.create(given_name="Hans", family_name="Muster")
        person = factories.PersonFactory.create(
            given_name="Peter", family_name="Muster"
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.patch(
            f"/api/contacts/people/{person.pk}/",
            {"given_name": "Hans", "salutation": "Hallo"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            {error["code"] for error in response.json()["detail"]},
            {"duplicate-name", "short-salutation"},
        )

    def test_update_person_fields(self):
        """Names, the salutation, the address and the notes of people are
        changed like in the person form, short salutations are a warning"""
        person = factories.PersonFactory.create(
            given_name="Hans", family_name="Muster", salutation="Lieber Hans"
        )
        self.client.force_login(factories.UserFactory.create())
        url = f"/api/contacts/people/{person.pk}/"

        def patch(data, query=""):
            return self.client.patch(
                f"{url}{query}", data, content_type="application/json"
            )

        response = patch({
            "given_name": " Johann ",
            "family_name": "Müller",
            "address": "Herr",
            "salutation": "Sehr geehrter Herr Müller",
            "address_on_first_name_terms": False,
            "notes": "Prefers phone calls",
        })
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["full_name"], "Johann Müller")
        self.assertEqual(data["address"], "Herr")
        self.assertEqual(data["salutation"], "Sehr geehrter Herr Müller")
        self.assertFalse(data["address_on_first_name_terms"])
        person.refresh_from_db()
        self.assertEqual(person.given_name, "Johann")
        self.assertEqual(person.notes, "Prefers phone calls")
        # The search finds the new name
        self.assertEqual([p.pk for p in Person.objects.search("Müller")], [person.pk])

        response = patch({"salutation": "Hallo"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "short-salutation")
        response = patch({"salutation": "Hallo"}, "?ignore_warnings=short-salutation")
        self.assertEqual(response.status_code, 200, response.content)

        for data, loc in [
            ({"given_name": " "}, ["body", "data", "given_name"]),
            ({"salutation": ""}, ["body", "data", "salutation"]),
            ({"family_name": "x" * 101}, ["body", "data", "family_name"]),
        ]:
            response = patch(data)
            self.assertEqual(response.status_code, 422, data)
            self.assertEqual([e["loc"] for e in response.json()["detail"]], [loc], data)
        person.refresh_from_db()
        self.assertEqual(person.full_name, "Johann Müller")

    def test_update_detail_types(self):
        """The types of email addresses and phone numbers are changed like
        those of postal addresses"""
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        phone = person.phonenumbers.create(type="Work", phone_number="+41791234567")
        self.client.force_login(factories.UserFactory.create())

        def patch(data):
            return self.client.patch(
                f"/api/contacts/people/{person.pk}/",
                data,
                content_type="application/json",
            )

        response = patch({
            "email_address_types": {email.pk: "Home"},
            "phone_number_types": {phone.pk: "Mobile"},
        })
        self.assertEqual(response.status_code, 200, response.content)
        email.refresh_from_db()
        phone.refresh_from_db()
        self.assertEqual((email.type, phone.type), ("Home", "Mobile"))

        response = patch({
            "remove_email_addresses": ["hans@example.com"],
            "email_address_types": {email.pk: "Work"},
            "phone_number_types": {0: "Work"},
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [
                ["body", "data", "email_address_types", email.pk],
                ["body", "data", "phone_number_types", 0],
            ],
        )

    def test_detail_positions(self):
        """Details are returned in their order with their position, which
        is changed when updating the person or a detail and given when
        adding details (new ones go at the end by default)"""
        person = factories.PersonFactory.create()
        work = person.phonenumbers.create(type="Work", phone_number="+41445551201")
        mobile = person.phonenumbers.create(type="Mobile", phone_number="+41795551202")
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        other = factories.PersonFactory.create().phonenumbers.create(
            type="Work", phone_number="+41445551299"
        )
        self.client.force_login(factories.UserFactory.create())
        url = f"/api/contacts/people/{person.pk}/"

        def phones(response):
            self.assertEqual(response.status_code, 200, response.content)
            return [
                (detail["value"], detail["position"])
                for detail in response.json()["phone_numbers"]
            ]

        self.assertEqual(
            phones(self.client.get(url)),
            [("+41445551201", 1), ("+41795551202", 2)],
        )

        response = self.client.patch(
            url,
            {"phone_number_positions": {mobile.pk: 1}},
            content_type="application/json",
        )
        self.assertEqual(phones(response), [("+41795551202", 1), ("+41445551201", 2)])

        response = self.client.patch(
            f"{url}phone-numbers/{work.pk}/",
            {"position": 1},
            content_type="application/json",
        )
        self.assertEqual(phones(response), [("+41445551201", 1), ("+41795551202", 2)])

        response = self.client.post(
            f"{url}details/",
            {
                "phone_numbers": [
                    {"phone_number": "+41795551203", "position": 1},
                    {"phone_number": "+41795551204"},
                ]
            },
            content_type="application/json",
        )
        self.assertEqual(
            phones(response),
            [
                ("+41795551203", 1),
                ("+41445551201", 2),
                ("+41795551202", 3),
                ("+41795551204", 4),
            ],
        )

        response = self.client.patch(
            url,
            {
                "phone_number_positions": {other.pk: 1, mobile.pk: 0},
                "email_address_positions": {email.pk: 2},
                "remove_phone_numbers": ["+41445551201"],
                "postal_address_positions": {work.pk: 1},
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [
                ["body", "data", "phone_number_positions", other.pk],
                ["body", "data", "phone_number_positions", mobile.pk],
                ["body", "data", "postal_address_positions", work.pk],
            ],
        )
        response = self.client.patch(
            url,
            {
                "remove_phone_numbers": ["+41445551201"],
                "phone_number_positions": {work.pk: 1},
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "phone_number_positions", work.pk]],
        )

    def test_several_positions_at_once(self):
        """Several details moved in one update end up in the order given"""
        person = factories.PersonFactory.create()
        _a, b, c = (
            person.emailaddresses.create(type="Work", email=f"{name}@example.com")
            for name in "abc"
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.patch(
            f"/api/contacts/people/{person.pk}/",
            {"email_address_positions": {c.pk: 1, b.pk: 2}},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [detail["value"] for detail in response.json()["email_addresses"]],
            ["c@example.com", "b@example.com", "a@example.com"],
        )
        self.assertEqual(
            list(person.emailaddresses.values_list("position", flat=True)),
            [1, 2, 3],
        )

    def test_null_position(self):
        """A detail's position can't be emptied, null is refused"""
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        self.client.force_login(factories.UserFactory.create())
        response = self.client.patch(
            f"/api/contacts/people/{person.pk}/email-addresses/{email.pk}/",
            {"position": None},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["body", "data", "position"],
                    "msg": "This field cannot be null.",
                    "code": "null",
                }
            ],
        )

    def test_change_postal_address(self):
        """A postal address of a person is changed, fields which aren't given
        stay"""
        person = factories.PersonFactory.create()
        address = person.postaladdresses.create(
            type="Work", street="Altweg", postal_code="8000", city="Zürich"
        )
        other = factories.PersonFactory.create().postaladdresses.create(
            type="Work", street="Weg", postal_code="8000", city="Zürich"
        )
        self.client.force_login(factories.UserFactory.create())

        def patch(pk, data):
            return self.client.patch(
                f"/api/contacts/people/{person.pk}/postal-addresses/{pk}/",
                data,
                content_type="application/json",
            )

        response = patch(
            address.pk, {"street": "Neuweg", "house_number": "2", "type": "Home"}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["postal_addresses"][0]["value"],
            f"{person.full_name}\nNeuweg 2\n8000 Zürich",
        )
        address.refresh_from_db()
        self.assertEqual((address.street, address.city), ("Neuweg", "Zürich"))
        self.assertEqual(address.type, "Home")
        self.assertEqual([p.pk for p in Person.objects.search("Neuweg")], [person.pk])

        self.assertEqual(patch(other.pk, {"city": "Bern"}).status_code, 404)
        response = patch(address.pk, {"postal_code": "", "country": "XX"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            {tuple(e["loc"]) for e in response.json()["detail"]},
            {("body", "data", "postal_code"), ("body", "data", "country")},
        )

    def test_central_details_and_duplicates(self):
        """The central phone number and email address of the person's
        organization and another detail of the same person are errors, when
        adding and when changing details"""
        organization = factories.OrganizationFactory.create(
            email="info@example.com", phone_number="+41441111111"
        )
        person = factories.PersonFactory.create(organization=organization)
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        phone = person.phonenumbers.create(type="Work", phone_number="+41441234567")
        person.phonenumbers.create(type="Mobile", phone_number="+41791234567")
        self.client.force_login(factories.UserFactory.create())
        base = f"/api/contacts/people/{person.pk}"

        def errors(response):
            self.assertEqual(response.status_code, 422, response.content)
            return [error.get("code") for error in response.json()["detail"]]

        for path, data in [
            (f"phone-numbers/{phone.pk}/", {"phone_number": "044 111 11 11"}),
            (f"phone-numbers/{phone.pk}/", {"phone_number": "079 123 45 67"}),
            (
                f"email-addresses/{email.pk}/?ignore_warnings=email-in-use",
                {"email": "Info@example.com"},
            ),
        ]:
            with self.subTest(path=path, data=data):
                response = self.client.patch(
                    f"{base}/{path}",
                    data,
                    content_type="application/json",
                )
                self.assertEqual(errors(response), [None])

        response = self.client.post(
            f"{base}/details/?ignore_warnings=email-in-use",
            {"email_addresses": [{"email": "info@example.com"}]},
            content_type="application/json",
        )
        self.assertEqual(errors(response), [None])

        # The accounts payable address may be the one of a person
        organization.accounts_payable_email = "invoices@example.com"
        organization.save()
        response = self.client.post(
            f"{base}/details/?ignore_warnings=email-in-use",
            {"email_addresses": [{"email": "Invoices@example.com"}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_central_details_remove_copies(self):
        """Setting central details removes the people's copies, the answer
        lists them (the web's message is dropped in the API)"""
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        person.emailaddresses.create(type="Work", email="info@example.com")
        self.client.force_login(factories.UserFactory.create())
        url = f"/api/contacts/organizations/{organization.pk}/"

        response = self.client.patch(
            url, {"email": "info@example.com"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        [removed] = response.json()["removed_from_people"]
        self.assertEqual(removed["person"]["id"], person.pk)
        self.assertEqual(removed["detail"], "info@example.com")
        self.assertFalse(person.emailaddresses.exists())

        # Not the accounts payable address, people don't show it
        person.emailaddresses.create(type="Work", email="hans@example.com")
        response = self.client.patch(
            url,
            {"accounts_payable_email": "hans@example.com"},
            content_type="application/json",
        )
        self.assertEqual(response.json()["removed_from_people"], [])
        self.assertTrue(person.emailaddresses.exists())

        response = self.client.patch(
            url, {"notes": "Reception"}, content_type="application/json"
        )
        self.assertEqual(response.json()["removed_from_people"], [])

    def test_central_phone_number_written_differently(self):
        """The central phone number written in another notation is an error
        when adding people and details too"""
        organization = factories.OrganizationFactory.create(phone_number="+41445551201")
        person = factories.PersonFactory.create(organization=organization)
        self.client.force_login(factories.UserFactory.create())

        for path, data in [
            (
                f"/api/contacts/people/{person.pk}/details/",
                {"phone_numbers": [{"phone_number": "+41 44 555 12 01"}]},
            ),
            (
                "/api/contacts/people/",
                {
                    "given_name": "Hans",
                    "family_name": "Muster",
                    "salutation": "Lieber Hans",
                    "organization": organization.pk,
                    "phone_numbers": [{"phone_number": "+41 44 555 12 01"}],
                },
            ),
        ]:
            with self.subTest(path=path):
                response = self.client.post(path, data, content_type="application/json")
                self.assertEqual(response.status_code, 422, response.content)
                self.assertIn(
                    "The central phone number", response.json()["detail"][0]["msg"]
                )

    def test_organization_postal_address_unknown(self):
        """An address which isn't one of the organization's is an error of
        the field, not a 404 (the organization exists)"""
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        other = factories.PersonFactory.create().postaladdresses.create(
            street="Musterweg", postal_code="8000", city="Zürich"
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            f"/api/contacts/organizations/{organization.pk}/postal-address/",
            {"address": other.pk, "people": [person.pk], "house_number": "1"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "address"]],
        )

    def test_change_email_address_and_phone_number(self):
        """Email addresses and phone numbers are changed with the forms of
        the person form's formsets: phone numbers are normalized, types keep
        the suggested spelling"""
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        phone = person.phonenumbers.create(type="Work", phone_number="+41441234567")
        other = factories.PersonFactory.create().emailaddresses.create(
            email="other@example.com"
        )
        self.client.force_login(factories.UserFactory.create())

        def patch(path, data, *, dry_run=False):
            return self.client.patch(
                f"/api/contacts/people/{person.pk}/{path}/"
                + ("?dry_run=true" if dry_run else ""),
                data,
                content_type="application/json",
            )

        response = patch(
            f"email-addresses/{email.pk}", {"email": " hans.muster@example.com "}
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["email_addresses"],
            [
                {
                    "id": email.pk,
                    "type": "Work",
                    "value": "hans.muster@example.com",
                    "position": 1,
                }
            ],
        )
        self.assertEqual(
            [p.pk for p in Person.objects.search("hans.muster@example.com")],
            [person.pk],
        )

        response = patch(
            f"phone-numbers/{phone.pk}",
            {"type": "mobile", "phone_number": "079 123 45 67"},
            dry_run=True,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            response.json()["phone_numbers"],
            [
                {
                    "id": phone.pk,
                    "type": "Mobile",
                    "value": "+41791234567",
                    "position": 1,
                }
            ],
        )
        phone.refresh_from_db()
        self.assertEqual((phone.type, phone.phone_number), ("Work", "+41441234567"))

        response = patch(f"phone-numbers/{phone.pk}", {"phone_number": "079 123"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "phone_number"]],
        )
        response = patch(f"email-addresses/{email.pk}", {"email": "no", "type": ""})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            {tuple(e["loc"]) for e in response.json()["detail"]},
            {("body", "data", "email"), ("body", "data", "type")},
        )
        response = patch(f"email-addresses/{email.pk}", {"person": 1})
        self.assertEqual(response.status_code, 422)

        self.assertEqual(
            patch(f"email-addresses/{other.pk}", {"type": "Home"}).status_code, 404
        )
        # The ID of an email address may be the ID of a phone number too, use
        # the phone number of another person
        other_phone = other.person.phonenumbers.create(phone_number="+41441234568")
        self.assertEqual(
            patch(f"phone-numbers/{other_phone.pk}", {"type": "Home"}).status_code,
            404,
        )

    def test_change_email_address_in_use(self):
        """An email address another person or an organization (centrally or
        for accounts payable) uses already is a warning, also when changing an
        address"""
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        other = factories.PersonFactory.create()
        other.emailaddresses.create(type="Work", email="other@example.com")
        factories.OrganizationFactory.create(
            email="info@example.com", accounts_payable_email="ap@example.com"
        )
        self.client.force_login(factories.UserFactory.create())
        url = f"/api/contacts/people/{person.pk}/email-addresses/{email.pk}/"

        def patch(data, query=""):
            return self.client.patch(url + query, data, content_type="application/json")

        for value in ["Other@example.com", "info@example.com", "AP@example.com"]:
            with self.subTest(value=value):
                response = patch({"email": value})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(
                    [e.get("code") for e in response.json()["detail"]],
                    ["email-in-use"],
                )

        response = patch(
            {"email": "other@example.com"}, "?ignore_warnings=email-in-use"
        )
        self.assertEqual(response.status_code, 200, response.content)
        email.refresh_from_db()
        self.assertEqual(email.email, "other@example.com")

        # Shared addresses which don't change don't warn
        response = patch({"type": "Home"})
        self.assertEqual(response.status_code, 200, response.content)

        # Another address of the same person is an error, not a warning
        person.emailaddresses.create(type="Home", email="hans@example.org")
        response = patch({"email": "Hans@example.org"}, "?ignore_warnings=email-in-use")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["msg"],
            f"{person} has this email address already.",
        )

    def test_remove_details(self):
        """Email addresses, phone numbers and postal addresses are removed by
        their ID, the person stays"""
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(email="hans@example.com")
        phone = person.phonenumbers.create(phone_number="+41441234567")
        address = person.postaladdresses.create(
            street="Musterweg", house_number="1", postal_code="8000", city="Zürich"
        )
        other_person = factories.PersonFactory.create()
        other = other_person.phonenumbers.create(phone_number="+41791234567")
        other_address = other_person.postaladdresses.create(
            street="Beispielstrasse", house_number="2", postal_code="3000", city="Bern"
        )
        person.save()
        self.client.force_login(factories.UserFactory.create())

        def delete(path, *, dry_run=False):
            return self.client.delete(
                f"/api/contacts/people/{person.pk}/{path}/"
                + ("?dry_run=true" if dry_run else "")
            )

        response = delete(f"email-addresses/{email.pk}", dry_run=True)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["email_addresses"], [])
        self.assertEqual(person.emailaddresses.count(), 1)

        self.assertEqual(delete(f"phone-numbers/{other.pk}").status_code, 404)
        self.assertEqual(
            delete(f"postal-addresses/{other_address.pk}").status_code, 404
        )

        for path in [
            f"email-addresses/{email.pk}",
            f"phone-numbers/{phone.pk}",
            f"postal-addresses/{address.pk}",
        ]:
            response = delete(path)
            self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(
            (data["email_addresses"], data["phone_numbers"], data["postal_addresses"]),
            ([], [], []),
        )
        self.assertTrue(Person.objects.filter(pk=person.pk).exists())
        self.assertEqual(Person.objects.search("Musterweg").count(), 0)
        self.assertEqual(other.person.phonenumbers.count(), 1)

    def test_rename_duplicates(self):
        """Renaming people and organizations to the name of someone else is a
        warning, like creating them"""
        factories.PersonFactory.create(given_name="Hans", family_name="Muster")
        factories.OrganizationFactory.create(name="Beispiel AG")
        person = factories.PersonFactory.create(given_name="Hans", family_name="M")
        organization = factories.OrganizationFactory.create(name="Beispiel")
        self.client.force_login(factories.UserFactory.create())

        def patch(url, data, query=""):
            return self.client.patch(
                f"{url}{query}", data, content_type="application/json"
            )

        for url, data in [
            (f"/api/contacts/people/{person.pk}/", {"family_name": "muster"}),
            (
                f"/api/contacts/organizations/{organization.pk}/",
                {"name": "beispiel ag"},
            ),
        ]:
            response = patch(url, data)
            self.assertEqual(response.status_code, 422, url)
            self.assertEqual(response.json()["detail"][0]["code"], "duplicate-name")
            response = patch(url, data, "?ignore_warnings=duplicate-name")
            self.assertEqual(response.status_code, 200, response.content)
            # Unchanged names aren't checked again
            self.assertEqual(patch(url, data).status_code, 200)

    def test_rename_and_archive_organization_warnings(self):
        """Renaming and archiving an organization names all warnings at once"""
        factories.OrganizationFactory.create(name="Beispiel AG")
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(name="Muster GmbH")
        )
        self.client.force_login(factories.UserFactory.create())
        url = f"/api/contacts/organizations/{person.organization.pk}/"
        data = {"name": "Beispiel AG", "is_archived": True}
        response = self.client.patch(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            sorted(error["code"] for error in response.json()["detail"]),
            ["archive-people", "duplicate-name"],
        )
        person.organization.refresh_from_db()
        self.assertEqual(person.organization.name, "Muster GmbH")
        self.assertFalse(person.organization.is_archived)

        response = self.client.patch(
            f"{url}?ignore_warnings=duplicate-name&ignore_warnings=archive-people",
            data,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_rename_to_archived_namesakes(self):
        """Renaming to the name of an archived person or organization warns
        too, like creating them: rather unarchive it"""
        factories.PersonFactory.create(
            given_name="Hans", family_name="Muster", is_archived=True
        )
        factories.OrganizationFactory.create(name="Beispiel AG", is_archived=True)
        person = factories.PersonFactory.create(given_name="Hans", family_name="M")
        organization = factories.OrganizationFactory.create(name="Beispiel")
        self.client.force_login(factories.UserFactory.create())
        for url, data in [
            (f"/api/contacts/people/{person.pk}/", {"family_name": "Muster"}),
            (
                f"/api/contacts/organizations/{organization.pk}/",
                {"name": "Beispiel AG"},
            ),
        ]:
            with self.subTest(url=url):
                response = self.client.patch(url, data, content_type="application/json")
                self.assertEqual(response.status_code, 422, response.content)
                (error,) = response.json()["detail"]
                self.assertEqual(error["code"], "duplicate-name")
                self.assertIn("archived", error["msg"])

    def test_organization_primary_contact_who_left(self):
        """The web form gives organizations active primary contacts, also in
        crafted requests (the API accepts users who left, like for people)"""
        old = factories.UserFactory.create(_short_name="old", is_active=False)
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.post(
            "/contacts/organizations/create/",
            {"name": "Beispiel AG", "primary_contact": old.pk},
        )
        self.assertContains(response, "Select a valid choice.")
        self.assertFalse(Organization.objects.exists())

    def test_create_organization(self):
        """Organizations are created with the organization form, duplicate
        names are rejected unless they are allowed"""
        industry = Group.objects.create(title="Industry", applies_to_organizations=True)
        Group.objects.create(title="Old", is_archived=True)
        factories.OrganizationFactory.create(name="Beispiel AG")
        factories.OrganizationFactory.create(name="Alt AG", is_archived=True)
        user = factories.UserFactory.create(_short_name="xy")
        self.client.force_login(user)

        def post(data, query=""):
            return self.client.post(
                f"/api/contacts/organizations/{query}",
                data,
                content_type="application/json",
            )

        data = {
            "name": "Neu AG",
            "email": "info@example.com",
            "phone_number": "044 123 45 67",
            "notes": "Found at a conference",
            "groups": ["Industry"],
        }
        response = post(data, "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.json()["id"])
        self.assertFalse(Organization.objects.filter(name="Neu AG").exists())

        response = post(data)
        self.assertEqual(response.status_code, 200, response.content)
        organization = Organization.objects.get(pk=response.json()["id"])
        self.assertEqual(organization.primary_contact, user)
        self.assertEqual(organization.phone_number, "+41441234567")
        self.assertEqual(list(organization.groups.all()), [industry])

        for data, loc in [
            ({"name": "beispiel ag"}, ["body", "data"]),
            ({"name": "Alt AG"}, ["body", "data"]),
            ({"name": "X", "groups": ["Old"]}, ["body", "data", "groups", 0]),
            ({"name": "X", "email": "nope"}, ["body", "data", "email"]),
            (
                {"name": "X", "primary_contact": "nobody"},
                ["body", "data", "primary_contact"],
            ),
            ({"name": " "}, ["body", "data", "name"]),
        ]:
            response = post(data)
            self.assertEqual(response.status_code, 422, data)
            self.assertEqual([e["loc"] for e in response.json()["detail"]], [loc], data)
        response = post({"name": "beispiel ag"}, "?allow_duplicates=true")
        self.assertEqual(response.status_code, 200, response.content)

    def test_update_organization(self):
        """Organizations get a new name, notes, billing address and groups"""
        industry = Group.objects.create(title="Industry", applies_to_organizations=True)
        old = Group.objects.create(title="Old", is_archived=True)
        organization = factories.OrganizationFactory.create(name="Beispiel")
        person = factories.PersonFactory.create(organization=organization)
        self.client.force_login(factories.UserFactory.create())
        url = f"/api/contacts/organizations/{organization.pk}/"

        def patch(data):
            return self.client.patch(url, data, content_type="application/json")

        response = patch({
            "name": "Beispiel AG ",
            "is_private_person": False,
            "notes": "Customer since 2010",
            "default_billing_address": "Beispiel AG\nKreditoren\n8000 Zürich",
            "add_groups": ["Industry"],
        })
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["name"], "Beispiel AG")
        self.assertEqual(data["notes"], "Customer since 2010")
        self.assertEqual(
            data["default_billing_address"], "Beispiel AG\nKreditoren\n8000 Zürich"
        )
        self.assertEqual(data["groups"], ["Industry"])
        # The search texts of people contain the organization's name
        self.assertEqual(
            [p.pk for p in Person.objects.search("Beispiel AG")], [person.pk]
        )

        organization.groups.add(old)
        response = patch({"remove_groups": [str(industry.pk), "Old"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["groups"], [])

        for data, loc in [
            ({"name": ""}, ["body", "data", "name"]),
            ({"add_groups": ["Old"]}, ["body", "data", "add_groups", 0]),
            ({"remove_groups": ["Nope"]}, ["body", "data", "remove_groups", 0]),
        ]:
            response = patch(data)
            self.assertEqual(response.status_code, 422, data)
            self.assertEqual([e["loc"] for e in response.json()["detail"]], [loc], data)

    def test_groups(self):
        """Groups are listed with their members, created and changed with the
        form of the web interface; titles are unique"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        mailing = Group.objects.create(title="Mailing")
        person.groups.add(mailing)
        Group.objects.create(title="Old", is_archived=True)
        self.client.force_login(factories.UserFactory.create())

        data = self.client.get("/api/contacts/groups/").json()
        self.assertEqual(
            [(g["title"], g["people_count"]) for g in data["items"]], [("Mailing", 1)]
        )
        data = self.client.get(
            "/api/contacts/groups/", {"include_archived": True}
        ).json()
        self.assertEqual([g["title"] for g in data["items"]], ["Mailing", "Old"])

        def send(method, path, data, query=""):
            return getattr(self.client, method)(
                f"/api/contacts/groups/{path}{query}",
                data,
                content_type="application/json",
            )

        response = send("post", "", {"title": "Christmas"}, "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Group.objects.filter(title="Christmas").exists())
        response = send("post", "", {"title": "Christmas"})
        christmas = Group.objects.get(title="Christmas")
        self.assertEqual(response.json()["id"], christmas.pk)

        response = send("post", "", {"title": "christmas"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]], [["body", "data", "title"]]
        )

        # Like the form: groups which start to apply to organizations move
        # their people's memberships to the organizations
        response = send("patch", f"{mailing.pk}/", {"applies_to_organizations": True})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(list(person.organization.groups.all()), [mailing])
        # null isn't yes or no
        response = send("patch", f"{mailing.pk}/", {"applies_to_organizations": None})
        self.assertEqual(response.status_code, 422)
        response = send("patch", f"{mailing.pk}/", {"is_archived": True})
        self.assertTrue(response.json()["is_archived"])
        response = send("patch", f"{mailing.pk}/", {"title": "Christmas"})
        self.assertEqual(response.status_code, 422)

    def test_update_primary_contact_takes_over_organization(self):
        """The new primary contact of a person replaces the inactive one of
        their organization"""
        former = factories.UserFactory.create(is_active=False)
        organization = factories.OrganizationFactory.create(primary_contact=former)
        person = factories.PersonFactory.create(
            organization=organization, primary_contact=former
        )
        user = factories.UserFactory.create(_short_name="new")
        self.client.force_login(user)
        url = f"/api/contacts/people/{person.pk}/"

        response = self.client.patch(
            f"{url}?dry_run=true",
            {"primary_contact": "new"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        organization.refresh_from_db()
        self.assertEqual(organization.primary_contact, former)

        response = self.client.patch(
            url, {"primary_contact": "new"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        organization.refresh_from_db()
        self.assertEqual(organization.primary_contact, user)

    def test_unchanged_inactive_primary_contact(self):
        """The primary contact who left can be sent back unchanged, like
        the forms keep them, but not set"""
        former = factories.UserFactory.create(_short_name="old", is_active=False)
        organization = factories.OrganizationFactory.create(primary_contact=former)
        person = factories.PersonFactory.create(
            organization=organization, primary_contact=former
        )
        other = factories.OrganizationFactory.create()
        self.client.force_login(factories.UserFactory.create())
        for url in [
            f"/api/contacts/organizations/{organization.pk}/",
            f"/api/contacts/people/{person.pk}/",
        ]:
            with self.subTest(url=url):
                data = self.client.get(url).json()
                response = self.client.patch(
                    url,
                    {"primary_contact": data["primary_contact"]},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)
        response = self.client.patch(
            f"/api/contacts/organizations/{other.pk}/",
            {"primary_contact": "old"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)

    def test_create_person_primary_contact_takes_over_organization(self):
        """The primary contact of a new person replaces the inactive one of
        their organization, not the user creating the person"""
        former = factories.UserFactory.create(is_active=False)
        organization = factories.OrganizationFactory.create(primary_contact=former)
        other = factories.UserFactory.create(_short_name="other")
        self.client.force_login(factories.UserFactory.create())

        response = self.client.post(
            "/api/contacts/people/",
            {
                "given_name": "Hans",
                "family_name": "Muster",
                "address": "Herr",
                "salutation": "Lieber Hans",
                "organization": organization.pk,
                "primary_contact": "other",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        organization.refresh_from_db()
        self.assertEqual(organization.primary_contact, other)

    def test_create_person_primary_contact_left(self):
        """The user creating the person is never its primary contact, not even
        for a moment: they don't take over the organization, and the audit log
        (which excludes the person from the outreach) has who left"""
        former = factories.UserFactory.create(is_active=False)
        left = factories.UserFactory.create(is_active=False, _short_name="left")
        organization = factories.OrganizationFactory.create(primary_contact=former)
        self.client.force_login(factories.UserFactory.create())

        for data, primary_contact in [
            ({"organization": organization.pk}, former),
            ({"new_organization": "Beispiel AG"}, left),
        ]:
            with self.subTest(data=data):
                response = self.client.post(
                    "/api/contacts/people/?ignore_warnings=primary-contact-left"
                    "&allow_duplicates=true",
                    {
                        "given_name": "Hans",
                        "family_name": "Muster",
                        "address": "Herr",
                        "salutation": "Lieber Hans",
                        "primary_contact": "left",
                        **data,
                    },
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)
                person = Person.objects.get(pk=response.json()["id"])
                self.assertEqual(person.primary_contact, left)
                self.assertEqual(person.organization.primary_contact, primary_contact)
                created = LoggedAction.objects.get(
                    table_name="contacts_person",
                    action="I",
                    row_data__id=str(person.pk),
                )
                self.assertEqual(created.row_data["primary_contact_id"], str(left.pk))

    def test_create_person_anonymized_primary_contact(self):
        """Anonymized users can't become primary contacts, those who left
        can"""
        anonymized = factories.UserFactory.create(
            is_active=False, anonymized_on=dt.date.today(), _short_name=""
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/api/contacts/people/",
            {
                "given_name": "Hans",
                "family_name": "Muster",
                "address": "Herr",
                "salutation": "Lieber Hans",
                "primary_contact": f"#{anonymized.pk}",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "primary_contact"]
        )

    def test_create_organization_primary_contact_who_left(self):
        """Organizations are created with primary contacts who left like
        people, anonymized users are refused"""
        former = factories.UserFactory.create(_short_name="old", is_active=False)
        anonymized = factories.UserFactory.create(
            is_active=False, anonymized_on=dt.date.today(), _short_name=""
        )
        self.client.force_login(factories.UserFactory.create())

        def create(name, primary_contact):
            return self.client.post(
                "/api/contacts/organizations/",
                {"name": name, "primary_contact": primary_contact},
                content_type="application/json",
            )

        response = create("Beispiel AG", "old")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            Organization.objects.get(name="Beispiel AG").primary_contact, former
        )
        response = create("Muster GmbH", f"#{anonymized.pk}")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "primary_contact"]
        )

    def test_reassign_newer_deal(self):
        """The newer of the person's own project and deal wins"""
        former = factories.UserFactory.create(_short_name="old", is_active=False)
        lead = factories.UserFactory.create(_short_name="lead")
        person = factories.PersonFactory.create(primary_contact=former)
        project = factories.ProjectFactory.create(contact=person, owned_by=lead)
        Project.objects.filter(pk=project.pk).update(
            created_at=timezone.now() - dt.timedelta(days=200)
        )
        factories.DealFactory.create(
            contact=person, owned_by=factories.UserFactory.create(_short_name="new")
        )
        self.client.force_login(lead)
        [row] = self.client.get("/api/contacts/people/reassign/").json()["items"]
        self.assertEqual(
            (row["suggestion"]["short_name"], row["suggestion"]["source"]),
            ("new", "deal"),
        )

    def test_reassign_since_needs_suggested(self):
        """The date only limits suggestions, without them everyone would be
        reassigned"""
        former = factories.UserFactory.create(_short_name="old", is_active=False)
        to = factories.UserFactory.create(_short_name="new")
        person = factories.PersonFactory.create(primary_contact=former)
        self.client.force_login(to)
        response = self.client.post(
            "/api/contacts/people/reassign/",
            {"from": "old", "to": "new", "since": "2026-12-01"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [error["loc"][-1] for error in response.json()["detail"]], ["since"]
        )
        person.refresh_from_db()
        self.assertEqual(person.primary_contact, former)

    def test_create_organization_zero(self):
        """The ID 0 isn't the same as no organization"""
        self.client.force_login(factories.UserFactory.create())
        for extra in [{}, {"new_organization": "Beispiel AG"}]:
            with self.subTest(extra=extra):
                response = self.client.post(
                    "/api/contacts/people/",
                    {
                        "given_name": "Hans",
                        "family_name": "Muster",
                        "address": "Herr",
                        "salutation": "Lieber Hans",
                        "organization": 0,
                        **extra,
                    },
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422, response.content)
        self.assertFalse(Person.objects.filter(family_name="Muster").exists())

    def test_reassign(self):
        """People of users who left get suggestions from their projects and
        deals (as their contact first, then of their organization) and are
        reassigned in bulk"""
        former = factories.UserFactory.create(_short_name="old", is_active=False)
        lead = factories.UserFactory.create(_short_name="lead")
        other = factories.UserFactory.create(_short_name="other")
        organization = factories.OrganizationFactory.create(primary_contact=former)
        contact = factories.PersonFactory.create(
            given_name="Contact", organization=organization, primary_contact=former
        )
        factories.PersonFactory.create(
            given_name="Colleague", organization=organization, primary_contact=former
        )
        dealt = factories.PersonFactory.create(
            given_name="Dealt", primary_contact=former
        )
        lonely = factories.PersonFactory.create(
            given_name="Lonely", primary_contact=former
        )
        factories.PersonFactory.create(given_name="Fine", primary_contact=lead)
        factories.ProjectFactory.create(
            customer=organization, contact=contact, owned_by=lead
        )
        factories.DealFactory.create(contact=dealt, owned_by=other)
        old_project = factories.ProjectFactory.create(contact=lonely, owned_by=lead)
        Project.objects.filter(pk=old_project.pk).update(
            created_at=timezone.now() - dt.timedelta(days=2000)
        )
        self.client.force_login(lead)

        def suggestions(**params):
            data = self.client.get("/api/contacts/people/reassign/", params).json()
            return {
                row["person"]["full_name"].split()[0]: (
                    row["suggestion"]["short_name"],
                    row["suggestion"]["source"],
                )
                if row["suggestion"]
                else None
                for row in data["items"]
            }

        self.assertEqual(
            suggestions(),
            {
                "Contact": ("lead", "project"),
                "Colleague": ("lead", "organization_project"),
                "Dealt": ("other", "deal"),
                "Lonely": ("lead", "project"),
            },
        )
        since = (dt.date.today() - dt.timedelta(days=365)).isoformat()
        self.assertEqual(suggestions(since=since)["Lonely"], None)

        def reassign(data, query=""):
            return self.client.post(
                f"/api/contacts/people/reassign/{query}",
                data,
                content_type="application/json",
            )

        response = reassign(
            {"from": "old", "suggested": True, "since": since}, "?dry_run=true"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(response.json()["changes"]), 3)
        contact.refresh_from_db()
        self.assertEqual(contact.primary_contact, former)

        response = reassign({"from": "old", "suggested": True, "since": since})
        self.assertEqual(
            {(c["full_name"].split()[0], c["to"]) for c in response.json()["changes"]},
            {("Contact", "lead"), ("Colleague", "lead"), ("Dealt", "other")},
        )
        lonely.refresh_from_db()
        self.assertEqual(lonely.primary_contact, former)
        # The organization's inactive primary contact is replaced too
        organization.refresh_from_db()
        self.assertEqual(organization.primary_contact, lead)

        # Without from, the suggestions apply to everyone whose primary
        # contact isn't active anymore
        response = reassign({"suggested": True}, "?dry_run=true")
        self.assertEqual(len(response.json()["changes"]), 1)

        response = reassign({"from": "old", "to": "other"})
        self.assertEqual(len(response.json()["changes"]), 1)
        lonely.refresh_from_db()
        self.assertEqual(lonely.primary_contact, other)

        # Only to active users, and either to someone or to the suggestions
        for data in [{"from": "lead", "to": "old"}, {"from": "lead"}, {"to": "lead"}]:
            self.assertEqual(reassign(data).status_code, 422, data)

    def test_merge(self):
        """Duplicates are merged into the person to keep"""
        keep = factories.PersonFactory.create(given_name="Carmen")
        duplicate = factories.PersonFactory.create(given_name="Duplicate")
        project = factories.ProjectFactory.create(contact=duplicate)
        duplicate.emailaddresses.create(email="carmen@example.com")
        self.client.force_login(keep.primary_contact)
        url = f"/api/contacts/people/{duplicate.pk}/merge/"

        response = self.client.post(
            url + "?dry_run=true", {"into": keep.pk}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["email_addresses"][0]["value"], "carmen@example.com"
        )
        self.assertTrue(Person.objects.filter(pk=duplicate.pk).exists())

        for into in [duplicate.pk, 0]:
            response = self.client.post(
                url, {"into": into}, content_type="application/json"
            )
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["detail"][0]["loc"][-1], "into")

        response = self.client.post(
            url, {"into": keep.pk}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], keep.pk)
        self.assertFalse(Person.objects.filter(pk=duplicate.pk).exists())
        project.refresh_from_db()
        self.assertEqual(project.contact, keep)

    def test_detail(self):
        """Organizations and people with their contact details"""
        person = factories.PersonFactory.create(
            given_name="Hans",
            family_name="Muster",
            organization=factories.OrganizationFactory.create(),
        )
        person.emailaddresses.create(type="work", email="hans@example.com")
        person.phonenumbers.create(phone_number="+41 44 123 45 67")
        self.client.force_login(factories.UserFactory.create())

        data = self.client.get(
            f"/api/contacts/organizations/{person.organization_id}/"
        ).json()
        self.assertEqual(data["name"], person.organization.name)
        self.assertEqual(
            data["people"],
            [
                {
                    "id": person.pk,
                    "url": f"http://testserver{person.get_absolute_url()}",
                    "full_name": "Hans Muster",
                    "is_archived": False,
                }
            ],
        )

        data = self.client.get(f"/api/contacts/people/{person.pk}/").json()
        self.assertEqual(data["full_name"], "Hans Muster")
        self.assertEqual(data["organization"]["id"], person.organization_id)
        self.assertEqual(
            data["email_addresses"],
            [{"id": ANY, "type": "Work", "value": "hans@example.com", "position": 1}],
        )
        self.assertEqual(data["phone_numbers"][0]["value"], "+41 44 123 45 67")
        self.assertEqual(data["url"], f"http://testserver{person.get_absolute_url()}")

        self.assertEqual(self.client.get("/api/contacts/people/0/").status_code, 404)

    def test_duplicate_details_in_one_request(self):
        """Email addresses and phone numbers listed twice are rejected"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)
        details = {
            "email_addresses": [
                {"email": "hans@example.com"},
                {"email": "HANS@example.com"},
            ],
            "phone_numbers": [
                {"phone_number": "044 111 22 33"},
                {"phone_number": "+41 44 111 22 33"},
            ],
        }
        for url, data in [
            (
                "/api/contacts/people/",
                {
                    "given_name": "Hans",
                    "family_name": "Muster",
                    "salutation": "Lieber Hans",
                }
                | details,
            ),
            (f"/api/contacts/people/{person.pk}/details/", details),
        ]:
            with self.subTest(url=url):
                response = self.client.post(url, data, content_type="application/json")
                self.assertEqual(response.status_code, 422)
                self.assertEqual(
                    [error["loc"][2:] for error in response.json()["detail"]],
                    [
                        ["email_addresses", 1, "email"],
                        ["phone_numbers", 1, "phone_number"],
                    ],
                )

    def test_create_duplicates_with_whitespace(self):
        """Duplicates are found however the names are padded, and new
        organizations named like existing ones (also archived) aren't
        created"""
        self.client.force_login(factories.UserFactory.create())
        factories.PersonFactory.create(given_name="Hans", family_name="Muster")
        factories.OrganizationFactory.create(name="Beispiel AG")
        factories.OrganizationFactory.create(name="Alte AG", is_archived=True)

        def create(data):
            return self.client.post(
                "/api/contacts/people/?dry_run=true",
                {
                    "given_name": "Anna",
                    "family_name": "Muster",
                    "address": "Frau",
                    "salutation": "Liebe Anna",
                }
                | data,
                content_type="application/json",
            )

        self.assertEqual(create({}).status_code, 200)
        self.assertEqual(create({"given_name": "Hans "}).status_code, 422)
        self.assertEqual(create({"new_organization": "Beispiel AG "}).status_code, 422)
        response = create({"new_organization": "alte ag"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("Unarchive", response.content.decode())

        response = self.client.post(
            "/api/contacts/people/",
            {
                "given_name": "Anna",
                "family_name": "Muster",
                "address": "Frau",
                "salutation": "Liebe Anna",
                "new_organization": " Neu AG ",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Organization.objects.filter(name="Neu AG").exists())

    def test_create_archived_duplicate(self):
        """Archived people with the same name and organization (or both
        without) are reported, they should rather be unarchived"""
        self.client.force_login(factories.UserFactory.create())
        organization = factories.OrganizationFactory.create(name="Beispiel AG")
        archived = factories.PersonFactory.create(
            given_name="Hans",
            family_name="Muster",
            organization=organization,
            is_archived=True,
        )
        person = {
            "given_name": "Hans",
            "family_name": "Muster",
            "address": "Herr",
            "salutation": "Lieber Hans",
        }

        def create(data):
            return self.client.post(
                "/api/contacts/people/?dry_run=true",
                person | data,
                content_type="application/json",
            )

        for data in [
            {"organization": organization.pk},
            {"new_organization": "beispiel ag"},
        ]:
            response = create(data)
            self.assertEqual(response.status_code, 422)
            self.assertIn(f"ID {archived.pk}", response.content.decode())
            self.assertIn("Unarchive them", response.content.decode())

        # Someone else at another organization
        other = factories.OrganizationFactory.create(name="Andere AG")
        self.assertEqual(create({"organization": other.pk}).status_code, 200)
        self.assertEqual(create({}).status_code, 200)

        # Both without organization
        archived.organization = None
        archived.save()
        self.assertEqual(create({}).status_code, 422)

    def test_create_with_primary_contact(self):
        """New organizations get the primary contact of the person"""
        self.client.force_login(factories.UserFactory.create())
        other = factories.UserFactory.create(_short_name="xy")
        response = self.client.post(
            "/api/contacts/people/",
            {
                "given_name": "Hans",
                "family_name": "Muster",
                "address": "Herr",
                "salutation": "Lieber Hans",
                "new_organization": "Beispiel AG",
                "primary_contact": "xy",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Person.objects.get().primary_contact, other)
        self.assertEqual(Organization.objects.get().primary_contact, other)

    def test_create_organization_dry_run(self):
        """The new organization of a dry run has no ID"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/api/contacts/people/?dry_run=true",
            {
                "given_name": "Hans",
                "family_name": "Muster",
                "address": "Herr",
                "salutation": "Lieber Hans",
                "new_organization": "Beispiel AG",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        organization = response.json()["organization"]
        self.assertEqual(organization["name"], "Beispiel AG")
        self.assertEqual((organization["id"], organization["url"]), (None, None))
        self.assertFalse(Organization.objects.exists())

    def test_create_unknown_fields(self):
        """Unknown fields are errors, the data would be lost silently"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/api/contacts/people/",
            {
                "given_name": "Hans",
                "family_name": "Muster",
                "salutation": "Lieber Hans",
                "email": "hans@example.com",
                "phone_numbers": [{"type": "mobile", "number": "079 123 45 67"}],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            sorted(error["loc"][-1] for error in response.json()["detail"]),
            ["email", "number", "phone_number"],
        )
        self.assertFalse(Person.objects.exists())

    def test_create(self):
        """People are created with their details and their organization"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        person = {
            "given_name": "Hans",
            "family_name": "Muster",
            "address": "Herr",
            "salutation": "Lieber Hans",
            "new_organization": "Beispiel AG",
            "email_addresses": [
                {"email": "hans@example.com"},
                {"type": "private", "email": "hans@example.org"},
            ],
            "phone_numbers": [{"type": "mobile", "phone_number": "079 123 45 67"}],
            "postal_addresses": [
                {
                    "street": "Bahnhofstrasse",
                    "house_number": "1",
                    "postal_code": "8001",
                    "city": "Zürich",
                }
            ],
        }
        response = self.client.post(
            "/api/contacts/people/?dry_run=true",
            person,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertEqual(data["id"], None)
        self.assertEqual(data["organization"]["name"], "Beispiel AG")
        self.assertEqual(data["phone_numbers"][0]["value"], "+41791234567")
        self.assertFalse(Person.objects.exists())
        self.assertFalse(Organization.objects.exists())

        response = self.client.post(
            "/api/contacts/people/", person, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        created = Person.objects.get()
        self.assertEqual(created.organization.name, "Beispiel AG")
        self.assertEqual(created.organization.primary_contact, user)
        self.assertEqual(created.primary_contact, user)
        self.assertEqual(
            [(e.type, e.email) for e in created.emailaddresses.all()],
            [("Work", "hans@example.com"), ("private", "hans@example.org")],
        )
        self.assertIn("Bahnhofstrasse 1", created.postaladdresses.get().postal_address)
        # The details are searchable
        self.assertIn("hans@example.com", created._fts)

        # Duplicates
        response = self.client.post(
            "/api/contacts/people/", person, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"][2:] for e in response.json()["detail"]],
            [
                ["email_addresses", 0, "email"],
                ["email_addresses", 1, "email"],
                [],
                ["new_organization"],
            ],
        )
        person["email_addresses"] = []
        person["new_organization"] = None
        person["organization"] = created.organization_id
        response = self.client.post(
            "/api/contacts/people/?allow_duplicates=true",
            person,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Person.objects.count(), 2)
        self.assertEqual(Organization.objects.count(), 1)

    def test_create_primary_contact(self):
        """The primary contact defaults to the current user, and may be someone
        who isn't active anymore, e.g. the person who used to know them, so
        that the contact can be found and reassigned later; that warns, they
        get no newsletter outreach"""
        user = factories.UserFactory.create()
        former = factories.UserFactory.create(_short_name="old", is_active=False)
        self.client.force_login(user)

        def create(query="", **data):
            return self.client.post(
                f"/api/contacts/people/{query}",
                {"given_name": "Hans", "salutation": "Guten Tag", **data},
                content_type="application/json",
            )

        response = create(family_name="Muster")
        self.assertEqual(response.json()["primary_contact"], user.get_short_name())
        response = create(family_name="Beispiel", primary_contact="OLD")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [(e["loc"], e.get("code")) for e in response.json()["detail"]],
            [(["body", "data", "primary_contact"], "primary-contact-left")],
        )
        response = create(
            "?ignore_warnings=primary-contact-left",
            family_name="Beispiel",
            primary_contact="OLD",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            Person.objects.get(family_name="Beispiel").primary_contact, former
        )
        response = create(family_name="Nobody", primary_contact="nope")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"] for e in response.json()["detail"]],
            [["body", "data", "primary_contact"]],
        )

    def test_create_errors(self):
        """Nothing is saved if anything is invalid"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/api/contacts/people/",
            {
                "given_name": "Hans",
                "family_name": "Muster",
                "salutation": "Hans",
                "new_organization": "Beispiel AG",
                "email_addresses": [{"email": "nope"}],
                "phone_numbers": [{"phone_number": "123"}],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"][2:] for e in response.json()["detail"]],
            [
                ["email_addresses", 0, "email"],
                ["phone_numbers", 0, "phone_number"],
                [],  # Short salutation
            ],
        )
        self.assertFalse(Organization.objects.exists())

    def test_context(self):
        """The schema of people to create"""
        self.client.force_login(factories.UserFactory.create())
        data = self.client.get("/api/contacts/people/context/").json()
        self.assertIn("salutation", data["import_schema"]["properties"])

    def test_add_details(self):
        """Details are added to existing people, never changed or removed"""
        person = factories.PersonFactory.create()
        person.phonenumbers.create(phone_number="+41791234567")
        person.emailaddresses.create(email="hans@example.com")
        self.client.force_login(factories.UserFactory.create())
        url = f"/api/contacts/people/{person.pk}/details/"

        response = self.client.post(
            url,
            {
                "email_addresses": [{"email": "HANS@example.com"}],
                "phone_numbers": [{"phone_number": "079 123 45 67"}],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [e["loc"][2:] for e in response.json()["detail"]],
            [["email_addresses", 0, "email"], ["phone_numbers", 0, "phone_number"]],
        )

        details = {
            "phone_numbers": [{"type": "work", "phone_number": "044 123 45 67"}],
            "postal_addresses": [
                {"street": "Bahnhofstrasse", "postal_code": "8001", "city": "Zürich"}
            ],
        }
        response = self.client.post(
            f"{url}?dry_run=true", details, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        existing = person.phonenumbers.get()
        # The new ones have no ID, it wouldn't be theirs when they're saved
        self.assertEqual(
            [detail["id"] for detail in response.json()["phone_numbers"]],
            [existing.pk, None],
        )
        self.assertEqual(
            [detail["id"] for detail in response.json()["postal_addresses"]], [None]
        )

        response = self.client.post(url, details, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(person.phonenumbers.count(), 2)
        self.assertEqual(person.postaladdresses.count(), 1)
        person.refresh_from_db()
        self.assertIn("+41441234567", person._fts)

    def test_email_in_use_on_create_and_details(self):
        """Creating people and adding details warns about email addresses
        another person (archived or not, of any organization) or an
        organization (centrally) uses already; an address the person has
        already stays an error"""
        person = factories.PersonFactory.create()
        person.emailaddresses.create(email="hans@example.com")
        factories.PersonFactory.create(is_archived=True).emailaddresses.create(
            email="other@example.com"
        )
        factories.OrganizationFactory.create(email="info@example.com")
        self.client.force_login(factories.UserFactory.create())
        create_url = "/api/contacts/people/"
        details_url = f"/api/contacts/people/{person.pk}/details/"
        new_person = {
            "given_name": "Anna",
            "family_name": "Beispiel",
            "salutation": "Liebe Anna",
        }

        def post(url, emails, query=""):
            data = {"email_addresses": [{"email": email} for email in emails]}
            if url == create_url:
                data |= new_person
            return self.client.post(url + query, data, content_type="application/json")

        def errors(response):
            self.assertEqual(response.status_code, 422)
            return [(e["loc"][2:], e.get("code")) for e in response.json()["detail"]]

        emails = ["Other@example.com", "info@example.com", "new@example.com"]
        for url in [create_url, details_url]:
            with self.subTest(url=url):
                self.assertEqual(
                    errors(post(url, emails)),
                    [
                        (["email_addresses", 0, "email"], "email-in-use"),
                        (["email_addresses", 1, "email"], "email-in-use"),
                    ],
                )
                response = post(url, emails, "?ignore_warnings=email-in-use&dry_run=1")
                self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Person.objects.filter(given_name="Anna").exists())
        self.assertEqual(person.emailaddresses.count(), 1)

        # The person's own address is an error which can't be ignored
        self.assertEqual(
            errors(
                post(
                    details_url,
                    ["HANS@example.com", "info@example.com"],
                    "?ignore_warnings=email-in-use",
                )
            ),
            [(["email_addresses", 0, "email"], None)],
        )
        self.assertEqual(person.emailaddresses.count(), 1)

        response = post(create_url, emails, "?ignore_warnings=email-in-use")
        self.assertEqual(response.status_code, 200, response.content)
        created = Person.objects.get(given_name="Anna")
        self.assertEqual(created.emailaddresses.count(), 3)

        response = post(
            details_url, ["info@example.com"], "?ignore_warnings=email-in-use"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            sorted(person.emailaddresses.values_list("email", flat=True)),
            ["hans@example.com", "info@example.com"],
        )
