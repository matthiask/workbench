import datetime as dt
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import factories
from workbench.audit.models import LoggedAction
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer, OfferHeading, reorder_services
from workbench.projects.models import Project, Service
from workbench.tools.formats import local_date_format
from workbench.tools.forms import WarningsForm
from workbench.tools.models import default_tax_rate
from workbench.tools.testing import MODAL, check_code, messages
from workbench.tools.validation import in_days, monday


def service_data(service, **kwargs):
    """The fields of a service in the offer form"""
    return {
        "id": service.id,
        "position": service.position,
        "in_offer": "on",
        "title": service.title,
        "effort_type": service.effort_type,
        "effort_rate": service.effort_rate or "",
        "effort_hours": service.effort_hours or "",
        "cost": service.cost or "",
        "third_party_costs": ""
        if service.third_party_costs is None
        else service.third_party_costs,
    } | kwargs


def _formset(prefix, rows):
    data = {
        f"{prefix}-TOTAL_FORMS": len(rows),
        f"{prefix}-INITIAL_FORMS": sum("id" in row for row in rows),
        f"{prefix}-MAX_NUM_FORMS": 1000,
    }
    for index, row in enumerate(rows):
        data |= {f"{prefix}-{index}-{key}": value for key, value in row.items()}
    return data


def services_formset(*services):
    """The services' formset of the offer form (and no headings)"""
    return _formset("services", services) | headings_formset()


def headings_formset(*headings):
    """The headings' formset of the offer form"""
    return _formset("headings", headings)


def offer_form_data(offer, *services, **kwargs):
    """The fields of the offer form with the services' formset"""
    return {
        "title": offer.title or "Offer",
        "owned_by": offer.owned_by_id,
        "status": offer.status,
        "postal_address": offer.postal_address or "A\nStreet\nCity",
        "discount": "0",
        "liable_to_vat": "1",
        "tax_rate": "8.10",
        WarningsForm.ignore_warnings_id: "on",
        **services_formset(*services),
    } | kwargs


class OffersTest(TestCase):
    def test_browsers_do_not_restore_services(self):
        """Browsers would restore which services are in the offer after a
        reload, but not which ones are shown"""
        service = factories.ServiceFactory.create()
        offer = factories.OfferFactory.create(project=service.project)
        self.client.force_login(offer.owned_by)
        response = self.client.get(offer.urls["update"])
        self.assertContains(
            response,
            '<input type="checkbox" name="services-0-in_offer" hidden'
            ' autocomplete="off" id="id_services-0-in_offer">',
            html=True,
        )
        self.assertContains(
            response,
            '<input type="hidden" name="headings-TOTAL_FORMS" value="0"'
            ' autocomplete="off" id="id_headings-TOTAL_FORMS">',
            html=True,
        )

    def test_closed_on_constraint(self):
        """Accepted, declined and discarded offers have a closing date, the
        reports count them by it; others haven't"""
        offer = factories.OfferFactory.create(status=Offer.ACCEPTED)
        self.assertIsNotNone(offer.closed_on)
        for status, closed_on in [
            (Offer.ACCEPTED, None),
            (Offer.OFFERED, offer.closed_on),
        ]:
            with (
                self.subTest(status=status),
                transaction.atomic(),
                self.assertRaises(IntegrityError),
            ):
                Offer.objects.filter(pk=offer.pk).update(
                    status=status, closed_on=closed_on
                )

    def setUp(self):
        deactivate_all()

    @travel(dt.datetime(2026, 11, 28, 23, 30, tzinfo=dt.UTC))
    def test_dates_after_midnight(self):
        """Creation dates are local: after midnight it's the next day"""
        offer = factories.OfferFactory.create()
        offer.refresh_from_db()
        self.assertEqual(offer.pretty_status, "In preparation since 29.11.2026")

    def test_offers_total_with_different_tax_rates(self):
        """The total of several offers adds up their totals, with the tax of
        each rate"""
        from workbench.tools.pdf import offers_total

        project = factories.ProjectFactory.create()
        offers = []
        for rate in ("7.70", "8.10"):
            offer = factories.OfferFactory.create(
                project=project, tax_rate=Decimal(rate), liable_to_vat=True
            )
            factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
            offer.save()
            offers.append(offer)

        total = offers_total(offers)
        self.assertEqual(total["subtotal"], 2000)
        self.assertEqual(
            total["taxes"],
            [(Decimal("7.70"), Decimal("77.00")), (Decimal("8.10"), Decimal("81.00"))],
        )
        self.assertEqual(total["total"], Decimal("2158.00"))

        # Offers not liable to VAT have no tax
        offers[0].liable_to_vat = False
        offers[0].save()
        total = offers_total(offers)
        self.assertEqual(total["taxes"], [(Decimal("8.10"), Decimal("81.00"))])
        self.assertEqual(total["total"], Decimal("2081.00"))
        # Including tax, also when the first offer isn't liable to VAT
        self.assertEqual(total["title"], "Total CHF incl. tax")

    def test_create_offer(self):
        """Create an offer and generate a PDF"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        service = factories.ServiceFactory.create(
            project=project, effort_type="Programming", effort_rate=200, effort_hours=10
        )

        url = project.urls["createoffer"]
        response = self.client.get(url)
        self.assertContains(response, 'id="id_postal_address"')
        self.assertNotContains(response, 'data-field-value="')
        postal_address = factories.PostalAddressFactory.create(person=project.contact)
        response = self.client.get(url)
        self.assertContains(response, 'id="id_postal_address"')
        self.assertContains(response, 'data-field-value="')

        response = self.client.post(
            url,
            {
                "title": "Stuff",
                "owned_by": project.owned_by_id,
                "discount": "10",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": postal_address.postal_address,
                **services_formset(service_data(service)),
                "status": Offer.IN_PREPARATION,
            },
        )
        self.assertEqual(response.status_code, 302)

        offer = Offer.objects.get()
        self.assertRedirects(response, offer.get_absolute_url())
        self.assertAlmostEqual(offer.total_excl_tax, Decimal(1990))
        self.assertAlmostEqual(offer.total, Decimal("2143.25"))

        pdf = self.client.get(offer.urls["pdf"])
        self.assertEqual(pdf.status_code, 200)  # No crash
        self.assertEqual(pdf["content-type"], "application/pdf")

        offer.show_service_details = True
        offer.save()

        pdf = self.client.get(offer.urls["pdf"])
        self.assertEqual(pdf.status_code, 200)  # No crash
        self.assertEqual(pdf["content-type"], "application/pdf")

        # Deleting the service automagically updates the offer
        offer.services.get().delete()
        offer.refresh_from_db()
        self.assertAlmostEqual(offer.total_excl_tax, Decimal(-10))

        pdf = self.client.get(offer.urls["pdf"])
        self.assertEqual(pdf.status_code, 200)  # No crash
        self.assertEqual(pdf["content-type"], "application/pdf")

    def test_offers_pdf(self):
        """Generate a PDF containing several offers"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["offers_pdf"])
        self.assertRedirects(response, project.get_absolute_url())
        self.assertEqual(messages(response), ["No offers in project."])

        offer = factories.OfferFactory.create(project=project)

        response = self.client.get(project.urls["offers_pdf"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

        offer.offered_on = dt.date.today()
        offer.valid_until = in_days(60)
        offer.save()
        project.description = "Test"
        project.save()

        response = self.client.get(project.urls["offers_pdf"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

    def test_offers_pdf_markup(self):
        """Titles and effort types are text, not markup"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project, title="R&D <b>", show_service_details=True
        )
        factories.ServiceFactory.create(
            project=project,
            offer=offer,
            title="R&D <b>",
            effort_type="R&D <b>",
            effort_hours=1,
            effort_rate=100,
        )
        self.client.force_login(project.owned_by)
        response = self.client.get(project.urls["offers_pdf"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

        # Fullwidth brackets become brackets when normalizing, escaping has
        # to come after it
        offer.title = "Konzept \uff1cb\uff1e"
        offer.save()
        response = self.client.get(project.urls["offers_pdf"])
        self.assertEqual(response.status_code, 200)

    def test_offers_pdf_not_pursued(self):
        """The project's offers PDF leaves out declined and discarded offers"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        offer = factories.OfferFactory.create(project=project, title="Pursued")
        factories.OfferFactory.create(
            project=project,
            title="Declined",
            status=Offer.DECLINED,
            offered_on=dt.date.today(),
            valid_until=in_days(30),
        )
        factories.OfferFactory.create(
            project=project, title="Discarded", status=Offer.DISCARDED
        )

        with patch("workbench.tools.pdf.PDFDocument.offers_pdf") as offers_pdf:
            self.client.get(project.urls["offers_pdf"])
        self.assertEqual(offers_pdf.call_args.kwargs["offers"], [offer])

        offer.status = Offer.DISCARDED
        offer.save()
        response = self.client.get(project.urls["offers_pdf"])
        self.assertRedirects(response, project.get_absolute_url())
        self.assertEqual(messages(response), ["No offers in project."])

    @override_settings(FEATURES={})
    def test_external_reference(self):
        """Accepted offers' external references can be changed, one per line,
        and show up in the history"""
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED,
            offered_on=dt.date.today(),
            valid_until=in_days(30),
        )
        self.client.force_login(offer.owned_by)
        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Test",
                "owned_by": offer.owned_by_id,
                **services_formset(),
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "offered_on": offer.offered_on.isoformat(),
                "valid_until": offer.valid_until.isoformat(),
                "status": Offer.ACCEPTED,
                "external_reference": " https://example.com/1\r\n\r\n"
                "https://example.com/2 \r\n",
            },
        )
        self.assertRedirects(response, offer.get_absolute_url())
        offer.refresh_from_db()
        self.assertEqual(
            offer.external_reference, "https://example.com/1\nhttps://example.com/2"
        )
        response = self.client.get(f"/history/offers_offer/id/{offer.pk}/")
        self.assertContains(response, "https://example.com/2")
        response = self.client.get(offer.project.get_absolute_url())
        self.assertContains(response, 'href="https://example.com/2"')

    @override_settings(FEATURES={})
    def test_update_offer(self):
        """Offer and bound services update warnings and errors"""
        offer = factories.OfferFactory.create(title="Test")
        service = factories.ServiceFactory.create(
            project=offer.project,
            effort_type="Programming",
            effort_rate=200,
            effort_hours=10,
        )
        self.client.force_login(offer.owned_by)

        response = self.client.get(offer.urls["delete"])
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Stuff",
                "owned_by": offer.owned_by_id,
                "discount": "10",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                **services_formset(service_data(service)),
                # "offered_on": dt.date.today().isoformat(),
                "status": Offer.ACCEPTED,
            },
        )
        self.assertContains(response, "Offered on date missing for selected state.")
        self.assertContains(response, "Valid until date missing for selected state.")

        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Stuff",
                "owned_by": offer.owned_by_id,
                "discount": "10",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                **services_formset(service_data(service)),
                "offered_on": dt.date.today().isoformat(),
                "valid_until": in_days(60).isoformat(),
                "status": Offer.ACCEPTED,
            },
        )
        self.assertRedirects(response, offer.get_absolute_url())

        response = self.client.get(offer.urls["update"])
        self.assertContains(
            response,
            "This offer is not in preparation anymore. Put it back into preparation",
        )

        offer.refresh_from_db()
        self.assertEqual(offer.closed_on, dt.date.today())
        self.assertAlmostEqual(offer.subtotal, Decimal(2000))

        response = self.client.get(service.urls["detail"])
        self.assertRedirects(
            response, "{}#service{}".format(offer.project.urls["detail"], service.pk)
        )

        response = self.client.get(service.urls["update"], headers=MODAL)
        self.assertContains(
            response,
            "Most fields are disabled because service is bound"
            " to an offer which is not in preparation anymore.",
        )

        self.assertTrue(service.allow_logging)
        response = self.client.post(
            service.urls["update"],
            {
                "allow_logging": False,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        service.refresh_from_db()
        self.assertFalse(service.allow_logging)
        self.assertEqual(
            messages(response), ["Service 'Any service' has been updated successfully."]
        )
        self.assertEqual(service.offer, offer)

        response = self.client.get(service.urls["delete"], headers=MODAL)
        self.assertContains(
            response,
            "Cannot delete a service bound to an offer"
            " which is not in preparation anymore.",
        )

        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Stuff",
                "owned_by": offer.owned_by_id,
                "discount": "10",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                **services_formset(service_data(service)),
                "offered_on": dt.date.today().isoformat(),
                "status": Offer.IN_PREPARATION,
            },
        )
        self.assertContains(response, "Enter this date again")

        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Stuff",
                "owned_by": offer.owned_by_id,
                "discount": "10",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                **services_formset(service_data(service)),
                "offered_on": dt.date.today().isoformat(),
                "status": Offer.IN_PREPARATION,
                WarningsForm.ignore_warnings_id: "status-change-but-already-closed",
            },
        )
        self.assertRedirects(response, offer.get_absolute_url())

        offer.refresh_from_db()
        self.assertIsNone(offer.closed_on)

    def test_list(self):
        """Filter form smoke test"""
        offer = factories.OfferFactory.create()
        self.client.force_login(factories.UserFactory.create())

        code = check_code(self, Offer.urls["list"])
        code("")
        code("q=test")
        code("s=all")
        code("s=10")
        code("s=20")
        code("s=20")
        code(f"org={offer.project.customer_id}")
        code(f"owned_by={offer.owned_by_id}")
        code("owned_by=-1")  # mine
        code("owned_by=0")  # only inactive

    def test_detail(self):
        """The detail URL of offers redirects to the project detail page anchor"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)

        self.assertRedirects(
            self.client.get("{}{}/".format(Offer.urls["list"], offer.id)),
            f"{offer.project.get_absolute_url()}#offer{offer.id}",
        )

    def test_create_message(self):
        """Attempting to directly create an offer only produces a help message"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get(Offer.urls["create"])
        self.assertRedirects(response, Offer.urls["list"])
        self.assertEqual(
            messages(response),
            [
                (
                    "Offers can only be created from projects: go to the project"
                    " and create the offer there."
                )
            ],
        )

    def test_status(self):
        """Offer status badge"""
        project = factories.ProjectFactory.create()
        today = dt.date.today()
        self.assertEqual(
            Offer(project=project, status=Offer.IN_PREPARATION).pretty_status,
            f"In preparation since {local_date_format(today)}",
        )
        self.assertEqual(
            Offer(
                project=project,
                status=Offer.OFFERED,
                offered_on=today,
                valid_until=today,
            ).pretty_status,
            f"Offered on {local_date_format(today)}",
        )
        self.assertEqual(
            Offer(
                project=project, status=Offer.DECLINED, closed_on=today
            ).pretty_status,
            f"Declined on {local_date_format(today)}",
        )
        self.assertEqual(Offer(project=project, status="42").pretty_status, "42")

    def test_discard_only_unsent_offers(self):
        """Offers which have been sent are declined, not discarded"""
        complete = {"title": "Relaunch", "postal_address": "Customer\nStreet\nCity"}
        offer = factories.OfferFactory.create(
            status=Offer.OFFERED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
            **complete,
        )
        offer.status = Offer.DISCARDED
        with self.assertRaises(ValidationError) as cm:
            offer.full_clean()
        self.assertIn("status", cm.exception.message_dict)

        offer = factories.OfferFactory.create(**complete)
        offer.status = Offer.DISCARDED
        offer.full_clean()
        offer.save()
        self.assertEqual(offer.closed_on, dt.date.today())

    def test_declined_offer(self):
        """Declined offers' services do not allow logging and are not part of
        service hours"""
        project = factories.ProjectFactory.create()

        offer1 = factories.OfferFactory.create(project=project, status=Offer.DECLINED)
        offer2 = factories.OfferFactory.create(project=project)

        factories.ServiceFactory.create(project=project, offer=offer1, effort_hours=10)
        factories.ServiceFactory.create(project=project, offer=offer2, effort_hours=20)
        factories.ServiceFactory.create(project=project, effort_hours=40)

        gs = project.grouped_services
        self.assertEqual([offer2, None, offer1], [row[0] for row in gs["offers"]])
        self.assertEqual(gs["service_hours"], Decimal("60.00"))  # Not 70

        self.assertEqual(project.services.logging().count(), 2)

    def test_offer_copying(self):
        """Offers can be copied to different projects"""
        offer = factories.OfferFactory.create()
        factories.ServiceFactory.create(project=offer.project, offer=offer)

        self.client.force_login(offer.owned_by)
        response = self.client.get(offer.urls["copy"])
        self.assertContains(
            response,
            'data-autocomplete-url="{}?only_open=on"'.format(
                Project.urls["autocomplete"]
            ),
        )

        response = self.client.post(
            offer.urls["copy"], {"modal-project": offer.project.pk}, headers=MODAL
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="same-project"')

        project = factories.ProjectFactory.create()
        response = self.client.post(
            offer.urls["copy"], {"modal-project": project.pk}, headers=MODAL
        )
        offer = project.offers.first()
        self.assertEqual(
            response.headers.get("HX-Redirect"),
            f"{project.get_absolute_url()}#offer{offer.pk}",
        )

        self.assertEqual(project.offers.count(), 1)
        self.assertEqual(project.services.count(), 1)

    def test_offer_copying_logging_and_retainer(self):
        """Copies allow logging (invoicing may have disabled it on the
        original) and stay budget retainers"""
        offer = factories.OfferFactory.create(is_budget_retainer=True)
        factories.ServiceFactory.create(
            project=offer.project, offer=offer, allow_logging=False
        )
        copy = offer.copy_to(
            project=factories.ProjectFactory.create(), owned_by=offer.owned_by
        )
        self.assertTrue(copy.is_budget_retainer)
        self.assertTrue(copy.services.get().allow_logging)

    def test_offer_copying_applies_flat_rate(self):
        """Copies of offers get the flat rate of their new project"""
        offer = factories.OfferFactory.create()
        factories.ServiceFactory.create(
            project=offer.project, offer=offer, effort_type="Any", effort_rate=140
        )
        project = factories.ProjectFactory.create(flat_rate=160)

        self.client.force_login(offer.owned_by)
        response = self.client.post(
            offer.urls["copy"], {"modal-project": project.pk}, headers=MODAL
        )
        self.assertTrue(response.headers.get("HX-Redirect"))
        service = project.services.get()
        self.assertEqual(service.effort_rate, 160)
        self.assertEqual(service.effort_type, "Pauschalsatz")

    def test_offer_copying_postal_address(self):
        """Copies keep the postal address for the same customer, otherwise
        they get one of the new project's contact, and can be changed
        through the API"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        factories.ServiceFactory.create(project=offer.project, offer=offer)
        same_customer = factories.ProjectFactory.create(
            customer=offer.project.customer, contact=offer.project.contact
        )
        other = factories.ProjectFactory.create()
        factories.PostalAddressFactory.create(person=other.contact)

        self.client.force_login(offer.owned_by)
        for project in [same_customer, other]:
            response = self.client.post(
                offer.urls["copy"], {"modal-project": project.pk}, headers=MODAL
            )
            self.assertTrue(response.headers.get("HX-Redirect"))
        copy = same_customer.offers.get()
        self.assertEqual(copy.postal_address, "A\nStreet\nCity")
        self.assertNotEqual(other.offers.get().postal_address, "")
        self.assertNotEqual(other.offers.get().postal_address, "A\nStreet\nCity")

        response = self.client.patch(
            f"/api/offers/{copy.pk}/",
            {"title": "Renamed"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_no_offers_on_closed_projects(self):
        """Offers can't be created on or copied to closed projects"""
        project = factories.ProjectFactory.create(closed_on=in_days(-1))
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["createoffer"],
            {
                "title": "Stuff",
                "owned_by": project.owned_by_id,
                **services_formset(),
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "8.10",
                "postal_address": "A\nStreet\nCity",
                "status": Offer.IN_PREPARATION,
            },
        )
        self.assertContains(response, "The project is closed.")

        offer = factories.OfferFactory.create()
        response = self.client.post(offer.urls["copy"], {"modal-project": project.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(project.offers.count(), 0)

    def test_no_open_offers_on_closed_projects(self):
        """Closed offers of closed projects can't be put back into
        preparation nor offered again, nothing would settle them"""
        offer = factories.OfferFactory.create(
            status=Offer.DECLINED,
            offered_on=in_days(-30),
            valid_until=in_days(30),
            closed_on=in_days(-5),
        )
        offer.project.closed_on = in_days(-5)
        offer.project.save()
        self.client.force_login(offer.owned_by)
        for status in [Offer.OFFERED, Offer.IN_PREPARATION]:
            with self.subTest(status=status):
                response = self.client.post(
                    f"{offer.urls['set_status']}?status={status}",
                    {
                        "offered_on": in_days(-30).isoformat(),
                        "valid_until": in_days(30).isoformat(),
                        WarningsForm.ignore_warnings_id: (
                            "status-change-but-already-closed"
                        ),
                    },
                    headers=MODAL,
                )
                self.assertContains(response, "The project is closed.")
                offer.refresh_from_db()
                self.assertEqual(offer.status, Offer.DECLINED)

        # Accepting stays possible
        response = self.client.post(
            f"{offer.urls['set_status']}?status={Offer.ACCEPTED}",
            {
                "offered_on": in_days(-30).isoformat(),
                "valid_until": in_days(30).isoformat(),
                "closed_on": in_days(-5).isoformat(),
                WarningsForm.ignore_warnings_id: "status-change-but-already-closed",
            },
            headers=MODAL,
        )
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.ACCEPTED)

    def test_postal_address_validation(self):
        """Postal addresses are validated (a bit)"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        url = project.urls["createoffer"]
        response = self.client.post(
            url,
            {
                "title": "Stuff",
                "owned_by": project.owned_by_id,
                **services_formset(),
                "discount": "10",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything",
                "status": Offer.IN_PREPARATION,
            },
        )
        self.assertContains(response, 'value="short-postal-address"')

    def test_grouped_services_empty_offers(self):
        """Offers without services still appear in Project.grouped_services"""
        offer = factories.OfferFactory.create()
        gs = offer.project.grouped_services

        self.assertEqual(gs["offers"][0][0], offer)
        self.assertEqual(gs["offers"][0][1]["services"], [])

    def test_offer_deletion_without_logbook(self):
        """Offers without linked logged hours can be deleted, including all services"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)

        response = self.client.get(offer.urls["delete"])
        self.assertContains(response, "delete_services")

        response = self.client.post(offer.urls["delete"], {"delete_services": "on"})
        self.assertRedirects(response, offer.project.urls["detail"])

        self.assertEqual(offer.project.services.count(), 0)

    def test_offer_deletion_deletes_emptied_milestones(self):
        """Deleting the offer's planned work deletes the milestones it
        emptied, like deleting planned work elsewhere"""
        offer = factories.OfferFactory.create()
        milestone = factories.MilestoneFactory.create(
            project=offer.project, date=in_days(30)
        )
        factories.PlannedWorkFactory.create(
            project=offer.project,
            offer=offer,
            milestone=milestone,
            weeks=[monday() + dt.timedelta(days=14)],
        )
        self.client.force_login(offer.owned_by)

        response = self.client.post(offer.urls["delete"], {"delete_planned_work": "on"})
        self.assertRedirects(response, offer.project.urls["detail"])
        self.assertFalse(offer.project.milestones.exists())

    def test_offer_deletion_with_logbook(self):
        """Offers with some linked logged hours can be deleted, but the service stays"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)
        service = factories.ServiceFactory.create(project=offer.project, offer=offer)
        factories.LoggedHoursFactory.create(service=service)

        response = self.client.get(offer.urls["delete"])
        self.assertNotContains(response, "delete_services")

        response = self.client.post(offer.urls["delete"], {"delete_services": "on"})
        self.assertRedirects(response, offer.project.urls["detail"])

        self.assertEqual(offer.project.services.count(), 1)

    def test_offer_deletion_offered_or_accepted(self):
        """Offers which have been sent or accepted cannot be deleted"""
        offer = factories.OfferFactory.create(
            offered_on=dt.date.today(), valid_until=dt.date.today()
        )
        self.client.force_login(offer.owned_by)

        for status in [Offer.OFFERED, Offer.ACCEPTED]:
            Offer.objects.filter(pk=offer.pk).update(
                status=status,
                closed_on=dt.date.today() if status >= Offer.ACCEPTED else None,
            )
            response = self.client.post(offer.urls["delete"])
            self.assertRedirects(response, offer.get_absolute_url())
            self.assertTrue(Offer.objects.filter(pk=offer.pk).exists())
            self.assertEqual(
                messages(response),
                ["Offers which have been sent or accepted cannot be deleted."],
            )

        Offer.objects.filter(pk=offer.pk).update(
            status=Offer.DECLINED, closed_on=dt.date.today()
        )
        response = self.client.post(offer.urls["delete"])
        self.assertRedirects(response, offer.project.urls["detail"])
        self.assertFalse(Offer.objects.filter(pk=offer.pk).exists())

    def test_offer_form_services(self):
        """The offer form changes its services and calculates the total"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        service = factories.ServiceFactory.create(offer=offer, project=offer.project)

        self.client.force_login(offer.owned_by)
        response = self.client.get(offer.urls["update"])
        self.assertContains(response, "data-effort-rate", 2)  # Empty form too
        self.assertContains(response, 'name="services-0-description"')
        self.assertContains(response, 'name="services-0-is_optional"')
        self.assertContains(response, 'name="services-__prefix__-service_type"')

        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(
                    service,
                    effort_type="Programming",
                    effort_rate=250,
                    effort_hours=10,
                    cost=35,
                ),
                discount=100,
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())

        offer.refresh_from_db()
        service.refresh_from_db()
        self.assertEqual(service.service_cost, 250 * 10 + 35)
        self.assertEqual(offer.total_excl_tax, 250 * 10 + 35 - 100)

        # Offer has been
        # - inserted (its search index isn't audited)
        # - updated once when adding the service (the order of its items)
        # - updated once when saving the form (the services skip their offer)
        actions = LoggedAction.objects.for_model(offer).with_data(id=offer.id)
        self.assertEqual([action.action for action in actions], ["I", "U", "U"])

    def test_changed_since_loaded(self):
        """Saving the offer form after a service has been changed elsewhere
        (e.g. through the API) warns instead of putting back the old hours"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        service = factories.ServiceFactory.create(
            offer=offer,
            project=offer.project,
            effort_type="Programming",
            effort_rate=100,
            effort_hours=10,
        )
        self.client.force_login(offer.owned_by)

        response = self.client.get(offer.urls["update"])
        self.assertContains(response, 'name="loaded_state"')
        data = offer_form_data(
            offer,
            service_data(service),
            loaded_state=response.context["form"]["loaded_state"].value(),
        )

        response = self.client.patch(
            f"/api/services/{service.pk}/",
            {"hours": "20"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

        response = self.client.post(offer.urls["update"], data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["form"].warnings), ["changed-since-loaded"]
        )
        self.assertContains(response, "services")
        service.refresh_from_db()
        self.assertEqual(service.effort_hours, 20)

        # Ignoring the warning saves the form's values
        response = self.client.post(
            offer.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "changed-since-loaded"},
        )
        self.assertRedirects(response, offer.get_absolute_url())
        service.refresh_from_db()
        self.assertEqual(service.effort_hours, 10)

    def test_service_dragged_away_since_loaded(self):
        """A service without offer dragged into another offer after the offer
        form has been loaded stays there: the form warns, then leaves it
        alone"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        project = offer.project
        other = factories.OfferFactory.create(project=project)
        own = factories.ServiceFactory.create(project=project, offer=offer)
        loose = factories.ServiceFactory.create(project=project, title="Loose")
        self.client.force_login(offer.owned_by)

        response = self.client.get(offer.urls["update"])
        data = offer_form_data(
            offer,
            service_data(own),
            service_data(loose, title="Loose changed"),
            loaded_state=response.context["form"]["loaded_state"].value(),
        )
        response = self.client.post(
            Service.urls["set_order"], {"ids": [loose.pk], "offer": other.pk}
        )
        self.assertEqual(response.status_code, 202)

        response = self.client.post(offer.urls["update"], data)
        self.assertEqual(
            list(response.context["form"].warnings), ["changed-since-loaded"]
        )
        response = self.client.post(
            offer.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "changed-since-loaded"},
        )
        self.assertRedirects(response, offer.get_absolute_url())
        loose.refresh_from_db()
        self.assertEqual((loose.offer, loose.title), (other, "Loose"))

    def test_offer_form_orders_services(self):
        """Services are saved in the order they are shown, also when nothing
        else has changed; optional services don't count"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        first = factories.ServiceFactory.create(
            offer=offer,
            project=offer.project,
            effort_type="Programming",
            effort_rate=100,
            effort_hours=10,
        )
        second = factories.ServiceFactory.create(
            offer=offer,
            project=offer.project,
            effort_type="Programming",
            effort_rate=100,
            effort_hours=10,
        )

        self.client.force_login(offer.owned_by)
        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(first, position=20, is_optional="on"),
                service_data(second, position=10, description="Details"),
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        self.assertEqual(list(offer.services.all()), [second, first])
        second.refresh_from_db()
        self.assertEqual(second.description, "Details")
        offer.refresh_from_db()
        self.assertEqual(offer.subtotal, 1000)

        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(first, position=10, is_optional="on"),
                service_data(second, position=20),
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        self.assertEqual(list(offer.services.all()), [first, second])

    def test_offer_form_adds_and_removes_services(self):
        """New services and services of the project without offer are added
        to the offer, removed services stay on the project"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        service = factories.ServiceFactory.create(offer=offer, project=offer.project)
        unoffered = factories.ServiceFactory.create(
            project=offer.project, cost=200, title="Unoffered"
        )
        other_offer = factories.OfferFactory.create(project=offer.project)
        other = factories.ServiceFactory.create(
            project=offer.project, offer=other_offer
        )

        self.client.force_login(offer.owned_by)
        response = self.client.get(offer.urls["update"])
        self.assertContains(response, 'data-add-service="services-1"')
        self.assertContains(response, "Unoffered")
        # Match the hidden ID inputs of the services formset, other inputs
        # and options may have the same value
        content = response.content.decode()
        self.assertRegex(content, rf'name="services-\d+-id" value="{unoffered.pk}"')
        self.assertNotRegex(content, rf'name="services-\d+-id" value="{other.pk}"')

        new = {
            "title": "New",
            "in_offer": "on",
            "effort_type": "Programming",
            "effort_rate": 100,
            "effort_hours": 5,
        }
        empty = {"in_offer": "on", "position": 40}
        removed = {"title": "Removed", "in_offer": ""}
        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(service, in_offer=""),
                service_data(unoffered, position=10),
                new,
                empty,
                removed,
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())

        new = offer.services.get(title="New")
        self.assertEqual(new.project, offer.project)
        self.assertEqual(list(offer.services.all()), [unoffered, new])
        service.refresh_from_db()
        self.assertIsNone(service.offer)
        self.assertEqual(service.project, offer.project)
        self.assertFalse(Service.objects.filter(title="Removed").exists())
        offer.refresh_from_db()
        self.assertEqual(offer.subtotal, 700)

    def test_moving_services_into_completed_offers(self):
        """Services moved into offers whose work has been completed can't be
        logged on anymore, that's a warning (offer form, service form, API)"""
        offer = factories.OfferFactory.create(
            title="Done", status=Offer.SERVICE_GROUP, work_completed_on=in_days(-1)
        )
        project = offer.project
        service = factories.ServiceFactory.create(project=project, title="Late")
        self.client.force_login(offer.owned_by)

        data = offer_form_data(
            offer,
            service_data(service),
            status=Offer.SERVICE_GROUP,
            work_completed_on=offer.work_completed_on.isoformat(),
        )
        data.pop(WarningsForm.ignore_warnings_id)
        response = self.client.post(offer.urls["update"], data)
        self.assertContains(
            response,
            "The work of this offer has been completed, services added to it"
            " can&#x27;t be logged on anymore: Late.",
        )

        response = self.client.post(
            service.urls["update"],
            {
                "title": service.title,
                "offer": offer.pk,
                "effort_type": "Programming",
                "effort_rate": "180",
                "allow_logging": "on",
            },
            headers=MODAL,
        )
        self.assertContains(response, 'value="work-completed"')

        url = f"/api/services/{service.pk}/"
        response = self.client.patch(
            url, {"offer": offer.pk}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error.get("code") for error in response.json()["detail"]],
            ["work-completed"],
        )
        response = self.client.patch(
            f"{url}?ignore_warnings=work-completed",
            {"offer": offer.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        service.refresh_from_db()
        self.assertEqual(service.offer, offer)

        # New services preselecting the offer (?offer=) are warned about too
        response = self.client.post(
            project.urls["createservice"] + f"?offer={offer.pk}",
            {
                "title": "New",
                "offer": offer.pk,
                "effort_type": "Programming",
                "effort_rate": "180",
                "allow_logging": "on",
            },
            headers=MODAL,
        )
        self.assertContains(response, 'value="work-completed"')

    def test_budget_retainer_warning(self):
        """Budget retainers and other offers on the same project are a
        warning: the retainer is released with services without offer"""
        offer = factories.OfferFactory.create()
        project = offer.project
        factories.OfferFactory.create(project=project)
        self.client.force_login(project.owned_by)

        def post(url, offer, **kwargs):
            data = offer_form_data(offer, **kwargs)
            data.pop(WarningsForm.ignore_warnings_id)
            return self.client.post(url, data)

        response = post(offer.urls["update"], offer, is_budget_retainer="on")
        self.assertContains(response, 'value="budget-retainer"')

        offer.is_budget_retainer = True
        offer.save()
        new = Offer(project=project, owned_by=project.owned_by, title="New")
        response = post(project.urls["createoffer"], new)
        self.assertContains(response, 'value="budget-retainer"')

        # Saving the retainer again doesn't warn
        response = post(offer.urls["update"], offer, is_budget_retainer="on")
        self.assertRedirects(response, offer.get_absolute_url())

    def test_create_offer_with_services(self):
        """Offers are created with new services and services of the project
        without offer"""
        project = factories.ProjectFactory.create()
        unoffered = factories.ServiceFactory.create(project=project, cost=200)

        self.client.force_login(project.owned_by)
        response = self.client.get(project.urls["createoffer"])
        self.assertContains(response, 'data-add-service="services-0"')

        offer = Offer(project=project, owned_by=project.owned_by, title="Offer")
        response = self.client.post(
            project.urls["createoffer"],
            offer_form_data(
                offer,
                service_data(unoffered),
                {"title": "New", "in_offer": "on", "cost": 100},
            ),
        )
        offer = project.offers.get()
        self.assertRedirects(response, offer.get_absolute_url())
        self.assertEqual(
            [service.title for service in offer.services.all()],
            [unoffered.title, "New"],
        )
        self.assertEqual(offer.subtotal, 300)

    def test_offer_form_keeps_rates_of_invoiced_services(self):
        """Invoiced services keep their effort type and rate, also in the
        offer form"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        service = factories.ServiceFactory.create(
            offer=offer, project=offer.project, effort_type="Design", effort_rate=100
        )
        factories.LoggedHoursFactory.create(service=service, hours=2)
        factories.InvoiceFactory.create(
            project=offer.project,
            customer=offer.project.customer,
            contact=offer.project.contact,
            type=Invoice.SERVICES,
        ).create_services_from_logbook([service])

        self.client.force_login(offer.owned_by)
        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(
                    service, effort_type="Programming", effort_rate=250, effort_hours=10
                ),
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        service.refresh_from_db()
        self.assertEqual(service.effort_type, "Design")
        self.assertEqual(service.effort_rate, 100)
        self.assertEqual(service.effort_hours, 10)

    def test_offer_form_moves_invoiced_services(self):
        """Invoiced services may be removed from and added to offers of
        their project, the invoice lines still point to them"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        service = factories.ServiceFactory.create(offer=offer, project=offer.project)
        unoffered = factories.ServiceFactory.create(project=offer.project)
        factories.InvoiceFactory.create(
            project=offer.project,
            customer=offer.project.customer,
            contact=offer.project.contact,
            type=Invoice.SERVICES,
        ).create_services_from_offer([service, unoffered])

        self.client.force_login(offer.owned_by)
        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer, service_data(service, in_offer=""), service_data(unoffered)
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        self.assertEqual(list(offer.services.all()), [unoffered])
        service.refresh_from_db()
        self.assertIsNone(service.offer)

    def test_work_completed_on_not_in_the_future(self):
        """Work can't be completed in the future, the date prohibits logging
        right away"""
        offer = factories.OfferFactory.create(
            title="Offer", postal_address="A\nStreet\nCity"
        )
        self.client.force_login(offer.owned_by)
        data = {
            "title": offer.title,
            "owned_by": offer.owned_by_id,
            **services_formset(),
            "status": offer.status,
            "postal_address": offer.postal_address,
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            WarningsForm.ignore_warnings_id: "on",
        }
        response = self.client.post(
            offer.urls["update"],
            data | {"work_completed_on": in_days(1).isoformat()},
        )
        self.assertContains(response, "Work cannot be completed in the future.")

        response = self.client.post(
            offer.urls["update"],
            data | {"work_completed_on": dt.date.today().isoformat()},
        )
        self.assertRedirects(response, offer.get_absolute_url())

    def test_no_changes_to_services_of_sent_offers(self):
        """The services of offers which have been sent or accepted can't be
        repriced, added or removed (put them back into preparation first)"""
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
            title="Accepted",
            postal_address="A\nStreet\nCity",
        )
        service = factories.ServiceFactory.create(
            offer=offer,
            project=offer.project,
            effort_type="Programming",
            effort_rate=100,
            effort_hours=10,
        )
        unoffered = factories.ServiceFactory.create(project=offer.project, cost=500)
        self.client.force_login(offer.owned_by)

        response = self.client.get(offer.urls["update"])
        self.assertNotContains(response, "data-add-service")
        self.assertNotContains(response, "data-sortable-grabber")
        self.assertContains(response, 'name="services-0-effort_rate"')

        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(service, effort_rate=250),
                service_data(unoffered),
                offered_on=offer.offered_on.isoformat(),
                valid_until=offer.valid_until.isoformat(),
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        service.refresh_from_db()
        self.assertEqual(service.effort_rate, 100)
        self.assertEqual(list(offer.services.all()), [service])

    def test_sending_an_offer_with_changed_services(self):
        """Services can be changed together with sending the offer, the
        status before the change counts"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        service = factories.ServiceFactory.create(
            offer=offer,
            project=offer.project,
            effort_type="Programming",
            effort_rate=100,
            effort_hours=10,
        )
        self.client.force_login(offer.owned_by)
        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(service, effort_rate=250),
                status=Offer.OFFERED,
                offered_on=dt.date.today().isoformat(),
                valid_until=in_days(30).isoformat(),
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.OFFERED)
        self.assertEqual(offer.subtotal, 2500)

    def test_offer_form_with_flat_rate(self):
        """Offers of projects with flat rates do not allow editing effort
        rates"""
        project = factories.ProjectFactory.create(flat_rate=160)
        offer = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(offer=offer, project=project)

        self.client.force_login(project.owned_by)
        response = self.client.get(offer.urls["update"])
        self.assertContains(
            response,
            '<input type="number" name="services-0-effort_rate" step="0.01" class="form-control" disabled id="id_services-0-effort_rate">',
            html=True,
        )

    def test_offer_form_headings(self):
        """Headings are added, changed, moved and deleted between the
        services of the offer"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        first = factories.ServiceFactory.create(offer=offer, project=offer.project)
        second = factories.ServiceFactory.create(offer=offer, project=offer.project)

        self.client.force_login(offer.owned_by)
        response = self.client.get(offer.urls["update"])
        self.assertContains(response, 'name="headings-__prefix__-title"')
        self.assertContains(response, 'data-add-row="headings"')

        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(first, position=20),
                service_data(second, position=40),
            )
            | headings_formset(
                {"title": "Concept", "description": "Ideas", "position": 10},
                {"title": "Implementation", "position": 30},
                # Left empty, and one which was removed again
                {"position": 50},
                {"title": "Removed", "position": 60, "DELETE": "on"},
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        concept, implementation = offer.headings.all()
        self.assertEqual(offer.items(), [concept, first, implementation, second])
        self.assertEqual(concept.description, "Ideas")

        # Headings move independently of the services
        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(first, position=20),
                service_data(second, position=30),
            )
            | headings_formset(
                {"id": concept.id, "title": "Concept", "position": 10},
                {
                    "id": implementation.id,
                    "title": "Later",
                    "position": 40,
                    "DELETE": "on",
                },
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        offer.refresh_from_db()
        self.assertEqual(offer.items(), [concept, first, second])

        response = self.client.get(offer.project.get_absolute_url())
        self.assertContains(response, f'data-sortable-item="heading-{concept.pk}"')

        pdf = self.client.get(offer.urls["pdf"])
        self.assertEqual(pdf.status_code, 200)

    def test_no_changes_to_headings_of_sent_offers(self):
        """Headings of offers which have been sent stay as they were sent"""
        offer = factories.OfferFactory.create(
            status=Offer.OFFERED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
            postal_address="A\nStreet\nCity",
        )
        heading = OfferHeading.objects.create(offer=offer, title="Concept")
        self.client.force_login(offer.owned_by)

        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                offered_on=offer.offered_on.isoformat(),
                valid_until=offer.valid_until.isoformat(),
            )
            | headings_formset({"id": heading.id, "title": "Changed", "DELETE": "on"}),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        heading.refresh_from_db()
        self.assertEqual(heading.title, "Concept")

        response = self.client.post(
            Service.urls["set_order"], {"ids": [f"heading-{heading.pk}"]}
        )
        self.assertEqual(response.status_code, 403)

    def test_project_page_orders_headings(self):
        """The project page orders services and headings of offers in
        preparation together"""
        offer = factories.OfferFactory.create()
        service = factories.ServiceFactory.create(offer=offer, project=offer.project)
        heading = OfferHeading.objects.create(offer=offer, title="Concept")
        self.client.force_login(offer.owned_by)

        self.assertEqual(offer.items(), [heading, service])
        response = self.client.post(
            Service.urls["set_order"],
            {"ids": [service.pk, f"heading-{heading.pk}", "heading-x", "unknown"]},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(offer.items(), [service, heading])

    def test_reorder_services_keeps_headings(self):
        """Reordering only the services keeps the headings in their place"""
        offer = factories.OfferFactory.create()
        a, b, c = (
            factories.ServiceFactory.create(offer=offer, project=offer.project)
            for _ in range(3)
        )
        h1 = OfferHeading.objects.create(offer=offer, title="One", position=0)
        h2 = OfferHeading.objects.create(
            offer=offer, title="Two", position=b.position + 1
        )
        self.assertEqual(offer.items(), [h1, a, b, h2, c])

        reorder_services([c, a, b], headings=offer.headings.all())
        offer.refresh_from_db()
        self.assertEqual(offer.items(), [h1, c, a, h2, b])

    def test_copy_offer_with_headings(self):
        """Copies of offers have the same headings"""
        offer = factories.OfferFactory.create()
        service = factories.ServiceFactory.create(offer=offer, project=offer.project)
        OfferHeading.objects.create(
            offer=offer, title="Concept", description="Ideas", position=0
        )
        copy = offer.copy_to(project=offer.project, owned_by=offer.owned_by)
        self.assertEqual(
            [str(item) for item in copy.items()], ["Concept", str(service)]
        )
        self.assertEqual(copy.headings.get().description, "Ideas")

    def test_copied_offer_tax_rate(self):
        """Copies of offers are new offers with today's tax rate"""
        offer = factories.OfferFactory.create(tax_rate=Decimal("7.70"))
        copy = offer.copy_to(project=offer.project, owned_by=offer.owned_by)
        self.assertEqual(copy.tax_rate, default_tax_rate())

    def test_pricing_redirects_to_the_offer_form(self):
        """The pricing has been merged into the offer form"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)
        response = self.client.get(offer.urls["pricing"])
        self.assertRedirects(response, offer.urls["update"])

    def test_renumber_offers(self):
        """Offers can be renumbered (and reordered)"""
        project = factories.ProjectFactory.create()
        offer1 = factories.OfferFactory.create(project=project)
        offer2 = factories.OfferFactory.create(project=project)
        field1 = f"offer_{offer1.pk}_code"
        field2 = f"offer_{offer2.pk}_code"

        self.client.force_login(project.owned_by)
        response = self.client.get(project.urls["renumber_offers"])
        self.assertContains(response, field1)
        self.assertContains(response, field2)

        response = self.client.post(
            project.urls["renumber_offers"], {field1: 1, field2: 1}
        )
        self.assertContains(response, "Codes must be unique")

        response = self.client.post(
            project.urls["renumber_offers"], {field1: 4, field2: 3}
        )
        self.assertRedirects(response, project.urls["detail"])

        offer1.refresh_from_db()
        offer2.refresh_from_db()

        self.assertEqual(offer1._code, 4)
        self.assertEqual(offer2._code, 3)

    def test_please_decline(self):
        """Please do not decline offers but update them and send them again"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)

        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Stuff",
                "owned_by": offer.owned_by_id,
                **services_formset(),
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "offered_on": in_days(0).isoformat(),
                "valid_until": in_days(60).isoformat(),
                "status": Offer.DECLINED,
            },
        )
        self.assertContains(
            response,
            "However, if you just want to change a few things and send the offer",
        )

        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Stuff",
                "owned_by": offer.owned_by_id,
                **services_formset(),
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "7.70",
                "postal_address": "Anything\nStreet\nCity",
                "offered_on": in_days(0).isoformat(),
                "valid_until": in_days(60).isoformat(),
                "status": Offer.DECLINED,
                WarningsForm.ignore_warnings_id: "yes-please-decline",
            },
        )
        self.assertRedirects(
            response, offer.get_absolute_url(), fetch_redirect_response=False
        )

        offer.refresh_from_db()  # Refresh the offer title etc.
        self.assertEqual(
            messages(response),
            [
                (
                    f"All offers of project {offer.project} are declined. You might "
                    "want to close the project now?"
                ),
                f"Offer '{offer}' has been updated successfully.",
            ],
        )

        offer.project.closed_on = dt.date.today()
        self.assertIsNone(offer.project.solely_declined_offers_warning(request=None))

    def test_change_declined_offer(self):
        """Changing a declined offer doesn't ask to confirm declining again"""
        offer = factories.OfferFactory.create(
            status=Offer.DECLINED,
            offered_on=in_days(-10),
            closed_on=in_days(-1),
            postal_address="Anything\nStreet\nCity",
        )
        self.client.force_login(offer.owned_by)
        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Renamed",
                "owned_by": offer.owned_by_id,
                **services_formset(),
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "8.10",
                "postal_address": "Anything\nStreet\nCity",
                "offered_on": in_days(-10).isoformat(),
                "valid_until": in_days(60).isoformat(),
                "closed_on": in_days(-1).isoformat(),
                "status": Offer.DECLINED,
            },
        )
        self.assertEqual(response.status_code, 302)
        offer.refresh_from_db()
        self.assertEqual(offer.title, "Renamed")

    def test_closed_before_offered(self):
        """Closing dates before the offered date warn (e.g. accepted by phone
        before the offer was sent)"""
        offer = factories.OfferFactory.create(
            status=Offer.OFFERED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
            postal_address="Anything\nStreet\nCity",
        )
        self.client.force_login(offer.owned_by)
        # The dialog only asks for the offered date if it's missing
        response = self.client.post(
            f"{offer.urls['set_status']}?status={Offer.ACCEPTED}",
            {"closed_on": in_days(-20).isoformat()},
            headers=MODAL,
        )
        self.assertContains(response, 'value="closed-before-offered"')
        data = {
            "title": "Website",
            "owned_by": offer.owned_by_id,
            **services_formset(),
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "8.10",
            "postal_address": "Anything\nStreet\nCity",
            "offered_on": in_days(-10).isoformat(),
            "valid_until": in_days(20).isoformat(),
            "closed_on": in_days(-20).isoformat(),
            "status": Offer.ACCEPTED,
        }
        response = self.client.post(offer.urls["update"], data)
        self.assertContains(response, 'value="closed-before-offered"')

        response = self.client.post(
            offer.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "closed-before-offered"},
        )
        self.assertEqual(response.status_code, 302)

    def test_discount_larger_than_subtotal(self):
        """The discount can't be larger than the subtotal, also when the
        services change in the same request"""
        service = factories.ServiceFactory.create(
            effort_type="Design", effort_rate=100, effort_hours=2
        )
        offer = factories.OfferFactory.create(project=service.project)
        service.offer = offer
        service.save()
        self.client.force_login(offer.owned_by)

        url = offer.urls["update"]
        response = self.client.post(
            url, offer_form_data(offer, service_data(service), discount="300")
        )
        self.assertContains(response, "The discount is larger than the subtotal.")

        response = self.client.post(
            url,
            offer_form_data(
                offer, service_data(service, effort_hours=4), discount="300"
            ),
        )
        self.assertEqual(response.status_code, 302)
        offer.refresh_from_db()
        self.assertEqual(offer.total_excl_tax, 100)

        response = self.client.post(
            url,
            offer_form_data(offer, service_data(service, in_offer=""), discount="300"),
        )
        self.assertContains(response, "The discount is larger than the subtotal.")

    def test_decline_offer_with_planned_work(self):
        """Declining an offer with linked planning entries forces a decision"""
        offer = factories.OfferFactory.create()
        factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, weeks=[in_days(7)]
        )
        self.client.force_login(offer.owned_by)

        data = {
            "title": "Stuff",
            "owned_by": offer.owned_by_id,
            **services_formset(),
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "7.70",
            "postal_address": "Anything\nStreet\nCity",
            "offered_on": in_days(0).isoformat(),
            "valid_until": in_days(60).isoformat(),
            "status": Offer.DECLINED,
            WarningsForm.ignore_warnings_id: "yes-please-decline",
        }

        # Neither warning acknowledgement nor a decision about the planning
        # entries have been given yet -- the form is rejected.
        response = self.client.post(offer.urls["update"], data)
        self.assertContains(
            response,
            "Please decide whether the linked planning entries should be deleted.",
        )
        self.assertEqual(offer.planned_work.count(), 1)

        # Deciding to keep the planning entries succeeds and leaves them be.
        response = self.client.post(
            offer.urls["update"], {**data, "delete_planned_work": "0"}
        )
        self.assertRedirects(
            response, offer.get_absolute_url(), fetch_redirect_response=False
        )
        self.assertEqual(offer.planned_work.count(), 1)

        # Later changes of the declined offer don't ask again
        response = self.client.get(offer.urls["update"])
        self.assertNotContains(response, "delete_planned_work")
        response = self.client.post(offer.urls["update"], {**data, "title": "Other"})
        self.assertRedirects(
            response, offer.get_absolute_url(), fetch_redirect_response=False
        )
        self.assertEqual(offer.planned_work.count(), 1)

    def test_third_party_costs_higher_than_cost(self):
        """Changed services with third party costs higher than their cost warn"""
        offer = factories.OfferFactory.create()
        service = factories.ServiceFactory.create(
            project=offer.project, offer=offer, cost=100, title="Printing"
        )
        self.client.force_login(offer.owned_by)
        data = offer_form_data(
            offer, service_data(service, third_party_costs="1000")
        ) | {WarningsForm.ignore_warnings_id: ""}

        response = self.client.post(offer.urls["update"], data)
        self.assertContains(response, "higher than costs: Printing")
        response = self.client.post(
            offer.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "third-party-costs-higher"},
        )
        self.assertEqual(response.status_code, 302)
        service.refresh_from_db()
        self.assertEqual(service.third_party_costs, 1000)

        # Not again when something else is changed
        data = offer_form_data(offer, service_data(service, title="Flyers")) | {
            WarningsForm.ignore_warnings_id: ""
        }
        response = self.client.post(offer.urls["update"], data)
        self.assertEqual(response.status_code, 302)

    def test_sending_with_an_old_tax_rate(self):
        """Offers sent with another tax rate than the current one (e.g.
        prepared before a rate change) warn, unless they're without VAT"""
        offer = factories.OfferFactory.create(tax_rate=Decimal("7.70"))
        self.client.force_login(offer.owned_by)
        url = f"{offer.urls['set_status']}?status={Offer.OFFERED}"
        data = {
            "offered_on": in_days(0).isoformat(),
            "valid_until": in_days(60).isoformat(),
        }
        self.assertContains(
            self.client.post(url, data, headers=MODAL), "The current tax rate is 8.1%"
        )
        # Today's rate counts, also when sent again with its previous date
        response = self.client.post(
            url,
            {"offered_on": "2023-12-01", "valid_until": "2024-01-31"},
            headers=MODAL,
        )
        self.assertContains(response, "The current tax rate is 8.1%")

        Offer.objects.update(status=Offer.IN_PREPARATION, offered_on=None)
        Offer.objects.update(liable_to_vat=False)
        self.assertNotContains(
            self.client.post(url, data, headers=MODAL), "current tax rate"
        )

    def test_set_status(self):
        """The status dialog changes the status and its dates only, with the
        offer form's warnings and the planned work decision"""
        offer = factories.OfferFactory.create(title="Kept")
        factories.ServiceFactory.create(
            project=offer.project, offer=offer, service_hours=10
        )
        factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, weeks=[in_days(7)]
        )
        self.client.force_login(offer.owned_by)
        url = offer.urls["set_status"]

        self.assertEqual(self.client.get(url, headers=MODAL).status_code, 400)
        response = self.client.get(f"{url}?status=99", headers=MODAL)
        self.assertEqual(response.status_code, 400)
        # Service groups are made in the offer form
        response = self.client.get(f"{url}?status={Offer.SERVICE_GROUP}", headers=MODAL)
        self.assertEqual(response.status_code, 400)

        response = self.client.get(f"{url}?status={Offer.OFFERED}", headers=MODAL)
        self.assertContains(response, 'name="offered_on"')
        self.assertContains(response, f'value="{in_days(60).isoformat()}"')
        self.assertNotContains(response, 'name="title"')

        response = self.client.post(
            f"{url}?status={Offer.OFFERED}",
            {
                "offered_on": in_days(-3).isoformat(),
                "valid_until": in_days(57).isoformat(),
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers["HX-Refresh"], "true")
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.OFFERED)
        self.assertEqual(offer.title, "Kept")
        self.assertEqual(offer.services.count(), 1)

        # Declining warns and asks about the planned work
        response = self.client.get(f"{url}?status={Offer.DECLINED}", headers=MODAL)
        self.assertContains(response, 'name="delete_planned_work"')
        response = self.client.post(
            f"{url}?status={Offer.DECLINED}",
            {"delete_planned_work": "1"},
            headers=MODAL,
        )
        self.assertContains(response, "yes-please-decline")
        response = self.client.post(
            f"{url}?status={Offer.DECLINED}",
            {
                "delete_planned_work": "1",
                WarningsForm.ignore_warnings_id: "yes-please-decline",
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.DECLINED)
        self.assertEqual(offer.closed_on, dt.date.today())
        self.assertEqual(offer.planned_work.count(), 0)

        # Accepting a declined offer
        response = self.client.post(
            f"{url}?status={Offer.ACCEPTED}",
            {"closed_on": in_days(-1).isoformat()},
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.ACCEPTED)
        self.assertEqual(offer.closed_on, in_days(-1))

    def test_set_status_of_offer_never_sent(self):
        """Accepting an offer in preparation asks for its offered dates, sent
        offers are declined, not discarded"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)
        url = offer.urls["set_status"]

        response = self.client.get(f"{url}?status={Offer.ACCEPTED}", headers=MODAL)
        self.assertContains(response, 'name="offered_on"')
        response = self.client.post(
            f"{url}?status={Offer.ACCEPTED}",
            {"closed_on": in_days(0).isoformat()},
            headers=MODAL,
        )
        self.assertContains(response, "Offered on date missing for selected state.")
        response = self.client.post(
            f"{url}?status={Offer.ACCEPTED}",
            {
                "offered_on": in_days(-5).isoformat(),
                "valid_until": in_days(55).isoformat(),
                "closed_on": in_days(0).isoformat(),
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers["HX-Refresh"], "true")
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.ACCEPTED)
        self.assertEqual(offer.offered_on, in_days(-5))

        self.assertNotIn(Offer.DISCARDED, dict(offer.other_statuses()))
        response = self.client.post(
            f"{url}?status={Offer.DISCARDED}", {}, headers=MODAL
        )
        self.assertContains(
            response, "Offers which have been sent are declined, not discarded."
        )

    def test_decline_offer_keeps_past_planned_work(self):
        """Declining an offer only deletes its planned work after the current
        week, like closing a project; only past work doesn't ask"""
        offer = factories.OfferFactory.create()
        this_week = monday()
        past = factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, weeks=[this_week - dt.timedelta(days=7)]
        )
        self.client.force_login(offer.owned_by)
        data = {
            "title": "Stuff",
            "owned_by": offer.owned_by_id,
            **services_formset(),
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "7.70",
            "postal_address": "Anything\nStreet\nCity",
            "offered_on": in_days(0).isoformat(),
            "valid_until": in_days(60).isoformat(),
            "status": Offer.DECLINED,
            WarningsForm.ignore_warnings_id: "yes-please-decline",
        }
        response = self.client.get(offer.urls["update"])
        self.assertNotContains(response, "delete_planned_work")

        spanning = factories.PlannedWorkFactory.create(
            project=offer.project,
            offer=offer,
            weeks=[this_week + dt.timedelta(days=days) for days in [0, 7, 14, 21]],
            planned_hours=40,
        )
        response = self.client.post(
            offer.urls["update"], {**data, "delete_planned_work": "1"}
        )
        self.assertRedirects(
            response, offer.get_absolute_url(), fetch_redirect_response=False
        )
        past.refresh_from_db()
        spanning.refresh_from_db()
        self.assertEqual(spanning.weeks, [this_week])
        self.assertEqual(spanning.planned_hours, 10)

    def test_discard_offer_with_planned_work(self):
        """Discarding an offer with linked planning entries forces a decision
        like declining it"""
        offer = factories.OfferFactory.create()
        factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, weeks=[in_days(7)]
        )
        self.client.force_login(offer.owned_by)
        data = {
            "title": "Stuff",
            "owned_by": offer.owned_by_id,
            **services_formset(),
            "discount": "0",
            "liable_to_vat": "1",
            "tax_rate": "7.70",
            "postal_address": "Anything\nStreet\nCity",
            "status": Offer.DISCARDED,
        }

        response = self.client.post(offer.urls["update"], data)
        self.assertContains(
            response,
            "Please decide whether the linked planning entries should be deleted.",
        )
        self.assertContains(response, "now that the offer is being discarded")

        response = self.client.post(
            offer.urls["update"], {**data, "delete_planned_work": "1"}
        )
        self.assertRedirects(
            response, offer.get_absolute_url(), fetch_redirect_response=False
        )
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.DISCARDED)
        self.assertEqual(offer.planned_work.count(), 0)

    @travel("2020-04-21 12:00")
    def test_offer_with_closed_project(self):
        """Sent offers on closed projects have a warning badge"""
        project = factories.ProjectFactory.create(closed_on=dt.date.today())
        offer = factories.OfferFactory.create(
            project=project, offered_on=dt.date.today(), status=Offer.OFFERED
        )

        self.assertEqual(
            offer.status_badge,
            '<span class="badge text-bg-warning">Offered on 21.04.2020, but project closed on 21.04.2020</span>',
        )

    @travel("2020-05-04 12:00")
    def test_offer_not_valid_anymore(self):
        """Sent offers which are not valid anymore have a warning badge"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project,
            offered_on=in_days(-90),
            valid_until=in_days(-30),
            status=Offer.OFFERED,
        )

        self.assertEqual(
            offer.status_badge,
            '<span class="badge text-bg-warning">Offered on 04.02.2020, but not valid anymore</span>',
        )

    def test_offers_ordering(self):
        """The ordering of offers is: Valid offers, not offered yet, declined offers"""
        project = factories.ProjectFactory.create()

        declined = factories.OfferFactory.create(
            project=project, offered_on=dt.date.today(), status=Offer.DECLINED
        )
        accepted = factories.OfferFactory.create(
            project=project, offered_on=dt.date.today(), status=Offer.ACCEPTED
        )
        in_preparation = factories.OfferFactory.create(project=project)
        factories.ServiceFactory.create(project=project)

        self.assertTrue(accepted < in_preparation)  # _code
        self.assertTrue(in_preparation < None)
        self.assertTrue(declined > None)
        self.assertTrue(in_preparation < declined)

        self.assertEqual(
            [row[0] for row in project.grouped_services["offers"]],
            [accepted, in_preparation, None, declined],
        )
        self.assertEqual(in_preparation < 42, 0)

    def test_model_validation(self):
        """Offer model validation"""
        offer = Offer(
            title="Test",
            project=factories.ProjectFactory.create(),
            owned_by=factories.UserFactory.create(),
            status=Offer.OFFERED,
            postal_address="Test\nStreet\nCity",
            _code=1,
        )

        with self.assertRaises(ValidationError) as cm:
            offer.clean_fields()
        self.assertEqual(
            list(cm.exception),
            [
                ("offered_on", ["Offered on date missing for selected state."]),
                ("valid_until", ["Valid until date missing for selected state."]),
            ],
        )

        with self.assertRaises(ValidationError) as cm:
            offer.offered_on = in_days(0)
            offer.valid_until = in_days(-1)
            offer.full_clean()
        self.assertEqual(
            list(cm.exception),
            [("valid_until", ["Valid until date has to be after offered on date."])],
        )

    def test_properties(self):
        """Offer property testing"""
        self.assertTrue(Offer(status=Offer.ACCEPTED).is_accepted)
        self.assertTrue(Offer(status=Offer.DECLINED).is_declined)

    def test_pdf_filenames(self):
        """PDF filenames contain the project number, customer and project title"""
        project = factories.ProjectFactory.create(
            customer__name="Müller & Söhne AG", title="Website/Relaunch 2027"
        )
        offer = factories.OfferFactory.create(project=project)
        self.client.force_login(project.owned_by)

        response = self.client.get(offer.urls["pdf"])
        self.assertEqual(
            response["content-disposition"],
            "inline; filename*=utf-8''"
            f"{offer.code}_M%C3%BCller-S%C3%B6hne-AG_Website-Relaunch-2027_Offerte.pdf",
        )

        response = self.client.get(
            project.urls["offers_pdf"] + "?disposition=attachment"
        )
        self.assertEqual(
            response["content-disposition"],
            "attachment; filename*=utf-8''"
            f"{project.code}_M%C3%BCller-S%C3%B6hne-AG_Website-Relaunch-2027_Offerten.pdf",
        )

    def test_pdf_error_in_users_language(self):
        """Errors generating PDFs are shown in the user's language, not the
        PDF's"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)

        with patch(
            "workbench.tools.pdf.PDFDocument.process_offer",
            side_effect=Exception("boom"),
        ):
            response = self.client.get(offer.urls["pdf"])
        self.assertEqual(messages(response), ["Unable to generate the PDF: boom"])

    def test_closed_on_editable(self):
        """The acceptance date can be edited"""
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED,
            offered_on=in_days(-30),
            valid_until=in_days(30),
        )
        self.client.force_login(offer.owned_by)
        response = self.client.post(
            offer.urls["update"],
            {
                "title": "Stuff",
                "owned_by": offer.owned_by_id,
                "discount": "0",
                "liable_to_vat": "1",
                "tax_rate": "8.10",
                "postal_address": "Anything\nStreet\nCity",
                **services_formset(),
                "offered_on": in_days(-30).isoformat(),
                "valid_until": in_days(30).isoformat(),
                "closed_on": in_days(-20).isoformat(),
                "status": Offer.ACCEPTED,
            },
        )
        self.assertRedirects(response, offer.get_absolute_url())
        offer.refresh_from_db()
        self.assertEqual(offer.closed_on, in_days(-20))

    def test_last_closed_on(self):
        """Reopened offers show when they were last accepted"""
        offer = factories.OfferFactory.create(
            status=Offer.ACCEPTED, closed_on=in_days(-20)
        )
        self.client.force_login(offer.owned_by)
        response = self.client.get(offer.urls["update"])
        self.assertNotContains(response, "Last accepted on")

        Offer.objects.filter(pk=offer.pk).update(
            status=Offer.IN_PREPARATION, closed_on=None
        )
        response = self.client.get(offer.urls["update"])
        self.assertContains(
            response,
            f"Last accepted on {local_date_format(in_days(-20))}."
            f' <a href="#" data-field-value="{in_days(-20).isoformat()}">',
        )

    def test_service_cost_excl_third_party_costs(self):
        """The base of percentage discounts: the service cost without what
        we pay others, of the non-optional services"""
        offer = factories.OfferFactory.create()
        for cost, third_party_costs, optional in [
            (2200, 2000, False),
            (500, None, False),
            (1000, 800, True),
        ]:
            factories.ServiceFactory.create(
                project=offer.project,
                offer=offer,
                effort_type="Programming",
                effort_rate=100,
                effort_hours=10,
                cost=cost,
                third_party_costs=third_party_costs,
                is_optional=optional,
            )
        service = offer.services.get(cost=2200)
        self.assertEqual(service.service_cost_excl_third_party_costs, Decimal(1200))
        self.assertEqual(
            offer.service_cost_excl_third_party_costs, Decimal(1200 + 1500)
        )

    def test_discount_percentage(self):
        """The discount can be entered as a percentage of the services excl.
        third party costs; the rows carry their third party costs, so that
        the base follows the services while editing"""
        offer = factories.OfferFactory.create(discount=270)
        factories.ServiceFactory.create(
            project=offer.project,
            offer=offer,
            cost=2200,
            third_party_costs=2000,
            effort_type="Programming",
            effort_rate=100,
            effort_hours=25,
        )
        self.client.force_login(offer.owned_by)

        response = self.client.get(offer.urls["update"])
        self.assertContains(response, 'data-percentage="#id_discount"')
        self.assertContains(response, 'data-percentage-base="2700.00"')

    def test_offer_form_third_party_costs(self):
        """Third party costs are entered in the offer form, also for new
        services"""
        offer = factories.OfferFactory.create(postal_address="A\nStreet\nCity")
        service = factories.ServiceFactory.create(
            offer=offer, project=offer.project, cost=500, third_party_costs=400
        )
        self.client.force_login(offer.owned_by)

        response = self.client.get(offer.urls["update"])
        self.assertContains(response, 'name="services-0-third_party_costs"')

        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer,
                service_data(service, third_party_costs=450),
                {
                    "position": 20,
                    "in_offer": "on",
                    "title": "Hosting",
                    "cost": 1200,
                    "third_party_costs": 1000,
                },
            ),
        )
        self.assertRedirects(response, offer.get_absolute_url())
        self.assertEqual(
            list(offer.services.values_list("title", "third_party_costs")),
            [("Any service", 450), ("Hosting", 1000)],
        )
        offer.refresh_from_db()
        self.assertEqual(offer.service_cost_excl_third_party_costs, 50 + 200)

        # Third party costs are a part of the cost
        response = self.client.post(
            offer.urls["update"],
            offer_form_data(
                offer, service_data(service, cost="", third_party_costs=100)
            ),
        )
        self.assertContains(response, "Cannot be empty if third party costs is set.")
