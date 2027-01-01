import datetime as dt
from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from ninja import Field, Query, Router, Schema
from ninja.errors import ValidationError

from workbench.accounts.api_auth import user_auth
from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.api_keys import OfferStatus, key
from workbench.awt.models import Absence
from workbench.offers.models import Offer
from workbench.planning.forms import (
    MILESTONE_COLORS,
    ExternalWorkForm,
    MilestoneForm,
    PlannedWorkBatchForm,
    past_weeks_message,
    work_after_milestone_warning,
)
from workbench.planning.models import (
    WEEKS_AHEAD,
    ExternalWork,
    Milestone,
    PlannedWork,
    emptied_milestones,
    future_weeks_on_closed_project,
    logging_until_warning,
    outside_employment_message,
    weeks_outside_employment,
)
from workbench.planning.reporting import Planning
from workbench.planning.schemas import (
    PlannedWorkIn,
    PlannedWorkPatch,
    PlanningImport,
    planning_import_schema,
)
from workbench.projects.api import ProjectSummary, project_summary
from workbench.projects.models import Project
from workbench.services.models import ServiceType
from workbench.tools.api import (
    IGNORE_WARNINGS,
    DateRangeFilter,
    DryRun,
    Hours,
    InputSchema,
    Number,
    ProjectID,
    UsersFilter,
    active_user,
    check_allow_delete,
    date_range,
    delete_with_form,
    filter_users,
    full_clean,
    object_pk,
    patch_with_form,
    validate_form,
    without_query,
)
from workbench.tools.formats import Z1, local_date_format
from workbench.tools.validation import monday


EXPORT_MAX_DAYS = 3653  # Ten years


def _check_export_period(period, *, whole=None):
    """Every week is listed, with the capacity of every user; ``whole`` is the
    filter whose whole planning is exported"""
    if (period[1] - period[0]).days > EXPORT_MAX_DAYS:
        raise ValidationError([
            {
                "loc": ["query", whole],
                "msg": _(
                    "The planning starts on %(since)s and ends on %(until)s, the"
                    " period may cover at most ten years. Check the dates of the"
                    " milestones and the work, or pass a period."
                )
                % {
                    "since": local_date_format(period[0]),
                    "until": local_date_format(period[1]),
                },
            }
            if whole
            else {
                "loc": ["query", "until"],
                "msg": _("The period may cover at most ten years."),
            }
        ])


router = Router(auth=user_auth(feature=FEATURES.PLANNING), tags=["planning"])


class PlanningProjectOut(Schema):
    id: int
    code: str
    title: str
    description: str
    customer: str
    owned_by: str | None


class PlanningServiceOut(Schema):
    title: str
    description: str
    effort_type: str
    service_hours: Decimal
    is_optional: bool


class PlanningOfferOut(Schema):
    code: str
    title: str
    description: str
    status: OfferStatus
    services: list[PlanningServiceOut]


class PlanningUserOut(Schema):
    short_name: str
    planning_hours_per_day: Decimal
    free_hours: dict[str, Hours] = Field(
        description="Hours free per week (by its Monday): the employment and"
        " holidays less absences and all planned work, also this project's;"
        " negative if overbooked"
    )


class MilestoneOut(Schema):
    id: int
    title: str
    date: dt.date
    phase_starts_on: dt.date | None
    estimated_total_hours: Decimal
    color: str = Field(
        description="Color of its planned work, empty for the service type's."
    )


class PlannedWorkOut(Schema):
    id: int
    title: str
    user: str | None
    service_type: str | None
    offer: str | None
    milestone: int | None
    weeks: list[dt.date]
    planned_hours: Decimal
    hours_per_week: Decimal | None = Field(
        description="Hours per week when they're fixed, the total"
        " (planned_hours) follows the weeks; null when the total is fixed."
    )
    is_provisional: bool
    notes: str


class PlanningExternalWorkOut(Schema):
    id: int
    title: str
    provided_by: str = Field(description="Name of the organization.")
    service_type: str | None
    milestone: int | None
    weeks: list[dt.date]
    notes: str


class PlanningAbsenceOut(Schema):
    user: str
    starts_on: dt.date
    ends_on: dt.date | None
    days: Decimal


class PlanningContext(Schema):
    project: PlanningProjectOut
    offers: list[PlanningOfferOut]
    users: list[PlanningUserOut]
    service_types: list[str]
    milestones: list[MilestoneOut]
    planned_work: list[PlannedWorkOut]
    external_work: list[PlanningExternalWorkOut]
    absences: list[PlanningAbsenceOut]
    import_schema: dict


def plannable_users():
    """Active users by short name

    The planning context is sent to LLMs, so it identifies people only by
    their short name, not by their email address or full name."""
    return {
        user._short_name: user
        for user in User.objects
        .filter(is_active=True)
        .exclude(_short_name="")
        .order_by("_short_name")
    }


def _free_hours(project, users, milestones):
    """The free hours of the users per week (by its Monday as ISO date), from
    this week for half a year or until the last milestone or planned week of
    the project, at most as far as work may be planned (``WEEKS_AHEAD``)"""
    first = monday()
    last = max([
        first + dt.timedelta(days=7 * 25),
        *(monday(milestone.date) for milestone in milestones),
        *(week for pw in project.planned_work.all() for week in pw.weeks),
    ])
    last = min(last, first + dt.timedelta(days=7 * WEEKS_AHEAD))
    weeks = [
        first + dt.timedelta(days=7 * index)
        for index in range((last - first).days // 7 + 1)
    ]
    people = sorted(users.values())
    if not people:
        return {}
    rows = Planning(weeks=weeks, users=people).capacity()["by_user"]
    return {
        user.pk: {
            week.isoformat(): hours
            for week, hours in zip(weeks, row["capacity"], strict=True)
        }
        for user, row in zip(people, rows, strict=True)
    }


def project_planning_context(project):
    """Everything needed to plan the project, and the schema of the import"""
    offers = (
        project.offers
        .exclude(status__in=Offer.NOT_PURSUED)
        .select_related("project")
        .prefetch_related("services")
    )
    users = plannable_users()
    short_names = {user.pk: short_name for short_name, user in users.items()}
    service_types = list(ServiceType.objects.values_list("title", flat=True))
    today = dt.date.today()
    absences = (
        Absence.objects
        .filter(
            user__in=users.values(),
            starts_on__lte=monday(today) + dt.timedelta(days=7 * WEEKS_AHEAD + 6),
        )
        .exclude(reason=Absence.CORRECTION)
        .exclude(ends_on__lt=monday(today))
        .exclude(ends_on__isnull=True, starts_on__lt=monday(today))
        .order_by("starts_on")
    )

    milestones = list(project.milestones.all())
    free_hours = _free_hours(project, users, milestones)

    planned_work = [
        {
            "id": pw.id,
            "title": pw.title,
            # Also users who left, sending it back unchanged works
            "user": pw.user._short_name or None,
            "service_type": pw.service_type.title if pw.service_type else None,
            "offer": pw.offer.code if pw.offer else None,
            "milestone": pw.milestone_id,
            "weeks": sorted(pw.weeks),
            "planned_hours": pw.planned_hours,
            "hours_per_week": pw.hours_per_week,
            "is_provisional": pw.is_provisional,
            "notes": pw.notes,
        }
        for pw in project.planned_work.select_related(
            "service_type", "offer__project", "user"
        )
    ]
    # Existing work may name users who left and declined offers, sending it
    # back unchanged works and the schema allows it (structured output)
    existing = {
        field: [pw[field] for pw in planned_work if pw[field] is not None]
        for field in ["user", "service_type", "offer"]
    }

    return PlanningContext.model_validate({
        "project": {
            "id": project.id,
            "code": project.code,
            "title": project.title,
            "description": project.description,
            "customer": project.customer.name,
            "owned_by": short_names.get(project.owned_by_id),
        },
        "offers": [
            {
                "code": offer.code,
                "title": offer.title,
                "description": offer.description,
                "status": key("offer_status", offer.status),
                "services": list(offer.services.all()),
            }
            for offer in offers
        ],
        "users": [
            {
                "short_name": short_name,
                "planning_hours_per_day": user.planning_hours_per_day,
                "free_hours": free_hours[user.pk],
            }
            for short_name, user in users.items()
        ],
        "service_types": service_types,
        "milestones": milestones,
        "planned_work": planned_work,
        "external_work": [
            {
                "id": ew.id,
                "title": ew.title,
                "provided_by": ew.provided_by.name,
                "service_type": ew.service_type.title if ew.service_type else None,
                "milestone": ew.milestone_id,
                "weeks": sorted(ew.weeks),
                "notes": ew.notes,
            }
            for ew in project.external_work.select_related(
                "provided_by", "service_type"
            )
        ],
        "absences": [
            {
                "user": short_names[absence.user_id],
                "starts_on": absence.starts_on,
                "ends_on": absence.ends_on,
                "days": absence.days,
            }
            for absence in absences
        ],
        "import_schema": planning_import_schema(
            users=list(dict.fromkeys([*users, *existing["user"]])),
            service_types=list(
                dict.fromkeys([*service_types, *existing["service_type"]])
            ),
            offers=list(
                dict.fromkeys([
                    *(offer.code for offer in offers),
                    *existing["offer"],
                ])
            ),
        ),
    })


@router.get("/projects/{project_id}/planning/context/", response=PlanningContext)
def planning_context(request, project_id: int):
    return project_planning_context(
        get_object_or_404(
            Project.objects.select_related("customer", "owned_by"), pk=project_id
        )
    )


class ImportedMilestone(Schema):
    id: int | None
    title: str
    date: dt.date
    phase_starts_on: dt.date | None
    estimated_total_hours: Decimal
    color: str = Field(
        description="Color of its planned work, empty for the service type's."
    )


class ImportedPlannedWork(Schema):
    id: int | None
    title: str
    user: str
    service_type: str | None
    offer: str | None
    milestone: str | None = Field(description="Title of the milestone.")
    milestone_id: int | None
    weeks: list[dt.date]
    planned_hours: Decimal
    hours_per_week: Decimal | None = Field(
        description="Hours per week when they're fixed, the total"
        " (planned_hours) follows the weeks; null when the total is fixed."
    )
    is_provisional: bool


class ImportedExternalWork(Schema):
    id: int | None
    title: str
    provided_by: str = Field(description="Name of the organization.")
    provided_by_id: int
    service_type: str | None
    milestone: str | None = Field(description="Title of the milestone.")
    milestone_id: int | None
    weeks: list[dt.date]
    notes: str


class ImportWarning(Schema):
    loc: list[str | int]
    msg: str


class ImportResult(Schema):
    milestones: list[ImportedMilestone]
    planned_work: list[ImportedPlannedWork]
    external_work: list[ImportedExternalWork] = []
    deleted_milestones: list[int] = []
    deleted_planned_work: list[int] = []
    deleted_external_work: list[int] = []
    warnings: list[ImportWarning]


def _hours(value):
    """Not rounded: more decimal places are refused by the validation"""
    return Decimal(str(value))


def _lookups(project):
    """What planned work of the project may refer to"""
    return {
        "users": {
            short_name.casefold(): user
            for short_name, user in plannable_users().items()
        },
        "service_types": {st.title: st for st in ServiceType.objects.all()},
        # Declined offers are a warning, like in the form
        "offers": {
            offer.code: offer for offer in project.offers.select_related("project")
        },
        "milestones": (milestones := {m.pk: m for m in project.milestones.all()}),
        # The import may move milestones, their work warns again
        "milestone_dates": {pk: m.date for pk, m in milestones.items()},
    }


# Fields of planned work which can be left out but not set to null
NOT_NULL = {
    "title",
    "user",
    "weeks",
    "planned_hours",
    "is_provisional",
    "notes",
}


def _apply_hours(pw, values, *, old_hours, old_weeks, loc, errors):
    """Either the total or the hours per week (the total follows the weeks
    then, ``PlannedWork.planned_hours``). The total as output (the stored or
    the computed one) sent back with the hours per week, or alone with the
    same weeks, is unchanged."""
    total = _hours(values["planned_hours"]) if values.get("planned_hours") else None
    if values.get("hours_per_week") is not None:
        pw.hours_per_week = _hours(values["hours_per_week"])
        pw.total_hours = None
        if total is not None and total not in {old_hours, pw.planned_hours}:
            errors.append({
                "loc": [*loc, "planned_hours"],
                "msg": _("Enter either total hours or hours per week."),
            })
    elif total is not None:
        # Sending back the computed total unchanged keeps the hours per week
        if (
            "hours_per_week" in values
            or pw.hours_per_week is None
            or total != old_hours
            or pw.weeks != old_weeks
        ):
            pw.planned_hours = total
    elif "hours_per_week" in values and pw.hours_per_week is not None:
        # null alone is ambiguous with other weeks (the total before or
        # after?), the total is required
        errors.append({
            "loc": [*loc, "hours_per_week"],
            "msg": _("Enter either total hours or hours per week."),
        })


def _apply_planned_work(  # noqa: C901
    pw, values, lookups, *, new_milestones, loc, errors, ignore_warnings
):
    """Set the given fields of planned work, shared by the import and the
    endpoints changing single planned work

    Like ``PlannedWorkForm``: a service type is required (only work which
    never had one may keep none, e.g. when sending back the context), and
    declined offers are a warning which is an error unless ignored."""
    old_user_id, old_weeks, old_milestone_id, old_hours = (
        (pw.user_id, list(pw.weeks), pw.milestone_id, pw.planned_hours)
        if pw.pk
        else (None, None, None, None)
    )
    if (
        "user" in values
        and values["user"] is None
        and pw.pk
        and not pw.user._short_name
    ):
        # The context has null for users without a short name (people are
        # only identified by their short name), sending it back is unchanged
        values = {key: value for key, value in values.items() if key != "user"}
    for field in [field for field in values if field in NOT_NULL]:
        if values[field] is None:
            errors.append({
                "loc": [*loc, field],
                "msg": _("This field cannot be null."),
                "code": "null",
            })
            values = {key: value for key, value in values.items() if key != field}
    for field in ["title", "notes", "is_provisional"]:
        if field in values:
            setattr(pw, field, values[field])
    if "weeks" in values:
        weeks = sorted({monday(week) for week in values["weeks"]})
        if pw.project_id and future_weeks_on_closed_project(
            pw.project, pw.weeks or [], weeks
        ):
            errors.append({
                "loc": [*loc, "weeks"],
                "msg": _("The project is closed."),
            })
        if (
            pw.project_id
            and "weeks-after-logging-until" not in ignore_warnings
            and (warning := logging_until_warning(pw.project, pw.weeks or [], weeks))
        ):
            errors.append({
                "loc": [*loc, "weeks"],
                "msg": warning,
                "code": "weeks-after-logging-until",
            })
        pw.weeks = weeks
    _apply_hours(
        pw, values, old_hours=old_hours, old_weeks=old_weeks, loc=loc, errors=errors
    )

    if "user" in values:
        if pw.pk and values["user"].casefold() in {
            pw.user._short_name.casefold(),
            # Anonymized users, as output
            pw.user.get_short_name().casefold(),
        }:
            pass  # Unchanged, also users who left
        elif user := lookups["users"].get(values["user"].casefold()):
            pw.user = user
        else:
            errors.append({
                "loc": [*loc, "user"],
                "msg": _("Unknown or inactive user %r.") % values["user"],
            })

    if (
        pw.pk
        and pw.user_id != old_user_id
        and pw.weeks
        and min(pw.weeks) < monday()
        and "past-weeks" not in ignore_warnings
    ):
        errors.append({
            "loc": [*loc, "user"],
            "msg": past_weeks_message([pw]),
            "code": "past-weeks",
        })

    if (
        (pw.user_id != old_user_id or pw.weeks != old_weeks)
        and pw.user_id
        and "weeks-outside-employment" not in ignore_warnings
        and (outside := weeks_outside_employment(pw.user, pw.weeks or []))
    ):
        errors.append({
            "loc": [*loc, "weeks"],
            "msg": outside_employment_message(pw.user, outside),
            "code": "weeks-outside-employment",
        })

    if "service_type" in values:
        if values["service_type"] is None:
            if not pw.pk or pw.service_type:
                errors.append({
                    "loc": [*loc, "service_type"],
                    "msg": _("This field is required."),
                })
        elif service_type := lookups["service_types"].get(values["service_type"]):
            pw.service_type = service_type
        else:
            errors.append({
                "loc": [*loc, "service_type"],
                "msg": _("Unknown service type %r.") % values["service_type"],
            })

    if "offer" in values:
        if values["offer"] is None:
            pw.offer = None
        elif pw.offer and values["offer"] == pw.offer.code:
            pass  # Unchanged, also offers which have been declined since
        elif offer := lookups["offers"].get(values["offer"]):
            pw.offer = offer
            if offer.is_declined and "offer-is-declined" not in ignore_warnings:
                errors.append({
                    "loc": [*loc, "offer"],
                    "msg": _("The selected offer is declined."),
                    "code": "offer-is-declined",
                })
        else:
            errors.append({
                "loc": [*loc, "offer"],
                "msg": _("Unknown offer %r.") % values["offer"],
            })

    if "milestone" in values:
        key = values["milestone"]
        if key is None:
            pw.milestone = None
        elif milestone := (
            new_milestones.get(key)
            if isinstance(key, str)
            else lookups["milestones"].get(key)
        ):
            pw.milestone = milestone
        else:
            errors.append({
                "loc": [*loc, "milestone"],
                "msg": _("Unknown milestone %r.") % key,
            })

    # Like the form, but only when the weeks, the milestone or its date (the
    # import may move it) change, so that sending back unchanged work isn't
    # blocked
    milestone = lookups["milestones"].get(pw.milestone_id) or pw.milestone
    if (
        milestone
        and pw.weeks
        and "weeks-after-milestone" not in ignore_warnings
        and (
            pw.weeks != old_weeks
            or pw.milestone_id != old_milestone_id
            or not milestone.pk
            or milestone.date != lookups["milestone_dates"].get(milestone.pk)
        )
        and (after := [w for w in pw.weeks if w >= monday(milestone.date)])
    ):
        errors.append({
            "loc": [*loc, "weeks"],
            "msg": _(
                "Work is planned in or after the week of the"
                " milestone %(milestone)r: %(weeks)s"
            )
            % {
                "milestone": milestone.title,
                "weeks": ", ".join(week.isoformat() for week in after),
            },
            "code": "weeks-after-milestone",
        })

    clean_errors = []
    full_clean(
        pw,
        loc,
        clean_errors,
        exclude=["user", "service_type", "offer", "milestone", "created_by"],
    )
    # The API calls the total planned_hours
    errors.extend(
        error
        | {
            "loc": [
                "planned_hours" if part == "total_hours" else part
                for part in error["loc"]
            ]
        }
        for error in clean_errors
    )


def _import_result(
    *, milestones=(), planned_work=(), external_work=(), warnings=(), **deleted
):
    return {
        "milestones": [
            {
                "id": milestone.pk,
                "title": milestone.title,
                "date": milestone.date,
                "phase_starts_on": milestone.phase_starts_on,
                "estimated_total_hours": milestone.estimated_total_hours,
                "color": milestone.color,
            }
            for milestone in milestones
        ],
        "planned_work": [
            {
                "id": pw.pk,
                "title": pw.title,
                "user": pw.user.get_short_name(),
                "service_type": pw.service_type.title if pw.service_type else None,
                "offer": pw.offer.code if pw.offer else None,
                "milestone": pw.milestone.title if pw.milestone else None,
                "milestone_id": pw.milestone.pk if pw.milestone else None,
                "weeks": sorted(pw.weeks),
                "planned_hours": pw.planned_hours,
                "hours_per_week": pw.hours_per_week,
                "is_provisional": pw.is_provisional,
            }
            for pw in planned_work
        ],
        "external_work": [
            {
                "id": ew.pk,
                "title": ew.title,
                "provided_by": ew.provided_by.name,
                "provided_by_id": ew.provided_by_id,
                "service_type": ew.service_type.title if ew.service_type else None,
                "milestone": ew.milestone.title if ew.milestone else None,
                "milestone_id": ew.milestone_id,
                "weeks": sorted(ew.weeks),
                "notes": ew.notes,
            }
            for ew in external_work
        ],
        "warnings": list(warnings),
        **deleted,
    }


def _existing(objects, ids, loc, errors, what):
    """The objects of the project with the given IDs"""
    found = []
    for index, pk in enumerate(ids):
        if pk in ids[:index]:
            errors.append({
                "loc": [*loc, index],
                "msg": _("%(what)s %(id)s is listed twice.")
                % {"what": capfirst(what), "id": pk},
            })
        elif pk in objects:
            found.append(objects[pk])
        else:
            errors.append({
                "loc": [*loc, index],
                "msg": _("%(what)s %(id)s doesn't belong to this project.")
                % {"what": capfirst(what), "id": pk},
            })
    return found


@router.post("/projects/{project_id}/planning/import/", response=ImportResult)
def planning_import(  # noqa: C901
    request,
    project_id: int,
    data: PlanningImport,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Add, update and delete milestones and planned work of the project

    Entries with an ``id`` update existing ones (only the given fields),
    entries without add new ones. Nothing is deleted unless listed in
    ``delete_milestones`` or ``delete_planned_work``. Nothing is saved if
    anything is invalid or with ``dry_run``. Moving a milestone before its
    work which the import doesn't list warns (``work-after-milestone``)."""
    project = get_object_or_404(Project, pk=project_id)
    lookups = _lookups(project)
    existing_work = {pw.pk: pw for pw in project.planned_work.all()}
    errors = []
    if project.closed_on and any(
        item.id is None for item in [*data.milestones, *data.planned_work]
    ):
        errors.append({
            "loc": ["path", "project_id"],
            "msg": _("The project is closed."),
        })

    milestones = []
    milestone_item_locs = []
    new_milestones = {}
    for index, item in enumerate(data.milestones):
        loc = ["body", "data", "milestones", index]
        if item.id is not None:
            if not (milestone := lookups["milestones"].get(item.id)):
                errors.append({
                    "loc": [*loc, "id"],
                    "msg": _("Unknown milestone %r.") % item.id,
                })
                continue
            if milestone in milestones:
                errors.append({
                    "loc": [*loc, "id"],
                    "msg": _("Milestone %r is listed twice.") % item.id,
                })
                continue
        else:
            milestone = Milestone(project=project)
        if item.key is not None:
            if item.key in new_milestones:
                errors.append({
                    "loc": [*loc, "key"],
                    "msg": _("Duplicate milestone key %r.") % item.key,
                })
            new_milestones[item.key] = milestone
        # Existing milestones keep the fields which aren't given
        if "title" in item.model_fields_set:
            milestone.title = item.title
        if "date" in item.model_fields_set:
            milestone.date = item.date
        if item.id is None or "phase_starts_on" in item.model_fields_set:
            milestone.phase_starts_on = item.phase_starts_on
        if item.id is None or "estimated_total_hours" in item.model_fields_set:
            milestone.estimated_total_hours = _hours(item.estimated_total_hours)
        # Like MilestoneForm: the palette, colors of before it stay
        if item.id is None or "color" in item.model_fields_set:
            color = item.color.lower()
            if color in {"", milestone.color.lower()} | dict(MILESTONE_COLORS).keys():
                milestone.color = color
            else:
                errors.append({
                    "loc": [*loc, "color"],
                    "msg": _(
                        "Select a valid choice. %(value)s is not one of the"
                        " available choices."
                    )
                    % {"value": item.color},
                })
        full_clean(milestone, loc, errors)
        milestones.append(milestone)
        milestone_item_locs.append((milestone, loc))

    planned_work = []
    milestone_locs = {}
    for index, item in enumerate(data.planned_work):
        loc = ["body", "data", "planned_work", index]
        if item.id is not None:
            if not (pw := existing_work.get(item.id)):
                errors.append({
                    "loc": [*loc, "id"],
                    "msg": _("Unknown planned work %r.") % item.id,
                })
                continue
            # The last entry would win silently
            if pw in planned_work:
                errors.append({
                    "loc": [*loc, "id"],
                    "msg": _("Planned work %r is listed twice.") % item.id,
                })
                continue
            values = item.model_dump(exclude={"id"}, exclude_unset=True)
        else:
            pw = PlannedWork(project=project, created_by=request.user)
            # Either the total or the hours per week
            hours = {"planned_hours", "hours_per_week"} - item.model_fields_set
            values = item.model_dump(exclude={"id", *hours})
            if not {"planned_hours", "hours_per_week"} - hours:
                errors.append({
                    "loc": [*loc, "planned_hours"],
                    "msg": _("Enter either total hours or hours per week."),
                })
        _apply_planned_work(
            pw,
            values,
            lookups,
            new_milestones=new_milestones,
            loc=loc,
            errors=errors,
            ignore_warnings=ignore_warnings,
        )
        planned_work.append(pw)
        if "milestone" in item.model_fields_set:
            milestone_locs[id(pw)] = [*loc, "milestone"]

    delete_milestones = _existing(
        lookups["milestones"],
        data.delete_milestones,
        ["body", "data", "delete_milestones"],
        errors,
        _("milestone"),
    )
    delete_work = _existing(
        existing_work,
        data.delete_planned_work,
        ["body", "data", "delete_planned_work"],
        errors,
        _("planned work"),
    )
    # The deletion would win silently
    for field, existing, deleted in [
        ("delete_milestones", milestones, delete_milestones),
        ("delete_planned_work", planned_work, delete_work),
    ]:
        changed = {obj.pk for obj in existing if obj.pk}
        known = {obj.pk for obj in deleted}
        for index, item_id in enumerate(getattr(data, field)):
            if item_id in changed and item_id in known:
                errors.append({
                    "loc": ["body", "data", field, index],
                    "msg": _("%r is changed and deleted in the same import.") % item_id,
                })
    # Moving milestones before their work which the import doesn't list
    # (the listed work is checked with weeks-after-milestone) warns like the
    # milestone's form, only when the date changes
    listed = {pw.pk for pw in [*planned_work, *delete_work] if pw.pk}
    for milestone, loc in milestone_item_locs:
        if (
            milestone.pk
            and "work-after-milestone" not in ignore_warnings
            and milestone.date != lookups["milestone_dates"].get(milestone.pk)
            and (
                warning := work_after_milestone_warning(
                    milestone, milestone.date, exclude_planned_work=listed
                )
            )
        ):
            errors.append({
                "loc": [*loc, "date"],
                "msg": warning,
                "code": "work-after-milestone",
            })
    # Deleting would silently remove the milestone of the work again
    deleted_ids = {milestone.pk for milestone in delete_milestones}
    for pw in planned_work:
        if id(pw) in milestone_locs and pw.milestone_id in deleted_ids:
            errors.append({
                "loc": milestone_locs[id(pw)],
                "msg": _("This milestone is being deleted."),
            })

    if errors:
        raise ValidationError(errors)

    # Listed work whose milestone isn't mentioned stays without it
    for pw in planned_work:
        if pw.milestone_id in deleted_ids:
            pw.milestone = None

    # Future milestones left without work are deleted too; the import's own
    # changes count: work it moves away, work it moves onto them
    filled = {pw.milestone_id for pw in planned_work}
    emptied = [
        pk
        for pk in emptied_milestones(
            {pw.milestone_id for pw in delete_work}
            - {milestone.pk for milestone in milestones},
            deleted_work=[
                *(pw.pk for pw in delete_work),
                *(pw.pk for pw in planned_work if pw.pk),
            ],
        ).values_list("pk", flat=True)
        if pk not in filled
    ]
    if not dry_run:
        with transaction.atomic():
            for milestone in milestones:
                milestone.save()
            for pw in planned_work:
                pw.save()
            # Milestones of this import stay, also without work
            PlannedWork.objects.filter(pk__in=[pw.pk for pw in delete_work]).delete()
            Milestone.objects.filter(pk__in=emptied).delete()
            for milestone in delete_milestones:
                milestone.delete()

    return _import_result(
        milestones=milestones,
        planned_work=planned_work,
        deleted_milestones=sorted({*data.delete_milestones, *emptied}),
        deleted_planned_work=data.delete_planned_work,
    )


@router.post("/projects/{project_id}/planning/work/", response=ImportResult)
def planned_work_create(
    request,
    project_id: int,
    data: PlannedWorkIn,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Add planned work to the project"""
    if data.id is not None:
        raise ValidationError([
            {"loc": ["body", "data", "id"], "msg": _("Use PATCH to update work.")}
        ])
    project = get_object_or_404(Project, pk=project_id)
    return planning_import(
        request,
        project.pk,
        PlanningImport(planned_work=[data]),
        dry_run=dry_run,
        ignore_warnings=ignore_warnings,
    )


def _planned_work(work_id):
    return get_object_or_404(PlannedWork.objects.select_related("project"), pk=work_id)


@router.patch("/planning/work/{int:work_id}/", response=ImportResult)
def planned_work_update(
    request,
    work_id: int,
    data: PlannedWorkPatch,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Change single fields of planned work; changing its weeks or milestone
    so that it is in or after the week of the milestone warns
    (``weeks-after-milestone``)"""
    pw = _planned_work(work_id)
    values = data.model_dump(exclude_unset=True)
    errors = []
    _apply_planned_work(
        pw,
        values,
        _lookups(pw.project),
        new_milestones={},
        loc=["body", "data"],
        errors=errors,
        ignore_warnings=ignore_warnings,
    )
    if errors:
        raise ValidationError(errors)
    if not dry_run:
        pw.save()
    return _import_result(planned_work=[pw])


@router.delete("/planning/work/{int:work_id}/", response=ImportResult)
def planned_work_delete(request, work_id: int, *, dry_run: DryRun = False):
    """Delete planned work"""
    pw = _planned_work(work_id)
    check_allow_delete(pw, request, ["path", "work_id"])
    # Future milestones left without work are deleted too
    emptied = list(
        emptied_milestones({pw.milestone_id}, deleted_work=[pw.pk]).values_list(
            "pk", flat=True
        )
    )
    if not dry_run:
        pw.delete()
    return _import_result(deleted_milestones=emptied, deleted_planned_work=[work_id])


class PlannedWorkBatch(InputSchema):
    work: list[int] = Field(description="IDs of the planned work to change.")
    move_by_weeks: int = Field(
        default=0,
        description="Move the weeks of the work by this many weeks (at most"
        " 520 in either direction).",
    )
    assign_to: str | None = Field(
        default=None, description="Short name of the active user to assign it to."
    )
    project: int | str | None = Field(
        default=None,
        description="ID or code of the open project to move the work to, its"
        " offer and milestone are removed.",
    )
    provisional: bool | None = Field(
        default=None,
        description="Make the work provisional or definitive, unchanged if left out.",
    )
    delete: bool = Field(
        default=False, description="Delete the work, the other changes are ignored."
    )


@router.post("/planning/work/batch/", response=ImportResult)
def planned_work_batch(
    request,
    data: PlannedWorkBatch,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Change or delete planned work of any projects at once, e.g. assign
    all future work of someone to someone else

    Through the batch form of the web interface (which works per project):
    no new weeks on closed projects, only open projects and active users.
    Nothing is saved if anything is invalid or with ``dry_run``."""
    values = {"assign_to": "", "project": ""}
    errors = []
    for field, convert in [
        ("assign_to", active_user),
        ("project", object_pk(Project.objects.all())),
    ]:
        if (value := getattr(data, field)) is not None:
            try:
                values[field] = convert(value)
            except DjangoValidationError as exc:
                errors.extend(
                    {"loc": ["body", "data", field], "msg": message}
                    for message in exc.messages
                )
    if errors:
        raise ValidationError(errors)

    form = PlannedWorkBatchForm(
        values
        | {
            "work": data.work,
            "move_by_weeks": data.move_by_weeks,
            "provisional": data.provisional,
            "delete": data.delete,
        },
        # Any planned work may be changed, like in the web interface
        work=PlannedWork.objects.filter(pk__in=data.work).select_related(
            "project", "user", "service_type", "offer__project", "milestone"
        ),
        request=request,
    )
    validate_form(form, ignore_warnings=ignore_warnings)
    work = form.cleaned_data["work"]
    with transaction.atomic():
        if data.delete:
            deleted = [pw.pk for pw in work]
            result = _import_result(
                deleted_milestones=form.process(), deleted_planned_work=deleted
            )
        else:
            deleted_milestones = form.process()
            result = _import_result(
                planned_work=work, deleted_milestones=deleted_milestones
            )
        if dry_run:
            transaction.set_rollback(True)
    return result


# The forms of the web interface's modals without their prefix
MILESTONE_FORM = MilestoneForm.__wrapped__
EXTERNAL_WORK_FORM = ExternalWorkForm.__wrapped__


def _created(result, key, *, dry_run):
    """New objects of dry runs have no ID, their save has been rolled back"""
    if dry_run:
        for obj in result[key]:
            obj["id"] = None
    return result


class MilestoneFields(InputSchema):
    phase_starts_on: dt.date | None = None
    estimated_total_hours: Number | None = Field(
        default=None, ge=0, description="Planned hours, defaults to 0."
    )
    color: str | None = Field(
        default=None,
        description="Color of its planned work, one of #e03131 (red), #f76707"
        " (orange), #fcc419 (yellow), #37b24d (green), #1098ad (cyan), #3b5bdb"
        " (blue), #7048e8 (violet) and #d6336c (pink); empty for the color of"
        " the service type.",
    )


class MilestoneCreate(MilestoneFields):
    title: str
    date: dt.date


class MilestonePatch(MilestoneFields):
    title: str | None = None
    date: dt.date | None = None


@router.post("/projects/{project_id}/planning/milestones/", response=ImportResult)
def milestone_create(
    request,
    project_id: int,
    data: MilestoneCreate,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Add a milestone to the open project, validated like in the web
    interface; the ID is null with ``dry_run``"""
    project = get_object_or_404(Project, pk=project_id)
    return _created(
        patch_with_form(
            MILESTONE_FORM,
            Milestone(project=project),
            data,
            request,
            out=lambda milestone: _import_result(milestones=[milestone]),
            ignore_warnings=ignore_warnings,
            dry_run=dry_run,
            form_kwargs={"project": project},
        ),
        "milestones",
        dry_run=dry_run,
    )


@router.patch("/planning/milestones/{int:milestone_id}/", response=ImportResult)
def milestone_update(
    request,
    milestone_id: int,
    data: MilestonePatch,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Change single fields of a milestone, validated like in the web
    interface; moving it before its planned work warns
    (``work-after-milestone``)"""
    return patch_with_form(
        MILESTONE_FORM,
        get_object_or_404(Milestone.objects.select_related("project"), pk=milestone_id),
        data,
        request,
        out=lambda milestone: _import_result(milestones=[milestone]),
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
    )


@router.delete("/planning/milestones/{int:milestone_id}/", response=ImportResult)
def milestone_delete(request, milestone_id: int, *, dry_run: DryRun = False):
    """Delete a milestone, its planned and external work stay without
    milestone"""
    milestone = get_object_or_404(Milestone, pk=milestone_id)
    delete_with_form(milestone, request, loc=["path", "milestone_id"], dry_run=dry_run)
    return _import_result(deleted_milestones=[milestone_id])


def _service_type_pk(title):
    if service_type := ServiceType.objects.filter(title=title).first():
        return service_type.pk
    raise DjangoValidationError(_("Unknown service type %r.") % title)


def _mondays_of(weeks):
    return sorted({monday(week).isoformat() for week in weeks})


EXTERNAL_WORK_FIELDS = {"service_type": _service_type_pk, "weeks": _mondays_of}


class ExternalWorkFields(InputSchema):
    provided_by: int | None = Field(
        default=None,
        description="ID of the organization, new work defaults to the customer.",
    )
    service_type: str | None = Field(
        default=None, description="Title of the primary service type."
    )
    milestone: int | None = Field(
        default=None, description="ID of a milestone of the project."
    )
    weeks: list[dt.date] | None = Field(
        default=None,
        min_length=1,
        description="A day of each week of the work (stored as Mondays), new"
        " work defaults to this week.",
    )
    notes: str | None = None


class ExternalWorkCreate(ExternalWorkFields):
    title: str


class ExternalWorkPatch(ExternalWorkFields):
    title: str | None = None


@router.post("/projects/{project_id}/planning/external-work/", response=ImportResult)
def external_work_create(
    request,
    project_id: int,
    data: ExternalWorkCreate,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Add external work to the open project, validated like in the web
    interface; the ID is null with ``dry_run``"""
    project = get_object_or_404(Project, pk=project_id)
    return _created(
        patch_with_form(
            EXTERNAL_WORK_FORM,
            ExternalWork(project=project),
            data,
            without_query(request),
            out=lambda ew: _import_result(external_work=[ew]),
            ignore_warnings=ignore_warnings,
            dry_run=dry_run,
            field_map=EXTERNAL_WORK_FIELDS,
            form_kwargs={"project": project},
        ),
        "external_work",
        dry_run=dry_run,
    )


@router.patch("/planning/external-work/{int:work_id}/", response=ImportResult)
def external_work_update(
    request,
    work_id: int,
    data: ExternalWorkPatch,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Change single fields of external work, validated like in the web
    interface; work in or after the week of its milestone warns
    (``weeks-after-milestone``)"""
    return patch_with_form(
        EXTERNAL_WORK_FORM,
        get_object_or_404(ExternalWork.objects.select_related("project"), pk=work_id),
        data,
        without_query(request),
        out=lambda ew: _import_result(external_work=[ew]),
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
        field_map=EXTERNAL_WORK_FIELDS,
    )


@router.delete("/planning/external-work/{int:work_id}/", response=ImportResult)
def external_work_delete(request, work_id: int, *, dry_run: DryRun = False):
    """Delete external work"""
    ew = get_object_or_404(ExternalWork, pk=work_id)
    # Future milestones left without work are deleted too
    emptied = list(
        emptied_milestones(
            {ew.milestone_id}, deleted_external_work=[ew.pk]
        ).values_list("pk", flat=True)
    )
    delete_with_form(ew, request, loc=["path", "work_id"], dry_run=dry_run)
    return _import_result(deleted_milestones=emptied, deleted_external_work=[work_id])


class PlanningExportFilter(DateRangeFilter, UsersFilter):
    project: ProjectID = None
    campaign: int | None = Field(default=None, description="ID of the campaign.")


def _mondays(date_from, date_until):
    week = monday(date_from)
    while week <= date_until:
        yield week
        week += dt.timedelta(days=7)


class ExportedOffer(Schema):
    id: int
    code: str
    title: str


class ExportedPlannedWork(Schema):
    id: int
    url: str
    project: ProjectSummary
    offer: ExportedOffer | None
    milestone: str | None = Field(description="Title of the milestone.")
    milestone_id: int | None
    user: str
    title: str
    service_type: str | None
    is_provisional: bool
    planned_hours: Hours
    hours_per_week: Hours | None = Field(
        description="Hours per week of work stored per week, null for a fixed"
        " total (like everywhere)."
    )
    average_hours_per_week: Hours = Field(
        description="The total divided by the weeks, of all work."
    )
    hours_in_period: Hours
    weeks: list[dt.date]


class ExportedMilestone(Schema):
    id: int
    url: str
    project: ProjectSummary
    title: str
    date: dt.date
    phase_starts_on: dt.date | None
    estimated_total_hours: Hours
    color: str = Field(
        description="Color of its planned work, empty for the service type's."
    )


class ExportedExternalWork(Schema):
    id: int
    url: str
    project: ProjectSummary
    title: str
    provided_by: str
    service_type: str | None
    milestone: str | None = Field(description="Title of the milestone.")
    milestone_id: int | None
    weeks: list[dt.date]


class ExportedWeek(Schema):
    week: dt.date
    planned: Hours
    provisional: Hours


class Capacity(Schema):
    user: str
    weeks: dict[str, Hours]


class PlanningExport(Schema):
    since: dt.date | None
    until: dt.date | None
    weeks: list[ExportedWeek]
    planned_work: list[ExportedPlannedWork]
    milestones: list[ExportedMilestone]
    external_work: list[ExportedExternalWork]
    capacity: list[Capacity] | None


@router.get("/planning/export/", response=PlanningExport)
def planning_export(request, filters: Query[PlanningExportFilter]):
    """Planned work, milestones and external work, optionally of a project, a
    campaign, users or a team

    The period is the whole planning of projects and campaigns, otherwise
    the current and the next eleven weeks by default, at most ten years. Planned hours are
    distributed evenly over the weeks of the planned work. Milestones and
    external work are those of the projects with planned work, or of the
    project or campaign. The capacity (hours not planned yet, less absences
    and holidays) is reported for users and teams."""
    work = PlannedWork.objects.select_related(
        "project__customer", "offer__project", "user", "service_type", "milestone"
    )
    milestones = Milestone.objects.select_related("project__customer")
    external_work = ExternalWork.objects.select_related(
        "project__customer", "provided_by", "service_type", "milestone"
    )
    if filters.project is not None:
        work = work.filter(project=filters.project)
    if filters.campaign is not None:
        work = work.filter(project__campaign=filters.campaign)
    users = filter_users(filters)
    if users is not None:
        work = work.filter(user__in=users)

    if (
        filters.period
        or filters.since
        or filters.until
        or (filters.project is None and filters.campaign is None)
    ):
        period = date_range(
            filters, default=[monday(), monday() + dt.timedelta(days=83)]
        )
        _check_export_period(period)
        weeks = list(_mondays(*period))
        work = work.filter(weeks__overlap=weeks)
    else:
        # The whole planning like the project's: planned work, milestones with
        # their phases and external work
        scope = Q(project=filters.project) if filters.project is not None else Q()
        if filters.campaign is not None:
            scope &= Q(project__campaign=filters.campaign)
        weeks = sorted(
            {week for pw in work for week in pw.weeks}
            | {
                monday(day)
                for days in milestones.filter(scope).values_list(
                    "date", "phase_starts_on"
                )
                for day in days
                if day
            }
            | {
                week
                for ew_weeks in external_work.filter(scope).values_list(
                    "weeks", flat=True
                )
                for week in ew_weeks
            }
        )
        period = [weeks[0], weeks[-1] + dt.timedelta(days=6)] if weeks else [None, None]
        if weeks:
            _check_export_period(
                period,
                whole="project" if filters.project is not None else "campaign",
            )
        weeks = list(_mondays(*period)) if weeks else []
    work = list(work)

    projects = Q(project__in={pw.project_id for pw in work})
    if filters.project is not None:
        projects |= Q(project=filters.project)
    if filters.campaign is not None:
        projects |= Q(project__campaign=filters.campaign)
    if weeks:
        milestones = milestones.filter(
            projects, date__range=[weeks[0], weeks[-1] + dt.timedelta(days=6)]
        )
        external_work = external_work.filter(projects, weeks__overlap=weeks)
    else:
        milestones = milestones.filter(projects)
        external_work = external_work.filter(projects)

    by_week = {week: {"planned": Z1, "provisional": Z1} for week in weeks}
    planned_work = []
    for pw in sorted(work, key=lambda pw: (min(pw.weeks), pw.project_id, pw.pk)):
        per_week = pw.planned_hours / len(pw.weeks)
        in_period = [week for week in pw.weeks if week in by_week]
        for week in in_period:
            by_week[week]["planned"] += per_week
            if pw.is_provisional:
                by_week[week]["provisional"] += per_week
        planned_work.append({
            "id": pw.id,
            "url": request.build_absolute_uri(pw.get_absolute_url()),
            "project": project_summary(pw.project, request),
            "offer": {"id": pw.offer.id, "code": pw.offer.code, "title": pw.offer.title}
            if pw.offer
            else None,
            "milestone": pw.milestone.title if pw.milestone else None,
            "milestone_id": pw.milestone_id,
            "user": pw.user.get_short_name(),
            "title": pw.title,
            "service_type": pw.service_type.title if pw.service_type else None,
            "is_provisional": pw.is_provisional,
            "planned_hours": pw.planned_hours,
            "hours_per_week": pw.hours_per_week,
            "average_hours_per_week": per_week,
            "hours_in_period": per_week * len(in_period),
            "weeks": sorted(pw.weeks),
        })

    capacity = None
    if users is not None and weeks:
        # People who left while they have planned work in the period, like
        # the team planning
        active = sorted(
            users.filter(
                Q(is_active=True) | Q(planned_work__weeks__overlap=weeks)
            ).distinct()
        )
        if active:
            rows = Planning(weeks=weeks, users=active).capacity()["by_user"]
            capacity = [
                {
                    "user": user.get_short_name(),
                    "weeks": {
                        week.isoformat(): hours
                        for week, hours in zip(weeks, row["capacity"], strict=True)
                    },
                }
                for user, row in zip(active, rows, strict=True)
            ]

    return {
        "since": period[0],
        "until": period[1],
        "weeks": [{"week": week} | hours for week, hours in by_week.items()],
        "planned_work": planned_work,
        "milestones": [
            {
                "id": milestone.id,
                "url": request.build_absolute_uri(milestone.urls["detail"]),
                "project": project_summary(milestone.project, request),
                "title": milestone.title,
                "date": milestone.date,
                "phase_starts_on": milestone.phase_starts_on,
                "estimated_total_hours": milestone.estimated_total_hours,
                "color": milestone.color,
            }
            for milestone in milestones.order_by("date", "pk")
        ],
        "external_work": [
            {
                "id": ew.id,
                "url": request.build_absolute_uri(ew.get_absolute_url()),
                "project": project_summary(ew.project, request),
                "title": ew.title,
                "provided_by": ew.provided_by.name,
                "service_type": ew.service_type.title if ew.service_type else None,
                "milestone": ew.milestone.title if ew.milestone else None,
                "milestone_id": ew.milestone_id,
                "weeks": sorted(ew.weeks),
            }
            for ew in sorted(external_work, key=lambda ew: (min(ew.weeks), ew.pk))
        ],
        "capacity": capacity,
    }
