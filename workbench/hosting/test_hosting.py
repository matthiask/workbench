import datetime as dt

from django.test import TestCase
from django.test.utils import override_settings
from django.utils import translation

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.contacts.merge import merge_people
from workbench.hosting.models import Server, Site, SiteContact
from workbench.invoices.models import RecurringInvoice
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, loaded_form_data


class SiteTest(TestCase):
    def setUp(self):
        self.enterContext(translation.override("en"))

    def test_changed_since_loaded(self):
        """Saving a site or server form opened before it has been changed
        elsewhere warns instead of putting back the old values"""
        site = factories.SiteFactory.create()
        self.client.force_login(site.owned_by)
        for obj in [site, site.server]:
            response = self.client.get(obj.urls["update"])
            data = loaded_form_data(response)
            type(obj).objects.filter(pk=obj.pk).update(notes="Changed")

            response = self.client.post(obj.urls["update"], data)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                list(response.context["form"].warnings), ["changed-since-loaded"]
            )

    def test_parse_host_names(self):
        """Host names are found in pasted URLs and lists, also in those saved
        before; what isn't one stays, the daily check reports it"""
        for value, host_names in [
            ("https://www.Example.com/shop?a=b#c", ["www.example.com"]),
            ("www.example.com/", ["www.example.com"]),
            ("http://user@example.com:8080", ["example.com"]),
            ("//example.com.", ["example.com"]),
            ("z\xfcrich.example.com", ["z\xfcrich.example.com"]),
            (
                "a.example.com, b.example.com;c.example.com",
                ["a.example.com", "b.example.com", "c.example.com"],
            ),
            ("a.example.com\n\nhttps://A.example.com/", ["a.example.com"]),
            ("https://", ["https://"]),
        ]:
            with self.subTest(value=value):
                site = Site(title="www.example.org", domains=value)
                self.assertEqual(site.host_names(), ["www.example.org", *host_names])
        site = Site(title="https://www.example.org/", domains="www.example.org")
        self.assertEqual(site.host_names(), ["www.example.org"])
        site = Site(title="Intranet Beispiel")
        self.assertEqual(site.host_names(), ["intranet beispiel"])

    def test_form_host_names(self):
        """The form saves the host names of pasted URLs"""
        site = factories.SiteFactory.create()
        self.client.force_login(site.owned_by)
        response = self.client.get(site.urls["update"])
        data = loaded_form_data(response) | {
            "title": "https://www.Example.com/",
            "domains": "https://example.com/shop, shop.example.com",
        }
        response = self.client.post(site.urls["update"], data)
        self.assertEqual(response.status_code, 302)
        site.refresh_from_db()
        self.assertEqual(site.title, "www.example.com")
        self.assertEqual(site.domains, "example.com\nshop.example.com")

    def test_problems(self):
        """Active sites need a running recurring invoice (or a reason why
        there's none) and an active contact for outages"""
        site = factories.SiteFactory.create()
        self.assertEqual(
            site.problems(), ["No recurring invoice", "No contact for outages"]
        )
        self.assertEqual(list(Site.objects.with_problems()), [site])

        person = factories.PersonFactory.create()
        SiteContact.objects.create(site=site, person=person, role=SiteContact.IT)
        self.assertIn("No contact for outages", site.problems())

        SiteContact.objects.create(site=site, person=person, role=SiteContact.OUTAGE)
        invoice = factories.RecurringInvoiceFactory.create(
            site=site, ends_on=dt.date.today() - dt.timedelta(days=1)
        )
        self.assertEqual(site.problems(), ["No recurring invoice"])

        invoice.ends_on = dt.date.today()
        invoice.save()
        self.assertEqual(site.problems(), [])
        self.assertEqual(list(Site.objects.with_problems()), [])

        # Archived contacts don't count
        person.is_archived = True
        person.save()
        self.assertEqual(site.problems(), ["No contact for outages"])
        self.assertEqual(
            Site.objects.with_problem_flags().get().problems(),
            ["No contact for outages"],
        )

        site.is_archived = True
        site.save()
        self.assertEqual(site.problems(), [])
        self.assertEqual(list(Site.objects.with_problems()), [])

    def test_delete_with_running_invoices(self):
        """Deleting a site with running recurring invoices warns"""
        site = factories.SiteFactory.create()
        factories.RecurringInvoiceFactory.create(customer=site.customer, site=site)
        self.client.force_login(site.owned_by)
        response = self.client.post(site.urls["delete"])
        self.assertContains(response, 'value="site-has-recurring-invoices"')
        self.assertTrue(Site.objects.filter(pk=site.pk).exists())
        response = self.client.post(
            site.urls["delete"],
            {WarningsForm.ignore_warnings_id: "site-has-recurring-invoices"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Site.objects.filter(pk=site.pk).exists())

    def test_owner_left(self):
        """Active sites whose owner has left have a problem"""
        site = factories.SiteFactory.create(no_invoice_reason="Maintenance contract")
        SiteContact.objects.create(
            site=site, person=factories.PersonFactory.create(), role=SiteContact.OUTAGE
        )
        self.assertEqual(list(Site.objects.with_problems()), [])

        site.owned_by.is_active = False
        site.owned_by.save()
        site.refresh_from_db()
        self.assertEqual(site.problems(), ["Owner has left"])
        self.assertEqual(
            Site.objects.with_problem_flags().get().problem_keys(), ["owner_left"]
        )
        self.assertEqual(list(Site.objects.with_problems()), [site])

    def test_no_invoice_reason(self):
        site = factories.SiteFactory.create(no_invoice_reason="Maintenance contract")
        self.assertEqual(site.problems(), ["No contact for outages"])

    def test_host_names(self):
        site = factories.SiteFactory.create(
            title="www.Example.com", domains="example.com\n\n  shop.example.com \n"
        )
        self.assertEqual(
            site.host_names(), ["www.example.com", "example.com", "shop.example.com"]
        )

    def test_search(self):
        site = factories.SiteFactory.create(
            title="www.example.com", domains="shop.example.org"
        )
        self.assertEqual(list(Site.objects.search("shop.example")), [site])
        self.assertEqual(list(Site.objects.search(site.customer.name)), [site])
        self.assertEqual(list(Site.objects.search(site.server.title)), [site])
        self.assertEqual(list(Site.objects.search("nothing")), [])

    def test_server_outage_contacts(self):
        """The outage contacts of the active sites, each person once"""
        site_a = factories.SiteFactory.create(title="a.example.com")
        site_b = factories.SiteFactory.create(
            title="b.example.com", server=site_a.server
        )
        archived = factories.SiteFactory.create(server=site_a.server, is_archived=True)
        person = factories.PersonFactory.create()
        it = factories.PersonFactory.create()
        for site in [site_a, site_b, archived]:
            SiteContact.objects.create(
                site=site, person=person, role=SiteContact.OUTAGE
            )
            SiteContact.objects.create(site=site, person=it, role=SiteContact.IT)
        SiteContact.objects.create(
            site=archived,
            person=factories.PersonFactory.create(),
            role=SiteContact.OUTAGE,
        )

        contacts = site_a.server.outage_contacts()
        self.assertEqual(contacts, [person])
        self.assertEqual(contacts[0].site_titles, [site_a, site_b])

    def test_outage_emails(self):
        """Every address once, also when several people are reached through
        their organization's or the last one has none"""
        site = factories.SiteFactory.create()
        organization = factories.OrganizationFactory.create(email="info@example.com")
        for name, belongs_to in [("A", organization), ("B", organization), ("C", None)]:
            person = factories.PersonFactory.create(
                given_name=name, organization=belongs_to
            )
            SiteContact.objects.create(
                site=site, person=person, role=SiteContact.OUTAGE
            )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get(site.server.get_absolute_url())
        self.assertContains(response, ">info@example.com</textarea>")

    def test_outage_contacts_central_details(self):
        """Outage contacts without own email address or phone number are
        reached through their organization's central ones"""
        site = factories.SiteFactory.create(title="www.example.com")
        organization = factories.OrganizationFactory.create(
            email="info@example.com", phone_number="+41441111111"
        )
        person = factories.PersonFactory.create(organization=organization)
        SiteContact.objects.create(site=site, person=person, role=SiteContact.OUTAGE)

        [contact] = site.server.outage_contacts()
        self.assertEqual(contact.email, "info@example.com")

        self.client.force_login(site.owned_by)
        response = self.client.get(site.server.get_absolute_url())
        self.assertContains(response, "info@example.com")
        response = self.client.get(site.get_absolute_url())
        self.assertContains(response, 'href="mailto:info@example.com"')
        self.assertContains(response, 'href="tel:+41441111111"')

        response = self.client.get(f"/api/hosting/servers/{site.server.pk}/")
        [outage] = response.json()["outage_contacts"]
        self.assertEqual(outage["email"], "info@example.com")
        self.assertEqual(outage["phone_number"], "+41441111111")
        response = self.client.get(f"/api/hosting/sites/{site.pk}/")
        [contact] = response.json()["contacts"]
        self.assertEqual(contact["email"], "info@example.com")
        self.assertEqual(contact["phone_number"], "+41441111111")

    def test_merge_people(self):
        """Merging people moves their site contacts, without duplicates"""
        site = factories.SiteFactory.create()
        other = factories.SiteFactory.create()
        keep = factories.PersonFactory.create()
        duplicate = factories.PersonFactory.create(organization=keep.organization)
        SiteContact.objects.create(site=site, person=keep, role=SiteContact.OUTAGE)
        SiteContact.objects.create(site=site, person=duplicate, role=SiteContact.OUTAGE)
        SiteContact.objects.create(site=site, person=duplicate, role=SiteContact.IT)
        SiteContact.objects.create(
            site=other, person=duplicate, role=SiteContact.OUTAGE
        )

        merge_people(duplicate=duplicate, keep=keep)

        self.assertEqual(
            sorted(keep.site_contacts.values_list("site", "role")),
            sorted([
                (site.pk, SiteContact.OUTAGE),
                (site.pk, SiteContact.IT),
                (other.pk, SiteContact.OUTAGE),
            ]),
        )

    def test_delete_and_merge_site_contacts(self):
        """Deleting a person who is a site contact warns, merging them into
        someone of another organization names their sites (with HOSTING)"""
        site = factories.SiteFactory.create()
        person = factories.PersonFactory.create()
        SiteContact.objects.create(site=site, person=person, role=SiteContact.OUTAGE)
        SiteContact.objects.create(site=site, person=person, role=SiteContact.IT)
        keep = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        self.client.force_login(person.primary_contact)
        ajax = MODAL

        response = self.client.post(person.urls["delete"])
        self.assertContains(response, "lose-contact")
        self.assertContains(response, "is the contact of 1 site")

        response = self.client.post(
            person.urls["merge"], {"modal-into": keep.pk}, headers=ajax
        )
        self.assertContains(response, "other-organization")
        self.assertContains(response, "1 site of")

        with override_settings(FEATURES={FEATURES.HOSTING: F.NEVER}):
            response = self.client.post(
                person.urls["merge"], {"modal-into": keep.pk}, headers=ajax
            )
            self.assertTrue(response.headers.get("HX-Redirect"))

        response = self.client.post(
            keep.urls["delete"],
            {WarningsForm.ignore_warnings_id: "lose-contact last-outage-contact"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(SiteContact.objects.exists())

    def test_delete_last_outage_contact(self):
        """Deleting the last contact for outages of an active site warns like
        archiving them, also without HOSTING"""
        site = factories.SiteFactory.create()
        person = factories.PersonFactory.create()
        SiteContact.objects.create(site=site, person=person, role=SiteContact.OUTAGE)
        self.client.force_login(person.primary_contact)

        response = self.client.post(person.urls["delete"])
        self.assertContains(response, "last-outage-contact")
        with override_settings(FEATURES={FEATURES.HOSTING: F.NEVER}):
            response = self.client.post(person.urls["delete"])
            self.assertContains(response, "last-outage-contact")
            self.assertContains(response, "is the last active contact for outages")

    def test_active_sites_keep_contacts(self):
        """Contacts of active sites and the customers of active sites aren't
        archived as unused"""
        from django.utils import timezone

        from workbench.contacts import tasks

        cutoff = timezone.now() + dt.timedelta(days=1)  # Every change is older
        site = factories.SiteFactory.create()
        person = factories.PersonFactory.create()
        SiteContact.objects.create(site=site, person=person, role=SiteContact.IT)
        self.assertNotIn(person, set(tasks.unused_people(cutoff)))
        self.assertNotIn(site.customer, set(tasks.unused_organizations(cutoff)))

        site.is_archived = True
        site.save()
        self.assertIn(person, set(tasks.unused_people(cutoff)))
        self.assertIn(site.customer, set(tasks.unused_organizations(cutoff)))


class ViewsTest(TestCase):
    def setUp(self):
        self.user = factories.UserFactory.create()
        self.client.force_login(self.user)

    def test_server_title_unique(self):
        """Server titles are unique case-insensitively, the API and wb find
        servers by their title"""
        Server.objects.create(title="web01")
        response = self.client.post(Server.urls["create"], {"modal-title": "WEB01"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Server.objects.count(), 1)

    def test_server_list_search(self):
        """The search's link to all matching servers lists them"""
        from workbench.search import list_url

        Server.objects.create(title="web01")
        Server.objects.create(title="db01")
        response = self.client.get(list_url(Server, "web01"))
        self.assertContains(response, "web01")
        self.assertNotContains(response, "db01")

    def test_crud(self):
        """Servers, sites and their contacts are managed in the web interface"""
        response = self.client.post(Server.urls["create"], {"modal-title": "server01"})
        self.assertEqual(response.status_code, 302)
        server = Server.objects.get()

        organization = factories.OrganizationFactory.create()
        response = self.client.post(
            Site.urls["create"],
            {
                "title": " WWW.Example.com ",
                "domains": "Example.com\n\nshop.example.com",
                "server": server.pk,
                "customer": organization.pk,
                "owned_by": self.user.pk,
                "password_manager_url": "https://passwords.example.com/item/x",
            },
        )
        self.assertEqual(response.status_code, 302)
        site = Site.objects.get()
        self.assertEqual(site.title, "www.example.com")
        self.assertEqual(site.domains, "example.com\nshop.example.com")

        person = factories.PersonFactory.create(organization=organization)
        person.emailaddresses.create(email="hans@example.com")
        response = self.client.post(
            site.urls["add_contact"],
            {"modal-person": person.pk, "modal-role": SiteContact.OUTAGE},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        # Not twice with the same role
        response = self.client.post(
            site.urls["add_contact"],
            {"modal-person": person.pk, "modal-role": SiteContact.OUTAGE},
            headers=MODAL,
        )
        self.assertContains(
            response, "This person is already a contact of the site with this role."
        )

        response = self.client.get(site.urls["detail"])
        self.assertContains(response, "hans@example.com")
        self.assertContains(response, "No recurring invoice")
        self.assertContains(response, "https://passwords.example.com/item/x")

        response = self.client.get(server.urls["detail"])
        self.assertContains(response, "hans@example.com")

        response = self.client.get(Site.urls["list"] + "?s=problems")
        self.assertContains(response, "www.example.com")

        response = self.client.get(organization.urls["detail"])
        self.assertContains(response, site.urls["detail"])
        response = self.client.get(person.urls["detail"])
        self.assertContains(response, site.urls["detail"])

        contact = SiteContact.objects.get()
        response = self.client.post(
            contact.urls["delete"],
            {WarningsForm.ignore_warnings_id: "last-outage-contact"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(SiteContact.objects.count(), 0)

    def test_list_filters(self):
        site = factories.SiteFactory.create(title="a.example.com")
        other = factories.SiteFactory.create(title="b.example.com")
        archived = factories.SiteFactory.create(title="c.example.com", is_archived=True)
        for query, sites in [
            ("", [site, other]),
            (f"?server={site.server.pk}", [site]),
            (f"?org={other.customer.pk}", [other]),
            ("?q=b.example", [other]),
            ("?s=archived", [archived]),
            ("?s=all", [site, other, archived]),
        ]:
            with self.subTest(query=query):
                response = self.client.get(Site.urls["list"] + query)
                self.assertEqual(list(response.context["object_list"]), sites)

    def test_recurring_invoice_site(self):
        """Recurring invoices are created from their site and only offer the
        sites of their customer"""
        site = factories.SiteFactory.create()
        factories.SiteFactory.create()  # Another customer's
        response = self.client.get(RecurringInvoice.urls["create"] + f"?site={site.pk}")
        form = response.context["form"]
        self.assertEqual(form.initial["site"], site)
        self.assertEqual(form.initial["customer"], site.customer)
        self.assertEqual(list(form.fields["site"].queryset), [site])

        invoice = factories.RecurringInvoiceFactory.create(site=site)
        response = self.client.get(invoice.urls["detail"])
        self.assertContains(response, site.urls["detail"])

        response = self.client.get(site.urls["detail"])
        self.assertContains(response, invoice.urls["detail"])
        self.assertNotContains(response, "No recurring invoice")

    def test_recurring_invoice_other_customer(self):
        """Changing the customer of a recurring invoice needs another site"""
        from workbench.invoices.forms import RecurringInvoiceForm

        site = factories.SiteFactory.create()
        invoice = factories.RecurringInvoiceFactory.create(
            customer=site.customer, site=site, postal_address="Musterweg 1"
        )
        other = factories.OrganizationFactory.create()
        form = RecurringInvoiceForm(
            {
                "customer": other.pk,
                "title": invoice.title,
                "site": site.pk,
                "owned_by": self.user.pk,
                "postal_address": "Musterweg 1",
                "starts_on": invoice.starts_on.isoformat(),
                "periodicity": "yearly",
                "create_invoice_on_day": -20,
                "subtotal": 100,
                "third_party_costs": 0,
                "discount": 0,
                "new_invoices": RecurringInvoice.PREPARE,
            },
            instance=invoice,
            request=self.client.get("/").wsgi_request,
        )
        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors["site"], ["The site belongs to a different organization."]
        )

    def test_navigation(self):
        """Sites and servers belong to the contacts, each marked on its own"""
        for current, other in [
            (Site.urls["list"], Server.urls["list"]),
            (Server.urls["list"], Site.urls["list"]),
        ]:
            with self.subTest(url=current):
                response = self.client.get(current)
                self.assertContains(response, f'active" href="{current}"')
                self.assertNotContains(response, f'active" href="{other}"')
                self.assertContains(response, 'active" href="/contacts/"')

    def test_contact_phone_number(self):
        """Contacts of sites and servers show formatted phone numbers"""
        site = factories.SiteFactory.create()
        person = factories.PersonFactory.create()
        person.phonenumbers.create(phone_number="+41791234567", type="work")
        SiteContact.objects.create(site=site, person=person, role=SiteContact.OUTAGE)

        for url in [site.urls["detail"], site.server.urls["detail"]]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, "+41 79 123 45 67")
                self.assertNotContains(response, ">+41791234567<")

    def test_duplicate_title(self):
        """Creating a site with the title of another site is a warning"""
        site = factories.SiteFactory.create(title="www.example.com")
        data = {
            "title": "WWW.example.com",
            "server": site.server.pk,
            "customer": site.customer.pk,
            "owned_by": self.user.pk,
        }
        response = self.client.post(Site.urls["create"], data)
        self.assertContains(response, "duplicate-site")
        self.assertContains(response, f"ID {site.pk}")

        response = self.client.post(
            Site.urls["create"],
            data | {WarningsForm.ignore_warnings_id: "duplicate-site"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Site.objects.filter(title="www.example.com").count(), 2)

    def test_running_recurring_invoices_warn(self):
        """Archiving a site with running recurring invoices or moving it to
        another customer warns: the invoices keep running for the customer"""
        site = factories.SiteFactory.create()
        recurring = factories.RecurringInvoiceFactory.create(
            customer=site.customer, site=site
        )
        data = {
            "title": site.title,
            "server": site.server.pk,
            "customer": site.customer.pk,
            "owned_by": site.owned_by.pk,
        }
        response = self.client.post(site.urls["update"], data | {"is_archived": "1"})
        self.assertContains(response, "site-has-recurring-invoices")
        self.assertContains(response, str(recurring))
        other = factories.OrganizationFactory.create()
        response = self.client.post(site.urls["update"], data | {"customer": other.pk})
        self.assertContains(response, "site-has-recurring-invoices")

        response = self.client.post(
            site.urls["update"],
            data
            | {
                "is_archived": "1",
                WarningsForm.ignore_warnings_id: "site-has-recurring-invoices",
            },
        )
        self.assertEqual(response.status_code, 302)

        # Ended recurring invoices don't matter
        site.is_archived = False
        site.save()
        recurring.ends_on = dt.date.today() - dt.timedelta(days=1)
        recurring.save()
        response = self.client.post(site.urls["update"], data | {"is_archived": "1"})
        self.assertEqual(response.status_code, 302)

    def test_reactivating_unarchives_outage_contacts(self):
        """Sites active again use their contacts for outages again, like
        their customer"""
        site = factories.SiteFactory.create(is_archived=True)
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(is_archived=True),
            is_archived=True,
        )
        SiteContact.objects.create(site=site, person=person, role=SiteContact.OUTAGE)
        self.client.force_login(site.owned_by)
        response = self.client.post(
            site.urls["update"],
            {
                "title": site.title,
                "server": site.server.pk,
                "customer": site.customer.pk,
                "owned_by": site.owned_by.pk,
            },
        )
        self.assertEqual(response.status_code, 302)
        person.refresh_from_db()
        person.organization.refresh_from_db()
        self.assertFalse(person.is_archived)
        self.assertFalse(person.organization.is_archived)

    def test_reactivating_on_archived_server_warns(self):
        """Sites active again on an archived server warn, the site would run
        on a server which doesn't run anymore"""
        site = factories.SiteFactory.create(is_archived=True)
        site.server.is_archived = True
        site.server.save()
        self.client.force_login(site.owned_by)
        response = self.client.post(
            site.urls["update"],
            {
                "title": site.title,
                "server": site.server.pk,
                "customer": site.customer.pk,
                "owned_by": site.owned_by.pk,
            },
        )
        self.assertContains(response, 'value="archived-server"')

    def test_removing_last_outage_contact_warns(self):
        """Removing the last active contact for outages of an active site
        warns, like archiving them; in the web and the API"""
        site = factories.SiteFactory.create()
        person = factories.PersonFactory.create()
        contact = SiteContact.objects.create(
            site=site, person=person, role=SiteContact.OUTAGE
        )
        self.client.force_login(site.owned_by)
        url = contact.urls["delete"]

        response = self.client.post(url, headers=MODAL)
        self.assertContains(response, 'value="last-outage-contact"')
        self.assertTrue(SiteContact.objects.filter(pk=contact.pk).exists())

        api = f"/api/hosting/sites/{site.pk}/contacts/remove/"
        response = self.client.post(
            api, {"person": person.pk}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "last-outage-contact")

        # Another one is left
        SiteContact.objects.create(
            site=site,
            person=factories.PersonFactory.create(),
            role=SiteContact.OUTAGE,
        )
        response = self.client.post(url, headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_archived_people_as_contacts_are_unarchived(self):
        """Adding an archived person as a site contact unarchives them, like
        using archived contacts elsewhere; in the web and the API"""
        site = factories.SiteFactory.create()
        self.client.force_login(site.owned_by)
        person = factories.PersonFactory.create(is_archived=True)
        response = self.client.post(
            f"/contacts/sites/{site.pk}/add-contact/",
            {"modal-person": person.pk, "modal-role": SiteContact.OUTAGE},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        person.refresh_from_db()
        self.assertFalse(person.is_archived)

        other = factories.PersonFactory.create(is_archived=True)
        response = self.client.post(
            f"/api/hosting/sites/{site.pk}/contacts/",
            {"person": other.pk, "role": "it"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        other.refresh_from_db()
        self.assertFalse(other.is_archived)

    def test_changing_last_outage_contact_warns(self):
        """Changing the role of the last active contact for outages of an
        active site warns like removing it; in the web and the API"""
        site = factories.SiteFactory.create()
        person = factories.PersonFactory.create()
        contact = SiteContact.objects.create(
            site=site, person=person, role=SiteContact.OUTAGE
        )
        self.client.force_login(site.owned_by)

        response = self.client.post(
            contact.urls["update"],
            {"modal-person": person.pk, "modal-role": SiteContact.IT},
            headers=MODAL,
        )
        self.assertContains(response, 'value="last-outage-contact"')

        api = f"/api/hosting/sites/{site.pk}/contacts/{contact.pk}/"
        response = self.client.patch(
            api, {"role": "it"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "last-outage-contact")
        contact.refresh_from_db()
        self.assertEqual(contact.role, SiteContact.OUTAGE)

        response = self.client.patch(
            f"{api}?ignore_warnings=last-outage-contact",
            {"role": "it"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        contact.refresh_from_db()
        self.assertEqual(contact.role, SiteContact.IT)

        # An archived person replacing the last one is unarchived, it stays
        # an active contact for outages
        contact.role = SiteContact.OUTAGE
        contact.save()
        archived = factories.PersonFactory.create(is_archived=True)
        response = self.client.post(
            contact.urls["update"],
            {"modal-person": archived.pk, "modal-role": SiteContact.OUTAGE},
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'value="last-outage-contact"')
        archived.refresh_from_db()
        self.assertFalse(archived.is_archived)

    def test_archiving_servers_with_active_sites_warns(self):
        """Archiving a server with active sites warns"""
        site = factories.SiteFactory.create()
        server = site.server
        headers = MODAL
        data = {"modal-title": server.title, "modal-is_archived": "1"}
        response = self.client.post(server.urls["update"], data, headers=headers)
        self.assertContains(response, "server-has-active-sites")
        self.assertContains(response, site.title)

        site.is_archived = True
        site.save()
        response = self.client.post(server.urls["update"], data, headers=headers)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        server.refresh_from_db()
        self.assertTrue(server.is_archived)

    @override_settings(FEATURES={FEATURES.HOSTING: F.NEVER})
    def test_without_feature(self):
        site = factories.SiteFactory.create()
        for url in [
            Site.urls["list"],
            site.urls["detail"],
            site.urls["check"],
            site.server.urls["detail"],
        ]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertRedirects(response, "/", fetch_redirect_response=False)

        response = self.client.get(site.customer.urls["detail"])
        self.assertNotContains(response, site.urls["detail"])
