import datetime as dt
import json
import re
from unittest import mock

from django.contrib import messages
from django.test import Client, TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.anonymize import anonymize
from workbench.awt.models import Holiday
from workbench.offers.models import Offer
from workbench.planning.models import ExternalWork, PlannedWork
from workbench.tools.validation import in_days, monday


class PlanningAPITest(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_delete_checks_allow_delete(self):
        """Deleting planned work asks allow_delete() like other deletions"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.client.force_login(pw.user)

        def refuse(cls, instance, request):
            messages.error(request, "Not now.")
            return False

        with mock.patch.object(PlannedWork, "allow_delete", classmethod(refuse)):
            response = self.client.delete(f"/api/planning/work/{pw.pk}/")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["msg"], "Not now.")
        self.assertTrue(PlannedWork.objects.filter(pk=pw.pk).exists())

    def test_anonymized_user_round_trip(self):
        """The user output for planned work of anonymized users can be sent
        back unchanged"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        pw.user.is_active = False
        pw.user.save()
        anonymize(pw.user)
        self.client.force_login(factories.UserFactory.create())
        url = f"/api/planning/work/{pw.pk}/"
        response = self.client.patch(
            url, {"title": "x"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        user = response.json()["planned_work"][0]["user"]
        response = self.client.patch(
            url, {"user": user}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.json())

    def test_context(self):
        """The context contains what's needed to plan and the import schema"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        factories.OfferFactory.create(project=project, status=Offer.DECLINED)
        factories.ServiceFactory.create(
            project=project, offer=offer, title="Design", service_hours=20
        )
        milestone = factories.MilestoneFactory.create(project=project, date=in_days(30))
        factories.PlannedWorkFactory.create(
            project=project, milestone=milestone, weeks=[monday()]
        )
        factories.AbsenceFactory.create(user=project.owned_by, reason="sickness")
        factories.AbsenceFactory.create(starts_on=in_days(-30), ends_on=in_days(-20))
        factories.AbsenceFactory.create(reason="correction")
        inactive = factories.UserFactory.create(is_active=False)
        service_type = factories.service_types().consulting

        url = f"/api/projects/{project.pk}/planning/context/"
        self.assertEqual(self.client.get(url).status_code, 401)

        self.client.force_login(project.owned_by)
        data = self.client.get(url).json()

        self.assertEqual(data["project"]["code"], project.code)
        self.assertEqual([o["code"] for o in data["offers"]], [offer.code])
        self.assertEqual(data["offers"][0]["services"][0]["title"], "Design")
        self.assertEqual(data["milestones"][0]["id"], milestone.pk)
        self.assertEqual(data["milestones"][0]["color"], milestone.color)
        self.assertEqual(data["planned_work"][0]["milestone"], milestone.pk)
        self.assertEqual(data["planned_work"][0]["weeks"], [monday().isoformat()])
        self.assertEqual(
            data["absences"],
            [
                {
                    "user": project.owned_by._short_name,
                    "starts_on": dt.date.today().isoformat(),
                    "ends_on": None,
                    "days": "1.00",
                }
            ],
        )

        # Only active users
        short_names = [user["short_name"] for user in data["users"]]
        self.assertIn(project.owned_by._short_name, short_names)
        self.assertNotIn(inactive._short_name, short_names)
        self.assertEqual(data["project"]["owned_by"], project.owned_by._short_name)
        self.assertNotIn("@", str(data))

        work = data["import_schema"]["$defs"]["PlannedWorkIn"]["properties"]
        self.assertEqual(work["user"]["anyOf"][0]["enum"], short_names)
        self.assertIn(service_type.title, work["service_type"]["anyOf"][0]["enum"])
        self.assertEqual(work["offer"]["anyOf"][0]["enum"], [offer.code])

        self.assertEqual(
            self.client.get("/api/projects/0/planning/context/").status_code, 404
        )

    def test_context_free_hours(self):
        """People's free hours per week, with their employment, holidays,
        absences and all planned work subtracted, from this week for half a
        year or until the project's last milestone (at most two years, as far
        as work may be planned)"""
        project = factories.ProjectFactory.create()
        user = factories.UserFactory.create(planning_hours_per_day=8)
        factories.EmploymentFactory.create(
            user=user, date_from=in_days(-400), percentage=50
        )
        factories.PlannedWorkFactory.create(
            user=user, weeks=[monday()], planned_hours=6
        )
        Holiday.objects.create(
            working_time_model=user.working_time_model,
            date=monday() + dt.timedelta(days=7),
            name="Some holiday",
            fraction=1,
        )
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/planning/context/"

        data = self.client.get(url).json()
        (person,) = (u for u in data["users"] if u["short_name"] == user._short_name)
        free = person["free_hours"]
        self.assertEqual(len(free), 26)
        self.assertEqual(
            [
                free[week.isoformat()]
                for week in [monday(), monday() + dt.timedelta(days=7)]
            ],
            ["14.0", "16.0"],
        )

        factories.MilestoneFactory.create(project=project, date=in_days(7 * 40))
        data = self.client.get(url).json()
        self.assertEqual(len(data["users"][0]["free_hours"]), 41)

        # As far ahead as work may be planned (two years), absences too
        factories.MilestoneFactory.create(project=project, date=in_days(7 * 90))
        factories.AbsenceFactory.create(user=user, starts_on=in_days(7 * 90), days=1)
        data = self.client.get(url).json()
        self.assertEqual(len(data["users"][0]["free_hours"]), 91)
        self.assertEqual(len(data["absences"]), 1)

    def test_import(self):
        """Importing adds milestones and planned work, or nothing at all"""
        project = factories.ProjectFactory.create()
        user = project.owned_by
        offer = factories.OfferFactory.create(project=project)
        declined = factories.OfferFactory.create(project=project, status=Offer.DECLINED)
        existing = factories.MilestoneFactory.create(project=project, date=in_days(90))
        factories.service_types()
        self.client.force_login(user)

        url = f"/api/projects/{project.pk}/planning/import/"
        start = monday() + dt.timedelta(days=14)
        data = {
            "milestones": [
                {"key": "golive", "title": "Go-Live", "date": in_days(60).isoformat()}
            ],
            "planned_work": [
                {
                    "title": "Concept",
                    "user": user._short_name,
                    "service_type": "consulting",
                    "offer": offer.code,
                    "milestone": "golive",
                    # Not a monday, and listed twice
                    "weeks": [
                        (start + dt.timedelta(days=2)).isoformat(),
                        start.isoformat(),
                    ],
                    "planned_hours": 12.2,
                },
                {
                    "title": "Production",
                    # Short names are matched case-insensitively
                    "user": user._short_name.upper(),
                    "service_type": "production",
                    "milestone": existing.pk,
                    "weeks": [start.isoformat()],
                    "planned_hours": 20,
                    "is_provisional": False,
                },
            ],
        }

        response = self.client.post(
            url + "?dry_run=true", data, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["milestones"][0]["id"], None)
        self.assertEqual(result["planned_work"][0]["milestone"], "Go-Live")
        self.assertEqual(
            result["planned_work"][0]["milestone_id"], result["milestones"][0]["id"]
        )
        self.assertEqual(result["planned_work"][0]["weeks"], [start.isoformat()])
        self.assertEqual(result["planned_work"][0]["planned_hours"], "12.2")
        self.assertEqual(result["warnings"], [])
        self.assertEqual(project.planned_work.count(), 0)
        self.assertEqual(project.milestones.count(), 1)

        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        concept, production = project.planned_work.order_by("pk")
        self.assertEqual(concept.milestone.title, "Go-Live")
        self.assertEqual(concept.offer, offer)
        self.assertEqual(concept.created_by, user)
        self.assertTrue(concept.is_provisional)
        self.assertEqual(production.milestone, existing)
        self.assertFalse(production.is_provisional)

        # Invalid references are reported per entry, and nothing is saved
        data["milestones"].append(data["milestones"][0])
        data["planned_work"][0] |= {
            "user": "nobody",
            "service_type": "unknown",
            "offer": declined.code,
            "milestone": "missing",
        }
        data["planned_work"][1]["weeks"] = [in_days(100).isoformat()]
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [error["loc"][2:] for error in response.json()["detail"]],
            [
                ["milestones", 1, "key"],
                ["planned_work", 0, "user"],
                ["planned_work", 0, "service_type"],
                ["planned_work", 0, "offer"],
                ["planned_work", 0, "milestone"],
                ["planned_work", 1, "weeks"],
            ],
        )
        self.assertEqual(project.planned_work.count(), 2)
        self.assertEqual(project.milestones.count(), 2)

        # Work after the milestone is a warning which can be ignored
        response = self.client.post(
            url + "?dry_run=true",
            {"planned_work": [data["planned_work"][1]]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            [(error["loc"][2:], error["code"]) for error in response.json()["detail"]],
            [(["planned_work", 0, "weeks"], "weeks-after-milestone")],
        )
        response = self.client.post(
            url + "?dry_run=true&ignore_warnings=weeks-after-milestone",
            {"planned_work": [data["planned_work"][1]]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)

        # The schema is enforced too
        response = self.client.post(
            url,
            {"planned_work": [{"title": "Nothing else"}]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)

    def test_import_milestone_phase_after_date(self):
        """The phase of a milestone doesn't start after the milestone"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {
                "milestones": [
                    {
                        "key": "golive",
                        "title": "Go-Live",
                        "date": in_days(60).isoformat(),
                        "phase_starts_on": in_days(61).isoformat(),
                    }
                ],
                "planned_work": [],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(project.milestones.count(), 0)

    def test_huge_hours(self):
        """Hours too large for the database are invalid, not a server error"""
        project = factories.ProjectFactory.create()
        factories.service_types()
        work = factories.PlannedWorkFactory.create(project=project, weeks=[monday()])
        self.client.force_login(project.owned_by)
        new = {
            "title": "Concept",
            "user": project.owned_by._short_name,
            "service_type": "consulting",
            "weeks": [monday().isoformat()],
        }
        milestone = {"key": "m", "title": "Go-Live", "date": in_days(60).isoformat()}
        for hours in [5e9, 1e30, float("inf")]:
            for method, url, data in [
                (
                    "post",
                    f"/api/projects/{project.pk}/planning/import/",
                    {"planned_work": [new | {"planned_hours": hours}]},
                ),
                (
                    "post",
                    f"/api/projects/{project.pk}/planning/import/",
                    {"milestones": [milestone | {"estimated_total_hours": hours}]},
                ),
                (
                    "post",
                    f"/api/projects/{project.pk}/planning/work/",
                    new | {"planned_hours": hours},
                ),
                (
                    "patch",
                    f"/api/planning/work/{work.pk}/",
                    {"planned_hours": hours},
                ),
            ]:
                with self.subTest(hours=hours, url=url, data=data):
                    response = getattr(self.client, method)(
                        url, data, content_type="application/json"
                    )
                    self.assertEqual(response.status_code, 422)
                    self.assertTrue(response.json()["detail"][0]["loc"])

    def test_import_milestone_keeps_omitted_fields(self):
        """Updating a milestone keeps the phase and hours which aren't given"""
        project = factories.ProjectFactory.create()
        milestone = factories.MilestoneFactory.create(
            project=project,
            date=in_days(60),
            phase_starts_on=in_days(30),
            estimated_total_hours=40,
        )
        self.client.force_login(project.owned_by)
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {
                "milestones": [
                    {
                        "id": milestone.pk,
                        "title": "Launch",
                        "date": in_days(70).isoformat(),
                    }
                ],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        milestone.refresh_from_db()
        self.assertEqual(milestone.date, in_days(70))
        self.assertEqual(milestone.phase_starts_on, in_days(30))
        self.assertEqual(milestone.estimated_total_hours, 40)

    def test_import_work_on_deleted_milestone(self):
        """Work can't be put on a milestone which is deleted in the same
        import"""
        project = factories.ProjectFactory.create()
        user = factories.UserFactory.create(_short_name="ab")
        service_type = factories.service_types().consulting
        milestone = factories.MilestoneFactory.create(project=project, date=in_days(60))
        self.client.force_login(project.owned_by)
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {
                "planned_work": [
                    {
                        "title": "Design",
                        "user": user.get_short_name(),
                        "service_type": service_type.title,
                        "planned_hours": 10,
                        "weeks": [monday().isoformat()],
                        "milestone": milestone.pk,
                    }
                ],
                "delete_milestones": [milestone.pk],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [error["loc"][2:] for error in response.json()["detail"]],
            [["planned_work", 0, "milestone"]],
        )
        self.assertTrue(project.milestones.exists())

    def test_import_changes_work_of_deleted_milestone(self):
        """Work changed without mentioning its milestone, which the import
        deletes, stays without milestone, the dry run says so"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        pw.milestone = factories.MilestoneFactory.create(
            project=pw.project, date=in_days(60)
        )
        pw.save()
        self.client.force_login(pw.project.owned_by)
        for params in ["?dry_run=true", ""]:
            response = self.client.post(
                f"/api/projects/{pw.project_id}/planning/import/{params}",
                {
                    "planned_work": [{"id": pw.pk, "title": "Changed"}],
                    "delete_milestones": [pw.milestone_id],
                },
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
            [work] = response.json()["planned_work"]
            self.assertIsNone(work["milestone_id"])
        pw.refresh_from_db()
        self.assertEqual((pw.title, pw.milestone), ("Changed", None))

    def test_import_changes_only_the_date_of_a_milestone(self):
        """Milestones keep the fields left out like planned work, new ones
        need them"""
        milestone = factories.MilestoneFactory.create(date=in_days(30))
        self.client.force_login(milestone.project.owned_by)
        url = f"/api/projects/{milestone.project_id}/planning/import/"

        def errors(item):
            response = self.client.post(
                url, {"milestones": [item]}, content_type="application/json"
            )
            return response.status_code, response.json().get("detail")

        date = in_days(60).isoformat()
        self.assertEqual(errors({"id": milestone.pk, "date": date})[0], 200)
        title = milestone.title
        milestone.refresh_from_db()
        self.assertEqual((milestone.title, milestone.date), (title, in_days(60)))

        self.assertEqual(errors({"id": milestone.pk, "title": "Launch"})[0], 200)
        milestone.refresh_from_db()
        self.assertEqual((milestone.title, milestone.date), ("Launch", in_days(60)))

        self.assertEqual(errors({"id": milestone.pk, "date": None})[0], 422)
        status, [error] = errors({"date": date})
        self.assertEqual(status, 422)
        self.assertIn("require title", error["msg"])

    def test_import_deletes_same_id_twice(self):
        """Deleting the same milestone or planned work twice is an error, not
        a crash which only the import has and the check hasn't"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        milestone = factories.MilestoneFactory.create(
            project=pw.project, date=in_days(30)
        )
        for key, pk in [
            ("delete_milestones", milestone.pk),
            ("delete_planned_work", pw.pk),
        ]:
            with self.subTest(key=key):
                response = self.client.post(
                    f"/api/projects/{pw.project_id}/planning/import/?dry_run=true",
                    json.dumps({key: [pk, pk]}),
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422)
                [error] = response.json()["detail"]
                self.assertEqual(error["loc"], ["body", "data", key, 1])
                self.assertIn(f"{pk} is listed twice", error["msg"])

    def test_import_updates_and_deletes_same_work(self):
        """Planned work can't be updated and deleted in the same import, the
        deletion would win silently"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.client.force_login(pw.project.owned_by)
        response = self.client.post(
            f"/api/projects/{pw.project.pk}/planning/import/",
            {
                "planned_work": [{"id": pw.pk, "planned_hours": 5}],
                "delete_planned_work": [pw.pk],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [error["loc"][2:] for error in response.json()["detail"]],
            [["delete_planned_work", 0]],
        )
        self.assertTrue(type(pw).objects.filter(pk=pw.pk).exists())

    def test_import_same_id_twice(self):
        """Milestones and planned work can't be listed twice, the last entry
        would win silently"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        milestone = factories.MilestoneFactory.create(
            project=pw.project, date=in_days(30)
        )
        self.client.force_login(pw.project.owned_by)
        date = milestone.date.isoformat()
        response = self.client.post(
            f"/api/projects/{pw.project.pk}/planning/import/",
            {
                "milestones": [
                    {"id": milestone.pk, "title": "B", "date": date},
                    {"id": milestone.pk, "title": "C", "date": date},
                ],
                "planned_work": [
                    {"id": pw.pk, "planned_hours": 5},
                    {"id": pw.pk, "planned_hours": 7},
                ],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(
            [error["loc"][2:] for error in response.json()["detail"]],
            [["milestones", 1, "id"], ["planned_work", 1, "id"]],
        )

    def test_deletions_delete_emptied_milestones(self):
        """Deleting planned work through the API deletes its future
        milestones left without work, also those deleted explicitly; the
        responses list them, also in dry runs"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        def work():
            milestone = factories.MilestoneFactory.create(
                project=project, date=in_days(60)
            )
            return factories.PlannedWorkFactory.create(
                project=project, milestone=milestone, weeks=[monday()]
            )

        deleted = work()
        url = f"/api/planning/work/{deleted.pk}/"
        for query in ["?dry_run=1", ""]:
            response = self.client.delete(url + query)
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(
                response.json()["deleted_milestones"], [deleted.milestone_id]
            )
        self.assertFalse(project.milestones.exists())

        imported, both = work(), work()
        data = {
            "delete_planned_work": [imported.pk, both.pk],
            "delete_milestones": [both.milestone_id],
        }
        for query in ["?dry_run=1", ""]:
            response = self.client.post(
                f"/api/projects/{project.pk}/planning/import/{query}",
                data,
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(
                sorted(response.json()["deleted_milestones"]),
                sorted([imported.milestone_id, both.milestone_id]),
            )
        self.assertFalse(project.milestones.exists())

        # Milestones in the same import stay
        kept = work()
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {
                "milestones": [
                    {
                        "id": kept.milestone_id,
                        "title": "Renamed",
                        "date": in_days(60).isoformat(),
                    }
                ],
                "delete_planned_work": [kept.pk],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(
            list(project.milestones.values_list("title", flat=True)), ["Renamed"]
        )

    def test_import_and_batch_report_deleted_milestones(self):
        """The import reports the milestones its own changes leave empty, not
        those it fills again; the batch route reports them too"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        emptied, filled, other = (
            factories.MilestoneFactory.create(project=project, date=in_days(60))
            for _i in range(3)
        )

        def work(milestone=None):
            return factories.PlannedWorkFactory.create(
                project=project, milestone=milestone, weeks=[monday()]
            )

        a, b = work(emptied), work(emptied)
        c, d = work(filled), work()
        data = {
            "planned_work": [
                {"id": b.pk, "milestone": other.pk},
                {"id": d.pk, "milestone": filled.pk},
            ],
            "delete_planned_work": [a.pk, c.pk],
        }
        for query in ["?dry_run=1", ""]:
            response = self.client.post(
                f"/api/projects/{project.pk}/planning/import/{query}",
                data,
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json()["deleted_milestones"], [emptied.pk])
        self.assertEqual(set(project.milestones.all()), {filled, other})

        for change in [
            {"delete": True},
            {"project": factories.ProjectFactory.create().pk},
        ]:
            milestone = factories.MilestoneFactory.create(
                project=project, date=in_days(60)
            )
            pw = work(milestone)
            for query in ["?dry_run=1", ""]:
                response = self.client.post(
                    f"/api/planning/work/batch/{query}",
                    {"work": [pw.pk]} | change,
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["deleted_milestones"], [milestone.pk])
            self.assertFalse(project.milestones.filter(pk=milestone.pk).exists())

    def test_import_unchanged_context(self):
        """Planned work sent back unchanged is accepted, also with users who
        left and offers which have been declined since"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        left = factories.UserFactory.create(_short_name="zz")
        factories.PlannedWorkFactory.create(
            project=project, user=left, weeks=[monday()]
        )
        factories.EmploymentFactory.create(
            user=left,
            date_from=dt.date(2020, 1, 1),
            date_until=monday() - dt.timedelta(days=1),
        )
        factories.PlannedWorkFactory.create(
            project=project, offer=offer, weeks=[monday()]
        )
        left.is_active = False
        left.save()
        offer.status = Offer.DECLINED
        offer.save()
        self.client.force_login(project.owned_by)

        context = self.client.get(
            f"/api/projects/{project.pk}/planning/context/"
        ).json()
        self.assertEqual(
            {pw["user"] for pw in context["planned_work"]},
            {"zz", project.planned_work.exclude(user=left).get().user._short_name},
        )
        # The schema allows sending them back (structured output enforces it)
        schema = json.dumps(context["import_schema"])
        self.assertIn('"zz"', schema)
        self.assertIn(f'"{offer.code}"', schema)
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {"milestones": [], "planned_work": context["planned_work"]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

        # Changing to them isn't possible
        pw = project.planned_work.exclude(user=left).get()
        response = self.client.patch(
            f"/api/planning/work/{pw.pk}/",
            {"user": "zz"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)

    def test_import_milestone_colors(self):
        """The context's milestones can be sent back with their color, the
        import sets colors like the milestone routes"""
        project = factories.ProjectFactory.create()
        milestone = factories.MilestoneFactory.create(
            project=project, date=in_days(30), color="#e03131"
        )
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/planning/import/"
        context = self.client.get(
            f"/api/projects/{project.pk}/planning/context/"
        ).json()
        response = self.client.post(
            url,
            {"milestones": context["milestones"], "planned_work": []},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

        response = self.client.post(
            url,
            {
                "milestones": [
                    {"id": milestone.pk, "title": "Launch", "date": in_days(30)},
                    {
                        "key": "new",
                        "title": "Go",
                        "date": in_days(40),
                        "color": "#1098ad",
                    },
                ]
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        milestone.refresh_from_db()
        # Kept when left out
        self.assertEqual(milestone.color, "#e03131")
        self.assertEqual(project.milestones.get(title="Go").color, "#1098ad")

        response = self.client.post(
            url,
            {
                "milestones": [
                    {"key": "x", "title": "X", "date": in_days(40), "color": "#123456"}
                ]
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"],
            ["body", "data", "milestones", 0, "color"],
        )

    def test_import_unchanged_user_without_short_name(self):
        """Planned work of users without a short name has a null user in the
        context, sending it back unchanged works but null never sets a user"""
        project = factories.ProjectFactory.create()
        anonymous = factories.UserFactory.create(_short_name="")
        pw = factories.PlannedWorkFactory.create(
            project=project, user=anonymous, weeks=[monday()]
        )
        other = factories.PlannedWorkFactory.create(project=project, weeks=[monday()])
        self.client.force_login(project.owned_by)

        context = self.client.get(
            f"/api/projects/{project.pk}/planning/context/"
        ).json()
        work = {item["id"]: item for item in context["planned_work"]}
        self.assertIsNone(work[pw.pk]["user"])
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {"milestones": [], "planned_work": context["planned_work"]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        pw.refresh_from_db()
        self.assertEqual(pw.user, anonymous)

        # Null doesn't remove the user of other planned work
        response = self.client.patch(
            f"/api/planning/work/{other.pk}/",
            {"user": None},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)

    def test_import_page(self):
        """The import page contains the prompt and is linked from the planning"""
        project = factories.ProjectFactory.create(title="Relaunch für Kunde")
        offer = factories.OfferFactory.create(project=project)
        self.client.force_login(project.owned_by)

        response = self.client.get(project.urls["planning"])
        self.assertContains(response, project.urls["planning_import"])

        response = self.client.get(project.urls["planning_import"])
        self.assertContains(response, "Relaunch für Kunde")
        self.assertContains(response, offer.code)
        self.assertContains(response, "PlannedWorkIn")
        self.assertContains(response, f"/api/projects/{project.pk}/planning/import/")
        self.assertNotContains(response, project.owned_by.email)

        # What the import deletes is shown by name, not only by ID
        pw = factories.PlannedWorkFactory.create(
            project=project, title="Wireframes", planned_hours=7, weeks=[monday()]
        )
        response = self.client.get(project.urls["planning_import"])
        self.assertIn("Wireframes", response.context["existing"]["planned_work"][pw.pk])
        self.assertContains(response, 'id="planning-existing"')

    def test_import_csrf(self):
        """Session authenticated requests need a CSRF token"""
        project = factories.ProjectFactory.create()
        client = Client(enforce_csrf_checks=True)
        client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/planning/import/?dry_run=true"

        response = client.post(url, {}, content_type="application/json")
        self.assertEqual(response.status_code, 403)

        client.get(project.urls["planning_import"])  # Sets the CSRF cookie
        response = client.post(
            url,
            {},
            content_type="application/json",
            headers={"X-CSRFToken": client.cookies["csrftoken"].value},
        )
        self.assertEqual(response.status_code, 200)

    def test_create_with_hours_per_week(self):
        """New work takes hours per week instead of the total, also in the
        import"""
        project = factories.ProjectFactory.create()
        factories.service_types()
        self.client.force_login(project.owned_by)
        new = {
            "title": "Concept",
            "user": project.owned_by._short_name,
            "service_type": "consulting",
            "weeks": [monday().isoformat(), in_days(7 - monday().weekday())],
            "hours_per_week": 5,
        }
        for url, data in [
            (f"/api/projects/{project.pk}/planning/work/", new),
            (f"/api/projects/{project.pk}/planning/import/", {"planned_work": [new]}),
        ]:
            with self.subTest(url=url):
                response = self.client.post(url, data, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                work = response.json()["planned_work"][0]
                self.assertEqual(
                    (work["planned_hours"], work["hours_per_week"]), ("10.0", "5.0")
                )
        # Neither is still refused
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/work/",
            {key: value for key, value in new.items() if key != "hours_per_week"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)

    def test_more_decimal_places(self):
        """Hours with more than one decimal place are refused like in offers,
        not rounded"""
        project = factories.ProjectFactory.create()
        factories.service_types()
        work = factories.PlannedWorkFactory.create(project=project, weeks=[monday()])
        self.client.force_login(project.owned_by)
        new = {
            "title": "Concept",
            "user": project.owned_by._short_name,
            "service_type": "consulting",
            "weeks": [monday().isoformat()],
        }
        milestone = {"key": "m", "title": "Go-Live", "date": in_days(60).isoformat()}
        for method, url, data, field in [
            (
                "post",
                f"/api/projects/{project.pk}/planning/import/",
                {"planned_work": [new | {"planned_hours": "2.25"}]},
                "planned_hours",
            ),
            (
                "post",
                f"/api/projects/{project.pk}/planning/import/",
                {"milestones": [milestone | {"estimated_total_hours": "2.25"}]},
                "estimated_total_hours",
            ),
            (
                "post",
                f"/api/projects/{project.pk}/planning/work/",
                new | {"hours_per_week": "2.25"},
                "hours_per_week",
            ),
            (
                "patch",
                f"/api/planning/work/{work.pk}/",
                {"planned_hours": "2.25"},
                "planned_hours",
            ),
        ]:
            with self.subTest(url=url, data=data):
                response = getattr(self.client, method)(
                    url, data, content_type="application/json"
                )
                self.assertEqual(response.status_code, 422, response.content)
                self.assertEqual(response.json()["detail"][0]["loc"][-1], field)
        work.refresh_from_db()
        self.assertEqual(work.total_hours, 20)

    def test_weekly_hours_round_trip(self):
        """An unchanged total keeps weekly hours, an explicit new total replaces them."""
        work = factories.PlannedWorkFactory.create(
            weeks=[monday()], total_hours=None, hours_per_week=5
        )
        self.client.force_login(work.user)
        url = f"/api/planning/work/{work.pk}/"
        for total, weekly in [(5, 5), (7, None)]:
            response = self.client.patch(
                url, {"planned_hours": total}, content_type="application/json"
            )
            self.assertEqual(response.status_code, 200, response.content)
            work.refresh_from_db()
            self.assertEqual(work.hours_per_week, weekly)
            self.assertEqual(work.planned_hours, total)

    def test_drag_csrf(self):
        """Dragging work in the planning saves it with the page's CSRF token"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        client = Client(enforce_csrf_checks=True)
        client.force_login(pw.user)

        response = client.get(pw.project.urls["planning"])
        token = re.search(r'data-csrf-token="([^"]+)"', response.content.decode())
        week = monday() + dt.timedelta(days=7)
        response = client.patch(
            f"/api/planning/work/{pw.pk}/",
            {"weeks": [week.isoformat()]},
            content_type="application/json",
            headers={"X-CSRFToken": token[1]},
        )
        self.assertEqual(response.status_code, 200)
        pw.refresh_from_db()
        self.assertEqual(pw.weeks, [week])

    def test_null_for_required_fields(self):
        """Fields which can't be empty reject null"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.client.force_login(pw.user)
        for field in [
            "title",
            "user",
            "weeks",
            "planned_hours",
            "is_provisional",
        ]:
            with self.subTest(field=field):
                response = self.client.patch(
                    f"/api/planning/work/{pw.pk}/",
                    {field: None},
                    content_type="application/json",
                )
                self.assertEqual(response.status_code, 422)
                self.assertEqual(
                    response.json()["detail"][0]["msg"],
                    "This field cannot be null.",
                )

    def test_export_of_project_with_date_far_away(self):
        """The error names the period which the project's dates cover"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        factories.MilestoneFactory.create(
            project=pw.project, date=dt.date(2010, 3, 1), title="Launch"
        )
        self.client.force_login(pw.user)
        response = self.client.get(f"/api/planning/export/?project={pw.project_id}")
        self.assertEqual(response.status_code, 422)
        [error] = response.json()["detail"]
        self.assertEqual(error["loc"], ["query", "project"])
        self.assertIn("starts on 01.03.2010", error["msg"])

    def test_export_at_most_ten_years(self):
        """Exports cover at most ten years, they list every week"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.get(
            "/api/planning/export/?since=2020-01-01&until=2029-12-31"
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.get(
            "/api/planning/export/?since=2020-01-01&until=2030-01-07"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["query", "until"])

        # Also the period of a project's planned work
        work = factories.PlannedWorkFactory.create(
            weeks=[monday(), monday(in_days(11 * 365))]
        )
        response = self.client.get(f"/api/planning/export/?project={work.project_id}")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["query", "project"])

    def test_export_project_with_phase(self):
        """A project's export starts with the phase of its milestones, like
        its planning"""
        milestone = factories.MilestoneFactory.create(
            date=in_days(60), phase_starts_on=in_days(20)
        )
        self.client.force_login(milestone.project.owned_by)
        data = self.client.get(
            f"/api/planning/export/?project={milestone.project_id}"
        ).json()
        self.assertEqual(data["since"], monday(in_days(20)).isoformat())
        self.assertEqual(data["milestones"][0]["id"], milestone.pk)

    def test_export_project_with_milestones_after_work(self):
        """A project's export covers its milestones and external work after
        the planned work too, like its planning"""
        project = factories.ProjectFactory.create()
        week = monday(in_days(14))
        factories.PlannedWorkFactory.create(project=project, weeks=[week])
        milestone = factories.MilestoneFactory.create(
            project=project, date=week + dt.timedelta(days=9)
        )
        ExternalWork.objects.create(
            project=project,
            provided_by=factories.OrganizationFactory.create(),
            created_by=project.owned_by,
            title="Feedback",
            weeks=[week + dt.timedelta(days=21)],
        )
        self.client.force_login(project.owned_by)

        response = self.client.get(f"/api/planning/export/?project={project.pk}")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual([m["id"] for m in data["milestones"]], [milestone.pk])
        self.assertEqual([ew["title"] for ew in data["external_work"]], ["Feedback"])
        self.assertEqual(data["since"], week.isoformat())
        self.assertEqual(data["until"], (week + dt.timedelta(days=27)).isoformat())
        self.assertEqual(len(data["weeks"]), 4)

    def test_export(self):
        """Planned work, milestones and capacity of a period or a project"""
        user = factories.UserFactory.create(_short_name="ab")
        factories.EmploymentFactory.create(user=user, date_from=in_days(-30))
        project = factories.ProjectFactory.create(
            campaign=factories.CampaignFactory.create()
        )
        week = monday()
        work = factories.PlannedWorkFactory.create(
            project=project,
            user=user,
            title="Design",
            planned_hours=20,
            weeks=[week, week + dt.timedelta(days=7)],
        )
        later = factories.PlannedWorkFactory.create(
            project=project,
            title="Launch",
            planned_hours=5,
            weeks=[week + dt.timedelta(days=140)],
            is_provisional=True,
        )
        milestone = factories.MilestoneFactory.create(
            project=project, date=week + dt.timedelta(days=11)
        )
        self.client.force_login(user)

        data = self.client.get("/api/planning/export/").json()
        self.assertEqual(data["since"], week.isoformat())
        self.assertEqual(len(data["weeks"]), 12)
        self.assertEqual([w["id"] for w in data["planned_work"]], [work.id])
        # Like everywhere: the hours per week only of work stored per week,
        # the average of all
        self.assertEqual(data["planned_work"][0]["hours_per_week"], None)
        self.assertEqual(data["planned_work"][0]["average_hours_per_week"], "10.0")
        self.assertEqual(data["weeks"][0]["planned"], "10.0")
        self.assertEqual([m["id"] for m in data["milestones"]], [milestone.id])
        self.assertIsNone(data["capacity"])

        # A project's whole planning
        data = self.client.get("/api/planning/export/", {"project": project.pk}).json()
        self.assertEqual([w["id"] for w in data["planned_work"]], [work.id, later.id])
        self.assertEqual(len(data["weeks"]), 21)
        self.assertEqual(data["weeks"][-1]["provisional"], "5.0")
        data = self.client.get(
            "/api/planning/export/", {"campaign": project.campaign_id}
        )
        self.assertEqual(len(data.json()["planned_work"]), 2)

        # Capacity of users, the period overrides the project's
        data = self.client.get(
            "/api/planning/export/",
            {
                "user": "ab",
                "since": week.isoformat(),
                "until": week.isoformat(),
            },
        ).json()
        self.assertEqual(len(data["weeks"]), 1)
        self.assertEqual(data["planned_work"][0]["hours_in_period"], "10.0")
        [capacity] = data["capacity"]
        self.assertEqual(capacity["user"], "ab")
        self.assertEqual(list(capacity["weeks"]), [week.isoformat()])

        data = self.client.get("/api/planning/export/", {"project": 0}).json()
        self.assertEqual(data["since"], None)
        self.assertEqual(data["planned_work"], [])

        # Members who left get capacity while they have planned work in the
        # period, like in the team planning
        team = factories.TeamFactory.create()
        left = factories.UserFactory.create(_short_name="zz", is_active=False)
        gone = factories.UserFactory.create(_short_name="yy", is_active=False)
        team.members.set([user, left, gone])
        factories.PlannedWorkFactory.create(project=project, user=left, weeks=[week])
        data = self.client.get(
            "/api/planning/export/",
            {"team": team.name, "since": week.isoformat(), "until": week.isoformat()},
        ).json()
        self.assertEqual(
            sorted(capacity["user"] for capacity in data["capacity"]), ["ab", "zz"]
        )

    def test_update_and_delete_by_import(self):
        """Entries with an ID update existing ones, deletions are explicit"""
        project = factories.ProjectFactory.create()
        factories.service_types()
        milestone = factories.MilestoneFactory.create(project=project, date=in_days(60))
        pw = factories.PlannedWorkFactory.create(
            project=project, weeks=[monday()], planned_hours=10, is_provisional=True
        )
        doomed = factories.PlannedWorkFactory.create(project=project, weeks=[monday()])
        other = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/planning/import/"

        # The context has the IDs for the round trip
        context = self.client.get(f"/api/projects/{project.pk}/planning/context/")
        self.assertEqual(
            {row["id"] for row in context.json()["planned_work"]}, {pw.pk, doomed.pk}
        )

        response = self.client.post(
            url,
            {
                "milestones": [
                    {
                        "id": milestone.pk,
                        "title": "Launch",
                        "date": in_days(70).isoformat(),
                    }
                ],
                "planned_work": [{"id": pw.pk, "is_provisional": False}],
                "delete_planned_work": [doomed.pk],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        pw.refresh_from_db()
        milestone.refresh_from_db()
        self.assertFalse(pw.is_provisional)
        self.assertEqual(pw.planned_hours, 10)  # Left out, kept
        self.assertEqual(milestone.title, "Launch")
        self.assertFalse(project.planned_work.filter(pk=doomed.pk).exists())

        # Other projects' work can't be changed or deleted through this project
        response = self.client.post(
            url,
            {
                "planned_work": [{"id": other.pk, "is_provisional": False}],
                "delete_planned_work": [other.pk],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(len(response.json()["detail"]), 2)

    def test_weeks_too_far_ahead(self):
        """Weeks more than two years ahead are refused (e.g. typos), the web
        form only offers 80 weeks but the API takes any"""
        project = factories.ProjectFactory.create()
        factories.service_types()
        self.client.force_login(project.owned_by)

        def create(week):
            return self.client.post(
                f"/api/projects/{project.pk}/planning/work/",
                {
                    "title": "Concept",
                    "user": project.owned_by._short_name,
                    "service_type": "consulting",
                    "weeks": [week.isoformat()],
                    "planned_hours": 8,
                },
                content_type="application/json",
            )

        response = create(monday() + dt.timedelta(days=7 * 105))
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["detail"][0]["loc"][-1], "weeks")
        response = create(monday() + dt.timedelta(days=7 * 100))
        self.assertEqual(response.status_code, 200, response.content)

        # Moving in batches is refused too, stored weeks stay saveable
        (pw,) = project.planned_work.all()
        response = self.client.post(
            "/api/planning/work/batch/?ignore_warnings=weeks-outside-employment",
            {"work": [pw.pk], "move_by_weeks": 5},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["detail"][0]["loc"][-1], "move_by_weeks")

        far = monday() + dt.timedelta(days=7 * 110)
        type(pw).objects.filter(pk=pw.pk).update(weeks=[far])
        response = self.client.patch(
            f"/api/planning/work/{pw.pk}/",
            {"title": "Renamed", "weeks": [far.isoformat()]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_milestones_too_far_ahead(self):
        """Milestones more than two years ahead are refused like weeks (e.g.
        typos stretching the planning), stored dates stay saveable"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        def create(date):
            return self.client.post(
                f"/api/projects/{project.pk}/planning/milestones/",
                {"title": "Launch", "date": date.isoformat()},
                content_type="application/json",
            )

        response = create(monday() + dt.timedelta(days=7 * 105))
        self.assertEqual(response.status_code, 422, response.content)
        self.assertEqual(response.json()["detail"][0]["loc"][-1], "date")
        response = create(monday() + dt.timedelta(days=7 * 100))
        self.assertEqual(response.status_code, 200, response.content)

        (milestone,) = project.milestones.all()
        far = monday() + dt.timedelta(days=7 * 110)
        type(milestone).objects.filter(pk=milestone.pk).update(date=far)
        response = self.client.patch(
            f"/api/planning/milestones/{milestone.pk}/",
            {"title": "Renamed", "date": far.isoformat()},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_single_planned_work(self):
        """Planned work is added, changed and deleted one by one"""
        project = factories.ProjectFactory.create()
        factories.service_types()
        user = project.owned_by
        self.client.force_login(user)

        response = self.client.post(
            f"/api/projects/{project.pk}/planning/work/",
            {
                "title": "Concept",
                "user": user._short_name,
                "service_type": "consulting",
                "weeks": [monday().isoformat()],
                "planned_hours": 8,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        (created,) = response.json()["planned_work"]
        self.assertTrue(created["is_provisional"])
        url = f"/api/planning/work/{created['id']}/"

        response = self.client.patch(
            url,
            {
                "is_provisional": False,
                "weeks": [(monday() + dt.timedelta(days=7)).isoformat()],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        (updated,) = response.json()["planned_work"]
        self.assertFalse(updated["is_provisional"])
        # Sorted like the export, also when stored unsorted (web forms save
        # them in the submitted order)
        weeks = [monday() + dt.timedelta(days=7 * n) for n in (3, 1)]
        type(project.planned_work.get()).objects.update(weeks=weeks)
        response = self.client.patch(url, {}, content_type="application/json")
        (updated,) = response.json()["planned_work"]
        self.assertEqual(updated["weeks"], [week.isoformat() for week in sorted(weeks)])
        self.assertEqual(updated["title"], "Concept")
        self.assertEqual(updated["planned_hours"], "8.0")

        response = self.client.patch(
            url, {"user": "nobody"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)

        response = self.client.delete(url + "?dry_run=true")
        self.assertEqual(response.json()["deleted_planned_work"], [created["id"]])
        self.assertTrue(project.planned_work.exists())
        self.client.delete(url)
        self.assertFalse(project.planned_work.exists())

    def test_planned_work_service_type_and_declined_offer(self):
        """Like the form, planned work needs a service type and declined
        offers are a warning which can be ignored"""
        service_types = factories.service_types()
        pw = factories.PlannedWorkFactory.create(
            weeks=[monday()], service_type=service_types.consulting
        )
        declined = factories.OfferFactory.create(
            project=pw.project, status=Offer.DECLINED
        )
        self.client.force_login(pw.user)
        url = f"/api/planning/work/{pw.pk}/"

        response = self.client.patch(
            url, {"service_type": None}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        (error,) = response.json()["detail"]
        self.assertEqual(error["loc"], ["body", "data", "service_type"])

        response = self.client.patch(
            url, {"offer": declined.code}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        (error,) = response.json()["detail"]
        self.assertEqual(error["code"], "offer-is-declined")
        self.assertEqual(error["loc"], ["body", "data", "offer"])

        response = self.client.patch(
            url + "?ignore_warnings=offer-is-declined",
            {"offer": declined.code},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        pw.refresh_from_db()
        self.assertEqual(pw.offer, declined)

        response = self.client.post(
            f"/api/projects/{pw.project.pk}/planning/work/"
            "?ignore_warnings=offer-is-declined&dry_run=true",
            {
                "title": "Concept",
                "user": pw.user._short_name,
                "service_type": "consulting",
                "offer": declined.code,
                "weeks": [monday().isoformat()],
                "planned_hours": 8,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def batch(self, data, query=""):
        return self.client.post(
            f"/api/planning/work/batch/{query}", data, content_type="application/json"
        )

    def test_batch_update(self):
        """Planned work of several projects is changed at once, through the
        web interface's batch form"""
        leaving = factories.UserFactory.create(_short_name="ub")
        taking_over = factories.UserFactory.create(_short_name="aha")
        week = monday() + dt.timedelta(days=7)
        first = factories.PlannedWorkFactory.create(
            user=leaving, weeks=[week], is_provisional=True
        )
        second = factories.PlannedWorkFactory.create(
            user=leaving, weeks=[week, week + dt.timedelta(days=7)]
        )
        other = factories.PlannedWorkFactory.create(user=leaving, weeks=[week])
        self.assertNotEqual(first.project, second.project)
        self.client.force_login(taking_over)

        data = {
            "work": [first.pk, second.pk],
            "assign_to": "AHA",
            "move_by_weeks": 1,
            "provisional": False,
        }
        response = self.batch(data, "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(
            [
                (pw["id"], pw["user"], pw["is_provisional"])
                for pw in result["planned_work"]
            ],
            [(first.pk, "aha", False), (second.pk, "aha", False)],
        )
        self.assertEqual(
            result["planned_work"][1]["weeks"],
            [
                (week + dt.timedelta(days=7)).isoformat(),
                (week + dt.timedelta(days=14)).isoformat(),
            ],
        )
        first.refresh_from_db()
        self.assertEqual(first.user, leaving)

        response = self.batch(data)
        self.assertEqual(response.status_code, 200, response.content)
        for pw in [first, second, other]:
            pw.refresh_from_db()
        self.assertEqual(
            [first.user, second.user, other.user], [taking_over, taking_over, leaving]
        )
        self.assertEqual(first.weeks, [week + dt.timedelta(days=7)])
        self.assertFalse(first.is_provisional)
        self.assertEqual(other.weeks, [week])

    def test_batch_update_refused(self):
        """The batch form's rules apply: active users, open projects, no new
        weeks on closed projects"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        inactive = factories.UserFactory.create(_short_name="old", is_active=False)
        closed = factories.ProjectFactory.create(closed_on=dt.date.today())
        self.client.force_login(pw.user)

        for data, loc in [
            ({"work": []}, "work"),
            ({"work": [pw.pk + 1]}, "work"),
            ({"work": [pw.pk], "assign_to": inactive._short_name}, "assign_to"),
            ({"work": [pw.pk], "project": closed.code}, "project"),
            ({"work": [pw.pk], "project": "2099-9999"}, "project"),
            ({"work": [pw.pk], "move_by_weeks": 10**9}, "move_by_weeks"),
            ({"work": [pw.pk], "move_by_weeks": -(10**9)}, "move_by_weeks"),
        ]:
            with self.subTest(data=data):
                response = self.batch(data)
                self.assertEqual(response.status_code, 422, response.content)
                (error,) = response.json()["detail"]
                self.assertEqual(error["loc"], ["body", "data", loc])

        pw.project.closed_on = dt.date.today()
        pw.project.save()
        response = self.batch({"work": [pw.pk], "move_by_weeks": 2})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["body", "data", "move_by_weeks"],
                    "msg": "The project is closed.",
                }
            ],
        )

    def test_weeks_outside_employment(self):
        """Planning work for weeks after someone's employment ends is a warning
        which can be ignored, in the single endpoints and the batch update"""
        pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        factories.EmploymentFactory.create(
            user=pw.user,
            date_from=dt.date(2020, 1, 1),
            date_until=monday() + dt.timedelta(days=4),
        )
        self.client.force_login(pw.user)
        url = f"/api/planning/work/{pw.pk}/"
        next_week = (monday() + dt.timedelta(days=7)).isoformat()

        response = self.client.patch(
            url, {"weeks": [next_week]}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422, response.content)
        (error,) = response.json()["detail"]
        self.assertEqual(error["code"], "weeks-outside-employment")
        self.assertEqual(error["loc"], ["body", "data", "weeks"])

        response = self.batch({"work": [pw.pk], "move_by_weeks": 1})
        self.assertEqual(response.status_code, 422, response.content)
        (error,) = response.json()["detail"]
        self.assertEqual(error["code"], "weeks-outside-employment")

        # Also when moving to another project
        response = self.batch({
            "work": [pw.pk],
            "move_by_weeks": 1,
            "project": factories.ProjectFactory.create().pk,
        })
        self.assertEqual(response.status_code, 422, response.content)
        (error,) = response.json()["detail"]
        self.assertEqual(error["code"], "weeks-outside-employment")

        response = self.batch(
            {"work": [pw.pk], "move_by_weeks": 1},
            "?ignore_warnings=weeks-outside-employment",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_weeks_after_milestone(self):
        """Planning work in or after the week of its milestone is a warning
        which can be ignored, only when its weeks or its milestone change so
        that re-imports aren't blocked"""
        project = factories.ProjectFactory.create()
        milestone = factories.MilestoneFactory.create(
            project=project, date=monday() + dt.timedelta(days=9)
        )
        pw = factories.PlannedWorkFactory.create(project=project, weeks=[monday()])
        factories.service_types()
        self.client.force_login(pw.user)
        url = f"/api/planning/work/{pw.pk}/"
        next_week = (monday() + dt.timedelta(days=7)).isoformat()

        for before, patch in [
            ((None, monday()), {"milestone": milestone.pk, "weeks": [next_week]}),
            ((milestone, monday()), {"weeks": [next_week]}),
            ((None, monday() + dt.timedelta(days=7)), {"milestone": milestone.pk}),
        ]:
            with self.subTest(patch=patch):
                pw.milestone, week = before
                pw.weeks = [week]
                pw.save()
                response = self.client.patch(
                    url, patch, content_type="application/json"
                )
                self.assertEqual(response.status_code, 422, response.content)
                (error,) = response.json()["detail"]
                self.assertEqual(error["code"], "weeks-after-milestone")
                self.assertEqual(error["loc"], ["body", "data", "weeks"])

        pw.milestone = None
        pw.weeks = [monday()]
        pw.save()
        response = self.client.patch(
            url + "?ignore_warnings=weeks-after-milestone",
            {"milestone": milestone.pk, "weeks": [next_week]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["warnings"], [])

        # Unchanged weeks and milestone don't warn again
        response = self.client.patch(
            url,
            {"title": "Changed", "milestone": milestone.pk, "weeks": [next_week]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        context = self.client.get(
            f"/api/projects/{project.pk}/planning/context/"
        ).json()
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {"milestones": [], "planned_work": context["planned_work"]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)

        # Moving the milestone in the import warns about its work
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/import/",
            {
                "milestones": [
                    {
                        "id": milestone.pk,
                        "title": milestone.title,
                        "date": (monday() + dt.timedelta(days=8)).isoformat(),
                    }
                ],
                "planned_work": context["planned_work"],
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        (error,) = response.json()["detail"]
        self.assertEqual(error["code"], "weeks-after-milestone")

        # Adding work does too
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/work/",
            {
                "title": "Late",
                "user": pw.user._short_name,
                "service_type": "consulting",
                "milestone": milestone.pk,
                "weeks": [next_week],
                "planned_hours": 8,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        (error,) = response.json()["detail"]
        self.assertEqual(error["code"], "weeks-after-milestone")

    def test_batch_update_declined_offer(self):
        """Changing work of declined offers is a warning which can be ignored"""
        pw = factories.PlannedWorkFactory.create(
            offer=factories.OfferFactory.create(status=factories.Offer.DECLINED),
            weeks=[monday()],
        )
        self.client.force_login(pw.user)

        response = self.batch({"work": [pw.pk], "provisional": True})
        self.assertEqual(response.status_code, 422, response.content)
        (error,) = response.json()["detail"]
        self.assertEqual(error["code"], "offer-is-declined")

        response = self.batch(
            {"work": [pw.pk], "provisional": True},
            "?ignore_warnings=offer-is-declined",
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_batch_update_project_and_delete(self):
        """Work moved to another project (by code) loses its offer and
        milestone; deleting returns the IDs"""
        milestone = factories.MilestoneFactory.create(date=in_days(30))
        pw = factories.PlannedWorkFactory.create(
            project=milestone.project,
            milestone=milestone,
            offer=factories.OfferFactory.create(project=milestone.project),
            weeks=[monday()],
        )
        target = factories.ProjectFactory.create()
        self.client.force_login(pw.user)

        response = self.batch({"work": [pw.pk], "project": target.code})
        self.assertEqual(response.status_code, 200, response.content)
        (moved,) = response.json()["planned_work"]
        self.assertEqual((moved["offer"], moved["milestone"]), (None, None))
        pw.refresh_from_db()
        self.assertEqual(pw.project, target)

        response = self.batch({"work": [pw.pk], "delete": True}, "?dry_run=true")
        self.assertEqual(response.json()["deleted_planned_work"], [pw.pk])
        self.assertEqual(response.json()["planned_work"], [])
        self.assertTrue(target.planned_work.exists())
        response = self.batch({"work": [pw.pk], "delete": True})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(target.planned_work.exists())

    def test_import_moves_milestone_before_work(self):
        """The import moving a milestone before its planned or external work
        which it doesn't list warns like the milestone's form"""
        project = factories.ProjectFactory.create()
        milestone = factories.MilestoneFactory.create(
            project=project, date=in_days(60), title="Launch"
        )
        factories.PlannedWorkFactory.create(
            project=project, milestone=milestone, weeks=[monday(in_days(21))]
        )
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/planning/import/"
        data = {
            "milestones": [
                {"id": milestone.pk, "title": "Launch", "date": in_days(14)}
            ],
            "planned_work": [],
        }

        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 422, response.content)
        [error] = response.json()["detail"]
        self.assertEqual(error["code"], "work-after-milestone")
        self.assertEqual(error["loc"], ["body", "data", "milestones", 0, "date"])

        # External work too
        project.planned_work.all().delete()
        ExternalWork.objects.create(
            project=project,
            milestone=milestone,
            provided_by=factories.OrganizationFactory.create(),
            created_by=project.owned_by,
            title="Printing",
            weeks=[monday(in_days(21))],
        )
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.json()["detail"][0]["code"], "work-after-milestone")

        response = self.client.post(
            url + "?ignore_warnings=work-after-milestone",
            data,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        milestone.refresh_from_db()
        self.assertEqual(milestone.date, in_days(14))

    def test_single_milestone(self):
        """Milestones are added, changed and deleted one by one through the
        web interface's form"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/planning/milestones/"

        response = self.client.post(
            url + "?dry_run=true",
            {"title": "Launch", "date": in_days(30).isoformat()},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        (created,) = response.json()["milestones"]
        self.assertIsNone(created["id"])
        self.assertEqual(created["estimated_total_hours"], "0.0")
        self.assertFalse(project.milestones.exists())

        response = self.client.post(
            url,
            {
                "title": "Launch",
                "date": in_days(30).isoformat(),
                "phase_starts_on": in_days(10).isoformat(),
                "estimated_total_hours": 40,
                "color": "#37b24d",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        (created,) = response.json()["milestones"]
        milestone = project.milestones.get()
        self.assertEqual(created["id"], milestone.pk)
        self.assertEqual(created["color"], "#37b24d")
        self.assertEqual(milestone.estimated_total_hours, 40)

        # The form's errors
        response = self.client.post(
            url,
            {"title": "Launch", "date": in_days(30).isoformat(), "color": "pink"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["body", "data", "color"])

        url = f"/api/planning/milestones/{milestone.pk}/"
        response = self.client.patch(
            url,
            {"phase_starts_on": in_days(31).isoformat()},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"][0]["loc"], ["body", "data", "phase_starts_on"]
        )

        # Moving the milestone before its planned work warns
        factories.PlannedWorkFactory.create(
            project=project, milestone=milestone, weeks=[monday(in_days(21))]
        )
        response = self.client.patch(
            url, {"date": in_days(14).isoformat()}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "work-after-milestone")
        # Text is emptied with "", null isn't empty text
        response = self.client.patch(
            url + "?ignore_warnings=work-after-milestone",
            {"date": in_days(14).isoformat(), "color": None},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "null")
        response = self.client.patch(
            url + "?ignore_warnings=work-after-milestone",
            {"date": in_days(14).isoformat(), "color": ""},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        (updated,) = response.json()["milestones"]
        self.assertEqual(updated["title"], "Launch")
        self.assertEqual(updated["date"], in_days(14).isoformat())
        self.assertEqual(updated["color"], "")

        response = self.client.delete(url + "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["deleted_milestones"], [milestone.pk])
        self.assertTrue(project.milestones.exists())
        response = self.client.delete(url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(project.milestones.exists())
        self.assertIsNone(project.planned_work.get().milestone)
        self.assertEqual(self.client.delete(url).status_code, 404)

        # Closed projects get no new milestones
        project.closed_on = dt.date.today()
        project.save()
        response = self.client.post(
            f"/api/projects/{project.pk}/planning/milestones/",
            {"title": "Launch", "date": in_days(30).isoformat()},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [{"loc": ["body", "data"], "msg": "The project is closed."}],
        )

    def test_delete_external_work_milestone(self):
        """Deleting external work lists the future milestone it emptied (also
        in dry runs, which keep it), like deleting planned work"""
        project = factories.ProjectFactory.create()
        milestone = factories.MilestoneFactory.create(project=project, date=in_days(60))
        ew = ExternalWork.objects.create(
            project=project,
            provided_by=project.customer,
            created_by=project.owned_by,
            title="Photos",
            weeks=[monday() + dt.timedelta(days=14)],
            milestone=milestone,
        )
        self.client.force_login(project.owned_by)
        url = f"/api/planning/external-work/{ew.pk}/"

        response = self.client.delete(url + "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["deleted_milestones"], [milestone.pk])
        self.assertTrue(project.milestones.exists())

        response = self.client.delete(url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["deleted_milestones"], [milestone.pk])
        self.assertFalse(project.milestones.exists())

    def test_single_external_work(self):
        """External work is added, changed and deleted one by one through the
        web interface's form"""
        project = factories.ProjectFactory.create()
        factories.service_types()
        milestone = factories.MilestoneFactory.create(project=project, date=in_days(60))
        other = factories.MilestoneFactory.create(date=in_days(60))
        agency = factories.OrganizationFactory.create(name="Beispiel AG")
        self.client.force_login(project.owned_by)
        url = f"/api/projects/{project.pk}/planning/external-work/"

        # The customer and this week by default
        response = self.client.post(
            url + "?dry_run=true",
            {"title": "Photos"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        (created,) = response.json()["external_work"]
        self.assertIsNone(created["id"])
        self.assertEqual(created["provided_by_id"], project.customer_id)
        self.assertEqual(created["weeks"], [monday().isoformat()])
        self.assertFalse(project.external_work.exists())

        next_week = monday() + dt.timedelta(days=7)
        data = {
            "title": "Photos",
            "provided_by": agency.pk,
            "service_type": "consulting",
            "milestone": milestone.pk,
            # Any day of the week
            "weeks": [(next_week + dt.timedelta(days=2)).isoformat()],
            "notes": "Two days",
        }
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        (created,) = response.json()["external_work"]
        ew = project.external_work.get()
        self.assertEqual(created["id"], ew.pk)
        self.assertEqual(
            (created["provided_by"], created["service_type"], created["milestone"]),
            ("Beispiel AG", "consulting", "Milestone"),
        )
        self.assertEqual(ew.weeks, [next_week])
        self.assertEqual(ew.created_by, project.owned_by)

        for patch, loc in [
            ({"milestone": other.pk}, "milestone"),
            ({"service_type": "nothing"}, "service_type"),
            ({"provided_by": 0}, "provided_by"),
            ({"weeks": []}, "weeks"),
        ]:
            with self.subTest(patch=patch):
                response = self.client.post(
                    url, data | patch, content_type="application/json"
                )
                self.assertEqual(response.status_code, 422, response.content)
                self.assertEqual(
                    response.json()["detail"][0]["loc"], ["body", "data", loc]
                )

        url = f"/api/planning/external-work/{ew.pk}/"
        late = monday(in_days(70))
        response = self.client.patch(
            url, {"weeks": [late.isoformat()]}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["code"], "weeks-after-milestone")
        response = self.client.patch(
            url + "?ignore_warnings=weeks-after-milestone",
            {"weeks": [late.isoformat()], "notes": ""},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        (updated,) = response.json()["external_work"]
        self.assertEqual(
            (updated["title"], updated["weeks"], updated["notes"]),
            ("Photos", [late.isoformat()], ""),
        )
        response = self.client.patch(
            url, {"milestone": None}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        ew.refresh_from_db()
        self.assertIsNone(ew.milestone)

        # In the planning context
        data = self.client.get(f"/api/projects/{project.pk}/planning/context/").json()
        self.assertEqual(
            data["external_work"],
            [
                {
                    "id": ew.pk,
                    "title": "Photos",
                    "provided_by": "Beispiel AG",
                    "service_type": "consulting",
                    "milestone": None,
                    "weeks": [late.isoformat()],
                    "notes": "",
                }
            ],
        )

        # No new weeks on closed projects
        project.closed_on = dt.date.today()
        project.save()
        response = self.client.patch(
            url,
            {"weeks": [late.isoformat(), next_week.isoformat()]},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["body", "data", "weeks"])

        response = self.client.delete(url + "?dry_run=true")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["deleted_external_work"], [ew.pk])
        self.assertTrue(project.external_work.exists())
        self.client.delete(url)
        self.assertFalse(project.external_work.exists())

    def test_unchanged_dates_dont_warn(self):
        """Work planned after its milestone only warns when the milestone's
        date or the work's weeks or milestone change"""
        project = factories.ProjectFactory.create()
        milestone = factories.MilestoneFactory.create(project=project, date=in_days(14))
        late = [monday(in_days(28))]
        factories.PlannedWorkFactory.create(
            project=project, milestone=milestone, weeks=late
        )
        ew = ExternalWork.objects.create(
            project=project,
            milestone=milestone,
            provided_by=factories.OrganizationFactory.create(),
            created_by=project.owned_by,
            title="Printing",
            weeks=late,
        )
        self.client.force_login(project.owned_by)

        for url, patch in [
            (f"/api/planning/milestones/{milestone.pk}/", {"title": "Renamed"}),
            (f"/api/planning/external-work/{ew.pk}/", {"notes": "Changed"}),
        ]:
            with self.subTest(url=url):
                response = self.client.patch(
                    url, patch, content_type="application/json"
                )
                self.assertEqual(response.status_code, 200, response.content)
