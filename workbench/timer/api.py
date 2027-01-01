import datetime as dt
import re
from decimal import Decimal
from typing import Literal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.timezone import localdate, localtime, make_aware
from django.utils.translation import gettext as _
from ninja import Field, P, Query, Router, Schema
from ninja.errors import HttpError, ValidationError

from workbench.logbook.models import LoggedHours
from workbench.projects.api import ProjectSummary, project_summary
from workbench.projects.models import Service
from workbench.reporting.utils import sum_of
from workbench.timer.models import (
    Slice,
    Timestamp,
    logged_hours_of_day,
    timestamp_project,
)
from workbench.timer.views import SplitTimestampForm, splittable_slice
from workbench.tools.api import (
    DATES,
    DryRun,
    InputSchema,
    LocalTime,
    dates_error,
    validate_form,
)
from workbench.tools.formats import Z1
from workbench.tools.validation import monday


router = Router(tags=["timer"])


def _codes(user, day):
    """Short codes of the day's timestamps: T1, T2, ... in chronological order

    Deleting a timestamp renumbers the following ones."""
    timestamps = Timestamp.objects.filter(user=user, created_at__date=day).order_by(
        "created_at", "pk"
    )
    return {
        pk: f"T{index}"
        for index, pk in enumerate(timestamps.values_list("pk", flat=True), 1)
    }


class SliceOut(Schema):
    timestamp_id: int | None
    timestamp_code: str | None
    starts_at: dt.datetime | None
    ends_at: dt.datetime | None
    hours: Decimal | None
    description: str
    comment: str
    project: ProjectSummary | None
    is_logged: bool
    log_hours_url: str | None


def _local(value):
    return localtime(value) if value else None


def _slice_out(slice, request, *, codes):
    return {
        "timestamp_id": slice.get("timestamp_id"),
        "timestamp_code": codes.get(slice.get("timestamp_id")),
        "starts_at": _local(slice.get("starts_at")),
        "ends_at": _local(slice.get("ends_at")),
        "hours": slice.elapsed_hours,
        "description": str(slice["description"] or ""),
        "comment": slice.get("comment", ""),
        "project": project_summary(project, request)
        if (project := slice.get("project"))
        else None,
        "is_logged": slice.has_associated_log,
        "log_hours_url": request.build_absolute_uri(url)
        if (url := slice.hours_create_url)
        else None,
    }


class TimestampIn(InputSchema):
    type: Literal["start", "stop"]
    notes: str = Field(default="", max_length=500)
    time: LocalTime | None = Field(
        default=None, description="Today at this time instead of now."
    )
    minutes: int | None = Field(
        default=None,
        ge=-1440,
        le=1440,
        description="Minutes relative to now instead of now, e.g. -5 for five"
        " minutes ago, at most a day.",
    )
    project: int | str | None = Field(
        default=None,
        description="Pre-fills the logbook form of the slice. An ID or a search"
        " for an open project like the project search, e.g. 'profond"
        " kennzahlen'. A unique match among your pinned projects wins.",
    )
    service: int | None = Field(
        default=None,
        description="Pre-fills the logbook form of the slice, the project"
        " defaults to the service's.",
    )


class TimestampOut(Schema):
    id: int
    code: str
    type: str
    created_at: dt.datetime
    notes: str
    project: ProjectSummary | None
    service_id: int | None
    slice: SliceOut | None


def _timestamp_out(timestamp, request, *, with_slice=True, codes=None, slice=None):
    """``codes`` and ``slice`` are computed unless given, e.g. for several
    timestamps of the same day"""
    if codes is None:
        codes = _codes(timestamp.user, localdate(timestamp.created_at))
    if slice is None and with_slice:
        slice = timestamp.slice()
    return {
        "id": timestamp.id,
        "code": codes[timestamp.id],
        "type": timestamp.type,
        "created_at": localtime(timestamp.created_at),
        "notes": timestamp.notes,
        "project": project_summary(timestamp.project, request)
        if timestamp.project
        else None,
        "service_id": timestamp.service_id,
        "slice": _slice_out(slice, request, codes=codes) if slice else None,
    }


def _error(field, msg):
    return ValidationError([{"loc": ["body", "data", field], "msg": msg}])


def _project(user, value):
    try:
        return timestamp_project(user, value)
    except DjangoValidationError as exc:
        raise _error("project", exc.messages[0]) from exc


def _project_and_service(user, data):
    project = _project(user, data.project) if data.project is not None else None
    service = None
    if data.service is not None:
        service = Service.objects.select_related("project").filter(pk=data.service)
        if not (service := service.first()):
            raise _error("service", _("This service doesn't exist."))
        if project and project != service.project:
            raise _error("service", _("This service belongs to a different project."))
        if not Service.objects.logging().filter(pk=service.pk).exists():
            raise _error(
                "service", _("Logging is not allowed on this service anymore.")
            )
        project = service.project
    # Like the logbook form, which the timestamp pre-fills
    if project and project.is_logbook_locked:
        raise _error(
            "service" if data.service is not None else "project",
            _("This project has been closed too long ago."),
        )
    if project and (error := project.logging_until_error(localdate())):
        raise _error("service" if data.service is not None else "project", error)
    return project, service


@router.post("/timestamps/", response=TimestampOut)
def timestamp_create(request, data: TimestampIn):
    """Start or stop a task, like the timer in the web interface

    ``slice`` is the slice the timestamp belongs to, e.g. the task which has
    been stopped."""
    if data.time is not None and data.minutes is not None:
        raise ValidationError([
            {"loc": ["body", "data"], "msg": _("Pass either time or minutes.")}
        ])
    project, service = _project_and_service(request.user, data)
    created_at = timezone.now()
    if data.time is not None:
        created_at = make_aware(dt.datetime.combine(localdate(), data.time))
    elif data.minutes is not None:
        created_at += dt.timedelta(minutes=data.minutes)
    timestamp = Timestamp.objects.create(
        user=request.user,
        type=data.type,
        notes=data.notes,
        created_at=created_at,
        project=project,
        service=service,
    )
    return _timestamp_out(timestamp, request)


@router.delete("/timestamps/latest/", response=TimestampOut)
def timestamp_delete_latest(request, *, dry_run: DryRun = False):
    """Delete the latest timestamp of today, e.g. to undo a typo"""
    timestamp = (
        Timestamp.objects
        .filter(user=request.user, created_at__date=localdate())
        .order_by("-created_at", "-pk")
        .first()
    )
    if not timestamp:
        raise HttpError(404, _("There are no timestamps today."))
    result = _timestamp_out(timestamp, request, with_slice=False)
    if not dry_run:
        timestamp.delete()
    return result


TimestampDay = Query[
    dt.date | None, P(description="The day of the timestamp's code, today by default.")
]


def timestamps_by_code(user, timestamp, day):
    """The user's timestamp with this code (T1, T2, ... of the day) or ID as
    a queryset, ``None`` if it's neither"""
    timestamps = Timestamp.objects.filter(user=user)
    if match := re.fullmatch(r"[tT]([0-9]+)", timestamp):
        codes = {code: pk for pk, code in _codes(user, day or localdate()).items()}
        return timestamps.filter(pk=codes.get(f"T{int(match[1])}", 0))
    if re.fullmatch(r"[0-9]+", timestamp):
        return timestamps.filter(pk=timestamp)
    return None


def _timestamp(request, timestamp, day):
    timestamps = timestamps_by_code(request.user, timestamp, day)
    if timestamps is None:
        raise HttpError(404, _("Use a code like T1 or an ID."))
    return get_object_or_404(timestamps)


@router.delete("/timestamps/{timestamp}/", response=TimestampOut)
def timestamp_delete(
    request, timestamp: str, day: TimestampDay = None, *, dry_run: DryRun = False
):
    """Delete a timestamp by its code (T1, T2, ... of the day, today by
    default) or its ID, both are in the list of slices"""
    timestamp = _timestamp(request, timestamp, day)
    result = _timestamp_out(timestamp, request, with_slice=False)
    if not dry_run:
        timestamp.delete()
    return result


class TimestampSplitIn(InputSchema):
    parts: int = Field(
        description="Number of parts of whole tenths of an hour, the last one"
        " gets the remainder."
    )


@router.post("/timestamps/{timestamp}/split/", response=list[TimestampOut])
def timestamp_split(
    request,
    timestamp: str,
    data: TimestampSplitIn,
    *,
    day: TimestampDay = None,
    dry_run: DryRun = False,
):
    """Split the slice of a timestamp (code or ID like for deleting) into
    parts like the web interface, e.g. to log them on different services

    New timestamps end all parts but the last one, which the timestamp
    itself ends (STOP); a START starts the first part, new STARTs the
    others. All of them get the timestamp's notes and the slice's
    project and service. Slices whose hours have been logged can't be
    split. Returns the parts' timestamps, chronological."""
    timestamp = _timestamp(request, timestamp, day)
    if not (slice := splittable_slice(timestamp)):
        raise ValidationError([
            {
                "loc": ["path", "timestamp"],
                "msg": _("This timestamp cannot be split."),
            }
        ])
    form = SplitTimestampForm({"parts": data.parts}, request=request, slice=slice)
    validate_form(form)
    with transaction.atomic():
        parts = sorted(
            [*form.save(timestamp), timestamp], key=lambda part: part.created_at
        )
        day = localdate(timestamp.created_at)
        codes = _codes(timestamp.user, day)
        slices = {
            slice.get("timestamp_id"): slice
            for slice in Timestamp.objects.slices(timestamp.user, day=day)
        }
        result = [
            _timestamp_out(part, request, codes=codes, slice=slices.get(part.id))
            for part in parts
        ]
        if dry_run:
            transaction.set_rollback(True)
    return result


class TimestampList(Schema):
    day: dt.date
    url: str
    logged_hours: Decimal
    weekly_hours: Decimal
    running_since: dt.datetime | None
    running_hours: Decimal | None
    slices: list[SliceOut]


@router.get("/timestamps/", response=TimestampList)
def timestamp_list(
    request,
    day: Query[dt.date | None, P(description="The day, today by default.")] = None,
):
    """The slices of a day (today by default) made of timestamps, logged hours
    and breaks, like on the timestamps page

    ``log_hours_url`` opens the form for logging the hours of a slice in the
    web interface. ``running_since`` is the end of the last
    slice (or the start of a task which hasn't been stopped yet) if the day
    is today, ``weekly_hours`` the hours logged in the day's week."""
    now = timezone.now()
    day = day or localdate(now)
    if not DATES[0] <= day <= DATES[1]:
        raise dates_error(["query", "day"])
    slices = Timestamp.objects.slices(request.user, day=day)
    codes = _codes(request.user, day)
    running_since = None
    # Hours logged on another day are listed without times at the end
    if day == localdate(now) and (
        timed := [s for s in slices if s.get("ends_at") or s.get("starts_at")]
    ):
        running_since = timed[-1].get("ends_at") or timed[-1].get("starts_at")
        if running_since > now:
            running_since = None
    return {
        "day": day,
        "url": request.build_absolute_uri(f"{reverse('timestamps')}?day={day}"),
        "logged_hours": logged_hours_of_day(slices, day),
        "weekly_hours": sum_of(
            LoggedHours.objects.filter(
                rendered_by=request.user,
                rendered_on__gte=monday(day),
                rendered_on__lt=monday(day) + dt.timedelta(days=7),
            ),
            field="hours",
            default=Z1,
        ),
        "running_since": _local(running_since),
        "running_hours": Slice(
            description="", starts_at=running_since, ends_at=now
        ).elapsed_hours
        if running_since
        else None,
        "slices": [_slice_out(slice, request, codes=codes) for slice in slices],
    }
