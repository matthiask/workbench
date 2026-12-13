import datetime as dt

from django.test import TestCase
from django.test.utils import override_settings

from workbench import factories
from workbench.accounts.features import F
from workbench.contacts.models import Organization, Person
from workbench.deals.models import Deal
from workbench.hosting.models import Site
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.projects.models import Project
from workbench.search import NOUNS, list_url
from workbench.tools.search import process_query
from workbench.views import SEARCH_SHOWN


class SearchTest(TestCase):
    def test_search(self):
        """Searching works and only shows allowed content objects"""
        project = factories.ProjectFactory.create(title="Test")
        self.client.force_login(project.owned_by)

        response = self.client.get("/search/")
        self.assertContains(response, "Search query missing.")

        response = self.client.get("/search/?q=Test")
        self.assertContains(response, project.get_absolute_url())

        self.assertContains(response, "/projects/?q=Test")
        # Types without results are only listed
        for label in [
            "Organizations",
            "People",
            "Invoices",
            "Recurring invoices",
            "Offers",
            "Deals",
        ]:
            self.assertContains(
                response, f'<span class="nav-link disabled">{label}</span>'
            )

        with override_settings(FEATURES={"CONTROLLING": F.NEVER}):
            response = self.client.get("/search/?q=Test")
            self.assertContains(response, project.get_absolute_url())

            self.assertContains(response, "/projects/?q=Test")
            self.assertContains(
                response, '<span class="nav-link disabled">People</span>'
            )
            for label in ["Invoices", "Recurring invoices", "Offers", "Deals"]:
                self.assertNotContains(
                    response, f'<span class="nav-link disabled">{label}</span>'
                )

    def test_deals_require_the_deals_feature(self):
        """Deals are searched with the deals feature, like their views"""
        project = factories.ProjectFactory.create(title="Test")
        self.client.force_login(project.owned_by)
        deals = '<span class="nav-link disabled">Deals</span>'

        with override_settings(FEATURES={"CONTROLLING": F.ALWAYS, "DEALS": F.NEVER}):
            self.assertNotContains(self.client.get("/search/?q=Test"), deals)
        with override_settings(FEATURES={"CONTROLLING": F.NEVER, "DEALS": F.ALWAYS}):
            self.assertContains(self.client.get("/search/?q=Test"), deals)

    def test_hosting(self):
        """Sites and active servers are searched with the hosting feature;
        archived sites are found after active ones and marked, like
        contacts"""
        site = factories.SiteFactory.create(
            title="www.example.com",
            domains="shop.beispiel.ch",
            notes="Läuft auf Wagtail",
        )
        archived = factories.SiteFactory.create(
            title="old.example.com", server=site.server, is_archived=True
        )
        self.client.force_login(factories.UserFactory.create())

        for term in ["shop.beispiel.ch", "beispiel", "Wagtail", "lauft"]:
            with self.subTest(term=term):
                self.assertEqual(list(Site.objects.search(term)), [site])
        self.assertIn(site, Site.objects.search(site.customer.name))
        site.customer.name = "Muster Holding"
        site.customer.save()
        self.assertEqual(list(Site.objects.search("Muster Holding")), [site])

        with override_settings(FEATURES={"HOSTING": F.ALWAYS}):
            response = self.client.get("/search/?q=example")
            self.assertContains(response, site.urls["detail"])
            self.assertContains(response, archived.urls["detail"])
            content = response.content.decode()
            self.assertLess(
                content.index(site.urls["detail"]),
                content.index(archived.urls["detail"]),
            )
            self.assertContains(response, "old.example.com (archived)")
            # The list of all results has the archived ones too
            response = self.client.get(list_url(Site, "old.example.com"))
            self.assertContains(response, archived.urls["detail"])

            response = self.client.get("/api/search/?q=old.example.com")
            (sites,) = [g for g in response.json() if g["type"] == "sites"]
            self.assertEqual(
                [item["title"] for item in sites["items"]],
                ["old.example.com (archived)"],
            )

            response = self.client.get(f"/search/?q={site.server.title}")
            self.assertContains(response, site.server.urls["detail"])
            self.assertContains(response, f"/contacts/servers/?q={site.server.title}")

            response = self.client.get(
                f"/contacts/servers/?q={site.server.title}", follow=True
            )
            self.assertContains(response, site.server.urls["detail"])

        with override_settings(FEATURES={"HOSTING": F.NEVER}):
            response = self.client.get("/search/?q=example")
            self.assertNotContains(response, site.urls["detail"])
            self.assertNotContains(response, ">Sites<")

    def test_search_more(self):
        """Types show a few results right away, the others on request; the
        jump links lead to the types with results"""
        projects = [
            factories.ProjectFactory.create(title=f"Relaunch {i}")
            for i in range(SEARCH_SHOWN + 2)
        ]
        self.client.force_login(projects[0].owned_by)

        response = self.client.get("/search/?q=Relaunch")
        self.assertContains(response, 'href="#search-project"')
        self.assertNotContains(response, 'href="#search-person"')
        self.assertContains(response, 'id="search-project"')
        self.assertContains(response, "Show 2 more")
        self.assertContains(response, "wb-more", count=2)
        for project in projects:
            self.assertContains(response, project.get_absolute_url())
        self.assertNotContains(response, "No results found.")

        response = self.client.get("/search/?q=Nothing")
        self.assertContains(response, "No results found.", count=1)

    def test_codes(self):
        """Codes match as codes, not as words of other codes"""
        first, second, suffix = factories.ProjectFactory.create_batch(3)
        # 2026-0001a, the project 2026-0001 has been split
        suffix._code, suffix._code_suffix = first._code, "a"
        suffix.save()
        first_invoice = factories.InvoiceFactory.create(project=first)
        # 2026-0002-0001
        second_invoice = factories.InvoiceFactory.create(project=second)
        first_offer = factories.OfferFactory.create(project=first)
        suffix_offer = factories.OfferFactory.create(project=suffix)
        self.client.force_login(first.owned_by)

        for term, projects, invoices, offers in [
            (first.code, [first], [first_invoice], [first_offer]),
            (second_invoice.code, [], [second_invoice], []),
            (suffix.code, [suffix], [], [suffix_offer]),
            (suffix_offer.code, [], [], [suffix_offer]),
            # Typing a code
            (first_offer.code[:-1], [], [], [first_offer]),
        ]:
            with self.subTest(term=term):
                self.assertEqual(set(Project.objects.search(term)), set(projects))
                self.assertEqual(set(Invoice.objects.search(term)), set(invoices))
                self.assertEqual(set(Offer.objects.search(term)), set(offers))

        response = self.client.get(f"/api/search/?q={first.code}")
        self.assertEqual(
            {
                group["type"]: [item["id"] for item in group["items"]]
                for group in response.json()
                if group["items"]
            },
            {
                "projects": [first.pk],
                "invoices": [first_invoice.pk],
                "offers": [first_offer.pk],
            },
        )
        response = self.client.get(f"/invoices/?q={first.code}")
        self.assertContains(response, first_invoice.get_absolute_url())
        self.assertNotContains(response, second_invoice.get_absolute_url())

    def test_open_before_closed(self):
        """Open projects, offers, deals and invoices come first, also when
        closed ones are newer; the links to the lists include closed ones"""
        open_project = factories.ProjectFactory.create(title="Relaunch")
        closed_project = factories.ProjectFactory.create(
            title="Relaunch", closed_on=dt.date.today()
        )
        open_offer = factories.OfferFactory.create(
            project=open_project,
            title="Relaunch",
            status=Offer.OFFERED,
            offered_on=dt.date.today(),
            valid_until=dt.date.today(),
        )
        # Offers of closed projects are settled too
        settled_offer = factories.OfferFactory.create(
            project=closed_project,
            title="Relaunch",
            status=Offer.OFFERED,
            offered_on=dt.date.today(),
            valid_until=dt.date.today(),
        )
        open_deal = factories.DealFactory.create(title="Relaunch")
        closed_deal = factories.DealFactory.create(title="Relaunch")
        Deal.objects.filter(pk=closed_deal.pk).update(
            status=Deal.DECLINED, closed_on=dt.date.today()
        )
        open_invoice = factories.InvoiceFactory.create(
            title="Relaunch", status=Invoice.SENT
        )
        paid_invoice = factories.InvoiceFactory.create(
            title="Relaunch", status=Invoice.PAID, closed_on=dt.date.today()
        )
        pairs = [
            (open_project, closed_project),
            (open_offer, settled_offer),
            (open_deal, closed_deal),
            (open_invoice, paid_invoice),
        ]
        self.client.force_login(open_project.owned_by)

        with override_settings(FEATURES={"CONTROLLING": F.ALWAYS, "DEALS": F.ALWAYS}):
            content = self.client.get("/search/?q=Relaunch").content.decode()
            for first, second in pairs:
                self.assertLess(
                    content.index(first.get_absolute_url() + '"'),
                    content.index(second.get_absolute_url() + '"'),
                )

            groups = {
                group["type"]: group
                for group in self.client.get("/api/search/?q=Relaunch").json()
            }
            for first, second in pairs:
                noun = NOUNS[type(first)]
                self.assertEqual(
                    [item["id"] for item in groups[noun]["items"]],
                    [first.pk, second.pk],
                )

            # The lists show what the search counts
            response = self.client.get("/search/?q=Relaunch")
            for first, second in pairs:
                url = groups[NOUNS[type(first)]]["url"]
                path = url.removeprefix("http://testserver")
                self.assertContains(response, f'href="{path.replace("&", "&amp;")}"')
                list_response = self.client.get(url)
                self.assertContains(list_response, first.get_absolute_url())
                self.assertContains(list_response, second.get_absolute_url())

    def test_umlauts(self):
        """Umlauts are also found transliterated (ue for ü), ß as ss"""
        mueller = factories.PersonFactory.create(
            given_name="Anna", family_name="Müller"
        )
        spelled = factories.PersonFactory.create(
            given_name="Beat", family_name="Mueller"
        )
        organization = factories.OrganizationFactory.create(
            name="Bäckerei Schön, Seestraße"
        )

        for term, people in [
            ("Müller", [mueller]),
            ("Muller", [mueller]),
            ("Mueller", [mueller, spelled]),
            ("muell", [mueller, spelled]),
            ("Anna Mueller", [mueller]),
        ]:
            with self.subTest(term=term):
                self.assertEqual(set(Person.objects.search(term)), set(people))
        for term in ["Baeckerei", "Backerei Schoen", "Seestrasse", "Bäckerei"]:
            with self.subTest(term=term):
                self.assertEqual(
                    list(Organization.objects.search(term)), [organization]
                )

    def test_stop_words_and_characters(self):
        """Stop words don't empty queries, queries are normalized like the
        stored text"""
        organization = factories.OrganizationFactory.create(name="Die Beispiel AG")
        partner = factories.OrganizationFactory.create(name="Muster und Partner")
        andreas = factories.PersonFactory.create(
            given_name="Andreas", family_name="Muster"
        )
        ivan = factories.PersonFactory.create(given_name="Иван", family_name="Петров")
        project = factories.ProjectFactory.create(title="Rechnungen prüfen")

        for term, organizations in [
            ("die", [organization]),
            ("Die Beispiel", [organization]),
            ("und", [partner]),
            ("Muster und", [partner]),
        ]:
            with self.subTest(term=term):
                self.assertEqual(
                    set(Organization.objects.search(term)), set(organizations)
                )
        for term, people in [
            # A prefix which is a stop word
            ("An", [andreas]),
            ("Иван", [ivan]),
            ("петр", [ivan]),
            ("Иван Петров", [ivan]),
        ]:
            with self.subTest(term=term):
                self.assertEqual(set(Person.objects.search(term)), set(people))
        for term, projects in [
            # Decomposed umlauts, e.g. typed on macOS
            ("Rechnungen pru\u0308fen", [project]),
            # Words are still stemmed
            ("Rechnung prüfen", [project]),
            # Characters which are removed from the stored text don't
            # prevent matches
            ("Rechnungen_prüfen", [project]),
            ("die", []),
        ]:
            with self.subTest(term=term):
                self.assertEqual(set(Project.objects.search(term)), set(projects))

    def test_process_query(self):
        """Search strings are split into terms, whether the last one is a
        prefix and the digits of phone numbers"""
        self.assertEqual(process_query(""), ([], False, None))
        self.assertEqual(process_query("org"), (["org"], True, None))
        self.assertEqual(process_query("a b"), (["a", "b"], True, None))
        self.assertEqual(process_query("(foo bar)"), (["foo", "bar"], True, None))
        # Composed like the stored text
        self.assertEqual(process_query("prüfen"), (["prüfen"], True, None))
        # The parts of codes follow each other, complete codes aren't
        # prefixes of codes with a suffix
        self.assertEqual(process_query("2026-0001"), (["2026 0001"], False, None))
        self.assertEqual(
            process_query("Code 2026-0001a,"), (["Code", "2026 0001a"], False, None)
        )
        self.assertEqual(
            process_query("2026-0001-o0 x"), (["2026 0001 o0", "x"], True, None)
        )
        self.assertEqual(process_query("2026-0001-o0"), (["2026 0001 o0"], True, None))
        # Phone numbers also search their digits
        self.assertEqual(
            process_query("+41 79 555"), (["+41", "79", "555"], True, "4179555")
        )
        self.assertEqual(
            process_query("0041 79 555"), (["0041", "79", "555"], True, "4179555")
        )
        self.assertEqual(process_query("079/555"), (["079", "555"], True, "079555"))
        self.assertEqual(process_query("079 55"), (["079", "55"], True, None))
