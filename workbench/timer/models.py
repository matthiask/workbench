import datetime as dt
import itertools
import re
from collections import UserDict, defaultdict
from decimal import ROUND_UP, Decimal
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import capfirst
from django.utils.translation import gettext, gettext_lazy as _

from workbench.accounts.models import User
from workbench.logbook.models import Break, LoggedHours
from workbench.projects.models import Project, Service
from workbench.tools.formats import Z1, local_date_format


TIMESTAMPS_DETECT_GAP = 120  # seconds


def timestamp_project(user, value):
    """The project with this ID, or the open project matching the text

    Uses the full text search of projects, also for numbers which aren't the
    ID of a project (e.g. a year). A unique match among the pinned projects
    wins, otherwise the match among all open projects has to be unique.
    Projects closed too long ago are rejected like in the logbook form, which
    the timestamp pre-fills."""
    if isinstance(value, int) or (value.isascii() and value.isdigit()):
        if project := Project.objects.filter(pk=value).first():
            if project.is_logbook_locked:
                raise ValidationError(
                    gettext("This project has been closed too long ago.")
                )
            if error := project.logging_until_error(dt.date.today()):
                raise ValidationError(error)
            return project
        if isinstance(value, int):
            raise ValidationError(gettext("This project doesn't exist."))
    projects = list(
        Project.objects
        .open()
        # The next year's project often has the same title
        .filter(Q(logging_until__isnull=True) | Q(logging_until__gte=dt.date.today()))
        .search(value)
        .annotate(
            is_pinned=Exists(
                User.pinned_projects.through.objects.filter(
                    user=user, project=OuterRef("pk")
                )
            )
        )
        .select_related("customer")
        .order_by("pk")
    )
    for matches in [[p for p in projects if p.is_pinned], projects]:
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ValidationError(
                gettext("Several projects match %(text)r: %(projects)s")
                % {"text": value, "projects": "; ".join(str(p) for p in matches)}
            )
    raise ValidationError(gettext("No open project matches %r.") % value)


class Slice(UserDict):
    @property
    def has_associated_log(self):
        return bool(self.get("logged_hours") or self.get("logged_break"))

    @property
    def hours_from_notes(self):
        """The hours the notes start with ("2h Workshop"), if any"""
        if (
            (d := self["description"])
            and isinstance(d, str)
            and (match := re.match(r"^([0-9]+(\.[0-9])?h) ", d))
        ):
            return Decimal(match.group(1).removesuffix("h"))
        return None

    @property
    def elapsed_hours(self):
        if obj := self.get("logged_hours"):
            return obj.hours
        if obj := self.get("logged_break"):
            seconds = obj.timedelta.total_seconds()
        elif (hours := self.hours_from_notes) is not None:
            return hours
        elif (start := self.get("starts_at")) and (end := self.get("ends_at")):
            seconds = (end - start).total_seconds()
        elif not self.get("starts_at") and self.get("ends_at"):
            # STOP only; no way to prefill a nonzero elapsed hours value
            return Decimal(0)
        else:
            return None
        return Decimal(max(1, (seconds - 1)) / 3600).quantize(Z1, rounding=ROUND_UP)

    @property
    def hours_create_url(self):
        if self.has_associated_log:
            return None

        params = [
            ("rendered_on", self["day"].isoformat()),
            ("description", self["description"]),
            ("hours", self.elapsed_hours),
        ]
        if self.get("timestamp_id"):
            params.append(("timestamp", self["timestamp_id"]))
        else:  # No timestamp ID and no associated log -- it's a detected slice!
            params.append(("detected_ends_at", self["ends_at"]))

        url = reverse("logbook_loggedhours_create")
        # Skip selecting the project if the timestamp already knows it
        if (project := self.get("project")) and not project.is_logbook_locked:
            url = project.urls["createhours"]
            if service := self.get("service"):
                params.append(("service", service.id))

        # Keep zero too (see elapsed_hours above)
        query = urlencode([pair for pair in params if pair[1] or pair[1] == 0])

        return f"{url}?{query}"

    @property
    def break_create_url(self):
        if self.has_associated_log:
            return None

        params = [
            ("day", self["day"].isoformat()),
            ("description", self["description"]),
            ("starts_at", local_date_format(self.get("starts_at"), fmt="H:i:s")),
            ("ends_at", local_date_format(self.get("ends_at"), fmt="H:i:s")),
        ]
        if self.get("timestamp_id"):
            params.append(("timestamp", self["timestamp_id"]))
        else:  # No timestamp ID and no associated log -- it's a detected slice!
            params.append(("detected_ends_at", self["ends_at"]))

        return "{}?{}".format(
            reverse("logbook_break_create"),
            urlencode([pair for pair in params if pair[1]]),
        )

    @property
    def split_url(self):
        if (
            self.has_associated_log
            or not self.get("timestamp_id")
            or not self.get("starts_at")
            or not self.get("ends_at")
            or not self.elapsed_hours
            # Each part would keep the notes and their hours
            or self.hours_from_notes is not None
        ):
            return None
        return reverse("split_timestamp", args=(self["timestamp_id"],))


def logged_hours_of_day(slices, day):
    """The hours of the day's slices rendered on the day, a timestamp linked
    to hours moved to another day shows on both days"""
    return sum(
        (
            hours.hours
            for slice in slices
            if (hours := slice.get("logged_hours")) and hours.rendered_on == day
        ),
        Z1,
    )


class TimestampQuerySet(models.QuerySet):
    def unlinked(self):
        """Timestamps which haven't been logged as hours or as a break yet"""
        return self.filter(logged_hours__isnull=True, logged_break__isnull=True)

    def slices(self, user, *, day=None):
        """
        Create a list of slices from timestamps, logged hours and breaks

        The algorithm works as follows:

        1. Aggregate all timestamps into a list of ``Slice()`` objects. Slices
        and unsaved timestamps are also generated from logged hours and breaks
        without a timestamp linking them.
            a. STOP timestamps' ``created_at`` field denotes the end of a slice.
            b. START timestamps' ``created_at`` field denotes the start of a slice.
            c. Timestamps having a logged hours object use the ``hours`` field
               to either fill in the start of a slice (for STOP timestamps) or the
               end of a slice (for START timestamps).
            d. Breaks have a start and an end so those values are used directly
            e. Logged hours without a timestamp are treated as STOP timestamps,
               the ``created_at`` field of logged hours is treated as timestamp
               creation date. Those created on another day are added at the
               end, without times, like timestamps linked to breaks on another
               day.
        2. Merge overlapping slices or generate slices from gaps.
            a. A START timestamp opening a slice is merged with the next slice
               if the next timestamp wasn't a START and the START timestamp does
               not have an associated logbook entry.
            b. The overlap detection algorithm also takes logged hours into
               account by comparing the start of subsequent slices to the
               ``TIMESTAMPS_DETECT_GAP``.
            c. If the gap between two slices is longer than
               ``TIMESTAMPS_DETECT_GAP`` (120 seconds or 2 minutes) the algorithm
               detects a missing gap.
        3. Update the start and end of all slices now that slices have been merged
           and/or detected.
        """
        day = day or dt.date.today()
        return self.slices_by_day(user, start=day, end=day)[day]

    def slices_by_day(self, user, *, start, end):
        """``slices()`` of all days from start to end (inclusive), by day

        Loads the timestamps, logged hours and breaks of all days at once."""
        timestamps = defaultdict(list)
        for entry in self.filter(
            user=user, created_at__date__range=[start, end]
        ).select_related(
            "logged_hours__service__project__owned_by",
            "logged_break",
            "project__owned_by",
            "project__customer",
            "service__project__owned_by",
            "service__project__customer",
        ):
            timestamps[timezone.localdate(entry.created_at)].append(entry)
        logged_hours = defaultdict(list)
        for entry in user.loggedhours.filter(
            rendered_on__range=[start, end]
        ).select_related("service__project__owned_by"):
            logged_hours[entry.rendered_on].append(entry)
        breaks = defaultdict(list)
        for entry in user.breaks.filter(starts_at__date__range=[start, end]):
            breaks[timezone.localdate(entry.starts_at)].append(entry)

        days = (start + dt.timedelta(days=i) for i in range((end - start).days + 1))
        return {
            day: self._slices(
                day,
                entries=timestamps[day],
                logged_hours=logged_hours[day],
                breaks=breaks[day],
            )
            for day in days
        }

    def _slices(self, day, *, entries, logged_hours, breaks):
        known_logged_hours = {entry.logged_hours for entry in entries}
        logged_hours = [
            entry for entry in logged_hours if entry not in known_logged_hours
        ]
        entries.extend(
            self.model(
                created_at=entry.created_at, type=self.model.LOGBOOK, logged_hours=entry
            )
            for entry in logged_hours
            if timezone.localdate(entry.created_at) == day
        )
        # Hours logged on another day don't say anything about the timeline
        # of this day, they are listed at the end
        logged_elsewhen = [
            Slice(
                day=day,
                description=entry,
                logged_hours=entry,
                logged_break=None,
                timestamp_id=None,
                is_start=False,
                project=entry.service.project,
                service=None,
            )
            for entry in logged_hours
            if timezone.localdate(entry.created_at) != day
        ]
        known_breaks = {entry.logged_break for entry in entries}
        entries.extend(
            self.model(
                created_at=entry.ends_at, type=self.model.BREAK, logged_break=entry
            )
            for entry in breaks
            if entry not in known_breaks
        )

        # Like hours, breaks moved to another day don't say anything about the
        # timeline of this day, their timestamps are listed at the end
        logged_elsewhen.extend(
            Slice(
                day=day,
                description=entry.logged_break,
                logged_hours=None,
                logged_break=entry.logged_break,
                timestamp_id=entry.id,
                is_start=False,
                project=None,
                service=None,
            )
            for entry in entries
            if entry.logged_break
            and timezone.localdate(entry.logged_break.starts_at) != day
        )

        # Likewise hours rendered on another day, e.g. logged after midnight
        # for the evening before: they'd start the next morning's first slice
        logged_elsewhen.extend(
            Slice(
                day=day,
                description=entry.logged_hours,
                logged_hours=entry.logged_hours,
                logged_break=None,
                timestamp_id=entry.id,
                is_start=False,
                project=entry.logged_hours.service.project,
                service=None,
            )
            for entry in entries
            if entry.logged_hours and entry.logged_hours.rendered_on != day
        )

        # The START of such hours belongs to them, too
        by_time = sorted(entries, key=lambda entry: entry.created_at)
        starts_elsewhen = {
            start.id
            for start, stop in itertools.pairwise(by_time)
            if start.id is not None
            and start.type == start.START
            and not start.logged_hours
            and not start.logged_break
            and stop.logged_hours
            and stop.logged_hours.rendered_on != day
        }

        # Prefer the ends_at timestamp of breaks to the created_at value. The
        # created_at value of automatically created timestamps may be too
        # recent.
        entries = sorted(
            (
                entry
                for entry in entries
                if entry.id not in starts_elsewhen
                and (
                    not entry.logged_break
                    or timezone.localdate(entry.logged_break.starts_at) == day
                )
                and (not entry.logged_hours or entry.logged_hours.rendered_on == day)
            ),
            key=lambda timestamp: (
                timestamp.logged_break.ends_at
                if timestamp.logged_break
                else timestamp.created_at
            ),
        )

        # 1. Create slices
        slices = []
        for entry in entries:
            slice = Slice(
                day=day,
                description=entry.logged_hours or entry.logged_break or entry.notes,
                logged_hours=entry.logged_hours,
                logged_break=entry.logged_break,
                timestamp_id=entry.id,
                is_start=entry.type == entry.START,
                project=entry.logged_hours.service.project
                if entry.logged_hours
                # The service may have moved to another project
                else entry.service.project
                if entry.service
                else entry.project,
                service=None if entry.logged_hours else entry.service,
            )

            if entry.logged_break:
                slice["starts_at"] = entry.logged_break.starts_at
                slice["ends_at"] = entry.logged_break.ends_at
            elif entry.type == entry.START:
                slice["starts_at"] = entry.created_at
                if entry.logged_hours:
                    slice["ends_at"] = entry.created_at + dt.timedelta(
                        seconds=int(3600 * entry.logged_hours.hours)
                    )
            else:
                slice["ends_at"] = entry.created_at
                if entry.logged_hours:
                    slice["starts_at"] = entry.created_at - dt.timedelta(
                        seconds=int(3600 * entry.logged_hours.hours)
                    )

            slices.append(slice)

        # 2. Merge overlapping slices or generate slices from gaps
        result = _merged(slices, day)

        # 3. Fill in boundaries
        for previous, slice in itertools.pairwise(result):
            boundary = previous.get("ends_at") or slice.get("starts_at")
            slice["starts_at"] = previous["ends_at"] = boundary

        return result + logged_elsewhen


def _merged(slices, day):
    """Merges overlapping slices, generates slices for gaps"""
    previous = None
    result = []
    for slice in slices:
        if previous is None:
            result.append(slice)
            previous = slice
            continue

        if (
            previous["is_start"]
            and not previous.has_associated_log
            and not slice["is_start"]
        ):
            if not slice.has_associated_log:
                # The stop's project and service win, the start's are
                # kept if the stop has none
                if slice["project"]:
                    previous.update({
                        "project": slice["project"],
                        "service": slice["service"],
                    })
                previous.update({
                    "timestamp_id": slice["timestamp_id"],
                    "logged_hours": slice["logged_hours"],
                    "logged_break": slice["logged_break"],
                    "is_start": False,  # Not anymore
                    "description": "; ".join(
                        filter(
                            None,
                            [
                                str(previous["description"]),
                                str(slice["description"]),
                            ],
                        )
                    ),
                    "ends_at": slice["ends_at"],
                })
                previous = slice
                continue

            gap = (slice["starts_at"] - previous["starts_at"]).total_seconds()
            after = (slice["ends_at"] - previous["starts_at"]).total_seconds()
            if gap <= TIMESTAMPS_DETECT_GAP:
                if after > -gap:
                    # The START's own task, logged without linking the
                    # START (rounded hours may begin a bit earlier)
                    result[-1] = slice
                    previous = slice
                else:
                    # Hours or a break logged later which mostly lie
                    # before the START: they go before it, the START
                    # still runs until the next STOP
                    result.insert(-1, slice)
                continue

        if slice.get("starts_at") and previous.get("ends_at"):
            gap = (slice["starts_at"] - previous["ends_at"]).total_seconds()
            if gap > TIMESTAMPS_DETECT_GAP:
                result.append(
                    Slice(
                        day=day,
                        description="",
                        comment=gettext("<detected>"),
                        starts_at=previous["ends_at"],
                        ends_at=slice["starts_at"],
                        is_start=False,
                    )
                )

        result.append(slice)
        previous = slice
    return result


class Timestamp(models.Model):
    START = "start"
    STOP = "stop"
    LOGBOOK = "logbook"
    BREAK = "break"

    TYPE_CHOICES = [
        (START, _("Start")),
        (STOP, _("Stop")),
        (LOGBOOK, capfirst(_("logbook"))),
        (BREAK, capfirst(_("break"))),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name=_("user"))
    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    type = models.CharField(_("type"), max_length=10, choices=TYPE_CHOICES)
    notes = models.CharField(_("notes"), max_length=500, blank=True)
    # Pre-fill the logbook form
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("project"),
    )
    service = models.ForeignKey(
        Service,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("service"),
    )
    logged_hours = models.OneToOneField(
        LoggedHours,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("logged hours"),
    )
    logged_break = models.OneToOneField(
        Break,
        # Like logged hours, the timestamp and its notes stay
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("break"),
    )

    objects = TimestampQuerySet.as_manager()

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("timestamp")
        verbose_name_plural = _("timestamps")

    def __str__(self):
        return f"{self.pretty_time:>5} {self.notes}"

    def save(self, *args, **kwargs):
        assert self.type in {self.START, self.STOP}, "Not to be used for timestamps"
        super().save(*args, **kwargs)

    save.alters_data = True

    def slice(self):
        """The slice of the day this timestamp belongs to"""
        day = timezone.localdate(self.created_at)
        for slice in Timestamp.objects.slices(self.user, day=day):
            if slice.get("timestamp_id") == self.id:
                return slice
        return None

    @property
    def pretty_time(self):
        return local_date_format(self.created_at, fmt="H:i")
