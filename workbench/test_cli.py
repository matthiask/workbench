import datetime as dt
import io
import json
import os
import re
import tempfile
import threading
import types
import urllib.parse
import urllib.request
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import click
import wb
from click.shell_completion import get_completion_class
from click.testing import CliRunner
from django.conf import settings
from django.core import mail
from django.http import (
    HttpResponseNotFound,
    HttpResponsePermanentRedirect,
    JsonResponse,
)
from django.test import Client, TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import cli_version, factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.models import APIToken, Team
from workbench.api_keys import KEYS
from workbench.awt.models import Absence
from workbench.contacts.models import Group, Organization, Person
from workbench.deals.models import AttributeGroup, Deal
from workbench.hosting.models import Server, Site
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.logbook.models import Break, LoggedCost, LoggedHours
from workbench.notes.models import Note
from workbench.offers.models import Offer
from workbench.planning.models import PlannedWork
from workbench.projects.models import (
    BudgetTransfer,
    Campaign,
    InternalType,
    Project,
    Service,
)
from workbench.reporting.models import FreezeDate
from workbench.timer.models import Timestamp
from workbench.tools.testing import weekday
from workbench.tools.validation import in_days, monday


class Response:
    """The parts of a requests response the CLI uses"""

    def __init__(self, response):
        self.status_code = response.status_code
        self.ok = response.status_code < 400
        self.reason = getattr(response, "reason_phrase", "")
        self.headers = response.headers
        self.content = response.content
        self.text = response.content.decode(errors="replace")
        self._response = response

    def json(self):
        return json.loads(self.content)


class CLITest(TestCase):
    """Runs the real CLI against the API, requests go through the test client"""

    def setUp(self):
        self.api_client = Client()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name).resolve()
        for patcher in [
            patch.object(wb.core.requests, "request", self.request),
            patch.object(wb.core, "CONFIG", self.directory / "workbench.toml"),
            patch.object(wb.core, "BUG_REPORTS", self.directory / "reports"),
            patch.object(wb.core, "CACHE", self.directory / "cache"),
            patch.object(wb.core.console, "_width", 250),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)
        wb.core._check_version.cache_clear()

    def tearDown(self):
        deactivate_all()

    def request(
        self, method, url, *, headers, timeout, params=None, json=None, **kwargs
    ):
        url = urllib.parse.urlsplit(url)
        path = url.path
        if params and method != "GET":
            path = f"{path}?{urllib.parse.urlencode(params, doseq=True)}"
        if method == "GET":
            response = self.api_client.get(path, params, headers=headers)
        else:
            response = getattr(self.api_client, method.lower())(
                path, json, content_type="application/json", headers=headers
            )
        return Response(response)

    def wb(self, *args, user=None, token=None, debug=True, input=None):
        if not token:
            _token, token = APIToken.create_for(
                user=user or self.user, title="Tests", access="write"
            )
        # Store the token like `wb login`, but don't change the current
        # installation, tests may have configured others
        config = wb.core.read_config()
        config["installations"].setdefault("http://testserver", {})["token"] = token
        wb.core.write_config(config)
        result = CliRunner().invoke(
            wb.cli,
            [str(arg) for arg in args],
            env={
                "WORKBENCH_URL": "http://testserver",
                "WB_DEBUG": "1" if debug else "",
            },
            input=input,
        )
        if result.exception and not isinstance(result.exception, SystemExit):
            raise result.exception
        return result

    def assertSections(self, output, titles):
        """One blank line before each title, never two in a row (tables end
        with a blank line, untitled ones start with one)"""
        lines = [line.strip() for line in output.splitlines()]
        for title in titles:
            self.assertEqual(lines[lines.index(title) - 1], "", title)
        self.assertNotIn("\n\n\n", "\n".join(lines), output)

    def test_html_error(self):
        """Pages which aren't API responses (e.g. a 404 of an older server)
        print their status and a hint, not their HTML"""

        def request(method, url, **kwargs):
            return Response(
                HttpResponseNotFound("<!doctype html><html><h1>Not Found</h1>")
            )

        with patch.object(wb.core.requests, "request", request):
            result = self.wb("me")
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("404: Not Found", result.output)
        self.assertIn("older Workbench", result.output)
        self.assertNotIn("<html>", result.output)

    def test_retries_are_idempotent(self):
        """Requests changing data are sent with an Idempotency-Key and sent
        again with the same key after timeouts and while the first attempt
        is in progress: the note is created once"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        keys = []
        in_progress = JsonResponse(
            {
                "detail": [
                    {
                        "loc": [],
                        "msg": "In progress.",
                        "code": "idempotency-key-in-progress",
                    }
                ]
            },
            status=409,
        )
        in_progress.json = lambda: json.loads(in_progress.content)

        def request(method, url, **kwargs):
            if method == "GET":
                return self.request(method, url, **kwargs)
            keys.append(kwargs["headers"].get("idempotency-key"))
            if len(keys) == 2:
                return Response(in_progress)
            response = self.request(method, url, **kwargs)
            if len(keys) == 1:
                # Done, but the response is lost
                raise wb.core.requests.ReadTimeout("Read timed out.")
            return response

        with (
            patch.object(wb.core.requests, "request", request),
            patch.object(wb.core, "_sleep") as sleep,
        ):
            result = self.wb(
                "notes",
                "create",
                "--project",
                project.pk,
                "--title",
                "Call",
                "--description",
                "Budget approved",
            )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Note.objects.count(), 1)
        self.assertEqual(len(keys), 3)
        self.assertTrue(keys[0])
        self.assertEqual(set(keys), {keys[0]})
        self.assertEqual(sleep.call_count, 2)

        # The next command uses another key
        keys.clear()
        with patch.object(wb.core.requests, "request", request):
            result = self.wb("notes", "delete", Note.objects.get().pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Note.objects.count(), 0)

    def test_moved_installation(self):
        """Installations redirecting permanently to another host over HTTPS
        move in the configuration: following the redirect would drop the
        token (requests does for other hosts), each request a 401"""
        _token, token = APIToken.create_for(
            user=self.user, title="Tests", access="write"
        )
        wb.core.write_config({
            "current": "https://old.example",
            "installations": {"https://old.example": {"token": token}},
        })
        moved = {"https://old.example": "https://new.example"}

        def request(method, url, **kwargs):
            parts = urllib.parse.urlsplit(url)
            if new := moved.get(f"{parts.scheme}://{parts.netloc}"):
                response = HttpResponsePermanentRedirect(f"{new}{parts.path}")
                return Response(response)
            return self.request(method, url, **kwargs)

        with patch.object(wb.core.requests, "request", request):
            result = CliRunner().invoke(wb.cli, ["me"], env={"WB_DEBUG": "1"})
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn(self.user.get_full_name(), result.output)
            self.assertIn("moved to https://new.example", result.output)
            config = wb.core.read_config()
            self.assertEqual(config["current"], "https://new.example")
            self.assertEqual(
                config["installations"], {"https://new.example": {"token": token}}
            )

            # Not to HTTP
            moved["https://new.example"] = "http://insecure.example"
            result = CliRunner().invoke(wb.cli, ["me"], env={"WB_DEBUG": "1"})
            self.assertEqual(result.exit_code, 1)
            self.assertEqual(wb.core.read_config()["current"], "https://new.example")

            # Logging out too, from the new URL
            del moved["https://new.example"]
            wb.core.write_config({
                "current": "https://old.example",
                "installations": {"https://old.example": {"token": token}},
            })
            result = CliRunner().invoke(wb.cli, ["logout"], env={"WB_DEBUG": "1"})
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Logged out from https://new.example.", result.output)
            self.assertFalse(APIToken.objects.filter(title="Tests").exists())
            self.assertEqual(wb.core.read_config()["installations"], {})

    def file(self, content):
        path = self.directory / "data.yaml"
        path.write_text(content)
        return path

    @property
    def user(self):
        if not hasattr(self, "_user"):
            self._user = factories.UserFactory.create(_short_name="ab")
        return self._user

    def test_projects(self):
        """Search, show and create projects"""
        project = factories.ProjectFactory.create(title="Relaunch", owned_by=self.user)
        factories.OfferFactory.create(project=project, title="Phase 1")

        deal = factories.DealFactory.create(title="Noted deal")
        result = self.wb(
            "notes",
            "create",
            "--deal",
            deal.pk,
            "--title",
            "Call",
            "--description",
            "Budget approved",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.wb("notes", "search", "budget")
        self.assertIn("Noted deal", result.output)
        self.assertIn("Budget approved", result.output)
        result = self.wb("notes", "create", "--title", "Call", "--description", "x")
        self.assertEqual(result.exit_code, 1)
        self.assertIn(
            "exactly one of deal, invoice, recurring_invoice, project", result.output
        )
        result = self.wb(
            "notes",
            "create",
            "--project",
            project.pk,
            "--title",
            "Debriefing",
            "--description",
            "-",
            input="Prototype first\n\nThen the implementation.\n",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        notes = Note.objects.count()
        result = self.wb(
            "notes",
            "create",
            "--project",
            project.pk,
            "--title",
            "Maybe",
            "--description",
            "x",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        self.assertEqual(Note.objects.count(), notes)
        result = self.wb("notes", "search", "--project", project.pk)
        self.assertIn("Prototype first", result.output)
        self.assertNotIn("Budget approved", result.output)

        result = self.wb("me")
        self.assertEqual(result.exit_code, 0)
        self.assertIn(self.user.get_full_name(), result.output)

        result = self.wb("users", "search", self.user._short_name)
        self.assertEqual(result.exit_code, 0)
        self.assertIn(self.user.get_full_name(), result.output)

        result = self.wb("projects", "search", "relaunch")
        self.assertIn(project.code, result.output)
        result = self.wb("projects", "show", project.pk)
        self.assertIn("Phase 1", result.output)

        result = self.wb("contacts", "search", project.customer.name.split()[0])
        self.assertIn(project.customer.name, result.output)
        result = self.wb("organizations", "show", project.customer_id)
        self.assertIn(project.contact.full_name, result.output)
        result = self.wb("people", "show", project.contact_id)
        self.assertIn(project.customer.name, result.output)

        result = self.wb(
            "projects",
            "create",
            "--title",
            "Second",
            "--contact",
            project.contact_id,
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0)
        self.assertIn("Dry run", result.output)

        # Warnings of the web interface are errors without a field
        result = self.wb(
            "projects", "create", "--title", "Second", "--customer", project.customer_id
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn(
            "No contact selected. (warning, ignore with --ignore-warning no-contact)\n",
            result.output,
        )
        result = self.wb(
            "projects",
            "create",
            "--title",
            "Second",
            "--customer",
            project.customer_id,
            "--ignore-warning",
            "no-contact",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(Project.objects.filter(title="Second").exists())

        update = ["projects", "update", project.pk]
        result = self.wb(*update, "--logging-until", "2099-12-31")
        self.assertIn("Logging until  2099-12-31", result.output)
        result = self.wb(*update, "--logging-until", "2099-12-31", "--no-logging-until")
        self.assertIn("Use either --logging-until", result.output)
        result = self.wb(*update, "--no-logging-until")
        self.assertNotIn("Logging until", result.output)

        result = self.wb("projects", "update", project.pk, "--title", "Relaunch 2027")
        self.assertEqual(result.exit_code, 0, result.output)
        deal = factories.DealFactory.create(project=project, title="Phase 2")
        result = self.wb(
            "projects",
            "update",
            project.pk,
            "--close",
            "--ignore-warning",
            "deals-declined",
        )
        self.assertIn(f"Closed on  {dt.date.today()}", result.output)
        project.refresh_from_db()
        self.assertEqual(
            (project.title, project.closed_on), ("Relaunch 2027", dt.date.today())
        )
        result = self.wb("projects", "update", project.pk, "--reopen")
        # Deals declined by closing stay declined
        self.assertIn(f"Stays declined: {deal.code} Phase 2", result.output)
        project.refresh_from_db()
        self.assertIsNone(project.closed_on)
        result = self.wb("projects", "update", project.pk, "--close", "--reopen")
        self.assertEqual(result.exit_code, 1)

        # Closing discards offers in preparation, their planned work needs a
        # decision
        offer = factories.OfferFactory.create(project=project, title="Website")
        factories.PlannedWorkFactory.create(
            project=project, offer=offer, weeks=[monday() + dt.timedelta(days=7)]
        )
        result = self.wb("projects", "update", project.pk, "--close")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("delete_planned_work", result.output)
        result = self.wb(
            "projects", "update", project.pk, "--close", "--delete-planned-work"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(offer.planned_work.exists())
        self.assertIn(f"Discarded: {offer.code} Website\n", result.output)

    @override_settings(
        FEATURES={
            FEATURES.CAMPAIGNS: F.ALWAYS,
            FEATURES.LABOR_COSTS: F.ALWAYS,
            FEATURES.PLANNING: F.ALWAYS,
        }
    )
    def test_project_fields(self):
        """All fields of the project form can be changed"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        campaign = factories.CampaignFactory.create(
            title="Spring campaign", customer=project.customer
        )
        factories.CostCenterFactory.create(title="Development")
        result = self.wb(
            "projects",
            "update",
            project.pk,
            "--campaign",
            campaign.pk,
            "--cost-center",
            "Development",
            "--flat-rate",
            "160",
            "--budget-alert-at",
            "8000",
            "--suppress-planning-update-mails",
            "--no-contact",
            "--ignore-warning",
            "no-contact",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Spring campaign", result.output)
        self.assertIn("Development", result.output)
        project.refresh_from_db()
        self.assertEqual(project.campaign, campaign)
        self.assertEqual(project.flat_rate, 160)
        self.assertEqual(project.budget_alert_at, 8000)
        self.assertTrue(project.suppress_planning_update_mails)
        self.assertIsNone(project.contact)

        result = self.wb("projects", "show", project.pk)
        self.assertIn("Budget alert at  8000.00", result.output)

        result = self.wb(
            "projects",
            "update",
            project.pk,
            "--no-campaign",
            "--no-cost-center",
            "--no-flat-rate",
            "--no-budget-alert",
            "--send-planning-update-mails",
            "--ignore-warning",
            "no-contact",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        project.refresh_from_db()
        self.assertEqual(
            (
                project.campaign,
                project.cost_center,
                project.flat_rate,
                project.budget_alert_at,
                project.suppress_planning_update_mails,
            ),
            (None, None, None, None, False),
        )
        result = self.wb(
            "projects", "update", project.pk, "--flat-rate", "1", "--no-flat-rate"
        )
        self.assertEqual(result.exit_code, 1)

    def test_project_delete(self):
        """Projects created by mistake are deleted, others are refused"""
        project = factories.ProjectFactory.create(title="Mistake")
        result = self.wb("projects", "delete", project.code, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        self.assertTrue(Project.objects.filter(pk=project.pk).exists())

        offer = factories.OfferFactory.create(project=project)
        result = self.wb("projects", "delete", project.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Cannot delete", result.output)

        offer.delete()
        result = self.wb("projects", "delete", project.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted {project.code}.", result.output)
        self.assertFalse(Project.objects.filter(pk=project.pk).exists())

    def test_budget_transfers(self):
        """Budget transfers are listed, created, changed and deleted; the
        project shows them"""
        source = factories.ProjectFactory.create(title="Kampagne")
        offer = factories.OfferFactory.create(project=source, status=Offer.ACCEPTED)
        factories.ServiceFactory.create(project=source, offer=offer, cost=10000)
        offer.save()
        factories.InvoiceFactory.create(
            project=source,
            customer=source.customer,
            contact=source.contact,
            subtotal=10000,
            status=Invoice.SENT,
            invoiced_on=in_days(-10),
            due_on=in_days(20),
        )
        target = factories.ProjectFactory.create(title="Re-Konzeption")

        create = ["projects", "budget-transfers", "create", source.code]
        create += ["--title", "Phase 2", "--amount", 3000]
        result = self.wb(*create, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        self.assertFalse(BudgetTransfer.objects.exists())
        result = self.wb(*create)
        self.assertEqual(result.exit_code, 0, result.output)
        transfer = BudgetTransfer.objects.get()
        self.assertEqual((transfer.amount, transfer.to_project), (3000, None))

        update = ["projects", "budget-transfers", "update", transfer.pk]
        result = self.wb(*update, "--amount", 20000)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("At most 10’000.00 can be transferred", result.output)
        result = self.wb(*update, "--to-project", target.code, "--notes", "Later")
        self.assertEqual(result.exit_code, 0, result.output)
        transfer.refresh_from_db()
        self.assertEqual((transfer.to_project, transfer.notes), (target, "Later"))

        # The budget statistics show what the delta counts as invoiced
        result = self.wb("reports", "budget")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Transferred", result.output)
        self.assertIn("-3000.00", result.output)

        result = self.wb("projects", "budget-transfers", "list", target.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Phase 2", result.output)
        self.assertIn("+3000.00", result.output)
        result = self.wb("projects", "show", source.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Budget transfers", result.output)
        self.assertIn("-3000.00", result.output)
        # Fields, budget transfers and offers
        self.assertSections(result.output, [])

        result = self.wb(*update, "--reserve")
        self.assertEqual(result.exit_code, 0, result.output)
        transfer.refresh_from_db()
        self.assertIsNone(transfer.to_project)

        result = self.wb("projects", "budget-transfers", "delete", transfer.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted budget transfer {transfer.pk}.", result.output)
        self.assertFalse(BudgetTransfer.objects.exists())

    def test_filter_zero(self):
        """There's nothing with the ID 0, commands don't drop the filter"""
        project = factories.ProjectFactory.create(title="Relaunch")
        for command in [
            ("projects", "search", "--customer", 0),
            ("projects", "stats", "--customer", 0),
            ("services", "search", "--project", 0),
            ("hours", "search", "--project", 0),
        ]:
            with self.subTest(command=command):
                factories.LoggedHoursFactory.create(service__project=project)
                result = self.wb(*command)
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertNotIn(project.code, result.output)

    def test_dry_runs_show_changes(self):
        """Dry runs show the changed fields to have them confirmed"""
        service = factories.ServiceFactory.create(effort_type="Design", effort_rate=100)
        result = self.wb(
            *("services", "update", service.pk, "--hourly-rate", 150, "--optional"),
            *("--description", "New text", "--cost", 90, "--third-party-costs", 80),
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        for text in ["150.00 (Design)", "optional", "New text", "costs 80.00"]:
            self.assertIn(text, result.output)

        invoice = factories.InvoiceFactory.create(postal_address="Beispiel AG\nBern")
        result = self.wb("invoices", "show", invoice.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertRegex(result.output, r"(?s)Postal address.*Beispiel AG.*Bern")
        self.assertIn(str(invoice.contact.full_name), result.output)

    def test_moving_the_last_person(self):
        """Organizations archived with their last person are mentioned"""
        previous = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(organization=previous)
        other = factories.OrganizationFactory.create()
        for args in [["--dry-run"], []]:
            result = self.wb(
                "people", "update", person.pk, "--organization", other.pk, *args
            )
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn(f"Archived {previous.name} (#{previous.pk})", result.output)
        previous.refresh_from_db()
        self.assertTrue(previous.is_archived)

    def test_projected_invoices_set(self):
        """The projected invoices of a project are replaced from options or a
        file"""
        project = factories.ProjectFactory.create()
        first, second = in_days(30).isoformat(), in_days(60).isoformat()
        result = self.wb(
            "projected-invoices",
            "set",
            project.code,
            "--invoice",
            f"{first}=5000:Phase 1",
            "--invoice",
            f"{second}=2500.50",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("projected gross margin 7500.50", result.output)
        self.assertEqual(
            list(project.projected_invoices.values_list("gross_margin", "description")),
            [(5000, "Phase 1"), (2500.5, "")],
        )

        # Descriptions which aren't given are kept, empty ones are removed
        descriptions = project.projected_invoices.values_list("description", flat=True)
        self.wb("projected-invoices", "set", project.pk, "--invoice", f"{first}=6000")
        self.assertEqual(list(descriptions.all()), ["Phase 1"])
        self.wb("projected-invoices", "set", project.pk, "--invoice", f"{first}=6000:")
        self.assertEqual(list(descriptions.all()), [""])

        path = self.directory / "projected.yaml"
        path.write_text(
            f"- invoiced_on: {second}\n  gross_margin: 3000\n  description: Rest\n"
        )
        result = self.wb("projected-invoices", "set", project.pk, "--file", path)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            list(project.projected_invoices.values_list("gross_margin", "description")),
            [(3000, "Rest")],
        )

        result = self.wb("projected-invoices", "set", project.pk, "--invoice", "x")
        self.assertEqual(result.exit_code, 2)
        result = self.wb("projected-invoices", "set", project.pk)
        self.assertEqual(result.exit_code, 1)
        result = self.wb("projected-invoices", "set", project.pk, "--clear")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(project.projected_invoices.exists())

    @override_settings(FEATURES={FEATURES.INTERNAL_TYPES: F.ALWAYS})
    def test_internal_projects(self):
        """Internal projects get their internal type by name"""
        InternalType.objects.create(name="Administration", percentage=100)
        contact = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        result = self.wb(
            "projects",
            "create",
            "--title",
            "Bookkeeping",
            "--contact",
            contact.pk,
            "--type",
            "internal",
            "--internal-type",
            "administration",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Internal type  Administration", result.output)
        project = Project.objects.get(title="Bookkeeping")
        self.assertEqual(project.internal_type.name, "Administration")

        result = self.wb("projects", "internal-types")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Administration", result.output)
        self.assertIn(str(project.internal_type.pk), result.output)

        result = self.wb("projects", "update", project.pk, "--type", "order")
        self.assertEqual(result.exit_code, 0, result.output)
        project.refresh_from_db()
        self.assertIsNone(project.internal_type)

    def test_invoices_create_mixed_sources(self):
        """Services invoices take the source of single services and disable
        logging on some of them"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.PostalAddressFactory.create(person=project.contact)
        capped = factories.ServiceFactory.create(
            project=project, effort_type="Design", effort_rate=100, effort_hours=10
        )
        maintenance = factories.ServiceFactory.create(
            project=project, effort_type="Dev", effort_rate=200
        )
        factories.LoggedHoursFactory.create(service=maintenance, hours=2)

        result = self.wb(
            "invoices",
            "create",
            "--project",
            project.pk,
            "--service",
            capped.pk,
            "--service",
            f"{maintenance.pk}:logbook",
            "--disable-logging",
            capped.pk,
        )
        self.assertEqual(result.exit_code, 0, result.output)
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.subtotal, 1000 + 400)
        capped.refresh_from_db()
        maintenance.refresh_from_db()
        self.assertEqual(
            (capped.allow_logging, maintenance.allow_logging), (False, True)
        )

        result = self.wb(
            "invoices", "create", "--project", project.pk, "--service", "1:hours"
        )
        self.assertEqual(result.exit_code, 2)
        self.assertIn("1:hours", result.output)

        # Lines differing from their service or source
        factories.LoggedHoursFactory.create(service=maintenance, hours=3)
        result = self.wb(
            "invoices",
            "create",
            "--project",
            project.pk,
            "--service",
            f"{maintenance.pk}:logbook",
            "--lines",
            self.file(f"{maintenance.pk}: {{title: Workshop, hours: 2}}\n"),
            "--ignore-warning",
            "already-one-in-preparation",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        line = Invoice.objects.latest("pk").services.get()
        self.assertEqual((line.title, line.effort_hours), ("Workshop", 2))

    def test_invoices_create(self):
        """Invoices in preparation are created from offers or with amounts"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.PostalAddressFactory.create(person=project.contact)
        offer = factories.OfferFactory.create(
            project=project, title="Phase 1", status=Offer.OFFERED
        )
        factories.ServiceFactory.create(
            project=project, offer=offer, title="Design", cost=1000
        )

        result = self.wb("invoices", "create", "--offer", offer.pk, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        self.assertFalse(Invoice.objects.exists())

        result = self.wb("invoices", "create", "--offer", offer.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Design", result.output)
        invoice = Invoice.objects.get()
        self.assertEqual(
            (invoice.status, invoice.total_excl_tax), (Invoice.IN_PREPARATION, 1000)
        )

        result = self.wb(
            "invoices", "create", "--project", project.pk, "--type", "down-payment"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("subtotal", result.output)
        result = self.wb(
            "invoices",
            "create",
            "--project",
            project.pk,
            "--type",
            "down-payment",
            "--subtotal",
            "500",
        )
        # Another invoice is in preparation
        self.assertEqual(result.exit_code, 1)
        self.assertIn("already-one-in-preparation", result.output)
        # Services are for services invoices only
        result = self.wb(
            "invoices",
            "create",
            "--project",
            project.pk,
            "--type",
            "down-payment",
            "--subtotal",
            "500",
            "--service",
            project.services.first().pk,
            "--ignore-warning",
            "already-one-in-preparation",
        )
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("Only services invoices", result.output)
        result = self.wb(
            "invoices",
            "create",
            "--project",
            project.pk,
            "--type",
            "down-payment",
            "--subtotal",
            "500",
            "--ignore-warning",
            "already-one-in-preparation",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Down payment", result.output)
        down_payment = Invoice.objects.get(type=Invoice.DOWN_PAYMENT)
        down_payment.status = Invoice.SENT
        down_payment.invoiced_on = in_days(0)
        down_payment.save()
        result = self.wb(
            "invoices",
            "create",
            "--project",
            project.pk,
            "--subtotal",
            "2000",
            "--down-payment",
            down_payment.pk,
            "--ignore-warning",
            "already-one-in-preparation",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("1500.00", result.output)
        self.assertIn(f"{down_payment.code} (500.00)", result.output)

        result = self.wb(
            "invoices",
            "create",
            "--project",
            project.pk,
            "--type",
            "credit",
            "--subtotal",
            "100",
            "--ignore-warning",
            "already-one-in-preparation",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Invoice.objects.get(type=Invoice.CREDIT).subtotal, -100)

    def test_invoices_create_offer_vat(self):
        """Invoicing an offer takes its VAT setting unless --vat or --no-vat
        is given"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.PostalAddressFactory.create(person=project.contact)
        offer = factories.OfferFactory.create(
            project=project, liable_to_vat=False, status=Offer.OFFERED
        )
        factories.ServiceFactory.create(project=project, offer=offer, cost=100)

        result = self.wb("invoices", "create", "--offer", offer.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(Invoice.objects.latest("pk").liable_to_vat)

    def test_invoices_create_offer_discount(self):
        """Invoicing an offer takes its discount until an invoice of its
        services carries one, a partial invoice without discount doesn't
        use it up"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.PostalAddressFactory.create(person=project.contact)
        offer = factories.OfferFactory.create(
            project=project, discount=100, status=Offer.OFFERED
        )
        first, second = [
            factories.ServiceFactory.create(project=project, offer=offer, cost=1000)
            for _i in range(2)
        ]

        result = self.wb(
            "invoices",
            "create",
            "--offer",
            offer.pk,
            "--service",
            first.pk,
            "--discount",
            "0",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.wb(
            "invoices",
            "create",
            "--offer",
            offer.pk,
            "--ignore-warning",
            "already-one-in-preparation",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        invoice = Invoice.objects.latest("pk")
        self.assertEqual(
            (
                invoice.discount,
                list(invoice.services.values_list("project_service", flat=True)),
            ),
            (100, [second.pk]),
        )

    def test_pdfs(self):
        """Invoices and offers are saved as PDF"""
        invoice = factories.InvoiceFactory.create(
            owned_by=self.user, title="Relaunch", postal_address="A\nStreet\nCity"
        )
        offer = factories.OfferFactory.create(owned_by=self.user, title="Phase 1")
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.directory)

        result = self.wb("invoices", "pdf", invoice.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        [path] = self.directory.glob("*.pdf")
        self.assertIn(f"Saved {path.name}", result.output)
        self.assertTrue(path.read_bytes().startswith(b"%PDF"))

        target = self.directory / "offer.pdf"
        result = self.wb("offers", "pdf", offer.pk, "-o", target, "--signature-line")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(target.read_bytes().startswith(b"%PDF"))

        with patch(
            "workbench.tools.pdf.PDFDocument.process_invoice",
            side_effect=ValueError("Broken"),
        ):
            result = self.wb("invoices", "pdf", invoice.pk, "-o", target)
        self.assertEqual(result.exit_code, 1)
        # The user's language
        self.assertEqual(result.output, "Unable to generate the PDF: Broken\n")

    def test_people(self):
        """People are created from YAML files"""
        person = self.file(
            """\
given_name: Hans
family_name: Muster
salutation: Lieber Hans
new_organization: Beispiel AG
email_addresses:
  - email: hans@example.com
"""
        )
        result = self.wb("people", "create", person, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("hans@example.com", result.output)
        self.assertIn("Dry run", result.output)

        result = self.wb("people", "create", person)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Beispiel AG", result.output)

        result = self.wb("people", "create", person, "--allow-duplicates")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("email_addresses.0.email: ", result.output)

        created = Person.objects.get()
        details = self.file("phone_numbers:\n  - phone_number: 044 123 45 67\n")
        result = self.wb("people", "add-details", created.pk, details)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("+41441234567", result.output)

        # Addresses of other people are a warning
        other = self.file(
            "given_name: Anna\nfamily_name: Beispiel\nsalutation: Liebe Anna\n"
            "email_addresses:\n  - email: hans@example.com\n"
        )
        result = self.wb("people", "create", other)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("email-in-use", result.output)
        result = self.wb(
            "people", "create", other, "--ignore-warning", "email-in-use", "--json"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        anna = json.loads(result.output)["id"]
        details = self.file("email_addresses:\n  - email: hans@example.com\n")
        result = self.wb("people", "add-details", created.pk, details)
        self.assertEqual(result.exit_code, 1)
        self.assertNotIn("email-in-use", result.output)
        factories.OrganizationFactory.create(email="info@example.com")
        details = self.file("email_addresses:\n  - email: info@example.com\n")
        result = self.wb("people", "add-details", anna, details)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("email-in-use", result.output)
        result = self.wb(
            "people", "add-details", anna, details, "--ignore-warning", "email-in-use"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("info@example.com", result.output)

        group = Group.objects.create(title="Mailing")
        created.groups.add(group)
        result = self.wb("people", "search", "--group", "Mailing")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Hans Muster", result.output)
        result = self.wb("people", "search", "--without-groups", "--csv")
        self.assertNotIn("Hans Muster", result.output)
        result = self.wb(
            "people", "search", "--projects-or-deals-since", "2020-01-01", "--csv"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("Hans Muster", result.output)

        result = self.wb("groups", "create", "Christmas", "--dry-run")
        self.assertEqual(
            result.output, "Dry run, nothing changed: Christmas\n", result.output
        )
        result = self.wb("groups", "create", "Christmas")
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.wb("groups")
        self.assertIn("Christmas", result.output)
        self.assertIn("Mailing", result.output)
        result = self.wb(
            "people",
            "update",
            created.pk,
            "--add-group",
            "Christmas",
            "--remove-group",
            "Mailing",
            "--primary-contact",
            self.user.get_short_name(),
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual([g.title for g in created.groups.all()], ["Christmas"])
        result = self.wb("people", "update", created.pk, "--archive")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("(archived)", result.output)

        former = factories.UserFactory.create(_short_name="old", is_active=False)
        orphan = factories.PersonFactory.create(primary_contact=former)
        factories.ProjectFactory.create(contact=orphan, owned_by=self.user)
        result = self.wb("people", "reassign-suggestions", "--from", "old")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(orphan.full_name, result.output)
        result = self.wb("people", "reassign", "--from", "old", "--suggested")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("1 people reassigned", result.output)
        orphan.refresh_from_db()
        self.assertEqual(orphan.primary_contact, self.user)

        duplicate = factories.PersonFactory.create(given_name="Duplicate")
        factories.ProjectFactory.create(contact=duplicate)
        result = self.wb("people", "merge", duplicate.pk, "--into", orphan.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(
            f"{duplicate.pk} has been merged into {orphan.pk}.", result.output
        )
        self.assertEqual(orphan.project_set.count(), 2)

        christmas = Group.objects.get(title="Christmas")
        result = self.wb("groups", "update", christmas.pk, "--pin")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("(pinned)", result.output)
        result = self.wb("groups", "update", christmas.pk, "--unpin", "--archive")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("pinned", result.output)
        self.assertIn("(archived)", result.output)
        result = self.wb("groups", "search", "--include-archived")
        self.assertIn("Christmas", result.output)

    def test_offers(self):
        """Offers are created and replaced from YAML files"""
        factories.service_types()
        project = factories.ProjectFactory.create(owned_by=self.user)
        offer = self.file(
            """\
title: Relaunch
postal_address: "A\\nB\\nC"
services:
  - title: Concept
    service_type: consulting
    hours: 10
  - title: Hosting
    cost: 500
headings:
  - title: Operation phase
    before: 1
"""
        )

        result = self.wb("offers", "create", project.pk, offer, "--dry-run")
        self.assertEqual(result.exit_code, 0)
        self.assertIn("3000.00", result.output)
        self.assertFalse(Offer.objects.exists())

        result = self.wb("offers", "create", project.pk, offer)
        created = Offer.objects.get()
        self.assertIn(created.code, result.output)
        # Between the services
        self.assertRegex(result.output, r"(?s)Concept.*Operation phase.*Hosting")

        concept = created.services.get(title="Concept")
        result = self.wb(
            "offers",
            "headings",
            "create",
            created.code,
            "--title",
            "Concept phase",
            "--before",
            concept.pk,
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertRegex(result.output, r"(?s)Concept phase.*Concept.*Operation phase")
        heading = created.headings.get(title="Concept phase")
        result = self.wb(
            "offers", "headings", "update", heading.pk, "--title", "Ideas", "--to-end"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertRegex(result.output, r"(?s)Hosting.*Ideas")
        result = self.wb("offers", "headings", "delete", heading.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("Ideas", result.output)

        result = self.wb("offers", "search", "--project", project.pk)
        self.assertIn(created.code, result.output)

        result = self.wb("offers", "search", "relaunch", "--status", "in_preparation")
        self.assertIn(created.code, result.output)

        self.file("title: Smaller\nservices:\n  - title: Concept\n    hours: 1\n")
        result = self.wb("offers", "replace", created.pk, offer)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("services.0.hours: ", result.output)

        # Single services
        concept, hosting = created.services.all()
        result = self.wb("offers", "update", created.pk, "--title", "Website")
        self.assertIn("Website", result.output)
        self.assertIn(str(concept.pk), result.output)

        other = factories.UserFactory.create(_short_name="hm")
        result = self.wb("offers", "update", created.pk, "--owned-by", "hm")
        self.assertEqual(result.exit_code, 0, result.output)
        created.refresh_from_db()
        self.assertEqual(created.owned_by, other)

        result = self.wb(
            "services",
            "create",
            "--offer",
            created.pk,
            "--title",
            "Design",
            "--service-type",
            "production",
            "--hours",
            5,
            "--after",
            concept.pk,
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("(new)", result.output)
        self.assertIn("Dry run", result.output)
        self.assertEqual(created.services.count(), 2)

        self.file("title: Design\nservice_type: production\nhours: 5\n")
        result = self.wb(
            "services",
            "create",
            offer,
            "--offer",
            created.pk,
            "--hours",
            6,
            "--after",
            concept.pk,
        )
        self.assertEqual(result.exit_code, 0, result.output)
        design = created.services.get(title="Design")
        self.assertEqual(design.effort_hours, 6)
        self.assertEqual(
            [s.pk for s in created.services.all()], [concept.pk, design.pk, hosting.pk]
        )

        result = self.wb("services", "update", hosting.pk, "--clear-cost")
        self.assertEqual(result.exit_code, 0, result.output)
        hosting.refresh_from_db()
        self.assertIsNone(hosting.cost)
        # Third party costs need a cost, both can be removed together
        type(hosting).objects.filter(pk=hosting.pk).update(
            cost=600, third_party_costs=100
        )
        result = self.wb(
            "services",
            "update",
            hosting.pk,
            "--clear-cost",
            "--clear-third-party-costs",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        hosting.refresh_from_db()
        self.assertEqual((hosting.cost, hosting.third_party_costs), (None, None))
        result = self.wb("services", "update", hosting.pk, "--cost", 600, "--optional")
        self.assertEqual(result.exit_code, 0, result.output)
        hosting.refresh_from_db()
        self.assertEqual((hosting.cost, hosting.is_optional), (600, True))
        result = self.wb("services", "update", hosting.pk, "--no-logging")
        self.assertEqual(result.exit_code, 0, result.output)
        hosting.refresh_from_db()
        self.assertFalse(hosting.allow_logging)

        result = self.wb("services", "reorder", hosting.pk, design.pk, concept.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            [s.pk for s in created.services.all()], [hosting.pk, design.pk, concept.pk]
        )
        result = self.wb("services", "reorder", hosting.pk, design.pk)
        self.assertEqual(result.exit_code, 1)
        result = self.wb("services", "delete", design.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(created.services.count(), 2)

    def test_planning(self):
        """Dates in YAML files are sent as strings"""
        factories.service_types()
        project = factories.ProjectFactory.create(owned_by=self.user)
        plan = self.file(
            f"""\
milestones:
  - key: launch
    title: Launch
    date: {in_days(60).isoformat()}
planned_work:
  - title: Concept
    user: AB
    service_type: consulting
    milestone: launch
    weeks: [{monday().isoformat()}]
    planned_hours: 8
"""
        )
        result = self.wb("planning", "import", project.pk, plan, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Launch", result.output)
        self.assertIn("Dry run", result.output)

    def test_planned_work(self):
        """Planned work is added, changed and deleted one by one"""
        factories.service_types()
        project = factories.ProjectFactory.create(owned_by=self.user)
        result = self.wb(
            "planning",
            "work",
            "add",
            project.pk,
            "--title",
            "Concept",
            "--user",
            "ab",
            "--service-type",
            "consulting",
            "--week",
            monday().isoformat(),
            "--hours",
            8,
        )
        self.assertEqual(result.exit_code, 0, result.output)
        pw = project.planned_work.get()
        self.assertTrue(pw.is_provisional)

        result = self.wb("planning", "work", "update", pw.pk, "--definitive")
        self.assertEqual(result.exit_code, 0, result.output)
        pw.refresh_from_db()
        self.assertFalse(pw.is_provisional)

        # Hours per week instead of the total
        week = monday() + dt.timedelta(days=7)
        result = self.wb(
            "planning", "work", "update", pw.pk, "--hours-per-week", 4, "--week", week
        )
        self.assertEqual(result.exit_code, 0, result.output)
        pw.refresh_from_db()
        self.assertEqual((pw.total_hours, pw.hours_per_week), (None, 4))
        result = self.wb("planning", "work", "update", pw.pk, "--hours", 8)
        self.assertEqual(result.exit_code, 0, result.output)
        pw.refresh_from_db()
        self.assertEqual((pw.total_hours, pw.hours_per_week), (8, None))
        self.assertEqual(self.wb("planning", "work", "update", pw.pk).exit_code, 1)

        declined = factories.OfferFactory.create(project=project, status=Offer.DECLINED)
        update = ["planning", "work", "update", pw.pk, "--offer", declined.code]
        result = self.wb(*update)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("offer-is-declined", result.output)
        result = self.wb(*update, "--ignore-warning", "offer-is-declined")
        self.assertEqual(result.exit_code, 0, result.output)
        pw.refresh_from_db()
        self.assertEqual(pw.offer, declined)

        milestone = factories.MilestoneFactory.create(project=project, date=monday())
        update = ["planning", "work", "update", pw.pk, "--milestone", milestone.pk]
        result = self.wb(*update)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("weeks-after-milestone", result.output)
        result = self.wb(*update, "--ignore-warning", "weeks-after-milestone")
        self.assertEqual(result.exit_code, 0, result.output)
        pw.refresh_from_db()
        self.assertEqual(pw.milestone, milestone)

        result = self.wb("planning", "work", "delete", pw.pk)
        self.assertIn(f"Deleted planned work: {pw.pk}", result.output)
        self.assertFalse(project.planned_work.exists())

    def test_planned_work_batch(self):
        """The future planned work of someone who leaves goes to someone else,
        selected like the export"""
        leaving = factories.UserFactory.create(_short_name="ub")
        next_week = monday() + dt.timedelta(days=7)
        past = factories.PlannedWorkFactory.create(
            user=leaving, weeks=[monday() - dt.timedelta(days=14)]
        )
        future = [
            factories.PlannedWorkFactory.create(
                user=leaving, title="Wireframes", weeks=[next_week]
            ),
            factories.PlannedWorkFactory.create(
                user=leaving, weeks=[next_week + dt.timedelta(days=700)]
            ),
        ]
        batch = ["planning", "work", "batch", "--user", "ub"]
        batch += ["--since", next_week.isoformat(), "--assign-to", "ab"]

        result = self.wb(*batch, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Wireframes", result.output)
        self.assertIn("Dry run", result.output)
        self.assertFalse(PlannedWork.objects.filter(user=self.user).exists())

        result = self.wb(*batch)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(set(PlannedWork.objects.filter(user=self.user)), set(future))
        past.refresh_from_db()
        self.assertEqual(past.user, leaving)

        result = self.wb("planning", "work", "batch", "--work", past.pk, "--delete")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted planned work: {past.pk}", result.output)
        self.assertFalse(PlannedWork.objects.filter(pk=past.pk).exists())

        for args in [
            ["--user", "ub"],  # Nothing to change
            ["--assign-to", "ab"],  # Nothing selected
            ["--work", 1, "--user", "ub", "--assign-to", "ab"],
            ["--user", "ub", "--delete", "--definitive"],
        ]:
            with self.subTest(args=args):
                result = self.wb("planning", "work", "batch", *args)
                self.assertEqual(result.exit_code, 1, result.output)

    def test_planning_context(self):
        """Everything needed to plan a project"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        result = self.wb("planning", "context", project.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)["project"]["code"], project.code)

    def test_planning_milestones(self):
        """Milestones are added, changed and deleted one by one"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        create = ["planning", "milestones", "create", project.pk, "Launch"]
        create += ["--date", in_days(30).isoformat(), "--hours", 40]
        result = self.wb(*create, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        self.assertFalse(project.milestones.exists())

        result = self.wb(*create, "--color", "#37b24d")
        self.assertEqual(result.exit_code, 0, result.output)
        milestone = project.milestones.get()
        self.assertEqual(
            (milestone.color, milestone.estimated_total_hours), ("#37b24d", 40)
        )

        factories.PlannedWorkFactory.create(
            project=project, milestone=milestone, weeks=[monday(in_days(21))]
        )
        update = ["planning", "milestones", "update", milestone.pk, "--clear-color"]
        update += ["--date", in_days(14).isoformat()]
        result = self.wb(*update)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("work-after-milestone", result.output)
        result = self.wb(*update, "--ignore-warning", "work-after-milestone")
        self.assertEqual(result.exit_code, 0, result.output)
        milestone.refresh_from_db()
        self.assertEqual((milestone.color, milestone.date), ("", in_days(14)))
        result = self.wb("planning", "milestones", "update", milestone.pk)
        self.assertEqual(result.exit_code, 1, result.output)

        result = self.wb("planning", "milestones", "delete", milestone.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted milestones: {milestone.pk}", result.output)
        self.assertFalse(project.milestones.exists())

    def test_planned_work_batch_overlapping(self):
        """Work overlapping the start of the period changes as a whole, the
        command says so"""
        leaving = factories.UserFactory.create(_short_name="ub")
        next_week = monday() + dt.timedelta(days=7)
        work = factories.PlannedWorkFactory.create(
            user=leaving, weeks=[monday(), next_week]
        )
        result = self.wb(
            "planning",
            "work",
            "batch",
            "--user",
            "ub",
            "--since",
            next_week.isoformat(),
            "--assign-to",
            self.user._short_name,
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("1 of them also have weeks before", result.output)
        work.refresh_from_db()
        self.assertEqual((work.user, work.weeks), (self.user, [monday(), next_week]))

    def test_planning_external_work(self):
        """External work is added, changed and deleted one by one"""
        factories.service_types()
        project = factories.ProjectFactory.create(owned_by=self.user)
        result = self.wb(
            "planning",
            "external-work",
            "create",
            project.pk,
            "Photos",
            "--service-type",
            "consulting",
            "--week",
            in_days(7).isoformat(),
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(project.customer.name, result.output)
        ew = project.external_work.get()
        self.assertEqual(ew.weeks, [monday(in_days(7))])

        result = self.wb(
            "planning",
            "external-work",
            "update",
            ew.pk,
            "--title",
            "Pictures",
            "--clear-service-type",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        ew.refresh_from_db()
        self.assertEqual((ew.title, ew.service_type), ("Pictures", None))

        result = self.wb("planning", "external-work", "delete", ew.pk, "--dry-run")
        self.assertIn(f"Deleted external work: {ew.pk}", result.output)
        self.assertTrue(project.external_work.exists())
        result = self.wb("planning", "external-work", "delete", ew.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(project.external_work.exists())

    def test_logbook(self):
        """Services, logged hours and costs, absences and project statistics"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_by=self.user,
            hours=3,
            description="Wireframes",
        )
        result = self.wb("services", "search", "--project", project.pk)
        self.assertIn("3.0", result.output)
        service = project.services.get()
        result = self.wb(
            "services",
            "update",
            service.pk,
            "--external-reference",
            "https://example.com/issues/1",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        service.refresh_from_db()
        self.assertEqual(service.external_reference, "https://example.com/issues/1")
        offer = factories.OfferFactory.create(project=project)
        result = self.wb("services", "update", service.pk, "--offer", offer.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(offer.code, result.output)
        result = self.wb("services", "update", service.pk, "--clear-offer")
        self.assertEqual(result.exit_code, 0, result.output)
        service.refresh_from_db()
        self.assertIsNone(service.offer)
        result = self.wb("services", "update", service.pk, "--description", "Text")
        self.assertEqual(result.exit_code, 0, result.output)
        service.refresh_from_db()
        self.assertEqual(service.description, "Text")
        result = self.wb("services", "update", service.pk, "--title", "#12 Issue")
        self.assertEqual(result.exit_code, 0, result.output)
        service.refresh_from_db()
        self.assertEqual(service.title, "#12 Issue")
        result = self.wb("services", "update", service.pk)
        self.assertEqual(result.exit_code, 1)
        result = self.wb("services", "update", service.pk, "--title", "Allgemein")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning unspecific-service", result.output)
        result = self.wb(
            "services",
            "update",
            service.pk,
            "--title",
            "Allgemein",
            "--ignore-warning",
            "unspecific-service",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        target = factories.ServiceFactory.create(project=project)
        # Projects closed too long ago warn
        project.closed_on = dt.date.today() - dt.timedelta(days=60)
        project.save()
        reassign = ["services", "reassign-logbook", service.pk, "--to", target.pk]
        result = self.wb(*reassign)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning logbook-locked", result.output)
        project.closed_on = None
        project.save()
        result = self.wb(*reassign)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("1 logged hours", result.output)
        self.assertEqual(target.loggedhours.count(), 1)
        merge = ["services", "merge", service.pk, "--into", target.pk]
        result = self.wb(*merge, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing changed", result.output)
        self.assertTrue(Service.objects.filter(pk=service.pk).exists())
        result = self.wb(*merge)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"{service.pk} has been merged into", result.output)
        self.assertFalse(Service.objects.filter(pk=service.pk).exists())
        result = self.wb(
            "hours", "search", "--project", project.pk, "--rendered-by", "ab"
        )
        self.assertIn("Wireframes", result.output)
        self.assertIn("3.0", result.output)
        result = self.wb("hours", "search", "--period", "this-month")
        self.assertIn("Wireframes", result.output)
        result = self.wb("hours", "search", "--csv")
        self.assertTrue(result.output.startswith("id,url,rendered_on,"), result.output)
        self.assertIn("project.code", result.output.splitlines()[0])
        self.assertIn("project.customer.name", result.output.splitlines()[0])
        self.assertIn(project.customer.name, result.output)
        self.assertIn("Wireframes", result.output)
        result = self.wb("hours", "search", "--period", "last-year")
        self.assertNotIn("Wireframes", result.output)
        result = self.wb("hours", "search", "--hours-for-invoicing")
        self.assertNotIn("Wireframes", result.output)
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            hours=1,
            hours_for_invoicing=2,
            description="Sketches",
        )
        result = self.wb("hours", "search", "--hours-for-invoicing")
        self.assertIn("Sketches", result.output)
        self.assertIn("1.0 → 2.0", result.output)
        self.assertNotIn("Wireframes", result.output)

        factories.LoggedCostFactory.create(
            service=factories.ServiceFactory.create(project=project),
            cost=120,
            description="Fonts",
        )
        result = self.wb("costs", "search", "--project", project.pk)
        self.assertIn("Fonts", result.output)
        self.assertIn("120.00", result.output)

        result = self.wb("projects", "stats", project.pk, "--csv")
        self.assertEqual(result.exit_code, 0)
        self.assertTrue(result.output.startswith("project_id,project,"))

    def test_project_stats_filters(self):
        order = factories.ProjectFactory.create(title="Website", owned_by=self.user)
        factories.ProjectFactory.create(title="Hosting", type=Project.MAINTENANCE)
        factories.ProjectFactory.create(
            title="Campaign", closed_on=dt.date(2026, 1, 31)
        )
        result = self.wb("projects", "stats", "--type", "order", "--type", "internal")
        self.assertIn("Website", result.output)
        self.assertIn("Campaign", result.output)
        self.assertNotIn("Hosting", result.output)
        result = self.wb("projects", "stats", "--closed-until", "2026-01-31")
        self.assertIn("Campaign", result.output)
        self.assertNotIn("Website", result.output)
        result = self.wb(
            "projects",
            "stats",
            "--opened-since",
            "2020-01-01",
            "--customer",
            order.customer_id,
            "--owned-by",
            self.user.get_short_name(),
        )
        self.assertIn("Website", result.output)
        self.assertNotIn("Campaign", result.output)

        result = self.wb("projects", "stats", "--type", "order", "--summary")
        self.assertIn("Website", result.output)
        self.assertIn("2026-01-31", result.output)
        result = self.wb("projects", "stats", "--type", "order", "--summary", "--csv")
        header, *rows = result.output.strip().splitlines()
        self.assertIn("project.customer.name", header)
        self.assertIn("amounts.time_cost", header)
        self.assertEqual(len(rows), 2)

    def test_invoiced_work(self):
        """Hours and services know what has been invoiced, invoices their
        services"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        offer = factories.OfferFactory.create(
            project=project, offered_on=dt.date(2026, 9, 1)
        )
        service = factories.ServiceFactory.create(
            project=project,
            offer=offer,
            title="Design",
            effort_type="Design",
            effort_rate=200,
            external_reference="https://example.com/issues/1",
        )
        factories.LoggedHoursFactory.create(
            service=service, hours=3, description="Wireframes"
        )
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([service])
        factories.LoggedHoursFactory.create(
            service=service, hours=2, description="Sketches"
        )

        result = self.wb("hours", "search", "--invoiced")
        self.assertIn("Wireframes", result.output)
        self.assertNotIn("Sketches", result.output)
        result = self.wb("hours", "search", "--not-invoiced", "--json")
        self.assertIn("Sketches", result.output)
        self.assertNotIn("Wireframes", result.output)
        self.assertIn('"invoice": null', result.output)

        result = self.wb(
            "services",
            "search",
            "--external-reference",
            "https://example.com/issues/1",
            "--json",
        )
        self.assertIn('"invoiced_hours": "3.0"', result.output)
        self.assertIn('"not_invoiced_hours": "2.0"', result.output)
        result = self.wb(
            "services", "search", "--external-reference", "https://example.com/"
        )
        self.assertNotIn("Design", result.output)

        result = self.wb("invoices", "show", invoice.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Design", result.output)
        self.assertIn(offer.code, result.output)
        self.assertIn("600.00", result.output)

        result = self.wb("offers", "show", offer.pk)
        self.assertIn("2026-09-01", result.output)

        # External references, also of offers which have been sent
        offer.status = Offer.OFFERED
        offer.valid_until = dt.date(2026, 9, 30)
        offer.save()
        result = self.wb(
            "offers",
            "update",
            offer.pk,
            "--external-reference",
            "https://example.com/issues/1",
            "--external-reference",
            "https://example.com/pull/2",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        offer.refresh_from_db()
        self.assertEqual(
            offer.external_reference,
            "https://example.com/issues/1\nhttps://example.com/pull/2",
        )
        result = self.wb(
            "offers", "search", "--external-reference", "https://example.com/pull/2"
        )
        self.assertIn(offer.code, result.output)
        self.wb("offers", "update", offer.pk, "--external-reference", "")
        offer.refresh_from_db()
        self.assertEqual(offer.external_reference, "")

    def test_offer_status(self):
        """Offers are sent, accepted, put back into preparation to revise
        them and declined with `wb offers update`"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.PostalAddressFactory.create(person=project.contact)
        offer = factories.OfferFactory.create(
            project=project,
            title="Relaunch",
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        service = factories.ServiceFactory.create(project=project, offer=offer)
        today = dt.date.today().isoformat()

        result = self.wb(
            "offers",
            "update",
            offer.pk,
            "--status",
            "offered",
            "--offered-on",
            today,
            "--valid-until",
            today,
            "--not-liable-to-vat",
            "--hide-service-details",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.IN_PREPARATION)

        result = self.wb(
            "offers",
            "update",
            offer.pk,
            "--status",
            "accepted",
            "--offered-on",
            today,
            "--valid-until",
            today,
            "--closed-on",
            today,
            "--not-liable-to-vat",
            "--hide-service-details",
            "--tax-rate",
            "7.7",
            "--budget-retainer",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.ACCEPTED)
        self.assertFalse(offer.liable_to_vat)
        self.assertFalse(offer.show_service_details)
        self.assertTrue(offer.is_budget_retainer)
        self.assertEqual(str(offer.tax_rate), "7.70")

        # Back into preparation to revise it
        result = self.wb("offers", "update", offer.pk, "--status", "in_preparation")
        self.assertEqual(result.exit_code, 1)
        self.assertIn(
            "--ignore-warning status-change-but-already-closed", result.output
        )
        result = self.wb(
            "offers",
            "update",
            offer.pk,
            "--status",
            "in_preparation",
            "--ignore-warning",
            "status-change-but-already-closed",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.IN_PREPARATION)
        self.assertEqual(list(offer.services.all()), [service])

        # Declining asks about planned work after this week
        factories.PlannedWorkFactory.create(
            project=project, offer=offer, weeks=[monday() + dt.timedelta(days=7)]
        )
        decline = [
            "offers",
            "update",
            offer.pk,
            "--status",
            "declined",
            "--ignore-warning",
            "yes-please-decline",
        ]
        result = self.wb(*decline)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("delete_planned_work", result.output)
        result = self.wb(*decline, "--keep-planned-work", "--work-completed-on", today)
        self.assertEqual(result.exit_code, 0, result.output)
        offer.refresh_from_db()
        self.assertEqual(offer.status, Offer.DECLINED)
        self.assertEqual(offer.planned_work.count(), 1)

    def test_offers_copy(self):
        """Offers are copied like in the web interface"""
        offer = factories.OfferFactory.create(title="Relaunch")
        factories.ServiceFactory.create(project=offer.project, offer=offer)
        other = factories.ProjectFactory.create()

        result = self.wb("offers", "copy", offer.code, "--project", offer.project.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning same-project", result.output)
        result = self.wb("offers", "copy", offer.pk, "--project", other.code)
        self.assertEqual(result.exit_code, 0, result.output)
        copy = other.offers.get()
        self.assertIn(f"{copy.code} Relaunch", result.output)
        self.assertEqual(copy.owned_by, self.user)
        self.assertEqual(copy.services.count(), 1)

    def test_text_is_printed_as_it_is(self):
        """Text isn't interpreted as emojis or markup"""
        offer = factories.OfferFactory.create(title="Ratio 1:100:2 [bold] :smile:")
        result = self.wb("offers", "show", offer.pk)
        self.assertIn(offer.title, result.output)

    def test_id_zero_and_dates_far_ahead(self):
        """Options with nonsense values are sent or refused, not dropped"""
        service = factories.ServiceFactory.create()
        result = self.wb("services", "update", service.pk, "--offer", 0, "--title", "x")
        self.assertEqual(result.exit_code, 1)
        service.refresh_from_db()
        self.assertNotEqual(service.title, "x")
        result = self.wb(
            *["planning", "work", "batch", "--project", service.project_id],
            *["--since", "9995-01-04", "--move-by-weeks", 1],
        )
        self.assertNotIn("Traceback", result.output)
        self.assertNotIsInstance(result.exception, OverflowError)

    def test_offers_renumber(self):
        project = factories.ProjectFactory.create()
        offer = factories.OfferFactory.create(project=project, title="Relaunch")
        second = factories.OfferFactory.create(project=project, title="Phase 2")
        result = self.wb("offers", "renumber", project.pk, f"{second.code}=1")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Codes must be unique.", result.output)
        for codes in [["nonsense"], ["42=\u00b2"], ["42=1", "42=3"]]:
            result = self.wb("offers", "renumber", project.pk, *codes)
            self.assertEqual(result.exit_code, 2)
        # By code and by ID
        result = self.wb(
            "offers", "renumber", project.pk, f"{second.code}=5", f"{second.pk}=6"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("The offer is listed twice.", result.output)
        result = self.wb(
            "offers", "renumber", project.pk, f"{second.code}=1", f"{offer.pk}=2"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertLess(result.output.index("Phase 2"), result.output.index("Relaunch"))
        offer.refresh_from_db()
        self.assertEqual(offer._code, 2)

    def test_offers_delete(self):
        """Offers are deleted like in the web interface"""
        offer = factories.OfferFactory.create()
        project = offer.project
        service = factories.ServiceFactory.create(project=project, offer=offer)
        factories.PlannedWorkFactory.create(
            project=project, offer=offer, weeks=[monday()]
        )
        result = self.wb("offers", "delete", offer.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("delete_planned_work: This field is required.", result.output)
        result = self.wb(
            "offers",
            "delete",
            offer.code,
            "--delete-planned-work",
            "--delete-services",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        self.assertTrue(Offer.objects.filter(pk=offer.pk).exists())
        result = self.wb(
            "offers", "delete", offer.pk, "--delete-planned-work", "--delete-services"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted {offer.code}.", result.output)
        self.assertFalse(Offer.objects.filter(pk=offer.pk).exists())
        self.assertFalse(Service.objects.filter(pk=service.pk).exists())

    def test_milestones(self):
        """Milestones are linked with offers through their external references"""
        project = factories.ProjectFactory.create(title="Relaunch", owned_by=self.user)
        factories.PostalAddressFactory.create(person=project.contact)
        offer = factories.OfferFactory.create(
            project=project, title="Relaunch | Phase 1"
        )
        base = "https://github.com/acme/web/milestone"
        github = {
            1: {"number": 1, "title": "Phase 1", "description": "", "state": "open"},
            2: {
                "number": 2,
                "title": "Extras",
                "description": "Ideas",
                "state": "open",
            },
        }
        calls = []

        def gh(path, *, method="GET", fields=None, paginate=False):
            calls.append((method, path, fields))
            for m in github.values():
                m |= {"html_url": f"{base}/{m['number']}", "open_issues": 0}
                m |= {"closed_issues": 0}
            if path.startswith("repos/acme/web/milestones?"):
                return list(github.values())
            number = int(path.rsplit("/", 1)[-1]) if path[-1].isdigit() else None
            if method == "POST":
                number = 3
                github[3] = {"number": 3, "state": "open", **fields}
                return gh("repos/acme/web/milestones/3")
            if method == "PATCH":
                github[number] |= fields
            return github[number]

        patcher = patch.object(wb.milestones, "gh", gh)
        patcher.start()
        self.addCleanup(patcher.stop)

        result = self.wb("milestones", "list", "acme/web", "--unlinked")
        self.assertIn("Phase 1", result.output)
        self.assertIn("Extras", result.output)

        # Link an existing milestone
        result = self.wb("milestones", "link", offer.pk, f"{base}/1", "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        offer.refresh_from_db()
        self.assertEqual(offer.external_reference, "")
        result = self.wb("milestones", "link", offer.pk, f"{base}/1", "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        data = json.loads(result.stdout)
        self.assertEqual(data["milestone"]["html_url"], f"{base}/1")
        self.assertEqual([o["id"] for o in data["offers"]], [offer.pk])
        offer.refresh_from_db()
        self.assertEqual(offer.external_reference, f"{base}/1")
        self.assertIn(offer.code, github[1]["description"])
        result = self.wb("milestones", "list", "acme/web", "--unlinked")
        self.assertNotIn("Phase 1", result.output)

        # A service group for a milestone without offer
        other = factories.OfferFactory.create(project=project)
        result = self.wb("milestones", "link", other.pk, f"{base}/1")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("already linked", result.output)
        result = self.wb("milestones", "offer", project.pk, f"{base}/2")
        self.assertEqual(result.exit_code, 0, result.output)
        group = Offer.objects.get(external_reference=f"{base}/2")
        self.assertEqual(group.status, Offer.SERVICE_GROUP)
        self.assertEqual(group.title, "Relaunch | Extras")
        self.assertEqual(group.description, "Ideas")
        self.assertIn(group.code, github[2]["description"])

        # A new milestone for an offer
        result = self.wb(
            "milestones", "create", other.pk, "acme/web", "--title", "Extras"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("already has the milestone", result.output)
        result = self.wb(
            "milestones", "create", other.pk, "acme/web", "--title", "Phase 2"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        other.refresh_from_db()
        self.assertEqual(other.external_reference, f"{base}/3")
        self.assertIn(other.code, github[3]["description"])
        self.assertEqual(
            [call[0] for call in calls if call[0] != "GET"], ["PATCH", "PATCH", "POST"]
        )

    def test_absences(self):
        factories.AbsenceFactory.create(
            user=self.user, starts_on=in_days(7), description="Holidays"
        )
        factories.AbsenceFactory.create(starts_on=in_days(-7), description="Past")
        result = self.wb(
            "absences",
            "create",
            "--starts-on",
            weekday(in_days(14)),
            "--days",
            1,
            "--reason",
            "vacation",
            "--description",
            "Skiing",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Skiing", result.output)
        self.assertIn("Dry run", result.output)

        result = self.wb("absences", "search")
        self.assertIn("Holidays", result.output)
        self.assertNotIn("Past", result.output)
        # The ID is needed for changing and deleting them
        self.assertIn(
            str(Absence.objects.get(description="Holidays").pk), result.output
        )

    def test_absences_update_delete(self):
        starts_on = weekday(in_days(7))
        absence = factories.AbsenceFactory.create(
            user=self.user, starts_on=starts_on, ends_on=starts_on, days=1
        )
        result = self.wb("absences", "update", absence.pk, "--days", "0.5", "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("0.50", result.output)
        self.assertIn("Dry run", result.output)
        absence.refresh_from_db()
        self.assertEqual(absence.days, 1)

        result = self.wb(
            "absences",
            "update",
            absence.pk,
            "--single-day",
            "--days",
            1,
            "--description",
            "Dentist",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        absence.refresh_from_db()
        self.assertEqual(
            (absence.ends_on, absence.days, absence.description), (None, 1, "Dentist")
        )

        result = self.wb("absences", "update", absence.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Nothing to change", result.output)

        result = self.wb("absences", "delete", absence.pk, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        self.assertTrue(Absence.objects.filter(pk=absence.pk).exists())
        result = self.wb("absences", "delete", absence.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Deleted", result.output)
        self.assertFalse(Absence.objects.filter(pk=absence.pk).exists())

    def test_ignore_warnings(self):
        """Absences, closing deals and new people ignore warnings by code"""
        absence = [
            "absences",
            "create",
            "--starts-on",
            weekday(in_days(400)),
            "--days",
            1,
            "--reason",
            "vacation",
        ]
        result = self.wb(*absence)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning impressive-planning-skills", result.output)
        result = self.wb(*absence, "--ignore-warning", "impressive-planning-skills")
        self.assertEqual(result.exit_code, 0, result.output)

        deal = factories.DealFactory.create(owned_by=self.user)
        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        close = [
            "deals",
            "close",
            deal.pk,
            "accepted",
            "--closing-type",
            "won",
            "--closed-on",
            in_days(100),
        ]
        result = self.wb(*close)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning closed-in-future", result.output)
        result = self.wb(*close, "--ignore-warning", "closed-in-future")
        self.assertEqual(result.exit_code, 0, result.output)
        deal.refresh_from_db()
        self.assertEqual(deal.status, Deal.ACCEPTED)

        person = self.file("given_name: Hans\nfamily_name: Muster\nsalutation: Hi\n")
        result = self.wb("people", "create", person)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning short-salutation", result.output)
        result = self.wb(
            "people", "create", person, "--ignore-warning", "short-salutation"
        )
        self.assertEqual(result.exit_code, 0, result.output)

        # Their deals, projects and invoices would need a new contact
        duplicate = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        factories.DealFactory.create(customer=duplicate.organization, contact=duplicate)
        keep = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        merge = ["people", "merge", duplicate.pk, "--into", keep.pk]
        result = self.wb(*merge)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning other-organization", result.output)
        result = self.wb(*merge, "--ignore-warning", "other-organization")
        self.assertEqual(result.exit_code, 0, result.output)

        # Deleting someone else's hours or absence is reported
        hours = factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(
                project=factories.ProjectFactory.create(owned_by=self.user)
            )
        )
        result = self.wb("hours", "delete", hours.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning hours-of-others", result.output)
        result = self.wb(
            "hours", "delete", hours.pk, "--ignore-warning", "hours-of-others"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        absence = factories.AbsenceFactory.create(starts_on=weekday(), days=1)
        result = self.wb("absences", "delete", absence.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning absence-of-others", result.output)
        result = self.wb(
            "absences", "delete", absence.pk, "--ignore-warning", "absence-of-others"
        )
        self.assertEqual(result.exit_code, 0, result.output)

    def test_people_context(self):
        """The schema of people to create"""
        result = self.wb("people", "context")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(
            "salutation", json.loads(result.output)["import_schema"]["properties"]
        )

    def test_people_duplicates(self):
        """Possible duplicates are listed in groups"""
        keep = factories.PersonFactory.create(given_name="Anna", family_name="Muster")
        keep.emailaddresses.create(email="anna@example.com")
        duplicate = factories.PersonFactory.create(
            given_name="Anna", family_name="Muster"
        )
        factories.PersonFactory.create(given_name="Bea", family_name="Muster")

        result = self.wb("people", "duplicates")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("anna@example.com", result.output)
        self.assertNotIn("Bea", result.output)

        result = self.wb("people", "duplicates", "--json")
        data = json.loads(result.output)
        self.assertEqual(data["count"], 1)
        self.assertEqual(
            [person["id"] for person in data["items"][0]["people"]],
            [keep.pk, duplicate.pk],
        )

    def test_organizations_duplicates(self):
        """Possible duplicate organizations are listed in groups"""
        keep = factories.OrganizationFactory.create(name="Beispiel AG")
        factories.PersonFactory.create(
            organization=keep, given_name="Anna", family_name="Muster"
        )
        duplicate = factories.OrganizationFactory.create(
            name=" beispiel ag", is_archived=True
        )
        factories.OrganizationFactory.create(name="Andere AG")

        result = self.wb("organizations", "duplicates")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Anna Muster", result.output)
        self.assertNotIn("Andere", result.output)

        result = self.wb("organizations", "duplicates", "--json")
        data = json.loads(result.output)
        self.assertEqual(data["count"], 1)
        self.assertEqual(
            [org["id"] for org in data["items"][0]["organizations"]],
            [keep.pk, duplicate.pk],
        )

    def test_organizations(self):
        """Organizations are searched, changed and merged"""
        former = factories.UserFactory.create(_short_name="old", is_active=False)
        keep = factories.OrganizationFactory.create(
            name="Beispiel AG", primary_contact=former
        )
        factories.PersonFactory.create(organization=keep)
        duplicate = factories.OrganizationFactory.create(name="Beispiel")
        person = factories.PersonFactory.create(organization=duplicate)

        result = self.wb("organizations", "search", "--primary-contact", "old")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Beispiel AG", result.output)
        result = self.wb("organizations", "search", "--primary-contact", "nobody")
        self.assertEqual(result.exit_code, 1)

        result = self.wb(
            "organizations", "merge", duplicate.pk, "--into", keep.pk, "--dry-run"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("would be merged", result.output)
        self.assertTrue(Organization.objects.filter(pk=duplicate.pk).exists())
        result = self.wb("organizations", "merge", duplicate.pk, "--into", duplicate.pk)
        self.assertEqual(result.exit_code, 1)
        result = self.wb("organizations", "merge", duplicate.pk, "--into", keep.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(Organization.objects.filter(pk=duplicate.pk).exists())
        person.refresh_from_db()
        self.assertEqual(person.organization, keep)
        keep.refresh_from_db()
        # The active primary contact of the duplicate replaced the inactive one
        self.assertEqual(keep.primary_contact, duplicate.primary_contact)

        result = self.wb("organizations", "update", keep.pk, "--primary-contact", "old")
        self.assertEqual(result.exit_code, 1)
        # Archiving asks whether to archive the active people too
        result = self.wb("organizations", "update", keep.pk, "--archive")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("archive-people", result.output)
        result = self.wb(
            "organizations",
            "update",
            keep.pk,
            "--archive",
            "--ignore-warning",
            "archive-people",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(keep.people.active().exists())
        keep.refresh_from_db()
        self.assertTrue(keep.is_archived)
        self.assertEqual(
            self.wb("organizations", "update", keep.pk, "--unarchive").exit_code, 0
        )
        result = self.wb("organizations", "search", "--without-active-people")
        self.assertIn("Beispiel AG", result.output)
        result = self.wb("organizations", "update", keep.pk, "--email", "nope")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("email", result.output)
        copy = keep.people.first()
        copy.emailaddresses.create(type="Work", email="info@example.com")
        result = self.wb(
            "organizations", "update", keep.pk, "--email", "info@example.com"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("info@example.com", result.output)
        # The people's copies are removed
        self.assertIn(f"(#{copy.pk}): info@example.com", result.output)
        result = self.wb("organizations", "update", keep.pk, "--phone-number", "12")
        self.assertEqual(result.exit_code, 1)
        result = self.wb(
            "organizations", "update", keep.pk, "--phone-number", "044 123 45 67"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("+41441234567", result.output)
        keep.refresh_from_db()
        self.assertEqual(keep.phone_number, "+41441234567")
        # The central number isn't added to people
        person = factories.PersonFactory.create(organization=keep)
        result = self.wb(
            "people",
            "add-details",
            person.pk,
            self.file("phone_numbers:\n  - phone_number: 044 123 45 67\n"),
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("The central phone number of", result.output)
        keep.people.update(is_archived=True)
        result = self.wb("organizations", "update", keep.pk, "--archive")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("(archived)", result.output)
        result = self.wb("organizations", "search", "--without-active-people")
        self.assertNotIn("Beispiel AG", result.output)

    def test_shared_emails(self):
        """Generic addresses of several people move to the organization"""
        organization = factories.OrganizationFactory.create()
        anna, bea = (
            factories.PersonFactory.create(organization=organization, given_name=name)
            for name in ["Anna", "Bea"]
        )
        anna.emailaddresses.create(email="info@example.com")
        bea.emailaddresses.create(email="Info@Example.com ")
        bea.emailaddresses.create(email="bea@example.com")
        # Other organizations and archived people don't count
        factories.PersonFactory.create().emailaddresses.create(email="info@example.com")
        factories.PersonFactory.create(
            organization=organization, is_archived=True
        ).emailaddresses.create(email="bea@example.com")

        result = self.wb("people", "shared-emails", "--json")
        data = json.loads(result.output)
        self.assertEqual(
            [(row["email"], [p["id"] for p in row["people"]]) for row in data["items"]],
            [("info@example.com", [anna.pk, bea.pk])],
        )
        self.assertIn("Anna", self.wb("people", "shared-emails").output)

        # Set on the organization, it's removed from its people
        result = self.wb(
            "organizations", "update", organization.pk, "--email", "info@example.com"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(list(anna.emailaddresses.all()), [])
        self.assertEqual(
            [e.email for e in bea.emailaddresses.all()], ["bea@example.com"]
        )
        self.assertEqual(
            json.loads(self.wb("people", "shared-emails", "--json").output)["count"], 0
        )
        result = self.wb("people", "update", bea.pk, "--remove-email", "x@example.com")
        self.assertEqual(result.exit_code, 1)

        # The central address isn't added to people again
        result = self.wb(
            "people",
            "add-details",
            anna.pk,
            self.file("email_addresses:\n  - email: info@example.com\n"),
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("The central address of", result.output)

    def test_shared_phone_numbers(self):
        """Phone numbers of several people of the same organization belong to
        it, like generic email addresses"""
        organization = factories.OrganizationFactory.create(name="Beispiel AG")
        anna, bea = (
            factories.PersonFactory.create(organization=organization, given_name=name)
            for name in ["Anna", "Bea"]
        )
        anna.phonenumbers.create(phone_number="+41441234567")
        bea.phonenumbers.create(phone_number="+41441234567")
        bea.phonenumbers.create(phone_number="+41791234567")
        factories.PersonFactory.create().phonenumbers.create(
            phone_number="+41441234567"
        )
        # Empty values aren't the organization's (empty) central number
        factories.PersonFactory.create(organization=organization).phonenumbers.create(
            phone_number=""
        )
        factories.PersonFactory.create(organization=organization).emailaddresses.create(
            email=""
        )
        self.assertEqual(
            json.loads(self.wb("people", "shared-emails", "--json").output)["count"], 0
        )

        result = self.wb("people", "shared-phones", "--json")
        self.assertEqual(
            [
                (row["phone_number"], [p["id"] for p in row["people"]])
                for row in json.loads(result.output)["items"]
            ],
            [("+41441234567", [anna.pk, bea.pk])],
        )
        self.assertIn("Beispiel AG", self.wb("people", "shared-phones").output)

        # Set on the organization, it's removed from its people
        result = self.wb(
            "organizations", "update", organization.pk, "--phone-number", "+41441234567"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(list(anna.phonenumbers.all()), [])
        self.assertEqual(
            [p.phone_number for p in bea.phonenumbers.all()], ["+41791234567"]
        )
        result = self.wb("people", "update", bea.pk, "--remove-phone", "+41790000000")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("no phone number", result.output)
        # Numbers are found however they're written
        bea.phonenumbers.create(phone_number="+41318501026")
        result = self.wb("people", "update", bea.pk, "--remove-phone", "031 850 10 26")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            [p.phone_number for p in bea.phonenumbers.all()], ["+41791234567"]
        )

    def test_person_and_organization_fields(self):
        """Names, salutations, notes, billing addresses and groups are changed"""
        organization = factories.OrganizationFactory.create(name="Beispiel")
        person = factories.PersonFactory.create(
            organization=organization, salutation="Lieber Hans"
        )
        Group.objects.create(title="Agenturen", applies_to_organizations=True)

        result = self.wb(
            "people",
            "update",
            person.pk,
            "--given-name",
            "Johann",
            "--address",
            "Herr",
            "--salutation",
            "Sehr geehrter Herr Muster",
            "--no-first-name-terms",
            "--notes",
            "Prefers phone calls",
            "--job-title",
            "Head of Communications",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Sehr geehrter Herr Muster", result.output)
        self.assertIn("Head of Communications", result.output)
        person.refresh_from_db()
        self.assertEqual(person.given_name, "Johann")
        self.assertEqual(person.address, "Herr")
        self.assertFalse(person.address_on_first_name_terms)
        self.assertEqual(person.notes, "Prefers phone calls")
        self.assertEqual(person.job_title, "Head of Communications")

        result = self.wb("people", "update", person.pk, "--salutation", "Hallo")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("short-salutation", result.output)

        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        phone = person.phonenumbers.create(type="Work", phone_number="+41791234567")
        result = self.wb("people", "show", person.pk)
        self.assertIn(f"ID {email.pk}", result.output)
        result = self.wb(
            "people",
            "update",
            person.pk,
            "--email-type",
            email.pk,
            "Home",
            "--phone-type",
            phone.pk,
            "Mobile",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        email.refresh_from_db()
        phone.refresh_from_db()
        self.assertEqual((email.type, phone.type), ("Home", "Mobile"))

        address = person.postaladdresses.create(
            type="Work", street="Altweg", postal_code="8000", city="Zürich"
        )
        result = self.wb(
            "people",
            "change-address",
            person.pk,
            "--address",
            address.pk,
            "--street",
            "Neuweg",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Neuweg", result.output)
        address.refresh_from_db()
        self.assertEqual(address.street, "Altweg")
        result = self.wb("people", "change-address", person.pk, "--address", address.pk)
        self.assertEqual(result.exit_code, 1)
        result = self.wb(
            "people",
            "change-address",
            person.pk,
            "--address",
            address.pk,
            "--street",
            "Neuweg",
            "--city",
            "Bern",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        address.refresh_from_db()
        self.assertEqual((address.street, address.city), ("Neuweg", "Bern"))

        # A post office box doesn't need a street
        change = ("people", "change-address", person.pk, "--address", address.pk)
        result = self.wb(*change, "--street", "", "--post-office-box", "Postfach 12")
        self.assertEqual(result.exit_code, 0, result.output)
        address.refresh_from_db()
        self.assertEqual((address.street, address.post_office_box), ("", "Postfach 12"))

        result = self.wb(
            "organizations",
            "update",
            organization.pk,
            "--name",
            "Beispiel AG",
            "--default-billing-address",
            "Beispiel AG\nKreditoren",
            "--add-group",
            "Agenturen",
            "--notes",
            "",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Kreditoren", result.output)
        organization.refresh_from_db()
        self.assertEqual(organization.name, "Beispiel AG")
        self.assertEqual(
            organization.default_billing_address, "Beispiel AG\nKreditoren"
        )
        self.assertEqual(
            [group.title for group in organization.groups.all()], ["Agenturen"]
        )

    def test_people_detail_positions(self):
        """Details are moved with their position, the first one is the
        primary one"""
        person = factories.PersonFactory.create()
        work = person.phonenumbers.create(type="Work", phone_number="+41445551201")
        mobile = person.phonenumbers.create(type="Mobile", phone_number="+41795551202")
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        private = person.emailaddresses.create(type="Home", email="hans@example.org")

        result = self.wb("people", "show", person.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Phone (Work, ID {work.pk}, primary)", result.output)

        result = self.wb(
            "people", "update", person.pk, "--phone-position", mobile.pk, "1"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Phone (Mobile, ID {mobile.pk}, primary)", result.output)
        self.assertEqual(list(person.phonenumbers.all()), [mobile, work])

        result = self.wb(
            "people", "change-email", person.pk, private.pk, "--position", "1"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(list(person.emailaddresses.all()), [private, email])

        result = self.wb(
            "people", "update", person.pk, "--email-position", email.pk, "0"
        )
        self.assertEqual(result.exit_code, 1)

        result = self.wb("people", "show", person.pk, "--json")
        self.assertEqual(
            [
                (detail["id"], detail["position"])
                for detail in json.loads(result.output)["email_addresses"]
            ],
            [(private.pk, 1), (email.pk, 2)],
        )

    def test_people_change_and_remove_details(self):
        """Email addresses and phone numbers are changed, details removed
        by their ID"""
        person = factories.PersonFactory.create()
        email = person.emailaddresses.create(type="Work", email="hans@example.com")
        phone = person.phonenumbers.create(type="Work", phone_number="+41441234567")
        address = person.postaladdresses.create(
            street="Musterweg", house_number="1", postal_code="8000", city="Zürich"
        )

        result = self.wb(
            "people",
            "change-email",
            person.pk,
            email.pk,
            "--email",
            "hans.muster@example.com",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("hans.muster@example.com", result.output)
        self.assertIn("Dry run", result.output)
        email.refresh_from_db()
        self.assertEqual(email.email, "hans@example.com")
        result = self.wb("people", "change-email", person.pk, email.pk)
        self.assertEqual(result.exit_code, 1)
        result = self.wb(
            "people",
            "change-email",
            person.pk,
            email.pk,
            "--email",
            "hans.muster@example.com",
            "--type",
            "home",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        email.refresh_from_db()
        self.assertEqual((email.type, email.email), ("Home", "hans.muster@example.com"))

        # Addresses of other people are a warning
        factories.PersonFactory.create().emailaddresses.create(
            email="other@example.com"
        )
        args = ["people", "change-email", person.pk, email.pk]
        result = self.wb(*args, "--email", "other@example.com")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("email-in-use", result.output)
        result = self.wb(
            *args, "--email", "other@example.com", "--ignore-warning", "email-in-use"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        email.refresh_from_db()
        self.assertEqual(email.email, "other@example.com")

        result = self.wb(
            "people",
            "change-phone",
            person.pk,
            phone.pk,
            "--phone-number",
            "079 123 45 67",
            "--type",
            "Mobile",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        phone.refresh_from_db()
        self.assertEqual((phone.type, phone.phone_number), ("Mobile", "+41791234567"))
        result = self.wb(
            "people", "change-phone", person.pk, phone.pk, "--phone-number", "123"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("phone_number", result.output)

        result = self.wb("people", "remove-address", person.pk, address.pk, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        self.assertEqual(person.postaladdresses.count(), 1)
        for command, pk in [
            ("remove-email", email.pk),
            ("remove-phone", phone.pk),
            ("remove-address", address.pk),
        ]:
            result = self.wb("people", command, person.pk, pk)
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Removed", result.output)
        self.assertEqual(
            (
                person.emailaddresses.count(),
                person.phonenumbers.count(),
                person.postaladdresses.count(),
            ),
            (0, 0, 0),
        )
        result = self.wb("people", "remove-email", person.pk, email.pk)
        self.assertEqual(result.exit_code, 1)

    def test_create_organization(self):
        """Organizations are created, duplicate names are rejected"""
        result = self.wb(
            "organizations",
            "create",
            "Neu AG",
            "--email",
            "info@example.com",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("info@example.com", result.output)
        self.assertFalse(Organization.objects.exists())
        result = self.wb("organizations", "create", "Neu AG")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(Organization.objects.filter(name="Neu AG").exists())
        result = self.wb("organizations", "create", "neu ag")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("exists already", result.output)
        result = self.wb("organizations", "create", "neu ag", "--allow-duplicates")
        self.assertEqual(result.exit_code, 0, result.output)

    def test_person_organization(self):
        """People who left move to their new organization or to none, like in
        the person form; they stay the contact of their projects"""
        old = factories.OrganizationFactory.create(name="Alt AG")
        industry = Group.objects.create(
            title="Agenturen", applies_to_organizations=True
        )
        old.groups.add(industry)
        new = factories.OrganizationFactory.create(name="Neu AG", is_archived=True)
        person = factories.PersonFactory.create(organization=old)
        project = factories.ProjectFactory.create(customer=old, contact=person)

        result = self.wb("people", "update", person.pk, "--organization", new.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning organization-update", result.output)

        result = self.wb(
            "people", "update", person.pk, "--organization", 0, "--dry-run"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Unknown organization", result.output)

        result = self.wb(
            "people",
            "update",
            person.pk,
            "--organization",
            new.pk,
            "--ignore-warning",
            "organization-update",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Neu AG", result.output)
        person.refresh_from_db()
        new.refresh_from_db()
        self.assertEqual(person.organization, new)
        # Moving into an archived organization unarchives it
        self.assertFalse(new.is_archived)
        # Groups which apply to organizations are carried over, like in the
        # person form
        self.assertEqual(list(old.groups.all()), [industry])
        self.assertEqual(list(new.groups.all()), [industry])
        project.refresh_from_db()
        self.assertEqual((project.customer, project.contact), (old, person))

        # An empty string removes the organization
        result = self.wb(
            "people",
            "update",
            person.pk,
            "--organization",
            "",
            "--ignore-warning",
            "organization-update",
            "--json",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIsNone(json.loads(result.output)["organization"])
        person.refresh_from_db()
        self.assertIsNone(person.organization)

        # Old addresses of the organization are removed by ID
        office = person.postaladdresses.create(
            type="work", street="Altweg", postal_code="8000", city="Zürich"
        )
        home = person.postaladdresses.create(
            type="home", street="Heimweg", postal_code="8001", city="Zürich"
        )
        self.assertIn(f"ID {office.pk}", self.wb("people", "show", person.pk).output)
        result = self.wb(
            "people", "update", person.pk, "--remove-postal-address", home.pk + 100
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("no postal address", result.output)
        result = self.wb(
            "people", "update", person.pk, "--remove-postal-address", office.pk
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(list(person.postaladdresses.all()), [home])
        # Addresses of others can't be removed
        stranger = factories.PersonFactory.create()
        result = self.wb(
            "people", "update", stranger.pk, "--remove-postal-address", home.pk
        )
        self.assertEqual(result.exit_code, 1)
        self.assertEqual(list(person.postaladdresses.all()), [home])

        # Private addresses saved as work addresses get the right type
        private = person.postaladdresses.create(
            type="work", street="Privatweg", postal_code="8002", city="Zürich"
        )
        result = self.wb(
            "people", "update", person.pk, "--postal-address-type", private.pk, "home"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        private.refresh_from_db()
        self.assertEqual(private.type, "Home")
        result = self.wb(
            "people", "update", person.pk, "--postal-address-type", private.pk, " "
        )
        self.assertEqual(result.exit_code, 1)
        result = self.wb(
            "people", "update", stranger.pk, "--postal-address-type", home.pk, "work"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("no postal address", result.output)
        result = self.wb(
            "people",
            "update",
            person.pk,
            "--postal-address-type",
            private.pk,
            "work",
            "--remove-postal-address",
            private.pk,
        )
        self.assertEqual(result.exit_code, 1)
        private.refresh_from_db()
        self.assertEqual(private.type, "Home")

        # Without related objects there's nothing to confirm
        other = factories.PersonFactory.create()
        result = self.wb("people", "update", other.pk, "--organization", old.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        other.refresh_from_db()
        self.assertEqual(other.organization, old)

    def test_organization_postal_addresses(self):
        """Organizations with different addresses are found, an address is
        changed for several people at once"""
        organization = factories.OrganizationFactory.create(name="Beispiel AG")
        anna, bea, carl = (
            factories.PersonFactory.create(organization=organization, given_name=name)
            for name in ["Anna", "Bea", "Carl"]
        )
        old = {"street": "Altweg", "postal_code": "8000", "city": "Zürich"}
        address = anna.postaladdresses.create(**old)
        bea.postaladdresses.create(**old)
        carl.postaladdresses.create(**old, house_number="2")
        other = factories.OrganizationFactory.create(name="Anders AG")
        anders = factories.PersonFactory.create(organization=other)
        anders.postaladdresses.create(**old)
        # Private addresses are supposed to differ
        anders.postaladdresses.create(
            type="Privat", street="Heimweg", postal_code="8001", city="Zürich"
        )
        # People without address don't have a different one
        factories.PersonFactory.create(organization=other)

        result = self.wb("organizations", "search", "--several-postal-addresses")
        self.assertIn("Beispiel AG", result.output)
        self.assertNotIn("Anders AG", result.output)

        result = self.wb("organizations", "show", organization.pk)
        self.assertIn("Altweg 2, 8000 Zürich", result.output)
        self.assertSections(result.output, ["People", "Postal addresses"])
        self.assertIn(f"Bea Nachname ({bea.pk})", result.output)
        # Private addresses aren't the organization's
        result = self.wb("organizations", "show", other.pk)
        self.assertNotIn("Heimweg", result.output)
        data = json.loads(self.wb("organizations", "show", other.pk, "--json").output)
        self.assertEqual(
            {a["street"]: a["types"] for a in data["postal_addresses"]},
            {"Altweg": ["Work"]},
        )

        change = [
            "organizations",
            "change-address",
            organization.pk,
            "--address",
            address.pk,
            "--house-number",
            "2",
        ]
        result = self.wb(*change, "--person", anna.pk, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(anna.postaladdresses.get().house_number, "")
        result = self.wb(*change, "--person", anna.pk, "--person", bea.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            [a.house_number for p in [anna, bea] for a in p.postaladdresses.all()],
            ["2", "2"],
        )
        result = self.wb("organizations", "search", "--several-postal-addresses")
        self.assertNotIn("Beispiel AG", result.output)

        result = self.wb(*change[:4], "0", "--city", "Bern")
        self.assertEqual(result.exit_code, 1)
        result = self.wb(*change[:5], "--city", "")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("city", result.output)

    def test_invoices(self):
        """Invoices, projected and recurring invoices, and pagination"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.InvoiceFactory.create(
            project=project, customer=project.customer, title="Kick-off"
        )
        factories.InvoiceFactory.create(
            project=project, customer=project.customer, title="Follow-up"
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, description="Planning"
        )
        factories.RecurringInvoiceFactory.create(title="Hosting 2027")

        result = self.wb("invoices", "search", "--project", project.pk, "--limit", 1)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(
            "Showing 1–1 of 2 invoices, use --offset 1 for more.", result.output
        )
        result = self.wb(
            "invoices", "search", "--project", project.pk, "--offset", 1, "--json"
        )
        self.assertIn('"count": 2', result.output)
        self.assertNotIn("Showing", result.output)

        self.assertIn("Kick-off", self.wb("invoices", "search", "kick").output)
        self.assertIn(
            "Kick-off", self.wb("invoices", "search", "--project", project.pk).output
        )
        result = self.wb("projected-invoices", "search", "--project", project.pk)
        self.assertIn("Planning", result.output)
        result = self.wb("recurring-invoices", "search", "hosting")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Hosting 2027", result.output)

        recurring = RecurringInvoice.objects.get(title="Hosting 2027")
        invoice = factories.InvoiceFactory.create(recurring_invoice=recurring)
        result = self.wb("invoices", "show", invoice.pk)
        self.assertRegex(result.output, r"Recurring invoice\s+Hosting 2027")

    def test_recurring_invoices_sending(self):
        """Switching recurring invoices to sending by email proposes the
        recipient and the mail"""
        recurring = factories.RecurringInvoiceFactory.create(
            title="Hosting", postal_address="Org\nStreet\nCity"
        )
        recurring.customer.accounts_payable_email = "ap@example.com"
        recurring.customer.save()

        result = self.wb(
            "recurring-invoices", "update", recurring.pk, "--new-invoices", "send"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("ap@example.com", result.output)
        recurring.refresh_from_db()
        self.assertEqual(recurring.new_invoices, recurring.SEND)
        self.assertEqual(recurring.send_to, "ap@example.com")
        self.assertIn("{code}", recurring.mail_subject)

        result = self.wb(
            "recurring-invoices",
            "update",
            recurring.pk,
            "--send-to",
            "billing@example.com",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("billing@example.com", result.output)
        recurring.refresh_from_db()
        self.assertEqual(recurring.send_to, "ap@example.com")

        result = self.wb(
            "recurring-invoices", "update", recurring.pk, "--send-to", "nonsense"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("send_to", result.output)

        result = self.wb("recurring-invoices", "search", "--new-invoices", "send")
        self.assertIn("ap@example.com", result.output)
        result = self.wb("recurring-invoices", "search", "--new-invoices", "prepare")
        self.assertNotIn("Hosting", result.output)
        result = self.wb("recurring-invoices", "show", recurring.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Send them by email", result.output)

        result = self.wb(
            "recurring-invoices", "update", recurring.pk, "--title", "new.example.com"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        recurring.refresh_from_db()
        self.assertEqual(recurring.title, "new.example.com")
        self.assertEqual(recurring.send_to, "ap@example.com")

        successor = factories.UserFactory.create()
        result = self.wb(
            "recurring-invoices",
            "update",
            recurring.pk,
            "--owned-by",
            successor.get_short_name(),
        )
        self.assertEqual(result.exit_code, 0, result.output)
        recurring.refresh_from_db()
        self.assertEqual(recurring.owned_by, successor)

        result = self.wb(
            "recurring-invoices", "update", recurring.pk, "--owned-by", "nobody"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Unknown or inactive user", result.output)

    def test_recurring_invoice_handover(self):
        """Handing over a recurring invoice with invoices in preparation asks
        whether to change their owner too or keep theirs"""
        recurring = factories.RecurringInvoiceFactory.create(
            postal_address="Org\nStreet\nCity"
        )
        invoice = factories.InvoiceFactory.create(
            recurring_invoice=recurring, owned_by=recurring.owned_by
        )
        successor = factories.UserFactory.create()
        args = ["recurring-invoices", "update", recurring.pk, "--owned-by"]
        result = self.wb(*args, successor.get_short_name())
        self.assertEqual(result.exit_code, 1)
        self.assertIn("change_invoices_owner", result.output)

        owner = recurring.owned_by
        result = self.wb(*args, successor.get_short_name(), "--keep-invoices-owner")
        self.assertEqual(result.exit_code, 0, result.output)
        invoice.refresh_from_db()
        self.assertEqual(invoice.owned_by, owner)

        recurring.refresh_from_db()
        recurring.owned_by = owner
        recurring.save()
        result = self.wb(*args, successor.get_short_name(), "--change-invoices-owner")
        self.assertEqual(result.exit_code, 0, result.output)
        invoice.refresh_from_db()
        self.assertEqual(invoice.owned_by, successor)

        # The owner has been changed already: nothing would change
        invoice.owned_by = owner
        invoice.save()
        for extra in [[], ["--owned-by", successor.get_short_name()]]:
            result = self.wb(*args[:3], "--change-invoices-owner", *extra)
            self.assertEqual(result.exit_code, 1, result.output)
            self.assertIn("wb invoices update", result.output.replace("\n", " "))
        invoice.owned_by = successor

        # Ignored when there's nothing to ask
        invoice.status = Invoice.SENT
        invoice.save()
        result = self.wb(*args, self.user.get_short_name(), "--keep-invoices-owner")
        self.assertEqual(result.exit_code, 0, result.output)
        invoice.refresh_from_db()
        self.assertEqual(invoice.owned_by, successor)

    def test_recurring_invoice_update_frozen_start(self):
        """Recurring invoices which started before the freeze date can still
        be changed"""
        FreezeDate.objects.create(up_to=dt.date(2024, 12, 31))
        recurring = factories.RecurringInvoiceFactory.create(
            title="old.example.com",
            starts_on=dt.date(2020, 1, 1),
            postal_address="Org\nStreet\nCity",
        )
        result = self.wb(
            "recurring-invoices", "update", recurring.pk, "--title", "new.example.com"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        recurring.refresh_from_db()
        self.assertEqual(recurring.title, "new.example.com")

    def test_recurring_invoice_update_fields(self):
        """Amounts, periodicity and the end of recurring invoices change
        through the web interface's form"""
        recurring = factories.RecurringInvoiceFactory.create(
            title="Hosting",
            subtotal=1200,
            starts_on=dt.date(2024, 1, 1),
            postal_address="Org\nStreet\nCity",
        )
        result = self.wb(
            "recurring-invoices",
            "update",
            recurring.pk,
            "--subtotal",
            "300",
            "--periodicity",
            "quarterly",
            "--no-vat",
            "--ends-on",
            "2030-12-31",
            # Quarterly since 2024 creates all those invoices at once
            "--ignore-warning",
            "recurring-invoice-backlog",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("quarterly", result.output)
        recurring.refresh_from_db()
        self.assertEqual(recurring.subtotal, 300)
        self.assertEqual(recurring.periodicity, "quarterly")
        self.assertFalse(recurring.liable_to_vat)
        self.assertEqual(recurring.ends_on, dt.date(2030, 12, 31))

        result = self.wb("recurring-invoices", "update", recurring.pk, "--ends-on", "")
        self.assertEqual(result.exit_code, 0, result.output)
        recurring.refresh_from_db()
        self.assertIsNone(recurring.ends_on)

    def test_recurring_invoice_create(self):
        """Recurring invoices are created with the defaults of the web
        interface, a missing contact warns"""
        organization = factories.OrganizationFactory.create(
            name="Beispiel AG",
            default_billing_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        args = [
            "recurring-invoices",
            "create",
            "--customer",
            organization.pk,
            "--title",
            "Hosting",
            "--periodicity",
            "yearly",
            "--subtotal",
            "1200",
        ]
        # Required like in the web interface, 0 if there are none
        result = self.wb(*args, "--ignore-warning", "no-contact")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("third_party_costs", result.output)

        args += ["--third-party-costs", "0"]
        result = self.wb(*args)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("no-contact", result.output)

        result = self.wb(*args, "--ignore-warning", "no-contact", "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        self.assertFalse(RecurringInvoice.objects.exists())

        result = self.wb(*args, "--ignore-warning", "no-contact")
        self.assertEqual(result.exit_code, 0, result.output)
        recurring = RecurringInvoice.objects.get()
        self.assertEqual(recurring.owned_by, self.user)
        self.assertEqual(recurring.subtotal, 1200)
        self.assertIn("Musterweg 1", recurring.postal_address)

        result = self.wb("recurring-invoices", "delete", recurring.pk, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        result = self.wb("recurring-invoices", "delete", recurring.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Deleted Hosting.", result.output)
        self.assertFalse(RecurringInvoice.objects.exists())

    def test_invoice_reminders(self):
        project = factories.ProjectFactory.create(owned_by=self.user)
        overdue = factories.InvoiceFactory.create(
            subtotal=100,
            project=project,
            customer=project.customer,
            contact=project.contact,
            title="Kick-off",
            status=Invoice.SENT,
            invoiced_on=in_days(-70),
            due_on=in_days(-40),
        )
        result = self.wb("invoices", "reminders")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Kick-off", result.output)
        self.assertIn("40 days", result.output)
        result = self.wb("invoices", "postpone-reminders", overdue.pk, in_days(40))
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Are you sure?", result.output)
        self.assertIn("--ignore-warning postpone-reminders-far-out", result.output)
        far_out = ["--ignore-warning", "postpone-reminders-far-out"]
        result = self.wb(
            "invoices",
            "postpone-reminders",
            overdue.pk,
            in_days(40),
            *far_out,
            "--dry-run",
        )
        self.assertIn("Dry run", result.output)
        overdue.refresh_from_db()
        self.assertIsNone(overdue.postpone_reminders_until)
        result = self.wb(
            "invoices", "postpone-reminders", overdue.pk, in_days(40), *far_out
        )
        self.assertIn("postponed until", result.output)
        # The former option still works
        result = self.wb(
            "invoices", "postpone-reminders", overdue.pk, in_days(40), "--confirm"
        )
        self.assertIn("postponed until", result.output)
        result = self.wb("invoices", "postpone-reminders", overdue.pk, "--clear")
        self.assertIn("aren't postponed anymore", result.output)

    def test_choices_match_the_server(self):
        """Choices the CLI offers are keys of the server, they don't drift
        apart unnoticed"""
        server = {
            ("absences", "reason"): "absence_reason",
            ("invoices", "status"): "invoice_status",
            ("invoices", "type"): "invoice_type",
            ("deals", "status"): "deal_status",
            ("deals", "probability"): "deal_probability",
            ("offers", "status"): "offer_status",
            ("projects", "type"): "project_type",
        }
        checked = set()

        def walk(command, path):
            for param in command.params:
                if isinstance(param.type, click.Choice) and (
                    name := server.get((
                        path[0] if path else "",
                        param.name.rstrip("_"),
                    ))
                ):
                    with self.subTest(command=" ".join(path), param=param.name):
                        self.assertLessEqual(set(param.type.choices), set(KEYS[name]))
                    checked.add(name)
            for name, sub in getattr(command, "commands", {}).items():
                walk(sub, [*path, name])

        walk(wb.cli, [])
        self.assertEqual(checked, set(server.values()))

    def test_numbers_are_finite(self):
        """Numbers aren't nan or inf, JSON has neither: every numeric
        argument and option rejects them"""
        service = factories.ServiceFactory.create(title="Design")
        for args in [
            ["hours", "create", service.pk, "nan", "Wireframes"],
            [
                "hours",
                "create",
                service.pk,
                "1",
                "Wireframes",
                "--hours-for-invoicing",
                "inf",
            ],
            ["planning", "work", "add", service.project.pk, "--hours", "-inf"],
        ]:
            with self.subTest(args=args):
                result = self.wb(*args)
                self.assertEqual(result.exit_code, 2, result.output)
                self.assertIn("is not a finite number", result.output)
        self.assertFalse(LoggedHours.objects.exists())

        floats = []

        def walk(command, path):
            floats.extend(
                (" ".join(path), param.name)
                for param in command.params
                if isinstance(param.type, click.types.FloatParamType)
                and not isinstance(param.type, wb.core.Number)
            )
            for name, sub in getattr(command, "commands", {}).items():
                walk(sub, [*path, name])

        walk(wb.cli, [])
        self.assertEqual(floats, [])

    def test_show_by_code(self):
        project = factories.ProjectFactory.create(title="Relaunch")
        offer = factories.OfferFactory.create(project=project, title="Phase 1")
        result = self.wb("projects", "show", project.code)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Relaunch", result.output)
        self.assertIn("Phase 1", result.output)
        result = self.wb("offers", "show", offer.code)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Phase 1", result.output)

    def test_codes_as_arguments(self):
        """Commands working with an object's own route take its code too"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        offer = factories.OfferFactory.create(
            project=project, owned_by=self.user, postal_address="Beispiel AG"
        )
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            owned_by=self.user,
            subtotal=100,
            status=Invoice.SENT,
            invoiced_on=in_days(-40),
            due_on=in_days(-10),
        )
        for command in [
            ("projects", "update", project.code, "--title", "Relaunch"),
            ("offers", "update", offer.code, "--title", "Phase 2"),
            ("invoices", "postpone-reminders", invoice.code, in_days(10)),
        ]:
            with self.subTest(command=command):
                result = self.wb(*command, "--dry-run")
                self.assertEqual(result.exit_code, 0, result.output)
        offer_file = self.file(
            'title: Smaller\npostal_address: "A"\nservices:\n'
            "  - title: Hosting\n    cost: 500\n"
        )
        result = self.wb("offers", "replace", offer.code, offer_file, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)

    def test_deals_delete(self):
        deal = factories.DealFactory.create(title="Duplicate")
        result = self.wb("deals", "delete", deal.code, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        self.assertTrue(Deal.objects.filter(pk=deal.pk).exists())
        result = self.wb("deals", "delete", deal.code)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted {deal.code}.", result.output)
        self.assertFalse(Deal.objects.filter(pk=deal.pk).exists())

        accepted = factories.DealFactory.create(status=Deal.ACCEPTED)
        result = self.wb("deals", "delete", accepted.code)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning deal-accepted", result.output)
        result = self.wb(
            "deals", "delete", accepted.code, "--ignore-warning", "deal-accepted"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(Deal.objects.filter(pk=accepted.pk).exists())

    def test_invoices_update(self):
        """Invoices are handed over and settled through the invoice form,
        nothing is mailed"""
        invoice = factories.InvoiceFactory.create(
            title="Relaunch",
            owned_by=self.user,
            status=Invoice.SENT,
            due_on=in_days(15),
            subtotal=1000,
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        factories.UserFactory.create(_short_name="zz")
        result = self.wb("invoices", "update", invoice.code, "--title", "Other")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("maybe-unintentional-invoice-change", result.output)
        result = self.wb(
            "invoices", "update", invoice.code, "--owned-by", "zz", "--dry-run"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been saved.", result.output)
        invoice.refresh_from_db()
        self.assertEqual(invoice.owned_by, self.user)

        result = self.wb(
            "invoices",
            "update",
            invoice.pk,
            "--status",
            "paid",
            "--closed-on",
            in_days(-1).isoformat(),
            "--payment-notice",
            "Bank transfer",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Paid", result.output)
        invoice.refresh_from_db()
        self.assertEqual(
            (invoice.status, invoice.closed_on, invoice.payment_notice),
            (Invoice.PAID, in_days(-1), "Bank transfer"),
        )
        self.assertEqual(mail.outbox, [])

        result = self.wb("invoices", "update", invoice.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Nothing to change.", result.output)

    def test_invoices_delete(self):
        invoice = factories.InvoiceFactory.create(title="Created twice")
        sent = factories.InvoiceFactory.create(status=Invoice.SENT)
        result = self.wb("invoices", "delete", sent.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Invoices in preparation may be deleted", result.output)
        result = self.wb("invoices", "delete", invoice.code, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Created twice", result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())
        result = self.wb("invoices", "delete", invoice.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted {invoice.code}.", result.output)
        self.assertFalse(Invoice.objects.filter(pk=invoice.pk).exists())

    def test_invoices_services(self):
        """Services of invoices in preparation are created, changed and
        deleted, deleting shows the consequences to check"""
        project = factories.ProjectFactory.create()
        early, late = factories.ServiceFactory.create_batch(2, project=project)
        factories.LoggedHoursFactory.create(service=early, rendered_on=in_days(-20))
        factories.LoggedHoursFactory.create(service=late, rendered_on=in_days(-2))
        invoice = factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            type=Invoice.SERVICES,
        )
        invoice.create_services_from_logbook([early, late])

        result = self.wb(
            "invoices",
            "services",
            "create",
            invoice.code,
            "--title",
            "Hosting",
            "--cost",
            "120",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        self.assertEqual(invoice.services.count(), 2)
        result = self.wb(
            "invoices",
            "services",
            "create",
            invoice.pk,
            "--title",
            "Hosting",
            "--cost",
            "120",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        service = invoice.services.get(title="Hosting")
        self.assertIn(f"Created {service.pk} Hosting", result.output)
        args = ["invoices", "services", "update", service.pk]
        args += ["--third-party-costs", 150]
        result = self.wb(*args)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("--ignore-warning third-party-costs-higher", result.output)
        result = self.wb(*args, "--ignore-warning", "third-party-costs-higher")
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.wb(*args[:-1], 0)
        self.assertEqual(result.exit_code, 0, result.output)

        result = self.wb("invoices", "services", "update", service.pk, "--cost", "150")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("150.00", result.output)
        service.refresh_from_db()
        self.assertEqual(service.cost, 150)
        result = self.wb(
            "invoices",
            "services",
            "update",
            service.pk,
            "--effort-type",
            "Hosting",
            "--effort-hours",
            "1",
            "--effort-rate",
            "100",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.wb("invoices", "services", "update", service.pk, "--clear-effort")
        self.assertEqual(result.exit_code, 0, result.output)
        service.refresh_from_db()
        self.assertEqual(service.effort_type, "")
        result = self.wb("invoices", "services", "update", service.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Nothing to change.", result.output)

        line = invoice.services.get(project_service=late)
        result = self.wb("invoices", "services", "delete", line.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted {line.pk}.", result.output)
        self.assertIn("Update the invoice's service period", result.output)
        self.assertFalse(invoice.services.filter(pk=line.pk).exists())

        invoice.status = Invoice.SENT
        invoice.save()
        result = self.wb("invoices", "services", "delete", service.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("not in preparation anymore", result.output)

    def test_nothing_is_dropped(self):
        """Options which can't be used are errors: the ID 0, keys given twice
        (also in files), a date which doesn't limit anything"""
        deal = factories.DealFactory.create()
        Note.objects.create(
            content_object=deal, created_by=self.user, title="Call", description="."
        )
        self.assertIn("No notes found.", self.wb("notes", "search", "--deal", 0).output)

        result = self.wb(
            "people", "reassign", "--from", "a", "--to", "b", "--since", "2026-12-01"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--since needs --suggested.", result.output)

        result = self.wb(
            "deals", "update", deal.pk, "--value", "Design=1", "--value", "design=2"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--value design is given twice.", result.output)

        for content in [
            "title: Relaunch\nservices: []\nservices: []\n",
            '{"services": [{"cost": 1, "cost": 2}]}',
        ]:
            with self.subTest(content=content), self.assertRaises(SystemExit):
                wb.core.load(io.StringIO(content))
        self.assertEqual(
            wb.core.load(io.StringIO("a: &a {x: 1, y: 1}\nb: {<<: *a, x: 2}")),
            {"a": {"x": 1, "y": 1}, "b": {"x": 2, "y": 1}},
        )

    def test_notes_update_delete(self):
        """Notes are shown, changed and deleted"""
        deal = factories.DealFactory.create(title="Noted deal")
        note = Note.objects.create(
            content_object=deal,
            created_by=deal.owned_by,
            title="Call",
            description="Budget approved",
        )
        result = self.wb("notes", "show", note.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Noted deal", result.output)
        self.assertIn("Budget approved", result.output)

        result = self.wb("notes", "update", note.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Nothing to change.", result.output)
        result = self.wb(
            "notes", "update", note.pk, "--title", "Phone call", "--dry-run"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Phone call", result.output)
        self.assertIn("Dry run, nothing has been saved.", result.output)
        note.refresh_from_db()
        self.assertEqual(note.title, "Call")
        result = self.wb(
            "notes",
            "update",
            note.pk,
            "--description",
            "-",
            input="Budget approved by the board\n",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        note.refresh_from_db()
        self.assertEqual(note.title, "Call")
        self.assertEqual(note.description, "Budget approved by the board")

        result = self.wb("notes", "delete", note.pk, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        self.assertTrue(Note.objects.filter(pk=note.pk).exists())
        result = self.wb("notes", "delete", note.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Deleted note Call.", result.output)
        self.assertFalse(Note.objects.filter(pk=note.pk).exists())

    def test_show_deals(self):
        """Projects and offers show their deals"""
        offer = factories.OfferFactory.create(title="Phase 1")
        deal = factories.DealFactory.create(
            title="Website relaunch", project=offer.project
        )
        for command in [
            ("projects", "show", offer.project.code),
            ("offers", "show", offer.code),
        ]:
            result = self.wb(*command)
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn(f"{deal.code} Website relaunch (Open)", result.output)

    def test_sites_and_servers(self):
        """Servers, sites, their contacts and recurring invoices round trip
        through the API"""
        organization = factories.OrganizationFactory.create(name="Beispiel AG")
        person = factories.PersonFactory.create(
            organization=organization, given_name="Hans", family_name="Muster"
        )
        person.emailaddresses.create(email="hans@example.com")

        result = self.wb("servers", "create", "--title", "cluster")
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.wb(
            "sites",
            "create",
            "--title",
            "www.beispiel.ch",
            "--domain",
            "beispiel.ch",
            "--server",
            "cluster",
            "--customer",
            organization.pk,
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("No recurring invoice", result.output)

        # A title another site has already is a warning
        duplicate = [
            "sites",
            "create",
            "--title",
            "www.beispiel.ch",
            "--server",
            "cluster",
            "--customer",
            organization.pk,
            "--dry-run",
        ]
        result = self.wb(*duplicate)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("duplicate-site", result.output)
        result = self.wb(*duplicate, "--ignore-warning", "duplicate-site")
        self.assertEqual(result.exit_code, 0, result.output)

        # Without a command: the sites with problems
        result = self.wb("sites")
        self.assertIn("www.beispiel.ch", result.output)

        args = ["sites", "contacts", "add", "www.beispiel.ch", person.pk]
        self.assertIn("Dry run", self.wb(*args, "--dry-run").output)
        result = self.wb(*args)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("Dry run", result.output)
        self.assertIn("hans@example.com", result.output)

        result = self.wb("servers", "show", "cluster", "--emails")
        self.assertEqual(result.output.strip(), "hans@example.com")
        result = self.wb("servers", "show", "cluster")
        self.assertIn("Hans Muster", result.output)
        self.assertIn("www.beispiel.ch", result.output)
        details = list(person.emailaddresses.all())
        person.emailaddresses.all().delete()
        result = self.wb("servers", "show", "cluster")
        self.assertRegex(result.output, r"Hans Muster .* missing ")
        for email in details:
            email.save(force_insert=True)

        invoice = factories.RecurringInvoiceFactory.create(
            customer=organization,
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        site_id = json.loads(
            self.wb("sites", "show", "www.beispiel.ch", "--json").output
        )["id"]
        result = self.wb("recurring-invoices", "update", invoice.pk, "--site", site_id)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("www.beispiel.ch", result.output)

        result = self.wb("sites", "search", "--problems")
        self.assertNotIn("www.beispiel.ch", result.output)

        result = self.wb("sites", "search", "--server", "cluster", "--csv")
        self.assertIn("www.beispiel.ch beispiel.ch", result.output)

        result = self.wb("sites", "contacts", "remove", "www.beispiel.ch", person.pk)
        self.assertIn("--ignore-warning last-outage-contact", result.output)
        result = self.wb(
            "sites",
            "contacts",
            "remove",
            "www.beispiel.ch",
            person.pk,
            "--ignore-warning",
            "last-outage-contact",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        # The recurring invoice keeps running
        result = self.wb("sites", "update", "www.beispiel.ch", "--archived")
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("site-has-recurring-invoices", result.output)
        result = self.wb(
            "sites",
            "update",
            "www.beispiel.ch",
            "--archived",
            "--ignore-warning",
            "site-has-recurring-invoices",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.wb("sites", "search")
        self.assertNotIn("www.beispiel.ch", result.output)

        result = self.wb(
            "servers",
            "update",
            "cluster",
            "--notes",
            "-",
            input="List the sites with kubectl get ingress -A\n",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("kubectl get ingress -A", result.output)
        result = self.wb("servers")
        self.assertIn("cluster", result.output)

    def test_archive_server_with_active_sites(self):
        """Archiving a server with active sites needs --ignore-warning"""
        site = factories.SiteFactory.create()

        result = self.wb("servers", "update", site.server.title, "--archived")
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("server-has-active-sites", result.output)

        result = self.wb(
            "servers",
            "update",
            site.server.title,
            "--archived",
            "--ignore-warning",
            "server-has-active-sites",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        site.server.refresh_from_db()
        self.assertTrue(site.server.is_archived)

    def test_server_titles_with_special_characters(self):
        """Server titles are free text, also with # and ?"""
        Server.objects.create(title="web #2")
        Server.objects.create(title="old? box")
        result = self.wb("servers", "show", "web #2")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("web #2", result.output)
        result = self.wb("servers", "update", "old? box", "--notes", "Retired")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(Server.objects.get(title="old? box").notes, "Retired")

    def test_sites_contact_roles_and_delete(self):
        """Changing the role of a site contact, deleting sites and servers"""
        site = factories.SiteFactory.create(title="www.beispiel.ch")
        person = factories.PersonFactory.create(given_name="Hans", family_name="Muster")
        contact = site.contacts.create(person=person, role="outage")

        result = self.wb("sites", "show", "www.beispiel.ch")
        self.assertIn(str(contact.pk), result.output)
        result = self.wb(
            "sites", "contacts", "update", "www.beispiel.ch", contact.pk, "--role", "it"
        )
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("--ignore-warning last-outage-contact", result.output)
        result = self.wb(
            "sites",
            "contacts",
            "update",
            "www.beispiel.ch",
            contact.pk,
            "--role",
            "it",
            "--ignore-warning",
            "last-outage-contact",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("IT", result.output)
        contact.refresh_from_db()
        self.assertEqual(contact.role, "it")

        server = site.server
        result = self.wb("servers", "delete", server.title)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("www.beispiel.ch", result.output)

        result = self.wb("sites", "delete", "www.beispiel.ch", "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        result = self.wb("sites", "delete", site.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Deleted www.beispiel.ch.", result.output)
        self.assertFalse(Site.objects.exists())

        result = self.wb("servers", "delete", server.title, "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)["id"], server.pk)
        self.assertFalse(Server.objects.exists())

    @override_settings(FEATURES={FEATURES.CAMPAIGNS: F.ALWAYS})
    def test_campaigns(self):
        campaign = factories.CampaignFactory.create(title="Relaunch")
        factories.ProjectFactory.create(campaign=campaign)
        result = self.wb("campaigns")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Relaunch", result.output)
        result = self.wb("campaigns", "search", "nothing", "--include-closed")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("Relaunch", result.output)

    @override_settings(FEATURES={FEATURES.CAMPAIGNS: F.ALWAYS})
    def test_campaigns_create_update_delete(self):
        organization = factories.OrganizationFactory.create(name="Beispiel AG")
        result = self.wb(
            "campaigns",
            "create",
            "--customer",
            organization.pk,
            "--title",
            "Relaunch",
            "--description",
            "-",
            input="All sites\n",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Relaunch", result.output)
        campaign = Campaign.objects.get()
        self.assertEqual(campaign.owned_by, self.user)
        self.assertEqual(campaign.description, "All sites")

        result = self.wb("campaigns", "update", campaign.pk, "--title", "Rebrand")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Rebrand", result.output)
        campaign.refresh_from_db()
        self.assertEqual(campaign.title, "Rebrand")
        result = self.wb("campaigns", "update", campaign.pk)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("Nothing to change", result.output)

        factories.ProjectFactory.create(campaign=campaign)
        result = self.wb("campaigns", "delete", campaign.pk)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("release-projects", result.output)
        result = self.wb(
            "campaigns", "delete", campaign.pk, "--ignore-warning", "release-projects"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Deleted", result.output)
        self.assertFalse(Campaign.objects.exists())

    def test_invoices_owned_by_and_type(self):
        factories.InvoiceFactory.create(
            owned_by=self.user, type="credit", subtotal=-10, title="Refund"
        )
        result = self.wb(
            "invoices",
            "search",
            "--owned-by",
            self.user.get_short_name(),
            "--type",
            "credit",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Refund", result.output)

    def test_deal_value_types_and_attributes(self):
        factories.ValueTypeFactory.create(title="Design")
        group = AttributeGroup.objects.create(title="Source")
        group.attributes.create(title="Referral")
        result = self.wb("deals", "value-types")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Design", result.output)
        result = self.wb("deals", "attributes")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Source", result.output)
        self.assertIn("Referral", result.output)
        factories.ClosingTypeFactory.create(title="Too expensive")
        result = self.wb("deals", "closing-types")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Too expensive", result.output)
        self.assertIn("declined", result.output)
        factories.service_types()
        result = self.wb("services", "types")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("consulting", result.output)

    def test_deals(self):
        """Searching, creating, updating, closing and reopening deals"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        deal = factories.DealFactory.create(owned_by=self.user, title="Big deal")
        self.assertIn("Big deal", self.wb("deals", "search").output)
        self.assertNotIn(
            "Big deal",
            self.wb("deals", "search", "--contributor", self.user._short_name).output,
        )
        deal.contributions.create(user=self.user)
        self.assertIn(
            "Big deal",
            self.wb("deals", "search", "--contributor", self.user._short_name).output,
        )
        # By project
        self.assertNotIn(
            "Big deal", self.wb("deals", "search", "--project", project.pk).output
        )
        deal.project = project
        deal.save()
        self.assertIn(
            "Big deal", self.wb("deals", "search", "--project", project.pk).output
        )
        for key in [deal.pk, deal.code]:
            result = self.wb("deals", "show", key)
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertIn("Big deal", result.output)
            self.assertIn(f"{self.user.get_short_name()} (", result.output)
        result = self.wb("deals", "show", deal.pk, "--json")
        self.assertEqual(json.loads(result.output)["id"], deal.pk)

        factories.ValueTypeFactory.create(title="Design")
        result = self.wb(
            "deals",
            "create",
            "--title",
            "Bigger deal",
            "--contact",
            project.contact_id,
            "--probability",
            "normal",
            "--value",
            "design=5000",
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("5000.00", result.output)
        self.assertIn("Dry run", result.output)
        result = self.wb(
            "deals", "create", "--title", "X", "--probability", "low", "--value", "nope"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--value expects KEY=VALUE", result.output)

        open_deal = factories.DealFactory.create(
            title="Website", owned_by=self.user, probability=Deal.NORMAL
        )
        result = self.wb(
            "deals", "update", open_deal.pk, "--title", "Website 2027", "--dry-run"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Website 2027", result.output)
        self.assertIn("Dry run", result.output)
        other = factories.UserFactory.create(_short_name="zz")
        result = self.wb(
            "deals",
            "update",
            open_deal.pk,
            "--contribution",
            "zz=50",
            "--contribution",
            f"{self.user.get_short_name()}=100",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("zz (50)", result.output)
        self.assertEqual(open_deal.contributions.get(user=other).weight, 50)
        result = self.wb("deals", "update", open_deal.pk, "--contribution", "zz=30")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("0, 50 or 100", result.output)
        factories.ClosingTypeFactory.create(title="Won", represents_a_win=True)
        result = self.wb(
            "deals", "close", open_deal.pk, "accepted", "--closing-type", "x"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("'Won'", result.output)
        result = self.wb(
            "deals",
            "close",
            open_deal.pk,
            "accepted",
            "--closing-type",
            "won",
            "--notice",
            "Beispiel AG liked it",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        open_deal.refresh_from_db()
        self.assertEqual(open_deal.status, Deal.ACCEPTED)
        # Closing again keeps the notice unless given
        result = self.wb(
            "deals", "close", open_deal.pk, "accepted", "--closing-type", "won"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        open_deal.refresh_from_db()
        self.assertEqual(open_deal.closing_notice, "Beispiel AG liked it")
        result = self.wb("deals", "reopen", open_deal.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("deal-accepted", result.output)
        result = self.wb(
            "deals", "reopen", open_deal.pk, "--ignore-warning", "deal-accepted"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        open_deal.refresh_from_db()
        self.assertEqual(open_deal.status, Deal.OPEN)

    def test_deals_project(self):
        """Deals get their project with --project (ID or code), an empty one
        removes it"""
        project = factories.ProjectFactory.create(owned_by=self.user)
        result = self.wb(
            "deals",
            "create",
            "--title",
            "Relaunch",
            "--customer",
            project.customer_id,
            "--contact",
            project.contact_id,
            "--project",
            project.code,
            "--probability",
            "normal",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        deal = Deal.objects.get()
        self.assertEqual(deal.project, project)
        self.assertIn(project.code, self.wb("deals", "show", deal.pk).output)

        result = self.wb("deals", "update", deal.pk, "--project", "")
        self.assertEqual(result.exit_code, 0, result.output)
        deal.refresh_from_db()
        self.assertIsNone(deal.project)

    def test_deals_update_removes_contact_and_decision_date(self):
        """An empty --contact or --decision-expected-on removes it"""
        person = factories.PersonFactory.create(
            organization=factories.OrganizationFactory.create()
        )
        deal = factories.DealFactory.create(
            owned_by=self.user,
            customer=person.organization,
            contact=person,
            probability=Deal.NORMAL,
            decision_expected_on=dt.date(2026, 12, 31),
        )
        result = self.wb("deals", "show", deal.pk)
        self.assertIn(person.full_name, result.output)
        result = self.wb(
            "deals",
            "update",
            deal.pk,
            "--contact",
            "",
            "--decision-expected-on",
            "",
            "--ignore-warning",
            "no-contact",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        deal.refresh_from_db()
        self.assertIsNone(deal.contact)
        self.assertIsNone(deal.decision_expected_on)

    def test_texts_from_stdin(self):
        """All texts are read from stdin with -"""
        organization = factories.OrganizationFactory.create()
        person = factories.PersonFactory.create(notes="Important")
        self.wb("people", "update", person.pk, "--notes", "-", input="New")
        person.refresh_from_db()
        self.assertEqual(person.notes, "New")
        address = "Beispiel AG\nMusterweg 1\n8000 Zürich"
        self.wb(
            "organizations",
            "update",
            organization.pk,
            "--default-billing-address",
            "-",
            input=address,
        )
        organization.refresh_from_db()
        self.assertEqual(organization.default_billing_address, address)

        project = factories.ProjectFactory.create(owned_by=self.user)
        common = ["--customer", project.customer_id, "--contact", project.contact_id]
        for args in [
            ["projects", "create", "--title", "Stdin", "--type", "order", *common],
            ["deals", "create", "--title", "Stdin", "--probability", "low", *common],
        ]:
            with self.subTest(args=args):
                result = self.wb(
                    *args, "--description", "-", "--dry-run", "--json", input="Long"
                )
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertEqual(json.loads(result.output)["description"], "Long")

    def test_unknown_parameters_are_no_warnings(self):
        self.assertEqual(
            wb.core.format_error({
                "loc": ["query", "nope"],
                "msg": "Unknown query parameter.",
                "code": "unknown_parameter",
            }),
            "nope: Unknown query parameter.",
        )

    def test_deal_stats(self):
        deal = factories.DealFactory.create(
            title="Relaunch",
            owned_by=self.user,
            status=Deal.DECLINED,
            closed_on=dt.date.today(),
        )
        # The users filter selects the deals they contribute to (the owner
        # always does)
        deal.contributions.create(user=self.user)
        result = self.wb("deals", "stats", "--user", "ab")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Relaunch", result.output)
        offer = factories.OfferFactory.create(
            owned_by=self.user,
            title="Follow-up",
            status=Offer.ACCEPTED,
            closed_on=dt.date.today(),
        )
        result = self.wb("deals", "stats")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Accepted offers without deal", result.output)
        self.assertIn(offer.code, result.output)
        result = self.wb("offers", "search", "--status", "accepted", "--without-deal")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(offer.code, result.output)

        # Offers beyond the deals of their project count with the difference
        accepted = factories.DealFactory.create(
            project=offer.project,
            owned_by=self.user,
            status=Deal.ACCEPTED,
            closed_on=dt.date.today(),
        )
        accepted.values.create(type=factories.ValueTypeFactory.create(), value=1000)
        accepted.save()
        factories.ServiceFactory.create(project=offer.project, offer=offer, cost=1300)
        offer.save()
        result = self.wb("deals", "stats")
        self.assertRegex(result.output, rf"{offer.code} .* 300\.00")
        self.assertNotRegex(result.output, rf"{offer.code} .*1300\.00")

        project = factories.ProjectFactory.create(
            type=Project.MAINTENANCE, title="Hosting and support"
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            status=Invoice.SENT,
            subtotal=500,
        )
        result = self.wb("deals", "stats")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Maintenance without deal", result.output)
        self.assertIn(project.code, result.output)
        result = self.wb("deals", "history")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(deal.code, result.output)

    def test_me_and_teams(self):
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.DealFactory.create(owned_by=self.user, title="Big deal")
        result = self.wb("me")
        self.assertIn(project.code, result.output)
        self.assertIn("Big deal", result.output)
        self.assertSections(
            result.output, ["Your open projects", "No offers yet.", "Deals"]
        )

        factories.TeamFactory.create(name="Design").members.add(self.user)
        result = self.wb("teams", "search")
        self.assertIn("Design", result.output)
        self.assertIn("ab", result.output)

    def test_teams_create_update_delete(self):
        """Teams are managed like in the web interface, changing them
        forgets the team names cached for completing --team"""
        factories.UserFactory.create(_short_name="xy")
        cache = self.directory / "cache" / "completion-testserver-teams.json"
        cache.parent.mkdir(parents=True)
        cache.write_text('["Old"]')

        result = self.wb("teams", "create", "Web team", "--member", "ab", "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run", result.output)
        self.assertFalse(Team.objects.exists())
        self.assertTrue(cache.exists())

        result = self.wb("teams", "create", "Web team", "--member", "ab")
        self.assertEqual(result.exit_code, 0, result.output)
        # Bold, not markup printed literally
        self.assertNotIn("[bold]", result.output)
        team = Team.objects.get()
        self.assertEqual(team.name, "Web team")
        self.assertFalse(cache.exists())

        result = self.wb(
            "teams",
            "update",
            "web team",
            "--name",
            "Web & Design",
            "--add-member",
            "xy",
            "--remove-member",
            "ab",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("xy", result.output)
        team.refresh_from_db()
        self.assertEqual(team.name, "Web & Design")
        self.assertEqual([u.get_short_name() for u in team.members.all()], ["xy"])

        result = self.wb("teams", "update", "Web & Design", "--member", "ab", "--json")
        self.assertEqual(json.loads(result.output)["members"], ["ab"])

        result = self.wb("teams", "update", team.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Nothing to change", result.output)

        result = self.wb("teams", "delete", "Web & Design")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Deleted Web & Design.", result.output)
        self.assertFalse(Team.objects.exists())

    def test_defaults(self):
        """Nouns without a command show what's most often wanted"""
        project = factories.ProjectFactory.create(owned_by=self.user, title="Mine")
        factories.ProjectFactory.create(title="Someone else's")
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(project=project),
            rendered_by=self.user,
            description="Wireframes",
        )
        factories.DealFactory.create(owned_by=self.user, title="Big deal")
        factories.AbsenceFactory.create(
            user=self.user, starts_on=in_days(7), description="Holidays"
        )
        factories.TeamFactory.create(name="Design").members.add(self.user)

        result = self.wb("projects")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Mine", result.output)
        self.assertNotIn("Someone else's", result.output)
        self.assertIn("Wireframes", self.wb("hours").output)
        self.assertIn("Big deal", self.wb("deals").output)
        self.assertIn("No offers which may need action", self.wb("offers").output)
        self.assertIn("Holidays", self.wb("absences").output)
        self.assertIn("ab", self.wb("planning").output)
        self.assertIn(self.user.get_full_name(), self.wb("users").output)
        self.assertIn("Design", self.wb("teams").output)
        for noun in ["invoices", "recurring-invoices", "projected-invoices"]:
            self.assertEqual(self.wb(noun).exit_code, 0)

    @override_settings(FEATURES={FEATURES.DEALS: F.NEVER})
    def test_defaults_missing_feature(self):
        result = self.wb("deals")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Requires the deals feature", result.output)

    def test_search(self):
        """wb search finds everything like the web interface's search field"""
        project = factories.ProjectFactory.create(title="Relaunch website")
        factories.OfferFactory.create(project=project, title="Relaunch phase 1")
        factories.ProjectFactory.create(title="Relaunch shop")
        factories.PersonFactory.create(given_name="Ronja", family_name="Relaunch")

        result = self.wb("search", "relaunch")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Relaunch website", result.output)
        self.assertIn("Relaunch phase 1", result.output)
        self.assertIn("Ronja", result.output)
        self.assertIn("(people)", result.output)

        self.assertIn(
            "Projects (projects), 1 of 2",
            self.wb("search", "relaunch", "--limit", 1).output,
        )
        result = self.wb("search", "relaunch", "--limit", 1, "--json")
        self.assertIn('"count": 2', result.output)

        self.assertIn("No results found.", self.wb("search", "nothing").output)
        self.assertEqual(self.wb("search").exit_code, 2)

    def test_planning_export(self):
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.PlannedWorkFactory.create(
            project=project,
            user=self.user,
            title="Wireframes",
            weeks=[monday()],
            planned_hours=8,
        )
        result = self.wb("planning", "export", "--user", "ab")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Wireframes", result.output)
        self.assertIn("ab free", result.output)
        result = self.wb("planning", "export", "--project", project.pk, "--csv")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(result.output.startswith("week,project_id,"))
        self.assertIn(f"{monday().isoformat()},{project.pk},", result.output)

    def test_reports(self):
        """Reports as tables, as JSON and as CSV; the CSV has its header
        also without rows"""
        reports = [
            ["projected-gross-margin"],
            ["budget", "--owned-by", "ab"],
            ["third-party-costs"],
            ["open-items"],
            ["hours-per-customer", "--user", "ab"],
            ["hours-per-type"],
            ["green-hours", "--period", f"{dt.date.today():%Y-%m}"],
            ["planning-vs-logbook"],
            ["logging"],
            ["squeeze", "--since", in_days(-7), "--until", dt.date.today()],
        ]
        headers = {}
        for args in reports:
            with self.subTest(args=args):
                result = self.wb("reports", *args, "--csv")
                self.assertEqual(result.exit_code, 0, result.output)
                lines = result.output.splitlines()
                self.assertEqual(len(lines), 1, result.output)
                headers[args[0]] = lines[0].split(",")
                self.assertGreater(len(headers[args[0]]), 2, result.output)

        project = factories.ProjectFactory.create(owned_by=self.user)
        service = factories.ServiceFactory.create(project=project, effort_rate=100)
        factories.LoggedHoursFactory.create(
            service=service, rendered_by=self.user, hours=3
        )
        factories.LoggedCostFactory.create(
            service=service, cost=150, third_party_costs=120
        )
        factories.InvoiceFactory.create(
            project=project,
            customer=project.customer,
            contact=project.contact,
            title="Kick-off",
            status=Invoice.SENT,
            invoiced_on=in_days(-70),
            due_on=in_days(-40),
            subtotal=200,
        )
        factories.ProjectedInvoiceFactory.create(
            project=project, invoiced_on=in_days(30), gross_margin=1000
        )

        for args, expected in zip(
            reports,
            [
                "800.00",  # The costs come after the last invoice
                project.code,
                "120.00",
                "Kick-off",
                project.customer.name,
                "ab",
                "3.0",
                project.customer.name,
                "ab",
                "ab",
            ],
            strict=True,
        ):
            with self.subTest(args=args):
                result = self.wb("reports", *args)
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertIn(expected, result.output)
                result = self.wb("reports", *args, "--json")
                self.assertEqual(result.exit_code, 0, result.output)
                self.assertTrue(result.output.startswith("{"))
                result = self.wb("reports", *args, "--csv")
                self.assertEqual(result.exit_code, 0, result.output)
                lines = result.output.splitlines()
                self.assertEqual(len(lines), 2, result.output)
                # The columns without rows are those with rows
                self.assertLessEqual(
                    set(headers[args[0]]), set(lines[0].split(",")), lines[0]
                )

        # The hours for invoicing instead of the worked hours
        LoggedHours.objects.update(hours_for_invoicing=1)
        for report in ["hours-per-customer", "planning-vs-logbook"]:
            with self.subTest(report=report):
                result = self.wb("reports", report, "--for-invoicing", "--json")
                self.assertEqual(result.exit_code, 0, result.output)
                data = json.loads(result.output)
                self.assertEqual(
                    data.get("total_hours", data.get("logged")), "1.0", data
                )
                self.assertEqual(data["hours"], "invoicing")
                result = self.wb("reports", report, "--for-invoicing")
                self.assertIn("(hours for invoicing)", result.output)

        # Worked more than planned, the total's share is 100% like in the web
        result = self.wb("reports", "planning-vs-logbook")
        self.assertRegex(result.output, r"Total .*3\.0 .*100%")

        # People without the reminder about breaks
        with override_settings(
            FEATURES=settings.FEATURES | {FEATURES.BREAKS_NAG: F.NEVER}
        ):
            result = self.wb("reports", "logging")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("3.0", result.output)

        # Nested objects which are null in some rows are no additional column
        factories.InvoiceFactory.create(
            status=Invoice.SENT, invoiced_on=in_days(-9), due_on=in_days(-1), subtotal=9
        )
        result = self.wb("reports", "open-items", "--csv")
        columns = result.output.splitlines()[0].split(",")
        self.assertIn("project.id", columns)
        self.assertNotIn("project", columns)

        # A total row with the users' target values weighted with their hours
        result = self.wb("reports", "hours-per-type")
        self.assertRegex(result.output, r"Total .*3\.0 .*100%.*\(100%\)")

        # Internal types with the same name
        with patch(
            "wb.reports.request",
            return_value={
                "users": [
                    {
                        "user": "ab",
                        "types": [
                            {"type": "Education", "hours": "3.1"},
                            {"type": "Education", "hours": "5.2"},
                        ],
                    }
                ]
            },
        ):
            result = self.wb("reports", "hours-per-type", "--csv")
        self.assertEqual(result.output.splitlines()[1], "ab,8.3")

        result = self.wb("reports", "hours-per-type", "--period", "nope")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("period", result.output)

    def test_squeeze_outreach(self):
        outreach = InternalType.objects.create(
            name="Outreach", percentage=10, is_outreach=True
        )
        factories.LoggedHoursFactory.create(
            service=factories.ServiceFactory.create(
                project=factories.ProjectFactory.create(
                    type=Project.INTERNAL, internal_type=outreach
                )
            ),
            rendered_by=self.user,
            hours=4,
        )
        deal = factories.DealFactory.create(
            owned_by=self.user, status=Deal.ACCEPTED, closed_on=dt.date.today()
        )
        deal.values.create(type=factories.ValueTypeFactory.create(), value=1000)
        deal.save()
        deal.contributions.create(user=self.user, weight=100)

        result = self.wb("reports", "squeeze", "--period", "this-month")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Outreach", result.output)
        self.assertIn("Accepted deals  1000.00", result.output)
        self.assertIn("Per hour        250.00", result.output)
        # Only the total, no figures per person
        self.assertEqual(result.output.count("Per hour"), 1)

    def test_write_config(self):
        """The configuration with the tokens is only readable by its owner,
        also while being written, and replaced atomically"""
        config = self.directory / "config" / "workbench.toml"
        replace = os.replace
        modes = []

        def checked_replace(src, dst):
            modes.append(os.stat(src).st_mode & 0o777)
            replace(src, dst)

        with (
            patch.object(wb.core, "CONFIG", config),
            patch.object(wb.core.os, "replace", checked_replace),
        ):
            wb.core.save_config("https://a.example.com", "secret")
            config.chmod(0o644)
            inode = config.stat().st_ino
            wb.core.save_config("https://b.example.com", "other")
        # Private before it becomes visible, replaced instead of overwritten
        self.assertEqual(modes, [0o600, 0o600])
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(config.stat().st_ino, inode)

        with (
            patch.object(wb.core, "CONFIG", config),
            patch.object(wb.core.os, "replace", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            wb.core.save_config("https://c.example.com", "third")
        # The old configuration is intact, no temporary files are left
        self.assertEqual(list(config.parent.iterdir()), [config])
        self.assertIn("b.example.com", config.read_text())
        self.assertNotIn("c.example.com", config.read_text())

    def test_announce_installation(self):
        """Commands say when they don't use the current installation"""
        result = self.wb("me")
        self.assertNotIn("Using http://testserver", result.output)

        wb.core.CONFIG.write_text(
            'current = "https://other.example.com"\n'
            '[installations."https://other.example.com"]\ntoken = "other"\n'
        )
        result = self.wb("me")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            result.output.count(
                "Using http://testserver (WORKBENCH_URL), not the current"
                " https://other.example.com."
            ),
            1,
        )
        # Not part of the data
        self.assertNotIn("Using", self.wb("me", "--json").stdout)

        result = self.wb("-i", "testserver", "me")
        self.assertIn("Using http://testserver (--installation)", result.output)

    def test_offer_guidelines(self):
        """Private offer guidelines come from a file configured per installation"""
        wb.core.CONFIG.write_text(
            'current = "http://testserver"\n'
            '[installations."http://testserver"]\ntoken = "secret"\n'
            '[installations."https://other.example.com"]\ntoken = "other"\n'
        )
        result = self.wb("offers", "guidelines")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("No offer guidelines configured", result.output)

        guidelines = self.directory / "Guidelines.md"
        result = self.wb("offers", "guidelines", "--set", guidelines)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("does not exist", result.output)

        guidelines.write_text("# Rules\n\nProject management is 25 %.\n")
        result = self.wb("offers", "guidelines", "--set", guidelines)
        self.assertEqual(result.exit_code, 0, result.output)
        config = wb.core.read_config()["installations"]
        self.assertEqual(
            config["http://testserver"]["offer_guidelines"], str(guidelines)
        )
        self.assertNotIn("offer_guidelines", config["https://other.example.com"])

        result = self.wb("offers", "guidelines")
        self.assertEqual(result.stdout, "# Rules\n\nProject management is 25 %.\n")
        self.assertIn(
            f"Offer guidelines for http://testserver from {guidelines}",
            result.stderr,
        )

        # Logging in again keeps the setting
        wb.core.save_config("http://testserver", "new", "write")
        config = wb.core.read_config()["installations"]["http://testserver"]
        self.assertEqual(config["offer_guidelines"], str(guidelines))
        self.assertEqual(config["token"], "new")

        guidelines.unlink()
        result = self.wb("offers", "guidelines")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("does not exist", result.output)

        result = self.wb("offers", "guidelines", "--clear")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertNotIn("offer_guidelines", wb.core.CONFIG.read_text())

        # --installation selects another installation for one command, it
        # takes precedence over WORKBENCH_URL
        guidelines.write_text("Other rules\n")
        result = self.wb("-i", "other", "offers", "guidelines", "--set", guidelines)
        self.assertEqual(result.exit_code, 0, result.output)
        config = wb.core.read_config()["installations"]
        self.assertEqual(
            config["https://other.example.com"]["offer_guidelines"], str(guidelines)
        )
        self.assertNotIn("offer_guidelines", config["http://testserver"])
        result = self.wb("--installation", "nope", "offers", "guidelines")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("No installations match 'nope'", result.output)

    def test_key_data_and_cash_data(self):
        project = factories.ProjectFactory.create(owned_by=self.user)
        factories.InvoiceFactory.create(project=project, customer=project.customer)
        result = self.wb("reports", "key-data", "--month", "2026-01")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Key data 2026-01", result.output)
        self.assertIn("Deals funnel", result.output)
        result = self.wb("reports", "key-data", "--month", "2026-01", "--json")
        self.assertIn('"month": "2026-01"', result.output)

        with override_settings(
            FEATURES={
                FEATURES.DEALS: F.NEVER,
                FEATURES.PRODUCTIVITY: F.NEVER,
            }
        ):
            result = self.wb("reports", "key-data", "--month", "2026-01")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Gross margin", result.output)
        self.assertNotIn("Squeeze", result.output)
        self.assertNotIn("Deals funnel", result.output)

        result = self.wb("reports", "cash-data", "--date", dt.date.today())
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Open invoices excl. tax", result.output)
        self.assertIn("Planned invoicing", result.output)
        result = self.wb("reports", "cash-data", "--json")
        self.assertIn('"open_invoices"', result.output)

    def test_working_time(self):
        factories.YearFactory.create(working_time_model=self.user.working_time_model)
        factories.EmploymentFactory.create(
            user=self.user, date_from=dt.date.today().replace(month=1, day=1)
        )
        result = self.wb("reports", "working-time")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("planned,", result.output)
        result = self.wb("reports", "working-time", "--weekly")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(monday().isoformat(), result.output)
        factories.AbsenceFactory.create(
            user=self.user,
            starts_on=dt.date.today().replace(month=12, day=31),
            days=Decimal("4.25"),
            is_vacation=True,
            reason=Absence.VACATION,
        )
        result = self.wb("reports", "working-time")
        self.assertIn("4.25", result.output)
        result = self.wb("reports", "working-time", "--all")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Other absences planned", result.output)
        self.assertIn(self.user.get_short_name(), result.output)

    def test_unauthorized(self):
        """Invalid tokens tell people to log in again"""
        result = self.wb("me", token="wb_nope")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("wb login", result.output)

    def test_log_hours(self):
        """Log, change and delete hours; warnings stop with their code"""
        service = factories.ServiceFactory.create(title="Design")
        log = ["hours", "create", service.pk, "1.5", "Wireframes"]

        result = self.wb(*log, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing changed: Logged (new)", result.output)
        self.assertFalse(LoggedHours.objects.exists())

        result = self.wb(*log)
        self.assertEqual(result.exit_code, 0, result.output)
        entry = LoggedHours.objects.get()
        self.assertIn(f"Logged {entry.pk} ", result.output)
        self.assertIn("ab 1.5h", result.output)
        self.assertEqual(entry.rendered_by, self.user)

        result = self.wb(*log)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning maybe-duplicate", result.output)
        result = self.wb(*log, "--ignore-warning", "maybe-duplicate")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(LoggedHours.objects.count(), 2)

        result = self.wb(
            "hours",
            "update",
            entry.pk,
            "--description",
            "-",
            "--hours-for-invoicing",
            "2",
            input="Wireframes and sketches",
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("1.5h → 2.0h", result.output)
        entry.refresh_from_db()
        self.assertEqual(entry.description, "Wireframes and sketches")
        result = self.wb("hours", "update", entry.pk, "--clear-hours-for-invoicing")
        self.assertEqual(result.exit_code, 0, result.output)
        entry.refresh_from_db()
        self.assertIsNone(entry.hours_for_invoicing)
        result = self.wb("hours", "update", entry.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Nothing to change.", result.output)

        result = self.wb("hours", "delete", entry.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted {entry.pk} ", result.output)
        self.assertFalse(LoggedHours.objects.filter(pk=entry.pk).exists())

    def test_log_costs(self):
        """Log, change and delete costs"""
        service = factories.ServiceFactory.create(title="Hosting")
        result = self.wb(
            "costs",
            "create",
            service.pk,
            "100",
            "Server",
            "--third-party-costs",
            "120",
            "--rendered-on",
            in_days(-1).isoformat(),
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning third-party-costs-higher", result.output)
        result = self.wb(
            "costs",
            "create",
            service.pk,
            "130",
            "Server",
            "--third-party-costs",
            "120",
            "--rendered-on",
            in_days(-1).isoformat(),
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("130.00 (third party 120.00)", result.output)
        entry = LoggedCost.objects.get()
        self.assertEqual(entry.rendered_on, in_days(-1))

        result = self.wb(
            "costs", "update", entry.pk, "--expenses", "--clear-third-party-costs"
        )
        self.assertEqual(result.exit_code, 1)
        self.assertIn("third_party_costs", result.output)
        result = self.wb("costs", "update", entry.pk, "--expenses")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("(expenses)", result.output)

        result = self.wb("costs", "delete", entry.pk, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(LoggedCost.objects.filter(pk=entry.pk).exists())
        result = self.wb("costs", "delete", entry.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertFalse(LoggedCost.objects.exists())

    def test_move_logbook_entries(self):
        """Hours and costs move to services of other projects one by one"""
        hours = factories.LoggedHoursFactory.create(
            rendered_by=self.user, created_by=self.user
        )
        cost = factories.LoggedCostFactory.create(created_by=self.user)
        target = factories.ServiceFactory.create(title="Support")

        result = self.wb("hours", "update", hours.pk, "--service", target.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"{target.project.code} Support ({target.pk})", result.output)
        hours.refresh_from_db()
        self.assertEqual(hours.service, target)

        result = self.wb("costs", "update", cost.pk, "--service", target.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        cost.refresh_from_db()
        self.assertEqual(cost.service, target)

    def test_move_service(self):
        """Services move to other projects, a flat rate is a warning"""
        service = factories.ServiceFactory.create(title="Support")
        other = factories.ProjectFactory.create(flat_rate=100)

        move = ["services", "move", service.pk, "--project", other.code]
        result = self.wb(*move)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("--ignore-warning new-project-has-flat-rate", result.output)

        ignore = ["--ignore-warning", "new-project-has-flat-rate"]
        result = self.wb(*move, *ignore, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing changed", result.output)
        service.refresh_from_db()
        self.assertNotEqual(service.project, other)

        result = self.wb(*move, *ignore)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(other.code, result.output)
        service.refresh_from_db()
        self.assertEqual(service.project, other)

    def test_move_logbook_entries_at_once(self):
        """Entries of a project move to another service of the project"""
        service = factories.ServiceFactory.create()
        target = factories.ServiceFactory.create(project=service.project, title="QA")
        first, second = factories.LoggedHoursFactory.create_batch(2, service=service)
        cost = factories.LoggedCostFactory.create(service=service)
        move = ["move", "--project", service.project_id, "--service", target.pk]

        result = self.wb(
            "hours", *move, "--entry", first.pk, "--entry", second.pk, "--dry-run"
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.output.count("Dry run, nothing changed: Moved "), 2)
        first.refresh_from_db()
        self.assertEqual(first.service, service)

        result = self.wb("hours", *move, "--entry", first.pk, "--entry", second.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"QA ({target.pk})", result.output)
        self.assertEqual(
            set(LoggedHours.objects.values_list("service", flat=True)), {target.pk}
        )

        result = self.wb("costs", *move, "--entry", cost.pk, "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)[0]["service_id"], target.pk)
        cost.refresh_from_db()
        self.assertEqual(cost.service, target)

    def test_logbook_update_help(self):
        """Only creating defaults the day and the person, updates don't"""
        for noun in ["hours", "costs", "breaks"]:
            with self.subTest(noun=noun):
                result = self.wb(noun, "create", "--help")
                self.assertIn("defaults to", result.output)
                result = self.wb(noun, "update", "--help")
                self.assertNotIn("defaults to", result.output)

    def test_breaks(self):
        """Log, list, change and delete breaks; only your own"""
        result = self.wb("breaks", "create", "12:00", "12:30", "Lunch", "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing changed: Logged (new)", result.output)
        self.assertFalse(Break.objects.exists())

        result = self.wb("breaks", "create", "12:00", "12:30", "Lunch")
        self.assertEqual(result.exit_code, 0, result.output)
        brk = Break.objects.get()
        self.assertEqual(brk.user, self.user)
        self.assertIn(f"Logged {brk.pk} ", result.output)
        self.assertIn("ab 12:00–12:30 (30 min) | Lunch", result.output)

        result = self.wb("breaks", "create", "12:00", "12:30", "Lunch")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("maybe-duplicate", result.output)
        result = self.wb(
            "breaks",
            *("create", "12:00", "12:30", "--ignore-warning", "maybe-duplicate"),
            "--dry-run",
        )
        self.assertEqual(result.exit_code, 0, result.output)

        result = self.wb("breaks", "create", "13:00", "12:00")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Breaks should end later than they begin.", result.output)

        other = factories.BreakFactory.create(description="Coffee")
        result = self.wb("breaks")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Lunch", result.output)
        self.assertNotIn("Coffee", result.output)
        result = self.wb("breaks", "search", "--period", "this-week")
        self.assertIn("Coffee", result.output)
        self.assertIn("Lunch", result.output)

        result = self.wb("breaks", "update", brk.pk, "--ends-at", "12:45")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("12:00–12:45 (45 min)", result.output)
        result = self.wb("breaks", "update", brk.pk)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Nothing to change.", result.output)
        result = self.wb("breaks", "update", other.pk, "--description", "Mine")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Cannot modify breaks of other users.", result.output)

        result = self.wb("breaks", "delete", brk.pk, "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        self.assertTrue(Break.objects.filter(pk=brk.pk).exists())
        result = self.wb("breaks", "delete", brk.pk)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(f"Deleted the break {brk.pk}.", result.output)
        self.assertFalse(Break.objects.filter(pk=brk.pk).exists())

    @travel("2026-11-27 12:00")
    def test_log_timestamps(self):
        """Slices are logged as hours or as a break with their code"""
        service = factories.ServiceFactory.create()
        for time in ["08:00", "09:00", "10:00"]:
            self.wb("timestamps", "stop", time)
        result = self.wb("hours", "create", service.pk, 1, "Work", "--timestamp", "T2")
        self.assertEqual(result.exit_code, 0, result.output)
        result = self.wb("breaks", "create", "10:00", "10:30", "--timestamp", "T3")
        self.assertEqual(result.exit_code, 0, result.output)
        hours, brk = LoggedHours.objects.get(), Break.objects.get()
        self.assertEqual(
            list(
                Timestamp.objects.order_by("created_at").values_list(
                    "logged_hours", "logged_break"
                )
            ),
            [(None, None), (hours.pk, None), (None, brk.pk)],
        )

    @travel("2026-11-27 12:00")  # Timestamps earlier today
    def test_timestamps(self):
        """Tasks are started and stopped like with the old tst command"""
        result = self.wb("timestamps", "start")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("T1: start at", result.output)
        result = self.wb("timestamps", "stop", "-5", "Wireframes", "review")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn(", Wireframes review", result.output)
        timestamp = Timestamp.objects.filter(user=self.user).first()
        self.assertEqual(timestamp.notes, "Wireframes review")
        self.assertEqual(timestamp.type, Timestamp.STOP)

        result = self.wb("timestamps", "list")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Wireframes review", result.output)
        self.assertIn("Log hours", result.output)
        self.assertIn("Logged this week: 0.0h", result.output)
        self.assertIn("Running since", result.output)

        result = self.wb("timestamps", "undo")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Deleted T2: start at", result.output)
        # The renumbered list
        self.assertIn("Wireframes review", result.output)
        result = self.wb("timestamps", "delete", "t1")
        self.assertIn("Deleted T1: stop at", result.output)
        self.assertFalse(Timestamp.objects.exists())
        result = self.wb("timestamps", "undo")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("There are no timestamps today", result.output)

    def test_timestamps_unknown_options(self):
        """Options aren't notes, e.g. --dry-run saved a timestamp"""
        for args in [["--dry-run", "Meeting"], ["Meeting", "--notes", "A"]]:
            for command in ["start", "stop"]:
                with self.subTest(command=command, args=args):
                    result = self.wb("timestamps", command, *args)
                    self.assertEqual(result.exit_code, 2)
                    self.assertIn("No such option", result.output)
        self.assertFalse(Timestamp.objects.exists())

    def test_timestamps_delete_dry_run(self):
        """Deleting and undoing timestamps show what they'd delete only"""
        self.wb("timestamps", "start")
        self.wb("timestamps", "stop")

        result = self.wb("timestamps", "undo", "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("T2: stop at", result.output)
        self.assertIn("Dry run, nothing has been deleted.", result.output)
        result = self.wb("timestamps", "delete", "T1", "--dry-run", "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)["code"], "T1")
        self.assertEqual(Timestamp.objects.count(), 2)

    def test_timestamps_split(self):
        """Slices are split into parts, a dry run shows them only"""
        nine = dt.datetime.combine(dt.date.today(), dt.time(9), tzinfo=dt.UTC)
        Timestamp.objects.create(user=self.user, type=Timestamp.START, created_at=nine)
        Timestamp.objects.create(
            user=self.user,
            type=Timestamp.STOP,
            created_at=nine + dt.timedelta(hours=1),
            notes="Work",
        )

        result = self.wb("ts", "split", "T2", "4", "--dry-run")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("T3: stop at", result.output)
        self.assertIn("(0.2h since", result.output)
        self.assertIn("Dry run, nothing has been split.", result.output)
        self.assertEqual(Timestamp.objects.count(), 2)

        result = self.wb("timestamps", "split", "t2", "3", "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            [part["slice"]["hours"] for part in json.loads(result.output)],
            ["0.3", "0.3", "0.4"],
        )
        self.assertEqual(Timestamp.objects.count(), 4)

        result = self.wb("timestamps", "split", "T4", "20")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("at most 4 parts", result.output)

        result = self.wb("timestamps", "split", "T4", "2")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("T5: stop at", result.output)
        self.assertIn("Timestamps ", result.output)  # The renumbered list
        self.assertEqual(Timestamp.objects.count(), 5)

    @travel("2026-11-27 12:00")  # Timestamps earlier today
    def test_timestamps_alias(self):
        """wb ts is an alias for wb timestamps, which lists today's
        timestamps without a command"""
        result = self.wb("ts", "start", "Wireframes")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("T1: start at", result.output)
        result = self.wb("ts")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Wireframes", result.output)
        self.assertIn("Running since", result.output)
        result = self.wb("timestamps")
        self.assertIn("Wireframes", result.output)

        result = self.wb("--help")
        self.assertIn("Aliases:\n  ts  timestamps", result.output)

        project = factories.ProjectFactory.create()
        result = self.wb("ts", "stop", "-p", str(project.pk), "+5", "Review")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("T2: stop at", result.output)
        self.assertIn(project.code, result.output)
        timestamp = Timestamp.objects.filter(user=self.user).first()
        self.assertEqual(timestamp.project, project)
        self.assertEqual(timestamp.notes, "Review")

    def test_bug_reports(self):
        """Crashes and server errors write a bug report people can send"""
        person = factories.PersonFactory.create()
        with patch.object(wb.contacts, "_echo_person", side_effect=KeyError("url")):
            result = self.wb("people", "show", person.pk, debug=False)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("wb crashed (KeyError: 'url')", result.output)
        [report] = (self.directory / "reports").iterdir()
        self.assertIn(str(report), result.output)
        content = report.read_text()
        self.assertIn(f"wb {wb.core.VERSION}", content)
        self.assertIn("Installation: http://testserver", content)
        self.assertIn(f"Command: wb people show {person.pk}", content)
        self.assertIn("Traceback", content)
        report.unlink()

        with (
            patch.object(wb.contacts, "_echo_person", side_effect=KeyError("url")),
            self.assertRaises(KeyError),
        ):
            self.wb("people", "show", person.pk)

        with patch.object(
            self.api_client,
            "get",
            return_value=types.SimpleNamespace(
                status_code=500, headers={}, content=b"Server Error (500)"
            ),
        ):
            result = self.wb("people", "show", person.pk, debug=False)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Workbench failed (500).", result.output)
        [report] = (self.directory / "reports").iterdir()
        self.assertIn(f"GET contacts/people/{person.pk}/", report.read_text())
        self.assertIn("Server Error (500)", report.read_text())

    def test_versions(self):
        """Outdated CLIs are told to upgrade, too old ones are rejected"""
        with patch.object(cli_version, "LATEST", "99.0.0"):
            result = self.wb("me")
        self.assertEqual(result.exit_code, 0)
        self.assertIn("wb 99.0.0 is available", result.output)
        self.assertIn(cli_version.UPGRADE, result.output)

        wb.core._check_version.cache_clear()
        with patch.object(cli_version, "LATEST", "0.0.1"):
            result = self.wb("me")
        self.assertEqual(result.exit_code, 0)
        self.assertIn("This Workbench is older than your wb", result.output)

        with patch.object(cli_version, "MINIMUM", (99, 0, 0)):
            result = self.wb("me")
        self.assertEqual(result.exit_code, 1)
        self.assertIn(cli_version.UPGRADE, result.output)

    def test_browser_login(self):
        """wb login authorizes the CLI in the browser"""
        browser = Client()
        browser.force_login(self.user)

        def open_browser(url):
            # The browser authorizes wb and posts the token to the local port.
            # Only the last step happens in a thread: The others need the
            # database connection of the test.
            url = urllib.parse.urlsplit(url)
            page = browser.post(f"{url.path}?{url.query}").content.decode()
            action = re.search(r'action="(http://127[^"]+)"', page).group(1)
            fields = dict(re.findall(r'name="(token|state)" value="([^"]+)"', page))
            threading.Thread(
                target=urllib.request.urlopen,
                args=[action, urllib.parse.urlencode(fields).encode()],
            ).start()

        class Thread:
            def __init__(self, *, target, args, daemon):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with (
            patch.object(wb.core.webbrowser, "open", open_browser),
            patch.object(wb.core, "threading", types.SimpleNamespace(Thread=Thread)),
        ):
            result = CliRunner().invoke(wb.cli, ["login", "http://testserver"])
            self.assertEqual(result.exit_code, 1)
            self.assertIn("--read", result.output)
            result = CliRunner().invoke(
                wb.cli, ["login", "http://testserver", "--read"]
            )
        self.assertEqual(result.exit_code, 0, result.output)

        config = wb.core.CONFIG.read_text()
        self.assertIn('current = "http://testserver"', config)
        # Expired tokens are replaced with the same access
        self.assertIn('access = "read"', config)
        token = re.search(r'token = "([^"]+)"', config).group(1)
        self.assertEqual(APIToken.objects.for_secret(token).user, self.user)

    def test_tokens_and_logout(self):
        """wb tokens lists and revokes tokens, wb logout revokes wb's own"""
        laptop, _secret = APIToken.create_for(
            user=self.user, title="Laptop", access="write"
        )
        result = self.wb("tokens")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Laptop", result.output)
        self.assertRegex(result.output, r"\*\d+ +Tests")

        current, secret = APIToken.create_for(
            user=self.user, title="Tests", access="write"
        )
        result = self.wb("tokens", "delete", current.pk, laptop.pk, token=secret)
        self.assertEqual(result.exit_code, 0, result.output)
        # The token wb uses goes last
        self.assertEqual(
            result.output,
            f"Revoked Laptop ({laptop.pk}).\n"
            f"Revoked Tests ({current.pk}). Logged out from http://testserver.\n",
        )
        self.assertFalse(
            APIToken.objects.filter(pk__in=[laptop.pk, current.pk]).exists()
        )
        self.assertNotIn("testserver", wb.core.CONFIG.read_text())

        _token, secret = APIToken.create_for(
            user=self.user, title="Agent", access="read"
        )
        result = self.wb("logout", token=secret)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Logged out from http://testserver.", result.output)
        self.assertFalse(APIToken.objects.filter(title="Agent").exists())
        self.assertNotIn("testserver", wb.core.CONFIG.read_text())

        # Unreachable: forgotten anyway, but the token is still valid
        token, secret = APIToken.create_for(
            user=self.user, title="Agent", access="read"
        )
        with patch.object(
            wb.core.requests,
            "request",
            side_effect=wb.core.requests.ConnectionError("Unreachable"),
        ):
            result = self.wb("logout", token=secret)
        self.assertEqual(result.exit_code, 1)
        self.assertIn("couldn't revoke the token", result.output)
        self.assertNotIn("testserver", wb.core.CONFIG.read_text())
        self.assertTrue(APIToken.objects.filter(pk=token.pk).exists())

    def test_auth_urls(self):
        """Installations are identified by the scheme and the host only"""
        _token, old = APIToken.create_for(user=self.user, title="Old", access="write")
        _token, new = APIToken.create_for(user=self.user, title="New", access="write")
        # Older versions stored the URL as given
        wb.core.CONFIG.write_text(f'url = "http://testserver/"\ntoken = "{old}"\n')

        result = CliRunner().invoke(
            wb.cli, ["login", "http://testserver", "--token"], input=new, env={}
        )
        self.assertEqual(result.exit_code, 0, result.output)
        result = CliRunner().invoke(wb.cli, ["auth", "list"], env={})
        self.assertEqual(result.output, "* http://testserver\n")

        # Pasted from the browser, or without the scheme
        for url in ["http://TestServer/accounts/login/?next=/", "other.example.com"]:
            result = CliRunner().invoke(
                wb.cli, ["login", url, "--token"], input=new, env={}
            )
            self.assertEqual(result.exit_code, 0, result.output)
        result = CliRunner().invoke(wb.cli, ["auth", "list"], env={})
        self.assertEqual(
            result.output, "  http://testserver\n* https://other.example.com\n"
        )

    def test_completion(self):
        """Shells complete commands and the installations to switch to"""
        result = CliRunner().invoke(wb.cli, ["completion", "bash"])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("_WB_COMPLETE=bash_complete", result.output)

        wb.core.CONFIG.write_text(
            'current = "https://a.example.com"\n'
            '[installations."https://a.example.com"]\ntoken = "a"\n'
            '[installations."https://b.example.org"]\ntoken = "b"\n'
        )

        def complete(args, incomplete):
            complete = get_completion_class("bash")(wb.cli, {}, "wb", "_WB_COMPLETE")
            return [item.value for item in complete.get_completions(args, incomplete)]

        self.assertIn("switch", complete(["auth"], ""))
        self.assertNotIn("services", complete(["offers"], ""))
        self.assertEqual(
            complete(["services"], ""),
            [
                "create",
                "delete",
                "merge",
                "move",
                "reassign-logbook",
                "reorder",
                "search",
                "types",
                "update",
            ],
        )
        self.assertIn("--clear-cost", complete(["services", "update"], "--"))
        # Host names only: bash splits words at the colon of https://
        self.assertEqual(
            complete(["auth", "switch"], ""), ["a.example.com", "b.example.org"]
        )
        self.assertEqual(complete(["auth", "switch"], "org"), ["b.example.org"])
        # Options are offered when there's nothing else to complete
        self.assertIn("--status", complete(["deals", "search"], ""))
        self.assertIn("--status", complete(["deals", "search", "relaunch"], ""))
        # but not where a value is expected
        self.assertEqual(complete(["deals", "search", "--customer"], ""), [])
        self.assertEqual(complete(["deals", "search", "--status"], "o"), ["open"])

    def test_completion_values(self):
        """Short names and teams are completed from the API, cached for a day"""
        _token, secret = APIToken.create_for(
            user=self.user, title="Tests", access="write"
        )
        factories.UserFactory.create(_short_name="abc")
        factories.TeamFactory.create(name="Design")
        wb.core.CONFIG.write_text(
            'current = "http://testserver"\n'
            f'[installations."http://testserver"]\ntoken = "{secret}"\n'
        )

        def complete(args, incomplete):
            complete = get_completion_class("bash")(wb.cli, {}, "wb", "_WB_COMPLETE")
            return [item.value for item in complete.get_completions(args, incomplete)]

        self.assertEqual(
            complete(["hours", "search", "--rendered-by"], "A"), ["ab", "abc"]
        )
        self.assertEqual(
            complete(["reports", "green-hours", "--team"], "d"), ["Design"]
        )

        # Cached
        factories.UserFactory.create(_short_name="abcd")
        self.assertEqual(
            complete(["deals", "search", "--owned-by"], "ab"), ["ab", "abc"]
        )
        for path in (self.directory / "cache").iterdir():
            path.unlink()
        self.assertIn("abcd", complete(["deals", "search", "--owned-by"], "ab"))

        # Nothing without access
        wb.core.CONFIG.write_text("")
        for path in (self.directory / "cache").iterdir():
            path.unlink()
        self.assertEqual(complete(["deals", "search", "--owned-by"], ""), [])

    def test_auth(self):
        """wb is logged in to several installations and switches between them"""
        _token, first = APIToken.create_for(
            user=self.user, title="First", access="write"
        )
        other = factories.UserFactory.create()
        _token, second = APIToken.create_for(user=other, title="Second", access="write")
        # The configuration of older versions
        wb.core.CONFIG.write_text(
            f'url = "http://first.example.com"\ntoken = "{first}"\n'
        )

        def run(*args, env=None, input=None):
            return CliRunner().invoke(wb.cli, args, env=env or {}, input=input)

        result = run("login", "http://second.example.com/", "--token", input=second)
        self.assertEqual(result.exit_code, 0, result.output)
        result = run("auth", "list")
        self.assertEqual(
            result.output,
            "  http://first.example.com\n* http://second.example.com\n",
        )
        self.assertIn(other.get_full_name(), run("me").output)

        result = run("auth", "switch", "example")
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Several installations match", result.output)
        self.assertEqual(
            run("auth", "switch", "first").output, "Using http://first.example.com\n"
        )
        self.assertIn(self.user.get_full_name(), run("me").output)

        # WORKBENCH_URL selects another installation for one command
        result = run("me", env={"WORKBENCH_URL": "http://second.example.com"})
        self.assertIn(other.get_full_name(), result.output)
        self.assertIn("* http://first.example.com", run("auth", "list").output)

    def test_skills(self):
        """Linking the skills into Claude Code's skills, replacing stale links
        and leaving directories of their own alone"""
        skills = self.directory / "claude" / "skills"
        ours = Path(wb.skills.__file__).parent
        skills.mkdir(parents=True)
        # Linked from an environment uv removed, a skill wb doesn't have
        # anymore, somebody's own skill and somebody's own directory
        gone = self.directory / "old" / "wb" / "skills"
        (skills / "workbench-contact").symlink_to(gone / "workbench-contact")
        (skills / "workbench-gone").symlink_to(gone / "workbench-gone")
        (skills / "mine").symlink_to(self.directory)
        (skills / "workbench-deals").mkdir()

        with patch.dict("os.environ", {"CLAUDE_CONFIG_DIR": str(skills.parent)}):
            result = self.wb("skills", "list")
            self.assertIn("workbench-offer", result.output)
            self.assertIn("not linked", result.output)
            self.assertIn("wb skills install", result.output)

            result = self.wb("skills", "install")
            self.assertIn("Linked workbench-offer.", result.output)
            self.assertIn("Linked workbench-contact.", result.output)
            self.assertIn("Removed workbench-gone.", result.output)
            self.assertIn("workbench-deals is a directory", result.output)
            self.assertEqual(
                (skills / "workbench-contact").readlink(), ours / "workbench-contact"
            )
            self.assertTrue((skills / "workbench-offer" / "SKILL.md").exists())
            self.assertFalse((skills / "workbench-gone").is_symlink())
            self.assertTrue((skills / "mine").is_symlink())

            # Nothing to do the second time
            result = self.wb("skills", "install")
            self.assertNotIn("Linked", result.output)

            data = json.loads(self.wb("skills", "list", "--json").output)
            states = {skill["name"]: skill["state"] for skill in data}
            self.assertEqual(states["workbench-offer"], "linked")
            self.assertEqual(states["workbench-deals"], "a directory of its own")

            self.wb("skills", "uninstall")
            self.assertEqual(
                sorted(path.name for path in skills.iterdir()),
                ["mine", "workbench-deals"],
            )
