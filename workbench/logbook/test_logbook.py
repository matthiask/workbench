import datetime as dt
import io
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext, override_settings
from django.utils import timezone
from openpyxl import load_workbook
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.middleware import set_user_name
from workbench.accounts.models import User
from workbench.awt.changes import changes_by_others_mails
from workbench.expenses.models import ExpenseReport
from workbench.invoices.models import Invoice
from workbench.logbook.forms import hours_for_invoicing_much_higher
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.projects.models import Project
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, check_code, html_mail, messages
from workbench.tools.validation import in_days, logbook_lock


@override_settings(
    FEATURES={
        FEATURES.CONTROLLING: F.ALWAYS,
        FEATURES.LATE_LOGGING: F.USER,
    }
)
class LogbookTest(TestCase):
    fixtures = ["exchangerates.json"]

    def test_create_logged_hours(self):
        """Creating logged hours with errors and warnings"""
        service = factories.ServiceFactory.create()
        project = service.project
        self.client.force_login(project.owned_by)

        # Tab goes from the hours to the description, then the invoiced hours
        html = self.client.get(
            project.urls["createhours"],
            headers=MODAL,
        ).content.decode()
        self.assertLess(
            html.index('name="modal-hours"'), html.index('name="modal-description"')
        )
        self.assertLess(
            html.index('name="modal-description"'),
            html.index('name="modal-hours_for_invoicing"'),
        )

        def send(url=project.urls["createhours"], **kwargs):
            data = {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-description": "Test",
            }
            data.update({"modal-%s" % key: value for key, value in kwargs.items()})
            return self.client.post(url, data, headers=MODAL)

        response = send()
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        hours = LoggedHours.objects.get()
        self.assertEqual(hours.description, "Test")
        self.assertIsNone(hours.hours_for_invoicing)
        self.assertContains(
            self.client.get(hours.urls["update"], headers=MODAL),
            "The hours for invoicing take precedence when creating invoices.",
        )

        response = self.client.post(
            hours.urls["update"],
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": hours.rendered_on.isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-hours_for_invoicing": "1.0",
                "modal-description": "Test",
                WarningsForm.ignore_warnings_id: "maybe-duplicate",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        hours.refresh_from_db()
        self.assertEqual(hours.hours, Decimal("0.1"))
        self.assertEqual(hours.hours_for_invoicing, 1)

        response = send(
            url=hours.urls["update"], hours="2.0", hours_for_invoicing="1.0"
        )
        self.assertContains(
            response, "The hours for invoicing are lower than the hours."
        )
        self.assertContains(
            self.client.get(hours.urls["detail"], headers=MODAL),
            "Hours for invoicing",
        )

        response = send()
        self.assertContains(response, "This seems to be a duplicate.")

        response = send(rendered_on=in_days(-10).isoformat())
        self.assertContains(response, "Hours have to be logged in the same week.")

        response = send(rendered_on=in_days(10).isoformat())
        self.assertContains(response, "That&#x27;s too far in the future.")

        response = send(service="-42")
        self.assertContains(
            response, "This field is required unless you create a new service."
        )

        response = send(service="")
        self.assertContains(
            response, "This field is required unless you create a new service."
        )

        response = send(hours.urls["update"], description="Test 2")
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        hours.refresh_from_db()
        self.assertEqual(hours.description, "Test 2")

        project.closed_on = dt.date.today()
        project.save()

        response = send()
        self.assertContains(response, "This project has been closed recently.")

        project.closed_on = in_days(-20)
        project.save()
        response = send()
        self.assertContains(response, "This project has been closed too long ago.")

    def test_filter_deleted_offer(self):
        """Links to a deleted offer or internal type list nothing, not
        everything (without offer)"""
        hours = factories.LoggedHoursFactory.create()
        self.client.force_login(hours.rendered_by)
        for params in ["offer=987654", "internal_type=987654"]:
            response = self.client.get(f"/logbook/hours/?{params}")
            self.assertEqual(list(response.context["object_list"]), [])
        response = self.client.get("/logbook/costs/?offer=987654")
        self.assertEqual(list(response.context["object_list"]), [])

    def test_list_queries(self):
        """The number of queries doesn't depend on the number of entries"""
        user = factories.UserFactory.create()
        service = factories.ServiceFactory.create()
        self.client.force_login(user)

        def queries(count):
            for _i in range(count):
                factories.LoggedHoursFactory.create(service=service, rendered_by=user)
            with CaptureQueriesContext(connection) as context:
                self.client.get("/logbook/hours/")
            return len(context)

        queries(1)  # Fills the caches
        self.assertEqual(queries(1), queries(5))

    def test_day_totals_across_pages(self):
        """The total of a day contains its hours on other pages too"""
        user = factories.UserFactory.create()
        service = factories.ServiceFactory.create()
        for _i in range(3):
            factories.LoggedHoursFactory.create(
                service=service, rendered_by=user, hours=2
            )
        self.client.force_login(user)
        with mock.patch("workbench.generic.ListView.paginate_by", 2):
            for page in [1, 2]:
                response = self.client.get(f"/logbook/hours/?page={page}")
                self.assertContains(response, "<span>6.0h</span>")

    def test_duplicate_for_someone_else(self):
        """Logging the same hours twice for someone else warns too"""
        service = factories.ServiceFactory.create()
        project = service.project
        other = factories.UserFactory.create()
        self.client.force_login(project.owned_by)
        data = {
            "modal-rendered_by": other.id,
            "modal-rendered_on": dt.date.today().isoformat(),
            "modal-service": service.id,
            "modal-hours": "0.1",
            "modal-description": "Test",
        }
        headers = MODAL

        response = self.client.post(project.urls["createhours"], data, headers=headers)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        response = self.client.post(project.urls["createhours"], data, headers=headers)
        self.assertContains(response, "This seems to be a duplicate. Is it?")

    def test_only_services_of_the_project(self):
        """Hours and costs are only logged on services of the project which
        allow logging"""
        project = factories.ProjectFactory.create()
        other = factories.ServiceFactory.create(
            project=factories.ProjectFactory.create(closed_on=in_days(-100))
        )
        locked = factories.ServiceFactory.create(project=project, allow_logging=False)
        self.client.force_login(project.owned_by)
        headers = MODAL

        for service in [other, locked]:
            with self.subTest(service=service):
                response = self.client.post(
                    project.urls["createhours"],
                    {
                        "modal-rendered_by": project.owned_by_id,
                        "modal-rendered_on": dt.date.today().isoformat(),
                        "modal-service": service.id,
                        "modal-hours": "0.5",
                        "modal-description": "Test",
                    },
                    headers=headers,
                )
                self.assertEqual(response.status_code, 200)
                response = self.client.post(
                    project.urls["createcost"],
                    {
                        "modal-service": service.id,
                        "modal-rendered_by": project.owned_by_id,
                        "modal-rendered_on": dt.date.today().isoformat(),
                        "modal-cost": "10",
                        "modal-description": "Anything",
                    },
                    headers=headers,
                )
                self.assertEqual(response.status_code, 200)

        self.assertEqual(LoggedHours.objects.count(), 0)
        self.assertEqual(LoggedCost.objects.count(), 0)

    def test_logging_not_allowed_on_service(self):
        """Hours cannot be logged on services which do not allow logging"""
        service = factories.ServiceFactory.create(allow_logging=False)
        project = service.project
        self.client.force_login(project.owned_by)

        data = {
            "modal-rendered_by": project.owned_by_id,
            "modal-rendered_on": dt.date.today().isoformat(),
            "modal-service": service.id,
            "modal-hours": "0.5",
            "modal-description": "Test",
        }
        response = self.client.post(
            project.urls["createhours"],
            data,
            headers=MODAL,
        )
        self.assertContains(response, "Logging is not allowed on this service anymore.")
        self.assertEqual(LoggedHours.objects.count(), 0)

        service.allow_logging = True
        service.save()
        response = self.client.post(
            project.urls["createhours"],
            data,
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        # Existing entries can still be edited after logging has been disabled
        service.allow_logging = False
        service.save()
        hours = LoggedHours.objects.get()
        # The form still offers (and selects) their service, new entries don't
        cost = factories.LoggedCostFactory.create(
            service=service, rendered_by=project.owned_by
        )
        option = f'<option value="{service.id}" selected>'
        for entry in [hours, cost]:
            response = self.client.get(entry.urls["update"], headers=MODAL)
            self.assertContains(response, option)
        response = self.client.get(project.urls["createhours"], headers=MODAL)
        self.assertNotContains(response, f'<option value="{service.id}"')
        response = self.client.post(
            hours.urls["update"],
            {**data, "modal-description": "Updated"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        hours.refresh_from_db()
        self.assertEqual(hours.description, "Updated")

    def test_logging_not_allowed_on_initial_service(self):
        """New entries are refused on services which don't allow logging also
        when the service is the initial value (the latest service, ?service=)"""
        service = factories.ServiceFactory.create(allow_logging=False)
        project = service.project
        self.client.force_login(project.owned_by)
        headers = MODAL

        response = self.client.post(
            project.urls["createhours"] + f"?service={service.id}",
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.5",
                "modal-description": "Test",
            },
            headers=headers,
        )
        self.assertContains(response, "Logging is not allowed on this service anymore.")

        response = self.client.post(
            project.urls["createcost"] + f"?service={service.id}",
            {
                "modal-service": service.id,
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-cost": "10",
                "modal-description": "Anything",
            },
            headers=headers,
        )
        self.assertContains(response, "Logging is not allowed on this service anymore.")

        self.assertEqual(LoggedHours.objects.count(), 0)
        self.assertEqual(LoggedCost.objects.count(), 0)

    def test_batch_update(self):
        """The batch update moves entries which aren't archived, and only
        of open projects"""
        service = factories.ServiceFactory.create()
        project = service.project
        other = factories.ServiceFactory.create(project=project)
        hours = factories.LoggedHoursFactory.create(service=service)
        archived = factories.LoggedHoursFactory.create(service=service)
        LoggedHours.objects.filter(pk=archived.pk).update(archived_at=timezone.now())
        self.client.force_login(hours.rendered_by)
        url = project.urls["logbook_batch_update_hours"]

        response = self.client.post(
            url, {"entries": [hours.pk, archived.pk], "service": other.pk}
        )
        self.assertEqual(response.status_code, 200)  # Archived isn't a choice
        archived.refresh_from_db()
        self.assertEqual(archived.service, service)

        response = self.client.post(url, {"entries": [hours.pk], "service": other.pk})
        self.assertRedirects(response, project.urls["detail"])
        hours.refresh_from_db()
        self.assertEqual(hours.service, other)

        Project.objects.filter(pk=project.pk).update(closed_on=in_days(0))
        response = self.client.post(url, {"entries": [hours.pk], "service": service.pk})
        self.assertRedirects(response, project.urls["detail"])
        self.assertEqual(
            messages(response), ["Cannot move logbook entries of closed projects."]
        )
        hours.refresh_from_db()
        self.assertEqual(hours.service, other)

    def test_move_invoiced_entries(self):
        """Entries on an invoice are neither moved one by one nor in the
        batch update, also when they haven't been archived"""
        service = factories.ServiceFactory.create()
        project = service.project
        other = factories.ServiceFactory.create(project=project)
        invoice = factories.InvoiceFactory.create(
            project=project, type=Invoice.SERVICES
        )
        invoice_service = invoice.services.create(title="Test", cost=50)
        hours = factories.LoggedHoursFactory.create(
            service=service, invoice_service=invoice_service
        )
        self.client.force_login(hours.rendered_by)

        response = self.client.post(
            hours.urls["move"],
            {"modal-service": factories.ServiceFactory.create().pk},
            headers=MODAL,
        )
        self.assertContains(
            response, "Cannot move logbook entries which are on an invoice.", 2
        )
        hours.refresh_from_db()
        self.assertEqual(hours.service, service)

        response = self.client.post(
            project.urls["logbook_batch_update_hours"],
            {"entries": [hours.pk], "service": other.pk},
        )
        self.assertEqual(response.status_code, 200)  # Not a choice
        self.assertNotContains(response, f'name="entries" value="{hours.pk}"')
        hours.refresh_from_db()
        self.assertEqual(hours.service, service)

    def test_batch_update_groups_by_offer(self):
        """The batch update groups entries and services by offer, services
        with the same title can't be told apart otherwise"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, title="Phase 1")
        service = factories.ServiceFactory.create(
            project=project, offer=offer, title="Grundlagenarbeit"
        )
        factories.ServiceFactory.create(project=project, title="Grundlagenarbeit")
        hours = factories.LoggedHoursFactory.create(
            service=service, description="Konzept lesen"
        )
        self.client.force_login(hours.rendered_by)

        response = self.client.get(project.urls["logbook_batch_update_hours"])
        self.assertContains(
            response,
            f'<optgroup label="{offer.code} Phase 1 - {offer.owned_by.get_short_name()}">',
        )
        self.assertContains(response, 'type="checkbox" name="entries"')
        self.assertContains(
            response,
            f"<small>{offer.code}</small> Phase 1 - {offer.owned_by.get_short_name()}: Grundlagenarbeit",
        )
        # Malformed service IDs are a 404
        for value in ["abc", "99999999999999999999"]:
            response = self.client.get(
                project.urls["logbook_batch_update_hours"] + f"?service={value}"
            )
            self.assertEqual(response.status_code, 404)

    def test_batch_update_details(self):
        """The batch update shows the listed, logged, offered and invoiced
        hours of each service, and the hours of each entry for the total of
        the selected entries"""
        service = factories.ServiceFactory.create(effort_hours=10, effort_rate=100)
        hours = factories.LoggedHoursFactory.create(service=service, hours=2)
        archived = factories.LoggedHoursFactory.create(service=service, hours=3)
        LoggedHours.objects.filter(pk=archived.pk).update(archived_at=timezone.now())
        self.client.force_login(hours.rendered_by)

        response = self.client.get(service.project.urls["logbook_batch_update_hours"])
        self.assertContains(
            response,
            "&middot; 2.0h not invoiced · 5.0h logged of 10.0h offered · 3.0h invoiced",
        )
        # The checkboxes of the entries, not other inputs with the same ID
        self.assertContains(response, f'name="entries" value="{hours.pk}"', 1)
        self.assertContains(response, 'data-amount="2.0"')
        self.assertNotContains(response, f'name="entries" value="{archived.pk}"')
        self.assertContains(response, "data-selection-total")

    def test_batch_update_invoiced_amounts(self):
        """The batch update shows what has been invoiced on the service and
        the entries invoiced with it, which differ when invoicing the offer"""
        service = factories.ServiceFactory.create(
            effort_type="Dev", effort_hours=10, effort_rate=100
        )
        project = service.project
        factories.LoggedHoursFactory.create(service=service, hours=3)
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_offer([service])
        hours = factories.LoggedHoursFactory.create(service=service, hours=2)
        self.client.force_login(hours.rendered_by)
        url = project.urls["logbook_batch_update_hours"]
        self.assertContains(
            self.client.get(url),
            "2.0h not invoiced · 5.0h logged of 10.0h offered"
            " · 1’000.00 invoiced for 3.0h logged",
        )
        # Cancelled invoices don't count
        invoice.status = Invoice.CANCELED
        invoice.save()
        self.assertContains(
            self.client.get(url), "5.0h not invoiced · 5.0h logged of 10.0h offered<"
        )

    def test_invoiced_hours_are_locked(self):
        """Invoiced hours keep their service and hours, the description can
        still be changed"""
        hours = factories.LoggedHoursFactory.create(hours=2)
        other = factories.ServiceFactory.create(project=hours.service.project)
        LoggedHours.objects.filter(pk=hours.pk).update(archived_at=timezone.now())
        self.client.force_login(hours.rendered_by)

        response = self.client.post(
            hours.urls["update"],
            {
                "modal-rendered_by": hours.rendered_by_id,
                "modal-rendered_on": hours.rendered_on.isoformat(),
                "modal-service": other.pk,
                "modal-hours": "5",
                "modal-description": "Fixed typo",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        hours.refresh_from_db()
        self.assertEqual(
            (hours.service_id, hours.hours, hours.description),
            (hours.service_id, Decimal("2.0"), "Fixed typo"),
        )
        self.assertNotEqual(hours.service, other)

    def test_move_to_past_week_forbidden(self):
        """Moving hours into the past week is not allowed"""
        hours = factories.LoggedHoursFactory.create()
        self.client.force_login(hours.rendered_by)

        response = self.client.post(
            hours.urls["update"],
            {
                "modal-rendered_by": hours.rendered_by_id,
                "modal-rendered_on": in_days(-7).isoformat(),
                "modal-service": hours.service_id,
                "modal-hours": "0.1",
                "modal-description": "Test",
            },
            headers=MODAL,
        )
        self.assertContains(response, "Hours have to be logged in the same week.")

    def test_update_past_week_allowed(self):
        """Updating hours of the past week allows _some_ updates"""
        day = in_days(-7)
        hours = factories.LoggedHoursFactory.create(rendered_on=day)
        self.client.force_login(hours.rendered_by)

        # Do not POST disabled fields' values
        response = self.client.post(
            hours.urls["update"],
            {
                # "modal-rendered_by": hours.rendered_by_id,
                # "modal-rendered_on": day.isoformat(),
                "modal-service": hours.service_id,
                # "modal-hours": "0.1",
                "modal-description": "Test 2",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_hours_for_invoicing_much_higher(self):
        """Hours for invoicing much higher than the time spent are suspicious"""
        for spent, for_invoicing, suspicious in [
            ("0.1", "1", False),  # Little extra
            ("2", "4", False),
            ("1", "3", False),  # 2h extra
            ("4", "10", False),  # Less than 3×, less than a day extra
            ("1", "4", True),  # More than 2h extra and more than 3×
            ("1", "20", True),
            ("10", "20", True),  # More than a day extra
            ("2", "1", False),  # Lower has its own warning
        ]:
            with self.subTest(spent=spent, for_invoicing=for_invoicing):
                self.assertEqual(
                    hours_for_invoicing_much_higher(
                        Decimal(spent), Decimal(for_invoicing)
                    ),
                    suspicious,
                )

        service = factories.ServiceFactory.create()
        self.client.force_login(service.project.owned_by)
        response = self.client.post(
            service.project.urls["createhours"],
            {
                "modal-rendered_by": service.project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-service": service.id,
                "modal-hours": "1",
                "modal-hours_for_invoicing": "20",
                "modal-description": "Test",
            },
            headers=MODAL,
        )
        self.assertContains(
            response, "The hours for invoicing are much higher than the hours."
        )

    def test_hours_for_invoicing_editable_late(self):
        """Hours for invoicing can be changed late unless the entry is archived"""
        hours = factories.LoggedHoursFactory.create(rendered_on=in_days(-14), hours=2)
        self.client.force_login(hours.rendered_by)

        def send():
            return self.client.post(
                hours.urls["update"],
                {
                    "modal-service": hours.service_id,
                    "modal-description": "Test",
                    "modal-hours_for_invoicing": "3",
                },
                headers=MODAL,
            )

        self.assertEqual(send().headers.get("HX-Refresh"), "true")
        hours.refresh_from_db()
        self.assertEqual(hours.hours_for_invoicing, 3)

        hours.hours_for_invoicing = None
        hours.archived_at = timezone.now()
        hours.save()
        response = self.client.get(hours.urls["update"], headers=MODAL)
        self.assertContains(response, 'name="modal-hours_for_invoicing"')
        self.assertRegex(
            response.content.decode(),
            r'<input[^>]*name="modal-hours_for_invoicing"[^>]*disabled',
        )
        send()
        hours.refresh_from_db()
        self.assertIsNone(hours.hours_for_invoicing)

    @travel("2026-06-15 12:00")
    def test_past_week_logging(self):
        """Past week logging is allowed with LATE_LOGGING"""
        service = factories.ServiceFactory.create()
        project = service.project
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()

        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["createhours"],
            {
                "modal-rendered_by": user.id,
                "modal-rendered_on": in_days(-10).isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-description": "Test",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        entry = LoggedHours.objects.get()
        response = self.client.get(entry.urls["update"], headers=MODAL)
        self.assertContains(
            response,
            '<input type="number" name="modal-hours" value="0.1" step="0.1" class="form-control" required id="id_modal-hours">',
            html=True,
        )

        user._features.remove(FEATURES.LATE_LOGGING)
        user.save()

        response = self.client.get(entry.urls["update"], headers=MODAL)
        self.assertContains(
            response,
            '<input type="number" name="modal-hours" value="0.1" step="0.1" class="form-control" required disabled id="id_modal-hours">',
            html=True,
        )

    def test_late_logging_other_person(self):
        """Hours in past weeks can't be moved to people without LATE_LOGGING"""
        service = factories.ServiceFactory.create()
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()
        other = factories.UserFactory.create()
        entry = factories.LoggedHoursFactory.create(
            service=service, rendered_by=user, rendered_on=in_days(-10)
        )
        self.client.force_login(user)

        response = self.client.post(
            entry.urls["update"],
            {
                "modal-rendered_by": other.id,
                "modal-rendered_on": entry.rendered_on.isoformat(),
                "initial-modal-rendered_on": entry.rendered_on.isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-description": "Test",
                WarningsForm.ignore_warnings_id: "hours-of-others",
            },
            headers=MODAL,
        )
        self.assertContains(response, "Hours have to be logged in the same week.")
        entry.refresh_from_db()
        self.assertEqual(entry.rendered_by, user)

    @travel("2026-01-07 12:00")
    def test_late_logging_past_years(self):
        """Hours of past years warn, like absences: the annual working time
        of those years may have been settled"""
        service = factories.ServiceFactory.create()
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()
        self.client.force_login(user)
        data = {
            "modal-rendered_by": user.id,
            "modal-rendered_on": "2025-12-30",
            "modal-service": service.id,
            "modal-hours": "1",
            "modal-description": "Test",
        }
        url = service.project.urls["createhours"]
        headers = MODAL

        response = self.client.post(url, data, headers=headers)
        self.assertContains(response, 'value="past-years-hours"')

        response = self.client.post(
            url,
            data | {WarningsForm.ignore_warnings_id: "past-years-hours"},
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    @travel("2027-01-01 12:00")
    def test_logging_past_year_in_the_same_week(self):
        """On January 1 the hours of the day before are locked although it's
        the same week, the error says why"""
        service = factories.ServiceFactory.create()
        self.client.force_login(service.project.owned_by)
        for day, error in [
            ("2026-12-31", "Hours of the past year can&#x27;t be logged anymore."),
            ("2026-12-23", "Hours have to be logged in the same week."),
        ]:
            response = self.client.post(
                service.project.urls["createhours"],
                {
                    "modal-rendered_by": service.project.owned_by_id,
                    "modal-rendered_on": day,
                    "modal-service": service.id,
                    "modal-hours": "1.0",
                    "modal-description": "Test",
                },
                headers=MODAL,
            )
            self.assertContains(response, error)

    @travel("2026-01-07 12:00")
    def test_changing_hours_of_past_years(self):
        """Changing the hours of past years or moving them out of them warns
        too, changing only the description doesn't"""
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()
        entry = factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=dt.date(2025, 12, 30), hours=1
        )
        self.client.force_login(user)
        data = {
            "modal-rendered_by": user.id,
            "modal-rendered_on": "2025-12-30",
            "modal-service": entry.service_id,
            "modal-hours": "1.0",
            "modal-description": "Changed",
        }
        headers = MODAL

        for changes in [{"modal-hours": "2.0"}, {"modal-rendered_on": "2026-01-06"}]:
            response = self.client.post(
                entry.urls["update"], data | changes, headers=headers
            )
            self.assertContains(response, 'value="past-years-hours"')
            self.assertContains(response, "Changing hours of past years")

        response = self.client.post(entry.urls["update"], data, headers=headers)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_late_logging_future(self):
        """LATE_LOGGING only allows logging in the past, not in the future"""
        service = factories.ServiceFactory.create()
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()
        self.client.force_login(user)

        def send(rendered_on):
            return self.client.post(
                service.project.urls["createhours"],
                {
                    "modal-rendered_by": user.id,
                    "modal-rendered_on": rendered_on.isoformat(),
                    "modal-service": service.id,
                    "modal-hours": "0.1",
                    "modal-description": "Test",
                },
                headers=MODAL,
            )

        self.assertContains(send(in_days(10)), "That&#x27;s too far in the future.")
        self.assertContains(send(in_days(3)), "Logging (too) early is certainly better")

    def test_log_and_create_service(self):
        """Logging hours and creating a new service is possible at the same time"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        types = factories.service_types()

        response = self.client.post(
            project.urls["createhours"],
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                # "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-description": "Test",
                "modal-service_title": "service title",
                "modal-service_description": "service description",
                "modal-service_external_reference": "https://example.com/",
                "modal-service_type": types.administration.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        entry = LoggedHours.objects.get()
        self.assertEqual(entry.service.title, "service title")
        self.assertEqual(entry.service.description, "service description")
        self.assertEqual(entry.service.external_reference, "https://example.com/")
        self.assertEqual(entry.service.effort_rate, types.administration.hourly_rate)

        response = self.client.post(
            project.urls["createhours"],
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-hours": "0.1",
                "modal-description": "Test",
                "modal-service_title": "service title",
                "modal-service_external_reference": "issue 1",
                "modal-service_type": types.administration.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["form"].errors), ["service_external_reference"]
        )

        response = self.client.get(entry.urls["detail"], headers=MODAL)
        self.assertContains(
            response,
            f'<a href="{project.get_absolute_url()}#service{entry.service.id}">service title: service description'
            "</a>",
        )

    def test_log_and_create_service_description_only_url(self):
        """A service description containing only a URL raises a warning"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        types = factories.service_types()

        response = self.client.post(
            project.urls["createhours"],
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-hours": "0.1",
                "modal-description": "Test",
                "modal-service_title": "specific service title",
                "modal-service_description": "https://example.com/some/reference",
                "modal-service_type": types.administration.pk,
            },
            headers=MODAL,
        )
        self.assertContains(response, "description-only-url")

    def test_log_and_create_service_in_offer(self):
        """New services from the logged hours form may be added to offers
        which receive services and allow logging, in ascending order"""
        project = factories.ProjectFactory.create()
        second = factories.OfferFactory.create(project=project)
        first = factories.OfferFactory.create(project=project)
        first._code, second._code = 1, 2
        first.save()
        second.save()
        factories.OfferFactory.create(project=project, work_completed_on=in_days(-1))
        self.client.force_login(project.owned_by)
        types = factories.service_types()

        response = self.client.get(project.urls["createhours"], headers=MODAL)
        self.assertEqual(
            list(response.context["form"].fields["service_offer"].queryset),
            [first, second],
        )

        response = self.client.post(
            project.urls["createhours"],
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-hours": "0.5",
                "modal-description": "Test",
                "modal-service_title": "Specific new service",
                "modal-service_type": types.administration.pk,
                "modal-service_offer": second.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(
            project.services.get(title="Specific new service").offer, second
        )

    def test_log_and_create_service_with_flat_rate(self):
        """Creating services through the logged hours form on projects with
        flat rates assigns the flat rate"""
        project = factories.ProjectFactory.create(flat_rate=250)
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["createhours"], headers=MODAL)
        self.assertNotContains(response, "service_type")

        response = self.client.post(
            project.urls["createhours"],
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                # "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-description": "Test",
                "modal-service_title": "service title",
                "modal-service_description": "service description",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        entry = LoggedHours.objects.get()
        self.assertEqual(entry.service.title, "service title")
        self.assertEqual(entry.service.effort_rate, 250)

    def test_log_and_create_service_not_in_budget_retainer(self):
        """New services can't be created in budget retainers, logging on
        their services isn't allowed"""
        project = factories.ProjectFactory.create()
        retainer = factories.OfferFactory.create(
            project=project, is_budget_retainer=True
        )
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["createhours"],
            {
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-hours": "0.5",
                "modal-description": "Test",
                "modal-service_title": "New service",
                "modal-service_offer": retainer.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(retainer.services.exists())

    def test_log_and_both_service_create(self):
        """Filling in the service form and selecting an existing service fails"""
        service = factories.ServiceFactory.create()

        self.client.force_login(service.project.owned_by)

        response = self.client.post(
            service.project.urls["createhours"],
            {
                "modal-rendered_by": service.project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-description": "Test",
                "modal-service_title": "service title",
                "modal-service_description": "service description",
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Deselect the existing service if you want to create a new service.",
        )

    def test_invalid_date(self):
        """Invalid dates produce validation errors not crashes"""
        service = factories.ServiceFactory.create()
        self.client.force_login(service.project.owned_by)

        response = self.client.post(
            service.project.urls["createhours"],
            {
                "modal-rendered_by": service.project.owned_by_id,
                "modal-rendered_on": "20.14.2019",
                "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-description": "Test",
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid date.")

    def test_duplicate_detection_with_invalid_date(self):
        """Duplicate detection with an invalid date does not crash either"""
        service = factories.ServiceFactory.create()
        self.client.force_login(service.project.owned_by)

        factories.LoggedHoursFactory.create(
            service=service, rendered_by=service.project.owned_by
        )

        response = self.client.post(
            service.project.urls["createhours"],
            {
                "modal-rendered_by": service.project.owned_by_id,
                "modal-rendered_on": "11.2313231",
                "modal-initial-rendered_on": "2019-07-11",
                "modal-service": service.id,
                "modal-hours": "0.1",
                "modal-description": "Test",
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid date.")

    def test_create_and_update_logged_cost(self):
        """Creating and updating logged costs playthrough"""
        service = factories.ServiceFactory.create()
        project = service.project
        self.client.force_login(project.owned_by)

        def send(url=project.urls["createcost"], additional=None, **kwargs):
            data = {
                "modal-service": service.id,
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-cost": "10",
                "modal-third_party_costs": "9",
                "modal-description": "Anything",
            }
            data.update(additional or {})
            data.update({"modal-%s" % key: value for key, value in kwargs.items()})
            return self.client.post(url, data, headers=MODAL)

        response = send()
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        cost = LoggedCost.objects.get()
        project.closed_on = dt.date.today()
        project.save()

        response = send(cost.urls["update"])
        self.assertContains(response, "This project has been closed recently.")

        response = send(
            cost.urls["update"],
            additional={WarningsForm.ignore_warnings_id: "project-closed"},
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        project.closed_on = in_days(-20)
        project.save()

        response = send(cost.urls["update"])
        self.assertContains(response, "This project has been closed too long ago.")

        response = send(cost.urls["update"], rendered_on=in_days(400).isoformat())
        self.assertContains(response, "That&#x27;s too far in the future.")

    def test_update_old_disabled_fields(self):
        """Some fields are disabled when updating locked hours"""
        hours = factories.LoggedHoursFactory.create(rendered_on=in_days(-10))
        self.client.force_login(hours.rendered_by)
        response = self.client.get(hours.urls["update"], headers=MODAL)
        self.assertContains(
            response,
            '<input type="number" name="modal-hours" value="1.0" step="0.1"'
            ' class="form-control" required disabled id="id_modal-hours">',
            html=True,
        )
        self.assertContains(
            response,
            f'<input type="date" name="modal-rendered_on" value="{hours.rendered_on.isoformat()}"'
            ' class="form-control" required disabled id="id_modal-rendered_on">'
            "",
            html=True,
        )

    @travel("2019-12-15 12:00")
    def test_logged_hours_deletion(self):
        """Deleting hours from past weeks or locked hours is not allowed"""
        hours = factories.LoggedHoursFactory.create(rendered_on=in_days(-10))
        self.client.force_login(hours.rendered_by)
        response = self.client.post(hours.urls["delete"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            messages(response), ["Cannot delete logged hours from past weeks."]
        )

        hours.archived_at = timezone.now()
        hours.save()

        response = self.client.post(hours.urls["delete"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(messages(response), ["Cannot delete archived logged hours."])

        hours = factories.LoggedHoursFactory.create()
        response = self.client.post(hours.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_logged_hours_deletion_late_logging(self):
        """Hours of people with LATE_LOGGING can be deleted in past weeks,
        like they can be changed there"""
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()
        hours = factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=in_days(-21)
        )
        # Whoever deletes them, the person's feature counts
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(hours.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(LoggedHours.objects.filter(pk=hours.pk).exists())

    def test_deletion_closed_project(self):
        """Entries of projects closed too long ago can't be deleted, like they
        can't be changed"""
        user = factories.UserFactory.create()
        user._features.append(FEATURES.LATE_LOGGING)
        user.save()
        service = factories.ServiceFactory.create()
        hours = factories.LoggedHoursFactory.create(
            service=service, rendered_by=user, rendered_on=in_days(-60)
        )
        cost = factories.LoggedCostFactory.create(service=service, cost=100)
        service.project.closed_on = in_days(-30)
        service.project.save()
        self.client.force_login(user)

        for entry in [hours, cost]:
            response = self.client.post(entry.urls["delete"], headers=MODAL)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                messages(response), ["This project has been closed too long ago."]
            )

    def test_logged_cost_deletion(self):
        """Deleting archived logged costs is not allowed"""
        costs = factories.LoggedCostFactory.create(archived_at=timezone.now())
        self.client.force_login(costs.created_by)

        response = self.client.post(costs.urls["delete"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            messages(response), ["Cannot delete archived logged cost entries."]
        )

        costs = factories.LoggedCostFactory.create()
        response = self.client.post(costs.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_logged_cost_in_expense_report_deletion(self):
        """Expenses which are part of an expense report cannot be deleted"""
        costs = factories.LoggedCostFactory.create(
            are_expenses=True, third_party_costs=10
        )
        costs.expense_report = ExpenseReport.objects.create(
            created_by=costs.rendered_by, owned_by=costs.rendered_by
        )
        costs.save()
        self.client.force_login(costs.created_by)

        response = self.client.post(costs.urls["delete"], headers=MODAL)
        self.assertEqual(
            messages(response),
            ["Expenses are part of an expense report, cannot delete entry."],
        )
        self.assertTrue(LoggedCost.objects.filter(pk=costs.pk).exists())

    @override_settings(
        FEATURES={
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.EXPENSES: F.ALWAYS,
            FEATURES.FOREIGN_CURRENCIES: F.ALWAYS,
        }
    )
    def test_logged_cost_expense_currency(self):
        """The original currency stays like the original amount once the
        expenses are part of an expense report; currencies which aren't in
        the newest exchange rates anymore can still be kept"""
        costs = factories.LoggedCostFactory.create(
            are_expenses=True,
            third_party_costs=10,
            expense_currency="XXX",
            expense_cost=12,
        )
        self.client.force_login(costs.created_by)
        form = self.client.get(costs.urls["update"], headers=MODAL).context["form"]
        self.assertFalse(form.fields["expense_currency"].disabled)
        self.assertIn(("XXX", "XXX"), form.fields["expense_currency"].choices)

        costs.expense_report = ExpenseReport.objects.create(
            created_by=costs.rendered_by, owned_by=costs.rendered_by
        )
        costs.save()
        form = self.client.get(costs.urls["update"], headers=MODAL).context["form"]
        self.assertTrue(form.fields["expense_currency"].disabled)
        self.assertTrue(form.fields["expense_cost"].disabled)

    def test_logged_hours_list_totals(self):
        """The logbook list shows the totals of all matching entries, also
        the hours of an invoice"""
        service = factories.ServiceFactory.create(effort_rate=100)
        # Different days, so that the sums per day differ from the totals
        factories.LoggedHoursFactory.create(
            service=service, hours=2, rendered_on=in_days(-1)
        )
        factories.LoggedHoursFactory.create(
            service=service,
            hours=Decimal("1.5"),
            hours_for_invoicing=3,
            rendered_on=in_days(-2),
        )
        factories.LoggedHoursFactory.create(hours=7, rendered_on=in_days(-3))
        factories.LoggedCostFactory.create(
            service=service, cost=50, third_party_costs=40
        )
        factories.LoggedCostFactory.create(service=service, cost=30)
        self.client.force_login(service.project.owned_by)

        response = self.client.get("/logbook/hours/")
        self.assertContains(response, "10.5h")
        response = self.client.get(f"/logbook/hours/?project={service.project.pk}")
        self.assertContains(response, "3.5h")
        self.assertContains(response, "5.0h")  # For invoicing
        self.assertNotContains(response, "10.5h")

        invoice = factories.InvoiceFactory.create(
            project=service.project,
            customer=service.project.customer,
            contact=service.project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook(service.project.services.all())
        factories.LoggedHoursFactory.create(service=service, hours=4)
        response = self.client.get(f"/logbook/hours/?invoice={invoice.pk}")
        self.assertContains(response, "3.5h")
        self.assertContains(response, f"{invoice._meta.verbose_name.capitalize()}:")
        self.assertNotContains(response, "7.5h")

        factories.LoggedCostFactory.create(service=service, cost=1000)
        response = self.client.get(f"/logbook/costs/?invoice={invoice.pk}")
        self.assertContains(response, "80.00")
        self.assertContains(response, "Third party costs:")
        self.assertContains(response, "40.00")
        self.assertNotContains(response, "1’080.00")

        response = self.client.get(invoice.get_absolute_url())
        self.assertContains(response, f"/logbook/hours/?invoice={invoice.pk}")
        self.assertContains(response, "5.0h")  # Invoiced hours

    def test_logged_hours_list(self):
        """Filter form smoke test"""
        factories.LoggedHoursFactory.create()
        hours = factories.LoggedHoursFactory.create()
        user = factories.UserFactory.create()
        self.client.force_login(user)

        code = check_code(self, "/logbook/hours/")
        code("")
        code("q=test")
        code("rendered_by=-1")
        code("rendered_by=" + str(user.pk))
        code("project=" + str(hours.service.project.pk))
        code("date_from=2018-01-01")
        code("date_until=2018-01-01")
        code("service=" + str(hours.service.pk))
        code("campaign=" + str(factories.CampaignFactory.create().pk))
        code(f"offer={factories.OfferFactory.create().pk}")
        code("offer=0")
        code("organization=" + str(hours.service.project.customer.pk))
        code("not_archived=1")
        code("export=xlsx")

    def test_filter_by_anonymized_user(self):
        """Links filtering by an anonymized user (project statistics, hours
        per customer) list their entries, the select doesn't offer them"""
        hours = factories.LoggedHoursFactory.create()
        cost = factories.LoggedCostFactory.create(rendered_by=hours.rendered_by)
        anonymized = hours.rendered_by
        anonymized.is_active = False
        anonymized.save()
        User.objects.filter(pk=anonymized.pk).update(anonymized_on=dt.date.today())
        self.client.force_login(factories.UserFactory.create())

        response = self.client.get(f"/logbook/hours/?rendered_by={anonymized.pk}")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, hours.get_absolute_url())
        response = self.client.get(f"/logbook/costs/?rendered_by={anonymized.pk}")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, cost.get_absolute_url())
        self.assertNotContains(
            self.client.get("/logbook/hours/"), f'value="{anonymized.pk}"'
        )

    def test_hours_for_invoicing_sanity_check(self):
        """Entries with invoiced hours are linked from the project and listed"""
        service = factories.ServiceFactory.create()
        project = service.project
        factories.LoggedHoursFactory.create(
            service=service, hours=1, description="Plain entry"
        )
        factories.LoggedHoursFactory.create(
            service=service, hours=2, hours_for_invoicing=3, description="Worth more"
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["detail"])
        self.assertContains(response, "1 entry with hours for invoicing")
        self.assertContains(response, "(+1.0h)")
        self.assertContains(response, project.urls["hours_for_invoicing"])
        url = f"/logbook/hours/?project={project.pk}&hours_for_invoicing=1"

        response = self.client.get(url)
        self.assertContains(response, "Worth more")
        self.assertContains(response, "3.0h</span>")
        self.assertNotContains(response, "Plain entry")
        self.assertContains(response, "With hours for invoicing")

        factories.LoggedHoursFactory.create(
            service=service, hours=4, hours_for_invoicing=1, description="Worth less"
        )
        response = self.client.get(project.urls["detail"])
        self.assertContains(response, "2 entries with hours for invoicing")
        # Both directions, they don't cancel each other out
        self.assertContains(response, "(+1.0h,")
        self.assertContains(response, "-3.0h)")

        # The owner inspects the entries in a modal, with the hours spent
        # and the invoiced hours next to each other
        response = self.client.get(
            project.urls["hours_for_invoicing"],
            headers=MODAL,
        )
        self.assertContains(response, "Worth more")
        self.assertContains(response, "Worth less")
        self.assertNotContains(response, "Plain entry")
        self.assertContains(response, "+1.0h")
        self.assertContains(response, "-3.0h")
        self.assertContains(response, url.replace("&", "&amp;"))

    def test_xlsx_export_values_hours_for_invoicing(self):
        """The XLSX export values work with the invoiced hours"""
        service = factories.ServiceFactory.create(effort_rate=100)
        factories.LoggedHoursFactory.create(
            service=service, hours=1, hours_for_invoicing=3
        )
        self.client.force_login(service.project.owned_by)

        response = self.client.get("/logbook/hours/?export=xlsx")
        workbook = load_workbook(io.BytesIO(response.content))
        for sheet in ["by-service-and-user", "by-service-and-month"]:
            rows = list(workbook[sheet].values)
            self.assertEqual(
                rows[0][:5],
                ("Project", "Service", "Hourly rate", "Total hours", "Value"),
                sheet,
            )
            self.assertEqual(rows[1][3:5], (1, 300), sheet)
            self.assertEqual(rows[2][2:5], (100, 1, 300), sheet)

    def test_logged_cost_list(self):
        """Filter form smoke test"""
        cost = factories.LoggedCostFactory.create()
        service = factories.ServiceFactory.create()
        user = factories.UserFactory.create()
        self.client.force_login(user)

        code = check_code(self, "/logbook/costs/")
        code("")
        code("q=test")
        code("rendered_by=-1")
        code("rendered_by=" + str(user.pk))
        code("project=" + str(cost.service.project.pk))
        code("organization=" + str(cost.service.project.customer.pk))
        # code("expenses=on")
        code("date_from=2018-01-01")
        code("date_until=2018-01-01")
        code("service=" + str(service.pk))
        code("campaign=" + str(factories.CampaignFactory.create().pk))
        code(f"offer={factories.OfferFactory.create().pk}")
        code("offer=0")
        code("not_archived=1")
        code("export=xlsx")

    def test_autofill_field(self):
        """The hours and services fields are automatically filled in"""
        hours = factories.LoggedHoursFactory.create(
            # 1.95 hours are rounded up to 2.0; exactly two hours would become
            # 2.1 as soon as the test takes any time at all
            created_at=timezone.now() - dt.timedelta(hours=2, minutes=-3)
        )
        self.client.force_login(hours.rendered_by)

        response = self.client.get(
            hours.service.project.urls["createhours"],
            headers=MODAL,
        )
        self.assertContains(
            response,
            f'<option value="{hours.service_id}" selected>Any service</option>',
        )
        self.assertContains(response, 'value="2.0"')  # hours

        service = factories.ServiceFactory.create(
            project=hours.service.project, title="Bla"
        )
        response = self.client.get(
            hours.service.project.urls["createhours"]
            + f"?service={service.id}&description=blub",
            headers=MODAL,
        )

        self.assertContains(
            response, f'<option value="{service.id}" selected>Bla</option>'
        )
        self.assertContains(response, 'value="2.0"')  # hours
        self.assertContains(response, "blub")

    def test_no_autofill_hours(self):
        """The hours field isn't filled automatically when the gap is too large"""
        hours = factories.LoggedHoursFactory.create(
            created_at=timezone.now() - dt.timedelta(hours=20)
        )
        self.client.force_login(hours.rendered_by)

        response = self.client.get(
            hours.service.project.urls["createhours"],
            headers=MODAL,
        )
        self.assertContains(
            response,
            f'<option value="{hours.service_id}" selected>Any service</option>',
        )
        self.assertContains(
            response,
            '<input type="number" name="modal-hours" step="0.1" class="form-control" required id="id_modal-hours">',
            html=True,
        )

    def test_redirect(self):
        """The /logbook/ URL just redirects"""
        self.client.force_login(factories.UserFactory.create())
        self.assertRedirects(self.client.get("/logbook/"), "/logbook/hours/")

    def test_initialize_hours(self):
        """Hours can be initialized using query parameters too"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.get(
            project.urls["createhours"] + "?hours=1.5",
            headers=MODAL,
        )
        self.assertContains(response, 'value="1.5"')

    def test_copy_hours(self):
        """Hours can be copied"""
        hours = factories.LoggedHoursFactory.create()
        self.client.force_login(factories.UserFactory.create())

        response = self.client.get(
            hours.service.project.urls["createhours"] + "?copy=" + str(hours.pk),
            headers=MODAL,
        )
        self.assertContains(response, " selected>Any service</option>")

        response = self.client.get(
            hours.service.project.urls["createhours"] + "?copy=bla",
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)  # No crash

    def test_copy_cost(self):
        """Logged cost can be copied"""
        cost = factories.LoggedCostFactory.create()
        self.client.force_login(factories.UserFactory.create())

        response = self.client.get(
            cost.service.project.urls["createcost"] + "?copy=" + str(cost.pk),
            headers=MODAL,
        )
        self.assertContains(response, " selected>Any service</option>")

        response = self.client.get(
            cost.service.project.urls["createcost"] + "?copy=bla",
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)  # No crash

        response = self.client.get(
            cost.service.project.urls["createcost"] + "?copy=999999",
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)  # No crash

    def test_pre_form(self):
        """Test the project selection modal"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get("/logbook/hours/create/", headers=MODAL)
        self.assertContains(
            response,
            'data-autocomplete-url="{}?only_open=on"'.format(
                Project.urls["autocomplete"]
            ),
        )
        # The title says what the project is selected for
        self.assertContains(response, "Select project for logging hours")
        response = self.client.get("/logbook/costs/create/", headers=MODAL)
        self.assertContains(response, "Select project for logging costs")

        response = self.client.post(
            "/logbook/hours/create/",
            {"modal-project": project.pk},
            headers=MODAL,
        )
        # Do not fetch the redirect response because the HX-Modal
        # header value will be missing on the second request.
        self.assertRedirects(
            response, project.urls["createhours"], fetch_redirect_response=False
        )

        response = self.client.post(
            "/logbook/hours/create/?hours=3",
            {"modal-project": project.pk},
            headers=MODAL,
        )
        self.assertRedirects(
            response,
            "{}?hours=3".format(project.urls["createhours"]),
            fetch_redirect_response=False,
        )

        service = factories.ServiceFactory.create()
        response = self.client.post(
            "/logbook/hours/create/",
            {"modal-project": project.pk, "modal-service": service.pk},
            headers=MODAL,
        )
        self.assertRedirects(
            response,
            # NOT project.urls["createhours"]
            "{}?service={}".format(service.project.urls["createhours"], service.pk),
            fetch_redirect_response=False,
        )

        response = self.client.post("/logbook/hours/create/", {}, headers=MODAL)
        self.assertContains(response, "This field is required.")

    def test_cost_gte_third_party_costs(self):
        """Cost should hopefully be higher than third party costs"""
        service = factories.ServiceFactory.create()
        project = service.project
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["createcost"],
            {
                "modal-service": service.id,
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-cost": "10",
                "modal-third_party_costs": "11",
                "modal-description": "Anything",
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response, "Third party costs shouldn&#x27;t be higher than costs."
        )

        response = self.client.post(
            project.urls["createcost"],
            {
                "modal-service": service.id,
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-cost": "10",
                "modal-third_party_costs": "11",
                "modal-description": "Anything",
                WarningsForm.ignore_warnings_id: "third-party-costs-higher",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    @override_settings(FEATURES={FEATURES.FOREIGN_CURRENCIES: F.NEVER})
    def test_no_foreign_currencies(self):
        """Do not show expense currency and cost if no FOREIGN_CURRENCIES"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["createcost"], headers=MODAL)
        self.assertNotContains(response, "id_modal-expense_currency")
        self.assertNotContains(response, "id_modal-expense_cost")

    @travel("2019-12-31 12:00")
    def test_logbook_lock_monday(self):
        """Assert that the logbook locks on current monday..."""
        self.assertEqual(logbook_lock(), dt.date(2019, 12, 30))

    @travel("2020-01-02 12:00")
    def test_logbook_lock_first_of_year(self):
        """Assert that the logbook locks on the first day of the year"""
        self.assertEqual(logbook_lock(), dt.date(2020, 1, 1))

    def test_move_logbook_entry(self):
        """Move logbook entries except if it is archived"""
        service = factories.ServiceFactory.create()

        self.client.force_login(service.project.owned_by)

        hours = factories.LoggedHoursFactory.create(archived_at=timezone.now())
        response = self.client.get(hours.urls["move"], headers=MODAL)
        self.assertContains(response, "Cannot move archived logbook entries.")

        hours = factories.LoggedHoursFactory.create()
        hours.service.project.closed_on = dt.date.today()
        hours.service.project.save()

        response = self.client.get(hours.urls["move"], headers=MODAL)
        self.assertContains(response, "Cannot move logbook entries of closed projects.")

        response = self.client.post(
            hours.urls["move"],
            {"modal-service": service.pk},
            headers=MODAL,
        )
        # Once as django.contrib.messages message, once as validation error
        self.assertContains(
            response, "Cannot move logbook entries of closed projects.", 2
        )

        hours.service.project.closed_on = None
        hours.service.project.save()

        response = self.client.post(
            hours.urls["move"],
            {"modal-service": service.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        hours.refresh_from_db()
        self.assertEqual(hours.service, service)


@override_settings(FEATURES={FEATURES.PERSONNEL_ADMINISTRATION: F.USER})
class ChangesByOthersTest(TestCase):
    def test_changes_by_others_mail(self):
        """Personnel administration gets a weekly mail listing the logged hours
        others have logged, changed or deleted, as far as they affect the
        annual working time"""
        admin = factories.UserFactory.create(
            _features=[FEATURES.PERSONNEL_ADMINISTRATION]
        )
        colleague = factories.UserFactory.create()
        person = factories.UserFactory.create()
        monday = in_days(-dt.date.today().weekday())
        next_monday = monday + dt.timedelta(days=7)

        set_user_name(person)
        own = factories.LoggedHoursFactory.create(
            rendered_by=person, rendered_on=monday, description="Own work"
        )
        own.hours = 3
        own.save()
        changed = factories.LoggedHoursFactory.create(
            rendered_by=person, rendered_on=monday, description="Changed hours"
        )
        text_only = factories.LoggedHoursFactory.create(
            rendered_by=person, rendered_on=monday, description="Text only"
        )
        same_month = factories.LoggedHoursFactory.create(
            rendered_by=person,
            rendered_on=dt.date(2026, 5, 18),
            description="Same month",
        )
        other_month = factories.LoggedHoursFactory.create(
            rendered_by=person,
            rendered_on=dt.date(2026, 5, 18),
            description="Other month",
        )
        same_week = factories.LoggedHoursFactory.create(
            rendered_by=person,
            rendered_on=dt.date(2026, 4, 30),
            description="Same week",
        )
        deleted = factories.LoggedHoursFactory.create(
            rendered_by=person, rendered_on=monday, description="Deleted entry"
        )

        set_user_name(colleague)
        changed.hours = Decimal("2.5")
        changed.save()
        text_only.description = "Text only (edited)"
        text_only.hours_for_invoicing = 0
        text_only.save()
        same_month.rendered_on = dt.date(2026, 5, 4)
        same_month.save()
        other_month.rendered_on = dt.date(2026, 4, 30)
        other_month.save()
        # Another month, but the same week
        same_week.rendered_on = dt.date(2026, 5, 1)
        same_week.save()
        deleted.delete()
        factories.LoggedHoursFactory.create(
            rendered_by=person, rendered_on=monday, description="Logged for you"
        )

        changes_by_others_mails(today=monday + dt.timedelta(days=1))
        self.assertEqual(len(mail.outbox), 0)

        changes_by_others_mails(today=next_monday)
        self.assertEqual(len(mail.outbox), 1)
        [message] = mail.outbox
        self.assertEqual(message.to, [admin.email])
        body = message.body
        self.assertIn("Changed hours", body)
        self.assertIn("1.0h → 2.5h", body)
        self.assertIn("Deleted entry", body)
        self.assertIn("Logged for you", body)
        self.assertIn("18.05.2026 → 30.04.2026", body)
        self.assertNotIn("Own work", body)
        self.assertNotIn("Text only", body)
        self.assertNotIn("Same month", body)
        self.assertNotIn("Same week", body)

        # Nothing happened the week before
        mail.outbox.clear()
        changes_by_others_mails(today=monday)
        self.assertEqual(len(mail.outbox), 0)

    def test_changes_by_others_coalesced(self):
        """Changes of an entry by the same person in quick succession are one
        change, from the state before the first to the state after the last"""
        factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        colleague = factories.UserFactory.create()
        person = factories.UserFactory.create()
        next_monday = in_days(7 - dt.date.today().weekday())

        set_user_name(person)
        twice = factories.LoggedHoursFactory.create(
            rendered_by=person, description="Changed twice"
        )
        back = factories.LoggedHoursFactory.create(
            rendered_by=person, description="Changed back"
        )

        set_user_name(colleague)
        for value in [2, 3]:
            twice.hours = value
            twice.save()
        for value in [2, 1]:
            back.hours = value
            back.save()
        factories.LoggedHoursFactory.create(
            rendered_by=person, description="Logged and deleted"
        ).delete()
        logged = factories.LoggedHoursFactory.create(
            rendered_by=person, description="Logged and changed"
        )
        logged.hours = 4
        logged.save()

        changes_by_others_mails(today=next_monday)
        body = mail.outbox[0].body
        self.assertIn("1.0h → 3.0h", body)
        self.assertNotIn("1.0h → 2.0h", body)
        self.assertNotIn("Changed back", body)
        self.assertNotIn("Logged and deleted", body)
        self.assertEqual(body.count("Logged and changed"), 1)
        self.assertIn("4.0h: Logged and changed", body)

    def test_changes_by_others_deleted_since(self):
        """Entries others logged and which the person deleted since are
        marked, else they look as if they still counted"""
        factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        colleague = factories.UserFactory.create()
        person = factories.UserFactory.create()
        next_monday = in_days(7 - dt.date.today().weekday())

        set_user_name(colleague)
        entry = factories.LoggedHoursFactory.create(
            rendered_by=person, description="Logged for you"
        )
        factories.LoggedHoursFactory.create(
            rendered_by=person, description="Still there"
        )
        set_user_name(person)
        entry.delete()

        changes_by_others_mails(today=next_monday)
        [message] = mail.outbox
        self.assertIn("Logged for you", message.body)
        self.assertEqual(message.body.count("deleted since"), 1)
        self.assertIn("deleted since", html_mail(message))

    def test_warning_changing_hours_of_others(self):
        """Changing someone else's hours warns that personnel administration
        is informed, changing the description doesn't"""
        factories.UserFactory.create(_features=[FEATURES.PERSONNEL_ADMINISTRATION])
        hours = factories.LoggedHoursFactory.create()
        colleague = factories.UserFactory.create()
        self.client.force_login(colleague)
        data = {
            "modal-rendered_by": hours.rendered_by_id,
            "modal-rendered_on": hours.rendered_on.isoformat(),
            "modal-service": hours.service_id,
            "modal-hours": "1.0",
            "modal-hours_for_invoicing": "1.0",
            "modal-description": "Test 2",
        }
        headers = MODAL

        response = self.client.post(hours.urls["update"], data, headers=headers)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.post(
            hours.urls["update"],
            data | {"modal-hours": "2.0", "modal-hours_for_invoicing": "2.0"},
            headers=headers,
        )
        self.assertContains(response, "hours-of-others")
        self.assertContains(response, "personnel administration")

        response = self.client.post(
            hours.urls["update"],
            data
            | {
                "modal-hours": "2.0",
                "modal-hours_for_invoicing": "2.0",
                WarningsForm.ignore_warnings_id: "hours-of-others",
            },
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        # Logging hours for someone else
        response = self.client.post(
            hours.service.project.urls["createhours"],
            data,
            headers=headers,
        )
        self.assertContains(response, "hours-of-others")

        # Deleting asks for a confirmation mentioning it
        response = self.client.get(hours.urls["delete"], headers=MODAL)
        self.assertContains(response, "personnel administration")

        self.client.force_login(hours.rendered_by)
        response = self.client.get(hours.urls["delete"], headers=MODAL)
        self.assertNotContains(response, "personnel administration")
