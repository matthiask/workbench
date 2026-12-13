import datetime as dt

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import NON_FIELD_ERRORS, BadRequest, ValidationError
from django.db.models import Q
from django.utils.html import format_html, format_html_join
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _

from workbench.accounts.models import User
from workbench.contacts.models import Organization, Person
from workbench.deals.models import (
    Attribute,
    AttributeGroup,
    Contribution,
    Deal,
    DealAttribute,
    Value,
    ValueType,
)
from workbench.deals.reporting import offers_without_deal
from workbench.offers.models import Offer
from workbench.projects.models import Project
from workbench.tools.formats import Z2, local_date_format
from workbench.tools.forms import (
    Autocomplete,
    Form,
    ModelForm,
    Textarea,
    add_prefix,
    delete_planned_work_field,
)
from workbench.tools.validation import in_days
from workbench.tools.xlsx import WorkbenchXLSXDocument


class DealSearchForm(Form):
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
            (
                _("Closed"),
                [row for row in Deal.STATUS_CHOICES if row[0] != Deal.OPEN],
            ),
            (
                _("Defined search"),
                [
                    ("archived-valuetypes", _("Deals with archived value types")),
                ],
            ),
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
    # Owners contribute too, "inactive users" are the owners who left
    contributor = forms.TypedChoiceField(
        coerce=int,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contributor"].choices = User.objects.choices(
            collapse_inactive=True, myself=True
        )

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.search(data.get("q"))
        self.should_group_deals = False
        if not data.get("s"):
            queryset = queryset.filter(status=Deal.OPEN).order_by(
                "-probability", "status", "decision_expected_on", "id"
            )
            self.should_group_deals = True
        elif data.get("s") == "archived-valuetypes":
            queryset = queryset.with_archived_valuestypes()
        elif data.get("s") != "all":
            queryset = queryset.filter(status=data.get("s")).order_by(
                "-closed_on", "-pk"
            )
        queryset = self.apply_renamed(queryset, "org", "customer")
        contributor = self.cleaned_data.get("contributor")
        if contributor == 0:
            queryset = queryset.filter(owned_by__is_active=False)
        elif contributor:
            user = self.request.user if contributor == -1 else contributor
            queryset = queryset.filter(
                id__in=Contribution.objects.filter(user=user).values("deal")
            )
        return queryset.select_related("owned_by", "customer", "contact__organization")

    def response(self, request, queryset):
        if request.GET.get("export") == "xlsx":
            xlsx = WorkbenchXLSXDocument()
            values = {
                (v.deal_id, v.type_id): v.value
                for v in Value.objects.filter(deal__in=queryset)
            }
            attributes = {
                (a.deal_id, a.attribute.group_id): a.attribute
                for a in DealAttribute.objects.filter(deal__in=queryset).select_related(
                    "attribute"
                )
            }

            additional = [
                (
                    f"{Value._meta.verbose_name}: {vt}",
                    (lambda deal, id=vt.id: values.get((deal.id, id))),
                )
                for vt in ValueType.objects.all()
            ]
            additional.extend(
                (
                    f"{Attribute._meta.verbose_name}: {ag}",
                    (lambda deal, id=ag.id: attributes.get((deal.id, id))),
                )
                for ag in AttributeGroup.objects.all()
            )
            xlsx.table_from_queryset(queryset, additional=additional)
            return xlsx.to_response("deals.xlsx")
        return None


def warn_if_not_in_preparation(form):
    if form.instance.closed_on and form.request.method == "GET":
        messages.warning(
            form.request,
            _(
                "This deal is already closed."
                " I assume you know what you're doing and wont stand in the way."
            ),
        )


def _initial_from_query(request):
    """New deals take the project, contact or customer they're created from,
    invalid IDs are ignored"""
    if pk := request.GET.get("project"):
        try:
            project = Project.objects.select_related("customer", "contact").get(pk=pk)
        except Project.DoesNotExist, TypeError, ValueError:
            return {}
        return {
            "project": project,
            "customer": project.customer,
            "contact": project.contact,
        }
    if pk := request.GET.get("contact"):
        try:
            contact = Person.objects.get(pk=pk)
        except Person.DoesNotExist, TypeError, ValueError:
            return {}
        return {"customer": contact.organization, "contact": contact}
    if pk := request.GET.get("customer"):
        try:
            return {"customer": Organization.objects.get(pk=pk)}
        except Organization.DoesNotExist, TypeError, ValueError:
            return {}
    return {}


class DealForm(ModelForm):
    user_fields = default_to_current_user = ("owned_by",)
    warn_if_changed_since_loaded = True

    class Meta:
        model = Deal
        fields = (
            "contact",
            "customer",
            "project",
            "title",
            "description",
            "probability",
            "decision_expected_on",
            "owned_by",
        )
        widgets = {
            "customer": Autocomplete(model=Organization, plus=True),
            "contact": Autocomplete(
                model=Person, params={"only_employees": "on"}, plus=True
            ),
            "project": Autocomplete(model=Project),
            "probability": forms.RadioSelect,
            "description": Textarea,
        }

    def __init__(self, *args, **kwargs):
        request = kwargs["request"]
        initial = kwargs.setdefault("initial", {})

        # Initial values only apply to new deals
        if not kwargs.get("instance"):
            initial.update(_initial_from_query(request))

        super().__init__(*args, **kwargs)
        warn_if_not_in_preparation(self)

        field = Value._meta.get_field("value")
        values = (
            {v.type_id: v.value for v in self.instance.values.all()}
            if self.instance.pk
            else {}
        )
        for vt in ValueType.objects.all():
            key = f"value_{vt.id}"

            if vt.is_archived and vt.id not in values:
                continue

            postfix = ", {}".format(_("archived value type")) if vt.is_archived else ""
            self.fields[key] = field.formfield(
                label="{} ({}{})".format(
                    vt.title,
                    _("Total %(currency)s") % {"currency": settings.WORKBENCH.CURRENCY},
                    postfix,
                ),
                required=False,
                initial=values.get(vt.id),
            )

        attributes = (
            {a.group_id: a.id for a in self.instance.attributes.all()}
            if self.instance.id
            else {}
        )
        for group in AttributeGroup.objects.all():
            key = f"attribute_{group.id}"
            if group.is_archived and group.id not in attributes:
                continue

            self.fields[key] = forms.ModelChoiceField(
                queryset=group.attributes.all(),
                required=group.is_required,
                label=group.title,
                widget=forms.RadioSelect,
                initial=attributes.get(group.id),
            )
            self.fields[key].choices = [
                (a.id, str(a))
                for a in group.attributes.active(include=attributes.get(group.id))
            ]

        self.fields["decision_expected_on"].help_text = format_html(
            "{} {}",
            _("Expected"),
            format_html_join(
                ", ",
                '<a href="#" data-field-value="{}">{}</a>',
                [
                    (in_days(7).isoformat(), _("in one week")),
                    (in_days(30).isoformat(), _("in one month")),
                    (in_days(60).isoformat(), _("in two months")),
                    (in_days(90).isoformat(), _("in three months")),
                ],
            ),
        )

        q = Q(is_active=True)
        if self.instance.pk:
            q |= Q(id__in=self.instance.contributors.values_list("id", flat=True))

        weights = (
            dict(self.instance.contributions.values_list("user_id", "weight"))
            if self.instance.pk
            else {request.user.pk: 100}
        )

        contribution_select_fields = []
        for user in User.objects.filter(q):
            name = f"user_{user.id}_contribution"
            self.fields[name] = forms.TypedChoiceField(
                label=user.get_full_name(),
                widget=ContributionSelect,
                choices=[
                    (0, _("normal")),
                    (50, _("contributing force")),
                    (100, _("main driving force")),
                ],
                initial=weights.get(user.id, 0),
                coerce=int,
                required=False,
            )
            contribution_select_fields.append(name)
        self.contribution_select_fields = ",".join(contribution_select_fields)

        # Unknown is only kept for the history
        self.fields["probability"].choices = [
            choice
            for choice in self.fields["probability"].choices
            if choice[0] != Deal.UNKNOWN
        ]

    def stored_state(self):
        """The values, attributes and contributions are edited here too"""
        return super().stored_state() | {
            "values": (
                Value._meta.verbose_name_plural,
                sorted(self.instance.values.values_list("type", "value")),
            ),
            "attributes": (
                Attribute._meta.verbose_name_plural,
                sorted(self.instance.attributes.values_list("pk", flat=True)),
            ),
            "contributions": (
                Contribution._meta.verbose_name_plural,
                sorted(self.instance.contributions.values_list("user", "weight")),
            ),
        }

    def clean(self):
        data = super().clean()
        if (
            self.instance.status == Deal.OPEN
            and data.get("probability") == Deal.HIGH
            and not data.get("decision_expected_on")
        ):
            self.add_error(
                "decision_expected_on",
                _("This field is required when probability is high."),
            )
        owner = data.get("owned_by")
        previous = self.instance.owned_by if self.instance.pk else None
        if owner and previous and owner != previous:
            # The new owner takes over the old owner's contribution, unless
            # the contributions of either of them are changed too
            fields = {
                f"user_{previous.pk}_contribution",
                f"user_{owner.pk}_contribution",
            }
            if fields <= set(self.fields) and not fields & set(self.changed_data):
                old_field, new_field = (
                    f"user_{previous.pk}_contribution",
                    f"user_{owner.pk}_contribution",
                )
                data[new_field] = (
                    max(data.get(old_field) or 0, data.get(new_field) or 0) or 100
                )
                data[old_field] = 0
        if (
            owner
            and (field := f"user_{owner.pk}_contribution") in self.fields
            and not data.get(field)
        ):
            self.add_error("owned_by", _("The owner has to contribute to the deal."))
        self._check_project(data)
        if self.instance.status == Deal.ACCEPTED and any(
            name in {"owned_by", "project"}
            or name.startswith("value_")
            or (name.startswith("user_") and name.endswith("_contribution"))
            for name in self.changed_data
        ):
            self.add_warning(
                _(
                    "This deal has been accepted, the accepted deals report"
                    " counts its values and contributions, also in past"
                    " months. Change them only to correct them."
                ),
                code="deal-accepted",
            )
        return data

    def _check_project(self, data):
        """Deals sell work on one project (``specs/deals-projects.md``)"""
        if not (project := data.get("project")) or "project" not in self.changed_data:
            return
        if project.type == Project.INTERNAL:
            self.add_error("project", _("Internal projects can't be linked to deals."))
        elif (customer := data.get("customer")) and project.customer_id != customer.pk:
            self.add_warning(
                _(
                    "The project %(project)s belongs to %(customer)s, not to the"
                    " deal's customer %(deal_customer)s."
                )
                % {
                    "project": project.code,
                    "customer": project.customer,
                    "deal_customer": customer,
                },
                code="other-customer",
            )
        if project.closed_on and self.instance.status == Deal.OPEN:
            self.add_warning(
                _(
                    "The project %(project)s is closed, closing projects"
                    " declines their open deals."
                )
                % {"project": project.code},
                code="project-closed",
            )

    def save(self):
        instance = super().save(commit=False)
        values = {}

        for vt in ValueType.objects.all():
            key = f"value_{vt.id}"
            if self.cleaned_data.get(key):
                values[vt] = self.cleaned_data[key]

        instance.value = sum(values.values(), Z2)
        instance.save(skip_value_calculation=True)

        instance.values.exclude(type__in=values.keys()).delete()
        for vt, value in values.items():
            instance.values.update_or_create(type=vt, defaults={"value": value})

        attributes = []
        for group in AttributeGroup.objects.all():
            key = f"attribute_{group.id}"

            if self.cleaned_data.get(key) is not None:
                attributes.append(self.cleaned_data.get(key))

        instance.attributes.set(attributes)
        self.save_m2m()

        to_delete = []
        for user in User.objects.all():
            name = f"user_{user.id}_contribution"
            weight = self.cleaned_data.get(name) or 0
            if weight:
                instance.contributions.update_or_create(
                    user=user, defaults={"weight": weight}
                )
            else:
                to_delete.append(user.id)
        if to_delete:
            instance.contributions.filter(user__in=to_delete).delete()

        return instance


class ContributionSelect(forms.RadioSelect):
    template_name = "deals/contribution_select.html"


def _field_errors(instance, exc):
    """The errors of ``full_clean()`` with the labels of their fields"""
    if not hasattr(exc, "error_dict"):
        return " ".join(exc.messages)
    return " ".join(
        message
        if field == NON_FIELD_ERRORS
        else f"{capfirst(instance._meta.get_field(field).verbose_name)}: {message}"
        for field, messages in exc.message_dict.items()
        for message in messages
    )


class SetStatusForm(ModelForm):
    class Meta:
        model = Deal
        fields = ["status", "closed_on", "closing_type", "closing_notice"]
        widgets = {
            "status": forms.RadioSelect,
            "closing_type": forms.RadioSelect,
            "closing_notice": Textarea,
        }

    def __init__(self, *args, status=None, **kwargs):
        """The web interface passes the new status in the query string, the
        API as ``status``"""
        instance = kwargs["instance"]
        if status is None:
            try:
                status = int(kwargs["request"].GET.get("status", instance.status))
            except (TypeError, ValueError) as exc:
                raise BadRequest from exc
        was_open = instance.closed_on is None
        # The API sets the new status on the instance already
        self.status_before = (
            Deal.objects.filter(pk=instance.pk).values_list("status", flat=True)[0]
            if instance.pk
            else None
        )
        status_changes = self.status_before != status
        instance.status = status
        if instance.status in {Deal.ACCEPTED, Deal.DECLINED}:
            # Closed deals keep their date when changing the closing, a
            # change between accepted and declined happens today
            instance.closed_on = (
                dt.date.today()
                if status_changes or not instance.closed_on
                else instance.closed_on
            )
        elif instance.status == Deal.OPEN:
            instance.closed_on = None
            instance.closing_type = None
            instance.closing_notice = ""

        super().__init__(*args, **kwargs)
        self.fields["status"].disabled = True

        if instance.status == Deal.OPEN:
            self.fields.pop("closed_on")
            self.fields.pop("closing_type")
            self.fields.pop("closing_notice")

        elif instance.status == Deal.ACCEPTED:
            self.fields["closed_on"].required = True
            self.fields["closing_type"].empty_label = None
            self.fields["closing_type"].label = _("Award of contract")
            self.fields["closing_type"].required = True
            self.fields["closing_type"].queryset = (
                self
                .fields["closing_type"]
                .queryset.selectable()
                .filter(represents_a_win=True)
            )

        elif instance.status == Deal.DECLINED:
            self.fields["closed_on"].required = True
            self.fields["closing_type"].empty_label = None
            self.fields["closing_type"].label = _("Reason for losing")
            self.fields["closing_type"].required = True
            self.fields["closing_type"].queryset = (
                self
                .fields["closing_type"]
                .queryset.selectable()
                .filter(represents_a_win=False)
            )

        else:
            raise BadRequest

        # Reopened deals (e.g. to change their offers) are dated today again
        if (
            instance.status != Deal.OPEN
            and was_open
            and instance.pk
            and (last := instance.last_closed())
        ):
            last_status, last_closed_on = last
            self.fields["closed_on"].help_text = format_html(
                '{} <a href="#" data-field-value="{}">{}</a>',
                (
                    _("Last accepted on %s.")
                    if last_status == Deal.ACCEPTED
                    else _("Last closed on %s.")
                )
                % local_date_format(last_closed_on),
                last_closed_on.isoformat(),
                _("Use this date"),
            )

        if instance.status != Deal.OPEN:
            related_offers = instance.related_offers.select_related(
                "owned_by", "project"
            )
            if related_offers:
                self.fields["related_offers"] = forms.ModelMultipleChoiceField(
                    queryset=related_offers,
                    label=_("Accept offers")
                    if instance.status == Deal.ACCEPTED
                    else _("Decline offers"),
                    required=False,
                    widget=forms.CheckboxSelectMultiple,
                    # Customers may have received drafts of offers in
                    # preparation; service groups are never sent. Settled
                    # offers (by another deal, the offer form or before
                    # reopening this deal) are only changed when selected,
                    # so are offers linked to the deal after closing it when
                    # only its closing changes.
                    initial=[
                        offer.id
                        for offer in related_offers
                        if offer.status in {offer.IN_PREPARATION, offer.OFFERED}
                    ]
                    if status_changes
                    else [],
                )
                self.fields["related_offers"].choices = [
                    (
                        offer.id,
                        format_html("{}<br>{}", offer.__html__(), offer.status_badge),
                    )
                    for offer in related_offers
                ]
                if instance.status == Deal.ACCEPTED and any(
                    offer.status == offer.IN_PREPARATION
                    and (last := offer.last_closed())
                    and last[0] == offer.ACCEPTED
                    for offer in related_offers
                ):
                    self.fields["related_offers"].help_text = _(
                        "Offers in preparation are selected, also those which"
                        " have been accepted before and put back into"
                        " preparation for editing: they are accepted again"
                        " with this date."
                    )

                if instance.status == Deal.DECLINED and any(
                    offer.planned_work.all().after_this_week()
                    for offer in related_offers
                ):
                    self.fields["delete_planned_work"] = delete_planned_work_field(
                        _(
                            "Some of these offers have planning entries after"
                            " the current week linked to them. Delete them now"
                            " that the offers are being declined?"
                        )
                    )
                    # Only required if declined offers have planned work,
                    # see clean()
                    self.fields["delete_planned_work"].required = False

    def _settle_offers(self, data):
        """Set the status of the offers settled with the deal"""
        for offer in self.offers_to_update:
            if (
                data.get("status") == Deal.ACCEPTED
                and offer.status == offer.SERVICE_GROUP
            ):
                # Never offered, so the customer can't have accepted it
                self.add_error(
                    "related_offers",
                    _(
                        '"%(offer)s" is a service group, it hasn\'t been'
                        " offered. Send it as an offer first or leave it out."
                    )
                    % {"offer": offer},
                )
                continue
            if (
                data.get("status") == Deal.DECLINED
                and offer.status == offer.SERVICE_GROUP
                and not offer.offered_on
            ):
                # Never sent, so the customer didn't decline it
                offer.status = offer.DISCARDED
            else:
                offer.status = (
                    offer.ACCEPTED
                    if data.get("status") == Deal.ACCEPTED
                    else offer.DECLINED
                )
                # Drafts are settled with the deal
                if closed_on := data.get("closed_on"):
                    offer.offered_on = offer.offered_on or closed_on
                    offer.valid_until = offer.valid_until or max(
                        offer.offered_on, closed_on
                    )
            # Settled with the deal, also when settled before reopening it
            if closed_on := data.get("closed_on"):
                offer.closed_on = closed_on
            try:
                offer.full_clean()
            except ValidationError as exc:
                self.add_error(
                    "__all__",
                    _(
                        'Setting the status of offer "%(offer)s" to "%(status)s" is'
                        " not possible because of the following errors: %(error)s"
                    )
                    % {
                        "offer": offer,
                        "status": offer.get_status_display(),
                        "error": _field_errors(offer, exc),
                    },
                )

    def clean(self):
        data = super().clean()
        if data["status"] == Deal.OPEN and self.status_before == Deal.ACCEPTED:
            self.add_warning(
                _(
                    "This deal has been accepted, the accepted deals report"
                    " counts it, also in past months. Reopened, it counts"
                    " nowhere until it's closed again, nor do its accepted"
                    " offers."
                ),
                code="deal-accepted",
            )
        if data["status"] == Deal.DECLINED and self.status_before == Deal.ACCEPTED:
            self.add_warning(
                _(
                    "This deal has been accepted, the accepted deals report"
                    " counts it, also in past months. Declined, it doesn't"
                    " count there anymore."
                ),
                code="deal-accepted",
            )
        if data["status"] != Deal.OPEN and not data.get("closing_type"):
            self.add_error(
                "closing_type", _("This field is required when closing a deal.")
            )
        if data.get("status") in {Deal.ACCEPTED, Deal.DECLINED}:
            self.offers_to_update = data.get("related_offers", ())
            field = self.fields.get("delete_planned_work")
            if (
                field
                and data.get("delete_planned_work") in {None, ""}
                and any(
                    offer.planned_work.all().after_this_week()
                    for offer in self.offers_to_update
                )
            ):
                self.add_error("delete_planned_work", field.error_messages["required"])
            self._settle_offers(data)
        # Possible, e.g. accepted by phone before the offer was sent
        if (closed_on := data.get("closed_on")) and (
            sent_later := [
                offer
                for offer in data.get("related_offers", ())
                if offer.offered_on and offer.offered_on > closed_on
            ]
        ):
            self.add_warning(
                _(
                    "Offers have been sent after %(closed_on)s: %(offers)s."
                    " Are you sure?"
                )
                % {
                    "closed_on": local_date_format(closed_on),
                    "offers": ", ".join(str(offer) for offer in sent_later),
                },
                code="closed-before-offered",
            )
        if data.get("status") == Deal.ACCEPTED and (
            copies := self._offers_and_copies(data.get("related_offers", ()))
        ):
            self.add_warning(
                _(
                    "Offers with the same title in the same project are"
                    " accepted, maybe an offer and its revised copy: %(offers)s."
                    " Accept only the offer which has been sold, else it counts"
                    " twice."
                )
                % {"offers": ", ".join(str(offer) for offer in copies)},
                code="offer-and-copy",
            )
        if data.get("status") == Deal.DECLINED:
            self._warn_about_offers_staying_accepted(data)
        if (closed_on := data.get("closed_on")) and closed_on > in_days(90):
            self.add_warning(
                _(
                    "Attention! The closed on date is more than three months in the future!"
                ),
                code="closed-in-future",
            )

        return data

    def _warn_about_offers_staying_accepted(self, data):
        """Accepted offers count on their own after declining the deal"""
        if staying := self.instance.related_offers.filter(
            status=Offer.ACCEPTED
        ).exclude(pk__in=[offer.pk for offer in data.get("related_offers", ())]):
            self.add_warning(
                _(
                    "These offers stay accepted and count as accepted offers"
                    " without deal afterwards: %(offers)s. Select them to"
                    " decline them too."
                )
                % {"offers": ", ".join(str(offer) for offer in staying)},
                code="accepted-offers-stay",
            )
        # Offers covered only by linking their project directly
        if (
            offers := offers_without_deal(ignore=self.instance)
            .filter(project__linked_deals=self.instance)
            .exclude(linked_deals=self.instance)
            .order_by("_code")
        ):
            self.add_warning(count_on_own_warning(offers), code="offers-count-on-own")

    def _offers_and_copies(self, selected):
        """Selected offers sharing their project and title with another
        offer accepted with the deal (selected, or accepted before and
        staying accepted): copies keep the title and join the original's
        open deals (``Offer.copy_to()``)"""
        selected = {offer.pk: offer for offer in selected}
        accepted = {
            offer.pk: offer
            for offer in self.instance.related_offers.filter(status=Offer.ACCEPTED)
        } | selected
        groups = {}
        for offer in accepted.values():
            groups.setdefault((offer.project_id, offer.title.strip()), []).append(offer)
        return sorted(
            (
                offer
                for group in groups.values()
                if len(group) > 1 and any(offer.pk in selected for offer in group)
                for offer in group
            ),
            key=lambda offer: offer.pk,
        )

    def _in_use_again(self):
        """Reopened deals use their customer and contact again"""
        return (
            self.instance.status == Deal.OPEN
            and Deal.objects
            .filter(pk=self.instance.pk)
            .exclude(status=Deal.OPEN)
            .exists()
        )

    def save(self, *args, **kwargs):
        instance = super().save(commit=False)
        assert instance.status in {Deal.OPEN, Deal.ACCEPTED, Deal.DECLINED}

        if instance.status in {Deal.ACCEPTED, Deal.DECLINED}:
            projects = set()
            for offer in self.offers_to_update:
                offer.save()
                projects.add(offer.project)
                if instance.status == Deal.DECLINED and self.cleaned_data.get(
                    "delete_planned_work"
                ):
                    offer.planned_work.all().delete_after_this_week()

            for project in projects:
                project.solely_declined_offers_warning(request=self.request)

        instance.save()
        return instance


# Closing a deal accepts or declines its offers, closed offers are settled;
# service groups are never sent (existing links stay)
LINKABLE_OFFER_STATUSES = {Offer.IN_PREPARATION, Offer.OFFERED}


@add_prefix("modal")
class RelatedOfferForm(Form):
    """Link an offer to an open deal, or unlink it with ``remove=True``

    Accepted deals also take offers which haven't been declined, e.g. the
    detailed offer of a contract the deal sums up; nothing changes, but the
    accepted deals report doesn't count them twice. Offers of other
    customers' projects are a warning, e.g. for agencies and their clients
    or several departments of the same city."""

    offer = forms.ModelChoiceField(
        queryset=Offer.objects.select_related("project"),
        widget=Autocomplete(model=Offer),
        label="",
    )

    def __init__(self, *args, deal, remove=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.deal = deal
        self.remove = remove

    def clean(self):
        data = super().clean()
        late = not self.remove and self.deal.status == Deal.ACCEPTED
        if self.deal.status != Deal.OPEN and not late:
            raise ValidationError(
                _(
                    "Offers can only be linked to and unlinked from open deals,"
                    " reopen the deal first."
                )
            )
        if not (offer := data.get("offer")):
            return data
        linked = self.deal.related_offers.filter(pk=offer.pk).exists()
        if self.remove:
            if not linked:
                self.add_error(
                    "offer",
                    _("The offer %(offer)s isn't linked to this deal.")
                    % {"offer": offer.code},
                )
            # Still covered when the deal links the project directly
            elif (
                offers_without_deal(ignore=self.deal)
                .filter(pk=offer.pk)
                .exclude(project__linked_deals=self.deal)
                .exists()
            ):
                self.add_warning(
                    count_on_own_warning([offer]), code="offers-count-on-own"
                )
        elif linked:
            self.add_error(
                "offer",
                _("The offer %(offer)s is already linked to this deal.")
                % {"offer": offer.code},
            )
        elif late and offer.status in {
            Offer.DECLINED,
            Offer.DISCARDED,
            Offer.SERVICE_GROUP,
        }:
            self.add_error(
                "offer",
                _(
                    "The offer %(offer)s is %(status)s, declined and discarded"
                    " offers and service groups can't be linked to accepted"
                    " deals."
                )
                % {"offer": offer.code, "status": offer.get_status_display()},
            )
        elif offer.project.type == Project.INTERNAL:
            self.add_error(
                "offer", _("Offers of internal projects can't be linked to deals.")
            )
        elif not late and offer.status not in LINKABLE_OFFER_STATUSES:
            self.add_error(
                "offer",
                _(
                    "The offer %(offer)s is %(status)s, only offers which are"
                    " in preparation or offered can be linked."
                )
                % {"offer": offer.code, "status": offer.get_status_display()},
            )
        elif offer.project.customer_id != self.deal.customer_id:
            self.add_warning(
                _(
                    "The offer %(offer)s belongs to a project of %(customer)s,"
                    " not of the deal's customer %(deal_customer)s."
                )
                % {
                    "offer": offer.code,
                    "customer": offer.project.customer,
                    "deal_customer": self.deal.customer,
                },
                code="other-customer",
            )
        if (
            not self.remove
            and "offer" not in self.errors
            and (
                others := offer.linked_deals
                .filter(status=Deal.OPEN)
                .exclude(pk=self.deal.pk)
                .order_by("pk")
            )
        ):
            self.add_warning(
                _(
                    "The offer %(offer)s is linked to other open deals already:"
                    " %(deals)s. Closing one of them settles the offer."
                )
                % {
                    "offer": offer.code,
                    "deals": ", ".join(f"{deal.code} {deal.title}" for deal in others),
                },
                code="other-open-deal",
            )
        if (
            not self.remove
            and "offer" not in self.errors
            and offers_without_deal().filter(pk=offer.pk).exists()
        ):
            self.add_warning(
                _(
                    "The accepted deals report counts the offer %(offer)s on"
                    " its own. Linked, it counts with this deal instead and"
                    " leaves its month, also a past one."
                )
                % {"offer": offer.code},
                code="counted-on-own",
            )
        return data

    def save(self):
        offer = self.cleaned_data["offer"]
        if self.remove:
            self.deal.related_offers.remove(offer)
        else:
            self.deal.related_offers.add(offer)
        return offer


def counted_on_their_own(project):
    """Whether the accepted deals report counts the project's accepted offers
    or its invoiced maintenance without deal (``accepted_deals()``)"""
    pursued = [Deal.OPEN, Deal.ACCEPTED]
    if project.linked_deals.filter(status__in=pursued).exists():
        return False
    if project.offers.accepted().exclude(linked_deals__status__in=pursued).exists():
        return True
    return (
        project.type == Project.MAINTENANCE
        and not project.offers.filter(status=Offer.ACCEPTED).exists()
        and not project.offers.filter(linked_deals__status__in=pursued).exists()
        and project.invoices.invoiced().exists()
    )


@add_prefix("modal")
class RelatedProjectForm(Form):
    """Link a project to an open or accepted deal, or unlink it with
    ``remove=True``, e.g. for maintenance sold without offer: the accepted
    deals report counts the invoices of maintenance projects without deal on
    their own. Nothing else changes."""

    project = forms.ModelChoiceField(
        queryset=Project.objects.all(),
        widget=Autocomplete(model=Project),
        label="",
    )

    def __init__(self, *args, deal, remove=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.deal = deal
        self.remove = remove

    def clean(self):
        data = super().clean()
        if self.deal.status not in {Deal.OPEN, Deal.ACCEPTED}:
            raise ValidationError(
                _(
                    "Projects can only be linked to and unlinked from open or"
                    " accepted deals."
                )
            )
        if not (project := data.get("project")):
            return data
        linked = self.deal.related_projects.filter(pk=project.pk).exists()
        if self.remove:
            if not linked:
                self.add_error(
                    "project",
                    _("The project %(project)s isn't linked to this deal.")
                    % {"project": project.code},
                )
            elif self.deal.status == Deal.ACCEPTED:
                self.add_warning(
                    _(
                        "This deal has been accepted. Unlinked, the accepted"
                        " deals report counts the accepted offers or the"
                        " invoiced maintenance of %(project)s on their own"
                        " again, also in past months. Unlink it only to"
                        " correct a mistake."
                    )
                    % {"project": project.code},
                    code="deal-accepted",
                )
            # Still covered when the deal links the offers directly
            elif offers := (
                offers_without_deal(ignore=self.deal)
                .filter(project=project)
                .exclude(linked_deals=self.deal)
                .order_by("_code")
            ):
                self.add_warning(
                    count_on_own_warning(offers), code="offers-count-on-own"
                )
        elif linked:
            self.add_error(
                "project",
                _("The project %(project)s is already linked to this deal.")
                % {"project": project.code},
            )
        elif project.type == Project.INTERNAL:
            self.add_error("project", _("Internal projects can't be linked to deals."))
        elif project.customer_id != self.deal.customer_id:
            self.add_warning(
                _(
                    "The project %(project)s belongs to %(customer)s, not to the"
                    " deal's customer %(deal_customer)s."
                )
                % {
                    "project": project.code,
                    "customer": project.customer,
                    "deal_customer": self.deal.customer,
                },
                code="other-customer",
            )
        if (
            not self.remove
            and not linked
            and project.type != Project.INTERNAL
            and counted_on_their_own(project)
        ):
            self.add_warning(
                _(
                    "The accepted deals report counts the accepted offers or"
                    " the invoiced maintenance of %(project)s on their own."
                    " Linked, they count with this deal instead and leave"
                    " their months, also past ones."
                )
                % {"project": project.code},
                code="counted-on-own",
            )
        return data

    def save(self):
        project = self.cleaned_data["project"]
        if self.remove:
            self.deal.related_projects.remove(project)
        else:
            self.deal.related_projects.add(project)
        return project


def count_on_own_warning(offers):
    """Offers linked to open deals count nowhere, without the deal they
    count on their own"""
    return _(
        "The accepted deals report counts the accepted offers %(offers)s on"
        " their own afterwards, in the month they were accepted, also a past"
        " one."
    ) % {"offers": ", ".join(offer.code for offer in offers)}


class DealDeleteForm(ModelForm):
    class Meta:
        model = Deal
        fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.status == Deal.OPEN and (
            offers := offers_without_deal(ignore=self.instance)
            .filter(
                Q(linked_deals=self.instance) | Q(project__linked_deals=self.instance)
            )
            .distinct()
            .order_by("_code")
        ):
            self.add_warning(count_on_own_warning(offers), code="offers-count-on-own")
        if self.instance.status == Deal.ACCEPTED:
            self.add_warning(
                _(
                    "This deal has been accepted, the accepted deals report"
                    " counts it, also in past months. Its accepted offers count"
                    " as accepted offers without deal afterwards. Delete it"
                    " only if it's a duplicate."
                ),
                code="deal-accepted",
            )

    def delete(self):
        self.instance.delete()
