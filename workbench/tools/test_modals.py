from django.test import RequestFactory, TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.projects.models import Service
from workbench.tools.modals import is_modal


MODAL = {"HX-Modal": "true"}


class ModalsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_is_modal(self):
        rf = RequestFactory()
        self.assertFalse(is_modal(rf.get("/")))
        self.assertTrue(is_modal(rf.get("/", headers=MODAL)))
        self.assertFalse(is_modal(rf.get("/", headers={"HX-Modal": "false"})))
        self.assertTrue(
            is_modal(rf.get("/", headers={"X-Requested-With": "XMLHttpRequest"}))
        )

    def test_saved(self):
        """Create, update and delete answer with a status code and HX-Refresh"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        response = self.client.post(
            project.urls["createservice"],
            {
                "title": "Service",
                "effort_type": "Consulting",
                "effort_rate": "180",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response["HX-Refresh"], "true")
        service = Service.objects.get()

        response = self.client.post(
            service.urls["update"],
            {
                "title": "Other",
                "effort_type": "Consulting",
                "effort_rate": "180",
                "allow_logging": True,
            },
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response["HX-Refresh"], "true")

        response = self.client.post(service.urls["delete"], headers=MODAL)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response["HX-Refresh"], "true")
        self.assertFalse(Service.objects.exists())

    def test_saved_without_modal(self):
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["createservice"],
            {
                "title": "Service",
                "effort_type": "Consulting",
                "effort_rate": "180",
                "allow_logging": True,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("HX-Refresh", response)

    def test_redirect(self):
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        response = self.client.post(
            project.urls["select"], {"modal-project": project.pk}, headers=MODAL
        )
        self.assertEqual(response.status_code, 299)
        self.assertEqual(response.json(), {"redirect": project.get_absolute_url()})
        self.assertEqual(response["HX-Redirect"], project.get_absolute_url())

    def test_login(self):
        """An expired session loads the login page, steps within the dialog
        are redirected as before"""
        project = factories.ProjectFactory.create()

        response = self.client.get(project.urls["createhours"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Redirect"], "/accounts/login/")

        response = self.client.get(project.urls["createhours"])
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("HX-Redirect", response)

        # Today's JavaScript (the timer) recognizes the expired session by
        # fetch() following the redirect, it doesn't know HX-Redirect
        response = self.client.get(
            project.urls["createhours"], headers={"x-requested-with": "XMLHttpRequest"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("HX-Redirect", response)

        self.client.force_login(project.owned_by)
        response = self.client.post(
            "/logbook/hours/create/", {"modal-project": project.pk}, headers=MODAL
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("HX-Redirect", response)
