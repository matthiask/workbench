import datetime as dt

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import BadRequest
from django.db.models import Q
from django.utils.html import format_html, format_html_join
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
    offers_beyond,
)
from workbench.projects.models import Project
from workbench.tools.formats import Z2, local_date_format
from workbench.tools.forms import (
    Autocomplete,
    Form,
    ModelForm,
    Textarea,
)
from workbench.tools.validation import in_days
from workbench.tools.xlsx import WorkbenchXLSXDocument


def project_closed_warning(form, project):
    """Open deals of closed projects: closing declined them"""
    form.add_warning(
        _(
            "The project %(project)s is closed, closing projects"
            " declines their open deals."
        )
        % {"project": project.code},
        code="project-closed",
    )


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


def counted_on_own(project, *, exclude=None, without_open=False):
    """Whether the accepted deals report counts the project's accepted offers
    beyond its deals or its invoiced maintenance without deal on their own
    (``deals/reporting.py``), not counting the deal ``exclude`` nor, with
    ``without_open``, the open deals (e.g. closing declines them)"""
    from workbench.invoices.models import Invoice

    deals = project.deals.all()
    if exclude is not None:
        deals = deals.exclude(pk=exclude.pk)
    if without_open:
        deals = deals.exclude(status=Deal.OPEN)
    if deals.filter(status=Deal.OPEN).exists():
        return False  # The offers wait for the open deal
    offers = list(
        project.offers
        .accepted()
        .prefetch_related("services")
        .order_by("closed_on", "pk")
    )
    if offers:
        offers_beyond(
            offers,
            sum(deals.filter(status=Deal.ACCEPTED).values_list("value", flat=True), Z2),
        )
        return any(offer.won for offer in offers)
    return (
        project.type == Project.MAINTENANCE
        and not deals.filter(status=Deal.ACCEPTED).exists()
        and Invoice.objects.invoiced().filter(project=project).exists()
    )


def waiting_counted_on_own_warning(form, project, *, accepted=False, **kwargs):
    """Moving or declining open deals: the project's accepted offers or
    invoiced maintenance waiting for them count on their own; moving
    ``accepted`` deals: those beyond the remaining deals"""
    if counted_on_own(project, **kwargs):
        form.add_warning(
            (
                _(
                    "The accepted deals report counts the accepted offers or"
                    " the invoiced maintenance of %(project)s on their own"
                    " without this accepted deal: they enter their months,"
                    " also past ones."
                )
                if accepted
                else _(
                    "The accepted deals report counts the accepted offers or"
                    " the invoiced maintenance of %(project)s on their own"
                    " without this open deal: they enter their months, also"
                    " past ones."
                )
            )
            % {"project": project.code},
            code="counted-on-own",
        )


def counted_on_own_warning(form, project, *, reopened=False):
    """Linking, reopening or accepting a deal: the project's accepted offers
    or invoiced maintenance counting on their own count with it instead"""
    if counted_on_own(project, exclude=form.instance):
        form.add_warning(
            (
                _(
                    "The accepted deals report counts the accepted offers or"
                    " the invoiced maintenance of %(project)s on their own."
                    " With this deal reopened or accepted, they count with it"
                    " instead and leave their months, also past ones."
                )
                if reopened
                else _(
                    "The accepted deals report counts the accepted offers or"
                    " the invoiced maintenance of %(project)s on their own."
                    " Linked, they count with this deal instead and leave"
                    " their months, also past ones."
                )
            )
            % {"project": project.code},
            code="counted-on-own",
        )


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
        if "project" not in self.changed_data:
            # A new customer of a deal keeping its project
            if (
                "customer" in self.changed_data
                and (project := data.get("project"))
                and (customer := data.get("customer"))
                and project.customer_id != customer.pk
            ):
                self._other_customer_warning(project, customer)
            return
        # The previous project's offers waited for this open deal or were
        # covered by this accepted deal
        if (
            self.instance.status in {Deal.OPEN, Deal.ACCEPTED}
            and self.instance.project_id
        ):
            waiting_counted_on_own_warning(
                self,
                Project.objects.get(pk=self.instance.project_id),
                accepted=self.instance.status == Deal.ACCEPTED,
                exclude=self.instance,
            )
        if not (project := data.get("project")):
            return
        if project.type == Project.INTERNAL:
            self.add_error("project", _("Internal projects can't be linked to deals."))
        elif (customer := data.get("customer")) and project.customer_id != customer.pk:
            self._other_customer_warning(project, customer)
        if project.closed_on and self.instance.status == Deal.OPEN:
            project_closed_warning(self, project)
        if self.instance.status != Deal.DECLINED:
            counted_on_own_warning(self, project)

    def _other_customer_warning(self, project, customer):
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

    def clean(self):
        data = super().clean()
        if (
            data["status"] == Deal.OPEN
            and self.status_before != Deal.OPEN
            and (project := self.instance.project)
            and project.closed_on
        ):
            project_closed_warning(self, project)
        if (
            data["status"] in {Deal.OPEN, Deal.ACCEPTED}
            and self.status_before == Deal.DECLINED
            and (project := self.instance.project)
        ):
            counted_on_own_warning(self, project, reopened=True)
        if (
            data["status"] == Deal.DECLINED
            and self.status_before == Deal.OPEN
            and (project := self.instance.project)
        ):
            waiting_counted_on_own_warning(self, project, exclude=self.instance)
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
            if project := self.instance.project:
                waiting_counted_on_own_warning(
                    self, project, accepted=True, exclude=self.instance
                )
        if data["status"] != Deal.OPEN and not data.get("closing_type"):
            self.add_error(
                "closing_type", _("This field is required when closing a deal.")
            )
        if (closed_on := data.get("closed_on")) and closed_on > in_days(90):
            self.add_warning(
                _(
                    "Attention! The closed on date is more than three months in the future!"
                ),
                code="closed-in-future",
            )
        return data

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
        """Closing a deal doesn't change any offer (``specs/deals-projects.md``)"""
        instance = super().save(commit=False)
        assert instance.status in {Deal.OPEN, Deal.ACCEPTED, Deal.DECLINED}
        instance.save()
        return instance


class DealDeleteForm(ModelForm):
    class Meta:
        model = Deal
        fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.status == Deal.ACCEPTED:
            self.add_warning(
                _(
                    "This deal has been accepted, the accepted deals report"
                    " counts it, also in past months. Afterwards, the accepted"
                    " offers of its project count where they exceed the"
                    " remaining accepted deals. Delete it only if it's a"
                    " duplicate."
                ),
                code="deal-accepted",
            )
        elif self.instance.status == Deal.OPEN and (project := self.instance.project):
            waiting_counted_on_own_warning(self, project, exclude=self.instance)

    def delete(self):
        self.instance.delete()
