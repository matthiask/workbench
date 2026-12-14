from urllib.parse import quote

from django.test import RequestFactory, TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.projects.models import Service
from workbench.tools.modals import is_modal
from workbench.tools.testing import MODAL


class ModalsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_is_modal(self):
        rf = RequestFactory()
        self.assertFalse(is_modal(rf.get("/")))
        self.assertTrue(is_modal(rf.get("/", headers=MODAL)))
        self.assertFalse(is_modal(rf.get("/", headers={"HX-Modal": "false"})))
        self.assertFalse(
            is_modal(rf.get("/", headers={"X-Requested-With": "XMLHttpRequest"}))
        )

    def test_saved(self):
        """Create, update and delete answer with HX-Refresh"""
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
        self.assertEqual(response.status_code, 200)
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
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Refresh"], "true")

        response = self.client.post(service.urls["delete"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Refresh"], "true")
        self.assertFalse(Service.objects.exists())

    def test_saved_hash(self):
        """Saving an object shown on the page behind the dialog changes the
        page's hash to it, the page doesn't highlight what was there before"""
        service = factories.ServiceFactory.create()
        other = factories.ServiceFactory.create(project=service.project)
        self.client.force_login(service.project.owned_by)
        url = service.project.get_absolute_url()
        data = {
            "title": "Other",
            "effort_type": "Consulting",
            "effort_rate": "180",
            "allow_logging": True,
        }

        response = self.client.post(
            service.urls["update"],
            data,
            headers=MODAL
            | {"HX-Current-URL": f"http://testserver{url}?a=1#service{other.pk}"},
        )
        self.assertEqual(response["HX-Redirect"], f"{url}?a=1#service{service.pk}")

        # Elsewhere (e.g. the timer) the page reloads
        response = self.client.post(
            service.urls["update"],
            data,
            headers=MODAL | {"HX-Current-URL": "http://testserver/"},
        )
        self.assertEqual(response["HX-Refresh"], "true")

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
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Redirect"], project.get_absolute_url())

    def test_login(self):
        """An expired session loads the login page, steps within the dialog
        are redirected as before"""
        project = factories.ProjectFactory.create()

        response = self.client.get(project.urls["createhours"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Redirect"], "/accounts/login/")
        # Back to the page behind the dialog after logging in
        url = project.get_absolute_url()
        for current, next in [
            (f"http://testserver{url}", f"?next={quote(url, safe='')}"),
            (f"http://example.com{url}", ""),
            ("http://testserver/", ""),
        ]:
            with self.subTest(current=current):
                response = self.client.get(
                    project.urls["createhours"],
                    headers=MODAL | {"HX-Current-URL": current},
                )
                self.assertEqual(response["HX-Redirect"], f"/accounts/login/{next}")

        response = self.client.get(project.urls["createhours"])
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("HX-Redirect", response)

        self.client.force_login(project.owned_by)
        response = self.client.post(
            "/logbook/hours/create/", {"modal-project": project.pk}, headers=MODAL
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("HX-Redirect", response)

    def test_dialogs_as_pages(self):
        """Dialogs opened in a new tab (modifier keys, middle click) are shown
        in the page layout, their answers become redirects"""
        person = factories.PersonFactory.create()
        self.client.force_login(factories.UserFactory.create())
        url = "/contacts/people/select/"

        response = self.client.get(url, headers=MODAL)
        self.assertNotContains(response, "<html")
        self.assertContains(response, 'class="modal-dialog')

        response = self.client.get(url)
        self.assertContains(response, "<html")
        self.assertContains(response, 'class="modal-dialog')
        self.assertContains(response, "wb-modal-page")

        response = self.client.post(url, {"modal-person": person.pk})
        self.assertRedirects(
            response, person.get_absolute_url(), fetch_redirect_response=False
        )
        self.assertNotIn("HX-Redirect", response)
