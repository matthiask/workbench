import ast
import importlib
import inspect
import re
from pathlib import Path
from unittest.mock import ANY

from django.test import SimpleTestCase, TestCase
from django.test.utils import override_settings
from django.urls import URLResolver, get_resolver
from ninja import Schema

from workbench import factories, generic
from workbench.accounts.features import FEATURES, F
from workbench.api import api
from workbench.tools.testing import weekday


# Function views changing data; create, update and delete views are found
# by their class
WRITING_FUNCTION_VIEWS = {
    "accounts_api_tokens",
    "accounts_cli_login",
    "awt_absence_confirm",
    "contacts_organization_merge",
    "contacts_person_merge",
    "contacts_newsletter_outreach_basecamp",
    "create_timestamp",
    "credit_control_export_debtors",
    "delete_timestamp",
    "invoices_recurringinvoice_create_in_advance",
    "invoices_recurringinvoice_create_invoices",
    "invoices_reminders",
    "invoices_send_reminder",
    "logbook_loggedcost_create",
    "logbook_loggedhours_create",
    "notes_note_add",
    "offers_offer_copy",
    "planning_externalwork_create",
    "planning_milestone_create",
    "planning_plannedwork_create",
    "projects_project_logbook_batch_update_costs",
    "projects_project_logbook_batch_update_hours",
    "projects_project_pin",
    "projects_project_planning_batch_update",
    "projects_service_assign_service_type",
    "projects_service_pin",
    "projects_service_set_order",
    "split_timestamp",
    "timestamps",
}

# The API route doing what the web view does (maybe not all of it yet, the
# comments name the package which completes it)
API_ROUTES = {
    "accounts_team_create": "POST /api/teams/",
    "accounts_team_delete": "DELETE /api/teams/{team_id}/",
    "accounts_team_update": "PATCH /api/teams/{team_id}/",
    "awt_absence_create": "POST /api/absences/",
    "awt_absence_delete": "DELETE /api/absences/{absence_id}/",
    "awt_absence_update": "PATCH /api/absences/{absence_id}/",
    "contacts_group_create": "POST /api/contacts/groups/",
    "contacts_group_update": "PATCH /api/contacts/groups/{group_id}/",
    "contacts_organization_create": "POST /api/contacts/organizations/",
    "contacts_organization_merge": (
        "POST /api/contacts/organizations/{organization_id}/merge/"
    ),
    "contacts_organization_postal_address": (
        "POST /api/contacts/organizations/{organization_id}/postal-address/"
    ),
    "contacts_organization_update": (
        "PATCH /api/contacts/organizations/{organization_id}/"
    ),
    "contacts_person_create": "POST /api/contacts/people/",
    "contacts_person_merge": "POST /api/contacts/people/{person_id}/merge/",
    # Changing and removing email addresses and phone numbers: package 16
    "contacts_person_update": "PATCH /api/contacts/people/{person_id}/",
    "create_timestamp": "POST /api/timestamps/",
    "deals_deal_create": "POST /api/deals/",
    "deals_deal_delete": "DELETE /api/deals/{deal_id}/",
    "deals_deal_set_status": "POST /api/deals/{deal_id}/status/",
    "deals_deal_update": "PATCH /api/deals/{deal_id}/",
    "delete_timestamp": "DELETE /api/timestamps/{timestamp}/",
    "hosting_server_create": "POST /api/hosting/servers/",
    "hosting_server_delete": "DELETE /api/hosting/servers/{server_id}/",
    "hosting_server_update": "PATCH /api/hosting/servers/{server_id}/",
    "hosting_site_add_contact": "POST /api/hosting/sites/{site_id}/contacts/",
    "hosting_site_create": "POST /api/hosting/sites/",
    "hosting_site_delete": "DELETE /api/hosting/sites/{site_id}/",
    "hosting_site_update": "PATCH /api/hosting/sites/{site_id}/",
    "hosting_sitecontact_delete": (
        "POST /api/hosting/sites/{site_id}/contacts/remove/"
    ),
    "hosting_sitecontact_update": (
        "PATCH /api/hosting/sites/{site_id}/contacts/{contact_id}/"
    ),
    "invoices_invoice_create": "POST /api/invoices/",
    "invoices_invoice_createservice": "POST /api/invoices/{invoice_id}/services/",
    "invoices_invoice_delete": "DELETE /api/invoices/{invoice_id}/",
    "invoices_invoice_postpone_reminders": (
        "POST /api/invoices/{invoice_id}/postpone-reminders/"
    ),
    "invoices_invoice_settle": "PATCH /api/invoices/{invoice_id}/",
    "invoices_invoice_update": "PATCH /api/invoices/{invoice_id}/",
    "invoices_recurringinvoice_create": "POST /api/recurring-invoices/",
    "invoices_recurringinvoice_delete": (
        "DELETE /api/recurring-invoices/{invoice_id}/"
    ),
    "invoices_recurringinvoice_update": "PATCH /api/recurring-invoices/{invoice_id}/",
    "invoices_service_delete": "DELETE /api/invoices/services/{service_id}/",
    "invoices_service_update": "PATCH /api/invoices/services/{service_id}/",
    "logbook_break_create": "POST /api/logbook/breaks/",
    "logbook_break_delete": "DELETE /api/logbook/breaks/{break_id}/",
    "logbook_break_update": "PATCH /api/logbook/breaks/{break_id}/",
    "logbook_loggedcost_create": "POST /api/logbook/costs/",
    "logbook_loggedcost_delete": "DELETE /api/logbook/costs/{cost_id}/",
    "logbook_loggedcost_move": "PATCH /api/logbook/costs/{cost_id}/",
    "logbook_loggedcost_update": "PATCH /api/logbook/costs/{cost_id}/",
    "logbook_loggedhours_create": "POST /api/logbook/hours/",
    "logbook_loggedhours_delete": "DELETE /api/logbook/hours/{hours_id}/",
    "logbook_loggedhours_move": "PATCH /api/logbook/hours/{hours_id}/",
    "logbook_loggedhours_update": "PATCH /api/logbook/hours/{hours_id}/",
    "notes_note_add": "POST /api/notes/",
    "notes_note_delete": "DELETE /api/notes/{note_id}/",
    "notes_note_update": "PATCH /api/notes/{note_id}/",
    "offers_offer_copy": "POST /api/offers/{offer_id}/copy/",
    "offers_offer_create": "POST /api/projects/{project_id}/offers/",
    "offers_offer_delete": "DELETE /api/offers/{offer_id}/",
    "offers_offer_set_status": "PATCH /api/offers/{offer_id}/",
    "offers_offer_update": "PATCH /api/offers/{offer_id}/",
    "planning_externalwork_create": (
        "POST /api/projects/{project_id}/planning/external-work/"
    ),
    "planning_externalwork_delete": "DELETE /api/planning/external-work/{work_id}/",
    "planning_externalwork_update": "PATCH /api/planning/external-work/{work_id}/",
    "planning_milestone_create": (
        "POST /api/projects/{project_id}/planning/milestones/"
    ),
    "planning_milestone_delete": "DELETE /api/planning/milestones/{milestone_id}/",
    "planning_milestone_update": "PATCH /api/planning/milestones/{milestone_id}/",
    "planning_plannedwork_create": "POST /api/projects/{project_id}/planning/work/",
    "planning_plannedwork_delete": "DELETE /api/planning/work/{work_id}/",
    "planning_plannedwork_update": "PATCH /api/planning/work/{work_id}/",
    "projects_budgettransfer_delete": "DELETE /api/budget-transfers/{transfer_id}/",
    "projects_budgettransfer_update": "PATCH /api/budget-transfers/{transfer_id}/",
    "projects_campaign_create": "POST /api/campaigns/",
    "projects_campaign_delete": "DELETE /api/campaigns/{campaign_id}/",
    "projects_campaign_update": "PATCH /api/campaigns/{campaign_id}/",
    "projects_project_create": "POST /api/projects/",
    "projects_project_createbudgettransfer": (
        "POST /api/projects/{project_id}/budget-transfers/"
    ),
    "projects_project_createcost": "POST /api/logbook/costs/",
    "projects_project_createhours": "POST /api/logbook/hours/",
    "projects_project_createinvoice": "POST /api/invoices/",
    "projects_project_createoffer": "POST /api/projects/{project_id}/offers/",
    "projects_project_createservice": "POST /api/services/",
    "projects_project_createexternalwork": (
        "POST /api/projects/{project_id}/planning/external-work/"
    ),
    "projects_project_createmilestone": (
        "POST /api/projects/{project_id}/planning/milestones/"
    ),
    "projects_project_creatework": "POST /api/projects/{project_id}/planning/work/",
    "projects_project_delete": "DELETE /api/projects/{project_id}/",
    "projects_project_logbook_batch_update_costs": (
        "POST /api/projects/{project_id}/logbook/move/"
    ),
    "projects_project_logbook_batch_update_hours": (
        "POST /api/projects/{project_id}/logbook/move/"
    ),
    "projects_project_planning_batch_update": "POST /api/planning/work/batch/",
    "projects_project_projected_invoices": (
        "PUT /api/projects/{project_id}/projected-invoices/"
    ),
    "projects_project_renumber_offers": (
        "POST /api/projects/{project_id}/offers/renumber/"
    ),
    "projects_project_close": "PATCH /api/projects/{project_id}/",
    "projects_project_update": "PATCH /api/projects/{project_id}/",
    "projects_service_assign_service_type": "PATCH /api/services/{service_id}/",
    "projects_service_delete": "DELETE /api/services/{service_id}/",
    "projects_service_merge": "POST /api/services/{service_id}/merge/",
    "projects_service_move": "POST /api/services/{service_id}/move/",
    "projects_service_reassign_logbook": (
        "POST /api/services/{service_id}/reassign-logbook/"
    ),
    "projects_service_set_order": "POST /api/services/reorder/",
    "projects_service_update": "PATCH /api/services/{service_id}/",
    "split_timestamp": "POST /api/timestamps/{timestamp}/split/",
    "timestamps": "POST /api/timestamps/",
}

# Web views without API route: either out of scope (see specs/complete-api)
# or the package which adds the route
NOT_IN_API = {
    "accounts_api_tokens": "out of scope: own profile (the API deletes tokens)",
    "accounts_cli_login": "out of scope: own profile (logs wb in)",
    "accounts_update": "out of scope: own profile",
    "awt_absence_confirm": "out of scope: personnel administration",
    "contacts_group_delete": "out of scope: deleting contacts",
    "contacts_newsletter_outreach_basecamp": (
        "out of scope: installation webhook (Basecamp newsletter outreach)"
    ),
    "contacts_organization_delete": "out of scope: deleting contacts",
    "contacts_person_delete": "out of scope: deleting contacts",
    "credit_control_creditentry_assign": "out of scope: bookkeeping",
    "credit_control_creditentry_create": "out of scope: bookkeeping",
    "credit_control_creditentry_delete": "out of scope: bookkeeping",
    "credit_control_creditentry_update": "out of scope: bookkeeping",
    "credit_control_creditentry_upload": "out of scope: bookkeeping",
    "credit_control_export_debtors": "out of scope: bookkeeping",
    "expenses_expensereport_create": "out of scope: bookkeeping",
    "expenses_expensereport_delete": "out of scope: bookkeeping",
    "expenses_expensereport_update": "out of scope: bookkeeping",
    "invoices_invoice_send": "out of scope: sending mail",
    "invoices_recurringinvoice_create_in_advance": "out of scope: sending mail",
    "invoices_recurringinvoice_create_invoices": (
        "out of scope: sending mail (the fairy tasks create them daily)"
    ),
    "invoices_reminders": "out of scope: sending mail",
    "invoices_send_reminder": "out of scope: sending mail",
    "projects_project_pin": "out of scope: own profile (pinned projects)",
    "projects_service_pin": "out of scope: own profile (pinned services)",
}


class APISchemaTest(SimpleTestCase):
    def test_unique_schema_names(self):
        """The OpenAPI document names schemas by their class name, classes
        with the same name overwrite each other there"""
        root = Path(__file__).parent
        modules = {
            ".".join(path.relative_to(root.parent).with_suffix("").parts)
            for pattern in ["*/api.py", "*/schemas.py", "api*.py", "search.py"]
            for path in root.glob(pattern)
        } | {"workbench.tools.api"}
        names = {}
        for module_name in sorted(modules):
            module = importlib.import_module(module_name)
            for name, obj in vars(module).items():
                if (
                    inspect.isclass(obj)
                    and issubclass(obj, Schema)
                    and obj.__module__ == module_name
                ):
                    with self.subTest(name=name):
                        self.assertNotIn(name, names, (module_name, names.get(name)))
                    names[name] = module_name

    def test_query_parameters_have_descriptions(self):
        """Every query parameter is described in the OpenAPI document (except
        ninja's limit and offset of paginated endpoints)"""
        schema = api.get_openapi_schema(path_prefix="/api/")
        missing = [
            f"{method.upper()} {path} {parameter['name']}"
            for path, operations in schema["paths"].items()
            for method, operation in operations.items()
            for parameter in operation.get("parameters", [])
            if parameter["in"] == "query"
            and parameter["name"] not in {"limit", "offset"}
            and not parameter.get("description")
        ]
        self.assertEqual(missing, [])

    def test_request_bodies_reject_unknown_fields(self):
        """Request bodies (also nested objects) reject unknown fields, data
        under a wrong key would be lost silently (``InputSchema``)"""
        schema = api.get_openapi_schema(path_prefix="/api/")
        components = schema["components"]["schemas"]

        def refs(obj):
            if isinstance(obj, dict):
                for key, value in obj.items():
                    if key == "$ref":
                        yield value.rsplit("/", 1)[-1]
                    else:
                        yield from refs(value)
            elif isinstance(obj, list):
                for value in obj:
                    yield from refs(value)

        todo = [
            name
            for operations in schema["paths"].values()
            for operation in operations.values()
            for name in refs(operation.get("requestBody", {}))
        ]
        seen = set()
        while todo:
            if (name := todo.pop()) in seen:
                continue
            seen.add(name)
            todo.extend(refs(components[name]))
            with self.subTest(name=name):
                self.assertFalse(components[name].get("additionalProperties", True))
        self.assertIn("PlannedWorkIn", seen)

    def test_schema(self):
        """The OpenAPI document is generated without errors"""
        schema = api.get_openapi_schema(path_prefix="/api/")
        self.assertIn("/api/offers/{offer_id}/", schema["paths"])

        # Shared filters are described
        parameters = {
            parameter["name"]: parameter
            for parameter in schema["paths"]["/api/offers/"]["get"]["parameters"]
        }
        for name in ["q", "owned_by", "customer", "project", "period", "since"]:
            with self.subTest(name=name):
                self.assertTrue(parameters[name].get("description"), parameters[name])


class CoverageTest(SimpleTestCase):
    def test_web_views_writing_data_are_in_the_api(self):
        """Everything a user can change in the web interface can be changed
        through the API, or ``NOT_IN_API`` says why not (yet)"""

        skip = ("api/", "^admin/", "__debug__/")

        def walk(patterns):
            for pattern in patterns:
                if isinstance(pattern, URLResolver):
                    if not str(pattern.pattern).startswith(skip):
                        yield from walk(pattern.url_patterns)
                elif pattern.name:
                    yield pattern.name, getattr(pattern.callback, "view_class", None)

        views = dict(walk(get_resolver().url_patterns))
        self.assertEqual(WRITING_FUNCTION_VIEWS - views.keys(), set())
        writing = WRITING_FUNCTION_VIEWS | {
            name
            for name, view_class in views.items()
            if view_class
            and issubclass(
                view_class, (generic.CreateView, generic.UpdateView, generic.DeleteView)
            )
        }
        self.assertEqual(sorted(writing - API_ROUTES.keys() - NOT_IN_API.keys()), [])
        # Shrink NOT_IN_API when adding routes
        self.assertEqual(sorted(API_ROUTES.keys() & NOT_IN_API.keys()), [])
        self.assertEqual(sorted((API_ROUTES.keys() | NOT_IN_API.keys()) - writing), [])

        schema = api.get_openapi_schema(path_prefix="/api/")
        routes = {
            f"{method.upper()} {path}"
            for path, operations in schema["paths"].items()
            for method in operations
        }
        self.assertEqual(
            {name: route for name, route in API_ROUTES.items() if route not in routes},
            {},
        )
        self.assertEqual(
            {
                name: reason
                for name, reason in NOT_IN_API.items()
                if not re.fullmatch(r"out of scope: .+|package \d\d", reason)
            },
            {},
        )


class WarningCodesTest(SimpleTestCase):
    def test_warnings_have_codes(self):
        """Every warning has a stable kebab-case code, the API's
        ``ignore_warnings`` names them"""
        root = Path(__file__).parent
        calls = 0
        for path in sorted(root.rglob("*.py")):
            if path.name.startswith("test"):
                continue
            for node in ast.walk(ast.parse(path.read_text())):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_warning"
                ):
                    continue
                calls += 1
                code = next(
                    (kw.value for kw in node.keywords if kw.arg == "code"), None
                )
                with self.subTest(path=str(path.relative_to(root)), line=node.lineno):
                    self.assertIsNotNone(code, "add_warning() without code=")
                    # Codes from variables (e.g. merge_warnings()) are fine
                    if isinstance(code, ast.Constant):
                        self.assertRegex(code.value, r"^[a-z0-9]+(-[a-z0-9]+)*$")
        self.assertGreater(calls, 50)


class UnknownShortNamesTest(TestCase):
    def test_unknown_short_names(self):
        """Filters by short name reject unknown ones instead of finding
        nothing"""
        user = factories.UserFactory.create(_short_name="ab")
        self.client.force_login(user)
        for url, param in [
            ("/api/projects/", "owned_by"),
            ("/api/offers/", "owned_by"),
            ("/api/recurring-invoices/", "owned_by"),
            ("/api/deals/", "owned_by"),
            ("/api/deals/", "contributor"),
            ("/api/notes/", "created_by"),
            ("/api/absences/", "user"),
            ("/api/logbook/hours/", "rendered_by"),
        ]:
            with self.subTest(url=url, param=param):
                response = self.client.get(url, {param: "AB"})
                self.assertEqual(response.status_code, 200, response.content)
                response = self.client.get(url, {param: "xy"})
                self.assertEqual(response.status_code, 422, response.content)
                self.assertEqual(
                    response.json()["detail"][0]["loc"], ["query", "filters", param]
                )


class OwnersWhoLeftTest(TestCase):
    def test_owners_who_left_sent_back_unchanged(self):
        """Owners who left can be sent back unchanged, like the forms keep
        them; they can't become the owner of something else"""
        former = factories.UserFactory.create(_short_name="old", is_active=False)
        self.client.force_login(factories.UserFactory.create())
        project = factories.ProjectFactory.create(owned_by=former)
        objects = [
            ("projects", project, factories.ProjectFactory.create()),
            (
                "offers",
                factories.OfferFactory.create(
                    project=project,
                    owned_by=former,
                    title="Offer",
                    postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
                ),
                factories.OfferFactory.create(),
            ),
            (
                "invoices",
                factories.InvoiceFactory.create(
                    project=project,
                    customer=project.customer,
                    owned_by=former,
                    postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
                ),
                factories.InvoiceFactory.create(),
            ),
            (
                "recurring-invoices",
                factories.RecurringInvoiceFactory.create(
                    owned_by=former,
                    postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
                ),
                factories.RecurringInvoiceFactory.create(),
            ),
            (
                "campaigns",
                factories.CampaignFactory.create(owned_by=former),
                factories.CampaignFactory.create(),
            ),
            (
                "deals",
                factories.DealFactory.create(owned_by=former),
                factories.DealFactory.create(),
            ),
        ]
        for path, unchanged, other in objects:
            for obj, status in [(unchanged, 200), (other, 422)]:
                with self.subTest(path=path, status=status):
                    response = self.client.patch(
                        f"/api/{path}/{obj.pk}/",
                        {"owned_by": "old"},
                        content_type="application/json",
                    )
                    self.assertEqual(response.status_code, status, response.content)


class CodesTest(TestCase):
    def test_detail_by_code(self):
        """Projects, offers, invoices and deals are found by their ID or code"""
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project)
        invoice = factories.InvoiceFactory.create(
            project=project, customer=project.customer, contact=project.contact
        )
        without_project = factories.InvoiceFactory.create()
        deal = factories.DealFactory.create()
        self.client.force_login(project.owned_by)

        for url, obj in [
            ("/api/projects/{}/", project),
            ("/api/offers/{}/", offer),
            ("/api/invoices/{}/", invoice),
            ("/api/invoices/{}/", without_project),
            ("/api/deals/{}/", deal),
        ]:
            for value in [obj.pk, obj.code]:
                with self.subTest(url=url, value=value):
                    response = self.client.get(url.format(value))
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertEqual(response.json()["id"], obj.pk)
        self.assertEqual(self.client.get("/api/projects/1999-9999/").status_code, 404)
        self.assertEqual(self.client.get("/api/offers/nope/").status_code, 404)
        # Changing still works, also by code
        response = self.client.patch(
            f"/api/projects/{project.pk}/",
            {"title": "Renamed"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        for method, url, data in [
            ("patch", f"/api/projects/{project.code}/", {"title": "Renamed"}),
            ("patch", f"/api/offers/{offer.code}/", {"title": "Renamed"}),
            ("put", f"/api/offers/{offer.code}/", {"title": "Renamed"}),
            ("patch", f"/api/deals/{deal.code}/", {"title": "Renamed"}),
            ("post", f"/api/deals/{deal.code}/status/", {"status": "open"}),
            (
                "post",
                f"/api/invoices/{invoice.code}/postpone-reminders/",
                {"until": None},
            ),
        ]:
            with self.subTest(method=method, url=url):
                response = getattr(self.client, method)(
                    f"{url}?dry_run=true", data, content_type="application/json"
                )
                self.assertNotIn(
                    "path",
                    [
                        error["loc"][0]
                        for error in response.json().get("detail", [])
                        if error["loc"]
                    ],
                    response.content,
                )


class ErrorsTest(TestCase):
    def test_error_shape(self):
        """All errors are lists of locations and messages, like validation
        errors, and documented"""
        response = self.client.get("/api/me/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": [{"loc": [], "msg": ANY}]})

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/api/offers/999999/")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": [{"loc": [], "msg": ANY}]})
        # Also unknown paths, IDs which aren't numbers and wrong methods
        for method, url, status in [
            ("get", "/api/offerz/", 404),
            ("get", "/api/offers/abc/", 404),
            ("delete", "/api/offers/", 405),
        ]:
            with self.subTest(url=url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json(), {"detail": [{"loc": [], "msg": ANY}]})

        with override_settings(FEATURES={FEATURES.DEALS: F.NEVER}):
            response = self.client.get("/api/deals/")
        self.assertEqual(response.status_code, 403)
        [error] = response.json()["detail"]
        self.assertIn("feature", error["msg"])

        schema = api.get_openapi_schema(path_prefix="/api/")
        responses = schema["paths"]["/api/offers/"]["get"]["responses"]
        self.assertIn("4XX", responses)
        self.assertIn("Error", schema["components"]["schemas"])


class NullTest(TestCase):
    def test_null_is_refused_not_a_crash(self):
        """Null for required fields whose forms read them in clean() or which
        are looked up first is refused, not a crash"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        offer = factories.OfferFactory.create()
        invoice = factories.InvoiceFactory.create()
        hours = factories.LoggedHoursFactory.create(rendered_by=user)
        cost = factories.LoggedCostFactory.create(rendered_by=user)
        for method, url, body in [
            ("patch", f"/api/offers/{offer.pk}/", {"status": None}),
            ("patch", f"/api/invoices/{invoice.pk}/", {"tax_rate": None}),
            ("patch", f"/api/logbook/hours/{hours.pk}/", {"rendered_by": None}),
            ("patch", f"/api/logbook/costs/{cost.pk}/", {"rendered_by": None}),
            (
                "post",
                "/api/logbook/hours/",
                {
                    "service": hours.service_id,
                    "hours": "1",
                    "description": "Work",
                    "rendered_by": None,
                },
            ),
        ]:
            with self.subTest(url=url, body=body):
                response = getattr(self.client, method)(
                    url, body, content_type="application/json"
                )
                self.assertEqual(response.status_code, 422, response.content)
                # Null is the empty value of related objects: required
                (field,) = body.keys() - {"service", "hours", "description"}
                self.assertIn(
                    ["body", "data", field],
                    [e["loc"] for e in response.json()["detail"]],
                )


class DryRunTest(TestCase):
    def test_created_in_dry_run_has_no_id(self):
        """Objects created with dry_run don't exist: no ID and no URL"""
        self.client.force_login(factories.UserFactory.create())
        server = factories.ServerFactory.create()
        organization = factories.OrganizationFactory.create()
        for url, body in [
            ("/api/hosting/servers/", {"title": "New"}),
            (
                "/api/hosting/sites/",
                {
                    "title": "beispiel.ch",
                    "server": server.pk,
                    "customer": organization.pk,
                },
            ),
            ("/api/contacts/groups/", {"title": "Christmas cards"}),
        ]:
            with self.subTest(url=url):
                response = self.client.post(
                    url + "?dry_run=true", body, content_type="application/json"
                )
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(
                    (response.json()["id"], response.json()["url"]), (None, None)
                )


class DecimalsTest(TestCase):
    def test_decimals_as_stored(self):
        """Changes output decimals with their places like reading them"""
        offer = factories.OfferFactory.create(
            title="Offer", postal_address="Hans Muster\nMusterweg 1"
        )
        factories.ServiceFactory.create(
            offer=offer, project=offer.project, effort_hours=10, effort_rate=100
        )
        invoice = factories.InvoiceFactory.create(
            postal_address="Hans Muster\nMusterweg 1",
            owned_by=offer.owned_by,
            subtotal=1000,
        )
        self.client.force_login(offer.owned_by)
        for url in [f"/api/offers/{offer.pk}/", f"/api/invoices/{invoice.pk}/"]:
            with self.subTest(url=url):
                response = self.client.patch(
                    url, {"discount": "5"}, content_type="application/json"
                )
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["discount"], "5.00")
                self.assertEqual(response.json(), self.client.get(url).json())

    def test_created_decimals_as_stored(self):
        """Creating outputs decimals with their places like reading them"""
        service = factories.ServiceFactory.create()
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create(
                default_billing_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
            ),
        )
        self.client.force_login(service.project.owned_by)
        for url, data, field in [
            (
                "/api/recurring-invoices/",
                {
                    "customer": person.organization_id,
                    "contact": person.pk,
                    "title": "Hosting",
                    "periodicity": "yearly",
                    "subtotal": "1200",
                    "third_party_costs": "0",
                },
                "subtotal",
            ),
            (
                "/api/logbook/hours/",
                {"service": service.pk, "hours": "1", "description": "Work"},
                "hours",
            ),
            (
                "/api/logbook/costs/",
                {"service": service.pk, "cost": "10", "description": "Printing"},
                "cost",
            ),
            (
                "/api/absences/",
                {
                    "starts_on": weekday().isoformat(),
                    "days": "1",
                    "reason": "vacation",
                    "description": "Holidays",
                },
                "days",
            ),
        ]:
            with self.subTest(url=url):
                response = self.client.post(url, data, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content)
                created = response.json()
                (read,) = [
                    item
                    for item in self.client.get(
                        url, {"since": "2000-01-01"} if "absences" in url else {}
                    ).json()["items"]
                    if item["id"] == created["id"]
                ]
                self.assertEqual(created[field], read[field])
