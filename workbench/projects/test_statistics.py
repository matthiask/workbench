import datetime as dt
import io
import re
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from django.utils.translation import override
from openpyxl import load_workbook
from time_machine import travel

from workbench import factories
from workbench.accounts.models import SpecialistField
from workbench.invoices.models import Invoice
from workbench.offers.models import Offer
from workbench.projects.models import InternalType, InternalTypeUser, Project
from workbench.projects.reporting import (
    hours_per_customer,
    hours_per_type,
    hours_per_type_distribution,
)
from workbench.reporting import green_hours, project_budget_statistics
from workbench.reporting.models import Accruals
from workbench.tools.formats import Z1, Z2
from workbench.tools.testing import MODAL, check_code
from workbench.tools.validation import in_days


class StatisticsTest(TestCase):
    def test_logged_hours_per_effort_type_and_rate(self):
        """Logged hours are grouped by effort type and hourly rate, for
        projects and campaigns"""
        campaign = factories.CampaignFactory.create()
        project = factories.ProjectFactory.create(campaign=campaign)
        for effort_type, rate, hours in [
            ("Programming", 180, 3),
            ("Programming", 180, 2),
            ("Consulting", 180, 1),
            ("Design", 150, 4),
        ]:
            factories.LoggedHoursFactory.create(
                service=factories.ServiceFactory.create(
                    project=project, effort_type=effort_type, effort_rate=rate
                ),
                hours=hours,
            )
        expected = [
            ("Consulting", Decimal("180.00"), Decimal("1.0")),
            ("Programming", Decimal("180.00"), Decimal("5.0")),
            ("Design", Decimal("150.00"), Decimal("4.0")),
        ]
        self.assertEqual(project.grouped_services["logged_hours_per_effort"], expected)
        self.assertEqual(list(campaign.logged_hours_per_effort), expected)

        self.client.force_login(project.owned_by)
        response = self.client.get(project.urls["statistics"])
        self.assertContains(response, "Consulting")

    def test_view(self):
        """Hit a few reporting views"""
        self.client.force_login(factories.UserFactory.create())

        response = self.client.get("/report/hours-per-customer/")
        self.assertContains(response, "Hours per customer")

        response = self.client.get("/report/hours-per-customer/?date_from=bla")
        self.assertRedirects(response, "/report/hours-per-customer/")

        response = self.client.get("/report/hours-per-type/")
        self.assertContains(response, "Hours per type")

    @travel("2026-12-04 12:00")
    def test_hours_per_type_not_more_than_ten_years_back(self):
        """Users are anonymized ten years after they left, their internal
        types go: hours per type doesn't go back further, like squeeze"""
        self.client.force_login(factories.UserFactory.create(language="en"))

        response = self.client.get("/report/hours-per-type/?date_from=2016-12-04")
        self.assertEqual(response.status_code, 200)
        response = self.client.get(
            "/report/hours-per-type/?date_from=2016-12-03&date_until=2016-12-31",
            follow=True,
        )
        self.assertContains(response, "Hours per type go back to 04.12.2016")

        response = self.client.get("/api/reports/hours-per-type/?since=2016-12-04")
        self.assertEqual(response.status_code, 200)
        response = self.client.get("/api/reports/hours-per-type/?since=2016-12-03")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["query", "filters", "since"]
        )

    def test_some_project_budget_statistics_view(self):
        """Project budget statistics filter form smoke test"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        factories.ProjectFactory.create()
        factories.ProjectFactory.create(closed_on=dt.date.today())

        response = self.client.get("/report/project-budget-statistics/")
        self.assertContains(response, "Project budget statistics")

        code = check_code(self, "/report/project-budget-statistics/")
        code("owned_by=-1")
        code("owned_by=0")
        code(f"owned_by={user.pk}")
        code("owned_by=bla", 302)

        code("closed_during_the_last_year=on")
        code("internal=on")
        code("export=xlsx")

    def test_project_budget_statistics_xlsx_without_projects(self):
        """The export is a file also when nothing matches"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/report/project-budget-statistics/?export=xlsx")
        rows = load_workbook(io.BytesIO(response.content)).active.iter_rows(
            values_only=True
        )
        self.assertGreater(len(next(rows)), 5)

    def test_project_budget_statistics_xlsx_headers(self):
        """Every column of the project budget statistics XLSX has a header"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get("/report/project-budget-statistics/?export=xlsx")
        header, *rows = load_workbook(io.BytesIO(response.content)).active.iter_rows(
            values_only=True
        )
        self.assertTrue(rows)
        for row in rows:
            for value, title in zip(row, header, strict=False):
                if value not in {None, ""}:
                    self.assertTrue(title, row)

    def test_budget_chart(self):
        """The project page shows the cumulative logbook value, the invoiced
        total and the accepted offers per week"""
        from django.utils.translation import activate, deactivate_all

        from workbench.projects.charts import budget_chart

        activate("en")
        self.addCleanup(deactivate_all)
        project = factories.ProjectFactory.create()
        self.assertIsNone(budget_chart(project))

        offer = factories.OfferFactory.create(
            project=project, status=factories.Offer.ACCEPTED, closed_on=in_days(-14)
        )
        service = factories.ServiceFactory.create(
            project=project, offer=offer, effort_rate=100, effort_hours=10
        )
        offer.save()
        factories.LoggedHoursFactory.create(
            service=service, rendered_on=in_days(-14), hours=2
        )
        factories.LoggedHoursFactory.create(
            service=service, rendered_on=in_days(-7), hours=3, hours_for_invoicing=4
        )
        factories.LoggedCostFactory.create(service=service, cost=50)
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=factories.Invoice.SENT,
            subtotal=300,
        )

        chart = budget_chart(project)
        self.assertEqual(
            [item["label"] for item in chart["legend"]],
            ["logbook", "invoiced", "accepted offers"],
        )
        first, *_weeks, last = chart["columns"]
        # Calendar weeks in the language of the page
        self.assertRegex(first["title"], r"^CW\d+\n")
        with override("de"):
            self.assertRegex(budget_chart(project)["columns"][0]["title"], r"^KW\d+\n")
        self.assertIn("logbook: 200.00", first["title"])
        self.assertIn("accepted offers: 1’000.00", first["title"])
        # Invoiced hours, not the time spent, and the logged costs
        self.assertIn("logbook: 650.00", last["title"])
        self.assertIn("invoiced: 300.00", last["title"])

        self.client.force_login(project.owned_by)
        response = self.client.get(project.get_absolute_url())
        self.assertContains(response, "Logbook, invoiced and accepted offers")

    def test_budget_retainer_and_other_offers(self):
        """Accepted budget retainers and other accepted offers are added up, on
        the project page like in the reports"""
        from django.utils.translation import activate, deactivate_all

        from workbench.projects.charts import budget_chart

        activate("en")
        self.addCleanup(deactivate_all)
        project = factories.ProjectFactory.create()
        retainer = factories.OfferFactory.create(
            project=project,
            status=factories.Offer.ACCEPTED,
            closed_on=in_days(-14),
            is_budget_retainer=True,
        )
        factories.ServiceFactory.create(
            project=project, offer=retainer, effort_rate=100, effort_hours=100
        )
        retainer.save()
        offer = factories.OfferFactory.create(
            project=project, status=factories.Offer.ACCEPTED, closed_on=in_days(-14)
        )
        service = factories.ServiceFactory.create(
            project=project, offer=offer, effort_rate=100, effort_hours=40
        )
        offer.save()
        factories.ServiceFactory.create(
            project=project, effort_rate=100, effort_hours=120
        )
        factories.LoggedHoursFactory.create(service=service, hours=2)
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=16000, invoiced_on=in_days(30)
        )

        chart = budget_chart(project)
        self.assertIn("accepted offers: 14’000.00", chart["columns"][-1]["title"])

        self.client.force_login(project.owned_by)
        response = self.client.get(project.get_absolute_url())
        self.assertContains(response, "Projected invoices exceed the accepted offer")
        self.assertContains(response, "accepted offers gross margin: 14’000.00")
        self.assertNotContains(response, "third party costs")

    def test_budget_retainment(self):
        """Only services without offer release the retained budget, not the
        services of other offers"""
        project = factories.ProjectFactory.create()
        for cost, status, retainer in [
            (5000, factories.Offer.ACCEPTED, True),
            (20000, factories.Offer.ACCEPTED, False),
            (40000, factories.Offer.OFFERED, False),
        ]:
            offer = factories.OfferFactory.create(
                project=project, status=status, is_budget_retainer=retainer
            )
            factories.ServiceFactory.create(project=project, offer=offer, cost=cost)
            offer.save()
        factories.ServiceFactory.create(project=project, cost=3000)

        gs = project.grouped_services
        self.assertEqual(gs["budget_retainer_total"], 5000)
        self.assertEqual(gs["released_service_cost"], 3000)
        self.assertEqual(gs["budget_retainment"], 2000)

    def test_surcharge(self):
        """Hours for invoicing above the hours use up the budget too, the
        progress bars show them separately"""
        service = factories.ServiceFactory.create(effort_rate=100, effort_hours=10)
        other = factories.ServiceFactory.create(project=service.project)
        factories.LoggedHoursFactory.create(service=service, hours=3)
        factories.LoggedHoursFactory.create(
            service=service, hours=2, hours_for_invoicing=4
        )
        # Lower hours for invoicing don't reduce the progress
        factories.LoggedHoursFactory.create(
            service=other, hours=2, hours_for_invoicing=1
        )

        project = service.project
        gs = project.grouped_services
        self.assertEqual(gs["logged_hours"], 7)
        self.assertEqual(gs["surcharge"], 2)
        [(_offer, offer_data)] = gs["offers"]
        self.assertEqual(offer_data["surcharge"], 2)
        self.assertEqual([row["surcharge"] for row in offer_data["services"]], [2, 0])

        self.client.force_login(project.owned_by)
        response = self.client.get(project.get_absolute_url())
        # Project and offer, the other service has no service hours
        self.assertContains(
            response, 'title="7.0h + 2.0h surcharges of 10.0h (90%)"', 2
        )
        self.assertContains(
            response, 'title="5.0h + 2.0h surcharges of 10.0h (70%)"', 1
        )

        response = self.client.get("/projects/")
        self.assertContains(response, 'title="7.0h + 2.0h surcharges of 10.0h (90%)"')

        response = self.client.get(
            project.urls["createhours"],
            headers=MODAL,
        )
        self.assertEqual(
            response.context["form"].progress_on_selectable_services[service.id],
            {"service_hours": 10.0, "logged_hours": 5.0, "surcharge": 2.0},
        )

    def test_projected_gross_margin_view(self):
        user = factories.UserFactory.create()
        self.client.force_login(user)

        project = factories.ProjectFactory.create()

        response = self.client.get("/report/projected-gross-margin/")
        self.assertContains(response, "Projected gross margin")
        self.assertIsNone(response.context["chart"])

        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=in_days(-40), gross_margin=300
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=in_days(40), gross_margin=1000
        )
        response = self.client.get("/report/projected-gross-margin/")
        [past, *_months, future] = response.context["chart"]["columns"]
        self.assertIn("overdue: 300.00", past["title"])
        self.assertIn("projected gross margin: 1’000.00", future["title"])

    def test_not_archived_hours_grouped_services_green_hours_hpc(self):
        """Test a scenario"""
        service1 = factories.ServiceFactory.create(effort_rate=180, effort_type="Any")
        service2 = factories.ServiceFactory.create(project=service1.project)

        project = Project.objects.get()
        self.assertEqual(
            project.not_archived_total, {"total": Z2, "hours_rate_undefined": Z1}
        )

        factories.LoggedHoursFactory.create(service=service1, hours=10)
        factories.LoggedHoursFactory.create(service=service2, hours=20)
        factories.LoggedCostFactory.create(
            service=service1, cost=0, third_party_costs=0
        )

        project = Project.objects.get()
        self.assertEqual(
            project.not_archived_total,
            {"total": Decimal("1800.00"), "hours_rate_undefined": Decimal("20.00")},
        )

        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=factories.Invoice.SERVICES,
            invoiced_on=in_days(0),
            status=Invoice.SENT,
        )
        invoice.create_services_from_logbook(project.services.all())

        project = Project.objects.get()
        self.assertEqual(
            project.not_archived_total, {"total": Z2, "hours_rate_undefined": Z1}
        )

        hours = factories.LoggedHoursFactory.create(service=service1, hours=10)
        project = Project.objects.get()
        self.assertEqual(
            project.not_archived_total,
            {"total": Decimal("1800.00"), "hours_rate_undefined": Z1},
        )

        self.assertEqual(project.project_invoices_total_excl_tax, Decimal("1800.00"))

        grouped = project.grouped_services
        self.assertEqual(len(grouped["offers"]), 1)
        self.assertIs(grouped["offers"][0][0], None)  # Offer is None
        self.assertEqual(grouped["logged_hours"], Decimal(40))
        self.assertEqual(grouped["service_hours"], 0)
        self.assertEqual(grouped["total_logged_cost"], Decimal(3600))
        self.assertEqual(grouped["total_service_cost"], 0)
        self.assertEqual(grouped["total_logged_hours_rate_undefined"], Decimal(20))
        self.assertEqual(grouped["total_service_hours_rate_undefined"], 0)

        today = dt.date.today()
        date_range = [dt.date(today.year, 1, 1), dt.date(today.year, 12, 31)]

        hpc = hours_per_customer(date_range)
        self.assertEqual(hpc["organizations"][0]["total_hours"], Decimal(40))
        self.assertEqual(len(hpc["organizations"]), 1)
        self.assertEqual(len(hpc["users"]), 3)

        hpc = hours_per_customer(date_range, users=[hours.rendered_by])
        self.assertEqual(hpc["organizations"][0]["total_hours"], Decimal(10))
        self.assertEqual(len(hpc["organizations"]), 1)
        self.assertEqual(len(hpc["users"]), 1)

        stats = project_budget_statistics.project_budget_statistics(
            Project.objects.all()
        )
        self.assertEqual(
            stats["statistics"],
            [
                {
                    "project": project,
                    "logbook": Decimal("3600.000"),
                    "cost": Decimal("0.00"),
                    "effort_cost": Decimal("3600.000"),
                    "time_cost": Decimal("3600.000"),
                    "effort_hours_with_rate_undefined": Decimal("20.0"),
                    "third_party_costs": Decimal("0.00"),
                    "sold": Decimal("0.00"),
                    "accepted": Decimal("0.00"),
                    "discount": Decimal("0.00"),
                    "invoiced": Decimal("1800.00"),
                    "transferred": Decimal("0.00"),
                    "hours": Decimal("40.0"),
                    "service_hours": Decimal("0.0"),
                    "delta": Decimal("1800.000"),
                    "projected_gross_margin": Decimal("0.00"),
                    "projected_gross_margin_on_cutoff_date": Decimal("0.00"),
                }
            ],
        )
        self.assertEqual(stats["overall"]["delta_positive"], Decimal("1800.00"))
        self.assertEqual(stats["overall"]["delta_negative"], Decimal("0.00"))

    def test_project_budget_statistics_delta_splits(self):
        """Work not invoiced yet beyond the offer and in planned invoicing"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        service = factories.ServiceFactory.create(
            project=project,
            offer=offer,
            effort_type="Any",
            effort_rate=100,
            effort_hours=10,
        )
        offer.save()
        factories.LoggedHoursFactory.create(service=service, hours=15)
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(400)
        )

        # Not invoiced third party costs without any planned invoicing
        unplanned = factories.ServiceFactory.create()
        factories.LoggedCostFactory.create(
            service=unplanned, cost=100, third_party_costs=100
        )

        overall = project_budget_statistics.project_budget_statistics([
            project,
            unplanned.project,
        ])["overall"]
        self.assertEqual(overall["delta_positive"], 1600)
        self.assertEqual(overall["delta_beyond_offer"], 500)
        self.assertEqual(overall["delta_planned"], 400)

    def test_project_budget_statistics_delta_splits_dont_overlap(self):
        """Work beyond the offer covered by planned invoicing only counts as
        planned, e.g. when additional work has been agreed"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        service = factories.ServiceFactory.create(
            project=project,
            offer=offer,
            effort_type="Any",
            effort_rate=100,
            effort_hours=10,
        )
        offer.save()
        factories.LoggedHoursFactory.create(service=service, hours=13)
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            subtotal=1000,
            status=Invoice.SENT,
            due_on=in_days(15),
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(1300)
        )

        overall = project_budget_statistics.project_budget_statistics([project])[
            "overall"
        ]
        self.assertEqual(overall["delta_positive"], 300)
        self.assertEqual(overall["delta_planned"], 300)
        self.assertEqual(overall["delta_beyond_offer"], 0)

    def test_project_budget_statistics_planned_on_cutoff_date(self):
        """Invoices after the cutoff date don't use up the planned invoicing
        of work which hadn't been invoiced on the cutoff date"""
        project = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(
            project=project, effort_type="Any", effort_rate=100
        )
        factories.LoggedHoursFactory.create(
            service=service, hours=10, rendered_on=in_days(-30)
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, gross_margin=Decimal(1000), invoiced_on=in_days(-20)
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            invoiced_on=in_days(-10),
            subtotal=1000,
            status=Invoice.SENT,
        )

        overall = project_budget_statistics.project_budget_statistics(
            [project], cutoff_date=in_days(-15)
        )["overall"]
        self.assertEqual(overall["delta_positive"], 1000)
        self.assertEqual(overall["delta_planned"], 1000)

    def test_project_budget_statistics_planned_third_party_costs(self):
        """Third party costs logged after the last invoice are passed on with
        the next invoice: they count as planned"""
        project = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(
            project=project, effort_type="Any", effort_rate=100
        )
        factories.LoggedHoursFactory.create(
            service=service, hours=15, rendered_on=in_days(-30)
        )
        for days, gross_margin in [(-20, 1000), (20, 500)]:
            factories.ProjectedInvoiceFactory.create(
                project=project,
                gross_margin=Decimal(gross_margin),
                invoiced_on=in_days(days),
            )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            invoiced_on=in_days(-20),
            subtotal=1000,
            status=Invoice.SENT,
        )
        factories.LoggedCostFactory.create(
            service=service, rendered_on=in_days(-5), cost=300, third_party_costs=300
        )

        overall = project_budget_statistics.project_budget_statistics([project])[
            "overall"
        ]
        # 1500 + 300 logged, 1000 invoiced
        self.assertEqual(overall["delta_positive"], 800)
        # 500 projected and the costs passed on with it
        self.assertEqual(overall["delta_planned"], 800)

    def test_project_budget_statistics_negative_projections(self):
        """Negative projections don't make the planned part negative"""
        service = factories.ServiceFactory.create(effort_type="Any", effort_rate=100)
        factories.LoggedHoursFactory.create(service=service, hours=10)
        factories.ProjectedInvoiceFactory.create(
            project=service.project, gross_margin=Decimal(-500)
        )

        overall = project_budget_statistics.project_budget_statistics([
            service.project
        ])["overall"]
        self.assertEqual(overall["delta_positive"], 1000)
        self.assertEqual(overall["delta_planned"], 0)

    def create_projects(self):
        p_internal = factories.ProjectFactory.create(type=Project.INTERNAL)
        p_maintenance = factories.ProjectFactory.create(type=Project.MAINTENANCE)
        p_order = factories.ProjectFactory.create(type=Project.ORDER)

        s_internal = factories.ServiceFactory.create(project=p_internal)
        s_maintenance = factories.ServiceFactory.create(project=p_maintenance)
        s_order = factories.ServiceFactory.create(project=p_order, effort_hours=20)

        factories.LoggedHoursFactory.create(
            service=s_internal, hours=10, rendered_on=dt.date(2019, 1, 1)
        )
        factories.LoggedHoursFactory.create(
            service=s_maintenance, hours=20, rendered_on=dt.date(2019, 1, 1)
        )
        factories.LoggedHoursFactory.create(
            service=s_order, hours=5, rendered_on=dt.date(2019, 1, 1)
        )
        factories.LoggedHoursFactory.create(
            service=s_order, hours=25, rendered_on=dt.date(2019, 2, 1)
        )
        factories.LoggedHoursFactory.create(
            service=s_order, hours=10, rendered_on=dt.date(2019, 3, 1)
        )

        factories.LoggedHoursFactory.create(
            service=s_order, hours=10, rendered_on=dt.date(2018, 12, 1)
        )
        factories.LoggedHoursFactory.create(
            service=s_order, hours=10, rendered_on=dt.date(2019, 4, 1)
        )

    def test_green_hours_percentage_rounded(self):
        """Percentages are rounded like in the other reports"""
        service = factories.ServiceFactory.create(effort_hours=2)
        factories.LoggedHoursFactory.create(service=service, hours=3)
        self.client.force_login(factories.UserFactory.create())
        self.assertNotContains(self.client.get("/report/green-hours/"), "66%")

    def test_planning_vs_logbook_nothing_planned(self):
        """Without planned hours there's no ratio"""
        hours = factories.LoggedHoursFactory.create(hours=3)
        self.client.force_login(hours.rendered_by)
        response = self.client.get("/report/planning-vs-logbook/")
        self.assertContains(response, "<strong>–%</strong>")

    def test_green_hours(self):
        """Green hours report incl. filtering and overall stats"""
        self.create_projects()
        p_green = factories.ProjectFactory.create(type=Project.ORDER)
        s_green = factories.ServiceFactory.create(project=p_green, effort_hours=20)
        factories.LoggedHoursFactory.create(
            service=s_green, hours=10, rendered_on=dt.date(2019, 1, 1)
        )

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/report/green-hours/")
        self.assertEqual(response.status_code, 200)
        response = self.client.get(
            f"/report/green-hours/?team={factories.TeamFactory.create().pk}"
        )
        self.assertEqual(response.status_code, 200)

        gh = green_hours.green_hours([dt.date(2019, 1, 1), dt.date(2019, 3, 31)])
        overall = gh[-1]
        self.assertEqual(overall[0], 0)
        self.assertEqual(overall[1]["total"], Decimal(80))
        self.assertEqual(overall[1]["maintenance"], Decimal(20))
        self.assertAlmostEqual(overall[1]["profitable"], Decimal("23.33333333"))
        self.assertAlmostEqual(overall[1]["overdrawn"], Decimal("26.66666666"))
        self.assertAlmostEqual(overall[1]["percentage"], Decimal("54.16666666"))

        gh = green_hours.green_hours_by_month()
        self.assertEqual(len(gh), 5)
        self.assertAlmostEqual(gh[-1]["profitable"], Decimal(10) / 3)
        self.assertAlmostEqual(gh[-1]["overdrawn"], Decimal(10) * 2 / 3)
        self.assertEqual(gh[-1]["internal"], Decimal(0))
        self.assertEqual(gh[-1]["maintenance"], Decimal(0))
        self.assertEqual(gh[-1]["total"], Decimal(10))
        self.assertAlmostEqual(gh[-1]["percentage"], Decimal(33))

        self.client.force_login(p_green.owned_by)
        # Also run the FTE code branch
        p_green.owned_by.employments.create(
            percentage=50, vacation_weeks=5, date_from=dt.date(2010, 1, 1)
        )

        # More branches
        invoice = factories.InvoiceFactory.create(
            subtotal=100, third_party_costs=10, status=factories.Invoice.SENT
        )
        Accruals.objects.for_cutoff_date(dt.date.today())
        factories.LoggedCostFactory.create(description="ASDF", third_party_costs=1)

        self.assertEqual(self.client.get("/report/key-data/").status_code, 200)

        month = dt.date.today().strftime("%Y.%m")
        response = self.client.get("/report/key-data/gross-profit/%s/" % month)
        self.assertContains(response, invoice.title)

        response = self.client.get("/report/key-data/third-party-costs/%s/" % month)
        self.assertContains(response, invoice.title)
        self.assertContains(response, "ASDF")
        # print(response, response.content.decode("utf-8"))

    def test_statistics(self):
        """The project statistics modal does not crash"""
        hours = factories.LoggedHoursFactory.create()
        self.client.force_login(hours.rendered_by)
        response = self.client.get(hours.service.project.urls["statistics"])
        self.assertEqual(response.status_code, 200)

        response = self.client.get(
            hours.service.project.urls["cost_by_month_and_service_xlsx"]
        )
        self.assertEqual(response.status_code, 200)

    def test_statistics_not_archived(self):
        """The statistics show the hours for invoicing and the costs which
        haven't been invoiced yet per service, offer and project"""
        offer = factories.OfferFactory.create()
        project = offer.project
        service = factories.ServiceFactory.create(project=project, offer=offer)
        without_offer = factories.ServiceFactory.create(project=project)
        factories.LoggedHoursFactory.create(
            service=service, hours=2, hours_for_invoicing=3
        )
        factories.LoggedHoursFactory.create(
            service=service, hours=20, archived_at=timezone.now()
        )
        factories.LoggedHoursFactory.create(service=without_offer, hours=4)
        factories.LoggedCostFactory.create(service=without_offer, cost=150)
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["statistics"])
        content = re.sub(r"\s+", " ", response.content.decode())
        self.assertIn("Not assigned to an invoice", content)
        for query, hours in [
            (f"project={project.pk}", "7.0h"),
            (f"project={project.pk}&amp;offer={offer.pk}", "3.0h"),
            (f"project={project.pk}&amp;offer=0", "4.0h"),
            (f"service={service.pk}", "3.0h"),
            (f"service={without_offer.pk}", "4.0h"),
        ]:
            self.assertIn(f'?{query}&amp;not_archived=1" >{hours}</a>', content)
        self.assertEqual(content.count(">+150.00</a>"), 3)

        # Rows and offers with not archived entries for the live filter
        self.assertIn('id="only-not-archived"', content)
        self.assertEqual(content.count("data-not-archived"), 4)

    def test_cost_by_month_uses_hours_for_invoicing(self):
        """Work is valued with the hours for invoicing, the time spent otherwise"""
        service = factories.ServiceFactory.create(effort_rate=100)
        factories.LoggedHoursFactory.create(
            service=service, hours=2, hours_for_invoicing=3
        )
        factories.LoggedHoursFactory.create(service=service, hours=1)
        self.client.force_login(service.project.owned_by)

        response = self.client.get(
            service.project.urls["cost_by_month_and_service_xlsx"]
        )
        rows = list(
            load_workbook(io.BytesIO(response.content)).active.iter_rows(
                values_only=True
            )
        )
        project_row = next(row for row in rows if row[0] == str(service.project))
        self.assertEqual(project_row[1], 400)
        service_row = next(row for row in rows if row[2] == str(service))
        self.assertEqual(service_row[3], 400)

    def test_cost_by_month_without_declined_offers(self):
        """Declined offers are left out unless work has been logged on them"""
        project = factories.ProjectFactory.create()
        accepted = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        declined = factories.OfferFactory.create(project=project, status=Offer.DECLINED)
        delivered = factories.OfferFactory.create(
            project=project, status=Offer.DECLINED
        )
        factories.ServiceFactory.create(
            project=project, offer=accepted, title="Concept"
        )
        factories.ServiceFactory.create(
            project=project, offer=declined, title="Unwanted"
        )
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(
                project=project, offer=delivered, title="Delivered anyway"
            )
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["cost_by_month_and_service_xlsx"])
        cells = {
            str(cell.value)
            for row in load_workbook(io.BytesIO(response.content)).active.iter_rows()
            for cell in row
            if cell.value is not None
        }
        self.assertTrue(any("Concept" in cell for cell in cells))
        self.assertTrue(any("Delivered anyway" in cell for cell in cells))
        self.assertFalse(any("Unwanted" in cell for cell in cells))

    def test_cost_by_month_lists_all_budgeted_services(self):
        """Services without offer are listed without logged work too, the rows
        add up to the budget of their group"""
        project = factories.ProjectFactory.create()
        for title, rate in [("Design", 100), ("Support", 200)]:
            service = factories.ServiceFactory.create(
                project=project,
                title=title,
                effort_type="Any",
                effort_rate=rate,
                effort_hours=1,
            )
        self.client.force_login(project.owned_by)

        def rows():
            response = self.client.get(project.urls["cost_by_month_and_service_xlsx"])
            sheet = load_workbook(io.BytesIO(response.content)).active
            return list(sheet.iter_rows(min_row=7, values_only=True))

        self.assertEqual([row[-2] for row in rows()][:3], [300, 100, 200])
        factories.LoggedHoursFactory.create(service=service, hours=1)
        self.assertEqual([row[-2] for row in rows()][:3], [300, 100, 200])

    def test_cost_by_month_invoiced(self):
        """Invoiced counts sent and paid invoices, all lines of a service and
        services without offer"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, status=Offer.ACCEPTED)
        offered = factories.ServiceFactory.create(
            project=project,
            offer=offer,
            title="Concept",
            effort_rate=100,
            effort_type="Consulting",
            effort_hours=10,
        )
        extra = factories.ServiceFactory.create(
            project=project, title="Extra", effort_rate=100, effort_type="Consulting"
        )
        for service, hours, status in [
            (offered, 5, Invoice.CANCELED),
            (offered, 2, Invoice.SENT),
            (offered, 3, Invoice.SENT),
            (extra, 1, Invoice.SENT),
        ]:
            invoice = factories.InvoiceFactory.create(
                project=project,
                customer=project.customer,
                contact=project.contact,
                type=Invoice.SERVICES,
                status=status,
                invoiced_on=in_days(-1),
                due_on=in_days(15),
                payment_notice="Wrong" if status == Invoice.CANCELED else "",
            )
            invoice.services.create(
                project_service=service,
                title=service.title,
                effort_type="Consulting",
                effort_rate=100,
                effort_hours=hours,
            )
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["cost_by_month_and_service_xlsx"])
        rows = list(
            load_workbook(io.BytesIO(response.content)).active.iter_rows(
                values_only=True
            )
        )
        project_row = next(row for row in rows if row[0] == str(project))
        offer_row = next(row for row in rows if row[0] == str(offer))
        offered_row = next(row for row in rows if row[2] == str(offered))
        extra_row = next(row for row in rows if row[2] == str(extra))
        self.assertEqual(project_row[-1], 600)
        self.assertEqual(offer_row[-1], 500)
        self.assertEqual(offered_row[-1], 500)
        self.assertEqual(extra_row[-1], 100)

    def test_cost_by_month_figures(self):
        """The project's figures and labels are those of the project page:
        budgeted work and costs before discounts, optional services left
        out, the total invoiced with all invoices"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, discount=50)
        offered = factories.ServiceFactory.create(
            project=project,
            offer=offer,
            title="Concept",
            effort_rate=100,
            effort_type="Consulting",
            effort_hours=5,
        )
        offer.save()
        optional = factories.ServiceFactory.create(
            project=project, offer=offer, title="Option", cost=300, is_optional=True
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.FIXED,
            subtotal=1000,
            status=Invoice.SENT,
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["cost_by_month_and_service_xlsx"])
        rows = list(
            load_workbook(io.BytesIO(response.content)).active.iter_rows(
                values_only=True
            )
        )
        self.assertEqual(
            [cell for cell in rows[1] if cell],
            [
                "Logged work and costs",
                "Logged work and costs",
                "Budgeted work and costs",
                "Invoiced excl. tax",
            ],
        )
        project_row = next(row for row in rows if row[0] == str(project))
        offer_row = next(row for row in rows if row[0] == str(offer))
        offered_row = next(row for row in rows if row[2] == str(offered))
        optional_row = next(row for row in rows if row[2] == str(optional))
        self.assertEqual(project_row[-2:], (500, 1000))
        self.assertEqual(offer_row[-2], 500)
        self.assertEqual(offered_row[-2], 500)
        self.assertEqual(optional_row[-2], "-")

    def test_cost_by_month_budget_retainer(self):
        """Services without offer release a budget retainer's budget, the
        project's budget counts it once and adds only what goes beyond"""
        project = factories.ProjectFactory.create()
        retainer = factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, is_budget_retainer=True
        )
        factories.ServiceFactory.create(project=project, offer=retainer, cost=10000)
        retainer.save()
        factories.ServiceFactory.create(project=project, cost=4000)
        self.client.force_login(project.owned_by)

        def budgeted():
            response = self.client.get(project.urls["cost_by_month_and_service_xlsx"])
            rows = load_workbook(io.BytesIO(response.content)).active.iter_rows(
                values_only=True
            )
            return next(row for row in rows if row[0] == str(project))[-2]

        self.assertEqual(budgeted(), 10000)
        factories.ServiceFactory.create(project=project, cost=7000)
        self.assertEqual(budgeted(), 11000)

    def test_third_party_costs_at_a_past_cutoff_date(self):
        """Third party costs which have been invoiced after the cutoff date
        weren't invoiced yet at the cutoff date, nor are those on invoices in
        preparation"""
        service = factories.ServiceFactory.create()
        project = service.project
        factories.LoggedCostFactory.create(
            service=service,
            cost=500,
            third_party_costs=400,
            rendered_on=in_days(-30),
        )
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
            invoiced_on=in_days(-5),
        )
        invoice.create_services_from_logbook([service])

        def third_party_costs(cutoff_date):
            [row] = project_budget_statistics.project_budget_statistics(
                [project], cutoff_date=cutoff_date
            )["statistics"]
            return row["third_party_costs"]

        self.assertEqual(third_party_costs(in_days(-10)), 400)
        self.assertEqual(third_party_costs(None), 400)

        invoice.status = Invoice.SENT
        invoice.due_on = in_days(25)
        invoice.save()
        self.assertEqual(third_party_costs(in_days(-10)), 400)
        self.assertEqual(third_party_costs(None), 0)

    def test_hours_per_type_target_values(self):
        """Target values of internal types are the user's own percentage,
        else the type's default, 0 if not assigned; external is the rest"""
        admin = InternalType.objects.create(name="Admin", percentage=20)
        sales = InternalType.objects.create(name="Sales", percentage=10)
        user = factories.UserFactory.create()
        InternalTypeUser.objects.create(user=user, internal_type=admin)
        InternalTypeUser.objects.create(user=user, internal_type=sales, _percentage=5)
        other = factories.UserFactory.create()
        factories.LoggedHoursFactory.create(rendered_by=user, hours=3)
        factories.LoggedHoursFactory.create(
            rendered_by=user,
            hours=1,
            service=factories.ServiceFactory.create(
                project=factories.ProjectFactory.create(
                    type=Project.INTERNAL, internal_type=admin
                )
            ),
        )
        factories.LoggedHoursFactory.create(rendered_by=other, hours=2)

        stats = hours_per_type((in_days(-1), in_days(1)))
        rows = {
            row["user"]: [(t["expected"], t["reached"]) for t in row["hours_per_type"]]
            for row in stats["users"]
        }
        self.assertEqual(rows[user], [(75, 75), (20, 25), (5, 0)])
        self.assertEqual(rows[other], [(100, 100), (0, 0), (0, 0)])
        self.assertEqual(stats["total"], {"internal": 1, "external": 5, "total": 6})
        # Over all: the target values weighted with each user's hours, what
        # the shares would be if everyone reached their targets
        self.assertEqual(
            [round(row["expected"], 2) for row in stats["overall"]],
            [Decimal("83.33"), Decimal("13.33"), Decimal("3.33")],
        )

        # The totals link to the same hours, the logbook can't filter teams
        self.assertNotIn("rendered_by", stats["logbook_url"])
        period = (in_days(-1), in_days(1))
        stats = hours_per_type(period, users=[user])
        for url in [stats["logbook_url"], stats["overall"][0]["url"]]:
            self.assertIn(f"rendered_by={user.pk}", url)
        stats = hours_per_type(period, users=[user, other])
        self.assertIsNone(stats["logbook_url"])
        self.assertIsNone(stats["overall"][0]["url"])
        team = factories.TeamFactory.create()
        team.members.add(user, other)
        self.client.force_login(user)
        response = self.client.get(f"/report/hours-per-type/?team={team.pk}")
        self.assertContains(response, "6.0h")
        self.assertNotContains(response, "None")

    def test_hours_per_type_distribution(self):
        """The internal types' share of the team's FTE per specialist field,
        in percent of the whole team; people without field are "<unknown>" """
        admin = InternalType.objects.create(name="Admin", percentage=20)
        field = SpecialistField.objects.create(name="Development")
        user = factories.UserFactory.create(specialist_field=field)
        InternalTypeUser.objects.create(user=user, internal_type=admin)
        factories.EmploymentFactory.create(user=user, date_from=dt.date(2020, 1, 1))
        factories.EmploymentFactory.create(
            user=factories.UserFactory.create(),
            date_from=dt.date(2020, 1, 1),
            percentage=50,
        )
        with override("en"):
            header, *rows = hours_per_type_distribution(2026)
        self.assertEqual(header[1:3], ["External", "Admin"])
        self.assertEqual(
            rows,
            [
                ["Development", Decimal("53.33"), Decimal("13.33"), Decimal("66.67")],
                ["<unknown>", Decimal("33.33"), Decimal("0.00"), Decimal("33.33")],
                [rows[-1][0], Decimal("86.67"), Decimal("13.33"), Decimal("100.00")],
            ],
        )

    def test_hours_per_type_distribution_labels(self):
        """The labels of the distribution are in the language of the
        report, not partly German"""
        factories.EmploymentFactory.create(date_from=dt.date(2020, 1, 1))
        with override("en"):
            table = hours_per_type_distribution(2026)
        self.assertNotIn("Fachbereich", table[0])
        self.assertNotIn("Gesamtes Team", table[-1])

    def test_hours_per_type_distribution_without_employments(self):
        """A year without employments gives an empty table, no crash"""
        table = hours_per_type_distribution(2026)
        self.assertEqual(len(table), 2)

    def test_budget_chart_per_month(self):
        """Projects longer than half a year are charted per month, from the
        first entry until today, cumulatively"""
        from workbench.projects.charts import budget_chart

        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(
            project=project,
            status=factories.Offer.ACCEPTED,
            closed_on=dt.date(2026, 1, 15),
        )
        service = factories.ServiceFactory.create(
            project=project, offer=offer, effort_rate=100, effort_hours=10
        )
        offer.save()
        factories.LoggedHoursFactory.create(
            service=service, rendered_on=dt.date(2026, 1, 20), hours=2
        )
        factories.LoggedHoursFactory.create(
            service=service, rendered_on=dt.date(2026, 4, 30), hours=3
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=factories.Invoice.SENT,
            invoiced_on=dt.date(2026, 3, 1),
            subtotal=500,
        )

        with override("en"):
            chart = budget_chart(project, today=dt.date(2026, 8, 15))
        self.assertEqual(
            [column["title"] for column in chart["columns"]],
            [
                f"{month}\nlogbook: {logbook}\ninvoiced: {invoiced}"
                "\naccepted offers: 1’000.00"
                for month, logbook, invoiced in [
                    ("Jan 26", "200.00", "0.00"),
                    ("Feb 26", "200.00", "0.00"),
                    ("Mar 26", "200.00", "500.00"),
                    ("Apr 26", "500.00", "500.00"),
                    ("May 26", "500.00", "500.00"),
                    ("Jun 26", "500.00", "500.00"),
                    ("Jul 26", "500.00", "500.00"),
                    ("Aug 26", "500.00", "500.00"),
                ]
            ],
        )
