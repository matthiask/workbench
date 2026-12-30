import datetime as dt
import importlib
import io
import re
from types import SimpleNamespace
from unittest import mock

import requests
from django.apps import apps
from django.conf import settings
from django.core import mail
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import override_settings
from django.utils import timezone, translation
from django.utils.translation import deactivate_all
from openpyxl import load_workbook

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.middleware import set_user_name
from workbench.audit.models import LoggedAction
from workbench.contacts import tasks
from workbench.contacts.forms import GroupSearchForm
from workbench.contacts.merge import (
    duplicates_of,
    merge_organizations,
    merge_people,
    merge_warnings,
    possible_duplicates,
    possible_organization_duplicates,
)
from workbench.contacts.models import (
    Group,
    Organization,
    Person,
    PhoneNumber,
    PostalAddress,
    organization_postal_addresses,
    postal_address_choices,
    update_organization_archival,
)
from workbench.contacts.urls import autocomplete_filter
from workbench.deals.models import Deal
from workbench.hosting.models import SiteContact
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.offers.models import Offer
from workbench.planning.models import ExternalWork
from workbench.projects.models import BudgetTransfer, Project
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, html_mail, loaded_form_data, messages
from workbench.tools.validation import in_days, monday
from workbench.tools.vcard import person_to_vcard


def person_to_dict(person, **kwargs):
    return {
        "address": person.address,
        "given_name": person.given_name,
        "family_name": person.family_name,
        "address_on_first_name_terms": person.address_on_first_name_terms,
        "salutation": person.salutation,
        "notes": person.notes,
        "organization": person.organization_id or "",
        "primary_contact": person.primary_contact_id,
        "groups": person.groups.values_list("id", flat=True),
        "is_archived": person.is_archived,
        "phonenumbers-TOTAL_FORMS": 0,
        "phonenumbers-INITIAL_FORMS": 0,
        "phonenumbers-MAX_NUM_FORMS": 1000,
        "emailaddresses-TOTAL_FORMS": 0,
        "emailaddresses-INITIAL_FORMS": 0,
        "emailaddresses-MAX_NUM_FORMS": 1000,
        "postaladdresses-TOTAL_FORMS": 0,
        "postaladdresses-INITIAL_FORMS": 0,
        "postaladdresses-MAX_NUM_FORMS": 1000,
        **kwargs,
    }


class ContactsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_changed_since_loaded(self):
        """Saving a person or organization form opened before it has been
        changed elsewhere (e.g. archived through the API) warns instead of
        putting back the old values"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)
        for obj in [person, person.organization]:
            response = self.client.get(obj.urls["update"])
            data = loaded_form_data(response)
            type(obj).objects.filter(pk=obj.pk).update(is_archived=True)

            response = self.client.post(obj.urls["update"], data)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                list(response.context["form"].warnings), ["changed-since-loaded"]
            )
            obj.refresh_from_db()
            self.assertTrue(obj.is_archived)

    def test_search_details(self):
        """People are found by their organization, job title and details"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(name="Gammaorg"),
            job_title="Kommunikationsleiterin",
        )
        person.emailaddresses.create(email="zeta@example.com", type="work")
        person.phonenumbers.create(phone_number="+41 79 555 12 34", type="work")
        person.save()

        for term in ["Gammaorg", "zeta", "Kommunikationsleiterin"]:
            with self.subTest(term=term):
                self.assertEqual(list(Person.objects.search(term)), [person])

    def test_search_phone_numbers(self):
        """Phone numbers are found the way people type them"""
        person = factories.PersonFactory.create()
        person.phonenumbers.create(phone_number="+41795551234", type="Mobile")
        person.save()
        other = factories.PersonFactory.create()
        other.phonenumbers.create(phone_number="+41445551234", type="Work")
        other.save()

        for term in [
            "+41795551234",
            "+41 79 555 12 34",
            "0041 79 555 12 34",
            "41795551234",
            "079 555 12 34",
            "079/555 12 34",
            "0795551234",
            "7955",
        ]:
            with self.subTest(term=term):
                self.assertEqual(list(Person.objects.search(term)), [person])

    def test_search_organization_details(self):
        """Organizations are found by their central phone number and email
        addresses and their notes, also after changing them"""
        organization = factories.OrganizationFactory.create(
            name="Beispiel AG",
            phone_number="+41445551234",
            email="zentrale@beispiel.ch",
            accounts_payable_email="kreditoren@beispiel.ch",
            notes="Früher Muster Holding",
        )
        factories.OrganizationFactory.create(phone_number="+41795551234")

        for term in [
            "+41445551234",
            "+41 44 555 12 34",
            "044 555 12 34",
            "0445551234",
            "4455",
            "zentrale@beispiel.ch",
            "kreditoren",
            "Muster Holding",
        ]:
            with self.subTest(term=term):
                self.assertEqual(
                    list(Organization.objects.search(term)), [organization]
                )

        organization.email = "info@beispiel.ch"
        organization.save()
        self.assertEqual(
            list(Organization.objects.search("info@beispiel")), [organization]
        )
        self.assertEqual(list(Organization.objects.search("zentrale")), [])

    def test_search_details_saved_in_form(self):
        """People created and updated in the web form are found by their
        organization, job title and details"""
        organization = factories.OrganizationFactory.create(name="Gammaorg")
        user = factories.UserFactory.create()
        self.client.force_login(user)

        self.client.post(
            "/contacts/people/create/",
            {
                "given_name": "Hans",
                "family_name": "Muster",
                "salutation": "Lieber Hans",
                "organization": organization.pk,
                "job_title": "Kommunikationsleiterin",
                "primary_contact": user.pk,
            },
        )
        person = Person.objects.get()
        for term in ["Gammaorg", "Kommunikationsleiterin"]:
            with self.subTest(term=term):
                self.assertEqual(list(Person.objects.search(term)), [person])

        self.client.post(
            person.urls["update"],
            person_to_dict(
                person,
                job_title=person.job_title,
                **{
                    "emailaddresses-TOTAL_FORMS": 1,
                    "emailaddresses-0-type": "Work",
                    "emailaddresses-0-email": "zeta@example.com",
                },
            ),
        )
        self.assertEqual(list(Person.objects.search("zeta")), [person])

    def test_update(self):
        """A single-word salutation does not look right"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)
        response = self.client.post(
            person.urls["update"], person_to_dict(person, salutation="Dear")
        )
        self.assertContains(
            response, "This does not look right. Please add a full salutation."
        )

        response = self.client.post(
            person.urls["update"], person_to_dict(person, salutation="Dear John")
        )
        self.assertRedirects(response, person.urls["detail"])

    def test_update_email_address_in_use(self):
        """Changing or adding an email address which another person or an
        organization (centrally) uses already is a warning, like creating
        people rejects them; addresses which don't change don't warn"""
        organization = factories.OrganizationFactory.create(email="info@example.com")
        person = factories.PersonFactory.create(salutation="Dear John")
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        other = factories.PersonFactory.create()
        other.emailaddresses.create(type="Work", email="other@example.com")
        self.client.force_login(person.primary_contact)

        def data(*emails, **kwargs):
            return person_to_dict(
                person,
                **{
                    "emailaddresses-TOTAL_FORMS": len(emails),
                    "emailaddresses-INITIAL_FORMS": 1,
                },
                **{
                    f"emailaddresses-{index}-{field}": value
                    for index, values in enumerate(emails)
                    for field, value in values.items()
                },
                **kwargs,
            )

        existing = {"id": email.pk, "person": person.pk, "type": "Work"}
        response = self.client.post(
            person.urls["update"],
            data(existing | {"email": "OTHER@example.com"}),
        )
        self.assertContains(response, 'value="email-in-use"')
        self.assertContains(response, f"Already used by {other} (ID {other.pk}).")

        response = self.client.post(
            person.urls["update"],
            data(
                existing | {"email": "hans@example.com"},
                {"person": person.pk, "type": "Work", "email": "info@example.com"},
            ),
        )
        self.assertContains(response, 'value="email-in-use"')
        self.assertContains(response, f"The central address of {organization}")

        response = self.client.post(
            person.urls["update"],
            data(
                existing | {"email": "other@example.com"},
                **{WarningsForm.ignore_warnings_id: "email-in-use"},
            ),
        )
        self.assertRedirects(response, person.urls["detail"])
        email.refresh_from_db()
        self.assertEqual(email.email, "other@example.com")

        # Shared addresses which don't change don't warn
        response = self.client.post(
            person.urls["update"],
            data(existing | {"email": "other@example.com", "type": "Home"}),
        )
        self.assertRedirects(response, person.urls["detail"])

    def test_central_details_set_later_remove_copies(self):
        """Central details set later are removed from the organization's
        people (they're shown on them), like when merging"""
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        person.emailaddresses.create(type="Work", email="info@example.com")
        person.emailaddresses.create(type="Work", email="hans@example.com")
        person.phonenumbers.create(type="Work", phone_number="+41441111111")
        person.save()  # Search text
        self.assertIn("info@example.com", person._fts)
        other = factories.PersonFactory.create()
        other.emailaddresses.create(type="Work", email="info@example.com")
        self.client.force_login(person.primary_contact)

        response = self.client.post(
            organization.urls["update"],
            {
                "name": organization.name,
                "primary_contact": organization.primary_contact_id,
                "email": "INFO@example.com",
                "phone_number": "044 111 11 11",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(person.emailaddresses.values_list("email", flat=True)),
            ["hans@example.com"],
        )
        self.assertFalse(person.phonenumbers.exists())
        # People of other organizations keep theirs
        self.assertTrue(other.emailaddresses.exists())
        # The search text doesn't contain the removed copies anymore
        person.refresh_from_db()
        self.assertNotIn("info@example.com", person._fts)
        self.assertIn("hans@example.com", person._fts)

    def test_central_details_and_duplicates(self):
        """The person form refuses the central phone number and email address
        of the person's organization and phone numbers it has already"""
        organization = factories.OrganizationFactory.create(
            email="info@example.com", phone_number="+41441111111"
        )
        person = factories.PersonFactory.create(
            organization=organization, salutation="Dear John"
        )
        phone = person.phonenumbers.create(type="Work", phone_number="+41441234567")
        self.client.force_login(person.primary_contact)
        existing = {"id": phone.pk, "person": person.pk, "type": "Work"}

        def data(phones=(), emails=()):
            return person_to_dict(
                person,
                **{
                    "phonenumbers-TOTAL_FORMS": len(phones),
                    "phonenumbers-INITIAL_FORMS": 1,
                    "emailaddresses-TOTAL_FORMS": len(emails),
                },
                **{
                    f"phonenumbers-{index}-{field}": value
                    for index, values in enumerate(phones)
                    for field, value in values.items()
                },
                **{
                    f"emailaddresses-{index}-{field}": value
                    for index, values in enumerate(emails)
                    for field, value in values.items()
                },
            )

        for phones, emails, message in [
            (
                [existing | {"phone_number": "044 111 11 11"}],
                [],
                f"The central phone number of {organization}",
            ),
            (
                [
                    existing | {"phone_number": "+41441234567"},
                    {
                        "person": person.pk,
                        "type": "Mobile",
                        "phone_number": "044 123 45 67",
                    },
                ],
                [],
                f"{person} has this phone number already.",
            ),
            (
                [existing | {"phone_number": "+41441234567"}],
                [{"person": person.pk, "type": "Work", "email": "INFO@example.com"}],
                f"The central address of {organization}",
            ),
        ]:
            with self.subTest(message=message):
                response = self.client.post(
                    person.urls["update"],
                    data(phones, emails)
                    | {WarningsForm.ignore_warnings_id: "email-in-use"},
                )
                self.assertContains(response, message)
                self.assertEqual(response.status_code, 200)

    def test_update_email_addresses_twice(self):
        """A person can't have the same email address twice, neither by
        changing an address nor by adding it twice"""
        person = factories.PersonFactory.create(salutation="Dear John")
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        home = person.emailaddresses.create(type="Home", email="hans@example.org")
        self.client.force_login(person.primary_contact)

        def data(*emails):
            return person_to_dict(
                person,
                **{
                    "emailaddresses-TOTAL_FORMS": len(emails),
                    "emailaddresses-INITIAL_FORMS": 2,
                },
                **{
                    f"emailaddresses-{index}-{field}": value
                    for index, values in enumerate(emails)
                    for field, value in values.items()
                },
            )

        work = {"id": email.pk, "person": person.pk, "type": "Work"}
        private = {"id": home.pk, "person": person.pk, "type": "Home"}
        response = self.client.post(
            person.urls["update"],
            data(
                work | {"email": "Hans@example.org"},
                private | {"email": "hans@example.org"},
            ),
        )
        self.assertContains(response, f"{person} has this email address already.")

        new = {"person": person.pk, "type": "Work", "email": "new@example.com"}
        response = self.client.post(
            person.urls["update"],
            data(
                work | {"email": "hans@example.com"},
                private | {"email": "hans@example.org"},
                new,
                new | {"email": "NEW@example.com "},
            ),
        )
        self.assertContains(response, "Listed twice.")
        self.assertEqual(person.emailaddresses.count(), 2)

    def test_update_primary_contact_takes_over_organization(self):
        """A new primary contact of a person also becomes the primary contact
        of the organization if the organization's isn't active anymore"""
        former = factories.UserFactory.create(is_active=False)
        organization = factories.OrganizationFactory.create(primary_contact=former)
        person = factories.PersonFactory.create(
            organization=organization, primary_contact=former, salutation="Dear John"
        )
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.post(
            person.urls["update"], person_to_dict(person, primary_contact=user.pk)
        )
        self.assertRedirects(response, person.urls["detail"])
        organization.refresh_from_db()
        self.assertEqual(organization.primary_contact, user)

        # Active primary contacts of organizations stay
        other = factories.UserFactory.create()
        person.refresh_from_db()
        response = self.client.post(
            person.urls["update"], person_to_dict(person, primary_contact=other.pk)
        )
        self.assertRedirects(response, person.urls["detail"])
        organization.refresh_from_db()
        self.assertEqual(organization.primary_contact, user)

    def test_warning(self):
        """Changing the organization of a person with projects produces a warning"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(), salutation="Dear John"
        )
        factories.ProjectFactory.create(customer=person.organization, contact=person)

        self.client.force_login(person.primary_contact)
        response = self.client.post(
            person.urls["update"], person_to_dict(person, organization="")
        )
        # print(response, response.content.decode("utf-8"))
        self.assertContains(
            response,
            "This person is the contact of the following related objects: 1 project.",
        )

        factories.Project.objects.all().delete()
        # Deals too
        factories.DealFactory.create(customer=person.organization, contact=person)
        response = self.client.post(
            person.urls["update"], person_to_dict(person, organization="")
        )
        self.assertContains(
            response,
            "This person is the contact of the following related objects: 1 deal.",
        )

        Deal.objects.all().delete()
        # Recurring invoices too, their invoices would go to the person
        recurring = factories.RecurringInvoiceFactory.create(
            customer=person.organization, contact=person
        )
        response = self.client.post(
            person.urls["update"], person_to_dict(person, organization="")
        )
        self.assertContains(
            response,
            "This person is the contact of the following related objects:"
            " 1 recurring invoice.",
        )

        recurring.delete()
        # Contacts of sites too, like merging and deleting
        contact = SiteContact.objects.create(
            site=factories.SiteFactory.create(),
            person=person,
            role=SiteContact.OUTAGE,
        )
        response = self.client.post(
            person.urls["update"], person_to_dict(person, organization="")
        )
        self.assertContains(
            response,
            "This person is the contact of the following related objects: 1 site.",
        )

        contact.delete()
        response = self.client.post(
            person.urls["update"], person_to_dict(person, organization="")
        )
        self.assertRedirects(response, person.urls["detail"])
        self.assertEqual(
            messages(response),
            [
                "The Organization Ltd has been archived with its last person.",
                "Person 'Vorname Nachname' has been updated successfully.",
            ],
        )

    def test_lists(self):
        """The people list basically works"""
        factories.PersonFactory.create()
        person = factories.PersonFactory.create()
        group1 = Group.objects.create(title="A")
        group2 = Group.objects.create(title="B")
        person.groups.set([group1])

        person = factories.PersonFactory.create(is_archived=True)

        self.client.force_login(person.primary_contact)
        response = self.client.get(person.urls["list"])
        self.assertContains(response, "1 &ndash; 2 of 2", html=True)
        self.assertContains(response, "Vorname Nachname", 2)

        response = self.client.get("/contacts/people/?g=" + str(group1.pk))
        self.assertContains(response, person.full_name)

        response = self.client.get("/contacts/people/?g=" + str(group2.pk))
        self.assertNotContains(response, person.full_name)

        response = self.client.get("/contacts/people/?export=xlsx")
        self.assertEqual(response.status_code, 200)

        response = self.client.get("/contacts/people/?export=vcard")
        self.assertEqual(response.status_code, 200)

    def test_vcard_types(self):
        """Types are free text, quotes don't break the export of everyone"""
        person = factories.PersonFactory.create()
        person.phonenumbers.create(type='Mobil "privat"', phone_number="+41445551200")
        self.client.force_login(person.primary_contact)
        response = self.client.get("/contacts/people/?export=vcard")
        self.assertContains(response, "Mobil privat")

    @override_settings(BATCH_MAX_ITEMS=1)
    def test_people_vcard_export_without_limit(self):
        """The vCard export of the people list contains everyone, unlike
        batch PDFs it isn't limited"""
        factories.PersonFactory.create_batch(2)
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/contacts/people/?export=vcard")
        self.assertEqual(response.content.count(b"BEGIN:VCARD"), 2)

    def test_people_xlsx_export(self):
        """The export of the people list has the columns of a mailing list
        first, and the group and the date in the file name"""
        group = Group.objects.create(title="Christmas Mailing")
        person = factories.PersonFactory.create(
            given_name="Hans",
            family_name="Muster",
            organization=factories.OrganizationFactory.create(
                name="Beispiel AG\r\nAbteilung Kommunikation"
            ),
        )
        # Archived groups are left out
        archived = Group.objects.create(title="Newsletter 2015", is_archived=True)
        person.groups.add(group, archived)
        person.postaladdresses.create(
            street="Hauptstrasse",
            house_number="1",
            postal_code="8000",
            city="Zürich",
            country="CH",
        )
        person.emailaddresses.create(email="hans@example.com")
        self.client.force_login(person.primary_contact)

        response = self.client.get(f"/contacts/people/?g={group.pk}&export=xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            f'filename="people-christmas-mailing-{dt.date.today().isoformat()}.xlsx"',
            response["content-disposition"],
        )
        sheet = load_workbook(io.BytesIO(response.content)).active
        header, row = ([cell.value for cell in r] for r in sheet.iter_rows(max_row=2))
        header = [title.lower() for title in header]
        self.assertEqual(
            header[:13],
            [
                "primary contact",
                "organization",
                "given name",
                "family name",
                "postal address",
                "street",
                "house number",
                "address suffix",
                "post office box",
                "postal code",
                "city",
                "country",
                "override",
            ],
        )
        values = dict(zip(header, row, strict=True))
        self.assertEqual(
            values["primary contact"], person.primary_contact.get_full_name()
        )
        self.assertEqual(values["organization"], "Beispiel AG\nAbteilung Kommunikation")
        # The complete address as printed on invoices, ready for printing
        self.assertEqual(
            values["postal address"],
            "Beispiel AG\nAbteilung Kommunikation\nHans Muster\nHauptstrasse 1\n8000 Zürich",
        )
        self.assertEqual(values["country"], "CH")
        self.assertEqual(values["email"], "hans@example.com")
        self.assertEqual(values["groups"], "Christmas Mailing")

        response = self.client.get("/contacts/people/?export=xlsx")
        self.assertIn(
            f'filename="people-{dt.date.today().isoformat()}.xlsx"',
            response["content-disposition"],
        )

    def test_central_details_as_fallback(self):
        """People without own email address or phone number get their
        organization's central ones in the exports and aren't missing an
        email address"""
        organization = factories.OrganizationFactory.create(
            name="Beispiel AG", email="info@example.com", phone_number="+41441111111"
        )
        person = factories.PersonFactory.create(organization=organization)
        missing = factories.PersonFactory.create(given_name="Missing")
        self.client.force_login(person.primary_contact)

        response = self.client.get("/contacts/people/?export=xlsx")
        sheet = load_workbook(io.BytesIO(response.content)).active
        header, *rows = ([cell.value for cell in r] for r in sheet.iter_rows())
        values = {
            row[-1]: dict(zip([title.lower() for title in header], row, strict=True))
            for row in rows
        }
        self.assertEqual(values[person.pk]["email"], "info@example.com")
        self.assertEqual(values[person.pk]["phone number"], "+41441111111")

        serialized = person_to_vcard(person).serialize()
        self.assertIn("info@example.com", serialized)
        self.assertIn("+41441111111", serialized)

        response = self.client.get("/contacts/people/?s=missing-email")
        self.assertContains(response, missing.get_absolute_url())
        self.assertNotContains(response, person.get_absolute_url())

    def test_person_list_rows(self):
        """Rows show the organization and the active groups"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(name="Acme Ltd.")
        )
        person.groups.set([
            Group.objects.create(title="Newsletter"),
            Group.objects.create(title="Mailing 2015", is_archived=True),
        ])
        factories.PersonFactory.create(given_name="Groupless")

        self.client.force_login(person.primary_contact)
        # Including the savepoint and its release of ATOMIC_REQUESTS
        with self.assertNumQueries(13):
            response = self.client.get(person.urls["list"])
        self.assertContains(response, "Acme Ltd.")
        self.assertContains(response, ">Newsletter</a>")
        self.assertNotContains(response, ">Mailing 2015</a>")

    def test_organization_list(self):
        """The organization list basically works"""
        group1 = Group.objects.create(title="A")
        group2 = Group.objects.create(title="B")
        organization = factories.OrganizationFactory.create()
        organization.groups.set([group1])
        person = factories.PersonFactory.create(organization=organization)

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/contacts/organizations/")
        self.assertContains(response, str(organization))
        self.assertContains(response, person.full_name)

        response = self.client.get("/contacts/organizations/?g=" + str(group1.pk))
        self.assertContains(response, str(organization))

        response = self.client.get("/contacts/organizations/?g=" + str(group2.pk))
        self.assertNotContains(response, str(organization))

    def test_organization_list_status(self):
        """Organizations can be filtered by status and defined searches"""
        customer = factories.ProjectFactory.create(
            customer=factories.OrganizationFactory.create(name="Customer Ltd.")
        ).customer
        customer.groups.set([Group.objects.create(title="Customers")])
        factories.DealFactory.create(
            customer=factories.OrganizationFactory.create(name="Lead Ltd.")
        )
        factories.OrganizationFactory.create(name="Lonely Ltd.")
        factories.OrganizationFactory.create(name="Gone Ltd.", is_archived=True)

        self.client.force_login(factories.UserFactory.create())

        def names(query):
            response = self.client.get("/contacts/organizations/" + query)
            self.assertEqual(response.status_code, 200)
            return {
                organization.name for organization in response.context["object_list"]
            }

        active = {"Customer Ltd.", "Lead Ltd.", "Lonely Ltd."}
        self.assertEqual(names(""), active)
        self.assertEqual(names("?s=all"), active | {"Gone Ltd."})
        self.assertEqual(names("?s=any-projects-deals"), {"Customer Ltd.", "Lead Ltd."})
        self.assertEqual(names("?s=no-group"), {"Lead Ltd.", "Lonely Ltd."})
        self.assertEqual(names("?s=no-people"), {"Lonely Ltd."})

    def test_formset(self):
        """The emails formset works"""
        person = factories.PersonFactory.create()
        person.emailaddresses.create(type="E1", email="e1@example.com")
        person.emailaddresses.create(type="E2", email="e2@example.com")
        person.emailaddresses.create(type="E3", email="e3@example.com")

        self.client.force_login(person.primary_contact)
        response = self.client.get(person.urls["update"])
        # print(response, response.content.decode("utf-8"))

        self.assertContains(response, "id_emailaddresses-0-email")
        self.assertContains(response, "id_emailaddresses-1-email")
        self.assertContains(response, "id_emailaddresses-2-email")
        self.assertContains(response, "e1@example.com")
        self.assertContains(response, "e2@example.com")
        self.assertContains(response, "e3@example.com")

    def test_details(self):
        """Common methods of person details do the right thing"""
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(email="test@example.com")
        phone = person.phonenumbers.create(phone_number="012 345 678")
        address = person.postaladdresses.create(postal_address_override="A\nB")

        self.assertEqual(str(email), "test@example.com")
        self.assertEqual(str(phone), "012 345 678")
        self.assertEqual(str(address), "A\nB")

        for detail in [email, phone, address]:
            self.assertEqual(detail.get_absolute_url(), person.get_absolute_url())
            self.assertEqual(detail.urls["detail"], person.urls["detail"])

    def test_detail_positions(self):
        """Details are ordered by their position, the type doesn't matter: new
        ones go at the end, moving one renumbers the person's details of the
        same kind"""
        person = factories.PersonFactory.create()
        other = factories.PersonFactory.create()
        other.phonenumbers.create(type="Work", phone_number="+41445551200")
        home = person.phonenumbers.create(type="Home", phone_number="+41445551201")
        work = person.phonenumbers.create(type="Work", phone_number="+41445551202")
        mobile = person.phonenumbers.create(type="Mobile", phone_number="+41445551203")
        self.assertEqual(list(person.phonenumbers.all()), [home, work, mobile])

        mobile.move_to(1)
        self.assertEqual(list(person.phonenumbers.all()), [mobile, home, work])
        self.assertEqual(
            list(person.phonenumbers.values_list("position", flat=True)), [1, 2, 3]
        )
        # Positions beyond the end move it to the end
        mobile.move_to(10)
        self.assertEqual(list(person.phonenumbers.all()), [home, work, mobile])
        # Changing the type doesn't move it
        home.type = "Mobile"
        home.save()
        self.assertEqual(list(person.phonenumbers.all()), [home, work, mobile])
        self.assertEqual(other.phonenumbers.get().position, 1)

    def test_detail_positions_form(self):
        """The person form saves the order of the details, new ones without
        position (without JavaScript) go at the end; the first one is
        marked as primary on the detail page"""
        person = factories.PersonFactory.create(salutation="Dear John")
        first = person.emailaddresses.create(type="Work", email="first@example.com")
        second = person.emailaddresses.create(type="Home", email="second@example.com")
        self.client.force_login(person.primary_contact)

        response = self.client.get(person.urls["update"])
        self.assertContains(response, 'name="emailaddresses-0-position"')
        self.assertContains(response, "The first one is the primary")

        response = self.client.post(
            person.urls["update"],
            person_to_dict(
                person,
                **{
                    "emailaddresses-TOTAL_FORMS": 3,
                    "emailaddresses-INITIAL_FORMS": 2,
                    "emailaddresses-0-id": first.pk,
                    "emailaddresses-0-type": "Work",
                    "emailaddresses-0-email": "first@example.com",
                    "emailaddresses-0-position": 2,
                    "emailaddresses-1-id": second.pk,
                    "emailaddresses-1-type": "Home",
                    "emailaddresses-1-email": "second@example.com",
                    "emailaddresses-1-position": 1,
                    "emailaddresses-2-type": "Work",
                    "emailaddresses-2-email": "third@example.com",
                },
            ),
        )
        self.assertRedirects(response, person.urls["detail"])
        self.assertEqual(
            list(person.emailaddresses.values_list("email", flat=True)),
            ["second@example.com", "first@example.com", "third@example.com"],
        )

        response = self.client.get(person.urls["detail"])
        self.assertContains(response, "wb-primary-badge", count=1)

    def test_detail_positions_form_shown_again(self):
        """Forms coming back with a warning keep the order they have been
        sorted into, submitting them again numbers them as shown"""
        person = factories.PersonFactory.create()
        emails = [
            person.emailaddresses.create(type="Work", email=f"m{i}@example.com")
            for i in range(3)
        ]
        self.client.force_login(person.primary_contact)
        data = {"emailaddresses-TOTAL_FORMS": 4, "emailaddresses-INITIAL_FORMS": 3}
        for i, (email, position) in enumerate(zip(emails, [2, 3, 1], strict=True)):
            data |= {
                f"emailaddresses-{i}-id": email.pk,
                f"emailaddresses-{i}-type": "Work",
                f"emailaddresses-{i}-email": email.email,
                f"emailaddresses-{i}-position": position,
            }
        data |= {
            "emailaddresses-3-type": "Work",
            "emailaddresses-3-email": "new@example.com",
        }
        response = self.client.post(
            person.urls["update"], person_to_dict(person, salutation="Hallo", **data)
        )
        self.assertContains(response, "short-salutation")
        self.assertEqual(
            re.findall(r'value="(\w+)@example.com"', response.content.decode()),
            ["m2", "m0", "m1", "new"],
        )

    def test_detail_types(self):
        """The suggested types are offered and keep their spelling, other
        types can still be entered"""
        person = factories.PersonFactory.create()
        phone = person.phonenumbers.create(phone_number="+41 79 555 12 34")
        self.assertEqual(phone.type, "Work")
        phone.type = " mobile "
        phone.save()
        self.assertEqual(phone.type, "Mobile")
        address = person.postaladdresses.create(
            type="Büro Lausanne", street="Rue", postal_code="1000", city="Lausanne"
        )
        self.assertEqual(address.type, "Büro Lausanne")

        self.client.force_login(person.primary_contact)
        response = self.client.get(person.urls["update"])
        self.assertContains(
            response,
            'data-suggestions="[&quot;Work&quot;, &quot;Mobile&quot;, &quot;Home&quot;]"',
        )

    def test_imported_notes_migration(self):
        """Social media lines of an old import are removed from the notes,
        websites stay as bare URLs (urlize links them) and other text stays,
        repeated websites only once"""
        migration = importlib.import_module(
            "workbench.contacts.migrations.0027_clean_imported_notes"
        )
        person = factories.PersonFactory.create(
            notes=(
                "\n(Website,http://www.example.com/)\n(Skype,someone)"
                "\n(Website,http://www.example.com/)\nTitel: Dr.\n(Twitter,someone)"
                "\n(FB,http://www.facebook.com/example)\n(xing,https://xing.com/x)"
            )
        )
        organization = factories.OrganizationFactory.create(
            notes="(Facebook,https://www.facebook.com/example)\n(MSN,x)\n(Google,y)"
        )
        untouched = factories.OrganizationFactory.create(
            notes="Rechnungen an: info@example.com\n\nDanke (Skype,bitte)"
        )
        several = factories.PersonFactory.create(
            notes=(
                "(Websites: http://a.example.com/, http://b.example.com)\n"
                "(Website,http://c.example.com/) wird privat weitergeführt."
            )
        )
        migration.forwards(apps, None)
        person.refresh_from_db()
        organization.refresh_from_db()
        untouched.refresh_from_db()
        several.refresh_from_db()
        self.assertEqual(person.notes, "http://www.example.com/\nTitel: Dr.")
        self.assertEqual(
            several.notes,
            "http://a.example.com/ http://b.example.com\n"
            "http://c.example.com/ wird privat weitergeführt.",
        )
        self.assertEqual(organization.notes, "")
        self.assertEqual(
            untouched.notes, "Rechnungen an: info@example.com\n\nDanke (Skype,bitte)"
        )

    def test_address_suffix_migration(self):
        """Post office boxes move out of the address suffix and the street,
        job titles out of the address suffix; ambiguous values stay"""
        migration = importlib.import_module(
            "workbench.contacts.migrations.0030_move_job_titles_and_post_office_boxes"
        )
        person = factories.PersonFactory.create()
        cases = [
            # street, house number, suffix -> street, house number, suffix,
            # post office box, job title
            (
                ("Musterweg", "110", "Postfach"),
                ("Musterweg", "110", "", "Postfach", ""),
            ),
            (
                ("Musterweg", "", "Postfach 686"),
                ("Musterweg", "", "", "Postfach 686", ""),
            ),
            (
                ("Musterweg", "1", "Leiterin Kommunikation"),
                ("Musterweg", "1", "", "", "Leiterin Kommunikation"),
            ),
            # A second job title of the same person stays
            (
                ("Musterweg", "1", "PD Dr. med."),
                ("Musterweg", "1", "PD Dr. med.", "", ""),
            ),
            (
                ("Musterweg", "1", "c/o Beispiel GmbH"),
                ("Musterweg", "1", "c/o Beispiel GmbH", "", ""),
            ),
            (
                ("Musterweg", "1", "Kommunikation"),
                ("Musterweg", "1", "Kommunikation", "", ""),
            ),
            (
                ("Musterweg", "1", "Geschäftsführer\r\nPartner"),
                ("Musterweg", "1", "Geschäftsführer\r\nPartner", "", ""),
            ),
            (("Postfach", "1335", ""), ("", "", "", "Postfach 1335", "")),
            (("Postfach 573", "", ""), ("", "", "", "Postfach 573", "")),
            (
                ("Musterweg 20\r\nPostfach", "1118", ""),
                ("Musterweg 20", "", "", "Postfach 1118", ""),
            ),
            (
                ("Beispielgasse 1 / Postfach", "", ""),
                ("Beispielgasse 1", "", "", "Postfach", ""),
            ),
            # Not the number of the box but the postal code again
            (
                ("Beispielplatz 61Postfach", "8000", ""),
                ("Beispielplatz 61", "", "", "Postfach", ""),
            ),
            (
                ("Beispielplatz 2Postfach", "", ""),
                ("Beispielplatz 2", "", "", "Postfach", ""),
            ),
            (("-", "-", "Postfach"), ("", "", "", "Postfach", "")),
        ]
        addresses = [
            person.postaladdresses.create(
                street=street,
                house_number=house_number,
                address_suffix=suffix,
                postal_code="8000",
                city="Zürich",
            )
            for (street, house_number, suffix), _expected in cases
        ]
        # The job title of the first address with one wins
        other = factories.PersonFactory.create(job_title="CEO")
        kept = other.postaladdresses.create(
            street="Musterweg",
            address_suffix="Geschäftsführer",
            postal_code="8000",
            city="Zürich",
        )
        migration.forwards(apps, None)
        for address, (_given, expected) in zip(addresses, cases, strict=True):
            address.refresh_from_db()
            self.assertEqual(
                (
                    address.street,
                    address.house_number,
                    address.address_suffix,
                    address.post_office_box,
                ),
                expected[:4],
            )
        person.refresh_from_db()
        self.assertEqual(person.job_title, "Leiterin Kommunikation")
        kept.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(
            (other.job_title, kept.address_suffix), ("CEO", "Geschäftsführer")
        )

    def test_normalize_phone_numbers_migration(self):
        """Phone numbers saved before they were normalized are normalized,
        invalid ones and numbers a person has twice then are deleted; the
        search texts follow"""
        migration = importlib.import_module(
            "workbench.contacts.migrations.0042_normalize_phone_numbers"
        )
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        numbers = ["+410441234567", "", "12345", "+41441234567", "079 555 12 34"]
        for number in numbers:
            person.phonenumbers.create(phone_number=number)
        Organization.objects.update(phone_number="044 555 12 01")
        other = factories.PersonFactory.create()
        other.phonenumbers.create(phone_number="+41441234567")

        migration.forwards(apps, None)

        self.assertEqual(
            [(p.phone_number, p.position) for p in person.phonenumbers.all()],
            [("+41441234567", 1), ("+41795551234", 2)],
        )
        self.assertEqual(
            [p.phone_number for p in other.phonenumbers.all()], ["+41441234567"]
        )
        organization.refresh_from_db()
        self.assertEqual(organization.phone_number, "+41445551201")
        self.assertEqual(organization._fts, organization.fts_text())
        person.refresh_from_db()
        self.assertEqual(person._fts, person.fts_text())

    def test_refresh_fts_migration(self):
        """The search texts of people are recomputed like ``fts_text()``
        (the latest refresh, after moving post office boxes and job titles
        out of the addresses, people saved in the web form and phone numbers
        in national notation)"""
        migration = importlib.import_module(
            "workbench.contacts.migrations.0033_refresh_person_fts_phone_numbers"
        )
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(name="Beispiel AG")
        )
        person.emailaddresses.create(email="hans@example.com")
        person.phonenumbers.create(phone_number="+41441234567")
        person.postaladdresses.create(
            street="Musterweg",
            house_number="1",
            post_office_box="Postfach 686",
            postal_code="8000",
            city="Zürich",
            country="DE",
        )
        person.postaladdresses.create(
            type="Home", street="Beispielgasse", postal_code="3000", city="Bern"
        )
        override = factories.PersonFactory.create()
        override.postaladdresses.create(postal_address_override="Postfach 1\nZug")
        people = [person, override]
        # The migration writes country names in the installation's language
        with translation.override(settings.LANGUAGE_CODE):
            for instance in people:
                instance.save()
        self.assertIn("Deutschland", Person.objects.get(pk=person.pk)._fts)
        expected = {
            instance.pk: Person.objects.get(pk=instance.pk)._fts for instance in people
        }
        self.assertIn("Postfach 686", expected[person.pk])
        # Job titles moved out of addresses are searchable too
        job_title = factories.PersonFactory.create(job_title="Kommunikationsleiterin")
        job_title.save()
        expected[job_title.pk] = Person.objects.get(pk=job_title.pk)._fts
        self.assertIn("Kommunikationsleiterin", expected[job_title.pk])
        Person.objects.update(_fts="stale")

        migration.forwards(apps, None)
        self.assertEqual(dict(Person.objects.values_list("pk", "_fts")), expected)
        self.assertEqual(list(Person.objects.search("Postfach 686")), [person])
        self.assertEqual(
            list(Person.objects.search("Kommunikationsleiterin")), [job_title]
        )
        self.assertEqual(list(Person.objects.search("044 123 45 67")), [person])

    def test_contacts_redirect(self):
        """Accessing /contacts/ (not linked anywhere) redirects"""
        self.client.force_login(factories.UserFactory.create())
        self.assertRedirects(self.client.get("/contacts/"), "/contacts/people/")

    def test_phone_numbers(self):
        """Phone number validation"""
        person = factories.PersonFactory.create()
        kw = {"person": person, "type": "work"}
        with self.assertRaises(ValidationError):
            PhoneNumber(phone_number="+41 555 11 11 41 41", **kw).full_clean()
        with self.assertRaises(ValidationError):
            PhoneNumber(phone_number="+41 555 11 11 4", **kw).full_clean()
        with self.assertRaises(ValidationError):
            PhoneNumber(phone_number="just some stuff", **kw).full_clean()

        nr = PhoneNumber(phone_number="+41 555 11 11 41", **kw)
        nr.full_clean()
        self.assertEqual(nr.phone_number, "+41555111141")

        nr = PhoneNumber(phone_number="055 511 11 41", **kw)
        nr.full_clean()
        self.assertEqual(nr.phone_number, "+41555111141")

    def test_select(self):
        """The person select popup returns a redirect JSON"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)

        response = self.client.get(person.urls["select"])
        self.assertContains(
            response, 'data-autocomplete-url="/contacts/people/autocomplete/"'
        )

        response = self.client.post(
            person.urls["select"], {"modal-person": person.pk}, headers=MODAL
        )
        self.assertEqual(response.headers.get("HX-Redirect"), person.get_absolute_url())

    def test_phone_number_formatting(self):
        """Phone numbers are formatted correctly, no crash on invalid data"""
        pn = PhoneNumber()
        pn.phone_number = "+41791234567"
        self.assertEqual(pn.pretty_number, "+41 79 123 45 67")
        pn.phone_number = "abcd"  # Completely bogus
        self.assertEqual(pn.pretty_number, "abcd")

    def test_list_ordering(self):
        """Lists are ordered unambiguously, pages don't skip or repeat
        contacts with the same name"""
        self.client.force_login(factories.UserFactory.create())
        for url in ["/contacts/people/", "/contacts/organizations/"]:
            with self.subTest(url=url):
                queryset = self.client.get(url).context["object_list"]
                ordering = queryset.query.order_by or queryset.model._meta.ordering
                self.assertEqual(ordering[-1], "pk")

    def test_missing_salutation_listed_once(self):
        """People with several email addresses are listed once"""
        person = factories.PersonFactory.create(salutation="")
        person.emailaddresses.create(email="hans@example.com")
        person.emailaddresses.create(email="hans.muster@example.com")
        self.client.force_login(person.primary_contact)

        response = self.client.get("/contacts/people/?s=missing-salutation")
        self.assertEqual(list(response.context["object_list"]), [person])

    def test_person_create_redirect(self):
        """Creating persons redirects to their update page (for adding details)"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.post(
            "/contacts/people/create/",
            {
                "given_name": "Test",
                "family_name": "Jones",
                "salutation": "Hi Mr. Jones",
                "primary_contact": user.pk,
            },
        )
        self.assertEqual(response.status_code, 302)

        person = Person.objects.get()
        self.assertRedirects(response, person.urls["update"])

    def test_organization_delete_without_relations(self):
        """Organizations without relations can be deleted"""
        organization = factories.OrganizationFactory.create()
        self.client.force_login(organization.primary_contact)

        response = self.client.get(organization.urls["delete"])
        self.assertNotContains(response, "merge it into")

        response = self.client.post(organization.urls["delete"])
        self.assertRedirects(response, organization.urls["list"])

        self.assertEqual(Organization.objects.count(), 0)

    def test_organization_delete_with_relations(self):
        """Organizations with relations aren't deleted but may be merged"""
        organization = factories.OrganizationFactory.create()
        factories.PersonFactory.create(organization=organization)
        self.client.force_login(organization.primary_contact)

        response = self.client.get(organization.urls["delete"])
        self.assertContains(response, "you may merge it into")

        response = self.client.post(organization.urls["delete"])
        self.assertContains(response, "you may merge it into")
        self.assertEqual(Organization.objects.count(), 1)

    def test_organization_merge(self):
        """Merging organizations moves people, external work and groups"""
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        project = factories.ProjectFactory.create()
        work = ExternalWork.objects.create(
            project=project,
            provided_by=organization,
            created_by=project.owned_by,
            title="Printing",
            weeks=[monday()],
        )
        group = Group.objects.create(title="A")
        organization.groups.set([group])
        new = factories.OrganizationFactory.create()
        self.client.force_login(organization.primary_contact)
        url = organization.urls["merge"]
        ajax = MODAL

        response = self.client.get(f"{url}?into={new.pk}", headers=ajax)
        self.assertContains(response, 'name="modal-into"')
        self.assertContains(response, f'value="{new.pk}"')

        response = self.client.post(url, {"modal-into": organization.pk}, headers=ajax)
        self.assertContains(response, "Select a valid choice.")

        response = self.client.post(url, {"modal-into": new.pk}, headers=ajax)
        self.assertEqual(response.headers.get("HX-Redirect"), new.urls["detail"])

        self.assertFalse(Organization.objects.filter(pk=organization.pk).exists())
        person.refresh_from_db()
        self.assertEqual(person.organization, new)
        work.refresh_from_db()
        self.assertEqual(work.provided_by, new)
        self.assertEqual(list(new.groups.all()), [group])

    def test_search_after_renaming_and_merging(self):
        """Renaming and merging contacts updates the search of related
        objects"""
        organization = factories.OrganizationFactory.create(name="Alphaold")
        person = factories.PersonFactory.create(
            organization=organization, given_name="Ann", family_name="Oldname"
        )
        project = factories.ProjectFactory.create(customer=organization, contact=person)
        offer = factories.OfferFactory.create(project=project)
        deal = factories.DealFactory.create(customer=organization, contact=person)
        invoice = factories.InvoiceFactory.create(
            project=project, customer=organization, contact=person
        )
        querysets = [
            (Person.objects.all(), person),
            (Project.objects.all(), project),
            (Offer.objects.all(), offer),
            (Deal.objects.all(), deal),
            (Invoice.objects.all(), invoice),
        ]

        organization.name = "Betanew"
        organization.save()
        for queryset, instance in querysets:
            with self.subTest(model=queryset.model):
                self.assertEqual(list(queryset.search("Betanew")), [instance])

        person.family_name = "Newname"
        person.save()
        for queryset, instance in querysets[1:]:
            with self.subTest(model=queryset.model):
                self.assertEqual(list(queryset.search("Newname")), [instance])

        keep = factories.OrganizationFactory.create(name="Gammakeep")
        self.client.force_login(organization.primary_contact)
        response = self.client.post(organization.urls["merge"], {"modal-into": keep.pk})
        self.assertRedirects(response, keep.urls["detail"])
        for queryset, instance in querysets:
            with self.subTest(model=queryset.model):
                self.assertEqual(list(queryset.search("Gammakeep")), [instance])

    def test_recurring_invoices_are_found_by_customer_and_contact(self):
        """Also after renaming and merging them"""
        customer = factories.OrganizationFactory.create(name="Zebra AG")
        contact = factories.PersonFactory.create(
            organization=customer, given_name="Hans", family_name="Quokka"
        )
        invoice = factories.RecurringInvoiceFactory.create(
            customer=customer, contact=contact, postal_address="Musterweg 1"
        )

        def found(query):
            return list(RecurringInvoice.objects.search(query)) == [invoice]

        self.assertTrue(found("Zebra Quokka"))

        customer.name = "Giraffe AG"
        customer.save()
        contact.family_name = "Lemur"
        contact.save()
        self.assertTrue(found("Giraffe Lemur"))
        self.assertFalse(found("Zebra"))

        keep = factories.OrganizationFactory.create(name="Okapi AG")
        merge_organizations(duplicate=customer, keep=keep)
        self.assertTrue(found("Okapi"))
        Person.objects.get().delete()
        self.assertFalse(found("Lemur"))

        # The search text isn't in the history
        self.assertFalse(
            any(
                "_fts" in (action.changed_fields or {}) or "_fts" in action.row_data
                for action in LoggedAction.objects.for_model(RecurringInvoice)
            )
        )

        # The migration computes the same
        migration = importlib.import_module(
            "workbench.invoices.migrations.0047_refresh_recurringinvoice_fts"
        )
        no_contact = factories.RecurringInvoiceFactory.create(contact=None)
        full = factories.RecurringInvoiceFactory.create()
        ids = [no_contact.pk, full.pk]
        queryset = RecurringInvoice.objects.filter(pk__in=ids).order_by("pk")
        expected = list(queryset.values_list("_fts", flat=True))
        queryset.update(_fts="")
        with connection.cursor() as cursor:
            cursor.execute(migration.SQL)
        self.assertEqual(list(queryset.values_list("_fts", flat=True)), expected)
        self.assertEqual(expected[0], no_contact.customer.name)

    def test_merge_organization_warns_about_recurring_invoices(self):
        """Running recurring invoices keep their postal address with the name
        of the merged organization"""
        duplicate = factories.OrganizationFactory.create(name="Alt AG")
        keep = factories.OrganizationFactory.create(name="Neu AG")
        address = "Alt AG\nMusterweg 1\n8000 Zürich"
        create = factories.RecurringInvoiceFactory.create
        invoice = create(
            customer=duplicate, contact=None, title="Hosting", postal_address=address
        )
        create(
            customer=duplicate,
            contact=None,
            title="Ended",
            postal_address=address,
            ends_on=in_days(-1),
        )
        create(
            customer=duplicate,
            contact=None,
            title="Neutral",
            postal_address="Musterweg 1\n8000 Zürich",
        )
        self.client.force_login(keep.primary_contact)

        response = self.client.post(duplicate.urls["merge"], {"modal-into": keep.pk})
        self.assertContains(response, "recurring-invoice-address")
        self.assertContains(response, "Alt AG: Hosting.")

        url = f"/api/contacts/organizations/{duplicate.pk}/merge/"
        response = self.client.post(
            url, {"into": keep.pk}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["code"], "recurring-invoice-address"
        )
        response = self.client.post(
            f"{url}?ignore_warnings=recurring-invoice-address",
            {"into": keep.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        invoice.refresh_from_db()
        self.assertEqual(invoice.customer, keep)

        # Duplicates with the same name need no other address
        same = factories.OrganizationFactory.create(name="neu ag ")
        create(customer=same, contact=None, postal_address="Neu AG\nMusterweg 1")
        response = self.client.post(same.urls["merge"], {"modal-into": keep.pk})
        self.assertRedirects(response, keep.urls["detail"])

    def test_merge_into_person_without_organization(self):
        """The organization taken over gets the groups belonging to
        organizations of both people"""
        industry = Group.objects.create(title="Industry", applies_to_organizations=True)
        organization = factories.OrganizationFactory.create()
        duplicate = factories.PersonFactory.create(organization=organization)
        keep = factories.PersonFactory.create(organization=None)
        keep.groups.add(industry)

        merge_people(duplicate=duplicate, keep=keep)
        self.assertEqual(list(organization.groups.all()), [industry])
        self.assertEqual(list(keep.groups.all()), [])

    def test_browsers_do_not_restore_the_number_of_forms(self):
        """After a reload the added forms are gone, their number has to be the
        rendered one"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)
        response = self.client.get(person.urls["update"])
        self.assertContains(
            response,
            '<input type="hidden" name="phonenumbers-TOTAL_FORMS" value="0"'
            ' autocomplete="off" id="id_phonenumbers-TOTAL_FORMS">',
            html=True,
        )

    def test_merge_people(self):
        """Merging moves relations, details and groups to the person to keep
        and drops details the person to keep has already"""
        keep = factories.PersonFactory.create(notes="Keep")
        duplicate = factories.PersonFactory.create(
            notes="Duplicate",
            date_of_birth=dt.date(1980, 1, 1),
            job_title="Head of Communications",
        )
        project = factories.ProjectFactory.create(contact=duplicate)
        user = factories.UserFactory.create(person=duplicate)
        group = Group.objects.create(title="Christmas")
        duplicate.groups.add(group)
        keep.emailaddresses.create(email="carmen@example.com")
        duplicate.emailaddresses.create(email="Carmen@example.com")
        duplicate.emailaddresses.create(email="other@example.com")
        keep.phonenumbers.create(phone_number="+41441234567")
        duplicate.phonenumbers.create(phone_number="+41441234567")
        # The details of the person to keep come first, then the duplicate's
        # in their order
        keep.postaladdresses.create(
            type="Work", street="Keepweg", postal_code="8000", city="Zürich"
        )
        duplicate.postaladdresses.create(
            type="Work", street="Zweitweg", postal_code="8000", city="Zürich"
        )
        duplicate.postaladdresses.create(
            type="Home", street="Erstweg", postal_code="8000", city="Zürich"
        ).move_to(1)

        merge_people(duplicate=duplicate, keep=keep)

        self.assertFalse(Person.objects.filter(pk=duplicate.pk).exists())
        project.refresh_from_db()
        self.assertEqual(project.contact, keep)
        user.refresh_from_db()
        self.assertEqual(user.person, keep)
        keep.refresh_from_db()
        self.assertEqual(list(keep.groups.all()), [group])
        self.assertEqual(
            sorted(keep.emailaddresses.values_list("email", flat=True)),
            ["carmen@example.com", "other@example.com"],
        )
        self.assertEqual(keep.phonenumbers.count(), 1)
        self.assertEqual(
            list(keep.postaladdresses.values_list("street", "position")),
            [("Keepweg", 1), ("Erstweg", 2), ("Zweitweg", 3)],
        )
        self.assertEqual(keep.notes, "Keep\n\nDuplicate")
        self.assertEqual(keep.date_of_birth, dt.date(1980, 1, 1))
        self.assertEqual(keep.job_title, "Head of Communications")
        self.assertIn("other@example.com", keep._fts)

        # The job title of the person kept stays
        merge_people(
            duplicate=factories.PersonFactory.create(job_title="CEO"), keep=keep
        )
        keep.refresh_from_db()
        self.assertEqual(keep.job_title, "Head of Communications")

    def test_merge_drops_central_details(self):
        """Merging leaves out the central details of the organization: they
        belong to the organization, not to its people"""
        organization = factories.OrganizationFactory.create(
            email="info@example.com",
            accounts_payable_email="invoices@example.com",
            phone_number="+41441234567",
        )
        keep = factories.PersonFactory.create(organization=organization)
        duplicate = factories.PersonFactory.create()
        duplicate.emailaddresses.create(email="info@example.com")
        duplicate.emailaddresses.create(email="invoices@example.com")
        duplicate.emailaddresses.create(email="hans@example.com")
        duplicate.phonenumbers.create(phone_number="+41441234567")
        merge_people(duplicate=duplicate, keep=keep)
        self.assertCountEqual(
            [e.email for e in keep.emailaddresses.all()],
            ["invoices@example.com", "hans@example.com"],
        )
        self.assertEqual(list(keep.phonenumbers.all()), [])

        # Central details taken over from a merged organization
        other = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=other)
        person.emailaddresses.create(email="office@example.org")
        person.emailaddresses.create(email="anna@example.org")
        duplicate = factories.OrganizationFactory.create(email="office@example.org")
        merge_organizations(duplicate=duplicate, keep=other)
        other.refresh_from_db()
        self.assertEqual(other.email, "office@example.org")
        self.assertEqual(
            [e.email for e in person.emailaddresses.all()], ["anna@example.org"]
        )

        # People moving to an organization lose its central details
        duplicate = factories.OrganizationFactory.create()
        moved = factories.PersonFactory.create(organization=duplicate)
        moved.emailaddresses.create(email="office@example.org")
        moved.emailaddresses.create(email="beat@example.org")
        merge_organizations(duplicate=duplicate, keep=other)
        self.assertEqual(
            [e.email for e in moved.emailaddresses.all()], ["beat@example.org"]
        )

    def test_merge_organization_groups(self):
        """Groups which apply to organizations move to the organization of
        the person kept, all its people are in them then"""
        group = Group.objects.create(title="Industry", applies_to_organizations=True)
        organization = factories.OrganizationFactory.create()
        keep = factories.PersonFactory.create(organization=organization)
        colleague = factories.PersonFactory.create(organization=organization)
        duplicate = factories.PersonFactory.create(organization=None)
        duplicate.groups.add(group)

        merge_people(duplicate=duplicate, keep=keep)
        self.assertEqual(list(organization.groups.all()), [group])
        self.assertEqual(list(keep.groups.all()), [])
        self.assertEqual(set(Person.objects.in_group(group)), {keep, colleague})

    def test_merge_primary_contact(self):
        """The primary contact of the duplicate replaces an inactive primary
        contact of the contact kept, an active one stays"""
        active = factories.UserFactory.create()
        inactive = factories.UserFactory.create(is_active=False)
        for model, factory, merge in [
            (Person, factories.PersonFactory, merge_people),
            (Organization, factories.OrganizationFactory, merge_organizations),
        ]:
            with self.subTest(model=model):
                keep = factory.create(primary_contact=inactive)
                merge(duplicate=factory.create(primary_contact=active), keep=keep)
                keep.refresh_from_db()
                self.assertEqual(keep.primary_contact, active)

                other = factories.UserFactory.create()
                merge(duplicate=factory.create(primary_contact=other), keep=keep)
                keep.refresh_from_db()
                self.assertEqual(keep.primary_contact, active)

        # Like changing the person's primary contact, the organization takes
        # it over if its own is inactive too
        organization = factories.OrganizationFactory.create(primary_contact=inactive)
        keep = factories.PersonFactory.create(
            organization=organization, primary_contact=inactive
        )
        merge_people(
            duplicate=factories.PersonFactory.create(
                organization=organization, primary_contact=active
            ),
            keep=keep,
        )
        organization.refresh_from_db()
        self.assertEqual(organization.primary_contact, active)

    def test_merge_warnings_recurring_invoices(self):
        """Recurring invoices create invoices for their contact, merging their
        contact into someone of another organization is a warning too"""
        recurring = factories.RecurringInvoiceFactory.create()
        keep = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        warnings = merge_warnings(
            duplicate=recurring.contact, keep=keep, user=recurring.owned_by
        )
        self.assertEqual([code for _message, code in warnings], ["other-organization"])

    def test_merge_warnings_work_addresses(self):
        """Work addresses of someone of another organization would become
        addresses of the organization of the person kept (e.g. its billing
        address), private ones don't"""
        duplicate = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        keep = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        factories.PostalAddressFactory.create(person=duplicate, type="Home")
        self.assertEqual(
            merge_warnings(duplicate=duplicate, keep=keep, user=keep.primary_contact),
            [],
        )

        factories.PostalAddressFactory.create(person=duplicate, type="work")
        warnings = merge_warnings(
            duplicate=duplicate, keep=keep, user=keep.primary_contact
        )
        self.assertEqual([code for _message, code in warnings], ["work-addresses"])

    def test_merge_into_archived_person(self):
        """The person kept is only archived if both were archived"""
        for duplicate_archived, archived in [(False, False), (True, True)]:
            with self.subTest(duplicate_archived=duplicate_archived):
                keep = factories.PersonFactory.create(is_archived=True)
                duplicate = factories.PersonFactory.create(
                    is_archived=duplicate_archived
                )
                merge_people(duplicate=duplicate, keep=keep)
                keep.refresh_from_db()
                self.assertEqual(keep.is_archived, archived)

    def test_merge_archived_people_in_use(self):
        """Merging two archived people unarchives the person kept when the
        duplicate is in use (the contact of an open project), like merging
        organizations"""
        keep = factories.PersonFactory.create(is_archived=True)
        project = factories.ProjectFactory.create()
        duplicate = project.contact
        duplicate.is_archived = True
        duplicate.save()
        merge_people(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertFalse(keep.is_archived)

    def test_merge_archived_person_of_active_user(self):
        """The contact of an active user is in use too"""
        keep = factories.PersonFactory.create(is_archived=True)
        duplicate = factories.UserFactory.create(
            person=factories.PersonFactory.create(is_archived=True)
        ).person
        merge_people(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertFalse(keep.is_archived)

    def test_merge_takes_over_organization(self):
        """Someone without organization gets the duplicate's, which stays in
        use; nothing to warn about"""
        organization = factories.OrganizationFactory.create()
        duplicate = factories.PersonFactory.create(organization=organization)
        factories.ProjectFactory.create(customer=organization, contact=duplicate)
        keep = factories.PersonFactory.create(organization=None)
        self.assertEqual(
            merge_warnings(duplicate=duplicate, keep=keep, user=keep.primary_contact),
            [],
        )
        merge_people(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertEqual(keep.organization, organization)
        organization.refresh_from_db()
        self.assertFalse(organization.is_archived)

    def test_merge_away_last_active_person(self):
        """Merging away the last active person of another organization
        archives it, like archiving the person"""
        organization = factories.OrganizationFactory.create()
        duplicate = factories.PersonFactory.create(organization=organization)
        keep = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        merge_people(duplicate=duplicate, keep=keep)
        organization.refresh_from_db()
        self.assertTrue(organization.is_archived)

    def test_merge_people_linked_to_users(self):
        """People who are both linked to a user cannot be merged"""
        keep = factories.UserFactory.create(
            person=factories.PersonFactory.create()
        ).person
        duplicate = factories.UserFactory.create(
            person=factories.PersonFactory.create()
        ).person
        with self.assertRaises(ValidationError):
            merge_people(duplicate=duplicate, keep=keep)
        with self.assertRaises(ValidationError):
            merge_people(duplicate=keep, keep=keep)
        self.assertEqual(Person.objects.count(), 2)

    def test_person_delete(self):
        """Deleting people warns if they are the contact of projects, deals
        or invoices; people linked to users can't be deleted"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)

        response = self.client.post(person.urls["delete"])
        self.assertRedirects(response, person.urls["list"])
        self.assertEqual(Person.objects.count(), 0)

        person = factories.PersonFactory.create(family_name="Zyxwvu")
        project = factories.ProjectFactory.create(contact=person)
        response = self.client.post(person.urls["delete"])
        self.assertContains(response, "lose-contact")
        self.assertContains(response, "is the contact of 1 project")
        response = self.client.post(
            person.urls["delete"], {WarningsForm.ignore_warnings_id: "lose-contact"}
        )
        self.assertRedirects(response, person.urls["list"])
        self.assertFalse(Person.objects.filter(pk=person.pk).exists())
        # The name of the deleted contact isn't found anymore
        self.assertEqual(list(Project.objects.search("Zyxwvu")), [])
        self.assertEqual(list(Project.objects.search(project.title)), [project])

        person = factories.PersonFactory.create()
        factories.UserFactory.create(person=person)
        response = self.client.get(person.urls["delete"])
        self.assertContains(response, "you may merge them into")
        response = self.client.post(person.urls["delete"])
        self.assertContains(response, "you may merge them into")
        self.assertTrue(Person.objects.filter(pk=person.pk).exists())

    def test_person_delete_archives_organization(self):
        """Deleting the last active person archives their organization like
        archiving them, unless it's in use"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        organization = person.organization
        self.client.force_login(person.primary_contact)

        response = self.client.post(person.urls["delete"])
        self.assertRedirects(response, person.urls["list"])
        organization.refresh_from_db()
        self.assertTrue(organization.is_archived)
        self.assertEqual(
            messages(response),
            [
                f"{organization.name} has been archived with its last person.",
                f"Person '{person}' has been deleted successfully.",
            ],
        )

        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        organization = person.organization
        factories.ProjectFactory.create(customer=organization)
        response = self.client.post(person.urls["delete"])
        self.assertRedirects(response, person.urls["list"])
        organization.refresh_from_db()
        self.assertFalse(organization.is_archived)

        # Open invoices keep it too, like in the automatic archiving
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        organization = person.organization
        invoice = factories.InvoiceFactory.create(
            customer=organization,
            contact=None,
            project=None,
            type=Invoice.FIXED,
            status=Invoice.SENT,
            subtotal=100,
        )
        response = self.client.post(person.urls["delete"])
        organization.refresh_from_db()
        self.assertFalse(organization.is_archived)
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())

    def test_person_merge(self):
        """People are merged in a modal which goes to the person kept"""
        person = factories.PersonFactory.create()
        project = factories.ProjectFactory.create(contact=person)
        factories.UserFactory.create(person=person)
        keep = factories.PersonFactory.create(organization=person.organization)
        self.client.force_login(person.primary_contact)
        url = person.urls["merge"]
        ajax = MODAL

        response = self.client.get(person.urls["detail"])
        self.assertContains(response, url)

        response = self.client.get(f"{url}?into={keep.pk}", headers=ajax)
        self.assertContains(response, f'value="{keep.pk}"')

        response = self.client.post(url, {"modal-into": person.pk}, headers=ajax)
        self.assertContains(response, "Select a valid choice.")

        response = self.client.post(url, {"modal-into": keep.pk}, headers=ajax)
        self.assertEqual(response.headers.get("HX-Redirect"), keep.urls["detail"])
        self.assertFalse(Person.objects.filter(pk=person.pk).exists())
        project.refresh_from_db()
        self.assertEqual(project.contact, keep)
        self.assertEqual(messages(response), [f"{person} has been merged into {keep}."])

    def test_person_merge_warnings(self):
        """Merging into people of other organizations is confirmed"""
        project = factories.ProjectFactory.create()
        person = project.contact
        keep = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)
        url = person.urls["merge"]
        ajax = MODAL

        response = self.client.post(url, {"modal-into": keep.pk}, headers=ajax)
        self.assertContains(response, "other-organization")
        response = self.client.post(
            url,
            {
                "modal-into": keep.pk,
                WarningsForm.ignore_warnings_id: "other-organization",
            },
            headers=ajax,
        )
        self.assertTrue(response.headers.get("HX-Redirect"))

    def test_possible_duplicates(self):
        """People with the same name or email address are possible
        duplicates, also through others; groups of archived people only
        aren't listed"""
        anna = factories.PersonFactory.create(given_name="Anna", family_name="Muster")
        same_name = factories.PersonFactory.create(
            given_name="anna ", family_name="MUSTER"
        )
        same_email = factories.PersonFactory.create(
            given_name="Anna", family_name="Muster-Beispiel"
        )
        same_name.emailaddresses.create(email="anna@example.com", type="work")
        same_email.emailaddresses.create(email="Anna@Example.com ", type="work")
        other = factories.PersonFactory.create(given_name="Bea", family_name="Muster")
        # Shared addresses (info@) only link people with a common name
        other.emailaddresses.create(email="info@example.com", type="work")
        factories.PersonFactory.create(
            given_name="Dora", family_name="Beispiel"
        ).emailaddresses.create(email="info@example.com", type="work")
        archived = [
            factories.PersonFactory.create(
                given_name="Carl", family_name="Muster", is_archived=True
            )
            for _i in range(2)
        ]

        # Archived people of other organizations probably changed their job,
        # those of the same organization are duplicates
        eva = factories.PersonFactory.create(
            given_name="Eva",
            family_name="Muster",
            organization=factories.OrganizationFactory.create(),
        )
        factories.PersonFactory.create(
            given_name="Eva",
            family_name="Muster",
            is_archived=True,
            organization=factories.OrganizationFactory.create(),
        )
        self.assertEqual(duplicates_of(eva), [])
        old_eva = factories.PersonFactory.create(
            given_name="Eva",
            family_name="Muster",
            is_archived=True,
            organization=eva.organization,
        )
        self.assertEqual(duplicates_of(eva), [old_eva])
        self.assertEqual(
            possible_duplicates(), [[anna, same_name, same_email], [eva, old_eva]]
        )
        eva.delete()
        old_eva.delete()

        self.assertEqual(possible_duplicates(), [[anna, same_name, same_email]])
        self.assertEqual(duplicates_of(anna), [same_name])
        self.assertEqual(duplicates_of(same_email), [same_name])
        self.assertEqual(duplicates_of(other), [])
        self.assertEqual(duplicates_of(archived[0]), [archived[1]])

        self.client.force_login(anna.primary_contact)
        response = self.client.get(anna.urls["detail"])
        self.assertContains(response, "Possible duplicates")
        self.assertContains(response, f"{same_name.urls['merge']}?into={anna.pk}")

        url = Person.urls["duplicates"]
        response = self.client.get(Person.urls["list"])
        self.assertContains(response, url)
        response = self.client.get(url)
        self.assertContains(response, same_email.urls["detail"])
        self.assertNotContains(response, other.urls["detail"])
        self.assertNotContains(response, archived[0].urls["detail"])

        # Merging from the list goes back to the list
        response = self.client.post(
            f"{same_email.urls['merge']}?next={url}",
            {"modal-into": anna.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Redirect"), url)
        response = self.client.post(
            f"{same_name.urls['merge']}?next=https://example.com/",
            {"modal-into": anna.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Redirect"), anna.urls["detail"])
        self.assertEqual(possible_duplicates(), [])

    def test_possible_organization_duplicates(self):
        """Organizations with the same name or central email address are
        possible duplicates, also through others and archived ones"""
        feinheit = factories.OrganizationFactory.create(name="Feinheit AG")
        same_name = factories.OrganizationFactory.create(
            name=" feinheit  ag", is_archived=True
        )
        same_name.email = "Info@Feinheit.ch"
        same_name.save()
        same_email = factories.OrganizationFactory.create(
            name="Feinheit", email="info@feinheit.ch"
        )
        factories.OrganizationFactory.create(name="Feinheit GmbH")
        archived = [
            factories.OrganizationFactory.create(name="Old AG", is_archived=True)
            for _i in range(2)
        ]
        self.assertEqual(
            possible_organization_duplicates(),
            [[feinheit, same_email, same_name], archived],
        )

        self.client.force_login(feinheit.primary_contact)
        url = Organization.urls["duplicates"]
        response = self.client.get(Organization.urls["list"])
        self.assertContains(response, url)
        response = self.client.get(url)
        self.assertContains(response, same_email.urls["detail"])
        self.assertContains(response, archived[1].urls["detail"])
        self.assertContains(
            response, f"{same_name.urls['merge']}?into={feinheit.pk}&amp;next="
        )

        response = self.client.post(
            f"{same_name.urls['merge']}?next={url}",
            {"modal-into": feinheit.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Redirect"), url)
        # The central address moved to the organization kept
        self.assertEqual(
            possible_organization_duplicates(), [[feinheit, same_email], archived]
        )

    def test_move_site_contact_without_hosting(self):
        """Without hosting, sites don't make moving a person warn"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        SiteContact.objects.create(
            site=factories.SiteFactory.create(),
            person=person,
            role=SiteContact.OUTAGE,
        )
        self.client.force_login(person.primary_contact)
        with override_settings(FEATURES={FEATURES.HOSTING: F.NEVER}):
            response = self.client.post(
                person.urls["update"],
                person_to_dict(person, organization="", salutation="Dear Anna"),
            )
            self.assertRedirects(response, person.urls["detail"])

            response = self.client.patch(
                f"/api/contacts/people/{person.pk}/",
                {"organization": factories.OrganizationFactory.create().pk},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)

    def test_archive_recurring_invoice_contact(self):
        """Archiving the contact of a running recurring invoice warns"""
        recurring = factories.RecurringInvoiceFactory.create(
            starts_on=dt.date.today() - dt.timedelta(days=30)
        )
        person = recurring.contact
        self.client.force_login(person.primary_contact)
        response = self.client.post(
            person.urls["update"],
            person_to_dict(person, is_archived=True, salutation="Dear Anna"),
        )
        self.assertContains(response, 'value="archive-running"')
        self.assertContains(response, recurring.title)
        person.refresh_from_db()
        self.assertFalse(person.is_archived)

    def test_archive_contact_of_open_projects_and_deals(self):
        """Archiving the contact of open projects and deals warns, like
        archiving organizations"""
        project = factories.ProjectFactory.create()
        person = project.contact
        factories.DealFactory.create(customer=project.customer, contact=person)
        self.client.force_login(person.primary_contact)
        response = self.client.post(
            person.urls["update"],
            person_to_dict(person, is_archived=True, salutation="Dear Anna"),
        )
        self.assertContains(response, 'value="archive-open"')
        self.assertContains(response, "1 open project, 1 open deal")
        person.refresh_from_db()
        self.assertFalse(person.is_archived)

        url = f"/api/contacts/people/{person.pk}/"
        response = self.client.patch(
            url, {"is_archived": True}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [e["code"] for e in response.json()["detail"]], ["archive-open"]
        )
        response = self.client.patch(
            f"{url}?ignore_warnings=archive-open",
            {"is_archived": True},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_archive_contact_of_open_invoices(self):
        """Open invoices (in preparation or sent) keep their contact and
        customer active like open projects: archiving them warns, merging and
        anonymizing don't archive them"""
        from workbench.contacts.models import person_in_use

        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        invoice = factories.InvoiceFactory.create(
            customer=person.organization,
            contact=person,
            project=None,
            type=Invoice.FIXED,
            status=Invoice.SENT,
            subtotal=100,
        )
        self.client.force_login(person.primary_contact)
        self.assertTrue(person_in_use(person))

        for url in [
            f"/api/contacts/people/{person.pk}/",
            f"/api/contacts/organizations/{person.organization.pk}/",
        ]:
            response = self.client.patch(
                url, {"is_archived": True}, content_type="application/json"
            )
            self.assertEqual(response.status_code, 422, response.content)
            [error] = [
                e for e in response.json()["detail"] if e["code"] == "archive-open"
            ]
            self.assertIn("1 open invoice", error["msg"])

        invoice.status = Invoice.PAID
        invoice.save()
        self.assertFalse(person_in_use(person))

    def test_archive_organization_with_last_person(self):
        """Archiving the last active person archives the organization unless
        it has open projects or deals, unarchiving unarchives it"""
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        colleague = factories.PersonFactory.create(organization=organization)
        self.client.force_login(person.primary_contact)

        def archive(person, *, is_archived=True, **kwargs):
            response = self.client.post(
                person.urls["update"],
                person_to_dict(
                    person, is_archived=is_archived, salutation="Dear Anna", **kwargs
                ),
            )
            self.assertRedirects(response, person.urls["detail"])
            organization.refresh_from_db()
            # Messages of the form come before the success message
            return messages(response)[:-1]

        self.assertEqual(archive(person), [])
        self.assertFalse(organization.is_archived)

        project = factories.ProjectFactory.create(
            customer=organization, contact=colleague
        )
        archive(colleague, **{WarningsForm.ignore_warnings_id: "archive-open"})
        self.assertFalse(organization.is_archived)

        project.closed_on = dt.date.today()
        project.save()
        archive(colleague, is_archived=False)
        self.assertEqual(
            archive(colleague),
            [f"{organization.name} has been archived with its last person."],
        )
        self.assertTrue(organization.is_archived)

        self.assertEqual(
            archive(person, is_archived=False),
            [f"{organization.name} has been unarchived."],
        )
        self.assertFalse(organization.is_archived)

    def test_archive_organization_with_last_person_sites(self):
        """Active sites and running recurring invoices also keep the
        organization of the last person active"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(), is_archived=True
        )
        organization = person.organization
        site = factories.SiteFactory.create(customer=organization)
        self.assertIsNone(update_organization_archival(person))

        site.is_archived = True
        site.save()
        recurring = factories.RecurringInvoiceFactory.create(
            customer=organization, contact=None
        )
        self.assertIsNone(update_organization_archival(person))

        recurring.ends_on = dt.date.today() - dt.timedelta(days=1)
        recurring.save()
        self.assertEqual(update_organization_archival(person), organization)

    def test_archive_organization_providing_external_work(self):
        """External work of open projects keeps its provider active"""
        from workbench.planning.models import ExternalWork

        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(), is_archived=True
        )
        organization = person.organization
        project = factories.ProjectFactory.create()
        ExternalWork.objects.create(
            project=project,
            provided_by=organization,
            title="Printing",
            weeks=[monday()],
            created_by=project.owned_by,
        )
        self.assertIsNone(update_organization_archival(person))

        project.closed_on = dt.date.today()
        project.save()
        self.assertEqual(update_organization_archival(person), organization)

    def test_moving_last_person_archives_organization(self):
        """Moving the last active person to another organization archives the
        previous one, like merging, in the form and the API"""
        for via in ["form", "api"]:
            with self.subTest(via=via):
                person = factories.PersonFactory.create(
                    organization=factories.OrganizationFactory.create()
                )
                previous = person.organization
                new = factories.OrganizationFactory.create()
                self.client.force_login(person.primary_contact)

                if via == "form":
                    response = self.client.post(
                        person.urls["update"],
                        person_to_dict(
                            person, organization=new.pk, salutation="Dear Anna"
                        ),
                    )
                    self.assertRedirects(response, person.urls["detail"])
                    self.assertIn(
                        f"{previous.name} has been archived with its last person.",
                        messages(response),
                    )
                else:
                    response = self.client.patch(
                        f"/api/contacts/people/{person.pk}/",
                        {"organization": new.pk},
                        content_type="application/json",
                    )
                    self.assertEqual(response.status_code, 200, response.content)
                previous.refresh_from_db()
                self.assertTrue(previous.is_archived)
                new.refresh_from_db()
                self.assertFalse(new.is_archived)

    def test_site_contacts_and_external_work_unarchive(self):
        """Archived people used as site contacts and organizations providing
        external work are unarchived"""
        person = factories.PersonFactory.create(is_archived=True)
        site = factories.SiteFactory.create()
        provider = factories.OrganizationFactory.create(is_archived=True)
        project = factories.ProjectFactory.create()
        factories.service_types()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            f"/api/hosting/sites/{site.pk}/contacts/",
            {"person": person.pk, "role": "outage"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        person.refresh_from_db()
        self.assertFalse(person.is_archived)

        response = self.client.post(
            f"/api/projects/{project.pk}/planning/external-work/",
            {
                "title": "Photos",
                "provided_by": provider.pk,
                "service_type": "consulting",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        provider.refresh_from_db()
        self.assertFalse(provider.is_archived)

    def test_reopening_unarchives_contacts(self):
        """Reopening projects and deals and reactivating sites and recurring
        invoices unarchives their customer and contact, they're in use
        again"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        def archived_contacts():
            person = factories.PersonFactory.create(
                organization=factories.OrganizationFactory.create()
            )
            return person.organization, person

        def assert_unarchived(response, *contacts):
            self.assertEqual(response.status_code, 200, response.content)
            for contact in contacts:
                contact.refresh_from_db()
                self.assertFalse(contact.is_archived, contact)

        def archive(*contacts):
            for contact in contacts:
                contact.is_archived = True
                contact.save()

        organization, person = archived_contacts()
        project = factories.ProjectFactory.create(
            customer=organization, contact=person, closed_on=dt.date.today()
        )
        archive(organization, person)
        response = self.client.patch(
            f"/api/projects/{project.pk}/",
            {"closed_on": None},
            content_type="application/json",
        )
        assert_unarchived(response, organization, person)

        organization, _person = archived_contacts()
        site = factories.SiteFactory.create(customer=organization, is_archived=True)
        archive(organization)
        response = self.client.patch(
            f"/api/hosting/sites/{site.pk}/",
            {"is_archived": False},
            content_type="application/json",
        )
        assert_unarchived(response, organization)

        organization, person = archived_contacts()
        recurring = factories.RecurringInvoiceFactory.create(
            customer=organization,
            contact=person,
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
            ends_on=dt.date.today() - dt.timedelta(days=1),
        )
        archive(organization, person)
        response = self.client.patch(
            f"/api/recurring-invoices/{recurring.pk}/",
            {"ends_on": None},
            content_type="application/json",
        )
        assert_unarchived(response, organization, person)

        organization, person = archived_contacts()
        deal = factories.DealFactory.create(
            customer=organization,
            contact=person,
            status=Deal.DECLINED,
            closed_on=dt.date.today(),
        )
        archive(organization, person)
        response = self.client.post(
            f"/api/deals/{deal.pk}/status/",
            {"status": "open"},
            content_type="application/json",
        )
        assert_unarchived(response, organization, person)

    def test_active_person_unarchives_organization(self):
        """Creating or moving an active person into an archived organization
        and merging people unarchive the organization"""
        organization = factories.OrganizationFactory.create(is_archived=True)
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)

        response = self.client.post(
            person.urls["update"],
            person_to_dict(
                person, organization=organization.pk, salutation="Dear Anna"
            ),
        )
        self.assertRedirects(response, person.urls["detail"])
        self.assertEqual(
            messages(response)[:-1], [f"{organization.name} has been unarchived."]
        )
        organization.refresh_from_db()
        self.assertFalse(organization.is_archived)

        organization.is_archived = True
        organization.save()
        response = self.client.post(
            Person.urls["create"],
            person_to_dict(
                person,
                given_name="Bea",
                family_name="X",
                organization=organization.pk,
                salutation="Liebe Bea",
                groups=[],
            ),
        )
        self.assertEqual(response.status_code, 302)
        organization.refresh_from_db()
        self.assertFalse(organization.is_archived)

        # Also when preselected on the organization's page ("New person"),
        # and choosing another one there leaves the preselected one alone
        organization.is_archived = True
        organization.save()
        empty = factories.OrganizationFactory.create()
        for preselected, chosen in [
            (organization, organization),
            (empty, organization),
        ]:
            response = self.client.post(
                Person.urls["create"] + f"?organization={preselected.pk}",
                person_to_dict(
                    person,
                    given_name="Cleo",
                    family_name="X",
                    organization=chosen.pk,
                    salutation="Liebe Cleo",
                    groups=[],
                ),
            )
            self.assertEqual(response.status_code, 302)
            organization.refresh_from_db()
            self.assertFalse(organization.is_archived)
        empty.refresh_from_db()
        self.assertFalse(empty.is_archived)

        Person.objects.update(is_archived=True)
        organization.is_archived = True
        organization.save()
        keep = Person.objects.get(given_name="Bea")
        merge_people(duplicate=factories.PersonFactory.create(), keep=keep)
        organization.refresh_from_db()
        self.assertFalse(organization.is_archived)

    def test_archive_organization_with_people(self):
        """Archiving an organization asks whether to archive its active
        people too and archives them if confirmed"""
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=organization)
        archived = factories.PersonFactory.create(
            organization=organization, is_archived=True
        )
        other = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)

        data = {
            "name": organization.name,
            "primary_contact": organization.primary_contact_id,
            "is_archived": "on",
        }
        response = self.client.post(organization.urls["update"], data)
        self.assertContains(response, "archive-people")
        self.assertContains(
            response,
            "1 person of this organization is still active and will be archived too.",
        )
        organization.refresh_from_db()
        self.assertFalse(organization.is_archived)

        response = self.client.post(
            organization.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "archive-people"},
        )
        self.assertRedirects(response, organization.urls["detail"])
        self.assertEqual(
            messages(response)[:-1],
            ["1 person has been archived with the organization."],
        )
        organization.refresh_from_db()
        self.assertTrue(organization.is_archived)
        self.assertEqual(
            set(Person.objects.filter(is_archived=True)), {person, archived}
        )
        self.assertFalse(Person.objects.get(pk=other.pk).is_archived)

        # Without active people there is nothing to ask
        organization.is_archived = False
        organization.save()
        response = self.client.post(organization.urls["update"], data)
        self.assertRedirects(response, organization.urls["detail"])

    def test_archive_organization_with_sites(self):
        """Archiving an organization warns about its active sites (with
        HOSTING) and its running recurring invoices"""
        organization = factories.OrganizationFactory.create()
        factories.SiteFactory.create(customer=organization)
        factories.RecurringInvoiceFactory.create(customer=organization, contact=None)
        self.client.force_login(organization.primary_contact)

        data = {
            "name": organization.name,
            "primary_contact": organization.primary_contact_id,
            "is_archived": "on",
        }
        response = self.client.post(organization.urls["update"], data)
        self.assertContains(response, "archive-running")
        self.assertContains(
            response,
            "This organization still has 1 active site, 1 running recurring invoice.",
        )

        with override_settings(FEATURES={FEATURES.HOSTING: F.NEVER}):
            response = self.client.post(organization.urls["update"], data)
            self.assertContains(
                response, "This organization still has 1 running recurring invoice."
            )

        url = f"/api/contacts/organizations/{organization.pk}/"
        response = self.client.patch(
            url, {"is_archived": True}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "archive-running")

        response = self.client.post(
            organization.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "archive-running"},
        )
        self.assertRedirects(response, organization.urls["detail"])
        organization.refresh_from_db()
        self.assertTrue(organization.is_archived)

    def test_archive_organization_with_people_in_use(self):
        """Archiving an organization warns about its people who are the
        contact of other customers' open projects and deals or running
        recurring invoices, like archiving them"""
        agency = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=agency)
        factories.ProjectFactory.create(contact=person)
        recurring = factories.RecurringInvoiceFactory.create(
            contact=person, starts_on=dt.date.today() - dt.timedelta(days=30)
        )
        self.client.force_login(person.primary_contact)

        url = f"/api/contacts/organizations/{agency.pk}/"
        response = self.client.patch(
            f"{url}?ignore_warnings=archive-people",
            {"is_archived": True},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            sorted(e["code"] for e in response.json()["detail"]),
            ["archive-open", "archive-running"],
        )
        self.assertIn(recurring.title, response.content.decode())
        person.refresh_from_db()
        self.assertFalse(person.is_archived)

        response = self.client.patch(
            f"{url}?ignore_warnings=archive-people&ignore_warnings=archive-open"
            "&ignore_warnings=archive-running",
            {"is_archived": True},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_archive_organization_with_open_projects(self):
        """Archiving an organization warns about its open projects and deals
        and its external work on open projects, which keep it active"""
        from workbench.planning.models import ExternalWork

        project = factories.ProjectFactory.create()
        organization = project.customer
        factories.DealFactory.create(customer=organization, contact=None)
        ExternalWork.objects.create(
            project=factories.ProjectFactory.create(),
            provided_by=organization,
            created_by=project.owned_by,
            title="Printing",
            weeks=[dt.date(2026, 12, 7)],
        )
        self.client.force_login(project.owned_by)

        data = {
            "name": organization.name,
            "primary_contact": organization.primary_contact_id,
            "is_archived": "on",
            WarningsForm.ignore_warnings_id: "archive-people",
        }
        response = self.client.post(organization.urls["update"], data)
        self.assertContains(response, "archive-open")
        self.assertContains(
            response,
            "This organization still has 1 open project, 1 open deal,"
            " external work on 1 open project.",
        )

        url = f"/api/contacts/organizations/{organization.pk}/"
        response = self.client.patch(
            f"{url}?ignore_warnings=archive-people",
            {"is_archived": True},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "archive-open")

        response = self.client.post(
            organization.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "archive-people archive-open"},
        )
        self.assertRedirects(response, organization.urls["detail"])
        organization.refresh_from_db()
        self.assertTrue(organization.is_archived)

    def test_archive_organization_with_outage_contacts(self):
        """Archiving an organization warns when its people are the last
        active contacts for outages of active sites, like archiving them"""
        from workbench.hosting.models import SiteContact

        organization = factories.OrganizationFactory.create()
        anna, bea = (
            factories.PersonFactory.create(organization=organization) for _i in range(2)
        )
        site = factories.SiteFactory.create(title="example.com")
        for person in [anna, bea]:
            SiteContact.objects.create(
                site=site, person=person, role=SiteContact.OUTAGE
            )
        self.client.force_login(anna.primary_contact)

        data = {
            "name": organization.name,
            "primary_contact": organization.primary_contact_id,
            "is_archived": "on",
            WarningsForm.ignore_warnings_id: "archive-people",
        }
        response = self.client.post(organization.urls["update"], data)
        self.assertContains(response, "last-outage-contact")
        self.assertContains(
            response,
            "The people of this organization are the last active contacts"
            " for outages of example.com.",
        )

        # Another active outage contact takes over
        SiteContact.objects.create(
            site=site, person=factories.PersonFactory.create(), role=SiteContact.OUTAGE
        )
        response = self.client.post(organization.urls["update"], data)
        self.assertRedirects(response, organization.urls["detail"])

    def test_private_postal_addresses(self):
        """Types like Home or Privat make addresses private: they leave out
        the organization, which the person page shows with a badge"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(name="Beispiel AG")
        )
        address = {"street": "Musterweg", "postal_code": "8000", "city": "Zürich"}
        work = person.postaladdresses.create(**address, type="Work")
        home = person.postaladdresses.create(**address, type="Zuhause")
        self.assertEqual((work.is_private, home.is_private), (False, True))
        self.assertIn("Beispiel AG", work.postal_address)
        self.assertNotIn("Beispiel AG", home.postal_address)

        self.client.force_login(person.primary_contact)
        response = self.client.get(person.urls["detail"])
        self.assertContains(response, "wb-private-badge", count=1)

    def test_postal_address_choices_without_private(self):
        """Organizations without contact get their people's addresses
        proposed, not their private ones; contacts their own private ones"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        address = {"street": "Musterweg", "postal_code": "8000", "city": "Zürich"}
        person.postaladdresses.create(**address, house_number="1", type="Work")
        person.postaladdresses.create(**address, house_number="2", type="Home")

        choices = postal_address_choices(organization=person.organization)
        self.assertEqual([type for type, _address in choices], ["Work"])
        choices = postal_address_choices(
            person=person, organization=person.organization
        )
        self.assertEqual([type for type, _address in choices], ["Work", "Home"])

    def test_copy_postal_address_from_colleague(self):
        """The person form offers the distinct addresses of active colleagues
        which the person doesn't have yet, not their private addresses"""
        organization = factories.OrganizationFactory.create()
        person, colleague, other, archived = (
            factories.PersonFactory.create(
                organization=organization, given_name=name, is_archived=is_archived
            )
            for name, is_archived in [
                ("Anna", False),
                ("Bea", False),
                ("Carl", False),
                ("Dora", True),
            ]
        )
        address = {"street": "Hauptstrasse", "postal_code": "8000", "city": "Zürich"}
        person.postaladdresses.create(**address, house_number="1")
        colleague.postaladdresses.create(**address, house_number="1")
        colleague.postaladdresses.create(**address, house_number="2")
        colleague.postaladdresses.create(**address, house_number="4", type="Home")
        colleague.postaladdresses.create(**address, house_number="5", type="Privat")
        other.postaladdresses.create(**address, house_number=" 2 ")
        archived.postaladdresses.create(**address, house_number="3")

        self.client.force_login(person.primary_contact)
        response = self.client.get(person.urls["update"])
        self.assertContains(response, "Copy from colleague")
        self.assertContains(response, "Hauptstrasse 2, 8000 Zürich")
        self.assertContains(response, "Bea Nachname, Carl Nachname")
        self.assertContains(response, "&quot;house_number&quot;: &quot;2&quot;")
        self.assertNotContains(response, "Hauptstrasse 4")
        self.assertNotContains(response, "Hauptstrasse 5")
        self.assertNotContains(response, "Hauptstrasse 1,")
        self.assertNotContains(response, "Hauptstrasse 3")

        response = self.client.get(archived.urls["update"])
        self.assertContains(response, "Hauptstrasse 1, 8000 Zürich")

        # Overrides get the person's name instead of the colleague's
        PostalAddress.objects.all().delete()
        colleague.postaladdresses.create(
            **address,
            postal_address_override="Org\nBea Nachname\nPostfach\n8000 Zürich",
        )
        response = self.client.get(person.urls["update"])
        self.assertContains(response, "Org, Bea Nachname, Postfach, 8000 Zürich")
        self.assertContains(
            response, "Org\\nAnna Nachname\\nPostfach\\n8000 Z\\u00fcrich"
        )

    def test_change_postal_address_of_organization(self):
        """An address of an organization's people is changed for the people
        selected at once"""
        organization = factories.OrganizationFactory.create()
        anna, bea, carl = (
            factories.PersonFactory.create(organization=organization, given_name=name)
            for name in ["Anna", "Bea", "Carl"]
        )
        old = {"street": "Altweg", "house_number": "1", "postal_code": "8000"}
        address = anna.postaladdresses.create(**old, city="Zürich")
        bea.postaladdresses.create(**old, city="Zürich ", type="Office")
        carl.postaladdresses.create(**old, city="Zürich")
        home = carl.postaladdresses.create(**old, city="Bern", type="Home")
        self.client.force_login(anna.primary_contact)

        response = self.client.get(organization.urls["detail"])
        self.assertContains(response, "Altweg 1, 8000 Zürich")
        self.assertContains(response, "Anna Nachname, Bea Nachname, Carl Nachname")
        url = f"{organization.urls['postal_address']}?address={address.pk}"
        self.assertContains(response, url.replace("&", "&amp;"))

        response = self.client.get(url)
        self.assertContains(response, 'value="Altweg"')
        response = self.client.get(f"{organization.urls['postal_address']}?address=0")
        self.assertEqual(response.status_code, 404)

        response = self.client.post(
            url,
            {
                "street": "Neuweg",
                "house_number": "2",
                "postal_code": "8001",
                "city": "Zürich",
                "country": "CH",
                "people": [anna.pk, bea.pk],
            },
        )
        self.assertRedirects(response, organization.urls["detail"])
        self.assertEqual(
            [
                (a.person, a.type, a.street, a.city)
                for a in organization_postal_addresses(organization)
                for a in a["addresses"]
            ],
            [
                (anna, "Work", "Neuweg", "Zürich"),
                (bea, "Office", "Neuweg", "Zürich"),
                (carl, "Work", "Altweg", "Zürich"),
            ],
        )
        self.assertEqual(list(Person.objects.search("Neuweg")), [anna, bea])
        home.refresh_from_db()
        self.assertEqual(home.street, "Altweg")

    def test_organization_phone_number(self):
        """Organizations have a central phone number which is shown on their
        people; it's normalized like those of people, merging takes it over"""
        organization = factories.OrganizationFactory.create(
            phone_number="044 123 45 67"
        )
        organization.full_clean()
        self.assertEqual(organization.phone_number, "+41441234567")
        organization.save()
        person = factories.PersonFactory.create(organization=organization)
        self.client.force_login(person.primary_contact)

        for url in [organization.urls["detail"], person.urls["detail"]]:
            response = self.client.get(url)
            self.assertContains(response, 'href="tel:+41441234567"')
            self.assertContains(response, "+41 44 123 45 67")

        organization.phone_number = "123"
        with self.assertRaises(ValidationError):
            organization.full_clean()

        keep = factories.OrganizationFactory.create()
        organization.phone_number = "+41441234567"
        merge_organizations(duplicate=organization, keep=keep)
        keep.refresh_from_db()
        self.assertEqual(keep.phone_number, "+41441234567")

    def test_organization_statistics_sold(self):
        """Sold is the accepted offers of the organization's projects,
        without budget transfers to and from other projects"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
        offer.status = Offer.ACCEPTED
        offer.save()
        BudgetTransfer.objects.create(
            from_project=project,
            to_project=factories.ProjectFactory.create(),
            title="Budget",
            amount=300,
            created_by=project.owned_by,
        )
        self.assertEqual(project.customer.statistics["sold"], offer.total_excl_tax)

    def test_merge_organization_notes(self):
        """Merging organizations keeps the duplicate's notes, like people"""
        keep = factories.OrganizationFactory.create(notes="Keep")
        duplicate = factories.OrganizationFactory.create(notes="Pays late")
        merge_organizations(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertEqual(keep.notes, "Keep\n\nPays late")

        # Differing central details aren't lost
        keep = factories.OrganizationFactory.create(
            email="info@example.com", phone_number="+41441111111"
        )
        duplicate = factories.OrganizationFactory.create(
            email="kontakt@example.com",
            accounts_payable_email="kreditoren@example.com",
            phone_number="+41441111111",
        )
        merge_organizations(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertEqual(
            (keep.email, keep.accounts_payable_email, keep.notes),
            (
                "info@example.com",
                "kreditoren@example.com",
                "Email address: kontakt@example.com",
            ),
        )

        # Also the billing address
        keep = factories.OrganizationFactory.create(
            default_billing_address="Beispiel AG\nMusterweg 1\n8000 Zürich"
        )
        duplicate = factories.OrganizationFactory.create(
            default_billing_address="Beispiel AG\nPostfach\n3000 Bern"
        )
        merge_organizations(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertIn("Beispiel AG\nMusterweg 1", keep.default_billing_address)
        self.assertIn("Postfach\n3000 Bern", keep.notes)

    def test_merge_into_archived_organization(self):
        """Merging active people or open projects into an archived organization
        unarchives it"""
        keep = factories.OrganizationFactory.create(is_archived=True)
        duplicate = factories.OrganizationFactory.create()
        factories.PersonFactory.create(organization=duplicate)
        merge_organizations(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertFalse(keep.is_archived)

        # Archived people leave it archived
        keep.is_archived = True
        keep.save()
        keep.people.update(is_archived=True)
        duplicate = factories.OrganizationFactory.create()
        factories.PersonFactory.create(organization=duplicate, is_archived=True)
        merge_organizations(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertTrue(keep.is_archived)

        # Open projects keep organizations active, also merged ones
        duplicate = factories.OrganizationFactory.create()
        factories.PersonFactory.create(organization=duplicate, is_archived=True)
        factories.ProjectFactory.create(customer=duplicate, contact=None)
        merge_organizations(duplicate=duplicate, keep=keep)
        keep.refresh_from_db()
        self.assertFalse(keep.is_archived)

    def test_organization_email_addresses(self):
        """Organizations have a central and an accounts payable address, the
        central one is shown on their people; merging takes them over"""
        organization = factories.OrganizationFactory.create(
            email="info@example.com", accounts_payable_email="ap@example.com"
        )
        person = factories.PersonFactory.create(organization=organization)
        self.client.force_login(person.primary_contact)

        response = self.client.get(organization.urls["detail"])
        self.assertContains(response, "mailto:info@example.com")
        self.assertContains(response, "mailto:ap@example.com")
        response = self.client.get(person.urls["detail"])
        self.assertContains(response, "mailto:info@example.com")
        self.assertNotContains(response, "ap@example.com")

        keep = factories.OrganizationFactory.create(email="keep@example.com")
        merge_organizations(duplicate=organization, keep=keep)
        keep.refresh_from_db()
        self.assertEqual(
            (keep.email, keep.accounts_payable_email),
            ("keep@example.com", "ap@example.com"),
        )

    def test_create_person_with_preselected_organization(self):
        """Adding a person to an existing org. preselects the organization"""
        organization = factories.OrganizationFactory.create(name="ABCD")
        self.client.force_login(organization.primary_contact)

        response = self.client.get(
            Person.urls["create"] + f"?organization={organization.pk}"
        )
        self.assertContains(response, 'value="ABCD"')

    def test_organization_detail(self):
        """The organization detail page contains the recent projects,
        invoices and offers"""
        organization = factories.OrganizationFactory.create()
        self.client.force_login(organization.primary_contact)

        response = self.client.get(organization.urls["detail"])
        self.assertContains(response, "Recent projects")
        self.assertContains(response, "Recent invoices")
        self.assertContains(response, "Recent offers")

    def test_organization_recurring_invoices(self):
        """The organization detail page lists open recurring invoices"""
        open_ri = factories.RecurringInvoiceFactory.create(title="Hosting")
        organization = open_ri.customer
        factories.RecurringInvoiceFactory.create(
            customer=organization,
            title="Old maintenance",
            ends_on=dt.date.today() - dt.timedelta(days=1),
        )
        self.client.force_login(organization.primary_contact)

        response = self.client.get(organization.urls["detail"])
        self.assertContains(response, "Hosting")
        self.assertNotContains(response, "Old maintenance")
        self.assertContains(response, f"/recurring-invoices/?org={organization.pk}")
        self.assertContains(
            response, f"/recurring-invoices/create/?customer={organization.pk}"
        )

    def test_organization_deals(self):
        """The organization detail page lists its deals with the DEALS
        feature"""
        deal = factories.DealFactory.create(title="Pitch")
        organization = deal.customer
        self.client.force_login(organization.primary_contact)

        response = self.client.get(organization.urls["detail"])
        self.assertContains(response, "Recent deals")
        self.assertContains(response, "Pitch")
        self.assertContains(response, f"/deals/?org={organization.pk}&amp;s=all")

        with override_settings(FEATURES={FEATURES.DEALS: F.NEVER}):
            response = self.client.get(organization.urls["detail"])
            self.assertNotContains(response, "Recent deals")

    def test_archived_organization_detail(self):
        """Archived organizations get a badge like archived people"""
        organization = factories.OrganizationFactory.create(
            name="Beispiel AG", is_archived=True
        )
        self.client.force_login(organization.primary_contact)
        response = self.client.get(organization.urls["detail"])
        heading = re.search(r"<h1.*?</h1>", response.content.decode(), re.DOTALL)[0]
        self.assertIn("wb-title-badge", heading)
        self.assertNotIn("(archived)", heading)

    def test_person_detail(self):
        """The person detail page lists the projects, deals and invoices the
        person is the contact of"""
        project = factories.ProjectFactory.create(title="Relaunch")
        person = project.contact
        factories.DealFactory.create(contact=person, title="Pitch")
        self.client.force_login(person.primary_contact)

        response = self.client.get(person.urls["detail"])
        self.assertContains(response, "Relaunch")
        self.assertContains(response, "Pitch")
        self.assertContains(response, "Recent invoices")

    def test_vcard_export(self):
        """Persons' details can be exported as a vCard or mailed to iOS users"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)

        response = self.client.get(person.urls["vcard"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "text/x-vCard;charset=utf-8")

        self.assertEqual(len(mail.outbox), 0)
        response = self.client.get(
            person.urls["vcard"],
            headers={
                "referer": person.urls["detail"],
                "user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 12_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148",
            },
        )
        self.assertRedirects(response, person.urls["detail"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].attachments[0][0], "vcard.vcf")
        self.assertIn("vcard.vcf", html_mail(mail.outbox[0]))

    def test_vcard_mail_fails(self):
        """A vCard which can't be sent (iOS) doesn't claim to have been sent"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)
        with mock.patch(
            "django.core.mail.EmailMessage.send", side_effect=ConnectionRefusedError
        ):
            response = self.client.get(
                person.urls["vcard"],
                headers={"referer": person.urls["detail"], "user-agent": "iPhone"},
                follow=True,
            )
        self.assertNotContains(response, "you have been sent an email")
        self.assertContains(response, "could not be sent")

    def test_vcard(self):
        """Test aspects of the generated vCard export"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(),
            date_of_birth=dt.date(2020, 3, 1),
            notes="Bla",
            job_title="Head of Communications",
        )

        factories.PostalAddressFactory.create(person=person)
        factories.PostalAddressFactory.create(
            person=person, postal_address_override="OVERRIDE"
        )
        person.emailaddresses.create(email="test@example.com", type="work")
        person.phonenumbers.create(phone_number="012 345 678", type="work")

        serialized = person_to_vcard(person).serialize()
        self.assertIn("OVERRIDE", serialized)
        self.assertIn("2020-03-01", serialized)
        self.assertIn("TITLE:Head of Communications", serialized)

    def test_year_of_birth_unknown(self):
        """Birthdays without year are shown, exported and merged without it"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)
        data = person_to_dict(
            person, salutation="Dear John", year_of_birth_unknown="on"
        )
        response = self.client.post(person.urls["update"], data)
        self.assertContains(response, "Enter any year and the day and the month")

        # The start page uses the database's date, travelling doesn't help
        born = (dt.date.today() + dt.timedelta(days=2)).replace(year=2000)
        response = self.client.post(
            person.urls["update"], data | {"date_of_birth": born.isoformat()}
        )
        self.assertRedirects(response, person.urls["detail"])
        person.refresh_from_db()
        self.assertTrue(person.year_of_birth_unknown)
        self.assertEqual(person.birthday, born.strftime("%d.%m."))
        self.assertContains(
            self.client.get(person.urls["detail"]), f"{person.birthday}<"
        )
        self.assertContains(self.client.get("/"), f"{person.birthday}<")

        serialized = person_to_vcard(person).serialize()
        self.assertIn(
            f"BDAY;X-APPLE-OMIT-YEAR=1604:{born.replace(year=1604).isoformat()}",
            serialized,
        )

        # A full date of birth wins when merging
        duplicate = factories.PersonFactory.create(date_of_birth=dt.date(1980, 2, 28))
        merge_people(duplicate=duplicate, keep=person)
        person.refresh_from_db()
        self.assertEqual(person.date_of_birth, dt.date(1980, 2, 28))
        self.assertFalse(person.year_of_birth_unknown)

    def test_maps_url(self):
        """Person.get_maps_url returns a maps URL"""
        address = factories.PostalAddressFactory.build()
        self.assertIn("google.com/maps", address.get_maps_url())

        address = factories.PostalAddress()
        self.assertIsNone(address.get_maps_url())

    def test_person_stringification(self):
        """Persons' and postal addresses' string representation matches expectations"""

        organization = factories.OrganizationFactory.build(name="Employer A")
        person = factories.PersonFactory.build(
            organization=organization, given_name="Hans", family_name="Wurst"
        )

        self.assertEqual(str(person), "Hans Wurst")
        self.assertEqual(person.name_with_organization, "Employer A / Hans Wurst")

        home = factories.PostalAddressFactory.build(
            person=person,
            type="home",
            street="Street",
            house_number="42",
            postal_code="8000",
            city="Zürich",
        )

        work = factories.PostalAddressFactory.build(
            person=person,
            type="work",
            street="Other street",
            house_number="42",
            postal_code="8000",
            city="Zürich",
        )

        self.assertEqual(
            home.postal_address,
            """\
Hans Wurst
Street 42
8000 Zürich""",
        )

        self.assertEqual(
            work.postal_address,
            """\
Employer A
Hans Wurst
Other street 42
8000 Zürich""",
        )

        organization.is_private_person = True
        self.assertEqual(
            work.postal_address,
            """\
Hans Wurst
Other street 42
8000 Zürich""",
        )

        person = factories.PersonFactory.build(given_name="Fritz", family_name="Muster")
        self.assertEqual(str(person), "Fritz Muster")
        self.assertEqual(person.name_with_organization, "Fritz Muster")

    def test_autocomplete_filter(self):
        """autocomplete_filter test"""
        rf = RequestFactory()
        req = rf.get("/?only_employees=on")

        factories.PersonFactory.create()
        self.assertEqual(
            list(autocomplete_filter(request=req, queryset=Person.objects.all())), []
        )

    def test_autocomplete_archived(self):
        """Filters find archived contacts too, after the active ones; forms
        assigning contacts only propose active ones"""
        active = factories.OrganizationFactory.create(name="Beispiel AG")
        archived = factories.OrganizationFactory.create(
            name="Beispiel GmbH", is_archived=True
        )
        person = factories.PersonFactory.create(
            given_name="Hans", family_name="Muster", organization=active
        )
        archived_person = factories.PersonFactory.create(
            given_name="Hans", family_name="Muster", is_archived=True
        )
        self.client.force_login(person.primary_contact)

        def autocomplete(url):
            return [
                result["value"] for result in self.client.get(url).json()["results"]
            ]

        url = "/contacts/organizations/autocomplete/?q=Beispiel"
        self.assertEqual(autocomplete(url), [active.pk])
        self.assertEqual(
            autocomplete(url + "&include_archived=on"), [active.pk, archived.pk]
        )
        url = "/contacts/people/autocomplete/?q=Muster"
        self.assertEqual(autocomplete(url), [person.pk])
        self.assertEqual(
            autocomplete(url + "&include_archived=on"),
            [person.pk, archived_person.pk],
        )

        # The filter of the projects list, but not the project form
        autocomplete_url = "/contacts/organizations/autocomplete/"
        self.assertContains(
            self.client.get("/projects/"),
            f'data-autocomplete-url="{autocomplete_url}?include_archived=on"',
        )
        self.assertContains(
            self.client.get("/projects/create/"),
            f'data-autocomplete-url="{autocomplete_url}"',
        )

        # The search marks archived contacts and lists them last
        content = self.client.get("/search/?q=Beispiel").content.decode()
        self.assertIn("Beispiel GmbH (archived)", content)
        self.assertLess(
            content.index(active.get_absolute_url() + '"'),
            content.index(archived.get_absolute_url() + '"'),
        )
        groups = {
            group["type"]: group
            for group in self.client.get("/api/search/?q=Muster").json()
        }
        self.assertEqual(
            [item["id"] for item in groups["people"]["items"]],
            [person.pk, archived_person.pk],
        )
        # The list shows what the search counts
        self.assertContains(
            self.client.get(groups["people"]["url"]),
            archived_person.get_absolute_url(),
        )

    def test_archived_str(self):
        """__str__ of archived persons and organizations mentions the archival"""
        person = factories.PersonFactory.build(
            given_name="Test", family_name="Just", is_archived=True
        )
        self.assertEqual(str(person), "Test Just (archived)")

        organization = factories.OrganizationFactory.build(
            name="Test", is_archived=True
        )
        self.assertEqual(str(organization), "Test (archived)")


class PersonAdminTest(TestCase):
    def test_search_text(self):
        """The admin saves people before their email addresses, the search
        finds the new ones anyway"""
        self.client.force_login(factories.UserFactory.create(is_admin=True))
        workbench = SimpleNamespace(
            **vars(settings.WORKBENCH) | {"READ_WRITE_ADMIN": True}
        )
        self.enterContext(override_settings(WORKBENCH=workbench))
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(type="work", email="old@example.com")
        person.save()

        data = {
            "given_name": person.given_name,
            "family_name": person.family_name,
            "primary_contact": person.primary_contact_id,
            "salutation": "Frau",
            "address": "Frau",
        }
        for prefix in ["phonenumbers", "emailaddresses", "postaladdresses"]:
            data |= {f"{prefix}-TOTAL_FORMS": 0, f"{prefix}-INITIAL_FORMS": 0}
        response = self.client.post(
            f"/admin/contacts/person/{person.pk}/change/",
            data
            | {
                "emailaddresses-TOTAL_FORMS": 1,
                "emailaddresses-INITIAL_FORMS": 1,
                "emailaddresses-0-id": email.pk,
                "emailaddresses-0-person": person.pk,
                "emailaddresses-0-type": "work",
                "emailaddresses-0-position": 0,
                "emailaddresses-0-email": "new@example.com",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(Person.objects.search("new@example.com")), [person])
        self.assertEqual(list(Person.objects.search("old@example.com")), [])


class ArchiveContactsTest(TestCase):
    def test_merged_recent_duplicate_keeps_contacts(self):
        """Details and people merged in from recent duplicates are recent
        changes of the contacts kept"""
        keep = factories.PersonFactory.create()
        organization = factories.OrganizationFactory.create()
        LoggedAction.objects.update(
            created_at=timezone.now() - dt.timedelta(days=6 * 365)
        )
        duplicate = factories.PersonFactory.create()
        duplicate.emailaddresses.create(email="new@example.com")
        self.addCleanup(set_user_name, "")
        set_user_name(factories.UserFactory.create())
        merge_people(duplicate=duplicate, keep=keep)
        cutoff = timezone.now() - dt.timedelta(days=5 * 365)
        self.assertNotIn(keep, set(tasks.unused_people(cutoff)))

        # The person merged in is archived later, the organization kept
        # still has been used recently
        duplicate = factories.OrganizationFactory.create()
        factories.PersonFactory.create(organization=duplicate, is_archived=True)
        merge_organizations(duplicate=duplicate, keep=organization)
        self.assertNotIn(organization, set(tasks.unused_organizations(cutoff)))

    def test_unused_contacts(self):
        """People unused for five years and only in archived groups are
        archived"""
        cutoff = timezone.now() + dt.timedelta(days=1)  # Every change is older
        organization = factories.OrganizationFactory.create()
        unused = factories.PersonFactory.create(organization=organization)
        in_group = factories.PersonFactory.create(organization=organization)
        group = Group.objects.create(title="Newsletter 2015")
        in_group.groups.add(group)
        contact = factories.ProjectFactory.create().contact
        user = factories.UserFactory.create()
        user.person = factories.PersonFactory.create()
        user.save()

        def unused_people():
            return set(tasks.unused_people(cutoff))

        self.assertEqual(unused_people(), {unused})
        self.assertEqual(set(tasks.unused_organizations(cutoff)), set())
        self.assertNotIn(contact, unused_people())

        group.is_archived = True
        group.save()
        self.assertEqual(unused_people(), {unused, in_group})

        # Recent changes keep contacts
        self.assertEqual(
            set(tasks.unused_people(timezone.now() - dt.timedelta(days=1))), set()
        )

        # The audit log shows the contacts as changed long ago
        LoggedAction.objects.update(
            created_at=timezone.now() - dt.timedelta(days=6 * 365)
        )
        tasks.archive_unused_contacts()
        unused.refresh_from_db()
        organization.refresh_from_db()
        self.assertTrue(unused.is_archived)
        # Organizations whose people are all archived are archived too
        self.assertTrue(organization.is_archived)
        self.assertFalse(Person.objects.get(pk=contact.pk).is_archived)
        self.assertFalse(Person.objects.get(pk=user.person.pk).is_archived)

    def test_changes_by_people_keep_contacts(self):
        """Changes by people keep contacts, those of data migrations and
        tasks don't (creating contacts does, whoever did it)"""
        self.addCleanup(set_user_name, "")
        cutoff = timezone.now() - dt.timedelta(days=5 * 365)
        user = factories.UserFactory.create()
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(email="hans@example.com")
        LoggedAction.objects.update(
            created_at=timezone.now() - dt.timedelta(days=6 * 365)
        )

        set_user_name("Migrations")
        PersonDetail = type(email)
        PersonDetail.objects.filter(pk=email.pk).update(position=7)
        Person.objects.filter(pk=person.pk).update(notes="Migrated")
        set_user_name("Fairy tasks")
        Person.objects.filter(pk=person.pk).update(notes="Tidied")
        self.assertIn(person, set(tasks.unused_people(cutoff)))

        set_user_name(user)
        PersonDetail.objects.filter(pk=email.pk).update(email="muster@example.com")
        self.assertNotIn(person, set(tasks.unused_people(cutoff)))

        set_user_name("Fairy tasks")
        created = factories.PersonFactory.create()
        self.assertNotIn(created, set(tasks.unused_people(cutoff)))

    def test_deals_closed_recently_keep_contacts(self):
        """Deals count by their closing date, like projects"""
        cutoff = timezone.now() - dt.timedelta(days=5 * 365)
        deal = factories.DealFactory.create(
            status=Deal.DECLINED, closed_on=dt.date.today() - dt.timedelta(days=4 * 365)
        )
        Deal.objects.filter(pk=deal.pk).update(
            created_at=timezone.now() - dt.timedelta(days=6 * 365)
        )
        LoggedAction.objects.update(
            created_at=timezone.now() - dt.timedelta(days=6 * 365)
        )
        self.assertNotIn(deal.contact, set(tasks.unused_people(cutoff)))
        Deal.objects.filter(pk=deal.pk).update(
            closed_on=dt.date.today() - dt.timedelta(days=6 * 365)
        )
        self.assertIn(deal.contact, set(tasks.unused_people(cutoff)))

    def test_open_invoices_keep_contacts(self):
        """Sent invoices which haven't been paid and invoices in preparation
        keep their contacts, however old they are"""
        cutoff = timezone.now() - dt.timedelta(days=5 * 365)
        long_ago = dt.date.today() - dt.timedelta(days=6 * 365)
        project = factories.ProjectFactory.create(closed_on=long_ago)
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.SENT,
            invoiced_on=long_ago,
            due_on=long_ago,
        )
        Invoice.objects.filter(pk=invoice.pk).update(
            created_at=timezone.now() - dt.timedelta(days=6 * 365)
        )
        Project.objects.filter(pk=project.pk).update(
            created_at=timezone.now() - dt.timedelta(days=6 * 365)
        )
        LoggedAction.objects.update(
            created_at=timezone.now() - dt.timedelta(days=6 * 365)
        )
        self.assertNotIn(invoice.contact, set(tasks.unused_people(cutoff)))

        Invoice.objects.filter(pk=invoice.pk).update(status=Invoice.IN_PREPARATION)
        self.assertNotIn(invoice.contact, set(tasks.unused_people(cutoff)))

        Invoice.objects.filter(pk=invoice.pk).update(
            status=Invoice.PAID, closed_on=long_ago
        )
        self.assertIn(invoice.contact, set(tasks.unused_people(cutoff)))

    def test_groups_keep_people_only(self):
        """Groups don't keep organizations without active people"""
        cutoff = timezone.now() + dt.timedelta(days=1)  # Every change is older
        group = Group.objects.create(title="Industry")
        organization = factories.OrganizationFactory.create()
        organization.groups.add(group)
        self.assertEqual(set(tasks.unused_organizations(cutoff)), {organization})

    @override_settings(BREVO_WEBHOOK_URL="https://brevo.example.com/hook")
    def test_brevo_person_without_logged_insert(self):
        """People whose creation isn't in the audit log (anymore) are sent too"""
        person = factories.PersonFactory.create()
        LoggedAction.objects.filter(
            table_name=Person._meta.db_table, action="I"
        ).delete()
        person.emailaddresses.create(email="test@example.com")

        with mock.patch("workbench.contacts.tasks.api.post") as post:
            tasks.upload_contacts_to_brevo()

        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["json"]["email"], "test@example.com")
        self.assertEqual(post.call_args.kwargs["json"]["created_at"], "")

    def test_brevo_archived_groups(self):
        """Archived groups aren't sent to Brevo"""
        person = factories.PersonFactory.create()
        person.groups.add(
            Group.objects.create(title="Newsletter"),
            Group.objects.create(title="Newsletter 2015", is_archived=True),
        )
        person.emailaddresses.create(email="test@example.com")

        with mock.patch("workbench.contacts.tasks.api.post") as post:
            tasks.upload_contacts_to_brevo()

        self.assertEqual(post.call_args.kwargs["json"]["groups"], "Newsletter")

    @override_settings(BREVO_WEBHOOK_URL="https://brevo.example.com/hook")
    def test_brevo_preferred_email(self):
        """Brevo gets the preferred email address, like the contact list"""
        person = factories.PersonFactory.create()
        person.emailaddresses.create(email="work@example.com", type="Work")
        person.emailaddresses.create(email="home@example.com", type="Home")
        self.assertEqual(person.emailaddresses.first().email, "work@example.com")

        with mock.patch("workbench.contacts.tasks.api.post") as post:
            tasks.upload_contacts_to_brevo()

        self.assertEqual(post.call_args.kwargs["json"]["email"], "work@example.com")

    @override_settings(BREVO_WEBHOOK_URL="https://brevo.example.com/hook")
    def test_brevo_failures(self):
        """A failed request doesn't stop the upload of the others"""
        for email in ["a@example.com", "b@example.com"]:
            factories.PersonFactory.create().emailaddresses.create(email=email)

        with mock.patch(
            "workbench.contacts.tasks.api.post",
            side_effect=requests.ConnectionError("down"),
        ) as post:
            tasks.upload_contacts_to_brevo()
        self.assertEqual(post.call_count, 2)

        # Error responses are failures too
        response = mock.Mock()
        response.raise_for_status.side_effect = requests.HTTPError("500")
        with mock.patch(
            "workbench.contacts.tasks.api.post", return_value=response
        ) as post:
            tasks.upload_contacts_to_brevo()
        self.assertEqual(post.call_count, 2)
        response.raise_for_status.assert_called()

    def test_all_relations_known(self):
        """New relations to contacts keep them active until it's decided
        which of their objects count as recent use"""
        recent = tasks._recent(timezone.now())
        for model in [Person, Organization]:
            for field in tasks._reverse_relations(model):
                with self.subTest(model=model, field=field):
                    self.assertIn(field.related_model, recent)


class GroupsTest(TestCase):
    def test_groups(self):
        """Groups are managed in Workbench, archived ones aren't offered"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.post(
            Group.urls["create"],
            {"modal-title": "Newsletter"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        group = Group.objects.get()
        person = factories.PersonFactory.create()
        person.groups.add(group)

        response = self.client.get(Group.urls["list"])
        self.assertContains(response, "Newsletter")
        self.assertContains(response, "1 person")

        # Sorted by title, counting doesn't change that
        Group.objects.create(title="b-list")
        Group.objects.create(title="Alumni")
        content = self.client.get(Group.urls["list"]).content.decode()
        self.assertLess(content.index("Alumni"), content.index("b-list"))
        self.assertLess(content.index("b-list"), content.index("Newsletter"))

        response = self.client.post(
            group.urls["update"],
            {"modal-title": "Newsletter 2015", "modal-is_archived": "on"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        link = f'href="{group.get_absolute_url()}"'
        self.assertNotContains(self.client.get(Group.urls["list"]), link)
        self.assertContains(self.client.get(Group.urls["list"] + "?s=archived"), link)

        # Archived groups are offered only to contacts already in them
        other = factories.PersonFactory.create()
        response = self.client.get(other.urls["update"])
        self.assertNotContains(response, "Newsletter 2015")
        response = self.client.get(person.urls["update"])
        self.assertContains(response, "Newsletter 2015")

    def test_pinned_groups(self):
        """Pinned groups come first, everywhere groups are listed"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        Group.objects.create(title="Alumni")
        company = Group.objects.create(title="Zeta Team")
        response = self.client.post(
            company.urls["update"],
            {"modal-title": "Zeta Team", "modal-is_pinned": "on"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(
            [group.title for group in Group.objects.all()], ["Zeta Team", "Alumni"]
        )

        person = factories.PersonFactory.create()
        person.groups.set(Group.objects.all())
        self.assertEqual(
            [group.title for group in person.all_groups()], ["Zeta Team", "Alumni"]
        )
        for url in [Group.urls["list"], Person.urls["list"], person.urls["update"]]:
            with self.subTest(url=url):
                content = self.client.get(url).content.decode()
                self.assertLess(content.index("Zeta Team"), content.index("Alumni"))

    def test_group_titles_are_unique(self):
        """Titles of groups are unique, also archived ones, case-insensitive"""
        Group.objects.create(title="Christmas", is_archived=True)
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            Group.urls["create"],
            {"modal-title": "CHRISTMAS"},
            headers=MODAL,
        )
        self.assertContains(response, "A group with this title exists already.")
        self.assertEqual(Group.objects.count(), 1)

    def test_unique_titles_migration(self):
        """Existing duplicates get a suffix, the oldest group keeps its title"""
        migration = importlib.import_module(
            "workbench.contacts.migrations.0018_unique_group_titles"
        )
        with connection.cursor() as cursor:
            cursor.execute("DROP INDEX contacts_group_unique_title")
        first = Group.objects.create(title="Christmas")
        Group.objects.create(title="christmas", is_archived=True)
        Group.objects.create(title="Newsletter")
        migration.rename_duplicates(apps, None)
        first.refresh_from_db()
        self.assertEqual(first.title, "Christmas")
        [renamed] = Group.objects.filter(is_archived=True)
        self.assertRegex(renamed.title, r"^christmas \([0-9a-f]{6}\)$")
        self.assertTrue(Group.objects.filter(title="Newsletter").exists())

    def test_group_filter(self):
        """Archived groups are offered separately in the filters"""
        self.client.force_login(factories.UserFactory.create())
        Group.objects.create(title="Team")
        Group.objects.create(title="Newsletter 2015", is_archived=True)
        for url in ["/contacts/people/", "/contacts/organizations/"]:
            with self.subTest(url=url):
                content = self.client.get(url).content.decode()
                self.assertLess(
                    content.index('<optgroup label="Active">'),
                    content.index(">Team</option>"),
                )
                self.assertLess(
                    content.index('<optgroup label="Archived">'),
                    content.index(">Newsletter 2015</option>"),
                )

    def test_no_group_filter(self):
        """The no group filter lists active people without an active group"""
        self.client.force_login(factories.UserFactory.create())
        archived = Group.objects.create(title="Newsletter 2015", is_archived=True)
        grouped = factories.PersonFactory.create(given_name="Grouped")
        grouped.groups.set([Group.objects.create(title="Team")])
        factories.PersonFactory.create(given_name="Groupless")
        factories.PersonFactory.create(given_name="Formerly").groups.set([archived])
        factories.PersonFactory.create(given_name="Gone", is_archived=True)

        response = self.client.get("/contacts/people/?s=no-group")
        self.assertNotContains(response, "Grouped Nachname")
        self.assertContains(response, "Groupless Nachname")
        self.assertContains(response, "Formerly Nachname")
        self.assertNotContains(response, "Gone Nachname")

    def test_missing_postal_address(self):
        """The defined search finds people without a complete postal address,
        e.g. the members of a group for a mailing"""
        self.client.force_login(factories.UserFactory.create())
        complete = factories.PersonFactory.create(given_name="Complete")
        complete.postaladdresses.create(
            street="Hauptstrasse", house_number="1", postal_code="8000", city="Zürich"
        )
        incomplete = factories.PersonFactory.create(given_name="Incomplete")
        incomplete.postaladdresses.create(street="Hauptstrasse", city="Zürich")
        override = factories.PersonFactory.create(given_name="Override")
        override.postaladdresses.create(
            street="-", city="-", postal_address_override="Postfach\n8000 Zürich"
        )
        factories.PersonFactory.create(given_name="Missing")
        factories.PersonFactory.create(given_name="Gone", is_archived=True)

        # Complete addresses which don't print well
        def address(name, organization=None, **kwargs):
            person = factories.PersonFactory.create(
                given_name=name,
                organization=factories.OrganizationFactory.create(name=organization)
                if organization
                else None,
            )
            person.postaladdresses.create(
                **{"street": "Musterweg", "postal_code": "8000", "city": "Zürich"}
                | kwargs
            )

        address("Box", street="", post_office_box="Postfach 12")
        address("Abroad", postal_code="80331", city="München", country="DE")
        address("Department", "Beispiel AG", address_suffix="Abteilung Kommunikation")
        address("Linebreak", street="Musterweg 1\r\nPostfach")
        address("Placeholder", street="-", post_office_box="Postfach")
        address("Orgaddress", "Beispiel AG\r\nMusterweg 1\r\n8000 Zürich")
        address("Repeated", "Beispiel AG", address_suffix="Beispiel AG, Kommunikation")
        address("Nocode", postal_address_override="Beispiel AG\nMusterweg 1")
        address("Shortcode", postal_code="800")

        response = self.client.get("/contacts/people/?s=missing-postal-address")
        for name in ["Box", "Abroad", "Department"]:
            self.assertNotContains(response, f"{name} Nachname")
        for name in ["Linebreak", "Placeholder", "Orgaddress", "Repeated", "Nocode"]:
            self.assertContains(response, f"{name} Nachname")
        self.assertContains(response, "Shortcode Nachname")
        self.assertNotContains(response, "Complete Nachname")
        self.assertContains(response, "Incomplete Nachname")
        self.assertNotContains(response, "Override Nachname")
        self.assertContains(response, "Missing Nachname")
        self.assertNotContains(response, "Gone Nachname")

        data = self.client.get(
            "/api/contacts/people/", {"missing_postal_address": "true"}
        ).json()
        self.assertEqual(
            {p["given_name"] for p in data["items"]},
            {
                "Incomplete",
                "Missing",
                "Linebreak",
                "Placeholder",
                "Orgaddress",
                "Repeated",
                "Nocode",
                "Shortcode",
            },
        )

    def test_post_office_box(self):
        """The address suffix (c/o, department) comes before the street, the
        post office box after it, as Swiss Post wants it; a post office box
        doesn't need a street"""
        person = factories.PersonFactory.create(
            given_name="Hans",
            family_name="Muster",
            organization=factories.OrganizationFactory.create(name="Beispiel AG"),
        )
        address = PostalAddress(
            person=person,
            street="Hauptstrasse",
            house_number="1",
            address_suffix="c/o Beispiel GmbH",
            post_office_box="Postfach 686",
            postal_code="8000",
            city="Zürich",
        )
        address.full_clean()
        self.assertEqual(
            address.postal_address,
            "Beispiel AG\nHans Muster\nc/o Beispiel GmbH\nHauptstrasse 1"
            "\nPostfach 686\n8000 Zürich",
        )

        address.street = address.house_number = ""
        address.full_clean()
        address.save()
        self.assertEqual(
            address.postal_address,
            "Beispiel AG\nHans Muster\nc/o Beispiel GmbH\nPostfach 686\n8000 Zürich",
        )
        self.assertFalse(
            Person.objects.filter(pk=person.pk).without_complete_postal_address()
        )

        # Small organizations sometimes have neither (Verein, 8000 Zürich)
        address.post_office_box = address.address_suffix = ""
        address.full_clean()
        self.assertEqual(
            address.postal_address, "Beispiel AG\nHans Muster\n8000 Zürich"
        )
        address.save()
        self.assertFalse(
            Person.objects.filter(pk=person.pk).without_complete_postal_address()
        )

    def test_member_counts(self):
        """People and organizations are counted independently of each other"""
        group = Group.objects.create(title="Newsletter")
        Group.objects.create(title="Empty")
        for archived in [False, False, True]:
            factories.PersonFactory.create(is_archived=archived).groups.add(group)
        for archived in [False, True, True, True]:
            factories.OrganizationFactory.create(is_archived=archived).groups.add(group)

        form = GroupSearchForm({}, request=RequestFactory().get("/"))
        self.assertTrue(form.is_valid())
        counts = {
            g.title: (
                g.people_count,
                g.organizations_count,
                g.archived_people_count,
                g.archived_organizations_count,
            )
            for g in form.filter(Group.objects.all())
        }
        self.assertEqual(counts, {"Newsletter": (2, 1, 1, 3), "Empty": (0, 0, 0, 0)})

    def test_archived_members(self):
        """Lists of a group leave out archived contacts but say how many there are"""
        self.client.force_login(factories.UserFactory.create())
        group = Group.objects.create(title="Newsletter")
        active = factories.PersonFactory.create(family_name="Active")
        archived = factories.PersonFactory.create(family_name="Gone", is_archived=True)
        active.groups.add(group)
        archived.groups.add(group)

        content = self.client.get(Group.urls["list"]).content.decode()
        self.assertIn("1 person", content)
        self.assertIn("1 archived", content)
        self.assertIn(f'href="/contacts/organizations/?g={group.pk}"', content)

        response = self.client.get(group.get_absolute_url())
        self.assertContains(response, "This group also contains 1 archived contact.")
        self.assertNotContains(response, "Gone")
        # Asking for all contacts shows them, the note isn't needed then
        response = self.client.get(group.get_absolute_url() + "&s=all")
        self.assertNotContains(response, "archived contact")

    def test_archived_filter(self):
        """The archived contacts of a group can be listed on their own"""
        self.client.force_login(factories.UserFactory.create())
        group = Group.objects.create(title="Newsletter")
        factories.PersonFactory.create(family_name="Current").groups.add(group)
        factories.OrganizationFactory.create(name="Current Ltd").groups.add(group)
        factories.PersonFactory.create(family_name="Gone", is_archived=True).groups.add(
            group
        )
        factories.OrganizationFactory.create(
            name="Gone Ltd", is_archived=True
        ).groups.add(group)

        response = self.client.get(group.get_absolute_url())
        self.assertContains(response, f'href="?g={group.pk}&amp;s=archived"')

        for url in [Person.urls["list"], Organization.urls["list"]]:
            response = self.client.get(f"{url}?g={group.pk}&s=archived")
            self.assertContains(response, "Gone")
            self.assertNotContains(response, "Current")
            self.assertNotContains(response, "archived contact")


class OrganizationGroupsTest(TestCase):
    """Groups which apply to organizations (e.g. industries) are joined by
    people through their organization"""

    def setUp(self):
        deactivate_all()
        self.industry = Group.objects.create(
            title="Industry", applies_to_organizations=True
        )
        self.newsletter = Group.objects.create(title="Newsletter")
        self.organization = factories.OrganizationFactory.create()
        self.organization.groups.add(self.industry)
        self.person = factories.PersonFactory.create(organization=self.organization)
        self.person.groups.add(self.newsletter)

    def test_flag_moves_memberships(self):
        """Applying a group to organizations moves the memberships of people
        with an organization to their organization"""
        group = Group.objects.create(title="Film")
        self.person.groups.add(group)
        alone = factories.PersonFactory.create()
        alone.groups.add(group)

        self.client.force_login(self.person.primary_contact)
        response = self.client.post(
            group.urls["update"],
            {"modal-title": "Film", "modal-applies_to_organizations": "on"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(set(self.person.groups.all()), {self.newsletter})
        self.assertEqual(set(self.organization.groups.all()), {self.industry, group})
        self.assertEqual(set(alone.groups.all()), {group})

    def test_flag_off_moves_memberships_back(self):
        """Groups which don't apply to organizations anymore keep their
        members: the people of the organizations join them"""
        alone = factories.PersonFactory.create()
        alone.groups.add(self.industry)

        self.client.force_login(self.person.primary_contact)
        response = self.client.post(
            self.industry.urls["update"],
            {"modal-title": "Industry"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(
            set(self.person.groups.all()), {self.newsletter, self.industry}
        )
        self.assertEqual(set(self.organization.groups.all()), set())
        self.assertEqual(set(alone.groups.all()), {self.industry})

    def test_person_form(self):
        """The person form shows the groups of the organization too, changes
        to groups which apply to organizations go to the organization"""
        film = Group.objects.create(title="Film", applies_to_organizations=True)
        self.client.force_login(self.person.primary_contact)
        response = self.client.get(self.person.urls["update"])
        self.assertEqual(
            set(response.context["form"].initial["groups"]),
            {self.industry.pk, self.newsletter.pk},
        )

        response = self.client.post(
            self.person.urls["update"],
            person_to_dict(
                self.person,
                salutation="Dear John",
                groups=[film.pk, self.newsletter.pk],
            ),
        )
        self.assertRedirects(response, self.person.urls["detail"])
        self.assertEqual(set(self.person.groups.all()), {self.newsletter})
        self.assertEqual(set(self.organization.groups.all()), {film})

    def test_person_without_organization(self):
        """People without an organization are in such groups themselves"""
        person = factories.PersonFactory.create()
        self.client.force_login(person.primary_contact)
        response = self.client.post(
            person.urls["update"],
            person_to_dict(person, salutation="Dear John", groups=[self.industry.pk]),
        )
        self.assertRedirects(response, person.urls["detail"])
        self.assertEqual(set(person.groups.all()), {self.industry})

    def test_people_list(self):
        """The people list finds and shows people through their organization"""
        self.client.force_login(self.person.primary_contact)
        response = self.client.get(f"/contacts/people/?g={self.industry.pk}")
        self.assertEqual(list(response.context["object_list"]), [self.person])
        self.assertContains(response, ">Industry</a>")

        # Groups which don't apply to organizations don't pass to people
        self.organization.groups.add(self.newsletter)
        other = factories.PersonFactory.create(organization=self.organization)
        response = self.client.get(f"/contacts/people/?g={self.newsletter.pk}")
        self.assertEqual(list(response.context["object_list"]), [self.person])

        response = self.client.get("/contacts/people/?s=no-group")
        self.assertEqual(list(response.context["object_list"]), [])
        self.organization.groups.remove(self.industry)
        response = self.client.get("/contacts/people/?s=no-group")
        self.assertEqual(list(response.context["object_list"]), [other])

    def test_member_counts(self):
        """People are counted through their organization"""
        factories.PersonFactory.create(organization=self.organization)
        self.industry.person_set.add(factories.PersonFactory.create())
        form = GroupSearchForm({}, request=RequestFactory().get("/"))
        self.assertTrue(form.is_valid())
        counts = {g.title: g.people_count for g in form.filter(Group.objects.all())}
        self.assertEqual(counts, {"Industry": 3, "Newsletter": 1})

    def test_detail_and_api(self):
        """The person's detail page and the API list the organization's groups"""
        self.client.force_login(self.person.primary_contact)
        self.assertContains(self.client.get(self.person.urls["detail"]), "Industry")
        response = self.client.get(f"/api/contacts/people/{self.person.pk}/")
        self.assertEqual(response.json()["groups"], ["Industry", "Newsletter"])

    def test_archival(self):
        """Groups which apply to organizations keep their people"""
        cutoff = timezone.now() + dt.timedelta(days=1)  # Every change is older
        self.person.groups.clear()
        self.assertEqual(set(tasks.unused_people(cutoff)), set())
