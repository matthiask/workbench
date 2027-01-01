import datetime as dt
from decimal import Decimal

from colorfield.fields import ColorField
from django.contrib.postgres.fields import ArrayField
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import DecimalField, Exists, F, Func, OuterRef, Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from workbench.accounts.models import User
from workbench.contacts.models import Organization
from workbench.offers.models import Offer
from workbench.projects.models import Project
from workbench.services.models import ServiceType
from workbench.tools.formats import hours, local_date_format
from workbench.tools.modals import is_modal
from workbench.tools.models import HoursField, Model, SearchQuerySet, everyone_q
from workbench.tools.urls import model_urls
from workbench.tools.validation import monday, raise_if_errors


#: How far ahead work may be planned
WEEKS_AHEAD = 104


def project_planning_redirect(instance, request):
    """Planning objects only have dialogs: links to them outside of dialogs
    (the API, ``wb``, new tabs) open the project's planning"""
    if instance and request.method == "GET" and not is_modal(request):
        return instance.project.urls["planning"]
    return None


@model_urls
class Milestone(Model):
    open_in_modal = True

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        verbose_name=_("project"),
        related_name="milestones",
    )
    date = models.DateField(_("date"))
    title = models.CharField(_("title"), max_length=200)

    phase_starts_on = models.DateField(_("phase starts on"), blank=True, null=True)
    color = ColorField(
        _("color"),
        blank=True,
        help_text=_(
            "Planned work belonging to this milestone is shown in this color"
            " instead of the color of its service type."
        ),
    )

    estimated_total_hours = HoursField(
        _("planned hours"),
        validators=[MinValueValidator(Decimal("0.0"))],
        default=Decimal("0.0"),
    )

    class Meta:
        ordering = ["date"]
        verbose_name = _("milestone")
        verbose_name_plural = _("milestones")

    @classmethod
    def get_redirect_url(cls, instance, request):
        return project_planning_redirect(instance, request)

    def __str__(self):
        return f"{self.title} ({local_date_format(self.date, fmt='l, j.n.')})"

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        errors = {}
        if self.date and self.phase_starts_on and self.phase_starts_on > self.date:
            errors["phase_starts_on"] = _("The phase cannot start after the milestone.")
        # Like weeks of planned work (e.g. typos), stored dates stay saveable
        if (
            self.date
            and self.date > monday() + dt.timedelta(days=7 * WEEKS_AHEAD + 6)
            and not (
                self.pk
                and Milestone.objects.filter(pk=self.pk, date=self.date).exists()
            )
        ):
            errors["date"] = _("Milestones more than two years ahead aren't allowed.")
        raise_if_errors(errors, exclude)


class AbstractPlannedWork(Model):
    created_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        verbose_name=_("created by"),
        related_name="+",
    )
    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    milestone = models.ForeignKey(
        Milestone,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("milestone"),
    )
    title = models.CharField(_("title"), max_length=200)
    notes = models.TextField(_("notes"), blank=True)
    weeks = ArrayField(models.DateField(), verbose_name=_("weeks"))
    service_type = models.ForeignKey(
        ServiceType,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("primary service type"),
        related_name="+",
    )

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        # Ranges and the planning expect them sorted, forms post them in any
        # order
        self.weeks = sorted(set(self.weeks or ()))
        super().save(*args, **kwargs)

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        errors = {}

        if self.weeks:
            no_mondays = [day for day in self.weeks if day.weekday() != 0]
            if no_mondays:
                errors["weeks"] = _("Only mondays allowed, but field contains %s.") % (
                    ", ".join(local_date_format(day) for day in no_mondays),
                )
            # Typos, the web form only offers 80 weeks ahead but the API and
            # the import take any; weeks stored already stay
            stored = (
                type(self)
                .objects.filter(pk=self.pk)
                .values_list("weeks", flat=True)
                .first()
                if self.pk
                else None
            )
            if too_late := weeks_too_far_ahead(stored or [], self.weeks):
                errors["weeks"] = too_far_ahead_message(too_late)

        raise_if_errors(errors, exclude)

    def delete(self, *args, **kwargs):
        milestone_id = self.milestone_id
        ret = super().delete(*args, **kwargs)
        delete_emptied_milestones({milestone_id})
        return ret

    @classmethod
    def get_redirect_url(cls, instance, request):
        return project_planning_redirect(instance, request)

    @property
    def pretty_from_until(self):
        return f"{local_date_format(min(self.weeks))} – {local_date_format(max(self.weeks) + dt.timedelta(days=6))}"

    @property
    def ranges(self):
        for from_, until_ in week_ranges(self.weeks):
            yield {
                "from": from_,
                "until": until_,
                "pretty": f"{local_date_format(from_)} – {local_date_format(until_ + dt.timedelta(days=6))}",
            }

    @property
    def pretty_planned_hours(self):
        return _("%(planned_hours)s in %(weeks)s weeks (%(per_week)s per week)") % {
            "planned_hours": hours(self.planned_hours),
            "weeks": len(self.weeks),
            "per_week": hours(self.planned_hours / len(self.weeks)),
        }


def week_ranges(weeks):
    """Consecutive weeks (sorted Mondays) as ``(first, last)`` Mondays"""
    start = maybe_end = weeks[0]
    for day in weeks[1:]:
        if (day - maybe_end).days == 7:
            maybe_end = day
        else:
            yield start, maybe_end
            start = maybe_end = day

    yield start, maybe_end


def emptied_milestones(milestone_ids, *, deleted_work=(), deleted_external_work=()):
    """The milestones after the current week without planned or external
    work (besides the planned work ``deleted_work`` and the external work
    ``deleted_external_work`` about to be deleted), of those whose work has
    been deleted"""
    return Milestone.objects.filter(
        ~Exists(
            PlannedWork.objects.filter(milestone=OuterRef("pk")).exclude(
                pk__in=deleted_work
            )
        ),
        ~Exists(
            ExternalWork.objects.filter(milestone=OuterRef("pk")).exclude(
                pk__in=deleted_external_work
            )
        ),
        pk__in=set(milestone_ids) - {None},
        date__gt=monday() + dt.timedelta(days=6),
    )


def delete_emptied_milestones(milestone_ids):
    """Deletes the milestones after the current week without planned or
    external work, of those whose work has just been deleted; returns
    their IDs"""
    ids = list(emptied_milestones(milestone_ids).values_list("pk", flat=True))
    Milestone.objects.filter(pk__in=ids).delete()
    return ids


class ExternalWorkQuerySet(SearchQuerySet):
    def after_this_week(self):
        """External work in weeks after the current one"""
        this_week = monday()
        return [work for work in self if any(week > this_week for week in work.weeks)]

    def delete_after_this_week(self):
        """Removes the weeks after the current one, like planned work"""
        this_week = monday()
        milestone_ids = set()
        for work in self.after_this_week():
            if past := [week for week in work.weeks if week <= this_week]:
                work.weeks = past
                work.save()
            else:
                milestone_ids.add(work.milestone_id)
                work.delete()
        delete_emptied_milestones(milestone_ids)


@model_urls
class ExternalWork(AbstractPlannedWork):
    open_in_modal = True

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        verbose_name=_("project"),
        related_name="external_work",
    )
    provided_by = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        verbose_name=_("provided by"),
        related_name="external_work",
    )

    objects = ExternalWorkQuerySet.as_manager()

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("external work")
        verbose_name_plural = _("external work")

    def __str__(self):
        return f"{self.title} ({self.provided_by})"


def weeks_outside_employment(user, weeks):
    """The weeks (mondays) without any employment of the user, e.g. after
    they left; nothing for users without employments at all"""
    employments = list(user.employments.values_list("date_from", "date_until"))
    if not employments:
        return []
    return [
        week
        for week in weeks
        if not any(
            date_from <= week + dt.timedelta(days=4) and date_until >= week
            for date_from, date_until in employments
        )
    ]


def outside_employment_message(user, weeks):
    return _("%(user)s isn't employed in the weeks of %(weeks)s.") % {
        "user": user.get_full_name(),
        "weeks": ", ".join(local_date_format(week) for week in weeks),
    }


def weeks_too_far_ahead(old_weeks, new_weeks):
    """The weeks more than two years ahead which weren't there before"""
    latest = monday() + dt.timedelta(days=7 * WEEKS_AHEAD)
    return sorted(
        week for week in set(new_weeks) if week > latest and week not in old_weeks
    )


def too_far_ahead_message(weeks):
    return _("Weeks more than two years ahead aren't allowed: %s.") % ", ".join(
        local_date_format(day) for day in weeks
    )


def future_weeks_on_closed_project(project, old_weeks, new_weeks):
    """Whether planned work of a closed project would get weeks after the
    current one it didn't have before"""
    if not project.closed_on:
        return False
    this_week = monday()
    return any(week > this_week and week not in old_weeks for week in new_weeks)


def logging_until_warning(project, old_weeks, new_weeks):
    """Warning (``weeks-after-logging-until``) when work gets weeks it didn't
    have before in which nobody can log on the project anymore, or None"""
    if not (until := project.logging_until) or not (
        after := sorted(
            week for week in set(new_weeks) if week > until and week not in old_weeks
        )
    ):
        return None
    return _(
        "Hours on the project %(project)s can only be logged until %(date)s, but"
        " work is planned after that, in the weeks of %(weeks)s."
    ) % {
        "project": project,
        "date": local_date_format(until),
        "weeks": ", ".join(local_date_format(week) for week in after),
    }


class PlannedWorkQuerySet(SearchQuerySet):
    def after_this_week(self):
        """Planned work in weeks after the current one"""
        this_week = monday()
        return [work for work in self if any(week > this_week for week in work.weeks)]

    def delete_after_this_week(self):
        """Removes the weeks after the current one, the hours of the remaining
        weeks stay the same. Work which has been done (or not) stays for the
        comparison with the logbook."""
        this_week = monday()
        milestone_ids = set()
        for work in self.after_this_week():
            if past := [week for week in work.weeks if week <= this_week]:
                # At least the minimum of planned work (hours per week stay)
                if work.hours_per_week is None:
                    work.planned_hours = max(
                        Decimal("0.1"),
                        (work.planned_hours * len(past) / len(work.weeks)).quantize(
                            Decimal("0.0")
                        ),
                    )
                work.weeks = past
                work.save()
            else:
                milestone_ids.add(work.milestone_id)
                work.delete()
        delete_emptied_milestones(milestone_ids)

    def maybe_actionable(self, *, user, everyone=False):
        """Provisional work of the next four weeks of the planned person, its
        creator and the project owner (``user=None``: work whose people have
        all left); ``everyone``: all of it"""
        day = monday()
        weeks = [day + dt.timedelta(days=days) for days in [0, 7, 14, 21]]
        responsible = (
            Q(user=user) | Q(created_by=user) | Q(project__owned_by=user)
            if user
            else Q(
                user__is_active=False,
                created_by__is_active=False,
                project__owned_by__is_active=False,
            )
        )
        return (
            self
            .filter(
                responsible | everyone_q(everyone),
                Q(is_provisional=True),
                Q(weeks__overlap=weeks),
                # Closing deletes the work after this week
                project__closed_on__isnull=True,
            )
            .select_related("project__owned_by", "user", "offer__project")
            .order_by("weeks", "pk")
        )


# The total of planned work: entered, or the hours per week times the weeks
# (computed on the fly, like ``PlannedWork.planned_hours``). Raw SQL uses
# ``coalesce(planned_hours, hours_per_week * cardinality(weeks))``.
PLANNED_HOURS = Coalesce(
    "total_hours",
    F("hours_per_week") * Func("weeks", function="cardinality"),
    output_field=DecimalField(max_digits=10, decimal_places=1),
)


@model_urls
class PlannedWork(AbstractPlannedWork):
    open_in_modal = True

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        verbose_name=_("project"),
        related_name="planned_work",
    )
    offer = models.ForeignKey(
        Offer,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("offer"),
        related_name="planned_work",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        verbose_name=_("user"),
        related_name="planned_work",
    )
    # Either the total or the hours per week, ``planned_hours`` is the total
    total_hours = HoursField(
        _("total hours"),
        # Its old name, the audit log is keyed by column
        db_column="planned_hours",
        blank=True,
        null=True,
        validators=[MinValueValidator(Decimal("0.1"))],
    )
    hours_per_week = HoursField(
        _("hours per week"),
        blank=True,
        null=True,
        validators=[MinValueValidator(Decimal("0.1"))],
    )
    is_provisional = models.BooleanField(_("is provisional"), default=False)

    objects = PlannedWorkQuerySet.as_manager()

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("planned work")
        verbose_name_plural = _("planned work")
        constraints = [
            models.CheckConstraint(
                condition=Q(total_hours__isnull=True) ^ Q(hours_per_week__isnull=True),
                name="planning_plannedwork_total_or_per_week",
            )
        ]

    @property
    def planned_hours(self):
        """The total: entered, or the hours per week times the weeks (also
        while resizing, before saving)"""
        if self.hours_per_week is not None:
            return self.hours_per_week * len(set(self.weeks or ()))
        return self.total_hours

    @planned_hours.setter
    def planned_hours(self, value):
        """Setting the total fixes it, the hours per week go"""
        self.total_hours = value
        self.hours_per_week = None

    def __str__(self):
        u = self.user.get_short_name()
        h = hours(self.planned_hours)
        return f"{self.title} ({u}, {h}, {self.pretty_from_until})"

    def __html__(self):
        return format_html("{} - {}", self.project.title, self.__str__())
