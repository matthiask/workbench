import datetime as dt
import re
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.test import RequestFactory, TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import deactivate_all, override
from openpyxl import load_workbook
from time_machine import travel

from workbench import factories
from workbench.accounts.models import User
from workbench.awt.models import Absence, Holiday
from workbench.offers.models import Offer
from workbench.planning import reporting
from workbench.planning.forms import MilestoneForm, PlannedWorkSearchForm
from workbench.planning.models import (
    PLANNED_HOURS,
    WEEKS_AHEAD,
    ExternalWork,
    Milestone,
    PlannedWork,
)
from workbench.planning.xlsx import PlanningXLSXDocument
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, messages
from workbench.tools.validation import in_days, monday


date_range = [in_days(-14), in_days(400)]


class PlanningTest(TestCase):
    def test_project_selection_titles(self):
        """The dialogs choosing a project say what the project is for"""
        self.client.force_login(factories.UserFactory.create())
        for url, title in [
            ("/planning/milestone/create/", "Select project for the milestone"),
            ("/planning/work/create/", "Select project for planned work"),
            ("/planning/externalwork/create/", "Select project for external work"),
        ]:
            response = self.client.get(url, headers=MODAL)
            self.assertContains(response, title)
            self.assertNotContains(response, "logging hours")

    def setUp(self):
        deactivate_all()

    def test_detail_pages_redirect_to_the_project_planning(self):
        """Planned work, milestones and external work only have dialogs, the
        links of the API and of wb open the project's planning"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        project = pw.project
        milestone = factories.MilestoneFactory.create(project=project, date=monday())
        ew = ExternalWork.objects.create(
            project=project,
            provided_by=factories.OrganizationFactory.create(),
            created_by=project.owned_by,
            title="Printing",
            weeks=[monday()],
        )
        self.client.force_login(project.owned_by)
        for obj in [pw, milestone, ew]:
            with self.subTest(model=obj._meta.model_name):
                response = self.client.get(obj.get_absolute_url())
                self.assertRedirects(
                    response, project.urls["planning"], fetch_redirect_response=False
                )
                response = self.client.get(obj.get_absolute_url(), headers=MODAL)
                self.assertEqual(response.status_code, 200)

    def test_no_monday(self):
        """Non-mondays are rejected from PlannedWork.weeks"""
        pw = factories.PlannedWorkFactory.create(weeks=[dt.date(2020, 6, 21)])

        msg = ["Only mondays allowed, but field contains 21.06.2020."]

        with self.assertRaises(ValidationError) as cm:
            pw.clean_fields(exclude=["weeks"])
        self.assertEqual(list(cm.exception), msg)

        pw.weeks = [dt.date(2020, 6, 22)]
        pw.full_clean()  # Does not raise
        self.assertEqual(pw.pretty_from_until, "22.06.2020 – 28.06.2020")

    def test_reporting_smoke(self):
        """Smoke test the planned work report"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])

        factories.EmploymentFactory.create(user=pw.user, date_from=dt.date(2020, 1, 1))
        service = factories.ServiceFactory.create(project=pw.project)
        factories.LoggedHoursFactory.create(rendered_by=pw.user, service=service)
        factories.AbsenceFactory.create(user=pw.user)

        report = reporting.user_planning(pw.user, date_range)
        self.assertAlmostEqual(sum(report["by_week"]), Decimal(28))
        self.assertEqual(len(report["projects_offers"]), 1)

        report = reporting.project_planning(pw.project)
        self.assertAlmostEqual(sum(report["by_week"]), Decimal(28))
        self.assertEqual(len(report["projects_offers"]), 1)

        team = factories.TeamFactory.create()
        team.members.add(pw.user)
        report = reporting.team_planning(team, date_range)
        self.assertAlmostEqual(sum(report["by_week"]), Decimal(28))
        self.assertEqual(len(report["projects_offers"]), 1)

        pw2 = factories.PlannedWorkFactory.create(
            project=pw.project,
            user=pw.user,
            weeks=[monday()],
        )
        report = reporting.user_planning(pw.user, date_range)
        self.assertAlmostEqual(sum(report["by_week"]), Decimal(48))
        self.assertEqual(len(report["projects_offers"]), 1)

        work_list = report["projects_offers"][0]["offers"][0]["work_list"]
        self.assertEqual(len(work_list), 2)
        self.assertEqual(work_list[0]["work"]["id"], pw2.id)
        self.assertEqual(work_list[1]["work"]["id"], pw.id)

        report = reporting.planning_vs_logbook(date_range, users=User.objects.all())
        self.assertAlmostEqual(report["logged"], Decimal("1.0"))
        self.assertAlmostEqual(report["planned"], Decimal("40.0"))
        # Exactly one customer
        (c,) = report["per_customer"]
        self.assertEqual(len(c["per_week"]), 1)

    def test_delete_after_this_week_milestones(self):
        """Deleting planned work deletes its future milestones left empty"""
        project = factories.ProjectFactory.create()
        this_week = monday()
        next_week = this_week + dt.timedelta(days=7)

        def milestone(date):
            return factories.MilestoneFactory.create(project=project, date=date)

        emptied = milestone(next_week)
        still_used = milestone(next_week)
        current = milestone(this_week + dt.timedelta(days=6))
        unused = milestone(next_week)
        external = milestone(next_week)
        ExternalWork.objects.create(
            project=project,
            milestone=external,
            provided_by=factories.OrganizationFactory.create(),
            created_by=project.owned_by,
            title="Printing",
            weeks=[next_week],
        )
        for m in [emptied, still_used, current, external]:
            factories.PlannedWorkFactory.create(
                project=project, milestone=m, weeks=[next_week]
            )
        kept = factories.PlannedWorkFactory.create(
            project=project, milestone=still_used, weeks=[this_week]
        )

        project.planned_work.exclude(pk=kept.pk).delete_after_this_week()

        self.assertEqual(
            set(project.milestones.all()), {still_used, current, unused, external}
        )

        project.external_work.all().delete_after_this_week()
        self.assertEqual(set(project.milestones.all()), {still_used, current, unused})

    def test_deleting_work_deletes_emptied_milestones(self):
        """Deleting planned work (also by moving it to another project) or
        external work deletes its future milestones left without work"""
        project = factories.ProjectFactory.create()
        next_week = monday() + dt.timedelta(days=7)
        self.client.force_login(project.owned_by)

        def work(*, past=False):
            milestone = factories.MilestoneFactory.create(
                project=project, date=monday() if past else next_week
            )
            return factories.PlannedWorkFactory.create(
                project=project, milestone=milestone, weeks=[monday()]
            )

        deleted = work()
        response = self.client.post(deleted.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(project.milestones.filter(pk=deleted.milestone_id).exists())

        past = work(past=True)
        past.delete()
        self.assertTrue(project.milestones.filter(pk=past.milestone_id).exists())

        batch = work()
        moved = work()
        url = project.urls["planning_batch_update"]
        response = self.client.post(
            url, {"work": [batch.pk], "move_by_weeks": 0, "delete": "on"}, headers=MODAL
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        response = self.client.post(
            url,
            {
                "work": [moved.pk],
                "move_by_weeks": 0,
                "project": factories.ProjectFactory.create().pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(list(project.milestones.all()), [past.milestone])

        ew = ExternalWork.objects.create(
            project=project,
            milestone=factories.MilestoneFactory.create(
                project=project, date=next_week
            ),
            provided_by=factories.OrganizationFactory.create(),
            created_by=project.owned_by,
            title="Printing",
            weeks=[next_week],
        )
        ew.delete()
        self.assertEqual(list(project.milestones.all()), [past.milestone])

    def test_milestone_phase_after_date(self):
        """The phase of a milestone doesn't start after the milestone"""
        milestone = factories.MilestoneFactory.create(
            date=in_days(10), phase_starts_on=in_days(11)
        )
        with self.assertRaises(ValidationError) as cm:
            milestone.full_clean()
        self.assertEqual(list(cm.exception.message_dict), ["phase_starts_on"])

        milestone.phase_starts_on = milestone.date
        milestone.full_clean()

    def test_milestone_color(self):
        """The milestone color overrides the service type color of its work"""
        milestone = factories.MilestoneFactory.create(
            date=monday() + dt.timedelta(days=3), color="#123456"
        )
        pw = factories.PlannedWorkFactory.create(
            project=milestone.project, milestone=milestone, weeks=[monday()]
        )
        other = factories.PlannedWorkFactory.create(
            project=milestone.project, user=pw.user, weeks=[monday()]
        )

        report = reporting.project_planning(milestone.project)
        (project,) = report["projects_offers"]
        (ms,) = project["project"]["milestones"]
        (offer,) = project["offers"]
        colors = {
            entry["work"]["id"]: entry["work"]["color"]
            for entry in ms["work_list"] + offer["work_list"]
        }
        self.assertEqual(colors[pw.id], "#123456")
        self.assertEqual(colors[other.id], "")
        self.assertEqual(project["project"]["milestones"][0]["color"], "#123456")

    def test_work_below_milestones(self):
        """Work belonging to a milestone is shown below it, the rest is
        grouped by offer"""
        milestone = factories.MilestoneFactory.create(date=in_days(10))
        project = milestone.project
        offer = factories.OfferFactory.create(
            project=project, status=Offer.ACCEPTED, offered_on=in_days(-10)
        )
        pw = factories.PlannedWorkFactory.create(
            project=project,
            offer=offer,
            milestone=milestone,
            weeks=[monday()],
            planned_hours=10,
        )
        other = factories.PlannedWorkFactory.create(
            project=project,
            offer=offer,
            user=pw.user,
            weeks=[monday() + dt.timedelta(days=7)],
            planned_hours=5,
        )
        ew = ExternalWork.objects.create(
            project=project,
            milestone=milestone,
            provided_by=factories.OrganizationFactory.create(),
            created_by=pw.user,
            title="Printing",
            weeks=[monday()],
        )

        (record,) = reporting.project_planning(project)["projects_offers"]
        (ms,) = record["project"]["milestones"]
        self.assertEqual([wl["work"]["id"] for wl in ms["work_list"]], [pw.id])
        self.assertEqual([e["id"] for e in ms["external_work"]], [ew.id])
        self.assertEqual(ms["work_list"][0]["work"]["offer"]["title"], offer.title)
        self.assertIn("absences", ms["work_list"][0])

        (offer_record,) = record["offers"]
        self.assertEqual(
            [wl["work"]["id"] for wl in offer_record["work_list"]], [other.id]
        )
        self.assertEqual(offer_record["offer"]["planned_hours"], 5)
        self.assertEqual(record["project"]["planned_hours"], 15)
        self.assertIsNone(record["external_work"])

        # The Gantt chart lists the work below its milestone as well
        self.client.force_login(pw.user)
        response = self.client.get(
            reverse("projects_project_planning_gantt_xlsx", kwargs={"pk": project.pk})
        )
        ws = load_workbook(BytesIO(response.content))["Gantt Chart"]
        self.assertEqual(
            [row[1] for row in ws.iter_rows(min_row=3, max_col=2, values_only=True)],
            [milestone.title, pw.title, ew.title, other.title],
        )

        # The version for customers has neither hours nor people nor capacity,
        # only the work of milestones, also no external work outside of them
        ExternalWork.objects.create(
            project=project,
            provided_by=ew.provided_by,
            created_by=pw.user,
            title="Supplier job",
            weeks=[monday()],
        )
        response = self.client.get(
            reverse("projects_project_planning_gantt_xlsx", kwargs={"pk": project.pk})
            + "?customer=1"
        )
        workbook = load_workbook(BytesIO(response.content))
        ws = workbook["Gantt Chart"]
        self.assertEqual(
            [row[1] for row in ws.iter_rows(min_row=3, max_col=2, values_only=True)],
            [milestone.title, pw.title, ew.title],
        )
        self.assertEqual(
            workbook.sheetnames, ["Gantt Chart", "Summary", "Milestone Details"]
        )
        # With the year, projects may last longer
        self.assertTrue(
            str(workbook["Milestone Details"]["B2"].value).endswith(
                f".{milestone.date.year}"
            )
        )
        cells = {
            str(cell)
            for sheet in workbook
            for row in sheet.iter_rows(values_only=True)
            for cell in row
            if cell is not None
        }
        for text in [
            "Hours",
            "Responsible",
            "Status",
            "Total Planned Hours",
            pw.user.get_short_name(),
            pw.user.get_full_name(),
            ew.provided_by.name,
        ]:
            with self.subTest(text=text):
                self.assertFalse(any(text in cell for cell in cells), cells)
        self.assertFalse([cell for cell in cells if re.search(r"\d\.\dh", cell)])
        self.assertIn("planning", response["Content-Disposition"])

        # Offers without work outside milestones aren't shown
        other.delete()
        (record,) = reporting.project_planning(project)["projects_offers"]
        self.assertIsNone(record["offers"])
        self.assertEqual(record["project"]["planned_hours"], 10)

    def test_gantt_chart_titles_are_text(self):
        """Titles aren't formulas, control characters pasted from elsewhere
        (e.g. vertical tabs from Word) don't break the file"""
        project = factories.ProjectFactory.create(title="=1+1")
        milestone = factories.MilestoneFactory.create(
            project=project, date=in_days(20), title="Phase\x0b1"
        )
        factories.PlannedWorkFactory.create(
            project=project, milestone=milestone, weeks=[monday()], title="=Launch()"
        )
        self.client.force_login(project.owned_by)
        url = reverse("projects_project_planning_gantt_xlsx", kwargs={"pk": project.pk})
        for params in [{}, {"customer": 1}]:
            with self.subTest(params=params):
                response = self.client.get(url, params)
                self.assertEqual(response.status_code, 200)
                cells = [
                    cell
                    for ws in load_workbook(BytesIO(response.content))
                    for row in ws.iter_rows()
                    for cell in row
                ]
                values = [cell.value for cell in cells]
                self.assertIn("Phase1", values)
                self.assertIn("=Launch()", values)
                self.assertEqual({c.data_type for c in cells} & {"f", "e"}, set())

    def test_gantt_chart_for_customers(self):
        """Customers see the milestones and the definite work below them, not
        provisional work nor work of offers not accepted (yet); projects
        without milestones have nothing for customers"""
        work = factories.PlannedWorkFactory.create(weeks=[monday()], title="Plain")
        project = work.project
        self.client.force_login(work.user)
        url = (
            reverse("projects_project_planning_gantt_xlsx", kwargs={"pk": project.pk})
            + "?customer=1"
        )
        response = self.client.get(url)
        self.assertRedirects(response, project.urls["planning"])
        self.assertEqual(
            messages(response), ["This project has no milestones to export."]
        )

        milestone = factories.MilestoneFactory.create(project=project, date=in_days(10))
        work.milestone = milestone
        work.save()
        for title, offer_status, is_provisional in [
            ("Accepted", Offer.ACCEPTED, False),
            ("Provisional", Offer.ACCEPTED, True),
            ("Offered", Offer.OFFERED, False),
            ("Preparing", Offer.IN_PREPARATION, False),
        ]:
            factories.PlannedWorkFactory.create(
                project=project,
                milestone=milestone,
                offer=factories.OfferFactory.create(
                    project=project, status=offer_status, offered_on=in_days(-10)
                ),
                title=title,
                is_provisional=is_provisional,
                weeks=[monday()],
            )
        workbook = load_workbook(BytesIO(self.client.get(url).content))
        titles = [
            row[1]
            for row in workbook["Gantt Chart"].iter_rows(
                min_row=3, max_col=2, values_only=True
            )
        ]
        self.assertEqual(titles[0], milestone.title)
        self.assertEqual(sorted(titles[1:]), ["Accepted", "Plain"])

    def test_only_external_work(self):
        """Projects with nothing but external work are shown too"""
        project = factories.ProjectFactory.create()
        ew = ExternalWork.objects.create(
            project=project,
            provided_by=factories.OrganizationFactory.create(),
            created_by=project.owned_by,
            title="Printing",
            weeks=[monday()],
        )

        (record,) = reporting.project_planning(project)["projects_offers"]
        self.assertEqual([e["id"] for e in record["external_work"]], [ew.id])

    def test_external_work_outside_planned_weeks(self):
        """External work later than the planned work and milestones widens
        the range of weeks of project and campaign planning"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        project = pw.project
        project.campaign = factories.CampaignFactory.create()
        project.save()
        later = monday() + dt.timedelta(days=7 * 120)
        ew = ExternalWork.objects.create(
            project=project,
            provided_by=factories.OrganizationFactory.create(),
            created_by=pw.user,
            title="Printing",
            weeks=[later],
        )

        for report in [
            reporting.project_planning(project),
            reporting.campaign_planning(project.campaign),
        ]:
            self.assertIn(later, [week["monday"] for week in report["weeks"]])
            (record,) = report["projects_offers"]
            self.assertEqual([e["id"] for e in record["external_work"]], [ew.id])

    def test_range_clamped_to_ten_years(self):
        """Project and campaign planning show at most ten years in each
        direction"""
        pw = factories.PlannedWorkFactory.create(
            weeks=[monday() + dt.timedelta(days=7 * 52 * 50)]
        )
        project = pw.project
        project.campaign = factories.CampaignFactory.create()
        project.save()
        factories.MilestoneFactory.create(project=project, date=dt.date(1950, 1, 1))

        for report in [
            reporting.project_planning(project),
            reporting.campaign_planning(project.campaign),
        ]:
            self.assertGreaterEqual(
                report["weeks"][0]["monday"], monday(in_days(-365 * 10))
            )
            self.assertLessEqual(
                report["weeks"][-1]["monday"], monday(in_days(365 * 10 + 7))
            )

        # Only work more than ten years ago
        pw.weeks = [monday(dt.date(1950, 1, 1))]
        pw.save()
        self.assertTrue(reporting.project_planning(project)["weeks"])

    def test_only_milestones(self):
        """Milestones without any work show their project in the user's
        planning"""
        milestone = factories.MilestoneFactory.create(date=in_days(10))
        user = milestone.project.owned_by

        (record,) = reporting.user_planning(user, date_range)["projects_offers"]
        self.assertEqual(record["project"]["id"], milestone.project.id)
        (ms,) = record["project"]["milestones"]
        self.assertEqual(ms["id"], milestone.id)

    def test_milestone_color_choices(self):
        """Milestone colors are chosen from swatches, not typed as hex codes"""
        milestone = factories.MilestoneFactory.create(date=in_days(10), color="#123456")
        request = RequestFactory().get("/")
        request.user = milestone.project.owned_by

        def form(color, instance=milestone):
            return MilestoneForm(
                {
                    "modal-date": milestone.date.isoformat(),
                    "modal-title": "Launch",
                    "modal-estimated_total_hours": "0",
                    "modal-color": color,
                },
                instance=instance,
                request=request,
            )

        # Colors entered before are kept as an additional choice
        self.assertIn('value="#123456"', str(form("#123456")["color"]))
        self.assertTrue(form("#3b5bdb").is_valid())
        self.assertTrue(form("").is_valid())
        self.assertFalse(form("rot").is_valid())
        other = factories.MilestoneFactory.create(date=in_days(10))
        self.assertFalse(form("#123456", instance=other).is_valid())

    def test_milestone_before_external_work(self):
        """Moving a milestone before its external work warns too"""
        milestone = factories.MilestoneFactory.create(
            date=monday() + dt.timedelta(days=16)
        )
        ew = ExternalWork.objects.create(
            project=milestone.project,
            milestone=milestone,
            provided_by=factories.OrganizationFactory.create(),
            created_by=milestone.project.owned_by,
            title="Printing",
            weeks=[monday() + dt.timedelta(days=7)],
        )
        request = RequestFactory().get("/")
        request.user = milestone.project.owned_by

        form = MilestoneForm(
            {
                "modal-date": monday().isoformat(),
                "modal-title": milestone.title,
                "modal-estimated_total_hours": "0",
                "modal-color": "",
            },
            instance=milestone,
            request=request,
        )
        self.assertFalse(form.is_valid())
        self.assertIn(str(ew), form.warnings["work-after-milestone"])

    def test_planned_work_list_user_filter(self):
        """The planned work list filters by people who left (0) and by
        oneself (-1)"""
        left = factories.PlannedWorkFactory.create(
            user=factories.UserFactory.create(is_active=False), weeks=[monday()]
        )
        mine = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.client.force_login(mine.user)
        for query, listed, missing in [("0", left, mine), ("-1", mine, left)]:
            with self.subTest(query=query):
                response = self.client.get(f"/planning/work/?user={query}")
                self.assertContains(response, listed.get_absolute_url())
                self.assertNotContains(response, missing.get_absolute_url())

    def test_planning_search_forms(self):
        """Planning request search form branch test"""

        project = factories.ProjectFactory.create()
        pw = factories.PlannedWorkFactory.create(weeks=[dt.date(2020, 6, 22)])

        rf = RequestFactory()

        for form_class, model, instances in [
            (PlannedWorkSearchForm, PlannedWork, [pw]),
        ]:
            req = rf.get("/")
            req.user = project.owned_by
            form = form_class(req.GET, request=req)
            self.assertTrue(form.is_valid())
            queryset = form.filter(model.objects.all())
            self.assertEqual(list(queryset), instances)

            req = rf.get(f"/?project={project.pk}")
            req.user = project.owned_by
            form = form_class(req.GET, request=req)
            self.assertTrue(form.is_valid())
            queryset = form.filter(model.objects.all())
            self.assertEqual(list(queryset), [])

    def test_planned_work_with_offer(self):
        """Planned work with offer preselection"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)

        response = self.client.get(
            offer.project.urls["creatework"] + f"?offer={offer.pk}"
        )
        self.assertContains(
            response,
            f'<option value="{offer.pk}" selected>{offer}</option>',
            html=True,
        )

    def test_no_planning_on_closed_projects(self):
        """Planned work and milestones can't be added to closed projects"""
        project = factories.ProjectFactory.create(closed_on=in_days(-1))
        self.client.force_login(project.owned_by)
        headers = MODAL

        response = self.client.post(
            project.urls["creatework"],
            {
                "modal-user": project.owned_by.id,
                "modal-title": "bla",
                "modal-total_hours": 50,
                "modal-weeks": [monday().isoformat()],
            },
            headers=headers,
        )
        self.assertContains(response, "The project is closed.")

        response = self.client.post(
            project.urls["createmilestone"],
            {"modal-date": in_days(30).isoformat(), "modal-title": "Launch"},
            headers=headers,
        )
        self.assertContains(response, "The project is closed.")

        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {"milestones": [{"title": "Launch", "date": in_days(30).isoformat()}]},
            content_type="application/json",
        )
        self.assertContains(response, "The project is closed.", status_code=422)

        response = self.client.post(
            project.urls["createexternalwork"],
            {
                "modal-provided_by": project.customer_id,
                "modal-title": "Hosting",
                "modal-weeks": [monday().isoformat()],
            },
            headers=headers,
        )
        self.assertContains(response, "The project is closed.")

    def test_no_future_weeks_of_external_work_on_closed_projects(self):
        """External work of closed projects isn't moved into future weeks,
        like planned work"""
        this_week = monday()
        project = factories.ProjectFactory.create()
        ew = ExternalWork.objects.create(
            project=project,
            provided_by=project.customer,
            title="Hosting",
            weeks=[this_week - dt.timedelta(days=7)],
            created_by=project.owned_by,
        )
        project.closed_on = dt.date.today()
        project.save()
        self.client.force_login(project.owned_by)

        def update(weeks):
            return self.client.post(
                ew.urls["update"],
                {
                    "modal-provided_by": project.customer_id,
                    "modal-title": "Hosting",
                    "modal-weeks": [week.isoformat() for week in weeks],
                },
                headers=MODAL,
            )

        response = update([this_week + dt.timedelta(days=7)])
        self.assertContains(response, "The project is closed.")
        response = update([this_week - dt.timedelta(days=14)])
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_planned_work_hours_per_week(self):
        """Weekly hours stay fixed when editing, copying and resizing work."""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        first_week = monday()
        third_week = first_week + dt.timedelta(weeks=2)
        response = self.client.post(
            project.urls["creatework"],
            {
                "modal-user": project.owned_by_id,
                "modal-title": "Content planning",
                "modal-hours_per_week": "2.3",
                "modal-weeks": [
                    first_week.isoformat(),
                    third_week.isoformat(),
                    third_week.isoformat(),
                ],
                "modal-service_type": factories.service_types().consulting.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        work = PlannedWork.objects.get(project=project)
        self.assertEqual(work.planned_hours, Decimal("4.6"))
        self.assertEqual(work.hours_per_week, Decimal("2.3"))
        self.assertEqual(work.weeks, [first_week, third_week])

        for url in [
            work.urls["update"],
            project.urls["creatework"] + f"?copy={work.pk}",
        ]:
            form = self.client.get(url, headers=MODAL).context["form"]
            self.assertEqual(form["hours_per_week"].value(), Decimal("2.3"))
            self.assertIsNone(form["total_hours"].value())

        # Dragging a bar sends only the new weeks.
        weeks = [first_week + dt.timedelta(weeks=i) for i in range(3)]
        for query in ["?dry_run=true", ""]:
            response = self.client.patch(
                f"/api/planning/work/{work.pk}/{query}",
                {"weeks": weeks},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
            result = response.json()["planned_work"][0]
            self.assertEqual(result["planned_hours"], "6.9")
            work.refresh_from_db()
            self.assertEqual(work.planned_hours, Decimal("4.6" if query else "6.9"))

    def test_ignored_warnings_do_not_depend_on_the_process(self):
        """The name of the checkbox follows the clock, not the start of the
        server process, and only counts for a few hours"""
        service_types = factories.service_types()
        offer = factories.OfferFactory.create(
            status=Offer.DECLINED, offered_on=in_days(0), closed_on=in_days(0)
        )
        project = offer.project
        self.client.force_login(project.owned_by)

        def post(**kwargs):
            return self.client.post(
                project.urls["creatework"],
                {
                    "modal-user": project.owned_by_id,
                    "modal-title": "Work",
                    "modal-weeks": [monday().isoformat()],
                    "modal-total_hours": 5,
                    "modal-offer": offer.pk,
                    "modal-service_type": service_types.consulting.pk,
                    **kwargs,
                },
                headers=MODAL,
            )

        def checkbox(response):
            form = response.context["form"]
            self.assertTrue(form.warnings)
            return {form.ignore_warnings_id: form.ignore_warnings_value}

        start = timezone.now().replace(hour=8, minute=59)
        with travel(start, tick=False) as clock:
            ignore = checkbox(post())
            clock.shift(dt.timedelta(minutes=2))
            # Shown again under another name, the previous one still counts
            self.assertNotEqual(checkbox(post()), ignore)
            clock.shift(dt.timedelta(hours=6))
            self.assertTrue(checkbox(post(**ignore)))
            clock.shift(-dt.timedelta(hours=6))
            self.assertEqual(post(**ignore).headers.get("HX-Refresh"), "true")

    def test_lists_are_ordered_unambiguously(self):
        """Entries with the same date aren't repeated or missing on the pages"""
        project = factories.ProjectFactory.create()
        Milestone.objects.bulk_create(
            Milestone(project=project, title=str(i), date=in_days(i % 5))
            for i in range(600)
        )
        self.client.force_login(project.owned_by)
        url = reverse("planning_milestone_list")
        pks = [
            milestone.pk
            for page in range(1, 7)
            for milestone in self.client.get(f"{url}?page={page}").context[
                "object_list"
            ]
        ]
        self.assertEqual(len(pks), 600)
        self.assertEqual(len(set(pks)), 600)

    def test_create_work_from_the_planning_of_someone_else(self):
        """New work is for the person whose planning is shown"""
        service_types = factories.service_types()
        milestone = factories.MilestoneFactory.create(date=in_days(7))
        project = milestone.project
        offer = factories.OfferFactory.create(project=project)
        work = factories.PlannedWorkFactory.create(
            project=project,
            offer=offer,
            weeks=[monday()],
            service_type=service_types.consulting,
        )
        person = work.user
        self.client.force_login(factories.UserFactory.create())

        planning = reverse("accounts_user_planning", kwargs={"pk": person.pk})
        response = self.client.get(planning)
        create = reverse("planning_plannedwork_create")
        self.assertContains(response, f'href="{create}?user={person.pk}"')
        # The project picker passes the person on
        response = self.client.get(f"{create}?user={person.pk}", headers=MODAL)
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            f"{create}?user={person.pk}", {"modal-project": project.pk}, headers=MODAL
        )
        self.assertIn(f"user={person.pk}", str(response.headers))

        def urls(user):
            [record] = reporting.user_planning(user, [monday(), in_days(14)])[
                "projects_offers"
            ]
            return [
                record["project"]["creatework"],
                record["offers"][0]["offer"]["creatework"],
                record["project"]["milestones"][0]["creatework"],
            ]

        for url in urls(person):
            with self.subTest(url=url):
                form = self.client.get(url, headers=MODAL).context["form"]
                self.assertEqual(str(form["user"].value()), str(person.pk))

        # People who left get no new work
        person.is_active = False
        person.save()
        for url in urls(person):
            self.assertNotIn("user=", url)
        self.assertNotContains(self.client.get(planning), f"{create}?user=")

    def test_switch_planned_hours_input(self):
        """Changing the input also changes which hours a resize preserves."""
        work = factories.PlannedWorkFactory.create(
            weeks=[monday()],
            planned_hours=5,
            service_type=factories.service_types().consulting,
        )
        self.client.force_login(work.project.owned_by)
        url = work.urls["update"]
        data = {
            "modal-user": work.user_id,
            "modal-title": work.title,
            "modal-service_type": work.service_type_id,
        }
        weeks = [monday(), monday() + dt.timedelta(weeks=1)]
        for count, total, weekly, expected in [
            (1, None, 5, 5),
            (2, None, 5, 10),
            (2, 10, None, 10),
        ]:
            response = self.client.post(
                url,
                data
                | {
                    "modal-weeks": weeks[:count],
                    "modal-total_hours": total or "",
                    "modal-hours_per_week": weekly or "",
                },
                headers=MODAL,
            )
            self.assertEqual(response.headers.get("HX-Refresh"), "true")
            work.refresh_from_db()
            self.assertEqual(work.planned_hours, expected)
            form = self.client.get(url, headers=MODAL).context["form"]
            self.assertEqual(form["total_hours"].value(), total)
            self.assertEqual(form["hours_per_week"].value(), weekly)

        response = self.client.patch(
            f"/api/planning/work/{work.pk}/",
            {"weeks": [monday()]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        work.refresh_from_db()
        self.assertEqual(work.planned_hours, 10)

    def test_planned_work_requires_one_hours_value(self):
        """Total and weekly hours are mutually exclusive and one is required."""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.client.force_login(pw.project.owned_by)
        for total, weekly in [("", ""), ("10", "2")]:
            with self.subTest(total=total, weekly=weekly):
                response = self.client.post(
                    pw.urls["update"],
                    {
                        "modal-user": pw.user_id,
                        "modal-title": pw.title,
                        "modal-total_hours": total,
                        "modal-hours_per_week": weekly,
                        "modal-weeks": [monday().isoformat()],
                        "modal-service_type": factories.service_types().consulting.pk,
                    },
                    headers=MODAL,
                )
                self.assertFormError(
                    response.context["form"],
                    "hours_per_week",
                    "Enter either total hours or hours per week.",
                )

    def test_planned_work_far_ahead(self):
        """Planned work far ahead (e.g. imported) can be edited too"""
        service_types = factories.service_types()
        far = monday() + dt.timedelta(days=7 * 90)
        pw = factories.PlannedWorkFactory.create(
            weeks=[far], service_type=service_types.consulting
        )
        self.client.force_login(pw.project.owned_by)
        response = self.client.post(
            pw.urls["update"],
            {
                "modal-user": pw.user_id,
                "modal-title": "bla",
                "modal-total_hours": 50,
                "modal-weeks": [far.isoformat()],
                "modal-service_type": service_types.consulting.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_user_and_team_planning_as_far_as_work_is_planned(self):
        """People and teams show their planning as far ahead as work may be
        planned (two years)"""
        pw = factories.PlannedWorkFactory.create(
            title="Far ahead", weeks=[monday() + dt.timedelta(days=7 * 100)]
        )
        team = factories.TeamFactory.create()
        team.members.add(pw.user)
        self.client.force_login(pw.user)
        for url in [
            reverse("accounts_user_planning", kwargs={"pk": pw.user.pk}),
            reverse("accounts_team_planning", kwargs={"pk": team.pk}),
        ]:
            self.assertContains(self.client.get(url), "Far ahead")

    def test_forms_offer_all_weeks_ahead(self):
        """The forms of planned and external work offer every week work may be
        planned in (two years)"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        last = monday() + dt.timedelta(days=7 * WEEKS_AHEAD)
        for url in [project.urls["creatework"], project.urls["createexternalwork"]]:
            response = self.client.get(url, headers=MODAL)
            self.assertContains(response, f'value="{last.isoformat()}"')

    def test_weeks_too_far_ahead_in_forms(self):
        """The forms refuse submitted weeks more than two years ahead, those
        stored already (e.g. from before the limit) stay saveable and can be
        moved back"""
        service_types = factories.service_types()
        near = monday() + dt.timedelta(days=7)
        far = monday() + dt.timedelta(days=7 * 110)
        stored = monday() + dt.timedelta(days=7 * 120)
        project = factories.ProjectFactory.create()
        pw = factories.PlannedWorkFactory.create(
            project=project, weeks=[stored], service_type=service_types.consulting
        )
        ew = ExternalWork.objects.create(
            project=project,
            provided_by=project.customer,
            title="Hosting",
            weeks=[stored],
            created_by=project.owned_by,
        )
        self.client.force_login(project.owned_by)
        headers = MODAL

        def planned_work(url, weeks):
            return self.client.post(
                url + f"?weeks={far.isoformat()}",
                {
                    "modal-user": project.owned_by_id,
                    "modal-title": "bla",
                    "modal-total_hours": 50,
                    "modal-weeks": [week.isoformat() for week in weeks],
                    "modal-service_type": service_types.consulting.pk,
                    "modal-ignore_warnings": "weeks-outside-employment",
                },
                headers=headers,
            )

        def external_work(url, weeks):
            return self.client.post(
                url + f"?weeks={far.isoformat()}",
                {
                    "modal-provided_by": project.customer_id,
                    "modal-title": "Hosting",
                    "modal-weeks": [week.isoformat() for week in weeks],
                },
                headers=headers,
            )

        # ?weeks= adds the week to the choices of new planned work
        response = planned_work(project.urls["creatework"], [far])
        self.assertContains(
            response, "Weeks more than two years ahead aren&#x27;t allowed"
        )
        for post, obj in [(planned_work, pw), (external_work, ew)]:
            with self.subTest(obj=obj):
                response = post(obj.urls["update"], [far, stored])
                self.assertContains(
                    response, "Weeks more than two years ahead aren&#x27;t allowed"
                )
                response = post(obj.urls["update"], [stored])
                self.assertEqual(response.headers.get("HX-Refresh"), "true")
                response = post(obj.urls["update"], [near])
                self.assertEqual(response.headers.get("HX-Refresh"), "true")
                obj.refresh_from_db()
                self.assertEqual(obj.weeks, [near])

    def test_planned_work_after_milestone_only_on_changes(self):
        """The web form only warns about work after its milestone when the
        weeks or the milestone change, not when only the notes do"""
        service_types = factories.service_types()
        milestone = factories.MilestoneFactory.create(
            date=monday() + dt.timedelta(days=9)
        )
        late = [monday() + dt.timedelta(days=21)]
        pw = factories.PlannedWorkFactory.create(
            project=milestone.project,
            milestone=milestone,
            weeks=late,
            service_type=service_types.consulting,
        )
        self.client.force_login(pw.project.owned_by)

        def update(weeks, notes=""):
            return self.client.post(
                pw.urls["update"],
                {
                    "modal-user": pw.user_id,
                    "modal-title": pw.title,
                    "modal-total_hours": pw.planned_hours,
                    "modal-weeks": [week.isoformat() for week in weeks],
                    "modal-milestone": milestone.pk,
                    "modal-service_type": service_types.consulting.pk,
                    "modal-notes": notes,
                },
                headers=MODAL,
            )

        self.assertEqual(
            update(late, notes="Changed").headers.get("HX-Refresh"), "true"
        )
        response = update([*late, monday() + dt.timedelta(days=28)])
        self.assertContains(response, 'value="weeks-after-milestone"')

    def test_new_planned_work_far_ahead(self):
        """New planned work dragged far ahead in the planning can be created"""
        service_types = factories.service_types()
        far = monday() + dt.timedelta(days=7 * 90)
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["creatework"] + f"?weeks={far.isoformat()}",
            {
                "modal-user": project.owned_by_id,
                "modal-title": "bla",
                "modal-total_hours": 50,
                "modal-weeks": [far.isoformat()],
                "modal-service_type": service_types.consulting.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_gantt_chart_without_planned_work(self):
        """Projects without planned work have no Gantt chart, titles with
        quotes and umlauts make a usable file name"""
        project = factories.ProjectFactory.create(title='Bau "Süd" – Phase 1')
        self.client.force_login(project.owned_by)
        url = reverse("projects_project_planning_gantt_xlsx", kwargs={"pk": project.pk})
        response = self.client.get(url)
        self.assertRedirects(response, project.urls["planning"])
        self.assertEqual(
            messages(response), ["This project has no planned work to export."]
        )

        factories.PlannedWorkFactory.create(project=project, weeks=[monday()])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("=?utf-8?", response["Content-Disposition"])
        self.assertIn("filename*=utf-8''", response["Content-Disposition"])

    def test_gantt_chart_translated(self):
        """The sheets are named in the language of the chart"""
        work = factories.PlannedWorkFactory.create(weeks=[monday()])
        with override("de"):
            doc = PlanningXLSXDocument()
            doc.gantt_chart(work.project)
        self.assertEqual(
            doc.workbook.sheetnames,
            ["Gantt-Chart", "Übersicht", "Kapazität"],
        )

    def test_gantt_chart_start_and_end(self):
        """Start and end are dates (with their year), milestones start with
        their phase"""
        work = factories.PlannedWorkFactory.create(
            weeks=[monday(), monday() + dt.timedelta(days=7)]
        )
        factories.MilestoneFactory.create(
            project=work.project,
            date=monday() + dt.timedelta(days=9),
            phase_starts_on=monday() + dt.timedelta(days=1),
        )
        self.client.force_login(work.user)
        response = self.client.get(
            reverse(
                "projects_project_planning_gantt_xlsx", kwargs={"pk": work.project.pk}
            )
        )
        ws = load_workbook(BytesIO(response.content))["Gantt Chart"]
        rows = list(ws.iter_rows(values_only=True))
        start, end = rows[1].index("Start"), rows[1].index("End")
        self.assertEqual(
            [(row[0], row[start], row[end]) for row in rows[2:]],
            [
                (
                    "Milestone",
                    dt.datetime.combine(monday() + dt.timedelta(days=1), dt.time()),
                    dt.datetime.combine(monday() + dt.timedelta(days=9), dt.time()),
                ),
                (
                    "Planned Work",
                    dt.datetime.combine(monday(), dt.time()),
                    dt.datetime.combine(monday() + dt.timedelta(days=13), dt.time()),
                ),
            ],
        )

    @travel("2026-12-14 08:00")
    def test_gantt_chart_months(self):
        """The months with their year are above the weeks, week numbers occur
        several times in long projects"""
        work = factories.PlannedWorkFactory.create(
            weeks=[monday() + dt.timedelta(days=7 * i) for i in range(4)]
        )
        doc = PlanningXLSXDocument()
        doc.gantt_chart(work.project)
        ws = doc.workbook["Gantt Chart"]
        months = {
            str(cells): ws.cell(row=1, column=cells.min_col).value
            for cells in ws.merged_cells.ranges
        }
        self.assertEqual(
            [months[cells] for cells in ["J1:M1", "N1:O1"]], ["Dec 2026", "Jan 2027"]
        )
        self.assertEqual(
            [cell.value for cell in ws[2]][8:],
            ["CW49", "CW50", "CW51", "CW52", "CW53", "CW1", "CW2"],
        )
        # A month with a single week needs a wider column
        self.assertEqual(ws["I1"].value, "Nov 2026")
        self.assertGreater(ws.column_dimensions["I"].width, 9)
        self.assertLess(ws.column_dimensions["J"].width, 10)

    def test_gantt_chart_phase_began_earlier(self):
        """The weeks include the whole phase of milestones without work"""
        start = monday() - dt.timedelta(days=70)
        milestone = factories.MilestoneFactory.create(
            date=monday() + dt.timedelta(days=30), phase_starts_on=start
        )
        weeks = reporting.project_planning(milestone.project)["weeks"]
        self.assertEqual(weeks[0]["monday"], start)

    def test_gantt_chart_short_colors(self):
        """Service types may have colors with three digits, milestones' colors
        replace them"""
        service_types = factories.service_types()
        service_types.consulting.color = "#abc"
        service_types.consulting.full_clean()
        service_types.consulting.save()
        work = factories.PlannedWorkFactory.create(
            weeks=[monday()], service_type=service_types.consulting
        )
        self.client.force_login(work.user)
        response = self.client.get(
            reverse(
                "projects_project_planning_gantt_xlsx", kwargs={"pk": work.project.pk}
            )
        )
        cells = [
            cell
            for row in load_workbook(BytesIO(response.content))["Gantt Chart"]
            for cell in row
            if cell.value == "20.0h" and cell.column > 8
        ]
        self.assertEqual([cell.fill.start_color.rgb for cell in cells], ["00aabbcc"])

        # The milestone's color wins, like in the planning
        work.milestone = factories.MilestoneFactory.create(
            project=work.project, date=monday(), color="#123456"
        )
        work.save()
        response = self.client.get(
            reverse(
                "projects_project_planning_gantt_xlsx", kwargs={"pk": work.project.pk}
            )
        )
        cells = [
            cell
            for row in load_workbook(BytesIO(response.content))["Gantt Chart"]
            for cell in row
            if cell.value == "20.0h" and cell.column > 8
        ]
        self.assertEqual([cell.fill.start_color.rgb for cell in cells], ["00123456"])

    def test_no_future_weeks_on_closed_projects(self):
        """Planned work of closed projects isn't moved into future weeks"""
        service_types = factories.service_types()
        this_week = monday()
        pw = factories.PlannedWorkFactory.create(
            weeks=[this_week - dt.timedelta(days=7)],
            service_type=service_types.consulting,
        )
        project = pw.project
        project.closed_on = dt.date.today()
        project.save()
        self.client.force_login(project.owned_by)

        def update(weeks):
            return self.client.post(
                pw.urls["update"],
                {
                    "modal-user": pw.user_id,
                    "modal-title": "bla",
                    "modal-total_hours": 20,
                    "modal-weeks": [week.isoformat() for week in weeks],
                    "modal-service_type": service_types.consulting.pk,
                },
                headers=MODAL,
            )

        response = update([this_week + dt.timedelta(days=7)])
        self.assertContains(response, "The project is closed.")
        # Past weeks are fine
        response = update([this_week - dt.timedelta(days=14)])
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.post(
            project.urls["planning_batch_update"],
            {"work": [pw.pk], "move_by_weeks": 3},
        )
        self.assertContains(response, "The project is closed.", status_code=200)

        response = self.client.patch(
            f"/api/planning/work/{pw.pk}/",
            {"weeks": [(this_week + dt.timedelta(days=7)).isoformat()]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)

        pw.refresh_from_db()
        self.assertEqual(pw.weeks, [this_week - dt.timedelta(days=14)])

    def test_planned_work_crud(self):
        """Create, update and delete planned work"""
        service_types = factories.service_types()

        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["creatework"] + "?request=bla")
        self.assertEqual(response.status_code, 200)  # No crash

        response = self.client.post(
            project.urls["creatework"],
            {
                "modal-user": project.owned_by.id,
                "modal-title": "bla",
                "modal-total_hours": 50,
                "modal-weeks": [monday().isoformat()],
                "modal-service_type": service_types.consulting.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        pw = PlannedWork.objects.get()
        response = self.client.post(
            pw.urls["update"],
            {
                "modal-user": project.owned_by.id,
                "modal-title": "bla",
                "modal-total_hours": 50,
                "modal-weeks": [monday().isoformat()],
                "modal-service_type": service_types.consulting.pk,
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.post(
            project.urls["creatework"],
            {
                "modal-user": project.owned_by.id,
                "modal-title": "bla",
                "modal-total_hours": 50,
                "modal-weeks": [
                    monday().isoformat(),
                    (monday() + dt.timedelta(days=7)).isoformat(),
                ],
                "modal-service_type": service_types.consulting.pk,
            },
            headers=MODAL,
        )
        # print(response, response.content.decode("utf-8"))
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        # response = self.client.post(
        #     project.urls["creatework"],
        #     {
        #         "modal-user": project.owned_by.id,
        #         "modal-title": "bla",
        #         "modal-total_hours": 50,
        #         "modal-weeks": [
        #             monday().isoformat(),
        #             (monday() + dt.timedelta(days=14)).isoformat(),
        #         ],
        #     },
        #     headers=MODAL,
        # )
        # self.assertContains(response, "weeks-outside-request")

    def test_planning_views(self):
        """The planning views do not crash"""
        user = factories.UserFactory.create()
        team = factories.TeamFactory.create()
        project = factories.ProjectFactory.create()

        self.client.force_login(user)

        response = self.client.get(user.urls["planning"])
        self.assertContains(response, 'id="planning-data"')

        response = self.client.get(team.urls["planning"])
        self.assertContains(response, 'id="planning-data"')

        response = self.client.get(project.urls["planning"])
        self.assertContains(response, 'id="planning-data"')

    def test_this_week_index(self):
        """this_week_index is None if current week isn't part of the report"""
        pw = factories.PlannedWorkFactory.create(weeks=[dt.date(2020, 6, 22)])

        report = reporting.project_planning(pw.project)
        self.assertIsNone(report["this_week_index"])

    def test_planning_request_notification(self):
        """Receivers of a planning request are notified"""
        # pr = factories.PlanningRequestFactory.create()
        # pr.receivers.add(
        #     factories.UserFactory.create(),
        #     factories.UserFactory.create(),
        #     factories.UserFactory.create(),
        # )
        # self.assertEqual(len(mail.outbox), 1)
        # self.assertIn("New planning request", mail.outbox[0].subject)
        # self.assertEqual(len(mail.outbox[0].to), 3)
        # self.assertEqual(len(mail.outbox[0].reply_to), 4)

    def test_declined_offer_warning(self):
        """Warn when offer is declined"""
        offer = factories.OfferFactory.create(status=factories.Offer.DECLINED)
        self.client.force_login(offer.owned_by)

        response = self.client.post(
            offer.project.urls["creatework"],
            {
                "modal-user": offer.owned_by_id,
                "modal-title": "bla",
                "modal-total_hours": 50,
                "modal-weeks": [monday().isoformat()],
                "modal-offer": offer.id,
            },
            headers=MODAL,
        )
        self.assertContains(response, 'value="offer-is-declined"')

    def test_offer_of_another_project(self):
        """Planned work only belongs to offers of its project"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["creatework"],
            {
                "modal-user": project.owned_by_id,
                "modal-title": "bla",
                "modal-total_hours": 50,
                "modal-weeks": [monday().isoformat()],
                "modal-offer": offer.id,
                "modal-service_type": factories.service_types().consulting.pk,
            },
            headers=MODAL,
        )
        self.assertContains(response, "Select a valid choice.")
        self.assertFalse(PlannedWork.objects.exists())

    def test_planned_work_ranges(self):
        """Range detection works"""
        pw = factories.PlannedWorkFactory.create(
            weeks=[
                dt.date(2020, 6, 22),
                dt.date(2020, 6, 29),
                # dt.date(2020, 7, 6),
                dt.date(2020, 7, 13),
                dt.date(2020, 7, 20),
            ]
        )
        self.assertEqual(
            list(pw.ranges),
            [
                {
                    "from": dt.date(2020, 6, 22),
                    "until": dt.date(2020, 6, 29),
                    "pretty": "22.06.2020 – 05.07.2020",
                },
                {
                    "from": dt.date(2020, 7, 13),
                    "until": dt.date(2020, 7, 20),
                    "pretty": "13.07.2020 – 26.07.2020",
                },
            ],
        )
        self.assertEqual(pw.pretty_planned_hours, "20.0h in 4 weeks (5.0h per week)")

    def test_initialize_form_using_offer(self):
        """Initializing planning requests and planned work using offers"""

        offer = factories.OfferFactory.create(
            title="Testing title",
            description="Testing description",
        )
        self.client.force_login(offer.owned_by)

        response = self.client.get(
            offer.project.urls["creatework"] + f"?plan_offer={offer.pk}"
        )
        self.assertContains(response, 'value="Testing title"')
        self.assertContains(response, "Testing description")

        # No hours offered: nothing is prefilled, 0.0 would be refused
        self.assertIsNone(response.context["form"]["total_hours"].value())
        service = factories.ServiceFactory.create(project=offer.project)
        response = self.client.get(
            offer.project.urls["creatework"] + f"?service={service.pk}"
        )
        self.assertIsNone(response.context["form"]["total_hours"].value())

        response = self.client.get(offer.project.urls["creatework"] + "?plan_offer=bla")
        self.assertEqual(response.status_code, 200)  # No crash

    def test_initialize_form_selects_offer(self):
        """Planning work for an offer or for one of its services selects the
        offer"""
        offer = factories.OfferFactory.create()
        service = factories.ServiceFactory.create(project=offer.project, offer=offer)
        self.client.force_login(service.project.owned_by)

        for query in [f"plan_offer={service.offer.pk}", f"service={service.pk}"]:
            with self.subTest(query=query):
                response = self.client.get(
                    service.project.urls["creatework"] + "?" + query
                )
                self.assertEqual(
                    response.context["form"]["offer"].value(), service.offer.pk
                )

    def test_initialize_form_using_service(self):
        """Initializing planning requests and planned work using services"""

        service = factories.ServiceFactory.create(
            title="Testing title",
            description="Testing description",
            effort_hours=20,
        )
        self.client.force_login(service.project.owned_by)

        response = self.client.get(
            service.project.urls["creatework"] + f"?service={service.pk}"
        )
        self.assertContains(response, f'value="{service.project.title}: Testing title"')
        self.assertContains(response, "Testing description")
        self.assertContains(response, 'value="20.0"')

        response = self.client.get(service.project.urls["creatework"] + "?service=bla")
        self.assertEqual(response.status_code, 200)  # No crash

    def test_initialize_form_using_weeks(self):
        """Weeks dragged in the planning and the milestone of the row are
        filled in"""
        milestone = factories.MilestoneFactory.create(date=in_days(60))
        self.client.force_login(milestone.project.owned_by)

        weeks = [monday() + dt.timedelta(days=days) for days in (7, 14)]
        response = self.client.get(
            milestone.project.urls["creatework"]
            + f"?milestone={milestone.pk}&weeks={weeks[0]}&weeks={weeks[1]}"
        )
        form = response.context["form"]
        self.assertEqual(form["weeks"].value(), weeks)
        self.assertEqual(form["milestone"].value(), str(milestone.pk))

        response = self.client.get(
            milestone.project.urls["creatework"] + "?weeks=bla&weeks=2026-13-40"
        )
        self.assertEqual(response.context["form"]["weeks"].value(), [monday()])

    def test_decision_of_open_deal(self):
        """Offers which aren't accepted show when their open deal should be
        decided"""
        offer = factories.OfferFactory.create()
        # The external view only shows work belonging to milestones
        milestone = factories.MilestoneFactory.create(
            project=offer.project, date=in_days(30)
        )
        pw = factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, milestone=milestone, weeks=[monday()]
        )
        factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, weeks=[monday()]
        )
        deal = factories.DealFactory.create(
            project=offer.project, decision_expected_on=in_days(-3)
        )

        def decision():
            report = reporting.project_planning(pw.project)
            (project,) = report["projects_offers"]
            if not project["offers"]:
                return None
            (row,) = project["offers"]
            return row["offer"].get("decision_overdue")

        self.assertTrue(decision())
        deal.status = deal.ACCEPTED
        deal.closed_on = dt.date.today()
        deal.save()
        self.assertIsNone(decision())

    def test_batch_update_warnings(self):
        """The batch update warns about work moved into or after the week of
        its milestone and about work of declined offers, like the form;
        deleting the work of closed projects is fine"""
        milestone = factories.MilestoneFactory.create(
            date=monday() + dt.timedelta(days=16)
        )
        offer = factories.OfferFactory.create(
            project=milestone.project, status=factories.Offer.DECLINED
        )
        pw = factories.PlannedWorkFactory.create(
            project=milestone.project, milestone=milestone, weeks=[monday()]
        )
        declined = factories.PlannedWorkFactory.create(
            project=milestone.project, offer=offer, weeks=[monday()]
        )
        url = pw.project.urls["planning_batch_update"]
        self.client.force_login(pw.user)

        response = self.client.post(
            url, {"work": [pw.pk], "move_by_weeks": 1}, headers=MODAL
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.post(
            url, {"work": [pw.pk], "move_by_weeks": 2}, headers=MODAL
        )
        self.assertContains(response, 'value="weeks-after-milestone"')

        response = self.client.post(
            url, {"work": [declined.pk], "move_by_weeks": 0}, headers=MODAL
        )
        self.assertContains(response, 'value="offer-is-declined"')

        response = self.client.post(
            url,
            {
                "work": [declined.pk],
                "move_by_weeks": 0,
                WarningsForm.ignore_warnings_id: "offer-is-declined",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        # Deleting doesn't care
        pw.project.closed_on = dt.date.today()
        pw.project.save()
        response = self.client.post(
            url,
            {"work": [pw.pk, declined.pk], "move_by_weeks": 3, "delete": "on"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertFalse(PlannedWork.objects.exists())

    def test_batch_update_reassign_past_weeks(self):
        """Reassigning work with weeks before this week warns, the past of
        planning vs. logbook changes; work in the future doesn't"""
        leaving = factories.UserFactory.create()
        taking_over = factories.UserFactory.create()
        past = factories.PlannedWorkFactory.create(
            user=leaving, weeks=[monday() - dt.timedelta(days=7), monday()]
        )
        future = factories.PlannedWorkFactory.create(
            user=leaving, project=past.project, weeks=[monday()]
        )
        url = past.project.urls["planning_batch_update"]
        self.client.force_login(taking_over)

        data = {"work": [future.pk], "move_by_weeks": 0, "assign_to": taking_over.pk}
        response = self.client.post(url, data, headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        data["work"] = [past.pk]
        response = self.client.post(url, data, headers=MODAL)
        self.assertContains(response, 'value="past-weeks"')
        # Moving them along needs no warning, the weeks stay with the person
        response = self.client.post(
            url,
            {"work": [past.pk], "move_by_weeks": 0, "assign_to": leaving.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.post(
            url,
            data | {WarningsForm.ignore_warnings_id: "past-weeks"},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        past.refresh_from_db()
        self.assertEqual(past.user, taking_over)

    def test_reassign_single_work_past_weeks(self):
        """Reassigning single work with weeks before this week warns like
        the batch, in the dialog and the API"""
        service_types = factories.service_types()
        pw = factories.PlannedWorkFactory.create(
            weeks=[monday() - dt.timedelta(days=7), monday()],
            service_type=service_types.consulting,
        )
        other = factories.UserFactory.create(_short_name="zz")
        self.client.force_login(pw.project.owned_by)
        data = {
            "modal-user": other.pk,
            "modal-title": pw.title,
            "modal-total_hours": pw.planned_hours,
            "modal-weeks": [week.isoformat() for week in pw.weeks],
            "modal-service_type": service_types.consulting.pk,
        }
        response = self.client.post(pw.urls["update"], data, headers=MODAL)
        self.assertContains(response, 'value="past-weeks"')

        url = f"/api/planning/work/{pw.pk}/"
        response = self.client.patch(
            url, {"user": "zz"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "past-weeks")
        response = self.client.patch(
            url + "?ignore_warnings=past-weeks",
            {"user": "zz"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        pw.refresh_from_db()
        self.assertEqual(pw.user, other)

    def test_batch_update_move_to_other_project(self):
        """Moving planned work to another project resets its offer and its
        milestone, both belong to the old project"""
        milestone = factories.MilestoneFactory.create(date=in_days(10))
        offer = factories.OfferFactory.create(project=milestone.project)
        pw = factories.PlannedWorkFactory.create(
            project=milestone.project,
            offer=offer,
            milestone=milestone,
            weeks=[monday()],
        )
        other = factories.ProjectFactory.create()
        self.client.force_login(pw.user)

        response = self.client.post(
            pw.project.urls["planning_batch_update"],
            {"work": [pw.pk], "move_by_weeks": 0, "project": other.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        pw.refresh_from_db()
        self.assertEqual(pw.project, other)
        self.assertIsNone(pw.offer)
        self.assertIsNone(pw.milestone)

    def test_batch_update_move_to_same_project(self):
        """Work already on the project it's moved to keeps its offer and its
        milestone, the milestone isn't deleted"""
        milestone = factories.MilestoneFactory.create(date=in_days(10))
        offer = factories.OfferFactory.create(project=milestone.project)
        pw = factories.PlannedWorkFactory.create(
            project=milestone.project,
            offer=offer,
            milestone=milestone,
            weeks=[monday()],
        )
        self.client.force_login(pw.user)

        response = self.client.post(
            pw.project.urls["planning_batch_update"],
            {"work": [pw.pk], "move_by_weeks": 0, "project": pw.project.pk},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        pw.refresh_from_db()
        self.assertEqual(pw.offer, offer)
        self.assertEqual(pw.milestone, milestone)

    def test_weeks_sorted(self):
        """Weeks are stored sorted and once, whatever order they're posted in;
        the ranges depend on it"""
        week = monday()
        work = factories.PlannedWorkFactory.create(
            weeks=[
                week + dt.timedelta(days=14),
                week,
                week + dt.timedelta(days=7),
                week,
            ]
        )
        work.refresh_from_db()
        self.assertEqual(
            work.weeks, [week + dt.timedelta(days=days) for days in (0, 7, 14)]
        )
        self.assertEqual(len(list(work.ranges)), 1)

    def test_external_work_list_filters_by_provider(self):
        """The external work list filters by the organization providing it"""
        project = factories.ProjectFactory.create()
        printer = factories.OrganizationFactory.create(name="Druckerei Muster")
        other = factories.OrganizationFactory.create(name="Beispiel AG")
        for organization, title in [(printer, "Printing"), (other, "Translation")]:
            ExternalWork.objects.create(
                project=project,
                provided_by=organization,
                created_by=project.owned_by,
                title=title,
                weeks=[monday()],
            )
        self.client.force_login(project.owned_by)
        response = self.client.get(f"/planning/externalwork/?provided_by={printer.pk}")
        self.assertContains(response, "Printing")
        self.assertNotContains(response, "Translation")

    def test_user_planning_milestones_in_the_last_week(self):
        """Milestones later in the last week of the range are shown"""
        last = monday() + dt.timedelta(days=21)
        milestone = factories.MilestoneFactory.create(date=last + dt.timedelta(days=2))
        report = reporting.user_planning(
            milestone.project.owned_by, [monday(), last + dt.timedelta(days=6)]
        )
        self.assertEqual(report["weeks"][-1]["monday"], last)
        self.assertEqual(len(report["projects_offers"]), 1)


class CapacityTest(TestCase):
    def test_capacity(self):
        """Absences without an end date reduce the capacity, holidays on
        weekends and of other working time models don't"""
        week = dt.date(2026, 11, 2)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        factories.AbsenceFactory.create(
            user=user, starts_on=week + dt.timedelta(days=2), ends_on=None, days=1
        )
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=week + dt.timedelta(days=5),
            name="Saturday",
            fraction=Decimal("0.5"),
        )
        Holiday.objects.create(
            working_time_model=factories.WorkingTimeModelFactory.create(),
            date=week + dt.timedelta(days=1),
            name="Elsewhere",
            fraction=1,
        )

        planning = reporting.Planning(weeks=[week], users=[user])
        self.assertEqual(planning.capacity()["total"], [32])

        planning.add_public_holidays()
        self.assertEqual(planning._absences[user], [[]])

        # Absences starting after the last monday are shown as well
        planning.add_absences(Absence.objects.all())
        self.assertEqual(len(planning._absences[user][0]), 1)

    def test_capacity_absences_across_the_range(self):
        """Absences starting before or ending after the weeks shown count
        with their share, those outside of them don't"""
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        week = monday()
        for start, end, days in [
            # Friday before to Monday
            (-3, 0, 2),
            # Friday to Monday after
            (4, 7, 2),
            (-14, -10, 5),
            (14, 18, 5),
        ]:
            factories.AbsenceFactory.create(
                user=user,
                starts_on=week + dt.timedelta(days=start),
                ends_on=week + dt.timedelta(days=end),
                days=days,
            )
        planning = reporting.Planning(weeks=[week], users=[user])
        self.assertEqual(planning.capacity()["total"], [24])

    def test_capacity_after_employment(self):
        """Work planned after the employment ends reduces the capacity below
        zero"""
        week = dt.date(2026, 11, 2)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user,
            date_from=dt.date(2020, 1, 1),
            date_until=week + dt.timedelta(days=4),
            percentage=100,
        )
        factories.PlannedWorkFactory.create(
            user=user, planned_hours=20, weeks=[week, week + dt.timedelta(days=7)]
        )

        planning = reporting.Planning(
            weeks=[week, week + dt.timedelta(days=7)], users=[user]
        )
        self.assertEqual(planning.capacity()["total"], [30, -10])

    def test_capacity_absences_after_employment(self):
        """Absences after the employment's end don't lower the capacity a
        second time: those days have no working days already (like holidays,
        only within the employment)"""
        week = dt.date(2026, 11, 2)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        # Ends on Wednesday
        factories.EmploymentFactory.create(
            user=user,
            date_from=dt.date(2020, 1, 1),
            date_until=week + dt.timedelta(days=2),
            percentage=100,
        )
        # Thursday and Friday, and the whole next week
        factories.AbsenceFactory.create(
            user=user,
            starts_on=week + dt.timedelta(days=3),
            ends_on=week + dt.timedelta(days=4),
            days=2,
        )
        factories.AbsenceFactory.create(
            user=user,
            starts_on=week + dt.timedelta(days=7),
            ends_on=week + dt.timedelta(days=11),
            days=5,
        )

        planning = reporting.Planning(
            weeks=[week, week + dt.timedelta(days=7)], users=[user]
        )
        # 3 days × 8h, nothing after the end
        self.assertEqual(planning.capacity()["total"], [24, 0])
        # The absences in the planning agree
        planning.add_absences(Absence.objects.all())
        report = planning.report()
        self.assertEqual(report["by_week"], [0, 0])
        # ... and don't show up with 0h
        self.assertEqual(report["absences"], [])

    def test_hours_per_week_computed_on_the_fly(self):
        """Work with hours per week stores no total, everything computes it
        from the weeks: queries, the capacity and the comparison with the
        logbook (raw SQL), cutting off future weeks"""
        week = monday()
        weeks = [week + dt.timedelta(days=7 * i) for i in range(-1, 2)]
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        work = factories.PlannedWorkFactory.create(
            user=user, total_hours=None, hours_per_week=5, weeks=weeks
        )
        work.refresh_from_db()
        self.assertEqual((work.total_hours, work.planned_hours), (None, 15))
        self.assertEqual(
            PlannedWork.objects.aggregate(h=Sum(PLANNED_HOURS))["h"], Decimal(15)
        )
        self.assertEqual(
            reporting.Planning(weeks=weeks, users=[user]).capacity()["total"],
            [35, 35, 35],
        )
        report = reporting.planning_vs_logbook(
            [weeks[0], weeks[-1] + dt.timedelta(days=6)], users=[user]
        )
        self.assertAlmostEqual(report["planned"], Decimal(15))

        # Only one of both
        with self.assertRaises(IntegrityError), transaction.atomic():
            PlannedWork.objects.filter(pk=work.pk).update(total_hours=10)

        # The hours per week stay, the total shrinks with the weeks
        PlannedWork.objects.all().delete_after_this_week()
        work.refresh_from_db()
        self.assertEqual(work.weeks, weeks[:2])
        self.assertEqual((work.total_hours, work.planned_hours), (None, 10))

        # The API: the computed total sent back keeps the hours per week, a
        # different one contradicts them, null requires the total
        self.client.force_login(user)
        url = f"/api/planning/work/{work.pk}/"
        response = self.client.patch(
            url,
            {"planned_hours": "10.0", "hours_per_week": "5.0", "weeks": weeks},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        work.refresh_from_db()
        self.assertEqual((work.total_hours, work.planned_hours), (None, 15))
        response = self.client.patch(
            url,
            {"planned_hours": 7, "hours_per_week": 5},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "planned_hours"]
        )
        for data in [
            {"hours_per_week": None},
            {"hours_per_week": None, "weeks": weeks},
        ]:
            response = self.client.patch(url, data, content_type="application/json")
            self.assertEqual(response.status_code, 422)
            self.assertEqual(
                response.json()["detail"][0]["loc"],
                ["body", "data", "hours_per_week"],
            )
        response = self.client.patch(
            url,
            {"hours_per_week": None, "planned_hours": 15},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        work.refresh_from_db()
        self.assertEqual((work.total_hours, work.hours_per_week), (15, None))

        # The total sent with other weeks is the total, also when it's the
        # old computed one
        response = self.client.patch(
            url, {"hours_per_week": 5}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        response = self.client.patch(
            url,
            {"planned_hours": 15, "weeks": weeks[:1]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        work.refresh_from_db()
        self.assertEqual((work.total_hours, work.hours_per_week), (15, None))

    def test_team_planning_members_who_left(self):
        """The team planning shows the capacity of members who left while
        they have planned work in the range, overbooked after they left"""
        team = factories.TeamFactory.create()
        left = factories.UserFactory.create(is_active=False, planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=left, date_from=dt.date(2020, 1, 1), date_until=in_days(-30)
        )
        gone = factories.UserFactory.create(is_active=False)
        active = factories.UserFactory.create(_full_name="Active")
        team.members.add(left, gone, active)
        factories.PlannedWorkFactory.create(
            user=left, planned_hours=20, weeks=[monday() + dt.timedelta(days=7)]
        )
        factories.PlannedWorkFactory.create(
            user=gone, weeks=[monday() - dt.timedelta(days=21)]
        )

        report = reporting.team_planning(team, date_range)
        self.assertEqual(
            sorted(row["user"]["name"] for row in report["capacity"]["by_user"]),
            sorted(["Active", left.get_full_name()]),
        )
        (row,) = [
            row
            for row in report["capacity"]["by_user"]
            if row["user"]["name"] == left.get_full_name()
        ]
        self.assertEqual(min(row["capacity"]), -20)

    def test_weeks_outside_employment(self):
        """Weeks without any employment of people who have employments"""
        from workbench.planning.models import weeks_outside_employment

        week = dt.date(2026, 11, 2)
        user = factories.UserFactory.create()
        weeks = [week, week + dt.timedelta(days=7), week + dt.timedelta(days=14)]
        self.assertEqual(weeks_outside_employment(user, weeks), [])

        factories.EmploymentFactory.create(
            user=user,
            date_from=week + dt.timedelta(days=4),
            date_until=week + dt.timedelta(days=7),
        )
        self.assertEqual(weeks_outside_employment(user, weeks), [weeks[2]])

    def test_weekend_absences(self):
        """Absences on weekends count in their week, in the capacity and the
        shown absences alike; longer absences starting on a weekend start
        with the following week"""
        week = dt.date(2026, 11, 2)
        next_week = week + dt.timedelta(days=7)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        saturday = week + dt.timedelta(days=5)

        def check(absences, capacity, shown):
            Absence.objects.all().delete()
            for starts_on, ends_on, days in absences:
                factories.AbsenceFactory.create(
                    user=user, starts_on=starts_on, ends_on=ends_on, days=days
                )
            planning = reporting.Planning(weeks=[week, next_week], users=[user])
            self.assertEqual(planning.capacity()["total"], capacity)
            planning.add_absences(Absence.objects.all())
            self.assertEqual(
                [sum(row[0] for row in cell) for cell in planning._absences[user]],
                shown,
            )

        check([(saturday, None, 1)], [32, 40], [8, 0])
        check([(saturday, saturday + dt.timedelta(days=1), 1)], [32, 40], [8, 0])
        check([(saturday, next_week + dt.timedelta(days=4), 5)], [40, 0], [0, 40])

    def test_absences_by_weekdays(self):
        """Absences are distributed over their weeks by their weekdays: the
        week in the middle of an absence from a Friday to the Monday two
        weeks later is fully taken"""
        week = dt.date(2026, 11, 2)
        weeks = [week, week + dt.timedelta(days=7), week + dt.timedelta(days=14)]
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        factories.AbsenceFactory.create(
            user=user,
            starts_on=week + dt.timedelta(days=4),
            ends_on=weeks[2],
            days=7,
        )
        planning = reporting.Planning(weeks=weeks, users=[user])
        self.assertEqual(planning.capacity()["total"], [32, 0, 32])
        planning.add_absences(Absence.objects.all())
        self.assertEqual(
            [sum(row[0] for row in cell) for cell in planning._absences[user]],
            [8, 40, 8],
        )

    def test_weekend_absence_before_the_employment(self):
        """An absence starting on the Saturday before an employment starting
        on Sunday has no days within the employment"""
        week = dt.date(2026, 11, 2)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=week + dt.timedelta(days=6), percentage=100
        )
        factories.AbsenceFactory.create(
            user=user,
            starts_on=week + dt.timedelta(days=5),
            ends_on=week + dt.timedelta(days=6),
            days=1,
        )
        planning = reporting.Planning(weeks=[week], users=[user])
        self.assertEqual(planning.capacity()["total"], [0])

    def test_capacity_public_and_company_holiday_on_the_same_day(self):
        """A day is free at most once, like in the annual working time"""
        week = dt.date(2026, 12, 21)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        for kind in [Holiday.Kind.PUBLIC, Holiday.Kind.COMPANY]:
            Holiday.objects.create(
                working_time_model=user.working_time_model,
                date=dt.date(2026, 12, 25),
                name=kind,
                fraction=1,
                kind=kind,
            )

        planning = reporting.Planning(weeks=[week], users=[user])
        self.assertEqual(planning.capacity()["total"], [32])

        planning.add_public_holidays()
        self.assertEqual(sum(row[0] for row in planning._absences[user][0]), 8)

    def test_capacity_corrections(self):
        """Working time corrections aren't absences"""
        week = dt.date(2026, 11, 2)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        Absence.objects.create(
            user=user, starts_on=week, days=3, reason=Absence.CORRECTION
        )

        planning = reporting.Planning(weeks=[week], users=[user])
        self.assertEqual(planning.capacity()["total"], [40])

        planning.add_absences(Absence.objects.all())
        self.assertEqual(planning._absences[user], [[]])

    def test_absences_spanning_more_weeks_than_shown(self):
        """Absences are spread over all their weeks, also those not shown"""
        week = dt.date(2026, 11, 9)
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2020, 1, 1), percentage=100
        )
        Absence.objects.create(
            user=user,
            starts_on=week - dt.timedelta(days=7),
            ends_on=week + dt.timedelta(days=4),
            days=10,
            reason=Absence.VACATION,
        )

        planning = reporting.Planning(weeks=[week], users=[user])
        self.assertEqual(planning.capacity()["total"], [0])
        planning.add_absences(Absence.objects.all())
        self.assertEqual(sum(row[0] for row in planning._absences[user][0]), 40)

    def test_absence_reasons(self):
        """The planning colors absences by their reason"""
        deactivate_all()
        user = factories.UserFactory.create()
        week = monday()
        Absence.objects.create(
            user=user,
            starts_on=week,
            days=1,
            reason=Absence.SICKNESS,
            description="Flu",
        )

        planning = reporting.Planning(weeks=[week], users=[user])
        planning.add_absences(Absence.objects.all())
        [(hours, text, _url, reason)] = planning._absences[user][0]
        self.assertEqual((text, reason), ("sickness", Absence.SICKNESS))
        # People without any employment see their absences with their hours
        self.assertEqual(hours, user.planning_hours_per_day)

    def test_public_holidays(self):
        """Public holidays show how they reduce the person's hours"""
        user = factories.UserFactory.create(planning_hours_per_day=8)
        week = dt.date(2026, 11, 2)
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 1, 1), percentage=80
        )
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=week,
            name="Some holiday",
            fraction=1,
        )

        planning = reporting.Planning(weeks=[week], users=[user])
        planning.add_public_holidays()
        [(_hours, text, _url, _reason)] = planning._absences[user][0]
        self.assertIn("80%", text)

    def test_capacity_employment_changes_during_the_week(self):
        """Employments starting or ending during a week count for the days
        they cover, holidays only within the employment"""
        week = dt.date(2026, 11, 2)
        user = factories.UserFactory.create(_full_name="A", planning_hours_per_day=8)
        # Monday and Tuesday at 50%, the rest of the week at 100%
        factories.EmploymentFactory.create(
            user=user, date_from=dt.date(2026, 1, 1), percentage=50
        )
        factories.EmploymentFactory.create(
            user=user, date_from=week + dt.timedelta(days=2), percentage=100
        )
        # A holiday on the Monday counts with 50%
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=week,
            name="Monday",
            fraction=1,
        )
        newcomer = factories.UserFactory.create(
            _full_name="B", planning_hours_per_day=8
        )
        # Starts on Thursday, a holiday on Tuesday doesn't count
        factories.EmploymentFactory.create(
            user=newcomer, date_from=week + dt.timedelta(days=3), percentage=100
        )
        Holiday.objects.create(
            working_time_model=newcomer.working_time_model,
            date=week + dt.timedelta(days=1),
            name="Tuesday",
            fraction=1,
        )

        planning = reporting.Planning(weeks=[week], users=[user, newcomer])
        capacity = planning.capacity()
        # (2 days − 1 holiday) × 50% × 8h + 3 days × 8h = 4h + 24h
        self.assertEqual(capacity["by_user"][0]["capacity"], [28])
        # Thursday and Friday
        self.assertEqual(capacity["by_user"][1]["capacity"], [16])


class PlannedWorkAdminTest(TestCase):
    def test_total_or_hours_per_week(self):
        """The admin refuses both or neither of the total and the hours per
        week instead of crashing on the constraint"""
        work = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.client.force_login(factories.UserFactory.create(is_admin=True))
        self.enterContext(
            override_settings(
                WORKBENCH=SimpleNamespace(
                    **vars(settings.WORKBENCH) | {"READ_WRITE_ADMIN": True}
                )
            )
        )
        url = f"/admin/planning/plannedwork/{work.pk}/change/"
        data = {
            "project": work.project_id,
            "user": work.user_id,
            "created_by": work.created_by_id,
            "created_at_0": work.created_at.date().isoformat(),
            "created_at_1": "12:00:00",
            "title": work.title,
            "weeks": monday().isoformat(),
            "notes": "",
        }
        for hours in [
            {"total_hours": "20", "hours_per_week": "5"},
            {"total_hours": "", "hours_per_week": ""},
        ]:
            with self.subTest(hours=hours):
                response = self.client.post(url, data | hours)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["errors"])
        response = self.client.post(url, data | {"total_hours": "30"})
        self.assertEqual(response.status_code, 302)
        work.refresh_from_db()
        self.assertEqual(work.total_hours, 30)
