import datetime as dt
import json

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.translation import gettext as _

from workbench.accounts.features import FEATURES, feature_required
from workbench.accounts.models import Team, User
from workbench.planning import reporting
from workbench.planning.api import project_planning_context
from workbench.planning.forms import PlannedWorkBatchForm
from workbench.planning.models import WEEKS_AHEAD, PlannedWork
from workbench.planning.xlsx import PlanningXLSXDocument
from workbench.projects.models import Campaign, Project
from workbench.tools.formats import hours, local_date_format
from workbench.tools.modals import modal_saved
from workbench.tools.validation import in_days, monday


planning_only = feature_required(FEATURES.PLANNING)


@planning_only
def project_planning(request, pk):
    instance = get_object_or_404(Project.objects.all(), pk=pk)
    return render(
        request,
        "planning/project_planning.html",
        {
            "object": instance,
            "project": instance,
            "planning_data": reporting.project_planning(instance),
        },
    )


@planning_only
def project_planning_import(request, pk):
    instance = get_object_or_404(
        Project.objects.select_related("customer", "owned_by"), pk=pk
    )
    context = project_planning_context(instance).model_dump(mode="json")
    schema = context.pop("import_schema")
    return render(
        request,
        "planning/planning_import.html",
        {
            "object": instance,
            "project": instance,
            "api_urls": {
                "import": reverse("api:planning_import", args=[instance.pk]),
                "planning": instance.urls["planning"],
            },
            # The titles of what the import changes and deletes
            "existing": {
                "changed": _("changed"),
                "milestones": {m.pk: str(m) for m in instance.milestones.all()},
                "planned_work": {
                    work.pk: f"{work.title} ({work.user.get_short_name()},"
                    f" {local_date_format(work.weeks[0])} –"
                    f" {local_date_format(work.weeks[-1] + dt.timedelta(days=6))},"
                    f" {hours(work.planned_hours)})"
                    for work in instance.planned_work.select_related("user")
                },
            },
            "prompt": render_to_string(
                "planning/planning_import_prompt.txt",
                {
                    "project": instance,
                    "today": dt.date.today(),
                    "context_json": json.dumps(context, indent=1, ensure_ascii=False),
                    "schema_json": json.dumps(schema, indent=1, ensure_ascii=False),
                },
            ),
        },
    )


def _ahead():
    """From two weeks ago as far ahead as work may be planned"""
    return [in_days(-14), monday() + dt.timedelta(days=7 * WEEKS_AHEAD + 6)]


@planning_only
def user_planning(request, pk, *, retro=False):
    instance = get_object_or_404(User, pk=pk)
    date_range = [in_days(-180), in_days(14)] if retro else _ahead()

    return render(
        request,
        "planning/user_planning.html",
        {
            "object": instance,
            "user": instance,
            "planning_data": reporting.user_planning(instance, date_range),
        },
    )


@planning_only
def team_planning(request, pk, *, retro=False):
    instance = get_object_or_404(Team.objects.all(), pk=pk)
    date_range = [in_days(-180), in_days(14)] if retro else _ahead()

    return render(
        request,
        "planning/team_planning.html",
        {
            "object": instance,
            "team": instance,
            "retro": retro,
            "planning_data": reporting.team_planning(instance, date_range),
        },
    )


@planning_only
def campaign_planning(request, pk):
    instance = get_object_or_404(Campaign.objects.all(), pk=pk)
    return render(
        request,
        "planning/campaign_planning.html",
        {
            "object": instance,
            "campaign": instance,
            "planning_data": reporting.campaign_planning(instance),
        },
    )


@planning_only
def planning_batch_update(request, *, pk):
    form = PlannedWorkBatchForm(
        data=request.POST if request.method == "POST" else None,
        request=request,
        work=PlannedWork.objects.filter(project=pk),
    )
    if form.is_valid():
        form.process()
        return modal_saved()
    return render(request, "planning/batch_update.html", {"form": form})


@planning_only
def project_planning_gantt_xlsx(request, pk):
    project = get_object_or_404(Project.objects.all(), pk=pk)

    # For customers without hours and people, see gantt_chart()
    customer = bool(request.GET.get("customer"))
    doc = PlanningXLSXDocument()
    if not doc.gantt_chart(project, customer=customer):
        messages.info(
            request,
            _("This project has no milestones to export.")
            if customer and not project.milestones.exists()
            else _("This project has no planned work to export."),
        )
        return redirect(project.urls["planning"])

    if customer:
        return doc.to_response(f"planning-{project.title}.xlsx")
    return doc.to_response(f"gantt-{project.title}-{project.pk}.xlsx")
