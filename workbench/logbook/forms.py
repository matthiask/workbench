import datetime as dt
from collections import defaultdict

from django import forms
from django.conf import settings
from django.contrib import messages
from django.db.models import F, Q, Sum
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.html import format_html, mark_safe
from django.utils.text import capfirst
from django.utils.timezone import localtime
from django.utils.translation import gettext, gettext_lazy as _, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.awt.changes import (
    HOURS_WARNING,
    is_reported_move,
    personnel_administration,
)
from workbench.contacts.models import Organization
from workbench.expenses.models import ExchangeRates
from workbench.invoices.models import Invoice, Service as InvoiceService
from workbench.logbook.celebrations import celebrate
from workbench.logbook.models import (
    HOURS_FOR_INVOICING,
    Break,
    LoggedCost,
    LoggedHours,
    breaks_lock,
)
from workbench.offers.models import Offer
from workbench.projects.models import Campaign, InternalType, Project, Service
from workbench.reporting.utils import sum_by
from workbench.services.models import ServiceType
from workbench.timer.models import Timestamp
from workbench.tools.formats import Z1, Z2, currency, hours, local_date_format
from workbench.tools.forms import (
    Autocomplete,
    ComboboxSelect,
    DateInput,
    Form,
    ModelForm,
    Textarea,
    add_prefix,
    querystring,
    same_text,
)
from workbench.tools.validation import (
    in_days,
    is_only_url,
    is_title_specific,
    logbook_lock,
    monday,
    raise_if_errors,
)
from workbench.tools.xlsx import WorkbenchXLSXDocument


class DetectedTimestampForm(forms.Form):
    detected_ends_at = forms.CharField()

    def clean_detected_ends_at(self):
        data = self.cleaned_data.get("detected_ends_at")
        try:
            value = parse_datetime(data)
        except ValueError:  # Well-formed, but e.g. February 30th
            value = None
        if not value:
            raise forms.ValidationError("Invalid value '%s'" % data)
        return value

    def build_if_valid(self, **kwargs):
        if self.is_valid():
            kwargs.setdefault("notes", gettext("<detected>"))
            return Timestamp(
                type=Timestamp.STOP,
                created_at=self.cleaned_data["detected_ends_at"],
                **kwargs,
            )
        return None


def filter_invoice(form, queryset):
    """Entries of an invoice, a hidden filter of the logbook search forms"""
    if invoice := form.cleaned_data.get("invoice"):
        form.hidden_filters.append((
            f"{capfirst(invoice._meta.verbose_name)}: {invoice}",
            querystring(form.request.GET, invoice=""),
        ))
        queryset = queryset.filter(invoice_service__invoice=invoice)
    return queryset


class LoggedHoursSearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    rendered_by = forms.TypedChoiceField(
        coerce=int,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    project = forms.ModelChoiceField(
        queryset=Project.objects.all(),
        required=False,
        widget=Autocomplete(model=Project),
        label="",
    )
    organization = forms.ModelChoiceField(
        queryset=Organization.objects.all(),
        required=False,
        widget=Autocomplete(model=Organization, include_archived=True),
        label="",
    )
    date_from = forms.DateField(widget=DateInput, required=False, label="")
    date_until = forms.DateField(
        widget=DateInput, required=False, label=mark_safe("&ndash;")
    )
    service = forms.ModelChoiceField(
        queryset=Service.objects.all(),
        required=False,
        widget=forms.HiddenInput,
        label="",
    )
    campaign = forms.ModelChoiceField(
        queryset=Campaign.objects.all(),
        required=False,
        widget=forms.HiddenInput,
        label="",
    )
    offer = forms.IntegerField(required=False, widget=forms.HiddenInput, label="")
    invoice = forms.ModelChoiceField(
        queryset=Invoice.objects.all(),
        required=False,
        widget=forms.HiddenInput,
        label="",
    )
    not_archived = forms.BooleanField(
        required=False, widget=forms.HiddenInput, label=""
    )
    internal_type = forms.IntegerField(
        required=False, widget=forms.HiddenInput, label=""
    )
    hours_for_invoicing = forms.BooleanField(
        required=False, widget=forms.HiddenInput, label=""
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["rendered_by"].choices = User.objects.choices(
            collapse_inactive=False, myself=True, include=self.data.get("rendered_by")
        )

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.search(data.get("q"))
        if data.get("rendered_by") == -1:
            queryset = queryset.filter(rendered_by=self.request.user)
        elif data.get("rendered_by"):
            queryset = queryset.filter(rendered_by=data.get("rendered_by"))
        if data.get("project"):
            queryset = queryset.filter(service__project=data.get("project"))
        if data.get("organization"):
            queryset = queryset.filter(
                service__project__customer=data.get("organization")
            )
        if data.get("date_from"):
            queryset = queryset.filter(rendered_on__gte=data.get("date_from"))
        if data.get("date_until"):
            queryset = queryset.filter(rendered_on__lte=data.get("date_until"))

        # "hidden" filters
        self.hidden_filters = []
        if data.get("service"):
            service = data.get("service")
            self.hidden_filters.append(
                (
                    f"{capfirst(service._meta.verbose_name)}: {service}",
                    querystring(self.request.GET, service=""),
                ),
            )
            queryset = queryset.filter(service=service)
        if data.get("campaign"):
            campaign = data.get("campaign")
            self.hidden_filters.append(
                (
                    f"{capfirst(campaign._meta.verbose_name)}: {campaign}",
                    querystring(self.request.GET, campaign=""),
                ),
            )
            queryset = queryset.filter(service__project__campaign=campaign)
        if data.get("offer") == 0:
            self.hidden_filters.append((
                _("No offer"),
                querystring(self.request.GET, offer=""),
            ))
            queryset = queryset.filter(service__offer__isnull=True)
        elif data.get("offer"):
            offer = Offer.objects.filter(pk=data.get("offer")).first()
            self.hidden_filters.append(
                (
                    f"{capfirst(Offer._meta.verbose_name)}: {offer or '–'}",
                    querystring(self.request.GET, offer=""),
                ),
            )
            # Not the object: None (deleted since) would mean without offer
            queryset = queryset.filter(service__offer=data["offer"])
        queryset = filter_invoice(self, queryset)
        if data.get("not_archived"):
            self.hidden_filters.append((
                _("Not assigned to an invoice"),
                querystring(self.request.GET, not_archived=""),
            ))
            queryset = queryset.filter(archived_at__isnull=True)
        if data.get("hours_for_invoicing"):
            self.hidden_filters.append((
                _("With hours for invoicing"),
                querystring(self.request.GET, hours_for_invoicing=""),
            ))
            queryset = queryset.filter(hours_for_invoicing__isnull=False)
        if data.get("internal_type") == -1:
            self.hidden_filters.append((
                _("External"),
                querystring(self.request.GET, internal_type=""),
            ))
            queryset = queryset.exclude(service__project__type=Project.INTERNAL)
        elif pk := data.get("internal_type"):
            internal_type = InternalType.objects.filter(pk=pk).first()
            self.hidden_filters.append((
                "{}: {}".format(
                    capfirst(InternalType._meta.verbose_name),
                    internal_type.name if internal_type else "–",
                ),
                querystring(self.request.GET, internal_type=""),
            ))
            queryset = queryset.filter(service__project__internal_type=pk)

        return queryset.select_related(
            "service__project__owned_by", "rendered_by", "timestamp"
        )

    def page_context(self, queryset, page):
        """The totals of the days shown, also of those continued on another
        page"""
        return {
            "day_totals": sum_by(
                queryset.filter(rendered_on__in={hours.rendered_on for hours in page}),
                key="rendered_on",
                field="hours",
                default=Z1,
            )
        }

    def response(self, request, queryset):
        if request.GET.get("export") == "xlsx":
            xlsx = WorkbenchXLSXDocument()
            xlsx.logged_hours(queryset)
            return xlsx.to_response("hours.xlsx")
        return None

    def totals(self, queryset):
        return queryset.order_by().aggregate(
            total_hours=Sum("hours", default=Z1),
            total_hours_for_invoicing=Sum(HOURS_FOR_INVOICING, default=Z1),
        )


class LoggedCostSearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    rendered_by = forms.TypedChoiceField(
        coerce=int,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    project = forms.ModelChoiceField(
        queryset=Project.objects.all(),
        required=False,
        widget=Autocomplete(model=Project),
        label="",
    )
    organization = forms.ModelChoiceField(
        queryset=Organization.objects.all(),
        required=False,
        widget=Autocomplete(model=Organization, include_archived=True),
        label="",
    )
    expenses = forms.BooleanField(required=False, label=_("expenses"))
    date_from = forms.DateField(widget=DateInput, required=False, label="")
    date_until = forms.DateField(
        widget=DateInput, required=False, label=mark_safe("&ndash;")
    )
    service = forms.ModelChoiceField(
        queryset=Service.objects.all(),
        required=False,
        widget=forms.HiddenInput,
        label="",
    )
    campaign = forms.ModelChoiceField(
        queryset=Campaign.objects.all(),
        required=False,
        widget=forms.HiddenInput,
        label="",
    )
    offer = forms.IntegerField(required=False, widget=forms.HiddenInput, label="")
    invoice = forms.ModelChoiceField(
        queryset=Invoice.objects.all(),
        required=False,
        widget=forms.HiddenInput,
        label="",
    )
    not_archived = forms.BooleanField(
        required=False, widget=forms.HiddenInput, label=""
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["rendered_by"].choices = User.objects.choices(
            collapse_inactive=False, myself=True, include=self.data.get("rendered_by")
        )

        if not self.request.user.features[FEATURES.EXPENSES]:
            self.fields.pop("expenses")

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.search(data.get("q"))
        if data.get("rendered_by") == -1:
            queryset = queryset.filter(rendered_by=self.request.user)
        elif data.get("rendered_by"):
            queryset = queryset.filter(rendered_by=data.get("rendered_by"))
        if data.get("project"):
            queryset = queryset.filter(service__project=data.get("project"))
        if data.get("organization"):
            queryset = queryset.filter(
                service__project__customer=data.get("organization")
            )
        if data.get("expenses"):
            queryset = queryset.filter(are_expenses=True)
        if data.get("date_from"):
            queryset = queryset.filter(rendered_on__gte=data.get("date_from"))
        if data.get("date_until"):
            queryset = queryset.filter(rendered_on__lte=data.get("date_until"))

        # "hidden" filters
        self.hidden_filters = []
        if data.get("service"):
            service = data.get("service")
            self.hidden_filters.append(
                (
                    f"{capfirst(service._meta.verbose_name)}: {service}",
                    querystring(self.request.GET, service=""),
                ),
            )
            queryset = queryset.filter(service=service)
        if data.get("campaign"):
            campaign = data.get("campaign")
            self.hidden_filters.append(
                (
                    f"{capfirst(campaign._meta.verbose_name)}: {campaign}",
                    querystring(self.request.GET, campaign=""),
                ),
            )
            queryset = queryset.filter(service__project__campaign=campaign)
        if data.get("offer") == 0:
            self.hidden_filters.append((
                _("No offer"),
                querystring(self.request.GET, offer=""),
            ))
            queryset = queryset.filter(service__offer__isnull=True)
        elif data.get("offer"):
            offer = Offer.objects.filter(pk=data.get("offer")).first()
            self.hidden_filters.append(
                (
                    f"{capfirst(Offer._meta.verbose_name)}: {offer or '–'}",
                    querystring(self.request.GET, offer=""),
                ),
            )
            # Not the object: None (deleted since) would mean without offer
            queryset = queryset.filter(service__offer=data["offer"])
        queryset = filter_invoice(self, queryset)
        if data.get("not_archived"):
            self.hidden_filters.append((
                _("Not assigned to an invoice"),
                querystring(self.request.GET, not_archived=""),
            ))
            queryset = queryset.filter(archived_at__isnull=True)

        return queryset.select_related("service__project__owned_by", "rendered_by")

    def response(self, request, queryset):
        if request.GET.get("export") == "xlsx":
            xlsx = WorkbenchXLSXDocument()
            xlsx.logged_costs(queryset)
            return xlsx.to_response("costs.xlsx")
        return None

    def totals(self, queryset):
        return queryset.order_by().aggregate(
            total_cost=Sum("cost", default=Z2),
            total_third_party_costs=Sum("third_party_costs", default=Z2),
        )


def hours_for_invoicing_much_higher(hours, hours_for_invoicing):
    """Up to 2h extra are always fine, and up to three times the time spent
    unless that's more than a working day extra"""
    extra = hours_for_invoicing - hours
    return extra > 8 or (extra > 2 and hours_for_invoicing > 3 * hours)


# More hours on a day warn
MANY_HOURS = 20


def past_year(day):
    """Costs of a past year, except those of the previous year until the end
    of January (receipts of December)"""
    today = dt.date.today()
    if today.month == 1 and day.year == today.year - 1:
        return False
    return day.year < today.year


class LoggingMixin:
    def _logging_until_hint(self):
        if (until := self.project.logging_until) and until < dt.date.today():
            self.fields["rendered_on"].help_text = _(
                "Logging on this project is possible until %s."
            ) % local_date_format(until)

    def _logging_until_error(self, data):
        """Entries dated later may be corrected, but neither added nor moved
        to another day after the project's last one"""
        day = data.get("rendered_on")
        # changed_data needs the hidden initial value of fields with a default
        if self.instance.pk and day == self.instance.rendered_on:
            return None
        return self.project.logging_until_error(day)

    def _logging_services(self):
        """The services which allow logging and the entry's own: entries may
        stay on services which don't allow logging anymore"""
        services = self.project.services.logging()
        if self.instance.service_id:
            services |= self.project.services.filter(pk=self.instance.service_id)
        return services


@add_prefix("modal")
class LoggedHoursForm(LoggingMixin, ModelForm):
    user_fields = default_to_current_user = ("rendered_by",)
    # The next page view celebrates new hours; not the API's (``dry_run``
    # would celebrate what's rolled back)
    celebrate = True

    service_title = forms.CharField(label=_("title"), required=False, max_length=200)
    service_description = forms.CharField(
        label=_("description"), required=False, widget=Textarea({"rows": 2})
    )
    service_external_reference = forms.URLField(
        label=capfirst(_("external reference")), required=False, max_length=500
    )
    service_type = forms.ModelChoiceField(
        ServiceType.objects.all(), label=ServiceType._meta.verbose_name, required=False
    )
    service_offer = forms.ModelChoiceField(
        Offer.objects.none(), label=capfirst(_("offer")), required=False
    )

    class Meta:
        model = LoggedHours
        fields = (
            "rendered_by",
            "rendered_on",
            "service",
            "hours",
            "hours_for_invoicing",
            "description",
        )
        widgets = {"description": Textarea({"rows": 2})}

    def __init__(self, *args, **kwargs):  # noqa: C901
        self.project = kwargs.pop("project", None)
        if self.project:
            initial = kwargs.setdefault("initial", {})
            request = kwargs["request"]

            if pk := request.GET.get("copy"):
                try:
                    hours = LoggedHours.objects.get(pk=pk)
                except LoggedHours.DoesNotExist, TypeError, ValueError:
                    pass
                else:
                    initial.update({
                        "service": hours.service_id,
                        "rendered_on": hours.rendered_on.isoformat(),
                        "hours": hours.hours,
                        "hours_for_invoicing": hours.hours_for_invoicing,
                        "description": hours.description,
                    })

            for field in ["description", "hours", "rendered_on", "service"]:
                if value := request.GET.get(field):
                    initial[field] = value

            if not initial.get("hours") and request.user.hours_since_latest <= 12:
                initial.setdefault("hours", request.user.hours_since_latest)

            if not initial.get("service"):
                latest_on_project = (
                    LoggedHours.objects
                    .filter(rendered_by=request.user, service__project=self.project)
                    .order_by("-created_at")
                    .first()
                )
                if latest_on_project:
                    initial.setdefault("service", latest_on_project.service_id)

        else:
            self.project = kwargs["instance"].service.project

        super().__init__(*args, **kwargs)
        # The choices contain the services which allow logging, the
        # queryset (which validates) at least only those of the project
        self.fields["service"].queryset = self.project.services.all()
        self._logging_until_hint()
        self.fields["service"].widget = ComboboxSelect()
        self.fields["service"].choices = self._logging_services().choices_with_pins(
            project=self.project, user=self.request.user
        )
        self.fields["service"].required = False
        if len(self.fields["service"].choices) > 1 and not self.request.POST.get(
            "modal-service_title"
        ):
            self.hide_new_service = True
            self.fields["service"].widget.attrs["autofocus"] = True
        else:
            self.fields["service_title"].widget.attrs["autofocus"] = True

        # New services may be added to offers which receive services and
        # allow logging (not budget retainers), numbered in ascending order
        self.fields["service_offer"].queryset = self.project.offers.filter(
            status__lte=Offer.SERVICE_GROUP,
            work_completed_on__isnull=True,
            is_budget_retainer=False,
        ).order_by("_code")
        if not self.fields["service_offer"].queryset.exists():
            self.fields.pop("service_offer")

        if self.instance.pk:
            self.fields.pop("service_title")
            self.fields.pop("service_description")
            self.fields.pop("service_external_reference")
            self.fields.pop("service_type")
            self.fields.pop("service_offer", None)
            if (
                not self.instance.rendered_by.features[FEATURES.LATE_LOGGING]
                and self.instance.rendered_on < logbook_lock()
            ):
                self.fields["hours"].disabled = True
                self.fields["rendered_by"].disabled = True
                self.fields["rendered_on"].disabled = True
            # Can be changed late (after the logbook has been locked), but not
            # after invoicing: the invoice wouldn't match the logbook anymore
            if self.instance.archived_at:
                for field in [
                    "service",
                    "hours",
                    "hours_for_invoicing",
                    "rendered_by",
                    "rendered_on",
                ]:
                    self.fields[field].disabled = True

        else:
            if self.project.flat_rate is not None:
                self.fields.pop("service_type")

        self.progress_on_selectable_services = {
            row["id"]: {
                "service_hours": float(row["service_hours"]),
                "logged_hours": float(row["loggedhours__hours__sum"] or 0),
                "surcharge": float(row["surcharge"] or 0),
            }
            for row in self.project.services
            .logging()
            .order_by()
            .values("id", "service_hours")
            .annotate(
                Sum("loggedhours__hours"),
                surcharge=Sum(
                    F("loggedhours__hours_for_invoicing") - F("loggedhours__hours"),
                    filter=Q(
                        loggedhours__hours_for_invoicing__gt=F("loggedhours__hours")
                    ),
                ),
            )
        }

    def _changes_past_years(self, data):
        """Whether the working time of a past year changes, before or after"""
        if not data.get("rendered_on"):
            return False
        days = [data["rendered_on"]]
        if self.instance.pk:
            if all(
                data.get(field) == getattr(self.instance, field)
                for field in ["rendered_on", "rendered_by", "hours"]
            ):
                return False
            days.append(self.instance.rendered_on)
        return min(days).year < dt.date.today().year

    def _reported_to_personnel_administration(self, data):
        """Whether ``changes_by_others_mails()`` will list this change"""
        if not data.get("rendered_by"):
            return False
        before = self.instance.rendered_by if self.instance.pk else None
        if {before, data["rendered_by"]} - {None} == {self.request.user}:
            return False
        if self.instance.pk and not (
            {"hours", "rendered_by"} & set(self.changed_data)
            or (
                "rendered_on" in self.changed_data
                and data.get("rendered_on")
                and is_reported_move(self.instance.rendered_on, data["rendered_on"])
            )
        ):
            return False
        return bool(personnel_administration())

    def clean(self):  # noqa: C901
        data = super().clean()
        errors = {}
        if not data.get("service") and not data.get("service_title"):
            errors["service"] = _(
                "This field is required unless you create a new service."
            )
        elif data.get("service") and data.get("service_title"):
            errors["service"] = _(
                "Deselect the existing service if you want to create a new service."
            )
        elif (
            data.get("service")
            and (not self.instance.pk or "service" in self.changed_data)
            and not data["service"].is_logging_allowed()
        ):
            # The choices only contain services which allow logging, but the
            # field's queryset doesn't, so validate this explicitly.
            errors["service"] = _("Logging is not allowed on this service anymore.")
        if self.project.closed_on:
            if self.project.is_logbook_locked:
                errors["__all__"] = _("This project has been closed too long ago.")
            else:
                self.add_warning(
                    _("This project has been closed recently."), code="project-closed"
                )
        if self.instance.invoice_service:
            self.add_warning(
                _("This entry is already part of an invoice."), code="part-of-invoice"
            )
        if data.get("service_title") and not is_title_specific(data["service_title"]):
            self.add_warning(
                _(
                    "This title seems awfully unspecific."
                    " Please use specific titles for services."
                ),
                code="unspecific-service",
            )
        if data.get("service_description") and is_only_url(data["service_description"]):
            self.add_warning(
                _(
                    "The description should not only contain a URL."
                    " Please use the external reference field for this."
                ),
                code="description-only-url",
            )

        if all(
            f in self.fields and data.get(f) for f in ["rendered_by", "rendered_on"]
        ) and (
            not self.instance.pk
            or {"rendered_on", "rendered_by"} & set(self.changed_data)
        ):
            if (
                data["rendered_on"] < logbook_lock()
                and not data["rendered_by"].features[FEATURES.LATE_LOGGING]
            ):
                # LATE_LOGGING only skips the check against the past
                errors["rendered_on"] = (
                    # The week may contain New Year
                    _("Hours of the past year can't be logged anymore.")
                    if data["rendered_on"] >= monday()
                    else _("Hours have to be logged in the same week.")
                )
            elif data["rendered_on"] > in_days(7):
                errors["rendered_on"] = _("That's too far in the future.")
            elif data["rendered_on"] > in_days(1):
                self.add_warning(
                    _(
                        "Logging (too) early is certainly better than logging (too) late, but are you sure this is correct?"
                    ),
                    code="maybe-too-early",
                )

            if data["rendered_by"].features[
                FEATURES.LATE_LOGGING_NAG
            ] and logbook_lock() <= data["rendered_on"] < in_days(-2):
                self.add_warning(
                    _(
                        "You are a bit late. Please try logging your hours immediately upon finishing work."
                    ),
                    code="you-are-late",
                )

        if "rendered_on" not in errors and (error := self._logging_until_error(data)):
            errors["rendered_on"] = error

        if "rendered_on" not in errors and self._changes_past_years(data):
            # Only with LATE_LOGGING, like absences of past years
            self.add_warning(
                _(
                    "Changing hours of past years has effects on the annual"
                    " working time, financial statements etc. Are you sure?"
                )
                if self.instance.pk
                else _(
                    "Logging hours in past years has effects on the annual"
                    " working time, financial statements etc. Are you sure?"
                ),
                code="past-years-hours",
            )

        if self._reported_to_personnel_administration(data):
            self.add_warning(HOURS_WARNING, code="hours-of-others")

        # Only when they change, so that confirmed entries save unchanged
        amounts_changed = not self.instance.pk or {
            "hours",
            "hours_for_invoicing",
        } & set(self.changed_data)
        if (
            data.get("hours")
            and data.get("hours_for_invoicing") is not None
            and amounts_changed
            and data["hours_for_invoicing"] < data["hours"]
        ):
            self.add_warning(
                _(
                    "The hours for invoicing are lower than the hours."
                    " Invoice all the time spent if possible."
                ),
                code="hours-for-invoicing-lower",
            )
        elif (
            data.get("hours")
            and data.get("hours_for_invoicing") is not None
            and {"hours", "hours_for_invoicing"} & set(self.changed_data)
            and hours_for_invoicing_much_higher(
                data["hours"], data["hours_for_invoicing"]
            )
        ):
            self.add_warning(
                _(
                    "The hours for invoicing are much higher than the hours."
                    " Are you sure?"
                ),
                code="hours-for-invoicing-much-higher",
            )

        # Only for one's own hours, whoever logs for others can't take
        # their break
        if (
            all(data.get(f) for f in ["rendered_by", "rendered_on", "hours"])
            and not self.instance.pk
            and data["rendered_by"] == self.request.user
        ):
            msg = data["rendered_by"].take_a_break_warning(
                day=data["rendered_on"], add=data["hours"]
            )
            if msg:
                self.add_warning(msg, code="take-a-break")

        if all(data.get(f) for f in ["rendered_by", "rendered_on", "hours"]) and (
            not self.instance.pk
            or {"rendered_by", "rendered_on", "hours"} & set(self.changed_data)
        ):
            # E.g. 75 instead of 7.5; forgotten hours logged at once may
            # add up to a lot, so only implausible days warn
            day = (
                data["hours"]
                + LoggedHours.objects
                .filter(
                    rendered_by=data["rendered_by"], rendered_on=data["rendered_on"]
                )
                .exclude(pk=self.instance.pk)
                .aggregate(hours=Sum("hours", default=Z1))["hours"]
            )
            if day > MANY_HOURS:
                self.add_warning(
                    _("That's %(hours)s on %(day)s, are you sure?")
                    % {
                        "hours": hours(day),
                        "day": local_date_format(data["rendered_on"]),
                    },
                    code="many-hours",
                )

        try:
            # The latest entry of the person the hours are logged for, also
            # when logging them for someone else
            latest = LoggedHours.objects.filter(
                Q(rendered_by=data.get("rendered_by")), ~Q(id=self.instance.id)
            ).latest("pk")
        except LoggedHours.DoesNotExist:
            pass
        else:
            fields = ["rendered_by", "rendered_on", "service", "hours"]
            if all(
                data.get(field) == getattr(latest, field) for field in fields
            ) and same_text(data.get("description"), latest.description):
                self.add_warning(
                    _("This seems to be a duplicate. Is it?"), code="maybe-duplicate"
                )

        raise_if_errors(errors)
        return data

    def save(self):
        instance = super().save(commit=False)
        is_new = not instance.pk
        celebrate_hours = (
            self.celebrate and is_new and instance.rendered_by == self.request.user
        )
        hours_before = self.request.user.hours if celebrate_hours else None
        timestamp = None
        if is_new:
            instance.created_by = self.request.user
        # Timestamps belong to the request's user, others' hours don't log them
        if is_new and instance.rendered_by == self.request.user:
            if pk := self.request.GET.get("timestamp"):
                # Not taken away from an entry logged earlier (stale page)
                timestamp = (
                    Timestamp.objects
                    .unlinked()
                    .filter(user=self.request.user, id=pk)
                    .first()
                )
            else:
                timestamp = DetectedTimestampForm(self.request.GET).build_if_valid(
                    user=self.request.user, logged_hours=instance
                )

        if not self.cleaned_data.get("service") and self.cleaned_data.get(
            "service_title"
        ):
            service = Service(
                project=self.project,
                title=self.cleaned_data["service_title"],
                description=self.cleaned_data["service_description"],
                external_reference=self.cleaned_data["service_external_reference"],
                offer=self.cleaned_data.get("service_offer"),
            )
            if self.project.flat_rate is not None:
                with override(settings.WORKBENCH.PDF_LANGUAGE):
                    service.effort_type = gettext("flat rate")
                    service.effort_rate = self.project.flat_rate
            elif service_type := self.cleaned_data.get("service_type"):
                service.effort_type = service_type.title
                service.effort_rate = service_type.hourly_rate
            service.save()
            instance.service = service
        instance.save()
        if timestamp:
            timestamp.logged_hours = instance
            timestamp.save()
        elif "rendered_by" in self.changed_data and not is_new:
            Timestamp.objects.filter(logged_hours=instance).exclude(
                user=instance.rendered_by
            ).update(logged_hours=None)
        if celebrate_hours:
            celebrate(self.request, instance, hours_before=hours_before)

        return instance


@add_prefix("modal")
class LoggedCostForm(LoggingMixin, ModelForm):
    user_fields = default_to_current_user = ("rendered_by",)

    class Meta:
        model = LoggedCost
        fields = (
            "service",
            "rendered_by",
            "rendered_on",
            "expense_currency",
            "expense_cost",
            "third_party_costs",
            "are_expenses",
            "cost",
            "description",
        )
        widgets = {"description": Textarea({"rows": 2})}

    def __init__(self, *args, **kwargs):
        self.project = kwargs.pop("project", None)
        if self.project:
            initial = kwargs.setdefault("initial", {})
            request = kwargs["request"]

            if pk := request.GET.get("copy"):
                try:
                    cost = LoggedCost.objects.get(pk=pk)
                except LoggedCost.DoesNotExist, TypeError, ValueError:
                    pass
                else:
                    initial.update({
                        "service": cost.service_id,
                        "rendered_on": cost.rendered_on,
                        "expense_currency": cost.expense_currency,
                        "expense_cost": cost.expense_cost,
                        "third_party_costs": cost.third_party_costs,
                        "are_expenses": cost.are_expenses,
                        "cost": cost.cost,
                        "description": cost.description,
                    })

            elif service := request.GET.get("service"):
                initial.setdefault("service", service)

        else:
            self.project = kwargs["instance"].service.project

        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.instance.created_by = self.request.user

        # The choices contain the services which allow logging, the
        # queryset (which validates) at least only those of the project
        self.fields["service"].queryset = self.project.services.all()
        self._logging_until_hint()
        self.fields["service"].widget = ComboboxSelect()
        self.fields["service"].choices = self._logging_services().choices()
        self.fields["cost"].help_text = mark_safe(
            "{} "
            '<a href="#" data-multiply-cost="1" class="">100%</a> '
            '<a href="#" data-multiply-cost="1.15" class="">115%</a> '
            "{}"
            "".format(
                _("Copy value from third party costs"), self.fields["cost"].help_text
            )
        )

        # Invoiced costs keep their values, the invoice wouldn't match anymore
        if self.instance.archived_at:
            for field in [
                "service",
                "rendered_by",
                "rendered_on",
                "cost",
                "third_party_costs",
            ]:
                self.fields[field].disabled = True

        if self.instance.expense_report:
            self.fields["rendered_by"].disabled = True
            self.fields["rendered_on"].disabled = True
            self.fields["are_expenses"].disabled = True
            self.fields["third_party_costs"].disabled = True
            self.fields["expense_currency"].disabled = True
            self.fields["expense_cost"].disabled = True

        if self.request.user.features[FEATURES.FOREIGN_CURRENCIES]:
            rates = ExchangeRates.objects.newest()
            # The entry's currency stays available, also when the newest
            # exchange rates don't have it anymore
            currencies = sorted(
                {*rates.rates["rates"], self.instance.expense_currency} - {"", None}
            )
            self.fields["expense_currency"] = forms.ChoiceField(
                choices=[("", "----------")]
                + [(currency, currency) for currency in currencies],
                widget=forms.Select(attrs={"class": "form-select"}),
                required=False,
                initial=self.instance.expense_currency,
                label=self.instance._meta.get_field("expense_currency").verbose_name,
                # Like the original amount, see above
                disabled=bool(self.instance.expense_report),
            )
        else:
            self.fields.pop("expense_currency")
            self.fields.pop("expense_cost")

        if not self.request.user.features[FEATURES.EXPENSES]:
            self.fields.pop("are_expenses")
            self.fields.pop("expense_currency", None)
            self.fields.pop("expense_cost", None)

    def clean(self):
        data = super().clean()
        errors = {}
        if (
            data.get("service")
            and (not self.instance.pk or "service" in self.changed_data)
            and not data["service"].is_logging_allowed()
        ):
            errors["service"] = _("Logging is not allowed on this service anymore.")
        if self.project.closed_on:
            if self.project.closed_on < in_days(-14):
                errors["__all__"] = _("This project has been closed too long ago.")
            else:
                self.add_warning(
                    _("This project has been closed recently."), code="project-closed"
                )
        if self.instance.invoice_service:
            self.add_warning(
                _("This entry is already part of an invoice."), code="part-of-invoice"
            )
        # Without the feature the field is left out, the entry keeps its value
        are_expenses = (
            data.get("are_expenses")
            if "are_expenses" in self.fields
            else self.instance.are_expenses
        )
        if are_expenses and not data.get("third_party_costs"):
            errors["third_party_costs"] = _(
                "Providing third party costs is necessary for expenses."
            )
        if (
            data.get("cost")
            and data.get("third_party_costs") is not None
            # Only when they change, so that confirmed entries save unchanged
            and (
                not self.instance.pk
                or {"cost", "third_party_costs"} & set(self.changed_data)
            )
        ):
            if data["cost"] < data["third_party_costs"]:
                self.add_warning(
                    _("Third party costs shouldn't be higher than costs."),
                    code="third-party-costs-higher",
                )
        if data.get("rendered_on") and data["rendered_on"] > in_days(360):
            errors["rendered_on"] = _("That's too far in the future.")
        elif (
            data.get("rendered_on")
            and past_year(data["rendered_on"])
            and (not self.instance.pk or "rendered_on" in self.changed_data)
        ):
            # Probably an editing error, like hours of past years
            self.add_warning(
                _(
                    "Logging costs in past years changes the figures of closed"
                    " years. Are you sure?"
                ),
                code="past-years-costs",
            )
        if "rendered_on" not in errors and (error := self._logging_until_error(data)):
            errors["rendered_on"] = error

        # Any identical entry of the same day, not only the latest one:
        # costs are often logged in batches (e.g. from receipts), and a
        # retried request shouldn't get an expense reimbursed twice
        duplicate_fields = [
            field
            for field in (
                "service",
                "rendered_by",
                "rendered_on",
                "cost",
                "third_party_costs",
                "expense_currency",
                "expense_cost",
            )
            if field in self.fields
        ]
        if (
            not errors
            and all(
                data.get(field)
                for field in ("service", "rendered_by", "rendered_on", "cost")
            )
            and (
                not self.instance.pk
                or {*duplicate_fields, "description"} & set(self.changed_data)
            )
            and any(
                same_text(description, data.get("description"))
                for description in LoggedCost.objects
                .filter(**{field: data.get(field) for field in duplicate_fields})
                .exclude(pk=self.instance.pk)
                .values_list("description", flat=True)
            )
        ):
            self.add_warning(
                _("This seems to be a duplicate. Is it?"), code="maybe-duplicate"
            )

        raise_if_errors(errors)
        return data


class BreakSearchForm(Form):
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
        queryset = self.apply_owned_by(queryset, attribute="user")
        return queryset.select_related("user")

    def response(self, request, queryset):
        if request.GET.get("export") == "xlsx":
            xlsx = WorkbenchXLSXDocument()
            xlsx.table_from_queryset(queryset)
            return xlsx.to_response("breaks.xlsx")
        return None


@add_prefix("modal")
class BreakForm(ModelForm):
    day = forms.DateField(label=capfirst(_("day")))
    starts_at = forms.TimeField(label=capfirst(_("starts at")))
    ends_at = forms.TimeField(label=capfirst(_("ends at")))

    class Meta:
        model = Break
        fields = ["description"]
        widgets = {"description": Textarea({"rows": 2})}

    def __init__(self, *args, **kwargs):
        request = kwargs["request"]
        initial = kwargs.setdefault("initial", {})
        for field in ["day", "starts_at", "ends_at", "description"]:
            if value := request.GET.get(field):
                initial[field] = value

        if "instance" not in kwargs:
            if "starts_at" not in initial:
                latest = localtime(request.user.latest_created_at)
                if dt.date.today() == latest.date():
                    initial.setdefault("starts_at", latest.strftime("%H:%M"))
            initial.setdefault("day", dt.date.today())
            # In minutes, like the times the timer proposes
            initial.setdefault("ends_at", localtime(timezone.now()).strftime("%H:%M"))

        else:
            initial.setdefault("day", localtime(kwargs["instance"].starts_at).date())
            initial.setdefault(
                "starts_at", localtime(kwargs["instance"].starts_at).time()
            )
            initial.setdefault("ends_at", localtime(kwargs["instance"].ends_at).time())

        super().__init__(*args, **kwargs)

        self.order_fields(("day", "starts_at", "ends_at"))

    def clean(self):
        data = super().clean()
        errors = {}
        if self.instance.pk and (
            timezone.localtime(self.instance.starts_at).date() < breaks_lock()
        ):
            # Also not by moving them to a recent day
            errors["day"] = _("Cannot change old breaks.")
        elif data.get("day"):
            if data["day"] < breaks_lock():
                errors["day"] = _("Breaks have to be logged promptly.")
            elif data["day"] > in_days(7):
                errors["day"] = _("That's too far in the future.")

        raise_if_errors(errors)

        if all(data.get(f) for f in ("day", "starts_at", "ends_at")):
            data["starts_at"] = timezone.make_aware(
                dt.datetime.combine(data["day"], data["starts_at"])
            )
            data["ends_at"] = timezone.make_aware(
                dt.datetime.combine(data["day"], data["ends_at"])
            )
            # The model's validation of the times, they aren't model fields
            # of the form
            Break(starts_at=data["starts_at"], ends_at=data["ends_at"]).clean_fields(
                exclude=["user"]
            )

            # E.g. the timer's save and auto-save racing, or a retried request
            if (
                Break.objects
                .filter(
                    user=self.instance.user if self.instance.pk else self.request.user,
                    starts_at=data["starts_at"],
                    ends_at=data["ends_at"],
                )
                .exclude(pk=self.instance.pk)
                .exists()
            ):
                self.add_warning(
                    _("This seems to be a duplicate. Is it?"), code="maybe-duplicate"
                )

        return data

    def save(self):
        new = not self.instance.pk
        instance = super().save(commit=False)
        instance.starts_at = self.cleaned_data["starts_at"]
        instance.ends_at = self.cleaned_data["ends_at"]
        if new:
            instance.user = self.request.user
        instance.save()

        if not new:
            return instance

        timestamp = None
        if pk := self.request.GET.get("timestamp"):
            # Not taken away from an entry logged earlier (stale page)
            Timestamp.objects.unlinked().filter(user=self.request.user, id=pk).update(
                logged_break=instance
            )
        else:
            timestamp = DetectedTimestampForm(self.request.GET).build_if_valid(
                user=self.request.user, logged_break=instance
            )

        if timestamp:
            timestamp.save()
        return instance


class LoggedMoveForm(ModelForm):
    service = forms.ModelChoiceField(
        queryset=Service.objects.logging().filter(project__closed_on__isnull=True),
        widget=Autocomplete(model=Service),
        label="",
        initial="",
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initial", {}).setdefault("service", "")
        super().__init__(*args, **kwargs)

        if self.instance.invoice_service_id:
            self.move_forbidden = _(
                "Cannot move logbook entries which are on an invoice."
            )
        elif self.instance.archived_at:
            self.move_forbidden = _("Cannot move archived logbook entries.")
        elif self.instance.service.project.closed_on:
            self.move_forbidden = _("Cannot move logbook entries of closed projects.")
        else:
            self.move_forbidden = False
        if self.move_forbidden:
            messages.error(self.request, self.move_forbidden)

    def clean(self):
        data = super().clean()
        if self.move_forbidden:
            self.add_error("__all__", self.move_forbidden)
        elif (
            (service := data.get("service"))
            # Within the project everything may be moved
            and service.project_id != self.instance.service.project_id
            and (
                error := service.project.logging_until_error(self.instance.rendered_on)
            )
        ):
            self.add_error("service", error)
        return data


@add_prefix("modal")
class LoggedHoursMoveForm(LoggedMoveForm):
    class Meta:
        model = LoggedHours
        fields = ["service"]


@add_prefix("modal")
class LoggedCostMoveForm(LoggedMoveForm):
    class Meta:
        model = LoggedCost
        fields = ["service"]


def _entry_label(entry, amount):
    return f"{local_date_format(entry.rendered_on)} {entry.rendered_by.get_short_name()} {amount}: {entry.description}"


class _EntriesCheckboxes(forms.CheckboxSelectMultiple):
    """Checkboxes carrying the hours or the cost of the entry for the total
    of the selected entries"""

    def __init__(self, *args, amounts, **kwargs):
        super().__init__(*args, **kwargs)
        self.amounts = amounts

    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        option["attrs"]["data-amount"] = self.amounts.get(value, "")
        return option


def _grouped_entries(entries, *, amount_field):
    """Checkboxes grouped by offer and service like the services in
    ServiceQuerySet.choices(), services often share their titles

    The heading of each service shows the amount of the listed entries, the
    amount logged in total (including invoiced entries, which aren't listed
    since they can't be moved anymore) and the offered budget."""
    fmt = hours if amount_field == "hours" else currency
    services = defaultdict(list)
    for entry in entries.select_related("service__offer__owned_by"):
        services[entry.service].append(entry)

    totals = {
        row["service"]: row
        for row in entries.model.objects
        .filter(service__in=services)
        .order_by()
        .values("service")
        .annotate(
            logged=Sum(amount_field),
            invoiced=Sum(amount_field, filter=Q(archived_at__isnull=False)),
        )
    }

    # Hours are invoiced as amounts (also as offered, with costs), costs as
    # costs; cancelled invoices don't count
    line_totals = {
        row["project_service"]: row["total"]
        for row in InvoiceService.objects
        .filter(project_service__in=services)
        .exclude(invoice__status=Invoice.CANCELED)
        .order_by()
        .values("project_service")
        .annotate(total=Sum("service_cost" if amount_field == "hours" else "cost"))
    }

    choices = []
    amounts = {}
    for service, service_entries in sorted(
        services.items(), key=lambda item: (item[0].offer, item[0])
    ):
        listed = sum(getattr(entry, amount_field) for entry in service_entries)
        logged = totals[service.pk]["logged"]
        invoiced = totals[service.pk]["invoiced"]
        budget = service.service_hours if amount_field == "hours" else service.cost
        details = [
            _("%s not invoiced") % fmt(listed),
            _("%(logged)s logged of %(budget)s offered")
            % {"logged": fmt(logged), "budget": fmt(budget)}
            if budget
            else _("%s logged") % fmt(logged),
        ]
        # What the customer has been charged (lines may differ from the
        # entries: invoiced as offered, overridden, written off), and the
        # entries invoiced with them
        if (line_total := line_totals.get(service.pk)) is not None:
            details.append(
                _("%(invoiced)s invoiced for %(logged)s logged")
                % {"invoiced": currency(line_total), "logged": fmt(invoiced or 0)}
            )
        elif invoiced:
            details.append(_("%s invoiced") % fmt(invoiced))
        amounts |= {entry.pk: getattr(entry, amount_field) for entry in service_entries}
        choices.append((
            format_html(
                '{}: {} <span class="fw-normal">&middot; {}</span>',
                service.offer or _("Not offered yet"),
                service.title,
                " · ".join(str(detail) for detail in details),
            ),
            [
                (entry.pk, _entry_label(entry, fmt(amounts[entry.pk])))
                for entry in service_entries
            ],
        ))
    return choices, amounts


class LogbookBatchForm(Form):
    def __init__(self, *args, **kwargs):
        self._project = kwargs.pop("project")
        # Invoiced and archived entries aren't moved, they aren't choices
        self._entries = kwargs.pop("entries").filter(
            archived_at__isnull=True, invoice_service__isnull=True
        )
        super().__init__(*args, **kwargs)

        self.amount_field = "hours" if self._entries.model is LoggedHours else "cost"
        choices, amounts = _grouped_entries(
            self._entries, amount_field=self.amount_field
        )
        self.fields["entries"] = forms.ModelMultipleChoiceField(
            self._entries,
            label=_("Entries"),
            widget=_EntriesCheckboxes(amounts=amounts),
        )
        self.fields["entries"].choices = choices

        self.fields["service"] = forms.ModelChoiceField(
            self._project.services.logging(),
            label=_("Move to service"),
            required=False,
            widget=ComboboxSelect,
        )
        self.fields["service"].choices = self._project.services.logging().choices()

    def process(self):
        data = self.cleaned_data
        entries = data["entries"]

        if service := data.get("service"):
            for entry in entries:
                entry.service = service

        for entry in entries:
            entry.save()
