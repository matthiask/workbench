import datetime as dt

from django.test import TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.projects.models import Project
from workbench.tools.testing import MODAL
from workbench.tools.validation import in_days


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
        self.assertNotContains(response, in_days(-2).isoformat())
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
