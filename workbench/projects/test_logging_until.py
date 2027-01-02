import datetime as dt

from django.test import TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.projects.models import Project
from workbench.tools.testing import MODAL
from workbench.tools.validation import in_days, monday


class LoggingUntilTest(TestCase):
    """Yearly projects stay open for invoicing and corrections, work of the
    next year belongs to the next project"""

    def setUp(self):
        self.project = factories.ProjectFactory.create(
            title="Support", logging_until=in_days(-1)
        )
        self.service = factories.ServiceFactory.create(project=self.project)
        self.client.force_login(self.project.owned_by)

    def tearDown(self):
        deactivate_all()

    def log(self, url, **kwargs):
        data = {
            "modal-rendered_by": self.project.owned_by_id,
            "modal-rendered_on": dt.date.today().isoformat(),
            "modal-service": self.service.pk,
            "modal-hours": "1.0",
            "modal-cost": "10",
            "modal-description": "Anything",
        } | {f"modal-{key}": value for key, value in kwargs.items()}
        return self.client.post(url, data, headers=MODAL)

    def patch(self, url, data):
        return self.client.patch(url, data, content_type="application/json")

    def test_logging(self):
        """Hours and costs are only accepted up to the date"""
        for view, model in [
            ("createhours", LoggedHours),
            ("createcost", LoggedCost),
        ]:
            with self.subTest(view=view):
                url = self.project.urls[view]
                self.assertContains(
                    self.client.get(url, headers=MODAL), "Logging on this project"
                )
                response = self.log(url)
                self.assertContains(response, "can only be logged until")
                self.assertFalse(model.objects.exists())

                # Until and with the day itself; hours of past weeks are
                # locked, whatever day it is today
                Project.objects.update(logging_until=in_days(0))
                response = self.log(url)
                self.assertEqual(response.headers.get("HX-Refresh"), "true")
                self.assertEqual(model.objects.count(), 1)
                Project.objects.update(logging_until=in_days(-1))

    def test_changing_existing_entries(self):
        """Entries dated later can be corrected, but not moved to later days"""
        for factory in [factories.LoggedHoursFactory, factories.LoggedCostFactory]:
            with self.subTest(factory=factory):
                entry = factory.create(
                    service=self.service, rendered_by=self.project.owned_by
                )
                url = entry.urls["update"]
                response = self.log(url, description="Better")
                self.assertEqual(response.headers.get("HX-Refresh"), "true")
                entry.refresh_from_db()
                self.assertEqual(entry.description, "Better")

                response = self.log(url, rendered_on=in_days(1).isoformat())
                self.assertContains(response, "can only be logged until")

    def test_moving_entries(self):
        """Entries dated later move away and within the project, but not in"""
        other = factories.ServiceFactory.create()
        sibling = factories.ServiceFactory.create(project=self.project)
        for factory, path in [
            (factories.LoggedHoursFactory, "hours"),
            (factories.LoggedCostFactory, "costs"),
        ]:
            with self.subTest(path=path):
                entry = factory.create(service=other)
                url = f"/api/logbook/{path}/{entry.pk}/"
                response = self.patch(url, {"service": self.service.pk})
                self.assertContains(
                    response, "can only be logged until", status_code=422
                )

                type(entry).objects.update(rendered_on=in_days(-1))
                response = self.patch(url, {"service": self.service.pk})
                self.assertEqual(response.status_code, 200, response.content)

                type(entry).objects.update(rendered_on=in_days(0))
                response = self.client.post(
                    entry.urls["move"], {"modal-service": sibling.pk}, headers=MODAL
                )
                self.assertEqual(response.headers.get("HX-Refresh"), "true")
                response = self.patch(url, {"service": other.pk})
                self.assertEqual(response.status_code, 200, response.content)

    def test_moving_services(self):
        """Services bring their entries along"""
        for factory in [factories.LoggedHoursFactory, factories.LoggedCostFactory]:
            with self.subTest(factory=factory):
                entry = factory.create()

                def move(entry=entry):
                    return self.client.post(
                        entry.service.urls["move"],
                        {"modal-project": self.project.pk},
                        headers=MODAL,
                    )

                self.assertContains(move(), "can only be logged until")
                type(entry).objects.update(rendered_on=in_days(-1))
                self.assertEqual(move().status_code, 200)
                entry.service.refresh_from_db()
                self.assertEqual(entry.service.project, self.project)

    def test_timer(self):
        """Timestamps are logged today, the text finds the next project"""

        def start(**data):
            return self.client.post(
                "/api/timestamps/",
                {"type": "start"} | data,
                content_type="application/json",
            )

        for data in [{"project": self.project.pk}, {"service": self.service.pk}]:
            self.assertContains(
                start(**data), "can only be logged until", status_code=422
            )
        following = factories.ProjectFactory.create(title="Support")
        response = start(project="support")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["project"]["id"], following.pk)

    def test_project_form(self):
        """The date is set by hand, entries dated later are pointed out"""
        url = self.project.urls["update"]
        self.assertContains(
            self.client.get(url), f'data-field-value="{dt.date.today().year}-12-31"'
        )
        factories.LoggedHoursFactory.create(service=self.service)

        api = f"/api/projects/{self.project.pk}/"
        response = self.patch(api, {"logging_until": in_days(-2).isoformat()})
        self.assertEqual(
            [error["code"] for error in response.json()["detail"]],
            ["entries-after-logging-until"],
        )
        response = self.patch(
            f"{api}?ignore_warnings=entries-after-logging-until",
            {"logging_until": in_days(-2).isoformat()},
        )
        self.assertEqual(response.json()["logging_until"], in_days(-2).isoformat())
        # Other changes don't warn again
        response = self.patch(api, {"title": "Support 2026"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertContains(
            self.client.get(self.project.urls["detail"]), "Logging until"
        )

        response = self.patch(api, {"logging_until": None})
        self.assertIsNone(response.json()["logging_until"])

        # Copies are for the next year
        Project.objects.update(logging_until=in_days(-2))
        response = self.client.get(
            f"{Project.urls['create']}?copy={self.project.pk}", headers=MODAL
        )
        self.assertIsNone(response.context["form"]["logging_until"].value())
        response = self.client.post(
            "/api/projects/?ignore_warnings=no-contact",
            {
                "title": "Support 2027",
                "customer": self.project.customer_id,
                "logging_until": "2027-12-31",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["logging_until"], "2027-12-31")

    def test_planning(self):
        """Planning new weeks after the date warns, the week it's in doesn't"""
        weeks = [monday() + dt.timedelta(days=7 * n) for n in range(4)]
        Project.objects.update(logging_until=weeks[1])
        code = "weeks-after-logging-until"
        ignore = f"?ignore_warnings={code}"
        work = factories.PlannedWorkFactory.create(
            project=self.project, user=self.project.owned_by, weeks=weeks[:1]
        )
        url = f"/api/planning/work/{work.pk}/"

        def codes(response):
            self.assertEqual(response.status_code, 422, response.content)
            return [error.get("code") for error in response.json()["detail"]]

        def iso(*weeks):
            return [week.isoformat() for week in weeks]

        response = self.patch(url, {"weeks": iso(*weeks[:2])})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(codes(self.patch(url, {"weeks": iso(*weeks[:3])})), [code])
        response = self.patch(url + ignore, {"weeks": iso(*weeks[:3])})
        self.assertEqual(response.status_code, 200, response.content)
        # Not again for the same weeks
        response = self.patch(url, {"title": "New", "weeks": iso(*weeks[:3])})
        self.assertEqual(response.status_code, 200, response.content)

        # The form of the web interface
        form = {
            "modal-title": "Work",
            "modal-user": self.project.owned_by_id,
            "modal-service_type": work.service_type_id
            or factories.service_types().consulting.pk,
            "modal-total_hours": "10",
            "modal-weeks": iso(weeks[2]),
        }
        create = self.project.urls["creatework"]
        response = self.client.post(create, form, headers=MODAL)
        self.assertContains(response, "can only be logged until")
        response = self.client.post(
            create, form | {"modal-weeks": iso(weeks[1])}, headers=MODAL
        )
        self.assertNotContains(response, "can only be logged until")

        # The batch update, also moving work to the project
        def batch(work, query="", **kwargs):
            return self.client.post(
                f"/api/planning/work/batch/{query}",
                {"work": [work.pk]} | kwargs,
                content_type="application/json",
            )

        self.assertEqual(codes(batch(work, move_by_weeks=1)), [code])
        self.assertEqual(batch(work, ignore, move_by_weeks=1).status_code, 200)
        self.assertEqual(batch(work, provisional=True).status_code, 200)
        other = factories.PlannedWorkFactory.create(weeks=weeks[2:3])
        self.assertEqual(codes(batch(other, project=self.project.pk)), [code])
        self.assertEqual(batch(work, project=other.project_id).status_code, 200)

    def test_planned_work_after_new_date(self):
        """Setting the date points out the work planned after it"""
        Project.objects.update(logging_until=None)
        work = factories.PlannedWorkFactory.create(
            project=self.project,
            title="Next year",
            weeks=[monday(), monday() + dt.timedelta(days=7)],
        )
        url = f"/api/projects/{self.project.pk}/"
        until = monday() + dt.timedelta(days=6)
        response = self.patch(url, {"logging_until": until.isoformat()})
        self.assertEqual(response.status_code, 422)
        (error,) = response.json()["detail"]
        self.assertEqual(error["code"], "planned-work-after-logging-until")
        self.assertIn(work.title, error["msg"])

        until += dt.timedelta(days=1)
        response = self.patch(url, {"logging_until": until.isoformat()})
        self.assertEqual(response.status_code, 200, response.content)
