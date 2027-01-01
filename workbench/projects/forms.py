import datetime as dt
from collections import defaultdict

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import BadRequest
from django.core.validators import MinValueValidator
from django.db.models import Q
from django.forms.models import inlineformset_factory
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import format_html, format_html_join
from django.utils.text import capfirst
from django.utils.translation import gettext, gettext_lazy as _, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.contacts.models import Organization, Person
from workbench.invoices.models import Invoice, ProjectedInvoice
from workbench.projects.merge import merge_services
from workbench.projects.models import (
    BudgetTransfer,
    Campaign,
    Project,
    Service,
    budget_available,
    latest_rendered_on,
)
from workbench.reporting.models import FreezeDate
from workbench.reporting.squeeze import gross_margin_components, project_gross_margin
from workbench.reporting.utils import accepted_offers_by_project, sum_of
from workbench.services.models import ServiceType
from workbench.tools.formats import Z2, currency, local_date_format, round_half_up
from workbench.tools.forms import (
    Autocomplete,
    ComboboxSelect,
    DateInput,
    Form,
    ModelForm,
    Textarea,
    add_prefix,
    delete_planned_work_field,
    validate_dates,
    warn_about_third_party_costs,
)
from workbench.tools.validation import in_days, is_only_url, is_title_specific


class CampaignSearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    s = forms.ChoiceField(
        choices=[
            ("all", _("All")),
            (capfirst(_("status")), [("", _("Open")), ("closed", _("Closed"))]),
        ],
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
        if not data.get("s"):
            queryset = queryset.open()
        elif data.get("s") == "closed":
            queryset = queryset.closed()
        queryset = self.apply_renamed(queryset, "org", "customer")
        queryset = self.apply_simple(queryset, "type")
        queryset = self.apply_owned_by(queryset)
        return queryset.select_related("customer", "owned_by")


class CampaignForm(ModelForm):
    user_fields = default_to_current_user = ("owned_by",)

    class Meta:
        model = Campaign
        fields = (
            "customer",
            "title",
            "description",
            "owned_by",
        )
        widgets = {
            "customer": Autocomplete(model=Organization, plus=True),
            "description": Textarea,
        }

    def __init__(self, *args, **kwargs):
        initial = kwargs.setdefault("initial", {})
        request = kwargs["request"]

        if pk := request.GET.get("copy"):
            try:
                campaign = Campaign.objects.get(pk=pk)
            except Campaign.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({
                    "customer": campaign.customer_id,
                    "title": campaign.title,
                    "description": campaign.description,
                    "owned_by": (
                        campaign.owned_by_id
                        if campaign.owned_by.is_active
                        else request.user.id
                    ),
                })

        elif pk := request.GET.get("customer"):
            try:
                customer = Organization.objects.get(pk=pk)
            except Organization.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({"customer": customer})

        super().__init__(*args, **kwargs)


class CampaignDeleteForm(ModelForm):
    class Meta:
        model = Campaign
        fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.projects.exists():
            self.add_warning(
                _(
                    "Projects are linked with this campaign."
                    " They will be released when deleting this campaign."
                ),
                code="release-projects",
            )

    def delete(self):
        self.instance.projects.update(campaign=None)
        self.instance.delete()


class ProjectSearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    s = forms.ChoiceField(
        choices=[
            ("all", _("All")),
            (capfirst(_("status")), [("", _("Open")), ("closed", _("Closed"))]),
            (
                _("Defined search"),
                [
                    ("no-invoices", _("No invoices")),
                    ("accepted-offers", _("Accepted offers")),
                    (
                        "accepted-offers-no-invoices",
                        _("Accepted offers but no invoices"),
                    ),
                    ("solely-declined-offers", _("Solely declined offers")),
                    ("old-projects", _("Old projects (60 days inactivity)")),
                    ("to-be-closed", _("To be closed (120 days inactivity)")),
                    ("empty-logbook", _("Empty logbook")),
                    (
                        "invalid-customer-contact-combination",
                        _("Invalid customer/contact combination"),
                    ),
                    (
                        "no-projected-gross-margin",
                        _("No projected gross margin"),
                    ),
                ],
            ),
        ],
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
    type = forms.ChoiceField(
        choices=[("", _("All types")), *Project.TYPE_CHOICES],
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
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
        if not data.get("s"):
            queryset = queryset.open()
        elif data.get("s") == "closed":
            queryset = queryset.closed()
        elif data.get("s") == "no-invoices":
            queryset = queryset.orders().without_invoices().open()
        elif data.get("s") == "accepted-offers":
            queryset = queryset.with_accepted_offers()
        elif data.get("s") == "accepted-offers-no-invoices":
            queryset = queryset.with_accepted_offers().without_invoices().open()
        elif data.get("s") == "solely-declined-offers":
            queryset = queryset.solely_declined_offers()
        elif data.get("s") == "old-projects":
            queryset = queryset.old_projects()
        elif data.get("s") == "to-be-closed":
            from workbench.projects.closing import (
                old_project_ids,
                without_activity_since,
            )

            ids = old_project_ids()
            queryset = queryset.filter(
                id__in=without_activity_since(ids["to_close"] | ids["stale"])
            )
        elif data.get("s") == "empty-logbook":
            queryset = queryset.empty_logbook()
        elif data.get("s") == "invalid-customer-contact-combination":
            queryset = queryset.invalid_customer_contact_combination()
        elif data.get("s") == "no-projected-gross-margin":
            queryset = queryset.no_projected_gross_margin()
        queryset = self.apply_renamed(queryset, "org", "customer")
        queryset = self.apply_simple(queryset, "type")
        queryset = self.apply_owned_by(queryset)
        return queryset.select_related("customer", "contact__organization", "owned_by")


class ProjectForm(ModelForm):
    user_fields = default_to_current_user = ("owned_by",)
    warn_if_changed_since_loaded = True
    # Set when the budget alert has been sent
    loaded_state_exclude = ModelForm.loaded_state_exclude | {"budget_alert_sent_at"}

    class Meta:
        model = Project
        fields = (
            "contact",
            "customer",
            "title",
            "description",
            "campaign",
            "cost_center",
            "owned_by",
            "type",
            "internal_type",
            "suppress_planning_update_mails",
            "flat_rate",
            "budget_alert_at",
            "logging_until",
            "closed_on",
        )
        widgets = {
            "customer": Autocomplete(model=Organization, plus=True),
            "contact": Autocomplete(
                model=Person, params={"only_employees": "on"}, plus=True
            ),
            "campaign": Autocomplete(model=Campaign),
            "description": Textarea,
            "type": forms.RadioSelect,
            "internal_type": forms.RadioSelect,
        }

    def __init__(self, *args, **kwargs):  # noqa: C901
        initial = kwargs.setdefault("initial", {})
        request = kwargs["request"]

        if pk := request.GET.get("copy"):
            try:
                project = Project.objects.get(pk=pk)
            except Project.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({
                    "customer": project.customer_id,
                    "contact": project.contact_id,
                    "title": project.title,
                    "description": project.description,
                    "type": project.type,
                    "internal_type": project.internal_type_id,
                    "flat_rate": project.flat_rate,
                    "campaign": project.campaign_id,
                    "cost_center": project.cost_center_id,
                    "budget_alert_at": project.budget_alert_at,
                    "suppress_planning_update_mails": (
                        project.suppress_planning_update_mails
                    ),
                    "owned_by": (
                        project.owned_by_id
                        if project.owned_by.is_active
                        else request.user.id
                    ),
                })

        elif pk := request.GET.get("contact"):
            try:
                contact = Person.objects.get(pk=pk)
            except Person.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({"customer": contact.organization, "contact": contact})

        elif pk := request.GET.get("customer"):
            try:
                customer = Organization.objects.get(pk=pk)
            except Organization.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({"customer": customer})

        for field in ["cost_center", "campaign"]:
            if value := request.GET.get(field):
                initial[field] = value

        super().__init__(*args, **kwargs)
        self.fields["type"].choices = [
            (Project.ORDER, _("Order")),
            (
                Project.MAINTENANCE,
                _("Maintenance (normally fully chargeable, no cost ceiling)"),
            ),
            (Project.INTERNAL, _("Internal")),
        ]
        self.fields["internal_type"].empty_label = _("Not internal")
        if not self.request.user.features[FEATURES.INTERNAL_TYPES]:
            self.fields.pop("internal_type")
        if not self.request.user.features[FEATURES.CAMPAIGNS]:
            self.fields.pop("campaign")
        if not self.request.user.features[FEATURES.LABOR_COSTS]:
            self.fields.pop("cost_center")
        if not self.request.user.features[FEATURES.PLANNING]:
            self.fields.pop("suppress_planning_update_mails")

        budget_alert_at = self.fields["budget_alert_at"]
        budget_alert_at.label = (
            f"{budget_alert_at.label} ({settings.WORKBENCH.CURRENCY})"
        )
        if self.instance.pk and (
            # Same definition as "sold" in project_budget_statistics() (without
            # budget transfers)
            cost_cap := accepted_offers_by_project([self.instance.pk])[
                self.instance.pk
            ]["total"]
        ):
            budget_alert_at.help_text = format_html(
                "{} {}",
                budget_alert_at.help_text,
                format_html(
                    _("Cost cap: {cost_cap}. Use {percentages}."),
                    cost_cap=currency(cost_cap),
                    percentages=format_html_join(
                        ", ",
                        '<a href="#" data-field-value="{}">{}%</a>',
                        (
                            (round_half_up(cost_cap / 100 * percentage), percentage)
                            for percentage in (75, 80, 90)
                        ),
                    ),
                ),
            )

        # Not copied above: copies are mostly for the next year
        year = dt.date.today().year
        self.fields["logging_until"].help_text = format_html(
            "{} {} {}",
            self.fields["logging_until"].help_text,
            _("Set predefined value:"),
            format_html_join(
                ", ",
                '<a href="#" data-field-value="{}">{}</a>',
                (
                    (day.isoformat(), local_date_format(day))
                    for day in (dt.date(y, 12, 31) for y in range(year - 1, year + 2))
                ),
            ),
        )

        if self.instance.pk:
            self.fields["closed_on"].help_text = format_html(
                '{} <a href="#" data-field-value="{}">{}</a>',
                _("Set predefined value:"),
                in_days(0).isoformat(),
                _("today"),
            )
        else:
            self.fields.pop("closed_on")

        if (
            self.instance.pk
            and not self.instance.closed_on
            and self.is_bound
            and self.data.get(self.add_prefix("closed_on"))
        ):
            add_delete_planned_work_field(self, self.instance)

    def clean(self):
        data = super().clean()

        if (
            self.request.user.features[FEATURES.INTERNAL_TYPES]
            and data.get("type") == Project.INTERNAL
            and not data.get("internal_type")
        ):
            self.add_error(
                "internal_type",
                _("Selecting an internal type is required for internal projects."),
            )
        elif (
            self.request.user.features[FEATURES.INTERNAL_TYPES]
            and data.get("type") != Project.INTERNAL
            and data.get("internal_type")
        ):
            self.add_error(
                "internal_type",
                _("The internal type must not be set when project is not internal."),
            )

        # Like the deal form, which doesn't link deals to internal projects
        if (
            data.get("type") == Project.INTERNAL
            and self.instance.pk
            and self.instance.type != Project.INTERNAL
            and self.instance.deals.exists()
        ):
            self.add_error("type", _("Projects of deals can't be internal."))

        if (
            set(self.changed_data) & {"customer"}
            and self.instance.pk
            and self.instance.invoices.exists()
        ):
            self.add_warning(
                _(
                    "This project already has invoices. The invoices'"
                    " customer record will be changed too."
                ),
                code="customer-update-but-already-invoices",
            )
        if (
            "customer" in self.changed_data
            and self.instance.pk
            and (
                titles := [
                    str(deal)
                    for deal in self.instance.deals.exclude(
                        customer=data.get("customer")
                    ).select_related("owned_by")
                ]
            )
        ):
            self.add_warning(
                _(
                    "The deals of this project keep their customer: %s. Change"
                    " them separately if they should move too."
                )
                % ", ".join(titles),
                code="customer-update-but-deals",
            )

        # save() applies the flat rate to the editable services on every
        # save, not only when it changes (e.g. to the services of an offer
        # sent before it was set and put back into preparation)
        flat_rate = (
            data.get("flat_rate")
            if "flat_rate" in self.fields
            else self.instance.flat_rate
        )
        if flat_rate is not None and self.instance.pk:
            # The services save() rewrites, by offer
            by_offer = defaultdict(list)
            for service in (
                self.instance.services
                .editable()
                .exclude(pk__in=self.instance.services.invoiced())
                .filter(offer__isnull=False)
                .select_related("offer")
            ):
                by_offer[service.offer].append(service)
            for offer, services in by_offer.items():
                if error := offer.flat_rate_error(flat_rate, services):
                    self.add_error(
                        "flat_rate" if "flat_rate" in self.fields else None, error
                    )

        if (
            set(self.changed_data) & {"flat_rate"}
            and data.get("flat_rate") is not None
            and self.instance.pk
            and self.instance.services.exists()
        ):
            self.add_warning(
                _(
                    "You are adding a flat rate to a project which already"
                    " has services. Their effort types and rates will be"
                    " overwritten, except for invoiced services and those of"
                    " sent or accepted offers."
                ),
                code="flat-rate-but-already-services",
            )

        if (
            {"campaign", "customer"} & set(self.changed_data)
            and (campaign := data.get("campaign"))
            and (customer := data.get("customer"))
            and campaign.customer_id != customer.id
        ):
            self.add_warning(
                _(
                    "The campaign %(campaign)s belongs to another customer"
                    " (%(customer)s). Is this project part of it?"
                )
                % {"campaign": campaign, "customer": campaign.customer},
                code="campaign-of-another-customer",
            )

        self._logging_until_warnings(data)
        self._closing_warnings(data)
        self._reopening_warnings(data)

        if (
            set(self.changed_data) & {"closed_on"}
            and self.instance.closed_on
            and (freeze := FreezeDate.objects.up_to())
            and self.instance.closed_on <= freeze
        ):
            self.add_warning(
                _(
                    "This project has been closed on or before {}. Reopening it"
                    " or changing the closing date changes the statistics of"
                    " frozen periods."
                ).format(local_date_format(freeze)),
                code="reopen-frozen-project",
            )

        if (
            set(self.changed_data) & {"closed_on"}
            and (closed_on := data.get("closed_on"))
            and (freeze := FreezeDate.objects.up_to())
            and closed_on <= freeze
        ):
            self.add_error(
                "closed_on",
                _(
                    "Cannot close a project with a date of {} or earlier anymore."
                ).format(local_date_format(freeze)),
            )

        return data

    def _logging_until_warnings(self, data):
        """Entries and planned work after the date logging now ends on"""
        if (
            not self.instance.pk
            or "logging_until" not in self.changed_data
            or not (logging_until := data.get("logging_until"))
        ):
            return
        if (latest := self.instance.latest_logged_on()) and latest > logging_until:
            self.add_warning(
                _(
                    "Hours or costs are dated after %(logging_until)s already, the"
                    " latest on %(latest)s. They stay on this project unless you"
                    " move them."
                )
                % {
                    "logging_until": local_date_format(logging_until),
                    "latest": local_date_format(latest),
                },
                code="entries-after-logging-until",
            )
        if work := [
            str(work)
            for work in self.instance.planned_work.select_related("user")
            if max(work.weeks) > logging_until
        ]:
            self.add_warning(
                _(
                    "Work is planned after %(logging_until)s, move it to another"
                    " project or delete it: %(work)s."
                )
                % {
                    "logging_until": local_date_format(logging_until),
                    "work": ", ".join(work),
                },
                code="planned-work-after-logging-until",
            )

    def _reopening_warnings(self, data):
        """Projected invoices of closed projects count nowhere, reopened they
        count again (also overdue ones, in their month)"""
        if not (
            self.instance.pk
            and "closed_on" in self.changed_data
            and not data.get("closed_on")
            and self.instance.closed_on
        ):
            return
        # Like gross_margin_components() for open projects
        projected = sum_of(
            ProjectedInvoice.objects.filter(project=self.instance),
            field="gross_margin",
        )
        invoiced = gross_margin_components(
            [self.instance.pk], invoiced_until=dt.date.today(), planned=True
        )[self.instance.pk]["invoiced"]
        if (delta := projected - invoiced) > 0:
            self.add_warning(
                _(
                    "Projected invoices of %(amount)s haven't been invoiced,"
                    " reopening adds them to the planned invoicing again, also"
                    " those planned for past months. Update or delete them if"
                    " they're outdated."
                )
                % {"amount": currency(delta)},
                code="projected-invoices-reopened",
            )

    def _activity_after_closing_warning(self, closed_on):
        """Hours, costs or invoices dated after the closing date"""
        from workbench.logbook.models import LoggedCost, LoggedHours

        if latest := max(
            filter(
                None,
                [
                    LoggedHours.objects
                    .filter(service__project=self.instance, rendered_on__gt=closed_on)
                    .order_by("-rendered_on")
                    .values_list("rendered_on", flat=True)
                    .first(),
                    LoggedCost.objects
                    .filter(service__project=self.instance, rendered_on__gt=closed_on)
                    .order_by("-rendered_on")
                    .values_list("rendered_on", flat=True)
                    .first(),
                    self.instance.invoices
                    .exclude(status=Invoice.CANCELED)
                    .filter(invoiced_on__gt=closed_on)
                    .order_by("-invoiced_on")
                    .values_list("invoiced_on", flat=True)
                    .first(),
                ],
            ),
            default=None,
        ):
            self.add_warning(
                _(
                    "Hours, costs or invoices are dated after %(closed_on)s, the"
                    " latest on %(latest)s. Closed on that date, the project"
                    " leaves the accruals and the budget statistics from then"
                    " on. Are you sure?"
                )
                % {
                    "closed_on": local_date_format(closed_on),
                    "latest": local_date_format(latest),
                },
                code="activity-after-closing",
            )

    def _closing_warnings(self, data):
        """Like final invoices closing the project; correcting the closing
        date to an earlier one only warns about activity after it"""
        if not (
            self.instance.pk
            and "closed_on" in self.changed_data
            and data.get("closed_on")
        ):
            return
        if self.instance.closed_on:
            if data["closed_on"] < self.instance.closed_on:
                self._activity_after_closing_warning(data["closed_on"])
            return
        # Down payments which are the only invoices are prepayments
        if (
            self.instance.invoices
            .exclude(status=Invoice.CANCELED)
            .exclude(type=Invoice.DOWN_PAYMENT)
            .exists()
        ) and (
            not_applied := Invoice.objects
            .invoiced()
            .filter(
                project=self.instance,
                type=Invoice.DOWN_PAYMENT,
                down_payment_applied_to__isnull=True,
            )
            .order_by("_code")
        ):
            self.add_warning(
                _(
                    "Down payments of this project haven't been applied to any"
                    " invoice: %(invoices)s. Are you sure you want to close"
                    " the project?"
                )
                % {"invoices": ", ".join(invoice.code for invoice in not_applied)},
                code="down-payments-not-applied",
            )
        from workbench.projects.closing import deals_settled_by

        settled = offers_settled_by_closing(self.instance)
        deals = deals_settled_by([self.instance])
        # Settled offers and declined deals get the closing date
        closed_on = data["closed_on"]
        if later := [
            *(
                f"{offer.code} {offer.title}"
                for offer in settled
                if offer.offered_on and offer.offered_on > closed_on
            ),
            *(
                f"{deal.code} {deal.title}"
                for deal in deals
                if timezone.localdate(deal.created_at) > closed_on
            ),
        ]:
            self.add_warning(
                _(
                    "Offers have been sent or deals created after %(closed_on)s,"
                    " closing declines them on that date: %(objects)s. Are you"
                    " sure?"
                )
                % {
                    "closed_on": local_date_format(closed_on),
                    "objects": ", ".join(later),
                },
                code="closed-before-offered",
            )
        self._activity_after_closing_warning(closed_on)
        if offered := [offer for offer in settled if offer.status == offer.OFFERED]:
            self.add_warning(
                _(
                    "Closing the project declines these sent offers nobody"
                    " answered: %(offers)s."
                )
                % {
                    "offers": ", ".join(
                        f"{offer.code} {offer.title}" for offer in offered
                    )
                },
                code="offers-declined",
            )
        if deals:
            self.add_warning(
                _("Closing the project declines its open deals: %(deals)s.")
                % {"deals": ", ".join(f"{deal.code} {deal.title}" for deal in deals)},
                code="deals-declined",
            )
            from workbench.deals.forms import waiting_counted_on_own_warning

            waiting_counted_on_own_warning(self, self.instance, without_open=True)
        from workbench.reporting.key_data import projected_gross_margin

        # Like the key data: projections not invoiced yet, also overdue ones
        if rows := projected_gross_margin(Project.objects.filter(pk=self.instance.pk))[
            "projects"
        ]:
            self.add_warning(
                _(
                    "Projected invoices of %(amount)s haven't been invoiced"
                    " yet, closing removes them from the planned invoicing."
                    " Are you sure you want to close the project?"
                )
                % {"amount": currency(rows[0]["delta"])},
                code="projected-invoices",
            )
        if in_preparation := self.instance.invoices.filter(
            status=Invoice.IN_PREPARATION
        ).order_by("_code"):
            self.add_warning(
                _(
                    "Invoices of this project are still in preparation:"
                    " %(invoices)s. Are you sure you want to close the project?"
                )
                % {"invoices": ", ".join(invoice.code for invoice in in_preparation)},
                code="invoices-in-preparation",
            )

    def _in_use_again(self):
        """Reopened projects use their customer and contact again"""
        return (
            not self.instance.closed_on
            and Project.objects.filter(
                pk=self.instance.pk, closed_on__isnull=False
            ).exists()
        )

    def save(self):
        instance = super().save(commit=False)
        # Correcting the closing date of a closed project settles nothing again
        closing = (
            "closed_on" in self.changed_data
            and instance.closed_on
            and not (
                self.instance.pk
                and Project.objects.filter(
                    pk=self.instance.pk, closed_on__isnull=False
                ).exists()
            )
        )
        # Deals closing declined stay declined, reopening points to them
        reopening = bool(
            self.instance.pk
            and "closed_on" in self.changed_data
            and not instance.closed_on
            and Project.objects.filter(
                pk=self.instance.pk, closed_on__isnull=False
            ).exists()
        )
        if self.instance.pk and self.instance.flat_rate is not None:
            with override(settings.WORKBENCH.PDF_LANGUAGE):
                # Invoiced services keep their rate
                offers = set()
                for service in (
                    self.instance.services
                    .editable()
                    .exclude(pk__in=self.instance.services.invoiced())
                    .select_related("offer")
                ):
                    service.effort_type = gettext("flat rate")
                    service.effort_rate = self.instance.flat_rate
                    service.save(skip_related_model=True)
                    if service.offer:
                        offers.add(service.offer)
                # Their totals follow
                for offer in offers:
                    offer.save()
        if "customer" in self.changed_data and instance.pk:
            # Before saving the project, which refreshes their search text
            instance.invoices.update(customer=instance.customer)
        instance.save()
        if closing:
            from workbench.projects.closing import deals_settled_by, decline_deals

            settle_offers(
                instance,
                request=self.request,
                delete_planned_work=self.cleaned_data.get("delete_planned_work"),
            )
            if deals := decline_deals(deals_settled_by([instance]), instance.closed_on):
                messages.info(
                    self.request,
                    _("The project's open deals have been declined: %(deals)s.")
                    % {"deals": ", ".join(str(deal) for deal in deals)},
                )
        from workbench.deals.models import ClosingType, Deal

        # Not by the closing date: correcting it doesn't move theirs
        # (the API lists them, its messages are dropped)
        instance.deals_staying_declined = (
            list(
                Deal.objects.filter(
                    project=instance,
                    status=Deal.DECLINED,
                    closing_type__key=ClosingType.PROJECT_CLOSED,
                ).order_by("pk")
            )
            if reopening
            else []
        )
        if deals := instance.deals_staying_declined:
            messages.info(
                self.request,
                _(
                    "Closing the project has declined deals, they stay declined"
                    " (reopen them if they're pursued again): %(deals)s."
                )
                % {"deals": ", ".join(str(deal) for deal in deals)},
            )
        return instance


class ProjectCloseForm(ProjectForm):
    """Closes the project with the project form's warnings and questions,
    without the other fields"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.closed_on:
            raise BadRequest
        for name in list(self.fields):
            if name not in {"closed_on", "loaded_state", "delete_planned_work"}:
                self.fields.pop(name)
        self.customer_and_contact = False
        self.fields["closed_on"].required = True
        self.initial["closed_on"] = dt.date.today()
        if not self.is_bound:
            add_delete_planned_work_field(self, self.instance)

    @cached_property
    def changed_data(self):
        # Defaults to today, but always closes the project
        return list({*super().changed_data, "closed_on"})


def delete_future_planned_work(project):
    """Removes the project's planned and external work after the current
    week"""
    project.planned_work.all().delete_after_this_week()
    project.external_work.all().delete_after_this_week()


def add_delete_planned_work_field(form, project):
    """Asks about the future planned and external work of a project which is
    being closed"""
    if (
        project.planned_work.all().after_this_week()
        or project.external_work.all().after_this_week()
    ):
        form.fields["delete_planned_work"] = delete_planned_work_field(
            _("This project has planning entries after the current week. Delete them?")
        )


def offers_settled_by_closing(project):
    """The offers ``settle_offers()`` discards or declines"""
    from workbench.offers.models import Offer

    return [
        offer
        for offer in project.offers.filter(status=Offer.IN_PREPARATION)
        if not ((last := offer.last_closed()) and last[0] == Offer.ACCEPTED)
    ] + list(project.offers.filter(status=Offer.OFFERED))


def settle_offers(project, *, request, delete_planned_work):
    """Open offers can't lead anywhere once the project is closed. Offers in
    preparation which have never been sent are discarded, those which have
    been accepted before (and put back into preparation for editing) are
    accepted again, other ones which have been sent before are declined;
    sent offers nobody answered are declined too. Returns them; the web
    interface (``request``) gets messages too."""
    from workbench.offers.models import Offer

    if delete_planned_work:
        delete_future_planned_work(project)
    discarded, declined, accepted = [], [], []
    for offer in project.offers.filter(status=Offer.IN_PREPARATION):
        if (last := offer.last_closed()) and last[0] == Offer.ACCEPTED:
            offer.status = Offer.ACCEPTED
            offer.closed_on = last[1]
            # Accepted offers need their dates, cleared ones get the date
            # of the acceptance
            offer.offered_on = offer.offered_on or last[1]
            offer.valid_until = offer.valid_until or max(offer.offered_on, last[1])
            offer.save()
            accepted.append(offer)
            continue
        if offer.offered_on:
            offer.status = Offer.DECLINED
            offer.valid_until = offer.valid_until or max(
                offer.offered_on, project.closed_on
            )
            declined.append(offer)
        else:
            offer.status = Offer.DISCARDED
            discarded.append(offer)
        offer.closed_on = project.closed_on
        offer.save()
    unanswered = []
    for offer in project.offers.filter(status=Offer.OFFERED):
        offer.status = Offer.DECLINED
        offer.closed_on = project.closed_on
        offer.save()
        unanswered.append(offer)
    # Closing old projects lists them in its mails instead
    if request is None:
        return {
            "discarded": discarded,
            "declined": declined + unanswered,
            "accepted": accepted,
        }
    if discarded:
        messages.info(
            request,
            _("Offers in preparation have been discarded: %(offers)s.")
            % {"offers": ", ".join(str(offer) for offer in discarded)},
        )
    if declined:
        messages.info(
            request,
            _(
                "Offers in preparation which have been sent before have been"
                " declined: %(offers)s."
            )
            % {"offers": ", ".join(str(offer) for offer in declined)},
        )
    if unanswered:
        messages.info(
            request,
            _("Sent offers nobody answered have been declined: %(offers)s.")
            % {"offers": ", ".join(str(offer) for offer in unanswered)},
        )
    if accepted:
        messages.info(
            request,
            _(
                "Offers in preparation which have been accepted before have"
                " been accepted again: %(offers)s."
            )
            % {"offers": ", ".join(str(offer) for offer in accepted)},
        )
    return {
        "discarded": discarded,
        "declined": declined + unanswered,
        "accepted": accepted,
    }


class ServiceForm(ModelForm):
    service_type = forms.ModelChoiceField(
        ServiceType.objects.all(),
        label=ServiceType._meta.verbose_name,
        required=False,
        help_text=_("Optional, but useful for quickly filling the fields below."),
    )

    class Meta:
        model = Service
        fields = [
            "title",
            "description",
            "external_reference",
            "allow_logging",
            "offer",
            "is_optional",
            "effort_type",
            "effort_hours",
            "effort_rate",
            "cost",
            "third_party_costs",
        ]
        widgets = {"description": Textarea()}

    def __init__(self, *args, **kwargs):
        self.project = kwargs.pop("project", None)
        if not self.project:
            self.project = kwargs["instance"].project
        elif self.project.flat_rate is not None:
            with override(settings.WORKBENCH.PDF_LANGUAGE):
                kwargs["instance"] = Service(
                    effort_type=gettext("flat rate"), effort_rate=self.project.flat_rate
                )

        super().__init__(*args, **kwargs)

        from workbench.offers.models import Offer

        # Only offers which may receive services are valid, not only offered
        include = getattr(self.instance, "offer_id", None)
        self.fields["offer"].queryset = self.project.offers.filter(
            Q(status__lte=Offer.SERVICE_GROUP) | Q(pk=include)
        )
        self.fields["offer"].choices = self.project.offers.service_form_choices(
            include=include
        )
        self.instance.project = self.project
        # Discounts reduce totals, not negative hours
        self.fields["effort_hours"].validators.append(MinValueValidator(0))

        # New services of an offer (from the offer on the project page)
        if (
            not self.instance.pk
            and (offer := self.request.GET.get("offer", "")).isascii()
            and offer.isdigit()
            and (offer := self.fields["offer"].queryset.filter(pk=offer).first())
        ):
            self.initial["offer"] = offer.pk

        offer = self.instance.offer
        if offer and offer.status > offer.SERVICE_GROUP:
            for field in self.fields:
                if field not in {"allow_logging", "external_reference"}:
                    self.fields[field].disabled = True

            if self.request.method == "GET":
                messages.warning(
                    self.request,
                    _(
                        "Most fields are disabled because service is bound"
                        " to an offer which is not in preparation anymore."
                    ),
                )

        if self.project.flat_rate is not None:
            self.fields["effort_type"].disabled = True
            self.fields["effort_rate"].disabled = True
            self.fields.pop("service_type")

    def clean(self):
        data = super().clean()
        if {"effort_type", "effort_rate"} & set(
            self.changed_data
        ) and self.instance.is_invoiced:
            # The logbook of invoiced work would be valued differently
            self.add_error(
                "effort_rate",
                _(
                    "This service has been invoiced already,"
                    " its effort type and rate cannot be changed."
                ),
            )
        if "offer" in self.changed_data and (
            error := self.instance.retainer_error(data.get("offer"))
        ):
            self.add_error("offer", error)
        # Leaving the offer or costing less
        if self.instance.pk and self.instance.offer_id:
            stays = data.get("offer", self.instance.offer) == self.instance.offer
            cost = data.get("cost") or Z2
            if data.get("effort_hours") and data.get("effort_rate"):
                cost += data["effort_hours"] * data["effort_rate"]
            if error := self.instance.discount_error(
                remaining=cost if stays and not data.get("is_optional") else Z2
            ):
                self.add_error(None, error)
        if (
            (not self.instance.pk or "offer" in self.changed_data)
            and (offer := data.get("offer"))
            and offer.work_completed_on
        ):
            self.add_warning(
                _(
                    "The work of the offer %(offer)s has been completed on"
                    " %(date)s, its services can't be logged on anymore."
                )
                % {
                    "offer": offer,
                    "date": local_date_format(offer.work_completed_on),
                },
                code="work-completed",
            )
        warn_about_third_party_costs(self, data, "cost")
        # Only warn about what's changed, not about old services
        if (
            "title" in self.changed_data
            and data.get("title")
            and not is_title_specific(data["title"])
        ):
            self.add_warning(
                _(
                    "This title seems awfully unspecific."
                    " Please use specific titles for services."
                ),
                code="unspecific-service",
            )
        if (
            "description" in self.changed_data
            and data.get("description")
            and is_only_url(data["description"])
        ):
            self.add_warning(
                _(
                    "The description should not only contain a URL."
                    " Please use the external reference field for this."
                ),
                code="description-only-url",
            )
        return data

    def save(self):
        instance = super().save(commit=False)
        if "offer" in self.changed_data and instance.offer:
            # Added or moved to an offer: at its end, after its headings too
            instance.position = 10 + max(
                (item.position for item in instance.offer.items() if item != instance),
                default=0,
            )
        instance.save()
        return instance


def logbook_locked_warning(project):
    """Warning (``logbook-locked``) when moving logbook entries of a project
    closed too long ago to change them, or None"""
    if not project.is_logbook_locked:
        return None
    return _(
        "This project has been closed too long ago, moving its logbook entries"
        " changes its past figures."
    )


class ReassignLogbookForm(Form):
    service = forms.ModelChoiceField(
        Service.objects.all(), label=Service._meta.verbose_name
    )

    def __init__(self, *args, **kwargs):
        self.from_service = kwargs.pop("instance")
        super().__init__(*args, **kwargs)
        self.fields[
            "service"
        ].queryset = self.from_service.project.services.logging().exclude(
            pk=self.from_service.pk
        )

        # Invoiced entries stay with the old service unless they are included,
        # e.g. when an issue moved to another offer: what has been invoiced
        # stays, the rest moves
        if (
            self.from_service.loggedhours.filter(invoice_service__isnull=False).exists()
            or self.from_service.loggedcosts.filter(
                invoice_service__isnull=False
            ).exists()
        ):
            self.fields["include_invoiced"] = forms.BooleanField(
                label=_("Also reassign invoiced logbook entries"),
                help_text=_(
                    "Otherwise they stay with this service, to which their invoice lines refer."
                ),
                required=False,
            )

    def clean(self):
        data = super().clean()
        # Possible for clean ups, but changes the past figures
        if warning := logbook_locked_warning(self.from_service.project):
            self.add_warning(warning, code="logbook-locked")
        if (
            (service := data.get("service"))
            and data.get("include_invoiced")
            and (service.effort_type, service.effort_rate)
            != (self.from_service.effort_type, self.from_service.effort_rate)
            and self.from_service.loggedhours.filter(
                invoice_service__isnull=False
            ).exists()
        ):
            self.add_warning(
                _(
                    "The services have different effort types or rates, the"
                    " invoiced hours will be valued with the rate of %(service)s."
                )
                % {"service": service},
                code="different-rate",
            )
        return data

    def logbook_entries(self):
        """The logged hours and costs which are reassigned"""
        hours = self.from_service.loggedhours.all()
        costs = self.from_service.loggedcosts.all()
        if not self.cleaned_data.get("include_invoiced"):
            hours = hours.filter(invoice_service__isnull=True)
            costs = costs.filter(invoice_service__isnull=True)
        return hours, costs

    def save(self):
        service = self.cleaned_data["service"]
        hours, costs = self.logbook_entries()
        hours.update(service=service)
        costs.update(service=service)
        return service


@add_prefix("modal")
class ServiceMergeForm(Form):
    """Merge a service into another service of the same project, see
    merge_services()"""

    def __init__(self, *args, **kwargs):
        self.instance = kwargs.pop("instance")
        super().__init__(*args, **kwargs)
        services = self.instance.project.services.exclude(pk=self.instance.pk)
        self.fields["into"] = forms.ModelChoiceField(
            services,
            label=_("Merge into"),
            help_text=_(
                "Logged hours and costs (also invoiced ones), invoice lines,"
                " timestamps and pins move there, this service is deleted."
            ),
            widget=ComboboxSelect,
        )
        self.fields["into"].choices = services.choices()

    def clean(self):
        data = super().clean()
        offer = self.instance.offer
        if offer and not offer.services_changeable:
            # Offers which have been sent keep their services
            self.add_error(
                None,
                _(
                    "Cannot merge a service bound to an offer"
                    " which has been sent already."
                ),
            )
        if warning := logbook_locked_warning(self.instance.project):
            self.add_warning(warning, code="logbook-locked")
        # The merged service is deleted
        if error := self.instance.discount_error():
            self.add_error(None, error)
        keep = data.get("into")
        # The logged work moves to the service kept
        if keep and (error := self.instance.retainer_error(keep.offer)):
            self.add_error("into", error)
        elif keep and not keep.is_logging_allowed():
            self.add_warning(
                _(
                    "%(service)s doesn't allow logging anymore. The logged hours"
                    " and costs move there, nobody can log on this work"
                    " afterwards."
                )
                % {"service": keep},
                code="logging-not-allowed",
            )
        if (
            keep
            and (keep.effort_type, keep.effort_rate)
            != (self.instance.effort_type, self.instance.effort_rate)
            and self.instance.loggedhours.exists()
        ):
            self.add_warning(
                _(
                    "The services have different effort types or rates, the"
                    " logged hours will be valued with the rate of %(service)s."
                )
                % {"service": keep},
                code="different-rate",
            )

        # Invoice lines make services count as invoiced, the offer as well
        def invoiced(service):
            return service.invoice_services.exclude(
                invoice__status=Invoice.CANCELED
            ).exists()

        if (
            keep
            and keep.offer
            and keep.offer.status in {keep.offer.OFFERED, keep.offer.ACCEPTED}
            and invoiced(self.instance)
            and not invoiced(keep)
        ):
            self.add_warning(
                _(
                    "This service has been invoiced, %(service)s of %(offer)s"
                    " hasn't. After merging, its offer counts as invoiced and"
                    " the next invoice defaults to the logbook."
                )
                % {"service": keep, "offer": keep.offer},
                code="merge-invoiced-into-offer",
            )
        return data

    def save(self):
        keep = self.cleaned_data["into"]
        merge_services(merged=self.instance, keep=keep)
        return keep


@add_prefix("modal")
class ServiceMoveForm(ModelForm):
    class Meta:
        model = Service
        fields = ["project"]
        widgets = {"project": Autocomplete(model=Project, params={"only_open": "on"})}

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("initial", {}).setdefault("project", "")
        super().__init__(*args, **kwargs)

        if self.instance.offer and self.request.method == "GET":
            messages.error(
                self.request,
                _("Cannot move a service which is already bound to an offer."),
            )

    def clean(self):
        data = super().clean()
        if data.get("project") and data.get("project").closed_on:
            self.add_error("project", _("This project is already closed."))
        # Nothing to move, and the flat rate would change the rate of
        # invoiced services or of services of sent or accepted offers
        if data.get("project") == self.instance.project:
            self.add_error("project", _("The service is already in this project."))
            return data
        if data.get("project") and (
            error := data["project"].logging_until_error(
                latest_rendered_on(
                    self.instance.loggedhours.all(), self.instance.loggedcosts.all()
                )
            )
        ):
            self.add_error("project", error)
        moved = data.get("project") and data["project"] != self.instance.project
        # Like LoggedMoveForm: the logbook of closed projects stays as it is,
        # services without logged hours or costs may move
        if (
            moved
            and self.instance.project.closed_on
            and (
                self.instance.loggedhours.exists() or self.instance.loggedcosts.exists()
            )
        ):
            self.add_error(
                "project", _("Cannot move logbook entries of closed projects.")
            )
        # The invoice stays with the project, its work has to stay too
        elif (
            data.get("project")
            and data["project"] != self.instance.project
            and (
                self.instance.loggedhours.filter(archived_at__isnull=False).exists()
                or self.instance.loggedcosts.filter(archived_at__isnull=False).exists()
            )
        ):
            self.add_error(
                "project",
                _(
                    "Logged hours or costs of this service have been invoiced"
                    " already, it cannot be moved to another project."
                ),
            )
        elif (
            data.get("project")
            and data["project"] != self.instance.project
            and self.instance.is_invoiced
        ):
            self.add_error(
                "project",
                _(
                    "This service has been invoiced already,"
                    " it cannot be moved to another project."
                ),
            )

        if (
            data.get("project")
            and data["project"].flat_rate is not None
            and data["project"].flat_rate != self.instance.effort_rate
        ):
            self.add_warning(
                _(
                    "The project %(project)s has a flat rate which will be applied"
                    " to this service too."
                )
                % {"project": data["project"]},
                code="new-project-has-flat-rate",
            )
        return data

    def save(self):
        instance = super().save(commit=False)
        if instance.project.flat_rate is not None:
            with override(settings.WORKBENCH.PDF_LANGUAGE):
                instance.effort_type = gettext("flat rate")
            instance.effort_rate = instance.project.flat_rate
        instance.save()
        return instance


@add_prefix("modal")
class ProjectAutocompleteForm(forms.Form):
    project = forms.ModelChoiceField(
        queryset=Project.objects.all(),
        widget=Autocomplete(model=Project, params={"only_open": "on"}),
        label="",
        required=False,
    )

    def __init__(self, *args, **kwargs):
        logging = kwargs.pop("logging", False)
        super().__init__(*args, **kwargs)
        self.fields["service"] = forms.ModelChoiceField(
            queryset=Service.objects.all(),
            widget=Autocomplete(
                model=Service, params={"logging": "on" if logging else ""}
            ),
            label="",
            required=False,
        )

    def clean(self):
        data = super().clean()
        if data["service"]:
            data["project"] = data["service"].project
            return data
        if data["project"]:
            return data
        self.add_error("project", _("This field is required."))
        return data


class OffersRenumberForm(Form):
    def __init__(self, *args, **kwargs):
        self.project = kwargs.pop("instance")

        super().__init__(*args, **kwargs)

        self.offers = self.project.offers.order_by("_code")
        for offer in self.offers:
            self.fields[f"offer_{offer.pk}_code"] = forms.IntegerField(
                label=str(offer),
                initial=offer._code,
                min_value=1,
                max_value=2**31 - 1,
            )

    def clean(self):
        data = super().clean()
        self.codes = {
            offer: data.get(f"offer_{offer.pk}_code") for offer in self.offers
        }
        if len(self.codes) != len(set(self.codes.values())):
            raise forms.ValidationError(_("Codes must be unique."))
        return data

    def save(self):
        for offer, code in self.codes.items():
            offer._code = code
            # Renumbering resolves duplicates from before Workbench
            offer._code_suffix = ""
            offer.save()
        return self.project


class ProjectedInvoiceForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        validate_dates(self)

    def clean(self):
        data = super().clean()
        if not self.instance.pk and self.instance.project.closed_on:
            raise forms.ValidationError(_("This project is already closed."))
        if (
            "invoiced_on" in self.changed_data
            and (invoiced_on := data.get("invoiced_on"))
            and invoiced_on <= (freeze := FreezeDate.objects.up_to())
        ):
            self.add_error(
                "invoiced_on",
                _(
                    "Cannot project invoices with a date of {} or earlier anymore."
                ).format(local_date_format(freeze)),
            )
        return data


ProjectedInvoiceFormset = inlineformset_factory(
    Project,
    ProjectedInvoice,
    form=ProjectedInvoiceForm,
    fields=["invoiced_on", "gross_margin", "description"],
    extra=0,
    widgets={
        "invoiced_on": DateInput,
    },
)


class ProjectedInvoicesProjectForm(ModelForm):
    class Meta:
        model = Project
        fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        kwargs.pop("request")
        self.formsets = {
            "projected_invoices": ProjectedInvoiceFormset(*args, **kwargs),
        }

    def is_valid(self):
        return all(
            [super().is_valid()]
            + [formset.is_valid() for formset in self.formsets.values()]
        )

    def save(self, *, commit=True):
        instance = super().save()
        for formset in self.formsets.values():
            formset.save()
        return instance


@add_prefix("modal")
class BudgetTransferForm(ModelForm):
    class Meta:
        model = BudgetTransfer
        fields = ("to_project", "title", "amount", "notes")
        widgets = {
            "to_project": Autocomplete(model=Project, params={"only_open": "on"}),
            "notes": Textarea,
        }

    def __init__(self, *args, **kwargs):
        self.project = kwargs.pop("project", None)
        if not self.project:  # Updating
            self.project = kwargs["instance"].from_project
        super().__init__(*args, **kwargs)
        self.instance.from_project = self.project

        self.fields["amount"].widget.attrs["min"] = "0.01"
        self.fields["amount"].help_text = format_html(
            "{} {}",
            _("Part of the total invoiced on %(project)s.") % {"project": self.project},
            _("Available: %(available)s.")
            % {"available": currency(self.available_amount())},
        )

    def clean_amount(self):
        amount = self.cleaned_data.get("amount")
        if amount is not None and amount <= 0:
            raise forms.ValidationError(_("Transfers move positive amounts."))
        return amount

    def available_amount(self):
        """What is left of this project's budget for this transfer: the gross
        margin with all other transfers (it is floored at 0, adding this
        transfer back wouldn't do)."""
        return project_gross_margin(
            self.project, without_transfer=self.instance if self.instance.pk else None
        )["gross_margin"]

    def clean(self):
        data = super().clean()

        # Transfers to projects closed later stay as they are
        if (
            (to_project := data.get("to_project"))
            and to_project.closed_on
            and "to_project" in self.changed_data
        ):
            self.add_error("to_project", _("This project is already closed."))

        # Budget which never was on the project can't be transferred, else a
        # project could be used to silence warnings elsewhere forever
        if (amount := data.get("amount")) and amount > (
            invoiced := self.invoiced_amount()
        ):
            self.add_error(
                "amount",
                _(
                    "At most %(amount)s can be transferred: what has been"
                    " invoiced on %(project)s, less its other transfers."
                )
                % {"amount": currency(max(invoiced, Z2)), "project": self.project},
            )
        # No chains: budget moves once, from where it has been invoiced
        others = BudgetTransfer.objects.exclude(pk=self.instance.pk)
        if others.filter(to_project=self.project).exists():
            self.add_error(
                None,
                _(
                    "Budget has been transferred to %(project)s, transfers"
                    " can't be chained."
                )
                % {"project": self.project},
            )
        if to_project and others.filter(from_project=to_project).exists():
            self.add_error(
                "to_project",
                _(
                    "%(project)s transfers budget away itself, transfers"
                    " can't be chained."
                )
                % {"project": to_project},
            )
        # Warnings once confirmed don't come back for changes of the title
        # or the notes
        amount_changed = "amount" in self.changed_data
        if (
            amount
            and amount_changed
            and not self.has_error("amount")
            and amount
            > budget_available(
                self.project,
                without_transfer=self.instance.pk,
                until=dt.date.today(),
            )
        ):
            # The budget statistics count invoices from their date on, the
            # transfer from its creation
            later = self.project.invoices.invoiced().filter(
                invoiced_on__gt=dt.date.today()
            )
            self.add_warning(
                _(
                    "Part of this budget is invoiced with invoices dated after"
                    " today: %(invoices)s. Until then the budget statistics"
                    " count the transferred budget as work not invoiced on"
                    " %(project)s. Are you sure?"
                )
                % {
                    "invoices": ", ".join(
                        invoice.code for invoice in later.order_by("invoiced_on")
                    ),
                    "project": self.project,
                },
                code="invoices-dated-later",
            )
        if (
            amount
            and amount_changed
            and amount > self.available_amount()
            and not self.has_error("amount")
        ):
            self.add_warning(
                _(
                    "Moving %(amount)s away leaves %(project)s with a negative"
                    " budget. Are you sure?"
                )
                % {"amount": currency(amount), "project": self.project},
                code="budget-transfer-too-large",
            )

        if amount and amount_changed and amount > (sold := self.sold_amount()):
            # Transfers move the budget of offers whose work isn't finished
            self.add_warning(
                _(
                    "Moving %(amount)s away exceeds the accepted offers of"
                    " %(project)s (%(sold)s after other transfers). The budget"
                    " statistics would count all its work which isn't invoiced"
                    " as beyond the offer. Are you sure?"
                )
                % {
                    "amount": currency(amount),
                    "project": self.project,
                    "sold": currency(sold),
                },
                code="budget-transfer-beyond-offers",
            )

        if (
            to_project
            and "to_project" in self.changed_data
            and (
                without_rate := to_project.services
                .filter(
                    Q(effort_rate__isnull=True) | Q(effort_rate=0),
                    Q(effort_hours__gt=0) | Q(loggedhours__isnull=False),
                )
                .distinct()
                .order_by("position", "pk")
            )
        ):
            # The budget statistics value their hours at 0, the transferred
            # budget would count as accruals of the target project
            self.add_warning(
                _(
                    "Services of %(project)s have no hourly rate: %(services)s."
                    " The budget statistics value their hours at 0, so the"
                    " transferred budget counts as accruals. Set their hourly"
                    " rates. Are you sure?"
                )
                % {
                    "project": to_project,
                    "services": ", ".join(service.title for service in without_rate),
                },
                code="budget-transfer-services-without-rate",
            )

        return data

    def invoiced_amount(self):
        """What has been invoiced on this project less its other transfers"""
        return budget_available(self.project, without_transfer=self.instance.pk)

    def sold_amount(self):
        """The accepted offers and the net transfers of this project, without
        this transfer ("verkauft" of the budget statistics)"""
        accepted = accepted_offers_by_project([self.project.pk])
        adjustments = BudgetTransfer.objects.exclude(pk=self.instance.pk).adjustments(
            projects=[self.project]
        )
        return (
            accepted.get(self.project.id, {}).get("total", Z2)
            + adjustments[self.project.id]
        )

    def save(self):
        instance = super().save(commit=False)
        if not instance.pk:
            instance.created_by = self.request.user
        instance.save()
        return instance
