import json
from unittest import mock

import sentry_sdk
from django.test import RequestFactory, TestCase

from workbench import factories
from workbench.tools.sentry import describe_request, submitted_fields


class SentryTest(TestCase):
    def test_submitted_fields(self):
        """Reports contain the names of all fields, but only numbers, dates
        and checkboxes as values"""
        request = RequestFactory().post(
            "/",
            {
                "csrfmiddlewaretoken": "abcdef",
                "title": "Relaunch",
                "postal_address": "Hans Muster\nMusterweg 1",
                "hours": "7.5",
                "starts_on": "2026-12-23",
                "is_optional": "on",
                "project": "123",
                "services": ["1", "2"],
                "notes": "",
                "reason": "sickness",
                "mobile": "0791234567",
                "phone": "12345",
                "date_of_birth": "1990-01-01",
            },
        )
        # Not read yet
        self.assertEqual(submitted_fields(request), {})
        self.assertTrue(request.POST)
        self.assertEqual(
            submitted_fields(request),
            {
                "title": "[8 characters]",
                "postal_address": "[23 characters]",
                "hours": "7.5",
                "starts_on": "2026-12-23",
                "is_optional": "on",
                "project": "123",
                "services": "1, 2",
                "notes": "",
                "reason": "[8 characters]",
                "mobile": "[10 characters]",
                "phone": "[hidden]",
                "date_of_birth": "[hidden]",
            },
        )

    def test_submitted_json(self):
        """The API's bodies are described like forms"""

        def fields(body):
            request = RequestFactory().post("/", body, content_type="application/json")
            self.assertTrue(request.body)
            return submitted_fields(request)

        data = {"title": "Relaunch", "services": [{"hours": 5, "is_optional": True}]}
        self.assertEqual(
            fields(json.dumps(data)),
            {
                "title": "[8 characters]",
                "services.0.hours": "5",
                "services.0.is_optional": "True",
            },
        )
        self.assertEqual(fields("{invalid"), {})

    def test_event(self):
        """Events have the ID of the user, nothing else about them"""
        request = RequestFactory().post("/", {"hours": "5"})
        request.user = factories.UserFactory.create()
        self.assertTrue(request.POST)
        with (
            sentry_sdk.isolation_scope() as scope,
            mock.patch.object(sentry_sdk, "get_client") as get_client,
        ):
            get_client().is_active.return_value = True
            describe_request(request)
            [processor] = scope._event_processors[-1:]
            with self.assertNumQueries(0):
                event = processor(
                    {
                        "request": {
                            "headers": {
                                "Host": "example.com",
                                "Referer": "https://example.com/projects/?q=Muster",
                            }
                        }
                    },
                    {},
                )
        self.assertEqual(
            event,
            {
                "user": {"id": str(request.user.pk)},
                "contexts": {"submitted fields": {"hours": "5"}},
                # Without the searches of the previous page
                "request": {
                    "headers": {
                        "Host": "example.com",
                        "Referer": "https://example.com/projects/",
                    }
                },
            },
        )
