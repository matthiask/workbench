import datetime as dt
from itertools import islice

from django import forms
from django.db.models import Sum
from django.utils.dateparse import parse_date
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _

from workbench.accounts.models import User
from workbench.contacts.models import Organization
from workbench.invoices.utils import recurring
from workbench.planning.models import (
    WEEKS_AHEAD,
    ExternalWork,
    Milestone,
    PlannedWork,
    delete_emptied_milestones,
    future_weeks_on_closed_project,
    logging_until_warning,
    outside_employment_message,
    too_far_ahead_message,
    weeks_outside_employment,
    weeks_too_far_ahead,
)
from workbench.projects.models import Project
from workbench.tools.api import DATES
from workbench.tools.formats import calendar_week, local_date_format
from workbench.tools.forms import Autocomplete, Form, ModelForm, Textarea, add_prefix
from workbench.tools.validation import monday


def _week_count(date_from, weeks):
    """Every week work may be planned in (``WEEKS_AHEAD``), or more to
    include all weeks of existing work (e.g. stored before the limit) and of
    new work dragged far ahead in the planning"""
    last = max([
        monday() + dt.timedelta(days=7 * WEEKS_AHEAD),
        *(week + dt.timedelta(days=7 * 4) for week in weeks),
    ])
    return (last - date_from).days // 7 + 1


class MilestoneSearchForm(Form):
    def filter(self, queryset):
        return queryset.select_related("project")


# Rainbow colors for milestones, from the palette of the service types
MILESTONE_COLORS = [
    ("#e03131", _("red")),
    ("#f76707", _("orange")),
    ("#fcc419", _("yellow")),
    ("#37b24d", _("green")),
    ("#1098ad", _("cyan")),
    ("#3b5bdb", _("blue")),
    ("#7048e8", _("violet")),
    ("#d6336c", _("pink")),
]


class ColorSelect(forms.RadioSelect):
    template_name = "planning/color_select.html"


@add_prefix("modal")
class MilestoneForm(ModelForm):
    class Meta:
        model = Milestone
        fields = [
            "date",
            "phase_starts_on",
            "title",
            "estimated_total_hours",
            "color",
        ]

    def __init__(self, *args, **kwargs):
        self.project = kwargs.pop("project", None)
        if not self.project:  # Updating
            self.project = kwargs["instance"].project
        super().__init__(*args, **kwargs)
        self.instance.project = self.project

        choices = [("", _("Color of the service type")), *MILESTONE_COLORS]
        # Keep colors entered before the swatches existed
        if (color := self.instance.color) and color.lower() not in dict(choices):
            choices.append((color, color))
        field = self.fields["color"]
        self.fields["color"] = forms.ChoiceField(
            label=field.label,
            help_text=field.help_text,
            choices=choices,
            required=False,
            widget=ColorSelect,
        )
        self.initial["color"] = (self.instance.color or "").lower()

    def clean(self):
        data = super().clean()
        if not self.instance.pk and self.project.closed_on:
            raise forms.ValidationError(_("The project is closed."))

        # Only when the date changes, so that saving it unchanged isn't blocked
        if (
            self.instance.pk
            and "date" in self.changed_data
            and (date := data.get("date"))
            and (warning := work_after_milestone_warning(self.instance, date))
        ):
            self.add_warning(warning, code="work-after-milestone")

        return data


def work_after_milestone_warning(milestone, date, *, exclude_planned_work=()):
    """Warning (``work-after-milestone``) when the milestone's planned or
    external work (without the planned work excluded) ends after the new
    date, or None"""
    after = [
        work
        for work in [
            *milestone.plannedwork_set.exclude(pk__in=exclude_planned_work),
            *milestone.externalwork_set.all(),
        ]
        if max(work.weeks) + dt.timedelta(days=6) >= date
    ]
    if not after:
        return None
    return _(
        "The following work is planned after the new milestone date: %(work)s."
    ) % {"work": ", ".join(str(work) for work in after)}


class PlannedWorkSearchForm(Form):
    project = forms.ModelChoiceField(
        queryset=Project.objects.all(),
        required=False,
        widget=Autocomplete(model=Project),
        label="",
    )
    user = forms.TypedChoiceField(
        coerce=int,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].choices = User.objects.choices(
            collapse_inactive=True, myself=True
        )

    def filter(self, queryset):
        data = self.cleaned_data
        if data.get("project"):
            queryset = queryset.filter(project=data.get("project"))
        queryset = self.apply_owned_by(queryset, attribute="user")
        return queryset.select_related(
            "user",
            "project__owned_by",
            "project__customer",
            "project__contact__organization",
        )


def past_weeks_message(work):
    """Work can't be split: its past weeks go to the new person too"""
    return _(
        "The following work has weeks before this week, they are"
        " reassigned too: %(work)s"
    ) % {"work": ", ".join(str(unit) for unit in work)}


@add_prefix("modal")
class PlannedWorkForm(ModelForm):
    user_fields = default_to_current_user = ("user",)

    class Meta:
        model = PlannedWork
        fields = (
            "offer",
            "user",
            "title",
            "service_type",
            "notes",
            "total_hours",
            "hours_per_week",
            "is_provisional",
            "milestone",
        )
        widgets = {
            "notes": Textarea,
            "total_hours": forms.NumberInput(attrs={"min": "0.1", "step": "0.1"}),
            "hours_per_week": forms.NumberInput(attrs={"min": "0.1", "step": "0.1"}),
        }

    def __init__(self, *args, **kwargs):  # noqa: C901
        self.project = kwargs.pop("project", None)
        if not self.project:  # Updating
            self.project = kwargs["instance"].project

        initial = kwargs.setdefault("initial", {})
        request = kwargs["request"]
        # The planning of a person creates work for this person
        for field in ["offer", "milestone", "user"]:
            if value := request.GET.get(field):
                initial.setdefault(field, value)
        # Weeks dragged in the planning
        weeks = set()
        for value in request.GET.getlist("weeks"):
            try:
                if (day := parse_date(value)) and DATES[0] <= day <= DATES[1]:
                    weeks.add(monday(day))
            except ValueError:
                pass
        if weeks:
            initial.setdefault("weeks", sorted(weeks))

        if offer_id := request.GET.get("plan_offer"):
            try:
                offer = self.project.offers.get(pk=offer_id)
            except self.project.offers.model.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({
                    "offer": offer.pk,
                    "title": offer.title,
                    "notes": offer.description,
                    # Nothing for offers without hours, 0.0 would be refused
                    "total_hours": offer.services.aggregate(h=Sum("service_hours"))["h"]
                    or None,
                })

        if service_id := request.GET.get("service"):
            try:
                service = self.project.services.get(pk=service_id)
            except self.project.services.model.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({
                    "title": f"{self.project.title}: {service.title}",
                    "notes": service.description,
                    "total_hours": service.service_hours or None,
                })
                # The offer's choices leave out declined offers
                if service.offer and not service.offer.is_declined:
                    initial["offer"] = service.offer_id

        if pk := request.GET.get("copy"):
            try:
                pw = PlannedWork.objects.get(pk=pk)
            except PlannedWork.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({
                    "project": pw.project_id,
                    "offer": pw.offer_id,
                    "title": pw.title,
                    "notes": pw.notes,
                    # The hours as entered, either total or per week
                    "total_hours": pw.total_hours,
                    "hours_per_week": pw.hours_per_week,
                    "weeks": pw.weeks,
                    "is_provisional": pw.is_provisional,
                    "service_type": pw.service_type_id,
                    "milestone": pw.milestone_id,
                })

        super().__init__(*args, **kwargs)
        self.instance.project = self.project

        self.fields["total_hours"].label = _("Total hours")
        self.fields["hours_per_week"].label = _("Hours per week")

        # Declined offers are valid (with a warning), not offered as choices
        self.fields["offer"].queryset = self.project.offers.all()
        self.fields[
            "offer"
        ].choices = self.instance.project.offers.not_declined_choices(
            include=self.instance.offer_id
        )
        self.fields["milestone"].queryset = self.project.milestones.all()
        self.fields["service_type"].required = True

        date_from_options = [
            monday(),
            self.instance.weeks and min(self.instance.weeks),
            initial.get("weeks") and min(initial["weeks"]),
        ]
        date_from = min(filter(None, date_from_options)) - dt.timedelta(days=21)

        self.fields["weeks"] = forms.TypedMultipleChoiceField(
            label=capfirst(_("weeks")),
            choices=[
                (
                    day,
                    f"{calendar_week(day)} ({local_date_format(day)} - {local_date_format(day + dt.timedelta(days=6))})",
                )
                for day in islice(
                    recurring(date_from, "weekly"),
                    _week_count(
                        date_from,
                        [*(self.instance.weeks or ()), *initial.get("weeks", ())],
                    ),
                )
            ],
            # A calendar of weeks in the browser (weeks.js)
            widget=forms.SelectMultiple(attrs={"size": 20, "data-weeks": ""}),
            initial=self.instance.weeks or [monday()],
            coerce=parse_date,
        )

    def clean(self):
        data = super().clean()
        if not self.instance.pk and self.project.closed_on:
            raise forms.ValidationError(_("The project is closed."))
        # Either one, the total of hours per week is computed on the fly
        if {"total_hours", "hours_per_week"} <= data.keys() and (
            data["total_hours"] is None
        ) == (data["hours_per_week"] is None):
            self.add_error(
                "hours_per_week", _("Enter either total hours or hours per week.")
            )
        if (weeks := data.get("weeks")) and future_weeks_on_closed_project(
            self.project, self.instance.weeks or [], weeks
        ):
            self.add_error("weeks", _("The project is closed."))
        # The model checks the stored weeks, the form assigns them when saving
        if weeks and (
            too_late := weeks_too_far_ahead(self.instance.weeks or [], weeks)
        ):
            self.add_error("weeks", too_far_ahead_message(too_late))
        if weeks and (
            warning := logging_until_warning(
                self.project, self.instance.weeks or [], weeks
            )
        ):
            self.add_warning(warning, code="weeks-after-logging-until")

        # Only when new or when the weeks or the milestone change, so that
        # saving the work unchanged isn't blocked
        if (
            (weeks := data.get("weeks"))
            and (milestone := data.get("milestone"))
            and (
                not self.instance.pk or {"weeks", "milestone"} & set(self.changed_data)
            )
        ):
            if after := [week for week in weeks if week >= monday(milestone.date)]:
                self.add_warning(
                    _(
                        "The milestone is scheduled on %(date)s, but work is"
                        " planned in the same or following week(s): %(weeks)s"
                    )
                    % {
                        "date": local_date_format(milestone.date),
                        "weeks": ", ".join(
                            f"{local_date_format(week)} - "
                            f"{local_date_format(week + dt.timedelta(days=6))}"
                            for week in after
                        ),
                    },
                    code="weeks-after-milestone",
                )

        if data.get("offer") and data["offer"].is_declined:
            self.add_warning(
                _("The selected offer is declined."), code="offer-is-declined"
            )

        # Like the batch: the past of planning vs. logbook changes
        if (
            self.instance.pk
            and (user := data.get("user"))
            and user.pk != self.instance.user_id
            and (weeks := data.get("weeks"))
            and min(weeks) < monday()
        ):
            self.add_warning(past_weeks_message([self.instance]), code="past-weeks")

        if (
            (user := data.get("user"))
            and (weeks := data.get("weeks"))
            and (not self.instance.pk or {"user", "weeks"} & set(self.changed_data))
            and (outside := weeks_outside_employment(user, weeks))
        ):
            self.add_warning(
                outside_employment_message(user, outside),
                code="weeks-outside-employment",
            )

        return data

    def save(self):
        instance = super().save(commit=False)
        if not instance.pk:
            instance.created_by = self.request.user
        instance.weeks = self.cleaned_data.get("weeks")
        if not instance.pk:
            instance.created_by = self.request.user
        instance.save()
        return instance


class ExternalWorkSearchForm(Form):
    project = forms.ModelChoiceField(
        queryset=Project.objects.all(),
        required=False,
        widget=Autocomplete(model=Project),
        label="",
    )
    provided_by = forms.ModelChoiceField(
        queryset=Organization.objects.all(),
        required=False,
        widget=Autocomplete(model=Organization, include_archived=True),
        label="",
    )

    def filter(self, queryset):
        data = self.cleaned_data
        if data.get("project"):
            queryset = queryset.filter(project=data.get("project"))
        if data.get("provided_by"):
            queryset = queryset.filter(provided_by=data.get("provided_by"))
        return queryset.select_related(
            "provided_by",
            "project__owned_by",
            "project__customer",
            "project__contact__organization",
        )


@add_prefix("modal")
class ExternalWorkForm(ModelForm):
    used_contacts = ("provided_by",)

    class Meta:
        model = ExternalWork
        fields = (
            "provided_by",
            "title",
            "service_type",
            "notes",
            "milestone",
        )
        widgets = {
            "provided_by": Autocomplete(model=Organization),
            "notes": Textarea,
        }

    def __init__(self, *args, **kwargs):
        initial = kwargs.setdefault("initial", {})
        request = kwargs["request"]

        self.project = kwargs.pop("project", None)
        if not self.project:  # Updating
            self.project = kwargs["instance"].project
        else:
            initial["provided_by"] = self.project.customer_id

        if service_id := request.GET.get("service"):
            try:
                service = self.project.services.get(pk=service_id)
            except self.project.services.model.DoesNotExist, TypeError, ValueError:
                pass
            else:
                # External work has neither planned hours nor an offer
                initial.update({
                    "title": f"{self.project.title}: {service.title}",
                    "notes": service.description,
                })

        # if pk := request.GET.get("copy"):
        #     try:
        #         pw = ExternalWork.objects.get(pk=pk)
        #     except (ExternalWork.DoesNotExist, TypeError, ValueError):
        #         pass
        #     else:
        #         initial.update(
        #             {
        #                 "project": pw.project_id,
        #                 "offer": pw.offer_id,
        #                 "title": pw.title,
        #                 "notes": pw.notes,
        #                 "planned_hours": pw.planned_hours,
        #                 "weeks": pw.weeks,
        #                 "is_provisional": pw.is_provisional,
        #                 "service_type": pw.service_type_id,
        #                 "milestone": pw.milestone_id,
        #             }
        #         )

        super().__init__(*args, **kwargs)
        self.instance.project = self.project

        self.fields["milestone"].queryset = self.project.milestones.all()
        # self.fields["service_type"].required = True

        date_from_options = [
            monday(),
            self.instance.weeks and min(self.instance.weeks),
            initial.get("weeks") and min(initial["weeks"]),
        ]
        date_from = min(filter(None, date_from_options)) - dt.timedelta(days=21)

        self.fields["weeks"] = forms.TypedMultipleChoiceField(
            label=capfirst(_("weeks")),
            choices=[
                (
                    day,
                    f"{calendar_week(day)} ({local_date_format(day)} - {local_date_format(day + dt.timedelta(days=6))})",
                )
                for day in islice(
                    recurring(date_from, "weekly"),
                    _week_count(
                        date_from,
                        [*(self.instance.weeks or ()), *initial.get("weeks", ())],
                    ),
                )
            ],
            # A calendar of weeks in the browser (weeks.js)
            widget=forms.SelectMultiple(attrs={"size": 20, "data-weeks": ""}),
            initial=self.instance.weeks or [monday()],
            coerce=parse_date,
        )

    def clean(self):
        data = super().clean()
        # Like planned work
        if not self.instance.pk and self.project.closed_on:
            raise forms.ValidationError(_("The project is closed."))
        if (weeks := data.get("weeks")) and future_weeks_on_closed_project(
            self.project, self.instance.weeks or [], weeks
        ):
            self.add_error("weeks", _("The project is closed."))
        # The model checks the stored weeks, the form assigns them when saving
        if weeks and (
            too_late := weeks_too_far_ahead(self.instance.weeks or [], weeks)
        ):
            self.add_error("weeks", too_far_ahead_message(too_late))

        # Only when new or when the weeks or the milestone change, so that
        # saving the work unchanged isn't blocked
        if (
            (weeks := data.get("weeks"))
            and (milestone := data.get("milestone"))
            and (
                not self.instance.pk or {"weeks", "milestone"} & set(self.changed_data)
            )
        ):
            if after := [week for week in weeks if week >= monday(milestone.date)]:
                self.add_warning(
                    _(
                        "The milestone is scheduled on %(date)s, but work is"
                        " planned in the same or following week(s): %(weeks)s"
                    )
                    % {
                        "date": local_date_format(milestone.date),
                        "weeks": ", ".join(
                            f"{local_date_format(week)} - "
                            f"{local_date_format(week + dt.timedelta(days=6))}"
                            for week in after
                        ),
                    },
                    code="weeks-after-milestone",
                )
        return data

    def save(self):
        instance = super().save(commit=False)
        if not instance.pk:
            instance.created_by = self.request.user
        instance.weeks = self.cleaned_data.get("weeks")
        if not instance.pk:
            instance.created_by = self.request.user
        instance.save()
        return instance


class PlannedWorkBatchForm(Form):
    def __init__(self, *args, **kwargs):
        self._work = kwargs.pop("work").order_by("weeks")
        super().__init__(*args, **kwargs)

        today = dt.date.today()
        self.fields["work"] = forms.ModelMultipleChoiceField(
            self._work,
            label=capfirst(_("planned work")),
            initial=[work.id for work in self._work if work.weeks[0] > today],
            # widget=forms.CheckboxSelectMultiple,
            widget=forms.SelectMultiple(attrs={"size": 10}),
        )
        # At most ten years, like the planning shows
        self.fields["move_by_weeks"] = forms.IntegerField(
            label=_("Move by weeks"), initial=0, min_value=-520, max_value=520
        )
        self.fields["assign_to"] = forms.ModelChoiceField(
            User.objects.active(),
            label=_("Assign to"),
            required=False,
        )
        self.fields["project"] = forms.ModelChoiceField(
            Project.objects.open(),
            label=_("Move to project"),
            required=False,
        )
        self.fields["provisional"] = forms.NullBooleanField(
            label=_("Is work provisional?"),
            required=False,
        )
        self.fields["delete"] = forms.BooleanField(
            label=_("Delete planned work entries?"),
            required=False,
        )

    def clean(self):
        data = super().clean()
        if data.get("delete"):
            return data

        work = data.get("work", ())
        # Moving to another project removes the offer and the milestone, the
        # checks below concern the work staying on its project
        staying = [unit for unit in work if not self._moves(unit)]

        if move_by_weeks := data.get("move_by_weeks"):
            delta = dt.timedelta(days=7 * move_by_weeks)
            if too_late := sorted({
                week
                for unit in work
                for week in weeks_too_far_ahead(
                    unit.weeks, [week + delta for week in unit.weeks]
                )
            }):
                self.add_error("move_by_weeks", too_far_ahead_message(too_late))

        if (move_by_weeks := data.get("move_by_weeks")) and staying:
            delta = dt.timedelta(days=7 * move_by_weeks)
            moved = {unit: [week + delta for week in unit.weeks] for unit in staying}
            if any(
                future_weeks_on_closed_project(unit.project, unit.weeks, weeks)
                for unit, weeks in moved.items()
            ):
                self.add_error("move_by_weeks", _("The project is closed."))
            if after := [
                unit
                for unit, weeks in moved.items()
                if unit.milestone
                and any(week >= monday(unit.milestone.date) for week in weeks)
            ]:
                self.add_warning(
                    _(
                        "The following work would be planned in or after the"
                        " week of its milestone: %(work)s"
                    )
                    % {"work": ", ".join(str(unit) for unit in after)},
                    code="weeks-after-milestone",
                )

        delta = dt.timedelta(days=7 * (move_by_weeks or 0))
        if after := [
            str(warning)
            for unit in work
            if (
                warning := logging_until_warning(
                    data["project"] if self._moves(unit) else unit.project,
                    [] if self._moves(unit) else unit.weeks,
                    [week + delta for week in unit.weeks],
                )
            )
        ]:
            self.add_warning(
                # Often the same project and weeks
                " ".join(dict.fromkeys(after)),
                code="weeks-after-logging-until",
            )

        if move_by_weeks or data.get("assign_to"):
            delta = dt.timedelta(days=7 * (move_by_weeks or 0))
            outside = []
            for unit in work:
                user = data.get("assign_to") or unit.user
                if weeks := weeks_outside_employment(
                    user, [week + delta for week in unit.weeks]
                ):
                    outside.append(outside_employment_message(user, weeks))
            if outside:
                self.add_warning(" ".join(outside), code="weeks-outside-employment")

        # Work can't be split: its past weeks go to the new person too, which
        # changes the past of planning vs. logbook
        if (assign_to := data.get("assign_to")) and (
            past := [
                unit
                for unit in work
                if unit.user_id != assign_to.pk and unit.weeks[0] < monday()
            ]
        ):
            self.add_warning(past_weeks_message(past), code="past-weeks")

        if declined := [
            unit for unit in staying if unit.offer and unit.offer.is_declined
        ]:
            self.add_warning(
                _("The following work belongs to declined offers: %(work)s")
                % {"work": ", ".join(str(unit) for unit in declined)},
                code="offer-is-declined",
            )
        return data

    def _moves(self, unit):
        """Whether the work moves to another project"""
        project = self.cleaned_data.get("project")
        return bool(project) and unit.project_id != project.pk

    def process(self):
        """Returns the IDs of the milestones deleted because their work was
        deleted or moved"""
        data = self.cleaned_data
        work = data["work"]
        milestone_ids = {unit.milestone_id for unit in work}

        if data.get("delete"):
            work.delete()
            return delete_emptied_milestones(milestone_ids)

        if move_by_weeks := data.get("move_by_weeks"):
            delta = dt.timedelta(days=7 * move_by_weeks)
            for unit in work:
                unit.weeks = [week + delta for week in unit.weeks]
        if assign_to := data.get("assign_to"):
            for unit in work:
                unit.user = assign_to
        moves = {unit.pk for unit in work if self._moves(unit)}
        if project := data.get("project"):
            for unit in work:
                if unit.pk in moves:
                    unit.project = project
                    unit.offer = None
                    unit.milestone = None
        if (is_provisional := data.get("provisional")) in {True, False}:
            for unit in work:
                unit.is_provisional = is_provisional

        for unit in work:
            unit.save()
        if moves:
            return delete_emptied_milestones(milestone_ids)
        return []
