import datetime as dt
import json
from unittest.mock import ANY, patch
from urllib.parse import urlencode

from django.db import connection, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from workbench import factories
from workbench.accounts.idempotency import request_hash
from workbench.accounts.models import APIToken, IdempotencyKey
from workbench.accounts.tasks import prune_idempotency_keys
from workbench.api import api
from workbench.logbook.models import Break, LoggedHours
from workbench.tools.validation import in_days


class APITest(TestCase):
    def test_openapi_schema(self):
        """The API describes itself, but only to authenticated users"""
        response = self.client.get("/api/openapi.json")
        self.assertEqual(response.status_code, 302)

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/api/openapi.json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["info"]["title"], "Workbench")

    def test_unknown_query_parameters(self):
        """Unknown query parameters are refused like unknown fields in bodies:
        a misspelled dry_run would save, a misspelled filter return all"""
        service = factories.ServiceFactory.create()
        self.client.force_login(service.project.owned_by)
        response = self.client.post(
            "/api/logbook/hours/?dry-run=true",
            {"service": service.pk, "hours": 1, "description": "Test"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            [
                {
                    "loc": ["query", "dry-run"],
                    "msg": "Unknown query parameter.",
                    "code": "unknown_parameter",
                }
            ],
        )
        self.assertFalse(LoggedHours.objects.exists())

        response = self.client.get("/api/logbook/hours/?user=xy")
        self.assertEqual(response.status_code, 422)

        # Known ones, also of filters and pagination
        user = service.project.owned_by.get_short_name()
        response = self.client.get(
            f"/api/logbook/hours/?rendered_by={user}&period=this-month&limit=5&offset=0"
        )
        self.assertEqual(response.status_code, 200, response.content)

    def test_values_the_database_refuses(self):
        """NUL characters, lone surrogates and numbers out of range are
        validation errors, not server errors"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        for url in [
            f"/api/projects/?offset={2**70}",
            "/api/search/?q=a%00b",
            "/api/invoices/?owned_by=%00",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 422)
        response = self.client.patch(
            f"/api/projects/{project.pk}/",
            json.dumps({"description": "a\ud800b"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422)
        # Errors of ours aren't blamed on the request
        self.client.raise_request_exception = False

        def divide_by_zero(*args):
            with connection.cursor() as cursor:
                cursor.execute("select 1/0")

        with (
            patch("workbench.projects.models.ProjectQuerySet.search", divide_by_zero),
            transaction.atomic(),
        ):
            response = self.client.get("/api/projects/?q=x")
            transaction.set_rollback(True)
        self.assertEqual(response.status_code, 500)
        # The web interface leaves NUL characters out
        self.assertEqual(self.client.get("/search/?q=a%00b").status_code, 200)


class IdempotencyTest(TestCase):
    """Requests changing data with an Idempotency-Key header are done once,
    retries get the stored response"""

    def setUp(self):
        self.user = factories.UserFactory.create()
        _token, secret = APIToken.create_for(user=self.user, title="T", access="write")
        self.headers = {"authorization": f"Bearer {secret}"}
        self.project = factories.ProjectFactory.create(owned_by=self.user)
        self.url = f"/api/projects/{self.project.pk}/planning/import/"
        self.plan = {
            "milestones": [
                {"key": "launch", "title": "Launch", "date": in_days(60).isoformat()}
            ]
        }

    def post(self, key, data=None, *, url=None, headers=None, **params):
        url = url or self.url
        if params:
            url = f"{url}?{urlencode(params)}"
        return self.client.post(
            url,
            self.plan if data is None else data,
            content_type="application/json",
            headers=(self.headers if headers is None else headers)
            | ({"idempotency-key": key} if key else {}),
        )

    def test_retried_requests_are_done_once(self):
        """The planning import sent twice creates one milestone"""
        first = self.post("key-1")
        self.assertEqual(first.status_code, 200, first.content)
        second = self.post("key-1")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json(), first.json())
        self.assertEqual(second.headers["idempotent-replayed"], "true")
        self.assertEqual(self.project.milestones.count(), 1)

        # Another key (or none) does it again
        self.assertEqual(self.post("key-2").status_code, 200)
        self.assertEqual(self.post(None).status_code, 200)
        self.assertEqual(self.project.milestones.count(), 3)

    def test_reused_key(self):
        """The same key for another request is an error"""
        self.assertEqual(self.post("key").status_code, 200)
        for response in [
            self.post("key", {"milestones": []}),
            self.post("key", url=f"/api/projects/{self.project.pk}/planning/work/"),
            self.post("key", ignore_warnings="x"),
        ]:
            with self.subTest(response=response):
                self.assertEqual(response.status_code, 422)
                self.assertEqual(
                    response.json(),
                    {
                        "detail": [
                            {"loc": [], "msg": ANY, "code": "idempotency-key-reused"}
                        ]
                    },
                )
        self.assertEqual(self.project.milestones.count(), 1)

    def test_in_progress(self):
        """A duplicate doesn't run while the first request is in progress;
        requests which never finished (e.g. killed) run again later"""
        entry = IdempotencyKey.objects.create(
            user=self.user,
            key="key",
            method="POST",
            path=self.url,
            request_hash=request_hash("", json.dumps(self.plan).encode()),
        )
        response = self.post("key")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json(),
            {
                "detail": [
                    {"loc": [], "msg": ANY, "code": "idempotency-key-in-progress"}
                ]
            },
        )
        self.assertEqual(self.project.milestones.count(), 0)

        IdempotencyKey.objects.filter(pk=entry.pk).update(
            created_at=timezone.now() - dt.timedelta(hours=1)
        )
        self.assertEqual(self.post("key").status_code, 200)
        self.assertEqual(self.project.milestones.count(), 1)

    def test_not_stored(self):
        """Dry runs and failed requests aren't stored, keys are per user and
        expire"""
        self.assertEqual(self.post("key", dry_run="true").status_code, 200)
        response = self.post("key", {"milestones": [{"title": "No date"}]})
        self.assertEqual(response.status_code, 422)
        self.assertFalse(IdempotencyKey.objects.exists())

        self.assertEqual(self.post("key").status_code, 200)
        other = factories.UserFactory.create()
        _token, secret = APIToken.create_for(user=other, title="T", access="write")
        response = self.post("key", headers={"authorization": f"Bearer {secret}"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.project.milestones.count(), 2)

        IdempotencyKey.objects.update(created_at=timezone.now() - dt.timedelta(days=2))
        prune_idempotency_keys()
        self.assertFalse(IdempotencyKey.objects.exists())
        self.assertEqual(self.post("key").status_code, 200)
        self.assertEqual(self.project.milestones.count(), 3)

    def test_session(self):
        """Sessions get the same treatment, GET requests are left alone"""
        self.client.force_login(self.user)
        self.assertEqual(self.post("key", headers={}).status_code, 200)
        self.assertEqual(self.post("key", headers={}).status_code, 200)
        self.assertEqual(self.project.milestones.count(), 1)
        response = self.client.get("/api/me/", headers={"idempotency-key": "key"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(IdempotencyKey.objects.count(), 1)

    def test_schema(self):
        """The header is documented for requests changing data"""
        schema = api.get_openapi_schema(path_prefix="/api/")
        paths = schema["paths"]

        def names(operation):
            return {parameter["name"] for parameter in operation.get("parameters", [])}

        self.assertIn(
            "Idempotency-Key",
            names(paths["/api/projects/{project_id}/planning/import/"]["post"]),
        )
        self.assertNotIn("Idempotency-Key", names(paths["/api/me/"]["get"]))

    def test_protected_error(self):
        """Related objects added after the checks refuse deleting with the
        usual errors and roll back, not with a server error"""
        brk = factories.BreakFactory.create()
        self.client.force_login(brk.user)

        def delete(self):
            Break.objects.filter(pk=self.pk).update(description="Changed")
            raise ProtectedError("Protected", {self})

        with patch.object(Break, "delete", delete):
            response = self.client.delete(f"/api/logbook/breaks/{brk.pk}/")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json(),
            {
                "detail": [
                    {
                        "loc": [],
                        "msg": f"Cannot delete because of related objects ({brk}).",
                    }
                ]
            },
        )
        brk.refresh_from_db()
        self.assertEqual(brk.description, "Brk")
