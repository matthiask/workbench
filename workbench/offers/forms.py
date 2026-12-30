import datetime as dt

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import NON_FIELD_ERRORS, BadRequest
from django.core.validators import MinValueValidator
from django.db.models import Q
from django.forms.models import BaseInlineFormSet, inlineformset_factory
from django.utils.functional import cached_property
from django.utils.html import format_html
from django.utils.translation import gettext, gettext_lazy as _, override

from workbench.accounts.models import User
from workbench.contacts.forms import PostalAddressSelectionForm
from workbench.contacts.models import Organization
from workbench.deals.models import Deal
from workbench.offers.models import Offer, OfferHeading
from workbench.planning.models import delete_emptied_milestones
from workbench.projects.models import Project, Service
from workbench.services.models import ServiceType
from workbench.tools.formats import Z2, local_date_format
from workbench.tools.forms import (
    Autocomplete,
    Form,
    ModelForm,
    Textarea,
    add_prefix,
    delete_planned_work_field,
    percentage_input,
)
from workbench.tools.models import ProtectedError, SlowCollector, default_tax_rate


class OfferSearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    s = forms.ChoiceField(
        choices=(
            ("all", _("All states")),
            ("", _("Open")),
            (_("Exact"), Offer.STATUS_CHOICES),
        ),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    org = forms.ModelChoiceField(
        queryset=Organization.objects.all(),
        required=False,
        widget=Autocomplete(model=Organization, include_archived=True),
        label="",
    )
    owned_by = forms.TypedChoiceField(
        coerce=int,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owned_by"].choices = User.objects.choices(
            collapse_inactive=True, myself=True
        )

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.search(data.get("q"))
        if data.get("s") == "all":
            pass
        elif data.get("s"):
            queryset = queryset.filter(status=data.get("s"))
        else:
            queryset = queryset.filter(
                project__closed_on__isnull=True,
                status__in=(Offer.IN_PREPARATION, Offer.OFFERED),
            )
        queryset = self.apply_renamed(queryset, "org", "project__customer")
        queryset = self.apply_owned_by(queryset)
        return queryset.select_related(
            "owned_by",
            "project__owned_by",
            "project__customer",
            "project__contact__organization",
        )


def warn_if_not_in_preparation(form):
    if (
        form.warn_not_in_preparation
        and form.instance.pk
        and form.instance.status >= form.instance.OFFERED
        and form.request.method == "GET"
    ):
        messages.warning(
            form.request,
            _(
                "This offer is not in preparation anymore. Put it back into"
                " preparation to change its services."
            ),
        )


class OfferForm(PostalAddressSelectionForm):
    user_fields = default_to_current_user = ("owned_by",)
    warn_if_changed_since_loaded = True
    warn_not_in_preparation = True

    class Meta:
        model = Offer
        fields = (
            "offered_on",
            "valid_until",
            "closed_on",
            "title",
            "description",
            "owned_by",
            "status",
            "postal_address",
            "subtotal",
            "discount",
            "liable_to_vat",
            "tax_rate",
            "show_service_details",
            "work_completed_on",
            "is_budget_retainer",
            "external_reference",
        )
        widgets = {
            "description": Textarea({"rows": 2}),
            "external_reference": Textarea({"rows": 1}),
            "status": forms.RadioSelect,
            "postal_address": Textarea,
            "tax_rate": forms.RadioSelect,
        }

    def __init__(self, *args, with_items=True, **kwargs):
        """``with_items=False`` leaves the services and headings alone: the
        formsets stay unbound and aren't validated or saved (the API changes
        them through their own endpoints)"""
        self.project = kwargs.pop("project", None)
        self.with_items = with_items
        if self.project:  # Creating a new offer
            kwargs.setdefault("initial", {}).update({"title": self.project.title})
        else:
            self.project = kwargs["instance"].project

        super().__init__(*args, **kwargs)
        warn_if_not_in_preparation(self)

        self.instance.project = self.project
        # Services of offers which have been sent stay as they were sent
        self.services_changeable = self.instance.services_changeable
        if (
            self.instance.pk
            and not self.instance.closed_on
            and (last := self.instance.last_closed())
        ):
            status, closed_on = last
            self.fields["closed_on"].help_text = format_html(
                '{} <a href="#" data-field-value="{}">{}</a>',
                (
                    _("Last accepted on %s.")
                    if status == Offer.ACCEPTED
                    else _("Last closed on %s.")
                )
                % local_date_format(closed_on),
                closed_on.isoformat(),
                _("Use this date"),
            )
        items_data = (self.data or None) if with_items else None
        self.formsets = {
            "services": ServiceFormset(
                items_data,
                instance=self.instance,
                form_kwargs={
                    "offer": self.instance,
                    "editable": self.services_changeable,
                },
            ),
            "headings": HeadingFormset(
                items_data,
                instance=self.instance,
                form_kwargs={"editable": self.services_changeable},
            ),
        }

        self.order_fields(
            field
            for field in list(self.fields)
            if field
            not in {
                "subtotal",
                "discount",
                "liable_to_vat",
                "tax_rate",
                "show_service_details",
                "work_completed_on",
                "is_budget_retainer",
            }
        )

        self.add_postal_address_selection_if_empty(
            person=self.project.contact, organization=self.project.customer
        )
        self.fields["subtotal"].disabled = True
        if not self.services_changeable:
            # Like the services, the total stays as it was sent
            for field in ["discount", "liable_to_vat", "tax_rate"]:
                self.fields[field].disabled = True
        self.fields["discount"].widget.attrs["class"] = "form-control text-end"

        if self.instance.pk and self.instance.planned_work.all().after_this_week():
            posted_status = (
                self.data.get(self.add_prefix("status")) if self.is_bound else None
            )
            # The API passes numbers, the web interface strings; the status
            # dialog has its own
            status = str(
                posted_status
                or getattr(self, "target_status", None)
                or self.instance.status
            )
            # Only asked when declining or discarding, later changes keep
            # the planned work which has been kept
            if status == str(self.instance.status):
                status = None
            if status == str(Offer.DECLINED):
                self.fields["delete_planned_work"] = delete_planned_work_field(
                    _(
                        "This offer has planning entries after the current"
                        " week linked to it. Delete them now that the offer is"
                        " being declined?"
                    )
                )
            elif status == str(Offer.DISCARDED):
                self.fields["delete_planned_work"] = delete_planned_work_field(
                    _(
                        "This offer has planning entries after the current"
                        " week linked to it. Delete them now that the offer is"
                        " being discarded?"
                    )
                )

    def clean_work_completed_on(self):
        # Prohibits logging right away, a future date makes no sense
        value = self.cleaned_data.get("work_completed_on")
        if value and value > dt.date.today():
            raise forms.ValidationError(_("Work cannot be completed in the future."))
        return value

    def warn_about_tax_rate(self, data):
        # The offer may have been prepared (or copied) before a rate change; the
        # status dialog has no field for the rate
        # Also when an offer is sent again with its previous date
        today = dt.date.today()
        offered_on = max(data.get("offered_on") or today, today)
        if (
            data["status"] == Offer.OFFERED
            and "status" in self.changed_data
            and data.get("liable_to_vat", self.instance.liable_to_vat)
            and (tax_rate := data.get("tax_rate", self.instance.tax_rate))
            and tax_rate != default_tax_rate(offered_on)
        ):
            self.add_warning(
                _(
                    "The current tax rate is %(current)s%%, but the offer has"
                    " %(rate)s%%. Change the rate in the offer before sending it."
                )
                % {
                    "current": f"{default_tax_rate(offered_on):.1f}",
                    "rate": f"{tax_rate:.1f}",
                },
                code="tax-rate",
            )

    def clean(self):
        data = super().clean()
        if "status" not in data:
            # Invalid (e.g. null through the API), the checks below need it
            return data
        s_dict = dict(Offer.STATUS_CHOICES)

        if not self.instance.pk and self.project.closed_on:
            raise forms.ValidationError(_("The project is closed."))
        # Nothing would settle them (closing the project does), service
        # groups would budget their services again
        if (
            self.project.closed_on
            and "status" in self.changed_data
            and data["status"]
            in {Offer.IN_PREPARATION, Offer.OFFERED, Offer.SERVICE_GROUP}
        ):
            self.add_error(None, _("The project is closed."))

        if self.instance.closed_on and data["status"] < Offer.ACCEPTED:
            self.add_warning(
                _(
                    "The offer has been closed on %(closed)s. Enter this"
                    ' date again as "closed on" when setting it back to'
                    " '%(status)s'."
                )
                % {
                    "status": s_dict[self.instance.status],
                    "closed": local_date_format(self.instance.closed_on),
                },
                code="status-change-but-already-closed",
            )

        # Like deals: the accepted deals report counts it in that month
        if (
            "closed_on" in self.changed_data
            and (closed_on := data.get("closed_on"))
            and closed_on > dt.date.today() + dt.timedelta(days=90)
        ):
            self.add_warning(
                _(
                    "Attention! The closed on date is more than three months in the future!"
                ),
                code="closed-in-future",
            )

        # Closed offers get the warning above
        if (
            data["status"] == Offer.SERVICE_GROUP
            and "status" in self.changed_data
            and self.instance.offered_on
            and not self.instance.closed_on
        ):
            self.add_warning(
                _(
                    "This offer has been sent. As a service group it doesn't"
                    " count as offered anymore and its services can be"
                    " changed again."
                ),
                code="service-group-but-sent",
            )

        self.warn_about_tax_rate(data)
        if data["status"] == Offer.DECLINED and "status" in self.changed_data:
            self.add_warning(
                _(
                    "You are setting the offer status to 'Declined'."
                    " However, if you just want to change a few things"
                    " and send the offer to the client again then you"
                    " could just as well put the offer back into preparation."
                ),
                code="yes-please-decline",
            )

        # The accepted deals report counts the project's accepted offers once
        # its open deals have been closed (specs/deals-projects.md)
        if (
            data["status"] == Offer.ACCEPTED
            and "status" in self.changed_data
            and (
                open_deals := list(
                    Deal.objects.filter(
                        project=self.project, status=Deal.OPEN
                    ).order_by("pk")
                )
            )
        ):
            self.add_warning(
                _(
                    "The deal of this offer is still open: %(deals)s. The"
                    " accepted deals report counts the project's offers only"
                    " once the deal has been closed, close the deal too."
                )
                % {
                    "deals": ", ".join(
                        f"{deal.code} {deal.title}" for deal in open_deals
                    )
                },
                code="open-deal",
            )
        # The invoiced maintenance of a project without deal counts on its
        # own only while it has no accepted offer
        if (
            data["status"] == Offer.ACCEPTED
            and "status" in self.changed_data
            and self.project.type == Project.MAINTENANCE
            and not self.project.offers.accepted().exclude(pk=self.instance.pk).exists()
        ):
            from workbench.deals.forms import counted_on_own

            if counted_on_own(self.project):
                self.add_warning(
                    _(
                        "The accepted deals report counts the invoiced"
                        " maintenance of %(project)s on its own. With this"
                        " offer accepted, it counts the offer instead and the"
                        " maintenance leaves its months, also past ones."
                    )
                    % {"project": self.project.code},
                    code="counted-on-own",
                )

        # Services without offer which are added to an offer whose work has
        # been completed can't be logged on anymore
        if data.get("work_completed_on") and self.services_changeable:
            if added := [
                form.instance.title
                for form in self.formsets["services"]
                # The formset assigns this offer already, the initial value
                # says whether they were in it
                if form.instance.pk
                and not form.initial.get("in_offer")
                and form["in_offer"].value()
            ]:
                self.add_warning(
                    _(
                        "The work of this offer has been completed, services"
                        " added to it can't be logged on anymore: %(services)s."
                    )
                    % {"services": ", ".join(added)},
                    code="work-completed",
                )

        # The web form shows the date as a hint, the API needs the warning
        if (
            self.instance.pk
            and "status" in self.changed_data
            and data.get("status") in {Offer.ACCEPTED, Offer.DECLINED}
            and not data.get("closed_on")
            and (last := self.instance.last_closed())
            and last[0] == data["status"]
        ):
            self.add_warning(
                _(
                    "This offer has been closed on %(date)s (%(iso)s) before."
                    " Enter that date as closed on to keep it in its period,"
                    " or ignore this warning to close it today."
                )
                % {"date": local_date_format(last[1]), "iso": last[1].isoformat()},
                code="last-closed",
            )

        if (
            (closed_on := data.get("closed_on"))
            # The dialog leaves out the date if there's one already
            and (offered_on := data.get("offered_on", self.instance.offered_on))
            and closed_on < offered_on
            and {"closed_on", "offered_on", "status"} & set(self.changed_data)
        ):
            # Possible, e.g. accepted by phone before the offer was sent
            self.add_warning(
                _(
                    "The offer has been closed on %(closed_on)s, before it has"
                    " been offered on %(offered_on)s. Are you sure?"
                )
                % {
                    "closed_on": local_date_format(closed_on),
                    "offered_on": local_date_format(offered_on),
                },
                code="closed-before-offered",
            )

        budget_retainer_warning(
            self,
            self.project,
            is_budget_retainer=data.get("is_budget_retainer"),
            was_budget_retainer=self.instance.is_budget_retainer,
            is_new=not self.instance.pk,
            exclude=self.instance.pk,
        )

        return data

    def stored_state(self):
        """The services and headings count too (also the project's services
        without offer, the form shows them)"""
        return super().stored_state() | {
            name: (
                formset.model._meta.verbose_name_plural,
                list(formset.get_queryset().order_by("pk").values()),
            )
            for name, formset in self.formsets.items()
        }

    def total_titles(self):
        """Titles of the totals with and without tax, the form switches
        between them"""
        currency = {"currency": settings.WORKBENCH.CURRENCY}
        return {
            "total": _("Total %(currency)s") % currency,
            "total_incl_tax": _("Total %(currency)s incl. tax") % currency,
            "optional": _("Total %(currency)s for optional services") % currency,
            "optional_excl_tax": (
                _("Total %(currency)s excl. tax for optional services") % currency
            ),
        }

    @property
    def discount_percentage(self):
        """The discount as a percentage of the services excl. third party
        costs, the base follows the services while editing (``main.js``)"""
        return percentage_input(
            "#id_discount",
            [
                (
                    _("services excl. third party costs"),
                    self.instance.service_cost_excl_third_party_costs
                    if self.instance.pk
                    else Z2,
                )
            ],
            disabled=self.fields["discount"].disabled,
        )

    def rows(self):
        """The forms of services and headings in the order they're shown
        (the services without offer are hidden rows)"""

        def position(form):
            try:
                return int(form["position"].value())
            except TypeError, ValueError:
                return 0

        return sorted(
            [
                *(("heading", form) for form in self.formsets["headings"]),
                *(("service", form) for form in self.formsets["services"]),
            ],
            key=lambda row: (position(row[1]), row[0] == "service"),
        )

    def is_valid(self, *, ignore_warnings=False):
        if not all([
            super().is_valid(ignore_warnings=ignore_warnings),
            *(
                formset.is_valid()
                for formset in self.formsets.values()
                if self.services_changeable and self.with_items
            ),
        ]):
            return False
        # Needs the services' forms, which are validated after the offer's
        if (discount := self.cleaned_data.get("discount")) and (
            discount > self.services_subtotal()
        ):
            self.add_error("discount", _("The discount is larger than the subtotal."))
            return False
        # Services with logged work can't become retained budget
        retainer_changed = "is_budget_retainer" in self.changed_data
        services = (
            [(service, added) for service, added in self.services_in_offer()]
            if self.services_changeable and self.with_items
            else [(service, False) for service in self.instance.services.all()]
        )
        if errors := [
            error
            for service, added in services
            if (added or retainer_changed)
            # The instance has the new flag already
            and (error := service.retainer_error(self.instance))
        ]:
            self.add_error("is_budget_retainer", errors)
            return False
        if self.warn_about_third_party_costs():
            return super().is_valid(ignore_warnings=ignore_warnings)
        return True

    def warn_about_third_party_costs(self):
        """Like the form of a single service, only for changed amounts"""
        if not (self.services_changeable and self.with_items):
            return False
        titles = [
            form.instance.title
            for form in self.formsets["services"]
            if form.has_changed()
            and form.cleaned_data.get("in_offer")
            and {"cost", "third_party_costs"} & set(form.changed_data)
            and (form.instance.third_party_costs or Z2) > (form.instance.cost or Z2)
        ]
        if titles:
            self.add_warning(
                _("Third party costs shouldn't be higher than costs: %s.")
                % ", ".join(titles),
                code="third-party-costs-higher",
            )
        return bool(titles)

    def services_in_offer(self):
        """The services as they would be saved in the offer, and whether
        they are added to it"""
        for form in self.formsets["services"]:
            changed = form.has_changed()
            if not (form.instance.pk or changed):
                continue  # Empty new row
            in_offer = (
                form.cleaned_data.get("in_offer")
                if changed
                else form.initial.get("in_offer")
            )
            if in_offer:
                # Updated with the changes when cleaning
                yield form.instance, not form.initial.get("in_offer")

    def services_subtotal(self):
        """The subtotal of the services as they would be saved"""
        if not (self.services_changeable and self.with_items):
            return self.instance.subtotal
        subtotal = Z2
        for service, _added in self.services_in_offer():
            if service.is_optional:
                continue
            subtotal += service.cost or Z2
            if service.effort_hours and service.effort_rate:
                subtotal += service.effort_hours * service.effort_rate
        return subtotal

    def save(self):
        instance = super().save(commit=False)
        if not instance.pk:
            instance.save()
        if self.services_changeable and self.with_items:
            for formset in self.formsets.values():
                formset.save()
        # Totals of the services
        instance.save()
        if instance.status in Offer.NOT_PURSUED and self.cleaned_data.get(
            "delete_planned_work"
        ):
            instance.planned_work.all().delete_after_this_week()
        instance.project.solely_declined_offers_warning(request=self.request)
        return instance


class OfferSetStatusForm(OfferForm):
    """Changes only the status (and its dates) with the offer form's rules
    and warnings; the new status comes from the query string"""

    warn_not_in_preparation = False

    # Service groups are made in the offer form
    FIELDS = {
        Offer.IN_PREPARATION: [],
        Offer.OFFERED: ["offered_on", "valid_until"],
        Offer.ACCEPTED: ["closed_on"],
        Offer.DECLINED: ["closed_on"],
        Offer.DISCARDED: [],
    }

    def __init__(self, *args, **kwargs):
        try:
            self.target_status = int(kwargs["request"].GET.get("status"))
        except (TypeError, ValueError) as exc:
            raise BadRequest from exc
        if self.target_status not in self.FIELDS:
            raise BadRequest
        super().__init__(*args, with_items=False, **kwargs)
        self.status_before = self.instance.status
        keep = {"loaded_state", "delete_planned_work", *self.FIELDS[self.target_status]}
        if (
            self.target_status in Offer.NEEDS_OFFERED_ON
            and not self.instance.offered_on
        ):
            # Offers accepted or declined without having been marked as sent
            keep |= {"offered_on", "valid_until"}
        for name in list(self.fields):
            if name not in keep:
                self.fields.pop(name)
        if (
            "closed_on" in self.fields
            and not self.instance.closed_on
            and (last := self.instance.last_closed())
            and last[0] == self.target_status
        ):
            # Accepted or declined again on the same date, e.g. after editing
            self.initial["closed_on"] = last[1]
        if "offered_on" in self.fields:
            # Offers are usually valid for 60 days
            self.initial["offered_on"] = self.instance.offered_on or dt.date.today()
            self.initial["valid_until"] = self.instance.valid_until or (
                self.initial["offered_on"] + dt.timedelta(days=60)
            )

    @cached_property
    def changed_data(self):
        changed = super().changed_data
        if self.target_status != self.status_before:
            changed = [*changed, "status"]
        return changed

    def clean(self):
        # For the offer form's checks; the instance gets it in _post_clean()
        # (there's no field to construct it from)
        self.cleaned_data["status"] = self.target_status
        data = super().clean()
        data.pop("status")
        return data

    def _post_clean(self):
        self.instance.status = self.target_status
        super()._post_clean()

    def _update_errors(self, errors):
        # The model's errors on fields the dialog doesn't show (e.g. sent
        # offers can't be discarded) are shown above the form
        if hasattr(errors, "error_dict"):
            for name in list(errors.error_dict):
                if name not in self.fields:
                    errors.error_dict.setdefault(NON_FIELD_ERRORS, []).extend(
                        errors.error_dict.pop(name)
                    )
        super()._update_errors(errors)


class ServiceForm(forms.ModelForm):
    """A service in the offer form: the offer's services and the project's
    services without offer, which can be added to the offer"""

    service_type = forms.ModelChoiceField(
        ServiceType.objects.all(),
        label=ServiceType._meta.verbose_name,
        required=False,
    )
    # Browsers restore the checkbox after a reload or when going back, but not
    # which services are shown
    in_offer = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"hidden": True, "autocomplete": "off"}),
    )

    class Meta:
        model = Service
        fields = "__all__"  # noqa: DJ007

    def __init__(self, *args, offer, editable, **kwargs):
        super().__init__(*args, **kwargs)
        self.offer = offer
        # Discounts reduce totals, not negative hours
        self.fields["effort_hours"].validators.append(MinValueValidator(0))
        project = offer.project
        # Unchanged services aren't validated, those without offer are hidden
        self.empty_permitted = True
        self.initial["in_offer"] = not self.instance.pk or bool(
            offer.pk and self.instance.offer_id == offer.pk
        )
        # New services are added at the end unless they are moved
        self.fields["position"].required = False
        if not self.instance.pk:
            self.instance.project = project
            if project.flat_rate is not None:
                with override(settings.WORKBENCH.PDF_LANGUAGE):
                    self.initial["effort_type"] = gettext("flat rate")
                self.initial["effort_rate"] = project.flat_rate

        # Invoiced services keep their effort type and rate, the logbook of
        # invoiced work would be valued differently
        if not editable or project.flat_rate is not None or self.instance.is_invoiced:
            self.fields["effort_type"].disabled = True
            self.fields["effort_rate"].disabled = True
            self.fields.pop("service_type")
        if not editable:
            for field in self.fields.values():
                field.disabled = True

    def clean_position(self):
        # Services without position are added at the end when saving
        return self.cleaned_data.get("position") or 0

    def has_changed(self):
        if not self.instance.pk:
            # Empty new rows are skipped, also when they have been moved, and
            # so are removed ones
            return bool(
                self["in_offer"].data
                and set(self.changed_data) - {"position", "in_offer"}
            )
        return super().has_changed()

    def save(self, commit=True):  # noqa: FBT002
        instance = super().save(commit=False)
        instance.offer = self.offer if self.cleaned_data["in_offer"] else None
        instance.save(skip_related_model=True)
        return instance


class ServiceFormsetBase(BaseInlineFormSet):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Before validating the offer changes its status
        self.get_queryset()

    def get_queryset(self):
        if not hasattr(self, "_queryset"):
            services = Service.objects.filter(project=self.instance.project)
            if self.instance.pk:
                offer = Q(offer=self.instance)
                if self.instance.services_changeable:
                    offer |= Q(offer__isnull=True)
                services = services.filter(offer)
            elif self.instance.services_changeable:
                services = services.filter(offer__isnull=True)
            else:
                services = services.none()
            self._queryset = services.select_related("project")
        return self._queryset


class HeadingForm(forms.ModelForm):
    class Meta:
        model = OfferHeading
        fields = ["position", "title", "description"]
        widgets = {
            "position": forms.HiddenInput,
            "description": Textarea({"rows": 1}),
        }

    def __init__(self, *args, editable, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["position"].required = False
        if not editable:
            for field in self.fields.values():
                field.disabled = True

    def has_changed(self):
        if not self.instance.pk:
            # Empty new rows are skipped, also when they have been moved
            return bool(set(self.changed_data) - {"position"})
        return super().has_changed()

    def clean_position(self):
        return self.cleaned_data.get("position") or 0


HeadingFormset = inlineformset_factory(
    Offer, OfferHeading, form=HeadingForm, extra=0, can_delete=True
)


ServiceFormset = inlineformset_factory(
    Offer,
    Service,
    form=ServiceForm,
    formset=ServiceFormsetBase,
    fields=(
        "position",
        "title",
        "description",
        "effort_type",
        "effort_rate",
        "effort_hours",
        "cost",
        "third_party_costs",
        "is_optional",
    ),
    widgets={
        "position": forms.HiddenInput,
        "description": Textarea({"rows": 1}),
    },
    extra=0,
    can_delete=False,
)


def budget_retainer_warning(
    form, project, *, is_budget_retainer, was_budget_retainer, is_new, exclude=None
):
    """Retainers are released with services without offer: other offers of
    the project are added to them (offer form, copies)"""
    others = (
        project.offers
        .exclude(pk=exclude)
        .exclude(status__in=Offer.NOT_PURSUED)
        .values_list("is_budget_retainer", flat=True)
    )
    if is_budget_retainer and not was_budget_retainer and False in others:
        form.add_warning(
            _(
                "This project has other offers. They are added to the"
                " budget retainer, release the retained budget with"
                " services without offer."
            ),
            code="budget-retainer",
        )
    elif is_new and not is_budget_retainer and True in others:
        form.add_warning(
            _(
                "This project has a budget retainer. This offer is added"
                " to it, release the retained budget with services without"
                " offer instead."
            ),
            code="budget-retainer",
        )


@add_prefix("modal")
class OfferCopyForm(Form):
    project = forms.ModelChoiceField(
        queryset=Project.objects.open(),
        widget=Autocomplete(model=Project, params={"only_open": "on"}),
        label="",
    )

    def __init__(self, *args, **kwargs):
        self.offer = kwargs.pop("offer")
        self.project = self.offer.project
        super().__init__(*args, **kwargs)

    def clean_project(self):
        project = self.cleaned_data.get("project")
        if project == self.project:
            self.add_warning(
                _("Same project selected as offer already belongs to."),
                code="same-project",
            )
            from workbench.invoices.models import Invoice

            # E.g. replacing an offer which has been invoiced: invoicing the
            # copy as offered would invoice the services again
            if invoices := list(
                Invoice.objects
                .filter(services__project_service__offer=self.offer)
                .exclude(status=Invoice.CANCELED)
                .distinct()
                .order_by("_code")
            ):
                self.add_warning(
                    _(
                        "Services of this offer have been invoiced already:"
                        " %(invoices)s. Invoicing the copy as offered invoices"
                        " them again."
                    )
                    % {"invoices": ", ".join(invoice.code for invoice in invoices)},
                    code="offer-invoiced",
                )
        if (
            project
            and project.flat_rate is not None
            and (error := self.offer.flat_rate_error(project.flat_rate))
        ):
            raise forms.ValidationError(error)
        if project:
            # The copy is a new offer of that project, like in the offer form
            budget_retainer_warning(
                self,
                project,
                is_budget_retainer=self.offer.is_budget_retainer,
                was_budget_retainer=False,
                is_new=True,
            )
        return project


class OfferDeleteForm(ModelForm):
    class Meta:
        model = Offer
        fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        collector = SlowCollector(using=self.instance._state.db)
        try:
            collector.collect(self.instance.services.all())
        except ProtectedError:
            pass
        else:
            # Invoice lines point to invoiced services, they stay
            if not any(service.is_invoiced for service in self.instance.services.all()):
                self.fields["delete_services"] = forms.BooleanField(
                    label=_("Delete offers' services?"), required=False
                )

        if self.instance.planned_work.exists():
            self.fields["delete_planned_work"] = forms.BooleanField(
                label=_("Delete planned work linked to offer?"), required=True
            )

    def delete(self):
        if self.cleaned_data.get("delete_services"):
            self.instance.services.all().delete()
        if self.cleaned_data.get("delete_planned_work"):
            planned_work = self.instance.planned_work.all()
            milestone_ids = set(planned_work.values_list("milestone", flat=True))
            planned_work.delete()
            delete_emptied_milestones(milestone_ids)
        self.instance.delete()
