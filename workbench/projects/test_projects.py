import datetime as dt
import importlib
from decimal import Decimal

from django.apps import apps
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import factories
from workbench.accounts.features import F
from workbench.contacts.models import Organization
from workbench.deals.models import ClosingType, Deal
from workbench.invoices.models import Invoice
from workbench.logbook.models import LoggedHours
from workbench.offers.models import Offer
from workbench.planning.models import ExternalWork, PlannedWork
from workbench.projects.charts import projected_vs_invoiced_chart
from workbench.projects.forms import delete_future_planned_work
from workbench.projects.models import InternalType, Project, Service
from workbench.projects.views import projected_invoices_timeline
from workbench.reporting.squeeze import project_gross_margin
from workbench.timer.models import Timestamp
from workbench.tools.formats import currency, local_date_format
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, check_code, loaded_form_data, messages
from workbench.tools.validation import in_days, monday


class ProjectsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_old_projects_costs(self):
        """Costs are activity too"""
        hours = factories.LoggedHoursFactory.create(rendered_on=in_days(-70))
        self.assertEqual(list(Project.objects.old_projects()), [hours.service.project])
        factories.LoggedCostFactory.create(
            service=hours.service, rendered_on=in_days(-1)
        )
        self.assertEqual(list(Project.objects.old_projects()), [])

    @override_settings(FEATURES={"INTERNAL_TYPES": F.NEVER})
    def test_create(self):
        """Create a project and create, update, delete and merge a few services"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        person = factories.PersonFactory(
            organization=factories.OrganizationFactory.create()
        )

        response = self.client.post(
            Project.urls["create"],
            {
                # "customer": person.organization.pk,  automatic
                "contact": person.pk,
                "title": "Test project",
                "owned_by": user.pk,
                "type": Project.INTERNAL,
            },
        )
        self.assertEqual(response.status_code, 302)
        project = Project.objects.get()
        self.assertEqual(project.customer, person.organization)
        self.assertEqual(project.contact, person)
        self.assertRedirects(response, project.urls["detail"])

        response = self.client.post(
            project.urls["createservice"],
            {
                "title": "Consulting service",
                "effort_type": "Consulting",
                "effort_rate": "180",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.post(
            project.urls["createservice"],
            {
                "title": "Production service",
                "effort_type": "Production",
                # "effort_rate": "180",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertContains(response, "Either fill in all fields or none.")

        response = self.client.post(
            project.urls["createservice"],
            {
                "title": "Production service",
                # "effort_type": "Production",
                "effort_rate": "180",
                "third_party_costs": "20",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertContains(response, "Either fill in all fields or none.")
        self.assertContains(response, "Cannot be empty if third party costs is set.")

        response = self.client.post(
            project.urls["createservice"],
            {
                "title": "Production service",
                "effort_type": "Production",
                "effort_rate": "180",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        service1, service2 = project.services.all()

        service1.loggedcosts.create(created_by=user, rendered_by=user, cost=10)

        response = self.client.post(
            Service.urls["set_order"],
            {"ids": [service2.id, "9" * 5000, service1.id]},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(list(project.services.all()), [service2, service1])

        self.assertRedirects(
            self.client.get(service1.urls["detail"]),
            "{}#service{}".format(project.urls["detail"], service1.pk),
        )
        response = self.client.post(
            service1.urls["update"],
            {
                "title": "Production service",
                "effort_type": "Consulting",
                "effort_rate": "200",
                "effort_hours": 20,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        service1.refresh_from_db()
        self.assertAlmostEqual(service1.service_cost, 4000)

        response = self.client.post(service1.urls["delete"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(project.services.all()), {service1, service2})

        self.assertEqual(service1.loggedcosts.count(), 1)
        self.assertEqual(service2.loggedcosts.count(), 0)
        response = self.client.post(
            service1.urls["reassign_logbook"],
            {"service": service2.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        self.assertEqual(service1.loggedcosts.count(), 0)
        self.assertEqual(service2.loggedcosts.count(), 1)

    def test_pin_changes_data_with_post_only(self):
        """Pinning projects isn't possible with GET, links must not change data"""
        project = factories.ProjectFactory.create()
        user = project.owned_by
        self.client.force_login(user)
        url = project.urls["pin"]

        response = self.client.get(url + "?pinned=pinned")
        self.assertEqual(response.status_code, 405)
        self.assertFalse(user.pinned_projects.exists())

        response = self.client.post(url, {"pinned": "pinned"})
        self.assertEqual(response.json(), {"pinned": True})
        self.assertEqual(list(user.pinned_projects.all()), [project])

        response = self.client.post(url)
        self.assertEqual(response.json(), {"pinned": False})
        self.assertFalse(user.pinned_projects.exists())

    def test_create_service_returns_its_id(self):
        """The timer selects services created in the modal by their ID"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["createservice"],
            {"title": "Consulting service", "allow_logging": True},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(response["X-Object-Id"], str(project.services.get().pk))

    def test_reassign_include_invoiced(self):
        """Reassigning logbook entries leaves invoiced entries where they are
        unless they are included, the option is only offered if there are any"""
        project = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(project=project)
        target = factories.ServiceFactory.create(project=project)
        factories.LoggedHoursFactory.create(service=service, hours=3)
        factories.LoggedCostFactory.create(service=service, cost=100)
        self.client.force_login(project.owned_by)
        url = service.urls["reassign_logbook"]
        ajax = MODAL

        self.assertNotContains(self.client.get(url, headers=ajax), "include_invoiced")

        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([service])
        open_hours = factories.LoggedHoursFactory.create(service=service, hours=2)
        open_cost = factories.LoggedCostFactory.create(service=service, cost=50)
        self.assertContains(self.client.get(url, headers=ajax), "include_invoiced")

        response = self.client.post(url, {"service": target.pk}, headers=ajax)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(list(target.loggedhours.all()), [open_hours])
        self.assertEqual(list(target.loggedcosts.all()), [open_cost])
        self.assertEqual(service.loggedhours.count(), 1)
        self.assertEqual(service.loggedcosts.count(), 1)

        response = self.client.post(
            url, {"service": target.pk, "include_invoiced": "on"}, headers=ajax
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(service.loggedhours.count(), 0)
        self.assertEqual(service.loggedcosts.count(), 0)
        # The target holds invoiced work now: it keeps its rate (also with a
        # flat rate) like services invoiced themselves
        self.assertTrue(target.is_invoiced)
        self.assertEqual(list(Service.objects.invoiced()), [service, target])

    def test_delete_service_of_service_group(self):
        """Services of service groups can be deleted, they haven't been sent"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project, status=Offer.SERVICE_GROUP
        )
        service = factories.ServiceFactory.create(project=project, offer=offer)
        other = factories.ServiceFactory.create(project=project, offer=offer)
        self.client.force_login(project.owned_by)

        response = self.client.post(service.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(Service.objects.filter(pk=service.pk).exists())

        response = self.client.delete(f"/api/services/{other.pk}/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(Service.objects.filter(pk=other.pk).exists())

    def test_delete_service_with_logged_hours(self):
        """Services with logged hours can't be deleted, the web and the API
        say why in the same words"""
        hours = factories.LoggedHoursFactory.create()
        service = hours.service
        self.client.force_login(service.project.owned_by)
        message = (
            "Hours or costs have been logged on this service, it cannot be deleted."
        )

        response = self.client.post(service.urls["delete"])
        self.assertEqual(messages(response), [message])
        response = self.client.delete(f"/api/services/{service.pk}/")
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [error["msg"] for error in response.json()["detail"]], [message]
        )
        self.assertTrue(Service.objects.filter(pk=service.pk).exists())

    def test_merge_services(self):
        """Merging moves the logbook (invoiced entries too), the invoice
        lines, timestamps and pins to the service kept and deletes the
        merged one; different rates are a warning"""
        project = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(
            project=project, effort_type="Programming", effort_rate=150
        )
        keep = factories.ServiceFactory.create(
            project=project, effort_type="Programming", effort_rate=180
        )
        hours = factories.LoggedHoursFactory.create(service=service, hours=3)
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([service])
        cost = factories.LoggedCostFactory.create(service=service, cost=50)
        timestamp = Timestamp.objects.create(
            user=project.owned_by, type=Timestamp.START, service=service
        )
        project.owned_by.pinned_services.add(service)
        self.client.force_login(project.owned_by)
        url = service.urls["merge"]
        ajax = MODAL

        response = self.client.post(url, {"modal-into": keep.pk}, headers=ajax)
        self.assertContains(response, "different-rate")

        response = self.client.post(
            url,
            {"modal-into": keep.pk, WarningsForm.ignore_warnings_id: "different-rate"},
            headers=ajax,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(Service.objects.filter(pk=service.pk).exists())
        self.assertEqual(set(keep.loggedhours.all()), {hours})
        self.assertEqual(set(keep.loggedcosts.all()), {cost})
        self.assertEqual(
            list(keep.invoice_services.all()), list(invoice.services.all())
        )
        timestamp.refresh_from_db()
        self.assertEqual(timestamp.service, keep)
        self.assertEqual(list(project.owned_by.pinned_services.all()), [keep])

    def test_merge_into_service_not_allowing_logging(self):
        """Merging into a service which doesn't allow logging warns, the
        merged service's entries and future logging end up there"""
        project = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(project=project)
        keep = factories.ServiceFactory.create(project=project, allow_logging=False)
        factories.LoggedHoursFactory.create(service=service)
        self.client.force_login(project.owned_by)
        url = service.urls["merge"]
        ajax = MODAL

        response = self.client.post(url, {"modal-into": keep.pk}, headers=ajax)
        self.assertContains(response, 'value="logging-not-allowed"')
        self.assertTrue(Service.objects.filter(pk=service.pk).exists())

        response = self.client.post(
            url,
            {
                "modal-into": keep.pk,
                WarningsForm.ignore_warnings_id: "logging-not-allowed",
            },
            headers=ajax,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(keep.loggedhours.count(), 1)

    def test_merge_services_of_sent_offers(self):
        """Services of offers which have been sent aren't merged, those of
        service groups are, and only services of the same project are
        offered"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        service = factories.ServiceFactory.create(project=project, offer=offer)
        keep = factories.ServiceFactory.create(project=project)
        other = factories.ServiceFactory.create()
        self.client.force_login(project.owned_by)
        url = service.urls["merge"]
        ajax = MODAL

        response = self.client.post(url, {"modal-into": keep.pk}, headers=ajax)
        self.assertContains(
            response,
            "Cannot merge a service bound to an offer which has been sent already.",
        )
        self.assertTrue(Service.objects.filter(pk=service.pk).exists())

        response = self.client.post(
            keep.urls["merge"], {"modal-into": other.pk}, headers=ajax
        )
        self.assertContains(response, "Select a valid choice.")

        # Service groups haven't been sent
        offer.status = Offer.SERVICE_GROUP
        offer.save()
        response = self.client.post(url, {"modal-into": keep.pk}, headers=ajax)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(Service.objects.filter(pk=service.pk).exists())

    def test_merge_invoiced_service_into_offered_service(self):
        """Merging invoice lines into a service of an offer which has been sent
        and not invoiced yet warns: the offer would count as invoiced"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        keep = factories.ServiceFactory.create(project=project, offer=offer)
        service = factories.ServiceFactory.create(project=project)
        factories.LoggedHoursFactory.create(service=service, hours=3)
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([service])
        self.client.force_login(project.owned_by)
        url = service.urls["merge"]
        ajax = MODAL

        response = self.client.post(url, {"modal-into": keep.pk}, headers=ajax)
        self.assertContains(response, "merge-invoiced-into-offer")

        # Cancelled invoices don't count
        invoice.status = Invoice.CANCELED
        invoice.payment_notice = "Wrong"
        invoice.save()
        response = self.client.post(url, {"modal-into": keep.pk}, headers=ajax)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_service_with_rate_zero(self):
        """Services with 0/h rate are allowed (since effort_rate is Falsy)"""
        Service(
            project=factories.ProjectFactory.create(),
            title="Any",
            effort_type="Any",
            effort_rate=0,
        ).full_clean()

    def test_service_effort_type_on_project(self):
        """The project page shows the effort type of services"""
        service = factories.ServiceFactory.create(
            effort_type="Projektleitung", effort_rate=180, effort_hours=8
        )
        self.client.force_login(service.project.owned_by)
        response = self.client.get(service.project.get_absolute_url())
        self.assertContains(
            response, '<span class="wb-figure-note">Projektleitung</span>'
        )

    def test_service_logging_disabled(self):
        """The project page says which services don't allow logging anymore
        (e.g. closed while invoicing), not only by leaving out the + button"""
        project = factories.ProjectFactory.create()
        factories.ServiceFactory.create(project=project, title="Open")
        factories.ServiceFactory.create(
            project=project, title="Closed", allow_logging=False
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(project.get_absolute_url())
        self.assertContains(response, "logging disabled", count=1)

    def test_service_actions(self):
        """The services share one menu, rendering it per service made large
        projects slow"""
        project = factories.ProjectFactory.create()
        with_rate = factories.ServiceFactory.create(
            project=project, effort_type="Programming", effort_rate=180
        )
        without_rate = factories.ServiceFactory.create(project=project)
        self.client.force_login(project.owned_by)

        response = self.client.get(project.get_absolute_url())
        self.assertContains(response, 'id="service-actions"', count=1)
        self.assertContains(response, "/projects/service/2147483647/merge/", count=1)
        self.assertNotContains(response, with_rate.urls["merge"])
        self.assertContains(response, f'data-service-actions="{with_rate.pk}"')
        self.assertContains(response, f'data-service-actions="{without_rate.pk}"')
        # Assigning a service type only offered without rate
        self.assertContains(response, "data-without-rate", count=1)

    def test_service_hours_without_rate(self):
        """Optional services don't count towards the budgeted hours without
        an effort rate, like towards all other budgeted totals"""
        project = factories.ProjectFactory.create()
        factories.ServiceFactory.create(project=project, effort_hours=5)
        factories.ServiceFactory.create(
            project=project, effort_hours=3, is_optional=True
        )

        gs = project.grouped_services
        self.assertEqual(gs["total_service_hours_rate_undefined"], 5)

    def test_clearable_date_fields(self):
        """Optional date fields can be cleared with a button"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.get(project.urls["update"])
        self.assertContains(response, 'data-clear="#id_closed_on"')

        absence = project.owned_by.absences.create(
            starts_on=dt.date.today(), days=1, reason="vacation"
        )
        response = self.client.get(absence.urls["update"], headers=MODAL)
        self.assertContains(response, 'data-clear="#id_modal-ends_on"')
        self.assertNotContains(response, 'data-clear="#id_modal-starts_on"')

    def test_autofill(self):
        """Required autofilling attributes for service types are available"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get(
            project.urls["createservice"],
            headers=MODAL,
        )
        self.assertContains(response, 'data-autofill="{}"')

        factories.service_types()

        response = self.client.get(
            project.urls["createservice"],
            headers=MODAL,
        )
        self.assertContains(response, "&quot;effort_type&quot;: &quot;consulting&quot;")
        self.assertContains(response, "&quot;effort_rate&quot;: 250")

    def test_delete(self):
        """Attempting to delete a project with logged costs redirects immediately"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["delete"])
        self.assertEqual(response.status_code, 200)

        factories.LoggedCostFactory.create(
            service=factories.ServiceFactory.create(project=project)
        )

        response = self.client.get(project.urls["delete"])
        self.assertRedirects(response, project.urls["detail"])

    def test_create_validation(self):
        """Creating projects requires consistent and complete data"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.post(
            Project.urls["create"],
            {"title": "Test project", "owned_by": user.pk, "type": Project.INTERNAL},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            dict(response.context_data["form"].errors),
            {"customer": ["This field is required."]},
        )

        org = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )

        response = self.client.post(
            Project.urls["create"],
            {
                "customer": org.pk,
                "contact": person.pk,
                "title": "Test project",
                "owned_by": user.pk,
                "type": Project.INTERNAL,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            dict(response.context_data["form"].errors),
            {
                "contact": [
                    (
                        "The contact Vorname Nachname"
                        " does not belong to The Organization Ltd."
                    )
                ]
            },
        )

    def test_contact_of_another_organization(self):
        """Existing projects whose contact moved to another organization
        (e.g. through merging people) stay editable, changing the customer or
        the contact checks it again"""
        project = factories.ProjectFactory.create()
        project.contact.organization = factories.OrganizationFactory.create()
        project.contact.save()
        self.client.force_login(project.owned_by)
        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "title": "Renamed",
            "owned_by": project.owned_by_id,
            "type": project.type,
        }

        response = self.client.post(project.urls["update"], data)
        self.assertRedirects(response, project.urls["detail"])

        response = self.client.post(
            project.urls["update"],
            {**data, "customer": factories.OrganizationFactory.create().pk},
        )
        self.assertContains(response, "does not belong to")

    def test_old_projects(self):
        """Old projects are open projects with logged hours (not all of them
        archived) but none in the last 60 days, archived or not"""

        def logged(*days, archived=False):
            project = factories.ProjectFactory.create()
            service = factories.ServiceFactory.create(project=project)
            for days_ago in days:
                factories.LoggedHoursFactory.create(
                    service=service,
                    rendered_on=in_days(-days_ago),
                    archived_at=timezone.now() if archived else None,
                )
            return project

        old = logged(61, 90)
        logged(59, 90)  # Recent
        logged()  # Nothing logged
        logged(90, archived=True)  # Archived only
        recent = logged(90)
        factories.LoggedHoursFactory.create(
            service=recent.services.get(),
            rendered_on=in_days(-10),
            archived_at=timezone.now(),
        )
        closed = logged(90)
        closed.closed_on = in_days(-1)
        closed.save()

        self.assertEqual(list(Project.objects.old_projects()), [old])

    def test_lists(self):
        """Filter form smoke test"""
        project = factories.ProjectFactory.create()
        user = factories.UserFactory.create()
        self.client.force_login(user)

        code = check_code(self, Project.urls["list"])
        code("")
        code("q=test")
        code("s=all")
        code("s=closed")
        code("s=no-invoices")
        code("s=accepted-offers")
        code("s=accepted-offers-no-invoices")
        code("s=solely-declined-offers")
        code("s=old-projects")
        code("s=no-projected-gross-margin")
        code("s=empty-logbook")
        code("s=invalid-customer-contact-combination")
        code(f"org={project.customer_id}")
        code("type=internal")
        code("type=maintenance")
        code(f"owned_by={user.id}")
        code("owned_by=-1")  # mine
        code("owned_by=0")  # only inactive

        code("invalid=3", 302)

    def test_invalid_search_form(self):
        """Invalid filter form redirect test"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.get(Project.urls["list"] + "?org=0")
        self.assertRedirects(response, Project.urls["list"] + "?error=1")
        self.assertEqual(messages(response), ["Search form was invalid."])

    def test_autocomplete(self):
        """Test the autocomplete endpoints of contacts and projects"""
        project = factories.ProjectFactory.create(closed_on=dt.date.today())
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get(Organization.urls["autocomplete"])
        self.assertEqual(response.json(), {"results": []})
        response = self.client.get(Organization.urls["autocomplete"] + "?q=")
        self.assertEqual(response.json(), {"results": []})
        response = self.client.get(Organization.urls["autocomplete"] + "?q=Orga")
        self.assertEqual(
            response.json(),
            {
                "results": [
                    {"label": "The Organization Ltd", "value": project.customer_id}
                ]
            },
        )

        self.assertEqual(
            self.client.get(Project.urls["autocomplete"] + "?q=proj").json(),
            {"results": [{"label": str(project), "value": project.id}]},
        )

        self.assertEqual(
            self.client.get(
                Project.urls["autocomplete"] + "?q=proj&only_open=on"
            ).json(),
            {"results": []},
        )

    def test_service_autocomplete_offer(self):
        """Services with the same title on several offers can be told apart"""
        service = factories.ServiceFactory.create(title="Testing")
        offer = factories.OfferFactory.create(project=service.project, title="Manual")
        offered = factories.ServiceFactory.create(
            project=service.project, offer=offer, title="Testing"
        )
        self.client.force_login(service.project.owned_by)

        self.assertEqual(
            self.client.get(Service.urls["autocomplete"] + "?q=Testing").json(),
            {
                "results": [
                    {
                        "label": f"Testing ({service.project})",
                        "value": service.id,
                        "title": "Testing",
                        "details": str(service.project),
                    },
                    {
                        "label": f"Testing ({service.project}, Manual)",
                        "value": offered.id,
                        "title": "Testing",
                        "details": f"{service.project}, Manual",
                    },
                ]
            },
        )

    def test_changed_since_loaded(self):
        """Saving a form which has been opened before the project has been
        closed (e.g. by a final invoice) warns instead of reopening it"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["update"])
        data = loaded_form_data(response)
        Project.objects.filter(pk=project.pk).update(closed_on=dt.date.today())

        response = self.client.post(project.urls["update"], data)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["form"].warnings), ["changed-since-loaded"]
        )
        self.assertContains(response, "closed on")
        project.refresh_from_db()
        self.assertEqual(project.closed_on, dt.date.today())

        # The form shows the current state now, saving after having seen the
        # warning works
        data["loaded_state"] = response.context["form"]["loaded_state"].value()
        response = self.client.post(project.urls["update"], data)
        self.assertRedirects(response, project.urls["detail"])
        project.refresh_from_db()
        self.assertIsNone(project.closed_on)

        # Unchanged since loading
        response = self.client.get(project.urls["update"])
        response = self.client.post(
            project.urls["update"], loaded_form_data(response, title="Changed")
        )
        self.assertRedirects(response, project.urls["detail"])

        # The API changes only the fields it's given
        project.closed_on = dt.date.today()
        project.save()
        response = self.client.patch(
            f"/api/projects/{project.pk}/",
            {"title": "From the API"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        project.refresh_from_db()
        self.assertEqual(project.title, "From the API")
        self.assertEqual(project.closed_on, dt.date.today())

    def test_customer_update(self):
        """Updating customers of projects reassigns invoices (after asking)"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        invoice = factories.InvoiceFactory.create(
            project=project, customer=project.customer, contact=project.contact
        )
        new_org = factories.OrganizationFactory.create()
        new_person = factories.PersonFactory.create(organization=new_org)

        response = self.client.post(
            project.urls["update"],
            {
                "customer": new_org.id,
                "contact": new_person.pk,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
            },
        )
        self.assertContains(
            response,
            "This project already has invoices. The invoices&#x27;"
            " customer record will be changed too.",
        )
        response = self.client.post(
            project.urls["update"],
            {
                "customer": new_org.id,
                "contact": new_person.pk,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                WarningsForm.ignore_warnings_id: "customer-update-but-already-invoices",
            },
        )
        self.assertRedirects(response, project.urls["detail"])

        project.refresh_from_db()
        invoice.refresh_from_db()
        self.assertEqual(project.customer, new_org)
        self.assertEqual(invoice.customer, new_org)

    def test_customer_update_with_deals(self):
        """Changing the customer of a project with deals warns, its deals
        keep their customer"""
        project = factories.ProjectFactory.create()
        deal = factories.DealFactory.create(
            project=project, customer=project.customer, title="Relaunch"
        )
        self.client.force_login(project.owned_by)
        new_org = factories.OrganizationFactory.create()
        data = {
            "customer": new_org.id,
            "contact": factories.PersonFactory.create(organization=new_org).pk,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "type": project.type,
        }
        response = self.client.post(project.urls["update"], data)
        self.assertContains(response, 'value="customer-update-but-deals"')
        self.assertContains(response, "Relaunch")
        response = self.client.post(
            project.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "customer-update-but-deals"},
        )
        self.assertRedirects(response, project.urls["detail"])
        deal.refresh_from_db()
        self.assertNotEqual(deal.customer, new_org)

    def test_customer_and_title_update_search(self):
        """Invoices and offers are found by the new customer and title of
        their project"""
        project = factories.ProjectFactory.create(
            customer=factories.OrganizationFactory.create(name="Alphaorg"),
            title="Altprojekt",
        )
        self.client.force_login(project.owned_by)
        invoice = factories.InvoiceFactory.create(
            project=project, customer=project.customer, contact=project.contact
        )
        offer = factories.OfferFactory.create(project=project)
        new_org = factories.OrganizationFactory.create(name="Betaorg")

        response = self.client.post(
            project.urls["update"],
            {
                "customer": new_org.id,
                "contact": factories.PersonFactory.create(organization=new_org).pk,
                "title": "Neuprojekt",
                "owned_by": project.owned_by_id,
                "type": project.type,
                WarningsForm.ignore_warnings_id: "customer-update-but-already-invoices",
            },
        )
        self.assertRedirects(response, project.urls["detail"])

        for term, invoices, offers in [
            ("Betaorg", [invoice], [offer]),
            ("Alphaorg", [], []),
            ("Neuprojekt", [invoice], [offer]),
            ("Altprojekt", [], []),
        ]:
            with self.subTest(term=term):
                self.assertEqual(list(Invoice.objects.search(term)), invoices)
                self.assertEqual(list(Offer.objects.search(term)), offers)

    def test_refresh_fts_migrations(self):
        """The search texts of invoices and offers are recomputed like
        ``fts_text()``"""
        project = factories.ProjectFactory.create()
        project._code_suffix = "a"
        project.save()
        invoices = [
            factories.InvoiceFactory.create(project=project),
            factories.InvoiceFactory.create(contact=None),
        ]
        offer = factories.OfferFactory.create(project=project, _code_suffix="b")
        expected = {
            Invoice: {
                invoice.pk: Invoice.objects.get(pk=invoice.pk)._fts
                for invoice in invoices
            },
            Offer: {offer.pk: Offer.objects.get(pk=offer.pk)._fts},
        }
        for model, migration in [
            (Invoice, "workbench.invoices.migrations.0044_refresh_fts"),
            (Offer, "workbench.offers.migrations.0027_fts_project_title"),
        ]:
            with self.subTest(model=model):
                model.objects.update(_fts="stale")
                importlib.import_module(migration).forwards(apps, None)
                self.assertEqual(
                    dict(model.objects.values_list("pk", "_fts")), expected[model]
                )

    def test_copy_settings(self):
        """Copies of projects keep their settings"""
        project = factories.ProjectFactory.create(
            campaign=factories.CampaignFactory.create(),
            cost_center=factories.CostCenterFactory.create(),
            budget_alert_at=5000,
            suppress_planning_update_mails=True,
        )
        self.client.force_login(project.owned_by)
        form = self.client.get(f"{project.urls['create']}?copy={project.pk}").context[
            "form"
        ]
        self.assertEqual(form["campaign"].value(), project.campaign_id)
        self.assertEqual(form["cost_center"].value(), project.cost_center_id)
        self.assertEqual(form["budget_alert_at"].value(), 5000)
        self.assertTrue(form["suppress_planning_update_mails"].value())

    def test_service_third_party_costs_higher_than_cost(self):
        """Services with third party costs higher than their cost warn, in the
        web interface and the API"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        data = {"title": "Printing", "cost": "100", "third_party_costs": "1000"}

        response = self.client.post(project.urls["createservice"], data, headers=MODAL)
        self.assertContains(response, "third-party-costs-higher")
        url = "/api/services/"
        data["project"] = project.pk
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["code"], "third-party-costs-higher"
        )
        response = self.client.post(
            f"{url}?ignore_warnings=third-party-costs-higher",
            data,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_copy(self):
        """Copying projects works"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["create"] + "?copy=" + str(project.pk))
        self.assertContains(response, f'value="{project.title}"')
        self.assertNotContains(response, "closed_on")
        # print(response, response.content.decode("utf-8"))

        response = self.client.get(project.urls["create"] + "?copy=blub")
        self.assertEqual(response.status_code, 200)  # No crash

    def test_move(self):
        """Moving services to other projects works and also handles flat rates"""
        project = factories.ProjectFactory.create()
        closed = factories.ProjectFactory.create(closed_on=dt.date.today())
        flat_rate = factories.ProjectFactory.create(flat_rate=100)
        service = factories.ServiceFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            service.urls["move"],
            {"modal-project": closed.pk},
            headers=MODAL,
        )
        self.assertContains(response, "This project is already closed.")

        response = self.client.post(
            service.urls["move"],
            {"modal-project": flat_rate.pk},
            headers=MODAL,
        )
        self.assertContains(response, 'value="new-project-has-flat-rate"')

        response = self.client.post(
            service.urls["move"],
            {"modal-project": project.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        service.refresh_from_db()
        self.assertEqual(service.project, project)
        self.assertEqual(service.effort_rate, None)

        response = self.client.post(
            service.urls["move"],
            {
                "modal-project": flat_rate.pk,
                WarningsForm.ignore_warnings_id: "new-project-has-flat-rate",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        service.refresh_from_db()
        self.assertEqual(service.effort_rate, 100)

    def test_move_between_flat_rates(self):
        """Moving a service warns whenever the flat rate of the new project
        changes its rate"""
        service = factories.ServiceFactory.create(
            project=factories.ProjectFactory.create(flat_rate=100),
            effort_type="flat rate",
            effort_rate=100,
        )
        same = factories.ProjectFactory.create(flat_rate=100)
        other = factories.ProjectFactory.create(flat_rate=150)
        self.client.force_login(service.project.owned_by)

        response = self.client.post(
            service.urls["move"],
            {"modal-project": other.pk},
            headers=MODAL,
        )
        self.assertContains(response, 'value="new-project-has-flat-rate"')

        response = self.client.post(
            service.urls["move"],
            {"modal-project": same.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        # In the language of offers and invoices, not of who moved it
        service.refresh_from_db()
        self.assertEqual(service.effort_type, "Pauschalsatz")

    def test_move_service_bound_to_offer(self):
        """Moving a service bound to an offer should fail"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        service = factories.ServiceFactory.create(project=project, offer=offer)

        other = factories.ProjectFactory.create()

        self.client.force_login(project.owned_by)
        response = self.client.get(service.urls["move"], headers=MODAL)
        self.assertContains(
            response, "Cannot move a service which is already bound to an offer."
        )

        response = self.client.post(
            service.urls["move"],
            {"modal-project": other.pk},
            headers=MODAL,
        )
        self.assertContains(
            response, "The offer must belong to the same project as the service."
        )

    def test_move_service_to_its_own_project(self):
        """Moving a service to its own project changes nothing: refused,
        else the flat rate would change the rate of an accepted offer"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project, status=factories.Offer.ACCEPTED
        )
        service = factories.ServiceFactory.create(
            project=project, offer=offer, effort_rate=150, effort_hours=10
        )
        project.flat_rate = 100
        project.save()

        self.client.force_login(project.owned_by)
        response = self.client.post(
            service.urls["move"],
            {
                "modal-project": project.pk,
                WarningsForm.ignore_warnings_id: "new-project-has-flat-rate",
            },
            headers=MODAL,
        )
        self.assertContains(response, "The service is already in this project.")
        service.refresh_from_db()
        self.assertEqual(service.effort_rate, 150)

    def test_move_service_with_invoiced_entries(self):
        """Services whose logged hours or costs have been invoiced stay with
        the project of the invoice"""
        service = factories.ServiceFactory.create()
        other = factories.ProjectFactory.create()
        hours = factories.LoggedHoursFactory.create(service=service)
        self.client.force_login(service.project.owned_by)

        LoggedHours.objects.filter(pk=hours.pk).update(archived_at=timezone.now())
        response = self.client.post(
            service.urls["move"],
            {"modal-project": other.pk},
            headers=MODAL,
        )
        self.assertContains(
            response,
            "Logged hours or costs of this service have been invoiced already,"
            " it cannot be moved to another project.",
        )
        service.refresh_from_db()
        self.assertNotEqual(service.project, other)

    def test_move_service_out_of_closed_project(self):
        """Logged hours and costs of closed projects stay there, like when
        moving logbook entries; services without any may move"""
        service = factories.ServiceFactory.create(
            project=factories.ProjectFactory.create(closed_on=dt.date.today())
        )
        other = factories.ProjectFactory.create()
        self.client.force_login(service.project.owned_by)

        factories.LoggedHoursFactory.create(service=service)
        response = self.client.post(
            service.urls["move"],
            {"modal-project": other.pk},
            headers=MODAL,
        )
        self.assertContains(response, "Cannot move logbook entries of closed projects.")
        service.refresh_from_db()
        self.assertNotEqual(service.project, other)

        service.loggedhours.all().delete()
        response = self.client.post(
            service.urls["move"],
            {"modal-project": other.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        service.refresh_from_db()
        self.assertEqual(service.project, other)

    def test_invoiced_service(self):
        """Services which have been invoiced (e.g. from the offer, without
        logged hours) are neither deleted nor moved to another project"""
        service = factories.ServiceFactory.create()
        project = service.project
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_offer([service])
        other = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(service.urls["delete"])
        self.assertRedirects(response, service.get_absolute_url())
        self.assertEqual(
            messages(response),
            ["This service has been invoiced already, it cannot be deleted."],
        )

        response = self.client.post(
            service.urls["move"],
            {"modal-project": other.pk},
            headers=MODAL,
        )
        self.assertContains(
            response,
            "This service has been invoiced already,"
            " it cannot be moved to another project.",
        )
        service.refresh_from_db()
        self.assertEqual(service.project, project)

    def test_invoiced_service_keeps_its_rate(self):
        """Services invoiced from the logbook keep their rate, the logbook of
        invoiced work would be valued differently afterwards"""
        service = factories.ServiceFactory.create(
            effort_type="Programming", effort_rate=100
        )
        project = service.project
        factories.LoggedHoursFactory.create(service=service, hours=10)
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([service])
        self.client.force_login(project.owned_by)

        response = self.client.post(
            service.urls["update"],
            {
                "title": service.title,
                "effort_type": "Programming",
                "effort_rate": 200,
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertContains(response, "This service has been invoiced already")
        service.refresh_from_db()
        self.assertEqual(service.effort_rate, 100)

        # Flat rates leave them alone too
        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "flat_rate": 250,
                WarningsForm.ignore_warnings_id: "flat-rate-but-already-services",
            },
        )
        self.assertRedirects(response, project.urls["detail"])
        service.refresh_from_db()
        self.assertEqual(service.effort_rate, 100)

    def test_external_reference_of_service_bound_to_offer(self):
        """The external reference of services stays editable when their offer
        has been sent or accepted, the other fields don't"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        service = factories.ServiceFactory.create(
            project=project, offer=offer, title="Design"
        )
        Offer.objects.filter(pk=offer.pk).update(
            status=Offer.ACCEPTED, closed_on=dt.date.today()
        )

        self.client.force_login(project.owned_by)
        response = self.client.post(
            service.urls["update"],
            {
                "title": "Something else",
                "external_reference": "https://example.com/issues/1",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        service.refresh_from_db()
        self.assertEqual(service.external_reference, "https://example.com/issues/1")
        self.assertEqual(service.title, "Design")

    def test_add_services_to_offers(self):
        """The project page adds services directly, also to offers which may
        receive services (prefilled)"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        sent = factories.OfferFactory.create(
            project=project,
            status=Offer.OFFERED,
            offered_on=in_days(0),
            valid_until=in_days(30),
        )
        self.client.force_login(project.owned_by)
        response = self.client.get(project.urls["detail"])
        self.assertContains(
            response, f'{project.urls["createservice"]}?offer={offer.pk}"'
        )
        self.assertNotContains(
            response, f'{project.urls["createservice"]}?offer={sent.pk}"'
        )

        headers = MODAL
        response = self.client.get(
            f"{project.urls['createservice']}?offer={offer.pk}", headers=headers
        )
        self.assertEqual(response.context["form"]["offer"].value(), offer.pk)
        # Offers which don't receive services anymore aren't prefilled
        response = self.client.get(
            f"{project.urls['createservice']}?offer={sent.pk}", headers=headers
        )
        self.assertIsNone(response.context["form"]["offer"].value())

    def test_select(self):
        """Test the project select modal"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["select"], headers=MODAL)
        self.assertContains(
            response,
            'data-autocomplete-url="{}?only_open=on"'.format(
                Project.urls["autocomplete"]
            ),
        )

        response = self.client.post(
            project.urls["select"],
            {"modal-project": project.pk},
            headers=MODAL,
        )
        self.assertEqual(
            response.headers.get("HX-Redirect"), project.get_absolute_url()
        )

    def test_services_api(self):
        """The services API returns JSON with the expected format"""
        service = factories.ServiceFactory.create()
        offer = factories.OfferFactory.create(project=service.project)
        factories.ServiceFactory.create(project=service.project, offer=offer)

        self.client.force_login(service.project.owned_by)

        response = self.client.get(service.project.urls["services"])
        self.assertEqual(response["content-type"], "application/json")

        services = response.json()["services"]
        self.assertEqual(len(services), 2)
        self.assertIn(offer.code, services[0]["label"])
        self.assertEqual(services[1]["label"], "Not offered yet")

    def test_long_service_descriptions_in_choices(self):
        """Long descriptions aren't truncated, the combobox wraps them"""
        service = factories.ServiceFactory.create(
            title="Projektleitung", description="Lorem ipsum " * 100
        )
        self.client.force_login(service.project.owned_by)

        response = self.client.get(service.project.urls["services"])
        label = response.json()["services"][0]["options"][0]["label"]
        self.assertEqual(label, str(service))

        response = self.client.get(
            service.project.urls["createhours"],
            headers=MODAL,
        )
        self.assertContains(response, "data-combobox")
        self.assertContains(response, str(service).strip())

    def test_projects_api(self):
        """The projects API returns JSON"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get(Project.urls["projects"])
        self.assertEqual(response["content-type"], "application/json")

    def test_assign_service_types(self):
        """The assign services type endpoint works and redirects"""
        service = factories.ServiceFactory.create()
        self.client.force_login(service.project.owned_by)

        service_types = factories.service_types()
        response = self.client.post(
            service.urls["assign_service_type"],
            {"service_type": service_types.consulting.pk},
        )
        self.assertRedirects(response, service.get_absolute_url())

        service.refresh_from_db()
        self.assertEqual(service.effort_type, "consulting")
        self.assertEqual(service.effort_rate, 250)

    def test_assign_service_type_needs_post(self):
        """Links (and prefetching browsers) don't change the rate"""
        service = factories.ServiceFactory.create(effort_type="", effort_rate=None)
        self.client.force_login(service.project.owned_by)
        consulting = factories.service_types().consulting

        response = self.client.get(
            service.urls["assign_service_type"] + f"?service_type={consulting.pk}"
        )
        self.assertEqual(response.status_code, 405)
        service.refresh_from_db()
        self.assertIsNone(service.effort_rate)

    def test_assign_service_type_rules(self):
        """Assigning a service type follows the service form's rules: invoiced
        services, services of sent offers and of flat rate projects keep
        their rate; bad IDs are a 404"""
        consulting = factories.service_types().consulting
        invoiced = factories.ServiceFactory.create(effort_type="", effort_rate=None)
        invoice = factories.InvoiceFactory.create(
            project=invoiced.project,
            type=Invoice.SERVICES,
            status=Invoice.SENT,
            invoiced_on=in_days(0),
            due_on=in_days(15),
        )
        invoice.services.create(project_service=invoiced, title="Line")
        offered = factories.ServiceFactory.create(
            effort_type="",
            effort_rate=None,
            offer=factories.OfferFactory.create(status=Offer.ACCEPTED),
        )
        flat = factories.ServiceFactory.create(
            project=factories.ProjectFactory.create(flat_rate=100)
        )
        self.client.force_login(invoiced.project.owned_by)
        for service in [invoiced, offered, flat]:
            with self.subTest(service=service):
                rate = service.effort_rate
                self.client.post(
                    service.urls["assign_service_type"],
                    {"service_type": consulting.pk},
                )
                service.refresh_from_db()
                self.assertEqual(service.effort_rate, rate)

        for data in [
            {},
            {"service_type": ""},
            {"service_type": "abc"},
            {"service_type": "999999"},
        ]:
            with self.subTest(data=data):
                response = self.client.post(invoiced.urls["assign_service_type"], data)
                self.assertEqual(response.status_code, 404)

    def test_assign_service_type_discount(self):
        """Assigning a cheaper service type can't make the offer's discount
        larger than its subtotal"""
        types = factories.service_types()
        offer = factories.OfferFactory.create()
        service = factories.ServiceFactory.create(
            project=offer.project,
            offer=offer,
            effort_type="consulting",
            effort_rate=250,
            effort_hours=10,
        )
        offer.refresh_from_db()
        offer.discount = Decimal(2000)
        offer.save()
        self.client.force_login(offer.project.owned_by)

        self.client.post(
            service.urls["assign_service_type"],
            {"service_type": types.administration.pk},
        )
        service.refresh_from_db()
        self.assertEqual(service.effort_rate, 250)

    def test_create_services_with_flat_rates(self):
        """Projects with flat rates do not allow changing effort rates on services"""
        project = factories.ProjectFactory.create(flat_rate=250)
        self.client.force_login(project.owned_by)

        response = self.client.get(
            project.urls["createservice"],
            headers={**MODAL, "accept-language": "en"},
        )
        # print(response.content.decode("utf-8"))

        self.assertContains(
            response,
            '<input type="number" name="effort_rate" value="250.00" step="0.01" class="form-control" disabled id="id_effort_rate">',
            html=True,
        )
        self.assertContains(
            response,
            '<input type="text" name="effort_type" value="Pauschalsatz" maxlength="50" class="form-control" disabled id="id_effort_type">',
            html=True,
        )
        self.assertNotContains(response, 'id="id_service_type"')
        # The autofill script expects the service type select
        self.assertNotContains(response, "data-autofill")

    def test_add_flat_rate_to_existing_project(self):
        """Adding a flat rate to a project with services warns about
        overridding their effort rate"""
        service = factories.ServiceFactory.create(
            effort_type="Hello",
            effort_rate=200,
            effort_hours=1,
        )
        self.assertEqual(service.service_cost, 200)

        project = service.project
        # Services of service groups can still be changed, those of offers
        # which have been sent can't
        grouped, sent = [
            factories.ServiceFactory.create(
                project=project,
                offer=factories.OfferFactory.create(
                    project=project,
                    status=status,
                    offered_on=in_days(0),
                    valid_until=in_days(30),
                ),
                effort_type="Hello",
                effort_rate=200,
                effort_hours=1,
            )
            for status in [Offer.SERVICE_GROUP, Offer.OFFERED]
        ]
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "flat_rate": 250,
            },
        )
        self.assertContains(response, 'value="flat-rate-but-already-services"')

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "flat_rate": 250,
                WarningsForm.ignore_warnings_id: "flat-rate-but-already-services",
            },
        )
        self.assertRedirects(response, project.urls["detail"])

        service.refresh_from_db()
        self.assertEqual(service.effort_rate, 250)
        self.assertEqual(service.effort_type, "Pauschalsatz")
        self.assertEqual(service.service_cost, 250)
        grouped.refresh_from_db()
        self.assertEqual(grouped.effort_rate, 250)
        # The offer's total follows
        self.assertEqual(grouped.offer.subtotal, 250)
        sent.refresh_from_db()
        self.assertEqual(sent.effort_rate, 200)

    def test_project_closing_reopening(self):
        """Closing a project in the future isn't allowed"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": in_days(10).isoformat(),
            },
        )
        self.assertContains(
            response, "Leave this empty if you do not want to close the project yet."
        )

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": dt.date(2019, 12, 31).isoformat(),
            },
        )
        self.assertRedirects(response, project.urls["detail"])

        project.refresh_from_db()
        self.assertEqual(
            project.status_badge,
            '<span class="badge wb-project-type wb-project-type--order'
            ' wb-project-type--closed">Order, closed on 31.12.2019</span>',
        )

    def test_status_badge(self):
        """The badge shows the type, internal outreach projects get their own"""
        outreach = InternalType.objects.create(
            name="Outreach", percentage=10, is_outreach=True
        )
        other = InternalType.objects.create(name="Other", percentage=10)
        cases = [
            ({"type": Project.ORDER}, "order", "Order"),
            ({"type": Project.MAINTENANCE}, "maintenance", "Maintenance"),
            (
                {"type": Project.INTERNAL, "internal_type": other},
                "internal",
                "Internal",
            ),
            (
                {"type": Project.INTERNAL, "internal_type": outreach},
                "outreach",
                "Internal · Outreach",
            ),
        ]
        for kwargs, kind, label in cases:
            with self.subTest(kind=kind):
                project = factories.ProjectFactory.create(**kwargs)
                project = Project.objects.get(pk=project.pk)
                self.assertEqual(
                    project.status_badge,
                    f'<span class="badge wb-project-type wb-project-type--{kind}">'
                    f"{label}</span>",
                )

        # The internal type isn't loaded for the badge
        projects = list(Project.objects.all())
        with self.assertNumQueries(0):
            for project in projects:
                str(project.status_badge)

        # Changing internal types takes effect right away
        other.is_outreach = True
        other.save()
        project = Project.objects.get(internal_type=other)
        self.assertIn("wb-project-type--outreach", project.status_badge)

    def test_closing_discards_offers_in_preparation(self):
        """Offers in preparation of closed projects are discarded, they can't
        lead anywhere anymore, or declined if they have been sent before;
        sent offers nobody answered are declined after a warning, like the
        closing task does"""
        project = factories.ProjectFactory.create()
        preparing = factories.OfferFactory.create(project=project)
        revised = factories.OfferFactory.create(
            project=project,
            offered_on=in_days(-30),
            valid_until=None,
            title="Revised",
            postal_address="A\nStreet\nCity",
        )
        offered = factories.OfferFactory.create(
            project=project,
            status=Offer.OFFERED,
            offered_on=in_days(-10),
            valid_until=in_days(20),
        )
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": in_days(-1).isoformat(),
            },
        )
        self.assertContains(response, 'value="offers-declined"')
        self.assertContains(response, offered.code)
        self.assertNotContains(response, f"{preparing.code} ")

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": in_days(-1).isoformat(),
                WarningsForm.ignore_warnings_id: "offers-declined",
            },
        )
        self.assertRedirects(response, project.urls["detail"])
        self.assertIn(
            f"Offers in preparation have been discarded: {preparing}.",
            messages(response),
        )

        preparing.refresh_from_db()
        offered.refresh_from_db()
        self.assertEqual(preparing.status, Offer.DISCARDED)
        self.assertEqual(preparing.closed_on, in_days(-1))
        self.assertEqual(
            preparing.pretty_status,
            f"Discarded on {local_date_format(in_days(-1))}",
        )
        self.assertEqual(offered.status, Offer.DECLINED)
        self.assertEqual(offered.closed_on, in_days(-1))
        self.assertIn(
            f"Sent offers nobody answered have been declined: {offered}.",
            messages(response),
        )
        # Discarded offers don't count, like declined ones
        self.assertTrue(preparing.is_declined)

        revised.refresh_from_db()
        self.assertEqual(revised.status, Offer.DECLINED)
        self.assertEqual(revised.valid_until, in_days(-1))
        revised.full_clean()
        self.assertIn(
            f"Offers in preparation which have been sent before have been declined: {revised}.",
            messages(response),
        )

    def test_closing_declines_deals_of_the_project(self):
        """Closing by hand declines the project's open deals, like closing old
        projects; it warns first"""
        project = factories.ProjectFactory.create()
        other = factories.DealFactory.create(title="Other")
        own = factories.DealFactory.create(title="Own", project=project)
        Deal.objects.update(created_at=timezone.now() - dt.timedelta(days=30))
        self.client.force_login(project.owned_by)
        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "type": project.type,
            "closed_on": in_days(-1).isoformat(),
        }

        response = self.client.post(project.urls["update"], data)
        self.assertContains(response, 'value="deals-declined"')
        self.assertContains(response, own.code)
        self.assertNotContains(response, other.code)

        response = self.client.post(
            project.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "deals-declined"},
        )
        self.assertRedirects(response, project.urls["detail"])
        own.refresh_from_db()
        self.assertEqual(own.status, Deal.DECLINED)
        self.assertEqual(own.closed_on, in_days(-1))
        self.assertEqual(own.closing_type.key, ClosingType.PROJECT_CLOSED)
        other.refresh_from_db()
        self.assertEqual(other.status, Deal.OPEN)

    def test_closing_before_offers_were_sent(self):
        """Closing a project before its offers it settles were sent or the
        deals it declines were created warns, like closing deals"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, offered_on=in_days(-10))
        deal = factories.DealFactory.create(project=project)
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": in_days(-60).isoformat(),
                WarningsForm.ignore_warnings_id: "deals-declined",
            },
        )
        self.assertIn("closed-before-offered", response.context["form"].warnings)
        self.assertContains(response, offer.code)
        self.assertContains(response, deal.code)

    def test_closing_before_logged_or_invoiced(self):
        """Closing a project before hours, costs or invoices are dated warns:
        it leaves the accruals and budget statistics from that date on"""
        project = factories.ProjectFactory.create()
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_on=in_days(-10),
        )
        self.client.force_login(project.owned_by)
        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "type": project.type,
            "closed_on": in_days(-60).isoformat(),
        }
        response = self.client.post(project.urls["update"], data)
        self.assertIn("activity-after-closing", response.context["form"].warnings)
        self.assertContains(response, local_date_format(in_days(-10)))

        response = self.client.post(
            project.urls["update"], data | {"closed_on": in_days(-5).isoformat()}
        )
        self.assertRedirects(response, project.urls["detail"])

        # Correcting the closing date to an earlier one warns too, a later
        # one doesn't
        response = self.client.post(project.urls["update"], data)
        self.assertIn("activity-after-closing", response.context["form"].warnings)
        response = self.client.post(
            project.urls["update"], data | {"closed_on": in_days(-1).isoformat()}
        )
        self.assertRedirects(response, project.urls["detail"])

    def test_reopening_points_to_declined_deals(self):
        """Reopening a project says which deals closing it declined, they
        stay declined"""
        project = factories.ProjectFactory.create()
        deal, own = factories.DealFactory.create_batch(
            2, project=project, created_at=timezone.now() - dt.timedelta(days=30)
        )
        self.client.force_login(project.owned_by)
        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "type": project.type,
            "closed_on": in_days(-1).isoformat(),
        }
        self.client.post(
            project.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "deals-declined"},
        )
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.DECLINED)
        # Correcting the closing date settles nothing again
        self.client.post(
            project.urls["update"], data | {"closed_on": in_days(-2).isoformat()}
        )

        response = self.client.post(
            project.urls["update"], data | {"closed_on": ""}, follow=True
        )
        self.assertIn(
            "Closing the project has declined deals, they stay declined (reopen"
            f" them if they're pursued again): {deal}, {own}.",
            messages(response),
        )
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.DECLINED)

        # The API lists them, its messages are dropped
        url = f"/api/projects/{project.pk}/?ignore_warnings=deals-declined"
        response = self.client.patch(
            url, {"closed_on": in_days(-1).isoformat()}, content_type="application/json"
        )
        self.assertEqual(response.json()["deals_staying_declined"], [])
        response = self.client.patch(
            url, {"closed_on": None}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            [d["code"] for d in response.json()["deals_staying_declined"]],
            [deal.code, own.code],
        )

    def test_changing_closing_date_settles_nothing(self):
        """Correcting the closing date of a closed project isn't closing it
        again: deals of it since stay open"""
        project = factories.ProjectFactory.create(closed_on=in_days(-30))
        deal = factories.DealFactory.create(project=project)
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": in_days(-20).isoformat(),
            },
        )
        self.assertRedirects(response, project.urls["detail"])
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.OPEN)

    def test_closing_restores_accepted_offers(self):
        """Closing a project accepts offers again which have been accepted
        before and put back into preparation for editing"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project,
            status=Offer.ACCEPTED,
            offered_on=in_days(-20),
            closed_on=in_days(-10),
        )
        offer.status = Offer.IN_PREPARATION
        offer.closed_on = None
        offer.save()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": in_days(-1).isoformat(),
            },
        )
        self.assertRedirects(response, project.urls["detail"])
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.ACCEPTED)
        self.assertEqual(offer.closed_on, in_days(-10))
        self.assertIn(
            "Offers in preparation which have been accepted before have been"
            f" accepted again: {offer}.",
            messages(response),
        )

    def test_closing_restores_accepted_offers_without_dates(self):
        """Offers accepted again by closing get the dates accepted offers
        need, also when they were cleared in preparation"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project,
            status=Offer.ACCEPTED,
            offered_on=in_days(-20),
            valid_until=in_days(40),
            closed_on=in_days(-10),
            title="Offer",
            postal_address="Beispiel AG\nMusterweg 1",
        )
        offer.status = Offer.IN_PREPARATION
        offer.offered_on = offer.valid_until = offer.closed_on = None
        offer.save()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.type,
                "closed_on": in_days(-1).isoformat(),
            },
        )
        self.assertRedirects(response, project.urls["detail"])
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.ACCEPTED)
        self.assertEqual(offer.closed_on, in_days(-10))
        offer.full_clean()

    def test_closing_with_future_planned_work(self):
        """Closing a project asks whether its planned work after the current
        week should be deleted, whatever its offer"""
        project = factories.ProjectFactory.create()
        preparing = factories.OfferFactory.create(project=project)
        accepted = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        this_week = monday()
        future = factories.PlannedWorkFactory.create(
            project=project, offer=preparing, weeks=[this_week + dt.timedelta(days=7)]
        )
        spanning = factories.PlannedWorkFactory.create(
            project=project,
            offer=accepted,
            weeks=[this_week + dt.timedelta(days=days) for days in [-7, 0, 7, 14]],
            planned_hours=40,
        )
        past = factories.PlannedWorkFactory.create(
            project=project, weeks=[this_week - dt.timedelta(days=7)]
        )
        self.client.force_login(project.owned_by)
        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "type": project.type,
            "closed_on": in_days(-1).isoformat(),
        }

        response = self.client.post(project.urls["update"], data)
        self.assertContains(
            response,
            "Please decide whether the linked planning entries should be deleted.",
        )
        project.refresh_from_db()
        self.assertIsNone(project.closed_on)

        # Editing the project without closing it doesn't ask
        response = self.client.post(
            project.urls["update"], {**data, "closed_on": "", "title": "Changed"}
        )
        self.assertRedirects(response, project.urls["detail"])

        response = self.client.post(
            project.urls["update"], {**data, "delete_planned_work": "1"}
        )
        self.assertRedirects(response, project.urls["detail"])
        preparing.refresh_from_db()
        self.assertEqual(preparing.status, Offer.DISCARDED)
        self.assertFalse(PlannedWork.objects.filter(pk=future.pk).exists())
        spanning.refresh_from_db()
        self.assertEqual(spanning.weeks, [this_week - dt.timedelta(days=7), this_week])
        self.assertEqual(spanning.planned_hours, 20)
        past.refresh_from_db()
        self.assertEqual(past.weeks, [this_week - dt.timedelta(days=7)])

    def test_closing_with_future_external_work(self):
        """Closing a project asks about its external work after the current
        week too, and shortens or deletes it like planned work"""
        project = factories.ProjectFactory.create()
        this_week = monday()

        def external_work(weeks):
            return ExternalWork.objects.create(
                project=project,
                provided_by=project.customer,
                title="Hosting",
                weeks=weeks,
                created_by=project.owned_by,
            )

        future = external_work([this_week + dt.timedelta(days=7)])
        spanning = external_work([this_week, this_week + dt.timedelta(days=7)])
        self.client.force_login(project.owned_by)
        data = {
            "customer": project.customer_id,
            "contact": project.contact_id,
            "title": project.title,
            "owned_by": project.owned_by_id,
            "type": project.type,
            "closed_on": in_days(-1).isoformat(),
        }
        response = self.client.post(project.urls["update"], data)
        self.assertContains(
            response,
            "Please decide whether the linked planning entries should be deleted.",
        )
        response = self.client.post(
            project.urls["update"], {**data, "delete_planned_work": "1"}
        )
        self.assertRedirects(response, project.urls["detail"])
        self.assertFalse(ExternalWork.objects.filter(pk=future.pk).exists())
        spanning.refresh_from_db()
        self.assertEqual(spanning.weeks, [this_week])

    def test_closing_keeps_some_planned_hours(self):
        """Shortened planned work keeps at least the minimum of hours"""
        this_week = monday()
        work = factories.PlannedWorkFactory.create(
            planned_hours=1,
            weeks=[this_week + dt.timedelta(days=7 * i) for i in range(20)],
        )
        delete_future_planned_work(work.project)
        work.refresh_from_db()
        self.assertEqual(work.weeks, [this_week])
        self.assertEqual(work.planned_hours, Decimal("0.1"))

    def test_initialize_customer_contact(self):
        """Initialize customer and/or contact using query parameters"""
        person = factories.PersonFactory(
            organization=factories.OrganizationFactory.create()
        )

        self.client.force_login(person.primary_contact)

        self.assertEqual(
            self.client.get(Project.urls["create"] + "?customer=0").status_code, 200
        )
        self.assertEqual(
            self.client.get(Project.urls["create"] + "?contact=0").status_code, 200
        )

        response = self.client.get(
            Project.urls["create"] + f"?customer={person.organization_id}"
        )
        self.assertContains(response, f'value="{person.organization}"')
        self.assertNotContains(response, f'value="{person}"')

        response = self.client.get(Project.urls["create"] + f"?contact={person.id}")
        self.assertContains(response, f'value="{person.organization}"')
        self.assertContains(response, f'value="{person}"')

    def test_unspecific_service_title(self):
        """Unspecific titles raise a warning"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["createservice"],
            {
                "title": "Programmierung allgemein",
                "effort_type": "Consulting",
                "effort_rate": "180",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertContains(response, "unspecific-service")

        response = self.client.post(
            project.urls["createhours"],
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-hours": "0.1",
                "modal-description": "Test",
                "modal-service_title": "Programmierung allgemein",
                "modal-service_description": "service description",
            },
            headers=MODAL,
        )
        self.assertContains(response, "unspecific-service")

    def test_service_description_only_url(self):
        """A description containing only a URL raises a warning"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["createservice"],
            {
                "title": "Specific service title",
                "description": "https://example.com/some/reference",
                "effort_type": "Consulting",
                "effort_rate": "180",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertContains(response, "description-only-url")

    def test_offer_project_mismatch(self):
        """Services with offers must not have differing projects"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create()

        msg = [("offer", ["The offer must belong to the same project as the service."])]
        with self.assertRaises(ValidationError) as cm:
            Service(project=project, offer=offer, title="Test").full_clean()
        self.assertEqual(list(cm.exception), msg)

    def test_projects_with_deals_are_not_deleted(self):
        """Deleting a project would silently unlink its deals: relink them
        first"""
        project = factories.ProjectFactory.create()
        deal = factories.DealFactory.create(project=project)
        self.client.force_login(project.owned_by)

        response = self.client.post(project.urls["delete"])
        self.assertRedirects(response, project.urls["detail"])
        self.assertEqual(
            messages(response),
            ["This project has deals, it cannot be deleted."],
        )
        response = self.client.delete(f"/api/projects/{project.pk}/")
        self.assertEqual(response.status_code, 422, response.content)
        deal.refresh_from_db()
        self.assertEqual(deal.project, project)

    @travel(dt.datetime(2026, 12, 31, 23, 30, tzinfo=dt.UTC))
    def test_code_year_is_utc(self):
        """The code's year is the year of created_at in UTC (1 January 00:30
        local time is still 2026), codes are found nevertheless"""
        project = factories.ProjectFactory.create()
        project.refresh_from_db()
        self.assertEqual(project.code, "2026-0001")
        self.client.force_login(project.owned_by)
        response = self.client.get(f"/api/projects/{project.code}/")
        self.assertEqual(response.json()["id"], project.id)

    @override_settings(FEATURES={"INTERNAL_TYPES": F.NEVER})
    def test_projects_of_deals_cannot_become_internal(self):
        """Projects of deals can't become internal, like deals can't be
        linked to internal projects"""
        project = factories.ProjectFactory.create()
        factories.DealFactory.create(
            project=project,
            customer=project.customer,
            status=Deal.ACCEPTED,
            closed_on=dt.date.today(),
        )
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": Project.INTERNAL,
            },
        )
        self.assertContains(response, "Projects of deals can&#x27;t be internal.")
        project.refresh_from_db()
        self.assertEqual(project.type, Project.ORDER)

    @override_settings(FEATURES={"INTERNAL_TYPES": F.ALWAYS})
    def test_internal_type_selecting(self):
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        it = InternalType.objects.create(percentage=10)
        itu = it.internaltypeuser_set.create(user=project.owned_by)
        self.assertEqual(itu.percentage, 10)

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.INTERNAL,
            },
        )
        self.assertContains(response, "Selecting an internal type is required")

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.INTERNAL,
                "internal_type": it.id,
            },
        )
        self.assertRedirects(response, project.urls["detail"])

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.MAINTENANCE,
                "internal_type": it.id,
            },
        )
        self.assertContains(
            response, "The internal type must not be set when project is not internal."
        )

        response = self.client.post(
            project.urls["update"],
            {
                "customer": project.customer_id,
                "contact": project.contact_id,
                "title": project.title,
                "owned_by": project.owned_by_id,
                "type": project.MAINTENANCE,
            },
        )
        self.assertRedirects(response, project.urls["detail"])

    def test_move_services_between_offers(self):
        """Services are dragged between offers in preparation, service groups
        and the services not offered yet; the offers' totals follow"""
        offer = factories.OfferFactory.create()
        project = offer.project
        group = factories.OfferFactory.create(
            project=project, status=Offer.SERVICE_GROUP
        )
        kept = factories.ServiceFactory.create(project=project, offer=offer)
        moved = factories.ServiceFactory.create(
            project=project, effort_type="Consulting", effort_rate=200, effort_hours=2
        )
        self.client.force_login(offer.owned_by)
        self.assertEqual(offer.total_excl_tax, 0)

        response = self.client.post(
            Service.urls["set_order"], {"ids": [moved.pk, kept.pk], "offer": offer.pk}
        )
        self.assertEqual(response.status_code, 202)
        moved.refresh_from_db()
        offer.refresh_from_db()
        self.assertEqual(moved.offer, offer)
        self.assertEqual(offer.items(), [moved, kept])
        self.assertEqual(offer.total_excl_tax, 400)

        response = self.client.post(
            Service.urls["set_order"], {"ids": [moved.pk], "offer": group.pk}
        )
        self.assertEqual(response.status_code, 202)
        offer.refresh_from_db()
        self.assertEqual(offer.total_excl_tax, 0)
        self.assertEqual(offer.items(), [kept])

        # Back to the services not offered yet
        response = self.client.post(
            Service.urls["set_order"], {"ids": [moved.pk], "offer": ""}
        )
        self.assertEqual(response.status_code, 202)
        moved.refresh_from_db()
        self.assertIsNone(moved.offer)

    def test_move_services_keeps_discount_covered(self):
        """Services aren't moved out of an offer whose discount would then be
        larger than its subtotal"""
        offer = factories.OfferFactory.create(discount=200)
        service = factories.ServiceFactory.create(
            project=offer.project,
            offer=offer,
            effort_type="Design",
            effort_rate=200,
            effort_hours=10,
        )
        self.client.force_login(offer.owned_by)
        response = self.client.post(
            Service.urls["set_order"], {"ids": [service.pk], "offer": ""}
        )
        self.assertEqual(response.status_code, 403)
        service.refresh_from_db()
        self.assertEqual(service.offer, offer)

    def test_services_without_negative_values(self):
        """Services have no negative hours, rates or costs, discounts reduce
        totals"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        for data in [
            {"effort_hours": "-2", "effort_rate": "100"},
            {"effort_hours": "2", "effort_rate": "-100"},
            {"cost": "-50"},
        ]:
            with self.subTest(data=data):
                response = self.client.post(
                    project.urls["createservice"],
                    {
                        "title": "Correction",
                        "effort_type": "Design",
                        "allow_logging": True,
                    }
                    | data,
                    headers=MODAL,
                )
                self.assertEqual(response.status_code, 200)
        self.assertFalse(project.services.exists())

    def test_logged_services_stay_out_of_retainers(self):
        """Services with logged hours or costs aren't moved into budget
        retainers, logging on them would stop; by dragging, the service form
        (and the API) and the offer form"""
        retainer = factories.OfferFactory.create(is_budget_retainer=True)
        project = retainer.project
        service = factories.ServiceFactory.create(project=project)
        factories.LoggedHoursFactory.create(service=service)
        self.client.force_login(retainer.owned_by)
        message = "Logging on the service would stop"

        response = self.client.post(
            Service.urls["set_order"], {"ids": [service.pk], "offer": retainer.pk}
        )
        self.assertEqual(response.status_code, 403)

        response = self.client.patch(
            f"/api/services/{service.pk}/",
            {"offer": retainer.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn(message, response.json()["detail"][0]["msg"])

        # Marking the offer of logged services as retainer
        offer = factories.OfferFactory.create(
            project=project,
            title="Website",
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        logged = factories.ServiceFactory.create(project=project, offer=offer)
        factories.LoggedCostFactory.create(service=logged, cost=10)
        response = self.client.patch(
            f"/api/offers/{offer.pk}/",
            {"is_budget_retainer": True},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn(message, response.json()["detail"][0]["msg"])

        service.refresh_from_db()
        offer.refresh_from_db()
        self.assertIsNone(service.offer)
        self.assertFalse(offer.is_budget_retainer)

        # Merging moves the logged work too
        kept = factories.ServiceFactory.create(project=project, offer=retainer)
        response = self.client.post(
            f"/api/services/{service.pk}/merge/",
            {"into": kept.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn(message, response.json()["detail"][0]["msg"])

    def test_move_services_only_between_changeable_offers(self):
        """Services of offers which have been sent stay, services don't move
        into them nor to another project"""
        offer = factories.OfferFactory.create()
        project = offer.project
        sent = factories.OfferFactory.create(project=project, status=Offer.OFFERED)
        other = factories.OfferFactory.create()
        service = factories.ServiceFactory.create(project=project)
        of_sent = factories.ServiceFactory.create(project=project, offer=sent)
        self.client.force_login(offer.owned_by)

        def move(ids, offer):
            return self.client.post(
                Service.urls["set_order"], {"ids": ids, "offer": offer}
            ).status_code

        self.assertEqual(move([service.pk], sent.pk), 403)
        self.assertEqual(move([of_sent.pk], offer.pk), 403)
        self.assertEqual(move([service.pk], other.pk), 403)
        self.assertEqual(move([service.pk], "x"), 403)

        offer.work_completed_on = dt.date.today()
        offer.save()
        self.assertEqual(move([service.pk], offer.pk), 403)
        offer.work_completed_on = None
        offer.save()

        service.refresh_from_db()
        self.assertIsNone(service.offer)
        self.assertEqual(move([service.pk], offer.pk), 202)

    def test_close_dialog(self):
        """The close dialog only asks for the date, with the project form's
        warnings and the question about planned work"""
        project = factories.ProjectFactory.create(title="Kept")
        factories.PlannedWorkFactory.create(project=project, weeks=[in_days(14)])
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            owned_by=project.owned_by,
            status=Invoice.IN_PREPARATION,
        )
        self.client.force_login(project.owned_by)
        url = project.urls["close"]

        response = self.client.get(url, headers=MODAL)
        self.assertContains(response, 'name="closed_on"')
        self.assertContains(response, 'name="delete_planned_work"')
        self.assertNotContains(response, 'name="title"')

        data = {"closed_on": in_days(0).isoformat(), "delete_planned_work": "1"}
        response = self.client.post(url, data, headers=MODAL)
        self.assertContains(response, "invoices-in-preparation")

        response = self.client.post(
            url,
            {**data, WarningsForm.ignore_warnings_id: "invoices-in-preparation"},
            headers=MODAL,
        )
        self.assertEqual(response.headers["HX-Refresh"], "true")
        project.refresh_from_db()
        self.assertEqual(project.closed_on, in_days(0))
        self.assertEqual(project.title, "Kept")
        self.assertEqual(project.planned_work.count(), 0)

        # Closed projects are reopened in the project form
        self.assertEqual(self.client.get(url, headers=MODAL).status_code, 400)


class ProjectedInvoicesTimelineTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_timeline(self):
        """Projected invoices around today are listed one by one, earlier ones
        are summed up and later ones are summed up per quarter"""
        project = factories.ProjectFactory.create()
        for day, gross_margin in [
            ("2026-06-30", 100),
            ("2026-08-31", 200),
            ("2026-09-30", 300),  # Last month: shown
            ("2026-10-15", 400),
            ("2026-12-31", 500),
            ("2027-01-31", 600),  # Later: per quarter
            ("2027-03-31", 700),
            ("2027-04-30", 800),
        ]:
            factories.ProjectedInvoiceFactory.create(
                project=project,
                invoiced_on=dt.date.fromisoformat(day),
                gross_margin=gross_margin,
            )

        rows = projected_invoices_timeline(
            project.projected_invoices.all(), today=dt.date(2026, 10, 30)
        )
        self.assertEqual(
            [(row["label"], row["gross_margin"], row["count"]) for row in rows],
            [
                ("until 31.08.2026", 300, 2),
                ("30.09.2026", 300, 1),
                ("15.10.2026", 400, 1),
                ("31.12.2026", 500, 1),
                ("Q1 2027", 1300, 2),
                ("Q2 2027", 800, 1),
            ],
        )

    def test_projected_vs_invoiced(self):
        """The chart compares cumulative projected and invoiced gross margin"""
        project = factories.ProjectFactory.create()
        for day, gross_margin in [("2026-01-31", 1000), ("2026-03-31", 500)]:
            factories.ProjectedInvoiceFactory.create(
                project=project,
                invoiced_on=dt.date.fromisoformat(day),
                gross_margin=gross_margin,
            )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            invoiced_on=dt.date(2026, 2, 10),
            subtotal=1200,
            third_party_costs=200,
            status=Invoice.SENT,
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            invoiced_on=dt.date(2026, 2, 20),
            subtotal=999,
            status=Invoice.IN_PREPARATION,
        )
        # Invoices dated after today haven't been invoiced yet
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            invoiced_on=dt.date(2026, 4, 28),
            due_on=dt.date(2026, 5, 28),
            subtotal=300,
            status=Invoice.SENT,
        )

        chart = projected_vs_invoiced_chart(project, today=dt.date(2026, 4, 15))
        self.assertEqual(
            [point["total"] for point in chart["projected"]["points"]], [1000, 1500]
        )
        self.assertEqual(
            [point["total"] for point in chart["invoiced"]["points"]], [1000]
        )
        self.assertTrue(chart["projected"]["path"].startswith("M"))

        self.client.force_login(project.owned_by)
        response = self.client.get(
            project.urls["projected_invoices_list"],
            headers=MODAL,
        )
        self.assertContains(response, "<svg")

    def test_projected_vs_invoiced_below_zero(self):
        """The scale reaches below zero for negative totals, also when nothing
        is positive"""
        project = factories.ProjectFactory.create()
        for gross_margin in [Decimal("-0.30"), Decimal(-1000)]:
            with self.subTest(gross_margin=gross_margin):
                project.projected_invoices.all().delete()
                factories.ProjectedInvoiceFactory.create(
                    project=project,
                    invoiced_on=dt.date(2026, 3, 10),
                    gross_margin=gross_margin,
                )
                chart = projected_vs_invoiced_chart(project, today=dt.date(2026, 4, 15))
                ticks = {tick["label"]: float(tick["y"]) for tick in chart["y_ticks"]}
                point = float(chart["projected"]["points"][0]["y"])
                # Below the zero line, above the bottom (SVG's y points down)
                self.assertGreater(point, ticks[currency(0)])
                self.assertLessEqual(point, chart["bottom"])
                self.assertEqual(max(ticks.values()), chart["bottom"])

    def test_projected_vs_invoiced_down_payment(self):
        """The invoiced gross margin deducts third party costs once, also those
        of down payments repeated on the final invoice"""
        project = factories.ProjectFactory.create()
        common = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "status": Invoice.SENT,
        }
        down_payment = factories.InvoiceFactory.create(
            **common,
            type=Invoice.DOWN_PAYMENT,
            invoiced_on=dt.date(2026, 2, 10),
            subtotal=5000,
            third_party_costs=1000,
        )
        final = factories.InvoiceFactory.create(
            **common,
            type=Invoice.FIXED,
            invoiced_on=dt.date(2026, 3, 10),
            subtotal=10000,
            third_party_costs=2000,
            down_payment_total=5000,
        )
        down_payment.down_payment_applied_to = final
        down_payment.save()

        chart = projected_vs_invoiced_chart(project, today=dt.date(2026, 4, 15))
        self.assertEqual(
            [point["total"] for point in chart["invoiced"]["points"]], [4000, 8000]
        )

    def test_projected_vs_invoiced_logged_costs_and_credits(self):
        """Logged third party costs lower the invoiced gross margin with the
        next invoice, those after the last invoice not yet (like the projected
        gross margin); decreases have no plus sign"""
        project = factories.ProjectFactory.create()
        common = {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
            "status": Invoice.SENT,
        }
        factories.InvoiceFactory.create(
            **common, invoiced_on=dt.date(2026, 2, 10), subtotal=10000
        )
        factories.LoggedCostFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_on=dt.date(2026, 3, 10),
            cost=3000,
            third_party_costs=3000,
        )
        factories.InvoiceFactory.create(
            **common,
            type=Invoice.CREDIT,
            invoiced_on=dt.date(2026, 3, 20),
            subtotal=-500,
        )

        factories.LoggedCostFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_on=dt.date(2026, 4, 1),
            cost=200,
            third_party_costs=200,
        )

        chart = projected_vs_invoiced_chart(project, today=dt.date(2026, 4, 15))
        points = chart["invoiced"]["points"]
        self.assertEqual([point["total"] for point in points], [10000, 6500])
        self.assertEqual(
            points[-1]["total"], project_gross_margin(project)["invoiced"] + 200
        )
        self.assertTrue(points[1]["title"].startswith("20.03.2026: -3’500.00 = "))
