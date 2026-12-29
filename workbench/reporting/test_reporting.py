import datetime as dt
from decimal import Decimal
from unittest import mock

from django.contrib.messages import get_messages
from django.test import RequestFactory, TestCase
from time_machine import travel

from workbench import factories
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.projects.models import Project
from workbench.reporting import key_data
from workbench.reporting.labor_costs import labor_costs_by_cost_center
from workbench.reporting.models import Accruals
from workbench.reporting.tasks import create_accruals_for_last_month
from workbench.reporting.third_party_costs import playing_bank
from workbench.reporting.views import DateRangeAndTeamFilterForm
from workbench.tools.testing import MODAL


class ReportingTest(TestCase):
    def test_period_ends_before_it_starts(self):
        """Reversed periods are refused, like in the API (their targets were
        negative)"""
        self.client.force_login(factories.UserFactory.create())
        for url in ["accepted-deals", "hours-per-type", "squeeze", "labor-costs"]:
            with self.subTest(url=url):
                response = self.client.get(
                    f"/report/{url}/?date_from=2026-12-31&date_until=2026-01-01"
                )
                self.assertRedirects(
                    response, f"/report/{url}/", fetch_redirect_response=False
                )

    def test_period_starts_later(self):
        """Only the start is given: the period ends on it at the earliest"""
        self.client.force_login(factories.UserFactory.create())
        for url in ["accepted-deals", "squeeze"]:
            with self.subTest(url=url):
                response = self.client.get(f"/report/{url}/?date_from=2999-01-05")
                self.assertContains(response, 'value="2999-01-05"', 2)

    def test_accruals(self):
        """Accrual calculation does not crash..."""
        obj = Accruals.objects.for_cutoff_date(dt.date.today())
        self.assertEqual(obj.accruals, Decimal("0.00"))
        self.assertEqual(str(obj), obj.cutoff_date.strftime("%d.%m.%Y"))

    def test_accruals_leave_out_internal_projects(self):
        """Accruals are based on projects and leave out internal ones, like
        the cash data API"""
        for type in [Project.ORDER, Project.INTERNAL]:
            project = factories.ProjectFactory.create(type=type)
            factories.InvoiceFactory.create(
                project=project,
                customer=project.customer,
                contact=project.contact,
                type=Invoice.FIXED,
                subtotal=100,
                status=Invoice.SENT,
                due_on=dt.date.today(),
            )
        self.assertEqual(Accruals.objects.accruals(dt.date.today()), -100)

    @travel("2026-12-02 12:00")
    def test_accruals_project_created_later(self):
        """Invoices dated before their project was created count in the
        accruals of their date"""
        project = factories.ProjectFactory.create()
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.DOWN_PAYMENT,
            invoiced_on=dt.date(2026, 11, 30),
            due_on=dt.date(2026, 12, 30),
            subtotal=100,
            status=Invoice.SENT,
        )
        self.assertEqual(Accruals.objects.accruals(dt.date(2026, 11, 30)), -100)

    @travel("2026-11-15 12:00")
    def test_accruals_change_between_months(self):
        """The gross margin of a month adds the change of the stored accruals:
        work invoiced before it's logged counts when it's logged, closing a
        project releases its accruals"""
        work = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(project=work, effort_rate=100)
        factories.InvoiceFactory.create(
            project=work,
            customer=work.customer,
            contact=work.contact,
            type=Invoice.FIXED,
            subtotal=10000,
            liable_to_vat=False,
            invoiced_on=dt.date(2026, 8, 15),
            due_on=dt.date(2026, 9, 15),
            status=Invoice.SENT,
        )
        factories.LoggedHoursFactory.create(
            service=service, hours=100, rendered_on=dt.date(2026, 9, 10)
        )
        closed = factories.ProjectFactory.create(closed_on=dt.date(2026, 10, 15))
        factories.InvoiceFactory.create(
            project=closed,
            customer=closed.customer,
            contact=closed.contact,
            type=Invoice.FIXED,
            subtotal=5000,
            liable_to_vat=False,
            invoiced_on=dt.date(2026, 9, 20),
            due_on=dt.date(2026, 10, 20),
            status=Invoice.SENT,
        )

        create_accruals_for_last_month()
        self.assertEqual(
            {
                obj.cutoff_date: obj.accruals
                for obj in Accruals.objects.filter(
                    cutoff_date__range=[dt.date(2026, 8, 1), dt.date(2026, 10, 31)]
                )
            },
            {
                dt.date(2026, 8, 31): -10000,
                dt.date(2026, 9, 30): -5000,
                dt.date(2026, 10, 31): 0,
            },
        )
        months = {
            row["month"]: (row["accruals"]["delta"], row["gross_margin"])
            for row in key_data.gross_margin_by_month([
                dt.date(2026, 8, 1),
                dt.date(2026, 11, 30),
            ])
        }
        self.assertEqual(months[2026, 8], (-10000, 0))
        self.assertEqual(months[2026, 9], (5000, 10000))
        self.assertEqual(months[2026, 10], (5000, 5000))

    def test_open_offers_total_without_projects_of_deals(self):
        """Offers of projects with open or accepted deals are in the funnel
        with their deal, the pipeline doesn't count them again; declined
        deals cover nothing"""
        counted, of_open, of_accepted = factories.OfferFactory.create_batch(3)
        Offer.objects.update(status=Offer.OFFERED, total_excl_tax=1000)
        factories.DealFactory.create(status=Deal.DECLINED, project=counted.project)
        factories.DealFactory.create(status=Deal.OPEN, project=of_open.project)
        factories.DealFactory.create(status=Deal.ACCEPTED, project=of_accepted.project)

        self.assertEqual(key_data.open_offers_total(), 1000)

    @travel("2026-12-07 12:00")
    def test_invoices_later_this_month_count_once(self):
        """A sent invoice dated later this month is in the month's gross
        margin, its projection isn't projected anymore in the month view;
        the forecast's projections still match up to today"""
        project = factories.ProjectFactory.create()
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=dt.date(2026, 12, 20), gross_margin=1000
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            subtotal=1000,
            status=Invoice.SENT,
            invoiced_on=dt.date(2026, 12, 20),
            due_on=dt.date(2027, 1, 19),
        )
        (december,) = [
            row
            for row in key_data.gross_margin_by_month([
                dt.date(2026, 12, 1),
                dt.date(2026, 12, 31),
            ])
            if row["month"] == (2026, 12)
        ]
        self.assertEqual(december["gross_margin"], 1000)
        self.assertFalse(december["projected_gross_margin"])
        self.assertEqual(
            key_data.projected_gross_margin()["monthly_overall"][2026, 12], 1000
        )

        # The chart stacks the same projections on top of the gross margin
        self.client.force_login(factories.UserFactory.create())
        chart = self.client.get("/report/key-data/").context["invoiced_corrected_chart"]
        gross_margin, projected = chart["bars"]
        self.assertTrue(gross_margin["path"])
        self.assertEqual(projected["path"], "")

    @travel("2026-11-10 12:00")
    def test_invoices_in_later_months_count_once(self):
        """Also invoices dated in a later month of the window are in that
        month's gross margin only, not projected again"""
        project = factories.ProjectFactory.create()
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=dt.date(2026, 12, 1), gross_margin=5000
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            subtotal=5000,
            status=Invoice.SENT,
            invoiced_on=dt.date(2026, 12, 1),
            due_on=dt.date(2026, 12, 31),
        )
        (december,) = [
            row
            for row in key_data.gross_margin_by_month([
                dt.date(2026, 11, 1),
                dt.date(2026, 12, 31),
            ])
            if row["month"] == (2026, 12)
        ]
        self.assertEqual(december["gross_margin"], 5000)
        self.assertFalse(december["projected_gross_margin"])

    @travel("2026-11-15 12:00")
    def test_accruals_of_past_windows_are_stored(self):
        """Windows ending before this month only use stored accruals, today's
        aren't computed"""
        with mock.patch.object(
            Accruals.objects, "accruals", side_effect=AssertionError
        ):
            key_data.accruals_by_month([dt.date(2025, 1, 1), dt.date(2025, 12, 31)])

    @travel("2026-11-15 12:00")
    def test_accruals_recomputed_for_the_key_data_window(self):
        """The task recomputes every month the key data shows (and the
        month-end before, the first delta's base), late changes to old data
        show in their own month"""
        project = factories.ProjectFactory.create()
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.DOWN_PAYMENT,
            subtotal=10000,
            liable_to_vat=False,
            invoiced_on=dt.date(2023, 6, 15),
            due_on=dt.date(2023, 7, 15),
            status=Invoice.SENT,
        )
        self.assertEqual(
            Accruals.objects.for_cutoff_date(dt.date(2024, 6, 30)).accruals, -10000
        )

        invoice.status = Invoice.CANCELED
        invoice.closed_on = dt.date(2026, 11, 15)
        invoice.payment_notice = "Cancelled"
        invoice.save()
        create_accruals_for_last_month()

        self.assertEqual(Accruals.objects.get(cutoff_date="2024-06-30").accruals, 0)
        self.assertEqual(
            min(Accruals.objects.values_list("cutoff_date", flat=True)),
            dt.date(2022, 12, 31),
        )

    def test_key_data_without_data(self):
        """The key data view doesn't crash without any data"""
        self.client.force_login(factories.UserFactory.create())
        self.assertEqual(self.client.get("/report/key-data/").status_code, 200)

    @travel("2026-03-15 12:00")
    def test_key_data_green_hours(self):
        """The key data sum up the green hours of each year, overdrawn
        projects count with the share of their budget"""
        green = factories.ServiceFactory.create(effort_hours=20)
        overdrawn = factories.ServiceFactory.create(effort_hours=10)
        for service, hours in [(green, 10), (overdrawn, 20)]:
            for month in [1, 2]:
                factories.LoggedHoursFactory.create(
                    service=service,
                    hours=hours / 2,
                    rendered_on=dt.date(2026, month, 1),
                )

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/report/key-data/")
        [(year, totals, months)] = list(response.context["green_hours"])
        self.assertEqual(year, 2026)
        self.assertEqual(len(months), 2)
        self.assertEqual(totals["total"], Decimal(30))
        self.assertAlmostEqual(totals["profitable"], Decimal(20))
        self.assertAlmostEqual(totals["overdrawn"], Decimal(10))
        self.assertEqual(totals["percentage"], 67)

    @travel("2027-01-03 12:00")
    def test_key_data_new_year(self):
        """The current year has its own row before anything happened in it"""
        self.client.force_login(factories.UserFactory.create())
        factories.InvoiceFactory.create(
            invoiced_on=dt.date(2026, 12, 10),
            due_on=dt.date(2026, 12, 31),
            subtotal=100,
            status=Invoice.SENT,
        )
        response = self.client.get("/report/key-data/")
        self.assertEqual(
            [row["year"] for row in response.context["gross_margin_by_years"]],
            [2026, 2027],
        )

    @travel("2026-07-01 12:00")
    def test_key_data_margin_per_fte_by_quarter(self):
        """Months without anything to show still belong to their quarter"""
        user = factories.UserFactory.create()
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2026, 1, 1))
        for month in range(2, 7):
            factories.InvoiceFactory.create(
                invoiced_on=dt.date(2026, month, 10),
                due_on=dt.date(2026, month, 28),
                subtotal=100,
                status=Invoice.SENT,
            )
        self.client.force_login(user)
        response = self.client.get("/report/key-data/")
        year = response.context["gross_margin_by_years"][-1]
        self.assertEqual(
            [round(value) for value in year["margin_per_fte_by_quarter"]],
            [200, 300, 0, 0],
        )

    @travel("2026-07-01 12:00")
    def test_key_data_projection_up_to_today(self):
        """The extrapolation and the planned gross margin only use what has
        happened so far, future-dated costs are shown in their month"""
        self.client.force_login(factories.UserFactory.create())
        service = factories.ServiceFactory.create()
        factories.InvoiceFactory.create(
            project=service.project,
            customer=service.project.customer,
            contact=service.project.contact,
            invoiced_on=dt.date(2026, 3, 10),
            due_on=dt.date(2026, 3, 31),
            subtotal=10000,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service,
            cost=1000,
            third_party_costs=1000,
            rendered_on=dt.date(2026, 12, 15),
        )
        response = self.client.get("/report/key-data/")
        projection = response.context["gross_margin_projection"]
        self.assertAlmostEqual(
            projection["gross_margin"], Decimal(10000) * Decimal("365.24") / 182, 2
        )
        self.assertEqual(projection["gross_margin_incl_projected"], 10000)
        self.assertEqual(
            response.context["gross_margin_by_years"][-1]["third_party_costs"], -1000
        )

        # Today counts, also on the first of the month
        factories.InvoiceFactory.create(
            invoiced_on=dt.date(2026, 7, 1),
            due_on=dt.date(2026, 7, 31),
            subtotal=100,
            status=Invoice.SENT,
        )
        response = self.client.get("/report/key-data/")
        self.assertEqual(
            response.context["gross_margin_projection"]["gross_margin_incl_projected"],
            10100,
        )

    @travel("2026-07-01 12:00")
    def test_key_data_projection(self):
        """The planned gross margin of the year is the gross margin so far
        and the projections which haven't been invoiced yet, not the
        extrapolation plus projections"""
        self.client.force_login(factories.UserFactory.create())
        factories.InvoiceFactory.create(
            invoiced_on=dt.date(2026, 1, 10),
            due_on=dt.date(2026, 1, 31),
            subtotal=400,
            status=Invoice.SENT,
        )
        factories.ProjectedInvoiceFactory.create(
            invoiced_on=dt.date(2026, 10, 15), gross_margin=1000
        )
        response = self.client.get("/report/key-data/")
        projection = response.context["gross_margin_projection"]
        self.assertAlmostEqual(
            projection["gross_margin"], Decimal(400) * Decimal("365.24") / 182, 2
        )
        self.assertEqual(projection["gross_margin_incl_projected"], 1400)

    @travel("2026-12-01 12:00")
    def test_key_data_projection_third_party_costs_after_last_invoice(self):
        """Third party costs logged after the last invoice have been deducted
        in their month already and are passed on with the next invoice: the
        forecast counts them with the next projection, the projected gross
        margin report doesn't (they don't make past projections overdue)"""
        self.client.force_login(factories.UserFactory.create())
        service = factories.ServiceFactory.create()
        project = service.project
        for invoiced_on, gross_margin in [
            (dt.date(2026, 9, 1), 1000),
            (dt.date(2026, 12, 15), 500),
        ]:
            factories.ProjectedInvoiceFactory.create(
                project=project, invoiced_on=invoiced_on, gross_margin=gross_margin
            )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            invoiced_on=dt.date(2026, 9, 1),
            due_on=dt.date(2026, 9, 30),
            subtotal=1000,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service,
            rendered_on=dt.date(2026, 11, 15),
            cost=300,
            third_party_costs=300,
        )

        response = self.client.get("/report/key-data/")
        projection = response.context["gross_margin_projection"]
        # 1000 - 300 so far, the next invoice passes the costs on: 500 + 300
        self.assertEqual(projection["gross_margin_incl_projected"], 1500)
        [december] = [
            month
            for year in response.context["gross_margin_by_years"]
            if year["year"] == 2026
            for month in year["months"]
            if month["month"] == (2026, 12)
        ]
        self.assertEqual(december["projected_gross_margin"], 800)

        self.assertEqual(
            dict(key_data.projected_gross_margin()["monthly_overall"]),
            {(2026, 12): 500},
        )

        # Invoiced beyond the projections, only the rest is still expected
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            invoiced_on=dt.date(2026, 11, 20),
            due_on=dt.date(2026, 12, 20),
            subtotal=600,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service,
            rendered_on=dt.date(2026, 11, 25),
            cost=300,
            third_party_costs=300,
        )
        # 1600 invoiced, the costs dated before the last invoice count
        # against the projections (1500 - 1300), those after it with the
        # next invoice: 1000 so far and 500 expected
        response = self.client.get("/report/key-data/")
        projection = response.context["gross_margin_projection"]
        self.assertEqual(projection["gross_margin_incl_projected"], 1500)
        self.assertEqual(
            dict(key_data.projected_gross_margin()["monthly_overall"]),
            {(2026, 12): 200},
        )

    @travel("2026-12-01 12:00")
    def test_key_data_projection_third_party_costs_without_invoice(self):
        """Third party costs logged before the first invoice or beyond the
        invoiced gross margin are counted with the next projection in full,
        internal projects' costs are overhead (never deducted, not added)"""
        self.client.force_login(factories.UserFactory.create())
        service = factories.ServiceFactory.create()
        internal = factories.ServiceFactory.create(
            project=factories.ProjectFactory.create(type=Project.INTERNAL)
        )
        for s in [service, internal]:
            factories.ProjectedInvoiceFactory.create(
                project=s.project, invoiced_on=dt.date(2026, 12, 15), gross_margin=5000
            )
            factories.LoggedCostFactory.create(
                service=s,
                rendered_on=dt.date(2026, 11, 15),
                cost=1000,
                third_party_costs=1000,
            )

        projection = self.client.get("/report/key-data/").context[
            "gross_margin_projection"
        ]
        # -1000 so far, the invoice: 5000 + 1000 passed on; internal: 5000
        self.assertEqual(projection["gross_margin_incl_projected"], 10000)

    @travel("2026-12-10 12:00")
    def test_invoiced_projections_of_internal_projects(self):
        """Internal projects' logged third party costs are overhead, they
        don't keep invoiced projections open"""
        service = factories.ServiceFactory.create(
            project=factories.ProjectFactory.create(type=Project.INTERNAL)
        )
        project = service.project
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=dt.date(2026, 12, 1), gross_margin=5000
        )
        factories.LoggedCostFactory.create(
            service=service,
            rendered_on=dt.date(2026, 11, 15),
            cost=1000,
            third_party_costs=1000,
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            invoiced_on=dt.date(2026, 12, 1),
            due_on=dt.date(2026, 12, 31),
            subtotal=5000,
            status=Invoice.SENT,
        )
        self.assertEqual(
            dict(key_data.projected_gross_margin(forecast=True)["monthly_overall"]),
            {},
        )

    @travel("2026-12-10 12:00")
    def test_key_data_projection_third_party_costs_with_overdue_projection(self):
        """Third party costs pending go with the next invoice, the oldest
        projection still planned, also when it's overdue (overdue
        projections stay in their month)"""
        service = factories.ServiceFactory.create()
        for day in [dt.date(2026, 11, 1), dt.date(2027, 1, 1)]:
            factories.ProjectedInvoiceFactory.create(
                project=service.project, invoiced_on=day, gross_margin=1000
            )
        factories.LoggedCostFactory.create(
            service=service,
            rendered_on=dt.date(2026, 12, 5),
            cost=300,
            third_party_costs=300,
        )
        self.assertEqual(
            dict(key_data.projected_gross_margin(forecast=True)["monthly_overall"]),
            {(2026, 11): 1300, (2027, 1): 1000},
        )

    @travel("2026-12-01 12:00")
    def test_key_data_projection_third_party_costs_after_invoiced_projections(self):
        """Third party costs logged after a project's projections have all
        been invoiced are forecast for this month, not a past one: the next
        invoice passes them on"""
        service = factories.ServiceFactory.create()
        project = service.project
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=dt.date(2026, 9, 1), gross_margin=1000
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            invoiced_on=dt.date(2026, 9, 1),
            due_on=dt.date(2026, 9, 30),
            subtotal=1000,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service,
            rendered_on=dt.date(2026, 11, 15),
            cost=300,
            third_party_costs=300,
        )
        self.assertEqual(
            dict(key_data.projected_gross_margin(forecast=True)["monthly_overall"]),
            {(2026, 12): 300},
        )

    @travel("2026-02-10 12:00")
    def test_key_data_projection_includes_overdue_projections(self):
        """Projections of last year which haven't been invoiced yet are
        planned for this year, projections of next year aren't"""
        self.client.force_login(factories.UserFactory.create())
        project = factories.ProjectFactory.create()
        for invoiced_on, gross_margin in [
            (dt.date(2025, 12, 15), 1000),
            (dt.date(2026, 6, 15), 2000),
            (dt.date(2027, 1, 15), 4000),
        ]:
            factories.ProjectedInvoiceFactory.create(
                project=project, invoiced_on=invoiced_on, gross_margin=gross_margin
            )
        response = self.client.get("/report/key-data/")
        projection = response.context["gross_margin_projection"]
        self.assertEqual(projection["gross_margin_incl_projected"], 3000)

    @travel("2026-11-27 12:00")
    def test_key_data_projection_future_dated_invoice(self):
        """Invoices dated in the future aren't invoiced yet: their projections
        stay planned"""
        self.client.force_login(factories.UserFactory.create())
        project = factories.ProjectFactory.create()
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=dt.date(2026, 12, 15), gross_margin=1000
        )

        def planned():
            response = self.client.get("/report/key-data/")
            projection = response.context["gross_margin_projection"]
            return projection["gross_margin_incl_projected"]

        self.assertEqual(planned(), 1000)
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            invoiced_on=dt.date(2026, 12, 1),
            due_on=dt.date(2026, 12, 31),
            subtotal=1000,
            status=Invoice.SENT,
        )
        self.assertEqual(planned(), 1000)

    def test_malformed_parameters(self):
        """Empty dates fall back to the default period, IDs which aren't
        numbers are a 404"""
        self.client.force_login(factories.UserFactory.create())
        for url in [
            "/report/squeeze/",
            "/report/accepted-deals/",
            "/report/labor-costs/",
            "/report/green-hours/",
            "/report/logging/",
        ]:
            with self.subTest(url=url):
                response = self.client.get(f"{url}?date_from=&date_until=")
                self.assertEqual(response.status_code, 200)

        for parameter in ["project", "cost_center"]:
            for value in ["abc", "99999999999999999999"]:
                with self.subTest(parameter=parameter, value=value):
                    response = self.client.get(
                        f"/report/labor-costs/?{parameter}={value}"
                    )
                    self.assertEqual(response.status_code, 404)

    def test_labor_costs(self):
        """The labor costs report does a few things"""
        user1 = factories.EmploymentFactory.create().user
        user2 = factories.EmploymentFactory.create(
            hourly_labor_costs=100, green_hours_target=75
        ).user

        service = factories.ServiceFactory.create()

        factories.LoggedHoursFactory.create(service=service, rendered_by=user1)
        factories.LoggedHoursFactory.create(service=service, rendered_by=user2)
        factories.LoggedCostFactory.create(
            service=service, third_party_costs=10, cost=15
        )

        self.client.force_login(user1)
        response = self.client.get("/report/labor-costs/")
        self.assertEqual(response.status_code, 200)

        response = self.client.get(f"/report/labor-costs/?project={service.project_id}")
        self.assertEqual(response.status_code, 200)

        response = self.client.get(
            f"/report/labor-costs/?cost_center={factories.CostCenterFactory.create().pk}"
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.get("/report/labor-costs/?users=all")
        self.assertEqual(response.status_code, 200)

        year = dt.date.today().year
        lc = labor_costs_by_cost_center([dt.date(year, 1, 1), dt.date(year, 12, 31)])
        lcp = lc["cost_centers"][0]["projects"]

        self.assertEqual(len(lcp), 1)
        self.assertAlmostEqual(lcp[0]["costs"], Decimal(100))
        self.assertAlmostEqual(
            lcp[0]["costs_with_green_hours_target"], Decimal("133.3333333")
        )
        self.assertEqual(lcp[0]["hours"], 2)
        self.assertEqual(lcp[0]["hours_with_rate_undefined"], 1)

        self.assertEqual(lcp[0]["third_party_costs"], Decimal(10))
        self.assertEqual(lcp[0]["revenue"], Decimal(115))

    def test_teams_filter(self):
        """Filtering by teams and individuals"""
        rf = RequestFactory()
        req = rf.get("/")

        user1 = factories.UserFactory.create()
        user2 = factories.UserFactory.create()
        team = factories.TeamFactory.create()
        team.members.add(user1)

        form = DateRangeAndTeamFilterForm({"team": team.id}, request=req)
        self.assertTrue(form.is_valid())
        self.assertEqual(set(form.users()), {user1})

        form = DateRangeAndTeamFilterForm({"team": -user2.id}, request=req)
        self.assertTrue(form.is_valid())
        self.assertEqual(set(form.users()), {user2})

    def test_teams_filter_anonymized_users(self):
        """Anonymized users aren't listed, except when filtering by them"""
        req = RequestFactory().get("/")
        anonymized = factories.UserFactory.create(
            is_active=False, anonymized_on=dt.date.today()
        )
        inactive = factories.UserFactory.create(is_active=False)

        def users(form):
            return {
                value
                for _group, choices in form.fields["team"].choices[1:]
                for value, _label in choices
            }

        form = DateRangeAndTeamFilterForm({}, request=req)
        self.assertIn(-inactive.id, users(form))
        self.assertNotIn(-anonymized.id, users(form))

        form = DateRangeAndTeamFilterForm({"team": -anonymized.id}, request=req)
        self.assertTrue(form.is_valid())
        self.assertEqual(set(form.users()), {anonymized})

    def test_projected_gross_margin_skips_empty_projections(self):
        """Projections of zero don't keep the open amount from older ones"""
        project = factories.ProjectFactory.create()
        for month, gross_margin in [(1, 500), (2, 0), (3, 300)]:
            factories.ProjectedInvoiceFactory.create(
                project=project,
                invoiced_on=dt.date(2026, month, 15),
                gross_margin=gross_margin,
            )

        (data,) = key_data.projected_gross_margin(
            Project.objects.filter(pk=project.pk)
        )["projects"]
        self.assertEqual(data["monthly"], {(2026, 1): 500, (2026, 3): 300})

    def test_third_party_costs_of_internal_projects(self):
        """Logged third party costs of internal projects are overhead, key
        data leaves them out like accruals and the cash data"""
        internal = factories.ProjectFactory.create(type=Project.INTERNAL)
        cost = factories.LoggedCostFactory.create(
            service=factories.ServiceFactory.create(project=internal),
            cost=500,
            third_party_costs=500,
            rendered_on=dt.date(2026, 3, 10),
            description="Office chairs",
        )

        costs = key_data.third_party_costs_by_month([
            dt.date(2026, 1, 1),
            dt.date(2026, 12, 31),
        ])
        self.assertEqual({month: total for month, total in costs.items() if total}, {})

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/report/key-data/third-party-costs/2026.3/")
        self.assertNotContains(response, cost.description)

    def test_key_data_details_invalid_month(self):
        """Months which don't exist aren't found"""
        self.client.force_login(factories.UserFactory.create())
        for url in [
            "/report/key-data/gross-profit/2026.13/",
            "/report/key-data/third-party-costs/2026.0/",
            "/report/key-data/gross-profit/0000.01/",
            "/report/key-data/third-party-costs/0000.01/",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_reports_far_away_periods(self):
        """Periods have to be between the dates the API accepts, dates far
        away are mistakes and crash computations"""
        self.client.force_login(factories.UserFactory.create())
        for url in ["/report/squeeze/", "/report/accepted-deals/"]:
            with self.subTest(url=url):
                response = self.client.get(
                    f"{url}?date_from=2026-01-01&date_until=9999-12-31"
                )
                self.assertRedirects(response, url, fetch_redirect_response=False)
                self.assertIn(
                    "Dates have to be between 1900-01-01 and 2999-12-31.",
                    [m.message for m in get_messages(response.wsgi_request)],
                )

    def test_third_party_costs_by_month_are_deducted_once(self):
        """A project's third party costs are deducted once: the larger of
        those on invoices and the logged ones, like in squeeze"""
        project = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(project=project)
        factories.LoggedCostFactory.create(
            service=service,
            cost=600,
            third_party_costs=600,
            rendered_on=dt.date(2026, 3, 10),
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            subtotal=1000,
            third_party_costs=600,
            status=Invoice.SENT,
            invoiced_on=dt.date(2026, 4, 1),
            due_on=dt.date(2026, 4, 30),
        )
        factories.LoggedCostFactory.create(
            service=service,
            cost=100,
            third_party_costs=100,
            rendered_on=dt.date(2026, 5, 10),
        )

        # Down payments may be the only invoices with third party costs
        recurring = factories.ProjectFactory.create()
        factories.InvoiceFactory.create(
            project=recurring,
            customer=recurring.customer,
            contact=recurring.contact,
            type=Invoice.DOWN_PAYMENT,
            subtotal=1000,
            third_party_costs=300,
            status=Invoice.SENT,
            invoiced_on=dt.date(2026, 6, 1),
            due_on=dt.date(2026, 6, 30),
        )

        costs = key_data.third_party_costs_by_month([
            dt.date(2026, 1, 1),
            dt.date(2026, 12, 31),
        ])
        self.assertEqual(
            {month: total for month, total in costs.items() if total},
            {(2026, 3): -600, (2026, 5): -100, (2026, 6): -300},
        )

    def test_playing_bank(self):
        """Third party costs passed on to customers count down payments and
        the final invoice once, offered ones only on budgeted services"""
        project = factories.ProjectFactory.create()
        for type in [Invoice.DOWN_PAYMENT, Invoice.FIXED]:
            factories.InvoiceFactory.create(
                project=project,
                customer=project.customer,
                contact=project.contact,
                type=type,
                subtotal=1000,
                third_party_costs=600,
                status=Invoice.SENT,
                due_on=dt.date.today(),
            )
        factories.ServiceFactory.create(project=project, third_party_costs=500)
        factories.ServiceFactory.create(
            project=project, third_party_costs=200, is_optional=True
        )

        (row,) = playing_bank(Project.objects.all())["projects"]
        self.assertEqual(row["invoiced"], 600)
        self.assertEqual(row["offered"], 500)

    def test_labor_costs_revenue_and_title(self):
        """The revenue values logged work with the invoiced hours, labor
        costs with the time spent; the modals name the period"""
        user = factories.EmploymentFactory.create(
            date_from=dt.date(2020, 1, 1), hourly_labor_costs=100, green_hours_target=75
        ).user
        service = factories.ServiceFactory.create(effort_rate=150, effort_type="Any")
        factories.LoggedHoursFactory.create(
            service=service,
            rendered_by=user,
            rendered_on=dt.date(2026, 3, 10),
            hours=1,
            hours_for_invoicing=2,
        )

        lc = labor_costs_by_cost_center([dt.date(2026, 3, 1), dt.date(2026, 3, 31)])
        (row,) = lc["cost_centers"][0]["projects"]
        self.assertEqual(row["costs"], 100)
        self.assertEqual(row["revenue"], 300)

        self.client.force_login(user)
        response = self.client.get(
            "/report/labor-costs/?users=all&date_from=2026-03-01&date_until=2026-03-31",
            headers=MODAL,
        )
        self.assertContains(response, "01.03.2026 – 31.03.2026")

    def test_hours_per_customer_links_keep_the_period(self):
        """The logbook behind a figure lists the report's period, not all time"""
        hours = factories.LoggedHoursFactory.create(rendered_on=dt.date(2026, 3, 2))
        self.client.force_login(hours.rendered_by)
        response = self.client.get(
            "/report/hours-per-customer/?date_from=2026-03-01&date_until=2026-03-31"
        )
        period = "date_from=2026-03-01&amp;date_until=2026-03-31"
        organization = hours.service.project.customer_id
        user = hours.rendered_by_id
        for query in [
            f"?organization={organization}&amp;{period}",
            f"?organization={organization}&amp;rendered_by={user}&amp;{period}",
            f"?rendered_by={user}&amp;{period}",
        ]:
            self.assertContains(response, f'href="/logbook/hours/{query}"')
