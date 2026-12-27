import datetime as dt
from collections import defaultdict
from decimal import Decimal
from urllib.parse import urlencode

from django import forms
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import Team, User
from workbench.awt.changes import (
    ABSENCE_WARNING,
    PAST_MONTHS_ABSENCES,
    in_completed_month,
    is_reported_move,
    personnel_administration,
)
from workbench.awt.models import Absence, Holiday, Year
from workbench.tools.formats import days as format_days
from workbench.tools.forms import Form, ModelForm, Textarea, WarningsForm, add_prefix
from workbench.tools.validation import monday
from workbench.tools.xlsx import WorkbenchXLSXDocument


class AbsenceSearchForm(Form):
    u = forms.TypedChoiceField(
        coerce=int,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    reason = forms.ChoiceField(
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        choices=[("", _("All reasons")), *Absence.REASON_CHOICES],
        label="",
    )
    s = forms.ChoiceField(
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        choices=[("", _("All states")), ("unconfirmed", _("Unconfirmed"))],
        label="",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["u"].choices = User.objects.choices(
            collapse_inactive=False, myself=True
        )

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.visible_to(self.request.user)
        if data.get("u") == -1:
            queryset = queryset.filter(user=self.request.user)
        elif data.get("u"):
            queryset = queryset.filter(user=data.get("u"))
        if data.get("reason"):
            queryset = queryset.filter(reason=data.get("reason"))
        if data.get("s") == "unconfirmed":
            queryset = queryset.unconfirmed()
        return queryset.select_related("user")

    def response(self, request, queryset):
        if (
            request.GET.get("export") == "xlsx"
            # The export contains the descriptions of sickness absences
            and request.user.features[FEATURES.PERSONNEL_ADMINISTRATION]
        ):
            xlsx = WorkbenchXLSXDocument()
            xlsx.table_from_queryset(queryset)
            return xlsx.to_response("absences.xlsx")
        return None


def weekdays(starts_on, ends_on):
    """Mondays to Fridays from ``starts_on`` to ``ends_on`` (inclusive)"""
    return sum(
        (starts_on + dt.timedelta(days=i)).weekday() < 5
        for i in range((ends_on - starts_on).days + 1)
    )


def working_days(user, starts_on, ends_on):
    """Weekdays less the holidays of the user's working time model; several
    holidays on the same day (public and company) free that day once"""
    days = weekdays(starts_on, ends_on)
    if user:
        free = defaultdict(lambda: Decimal(0))
        for holiday in Holiday.objects.filter(
            working_time_model=user.working_time_model_id,
            date__range=[starts_on, ends_on],
        ):
            if holiday.date.weekday() < 5:
                free[holiday.date] += holiday.fraction
        days -= sum(min(fraction, 1) for fraction in free.values())
    return days


def employed(user, starts_on, ends_on):
    """Whether the user's employments cover all days from starts_on to
    ends_on; users without employments aren't in the annual working time"""
    if not user.employments.exists():
        return True
    day = starts_on
    for employment in user.employments.filter(
        date_from__lte=ends_on, date_until__gte=starts_on
    ).order_by("date_from"):
        if employment.date_from > day:
            return False
        # Open-ended employments end on dt.date.max, don't add to it
        if employment.date_until >= ends_on:
            return True
        day = max(day, employment.date_until + dt.timedelta(days=1))
    return False


@add_prefix("modal")
class AbsenceForm(ModelForm, WarningsForm):
    user_fields = default_to_current_user = ("user",)

    class Meta:
        model = Absence
        fields = ["user", "starts_on", "ends_on", "days", "reason", "description"]
        widgets = {"description": Textarea({"rows": 2})}

    def __init__(self, *args, **kwargs):
        initial = kwargs.setdefault("initial", {})
        request = kwargs["request"]
        for field in ["user", "starts_on", "ends_on", "days", "reason", "description"]:
            if value := request.GET.get(field):
                initial[field] = value

        super().__init__(*args, **kwargs)
        # A sickness absence with a description which is replaced, see clean()
        self.replaces = (
            Absence.objects.filter(pk=pk).first()
            if not self.instance.pk
            and (pk := request.GET.get("replaces", "")).isdecimal()
            else None
        )
        # Also people who left (e.g. their last absences), not anonymized ones
        self.fields["user"].queryset = User.objects.filter(anonymized_on=None)
        self.fields["user"].choices = User.objects.choices(collapse_inactive=False)
        self.fields["days"].help_text = format_html(
            '<a href="#" data-hours-button="{hours}">{hours}</a>'
            ' <a href="#" class="ms-2" data-suggested-days="{url}"'
            ' data-label="{label}" title="{title}" hidden></a>',
            hours=_("Enter hours"),
            url=reverse("awt_absence_suggested_days"),
            label=_("Suggestion: %s days"),
            title=_("Weekdays without holidays times the employment percentage"),
        )
        if not self.request.user.features[FEATURES.PERSONNEL_ADMINISTRATION]:
            # Absences can't be handed over to others, see Absence.allow_update
            if self.instance.pk:
                self.fields["user"].disabled = True
            self.fields["reason"].choices = [
                choice
                for choice in self.fields["reason"].choices
                if choice[0] != Absence.CORRECTION
            ]

    def _changed_days(self, data):
        """The start days whose working time changes, before and after (also
        of the absence replaced, which is deleted); none when only the
        description changes"""
        days = [data["starts_on"]]
        if self.replaces:
            days.append(self.replaces.starts_on)
        if self.instance.pk:
            if all(
                data.get(field) == getattr(self.instance, field)
                for field in ["user", "starts_on", "ends_on", "days", "reason"]
            ):
                return []
            days.append(self.instance.starts_on)
        return days

    def _changes_past_years(self, data):
        """Whether the working time of a past year changes, before or after
        (absences don't span the year end)"""
        days = self._changed_days(data)
        return bool(days) and min(days).year < dt.date.today().year

    def _changes_own_completed_months(self, data):
        """Whether your own working time of a completed month changes;
        changes of others are reported to personnel administration"""
        own = data["user"] == self.request.user and (
            not self.instance.pk or self.instance.user == self.request.user
        )
        return (
            own
            and Absence.CORRECTION not in {self.instance.reason, data.get("reason")}
            and any(in_completed_month(day) for day in self._changed_days(data))
        )

    def _reported_to_personnel_administration(self, data):
        """Whether ``changes_by_others_mails()`` will list this change"""
        if not data.get("user") or not data.get("starts_on"):
            return False
        before = self.instance.user if self.instance.pk else None
        if {before, data["user"]} - {None} == {self.request.user}:
            return False
        if Absence.CORRECTION in {self.instance.reason, data.get("reason")}:
            return False
        if self.instance.pk and not (
            {"user", "days", "reason"} & set(self.changed_data)
            or any(
                is_reported_move(
                    getattr(self.instance, field) or self.instance.starts_on,
                    data.get(field) or data["starts_on"],
                )
                for field in ["starts_on", "ends_on"]
            )
        ):
            return False
        return bool(personnel_administration())

    def clean(self):
        data = super().clean()
        if (days := data.get("days")) is not None and (
            days == 0 or (days < 0 and data.get("reason") != Absence.CORRECTION)
        ):
            self.add_error(
                "days",
                _("Absences need days, only corrections may be negative."),
            )
        if (starts_on := data.get("starts_on")) and (user := data.get("user")):
            today = dt.date.today()
            if not user.features[FEATURES.LATE_LOGGING] and starts_on.year < today.year:
                self.add_error(
                    "starts_on", _("Creating absences for past years is not allowed.")
                )

            elif self._changes_past_years(data):
                self.add_warning(
                    _(
                        "Changing absences of past years has effects on financial"
                        " statements, carry-forward entries etc. Are you sure?"
                    )
                    if self.instance.pk
                    else _(
                        "Creating absences for past years has effects on financial"
                        " statements, carry-forward entries etc. Are you sure?"
                    ),
                    code="past-years-absences",
                )

            elif self._changes_own_completed_months(data):
                self.add_warning(PAST_MONTHS_ABSENCES, code="past-months-absences")

            elif (starts_on - today).days > 366 and (
                not self.instance.pk or "starts_on" in self.changed_data
            ):
                self.add_warning(
                    _(
                        "Impressive planning skills or wrong date?"
                        " Absence starts in more than one year."
                    ),
                    code="impressive-planning-skills",
                )

        if (
            (starts_on := data.get("starts_on"))
            and (user := data.get("user"))
            and data.get("reason") != Absence.CORRECTION
            and {"user", "starts_on", "ends_on"} & set(self.changed_data)
            and not employed(user, starts_on, data.get("ends_on") or starts_on)
        ):
            self.add_warning(
                _(
                    "%(user)s isn't employed during the whole absence. Absences"
                    " outside employments count as working time anyway."
                )
                % {"user": user},
                code="outside-employment",
            )

        if (
            (starts_on := data.get("starts_on"))
            and (days := data.get("days")) is not None
            and data.get("reason") != Absence.CORRECTION
            and {"starts_on", "ends_on", "days", "reason"} & set(self.changed_data)
        ):
            ends_on = data.get("ends_on") or starts_on
            available = working_days(data.get("user"), starts_on, ends_on)
            if ends_on >= starts_on and days > available:
                self.add_warning(
                    _(
                        "The absence has more days (%(days)s) than its period has"
                        " working days (%(weekdays)s)."
                    )
                    % {
                        "days": format_days(days),
                        "weekdays": format_days(Decimal(available)),
                    },
                    code="more-days-than-weekdays",
                )

        if self._reported_to_personnel_administration(data):
            self.add_warning(ABSENCE_WARNING, code="absence-of-others")

        # Only sickness descriptions are private. A new absence without the
        # description replaces the absence instead.
        if (
            self.instance.pk
            and self.instance.reason == Absence.SICKNESS
            and data.get("reason") not in {None, Absence.SICKNESS}
            and data.get("description")
        ):
            params = {
                "user": self.instance.user_id,
                "starts_on": data.get("starts_on"),
                "ends_on": data.get("ends_on"),
                "days": data.get("days"),
                "reason": data["reason"],
                "replaces": self.instance.pk,
            }
            self.add_error(
                "reason",
                format_html(
                    '{} <a href="{}?{}" data-modal>{}</a>',
                    _(
                        "The description would become visible to everyone when"
                        " the reason isn't sickness anymore."
                    ),
                    Absence.urls["create"],
                    urlencode({
                        key: value for key, value in params.items() if value is not None
                    }),
                    _("Replace the absence with a new one without the description"),
                ),
            )

        if self.replaces and not Absence.allow_delete(self.replaces, self.request):
            raise forms.ValidationError(_("You cannot replace this absence."))

        return data

    def save(self, *args, **kwargs):
        self.instance.update_confirmation(
            self.request.user, changed_fields=self.changed_data
        )
        instance = super().save(*args, **kwargs)
        if self.replaces:
            self.replaces.delete()
        return instance


class CalendarFilterForm(Form):
    team = forms.ModelChoiceField(
        Team.objects.all(), empty_label=_("Everyone"), label="", required=False
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["year"] = forms.ChoiceField(
            label="",
            required=False,
            choices=[("", _("Next 12 months"))]
            + [
                (str(year), str(year))
                for year in sorted(
                    Year.objects
                    .filter(year__lte=dt.date.today().year)
                    .order_by()
                    .values_list("year", flat=True)
                    .distinct(),
                    reverse=True,
                )
            ],
        )

    def users(self):
        """Active users, or those employed in the year, also people who left
        since"""
        from workbench.awt.reporting import active_users

        data = self.cleaned_data
        queryset = (
            active_users(int(data["year"]))
            if data.get("year")
            else User.objects.active()
        )
        if data.get("team"):
            queryset = queryset.filter(teams=data.get("team"))
        return queryset

    def date_range(self):
        """The year, or the twelve months from the previous week on"""
        year = self.cleaned_data["year"]
        if not year:
            start = monday() - dt.timedelta(days=7)
            return start, start + dt.timedelta(days=366)
        return dt.date(int(year), 1, 1), dt.date(int(year), 12, 31)
