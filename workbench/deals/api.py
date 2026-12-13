import datetime as dt
import html
from decimal import Decimal
from typing import Literal

from django.db import transaction
from django.db.models.functions import Coalesce
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.translation import gettext as _
from ninja import Field, Query, Router, Schema
from ninja.errors import ValidationError
from ninja.pagination import paginate

from workbench.accounts.api_auth import user_auth
from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.api_codes import by_id_or_code
from workbench.api_keys import KEYS, DealProbability, DealStatus, OfferStatus, key
from workbench.contacts.api import (
    OrganizationOut,
    PersonSummary,
    organization_out,
    person_summary,
)
from workbench.contacts.models import Person
from workbench.deals.forms import (
    DealDeleteForm,
    DealForm,
    RelatedOfferForm,
    RelatedProjectForm,
    SetStatusForm,
)
from workbench.deals.models import (
    AttributeGroup,
    ClosingType,
    Contribution,
    Deal,
    ValueType,
)
from workbench.deals.reporting import accepted_deals, deal_history, declined_deals
from workbench.offers.models import Offer
from workbench.projects.api import ProjectSummary, project_summary
from workbench.projects.models import Project
from workbench.tools.api import (
    IGNORE_WARNINGS,
    Amount,
    DateRangeFilter,
    DryRun,
    InputSchema,
    OrganizationID,
    SearchQuery,
    Serialized,
    ShortName,
    UsersFilter,
    date_range,
    delete_with_form,
    filter_date_range,
    filter_users,
    form_data,
    user_by_short_name,
    validate_form,
)
from workbench.tools.formats import Z2
from workbench.tools.validation import monday


# Same as in the web interface
router = Router(auth=user_auth(feature=FEATURES.DEALS), tags=["deals"])

STATUSES = KEYS["deal_status"]
# Unknown isn't offered in the web interface
PROBABILITIES = {
    k: value for k, value in KEYS["deal_probability"].items() if k != "unknown"
}


class ValueOut(Schema):
    type: str
    value: Decimal


class RelatedOfferOut(Schema):
    id: int
    code: str
    title: str
    status: OfferStatus


class ContributionOut(Schema):
    user: str
    weight: int


class DealOut(Schema):
    id: int
    code: str
    url: str
    title: str
    description: str
    customer: OrganizationOut
    contact: PersonSummary | None
    owned_by: str
    status: DealStatus
    status_label: str
    probability: DealProbability
    probability_label: str
    decision_expected_on: dt.date | None
    value: Decimal
    values: list[ValueOut]
    closed_on: dt.date | None
    closing_type: str | None
    closing_notice: str
    contributors: list[str]
    contributions: list[ContributionOut]
    project: ProjectSummary | None = Field(
        description="The project the deal sells work on: from 2027 its accepted"
        " offers count where they exceed its accepted deals."
    )
    related_offers: list[RelatedOfferOut] = Field(
        description="Offers linked to old deals, read-only."
    )
    related_projects: list[ProjectSummary] = Field(
        description="Projects linked to old deals, read-only."
    )
    attributes: dict[str, str] = Field(
        description="Attribute by attribute group, like the input."
    )


def deal_out(deal, request):
    return {
        "id": deal.id,
        "code": deal.code,
        "url": request.build_absolute_uri(deal.get_absolute_url()),
        "title": deal.title,
        "description": deal.description,
        "customer": organization_out(deal.customer, request),
        "contact": person_summary(deal.contact, request) if deal.contact else None,
        "owned_by": deal.owned_by.get_short_name(),
        "status": key("deal_status", deal.status),
        "status_label": deal.get_status_display(),
        "probability": key("deal_probability", deal.probability),
        "probability_label": deal.get_probability_display(),
        "decision_expected_on": deal.decision_expected_on,
        "value": deal.value,
        "values": [
            {"type": value.type.title, "value": value.value}
            for value in deal.values.all()
        ],
        "closed_on": deal.closed_on,
        "closing_type": deal.closing_type.title if deal.closing_type else None,
        "closing_notice": deal.closing_notice,
        "contributors": [user.get_short_name() for user in deal.contributors.all()],
        "contributions": sorted(
            (
                {
                    "user": contribution.user.get_short_name(),
                    "weight": contribution.weight,
                }
                for contribution in deal.contributions.all()
            ),
            key=lambda row: row["user"],
        ),
        "project": project_summary(deal.project, request) if deal.project else None,
        "related_offers": [
            {
                "id": offer.id,
                "code": offer.code,
                "title": offer.title,
                "status": key("offer_status", offer.status),
            }
            for offer in deal.related_offers.all()
        ],
        "related_projects": [
            project_summary(project, request) for project in deal.related_projects.all()
        ],
        "attributes": {
            attribute.group.title: attribute.title
            for attribute in sorted(
                deal.attributes.all(), key=lambda a: (a.group.position, a.group.id)
            )
        },
    }


def with_related(deals):
    """Fetches what ``deal_out()`` needs"""
    return deals.select_related(
        "customer", "contact", "owned_by", "closing_type", "project__customer"
    ).prefetch_related(
        "values__type",
        "contributors",
        "contributions__user",
        "related_offers__project",
        "related_projects__customer",
        "attributes__group",
    )


class DealFilter(DateRangeFilter):
    q: SearchQuery = ""
    status: Literal["open", "accepted", "declined"] | None = Field(
        default=None, description="open (default), accepted or declined."
    )
    customer: OrganizationID = None
    owned_by: ShortName = None
    contributor: str | None = Field(
        None, description="Short name of someone contributing to the deal"
    )


@router.get("/deals/", response=list[DealOut])
@paginate
def deal_list(request, filters: Query[DealFilter]):
    """Deals, open deals with the earliest expected decision first; the
    period filters the decision date (when the deal was closed, or is
    expected to be decided if it is still open)"""
    deals = with_related(Deal.objects.all())
    if filters.status:
        deals = deals.filter(status=STATUSES[filters.status])
    if filters.customer:
        deals = deals.filter(customer=filters.customer)
    if filters.owned_by:
        deals = deals.filter(
            owned_by=user_by_short_name(filters.owned_by, param="owned_by")
        )
    if filters.contributor:
        deals = deals.filter(
            id__in=Contribution.objects.filter(
                user=user_by_short_name(filters.contributor, param="contributor")
            ).values("deal")
        )
    if filters.q:
        deals = deals.search(filters.q)
    deals = filter_date_range(
        deals.annotate(decision_on=Coalesce("closed_on", "decision_expected_on")),
        filters,
        "decision_on",
    )
    deals = deals.order_by("status", "decision_expected_on", "-pk")
    return Serialized(deals, lambda deal: deal_out(deal, request))


class DealStatsFilter(DateRangeFilter, UsersFilter):
    pass


def _this_week():
    return [monday(), monday() + dt.timedelta(days=6)]


def deal_summary(deal, request):
    return {
        "id": deal.id,
        "code": deal.code,
        "url": request.build_absolute_uri(deal.get_absolute_url()),
        "title": deal.title,
        "customer": organization_out(deal.customer, request),
        "owned_by": deal.owned_by.get_short_name(),
        "value": deal.value,
        "closed_on": deal.closed_on,
    }


class DealSummary(Schema):
    id: int
    code: str
    url: str
    title: str
    customer: OrganizationOut
    owned_by: str
    value: Amount
    closed_on: dt.date | None


class DeclinedDeal(DealSummary):
    closing_type: str
    closing_notice: str


class AcceptedByUser(Schema):
    user: str
    count: int
    sum: Amount


class AcceptedByValueType(Schema):
    type: str
    sum: Amount
    target: Amount | None


class AcceptedByMonth(Schema):
    month: str
    sum: Amount
    values: dict[str, Amount]
    offers_without_deal: Amount
    maintenance_without_deal: Amount


class AcceptedMaintenance(Schema):
    project: ProjectSummary
    owned_by: str = Field(description="The project's owner.")
    gross_margin: Amount = Field(
        description="The invoiced gross margin of the period (without third"
        " party costs)."
    )


class AcceptedOffer(Schema):
    id: int
    code: str
    url: str
    title: str
    project: ProjectSummary
    owned_by: str
    total_excl_tax: Amount
    gross_margin: Amount = Field(
        description="The total excl. tax (after the discount) without the"
        " third party costs of the non-optional services."
    )
    won: Amount = Field(
        description="What counts: the gross margin, from 2027 on only the part"
        " beyond the accepted deals of the project (and its offers accepted"
        " before)."
    )
    beyond_deals: bool = Field(
        description="The project has accepted deals, the offer counts the part"
        " beyond them."
    )
    closed_on: dt.date


class AcceptedDeals(Schema):
    count: int
    sum: Amount
    target: Amount
    by_user: list[AcceptedByUser]
    by_value_type: list[AcceptedByValueType]
    by_month: list[AcceptedByMonth]
    deals: list[DealSummary]
    offers_without_deal: list[AcceptedOffer] = Field(
        description="Accepted offers without deal (from 2027 on: beyond the"
        " accepted deals of their project, none while it has an open deal),"
        " not on internal projects; they count towards the totals with"
        " ``won``, attributed to their owners."
    )
    maintenance_without_deal: list[AcceptedMaintenance] = Field(
        description="Invoiced in the period on maintenance projects without"
        " accepted offer and without deal (neither linked directly nor through"
        " an offer); they count towards the totals, attributed to the project"
        " owners."
    )


class ClosingTypeTotal(Schema):
    count: int
    sum: Amount


class DeclinedDeals(Schema):
    count: int
    sum: Amount
    by_closing_type: dict[str, ClosingTypeTotal]
    deals: list[DeclinedDeal]


class DealStats(Schema):
    since: dt.date
    until: dt.date
    accepted: AcceptedDeals
    declined: DeclinedDeals


class DealChange(Schema):
    created_at: dt.datetime
    user: str
    deal: DealSummary | None
    changes: list[str]


class DealHistory(Schema):
    since: dt.date
    until: dt.date
    changes: list[DealChange]


@router.get("/deals/stats/", response=DealStats)
def deal_stats(request, filters: Query[DealStatsFilter]):
    """Deals accepted and declined in the period (this week by default), with
    accepted deals per user (split by contributions), month and value type,
    compared to the value types' weekly targets. Users filter the deals'
    owners. Ages are the days between creating and closing deals."""
    period = date_range(filters, default=_this_week())
    users = filter_users(filters)
    accepted = accepted_deals(period, users=users)
    declined = declined_deals(period).select_related("closing_type")
    if users is not None:
        declined = declined.filter(owned_by__in=users)

    by_closing_type = {}
    for deal in declined:
        row = by_closing_type.setdefault(
            str(deal.pretty_closing_type), {"count": 0, "sum": Z2}
        )
        row["count"] += 1
        row["sum"] += deal.value

    return {
        "since": period[0],
        "until": period[1],
        "accepted": {
            "count": accepted["count"],
            "sum": accepted["sum"],
            "target": accepted["target"],
            "by_user": [
                {
                    "user": row["user"].get_short_name(),
                    "count": row["count"],
                    "sum": row["sum"],
                }
                for row in accepted["by_user"]
            ],
            "by_value_type": [
                {
                    "type": row["type"].title,
                    "sum": row["sum"],
                    "target": row["target"],
                }
                for row in accepted["by_valuetype"]
            ],
            "by_month": [
                {
                    "month": f"{row['month']:%Y-%m}",
                    "sum": row["sum"],
                    "values": {
                        value["type"].title: value["value"] for value in row["values"]
                    },
                    "offers_without_deal": row["offers"],
                    "maintenance_without_deal": row["maintenance"],
                }
                for row in accepted["by_month_and_valuetype"]
            ],
            "deals": [deal_summary(deal, request) for deal in accepted["deals"]],
            "offers_without_deal": [
                {
                    "id": offer.id,
                    "code": offer.code,
                    "url": request.build_absolute_uri(offer.get_absolute_url()),
                    "title": offer.title,
                    "project": project_summary(offer.project, request),
                    "owned_by": offer.owned_by.get_short_name(),
                    "total_excl_tax": offer.total_excl_tax,
                    "gross_margin": offer.gross_margin,
                    "won": offer.won,
                    "beyond_deals": offer.beyond_deals,
                    "closed_on": offer.closed_on,
                }
                for offer in accepted["offers"]
            ],
            "maintenance_without_deal": [
                {
                    "project": project_summary(row["project"], request),
                    "owned_by": row["project"].owned_by.get_short_name(),
                    "gross_margin": row["sum"],
                }
                for row in accepted["maintenance"]
            ],
        },
        "declined": {
            "count": len(declined),
            "sum": sum((deal.value for deal in declined), Z2),
            "by_closing_type": by_closing_type,
            "deals": [
                deal_summary(deal, request)
                | {
                    "closing_type": str(deal.pretty_closing_type),
                    "closing_notice": deal.closing_notice,
                }
                for deal in declined
            ],
        },
    }


@router.get("/deals/history/", response=DealHistory)
def deal_history_api(request, filters: Query[DealStatsFilter]):
    """Changes of deals in the period (this week by default), oldest first;
    users filter who made the changes"""
    period = date_range(filters, default=_this_week())
    changes = deal_history(period, users=filter_users(filters))
    deals = Deal.objects.select_related("customer", "owned_by").in_bulk({
        int(change.version.row_data["id"]) for change in changes
    })
    return {
        "since": period[0],
        "until": period[1],
        "changes": [
            {
                "created_at": timezone.localtime(change.created_at),
                "user": str(change.pretty_user_name),
                "deal": deal_summary(deal, request)
                if (deal := deals.get(int(change.version.row_data["id"])))
                else None,
                "changes": [html.unescape(strip_tags(text)) for text in change.changes],
            }
            for change in changes
        ],
    }


class ClosingTypeOut(Schema):
    id: int
    title: str
    represents_a_win: bool = Field(
        description="For accepted deals, the others for declined deals."
    )


@router.get("/deals/closing-types/", response=list[ClosingTypeOut])
def closing_type_list(request):
    """The closing types of deals; closing a deal takes their titles. The
    one Workbench sets itself when closing old projects isn't listed."""
    return [
        {"id": ct.id, "title": ct.title, "represents_a_win": ct.represents_a_win}
        for ct in ClosingType.objects.selectable()
    ]


class ValueTypeOut(Schema):
    id: int
    title: str


@router.get("/deals/value-types/", response=list[ValueTypeOut])
def value_type_list(request):
    """The value types of deals; ``values`` of deals take their titles"""
    return [
        {"id": vt.id, "title": vt.title}
        for vt in ValueType.objects.filter(is_archived=False)
    ]


class AttributeOut(Schema):
    id: int
    title: str


class AttributeGroupOut(Schema):
    id: int
    title: str
    is_required: bool = Field(description="New deals need an attribute of the group.")
    attributes: list[AttributeOut]


@router.get("/deals/attributes/", response=list[AttributeGroupOut])
def attribute_group_list(request):
    """The attribute groups of deals and their attributes; ``attributes`` of
    deals take the titles of both"""
    return [
        {
            "id": group.id,
            "title": group.title,
            "is_required": group.is_required,
            "attributes": [
                {"id": attribute.id, "title": attribute.title}
                for attribute in group.attributes.all()
                if not attribute.is_archived
            ],
        }
        for group in AttributeGroup.objects.filter(is_archived=False).prefetch_related(
            "attributes"
        )
    ]


@router.get("/deals/{deal_id}/", response=DealOut)
def deal_detail(request, deal_id: str):
    """A deal by its ID or code (00042)"""
    return deal_out(
        by_id_or_code(with_related(Deal.objects.all()), deal_id),
        request,
    )


@router.delete("/deals/{deal_id}/", response=DealOut)
def deal_delete(
    request,
    deal_id: str,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Delete a deal like in the web interface, e.g. a duplicate; deals which
    have been lost are declined instead, so that the reports keep them

    Linked offers and projects stay, only their link goes away. Deleting
    accepted deals warns (``deal-accepted``), they count in the reports.
    Returns the deleted deal."""
    deal = by_id_or_code(with_related(Deal.objects.all()), deal_id)
    result = deal_out(deal, request)
    delete_with_form(
        deal,
        request,
        loc=["path", "deal_id"],
        delete_form_class=DealDeleteForm,
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
    )
    return result


class DealIn(InputSchema):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    customer: int | None = Field(
        default=None,
        description="ID of the customer organization, defaults to the contact's"
        " organization.",
    )
    contact: int | None = Field(
        default=None, description="ID of the contact at the customer."
    )
    project: int | str | None = Field(
        default=None,
        description="ID or code of the project the deal sells work on, e.g. 2026-0179.",
    )
    owned_by: str | None = Field(
        default=None,
        description="Short name of the owner, defaults to the authenticated user.",
    )
    probability: Literal["low", "normal", "high"]
    decision_expected_on: dt.date | None = None
    values: dict[str, Decimal] = Field(
        default={}, description="Values by the title of their value type."
    )
    attributes: dict[str, str] = Field(
        default={},
        description="Attributes by the title of their group; required groups"
        " must be given.",
    )


class DealCreated(DealOut):
    id: int | None
    code: str | None
    url: str | None


def _choices(objects):
    return ", ".join(repr(str(obj.title)) for obj in objects)


def _values_and_attributes(data, form_data, error, *, deal=None):
    """Put the values and attributes given by title into the form data of a
    ``DealForm``, return the form fields' locations in the request body

    Values of ``None`` are removed. Required attribute groups must be in the
    form data afterwards. Like the form, archived value types and attribute
    groups are only available if the deal has them."""
    fields = {}
    values = {v.type_id for v in deal.values.all()} if deal else set()
    current = {a.group_id: a.id for a in deal.attributes.all()} if deal else {}
    value_types = [
        vt for vt in ValueType.objects.all() if not vt.is_archived or vt.id in values
    ]
    by_title = {vt.title.casefold(): vt for vt in value_types}
    for title, value in data.values.items():
        if vt := by_title.get(title.casefold()):
            form_data[f"value_{vt.id}"] = "" if value is None else value
            fields[f"value_{vt.id}"] = ["values", vt.title]
        else:
            error(
                ["values", title],
                _("Unknown value type. Choices: %s") % _choices(value_types),
            )

    groups = [
        group
        for group in AttributeGroup.objects.all()
        if not group.is_archived or group.id in current
    ]
    by_title = {group.title.casefold(): group for group in groups}
    for title, attribute_title in data.attributes.items():
        if not (group := by_title.get(title.casefold())):
            error(
                ["attributes", title],
                _("Unknown attribute group. Choices: %s") % _choices(groups),
            )
            continue
        attributes = list(group.attributes.active(include=current.get(group.id)))
        attribute = next(
            (a for a in attributes if a.title.casefold() == attribute_title.casefold()),
            None,
        )
        if attribute:
            form_data[f"attribute_{group.id}"] = attribute.pk
        else:
            error(
                ["attributes", group.title],
                _("Unknown attribute. Choices: %s") % _choices(attributes),
            )
    for group in groups:
        fields[f"attribute_{group.id}"] = ["attributes", group.title]
        if group.is_required and not form_data.get(f"attribute_{group.id}"):
            error(
                ["attributes", group.title],
                _("This field is required. Choices: %s")
                % _choices(group.attributes.active(include=current.get(group.id))),
            )
    return fields


@router.post("/deals/", response=DealCreated)
def deal_create(
    request,
    data: DealIn,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Create a deal, validated like in the web interface

    Its owner (you by default) is its main driving force. Warnings of the
    web interface are errors here unless ignored by their code; nothing is
    saved if anything is invalid or with ``dry_run``."""
    errors = []

    def error(loc, msg):
        errors.append({"loc": ["body", "data", *loc], "msg": msg})

    owned_by = request.user
    if data.owned_by is not None:
        owned_by = (
            User.objects.by_short_name(data.owned_by).filter(is_active=True).first()
        )
        if not owned_by:
            error(["owned_by"], _("Unknown or inactive user %r.") % data.owned_by)

    customer = data.customer
    if customer is None and data.contact:
        contact = Person.objects.filter(pk=data.contact).first()
        customer = contact.organization_id if contact else None

    form_data = {
        "title": data.title,
        "description": data.description,
        "customer": customer or "",
        "contact": data.contact or "",
        "project": _project_pk(data.project, error),
        "owned_by": owned_by.pk if owned_by else "",
        "probability": PROBABILITIES[data.probability],
        "decision_expected_on": data.decision_expected_on or "",
        f"user_{(owned_by or request.user).pk}_contribution": 100,
    }
    fields = _values_and_attributes(data, form_data, error)

    if errors:
        raise ValidationError(errors)

    form = DealForm(form_data, request=request)
    validate_form(form, fields=fields, ignore_warnings=ignore_warnings)

    with transaction.atomic():
        deal = form.save()
        result = deal_out(deal, request)
        if dry_run:
            transaction.set_rollback(True)
            result |= {"id": None, "code": None, "url": None}
    return result


def _user_by_short_name(short_name, loc, error):
    user = User.objects.by_short_name(short_name).filter(is_active=True).first()
    if not user:
        error(loc, _("Unknown or inactive user %r.") % short_name)
    return user


def _save_deal(form, request, *, dry_run):
    with transaction.atomic():
        deal = form.save()
        result = deal_out(deal, request)
        if dry_run:
            transaction.set_rollback(True)
    return result


class DealPatch(InputSchema):
    """Fields which aren't given are left alone"""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    customer: int | None = Field(default=None, description="Organization ID.")
    contact: int | None = Field(
        default=None, description="ID of the contact at the customer, null removes it."
    )
    project: int | str | None = Field(
        default=None,
        description="ID or code of the project the deal sells work on, null"
        " removes it.",
    )
    owned_by: str | None = Field(default=None, description="Short name.")
    probability: Literal["low", "normal", "high"] | None = None
    decision_expected_on: dt.date | None = Field(
        default=None, description="null removes the date."
    )
    values: dict[str, Decimal | None] = Field(
        default={},
        description="Values by the title of their value type, null removes a"
        " value. Value types which aren't given are left alone.",
    )
    attributes: dict[str, str] = Field(
        default={},
        description="Attributes by the title of their group, groups which"
        " aren't given are left alone.",
    )
    contributions: dict[str, Literal[0, 50, 100]] = Field(
        default={},
        description="Weights by short name: 100 main driving force, 50"
        " contributing force, 0 removes the contribution. Users who aren't"
        " given are left alone; the owner has to contribute.",
    )


@router.patch("/deals/{deal_id}/", response=DealOut)
def deal_update(
    request,
    deal_id: int,
    data: DealPatch,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Change a deal, validated like in the web interface

    Warnings of the web interface are errors here unless ignored by their
    code; nothing is saved if anything is invalid or with ``dry_run``. Use the status endpoint
    to close or reopen deals."""
    deal = get_object_or_404(Deal, pk=deal_id)
    errors = []

    def error(loc, msg):
        errors.append({"loc": ["body", "data", *loc], "msg": msg})

    initial_form = DealForm(instance=deal, request=request)
    values = form_data(initial_form)
    patch = data.model_dump(
        exclude_unset=True, exclude={"values", "attributes", "contributions"}
    )
    for field in ["title", "description", "customer", "contact"]:
        if field in patch:
            # validate_form() refuses null where it isn't valid
            values[field] = patch[field]
    if "project" in patch:
        values["project"] = _project_pk(patch["project"], error)
    if "decision_expected_on" in patch:
        values["decision_expected_on"] = patch["decision_expected_on"] or ""
    # null empties fields, the form decides
    if "probability" in patch:
        values["probability"] = (
            PROBABILITIES[patch["probability"]] if patch["probability"] else ""
        )
    if "owned_by" in patch:
        if not patch["owned_by"]:
            values["owned_by"] = ""
        elif user := _user_by_short_name(patch["owned_by"], ["owned_by"], error):
            values["owned_by"] = user.pk
    # The owner contributes to the deal, also when the deal is older than
    # this rule. A new owner takes over the old owner's contribution in the
    # form (unless contributions are given).
    if values["owned_by"] == deal.owned_by_id:
        field = f"user_{values['owned_by']}_contribution"
        values[field] = values.get(field) or 100
    for short_name, weight in data.contributions.items():
        user = User.objects.by_short_name(short_name).first()
        # Active users and those contributing already, like in the form
        if not user or (field := f"user_{user.pk}_contribution") not in (
            initial_form.fields
        ):
            error(["contributions", short_name], _("Unknown user %r.") % short_name)
            continue
        values[field] = weight
    fields = _values_and_attributes(data, values, error, deal=deal)
    if errors:
        raise ValidationError(errors)

    form = DealForm(values, instance=deal, request=request)
    validate_form(form, fields=fields, ignore_warnings=ignore_warnings)
    return _save_deal(form, request, dry_run=dry_run)


class DealStatusIn(InputSchema):
    status: Literal["open", "accepted", "declined"]
    closing_type: str | None = Field(
        default=None,
        description="Title of the award of contract or the reason for losing"
        " (see /api/deals/closing-types/), required when closing deals.",
    )
    closing_notice: str = ""
    closed_on: dt.date | None = Field(
        default=None,
        description="Defaults to today, or the date the deal has been closed"
        " on when the status stays the same.",
    )
    offers: list[int | str] | None = Field(
        default=None,
        description="IDs or codes of related offers to accept or decline with"
        " the deal,"
        " defaults to those in preparation or offered (like the web"
        " interface; settled offers only when given, e.g. after reopening the"
        " deal), offers without dates get the closing date; declining"
        " service groups discards them. Pass [] to leave the offers alone.",
    )
    delete_planned_work: bool | None = Field(
        default=None,
        description="Required when declining offers with planned work: delete"
        " it or keep it.",
    )


@router.post("/deals/{deal_id}/status/", response=DealOut)
def deal_status(
    request,
    deal_id: int,
    data: DealStatusIn,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Close (accept or decline) or reopen a deal like in the web interface,
    which also accepts or declines the related offers

    Warnings of the web interface (e.g. ``closed-in-future``) are errors
    unless they are ignored."""
    deal = get_object_or_404(Deal, pk=deal_id)
    deal.status = STATUSES[data.status]
    form = SetStatusForm(instance=deal, request=request, status=deal.status)
    values = form_data(form)
    errors = []

    if "closing_type" in form.fields:
        closing_types = list(form.fields["closing_type"].queryset)
        closing_type = next(
            (
                ct
                for ct in closing_types
                if data.closing_type
                and ct.title.casefold() == data.closing_type.casefold()
            ),
            None,
        )
        if closing_type:
            values["closing_type"] = closing_type.pk
        else:
            errors.append({
                "loc": ["body", "data", "closing_type"],
                "msg": _("Unknown or missing closing type. Choices: %s")
                % _choices(closing_types),
            })
        values["closing_notice"] = data.closing_notice
        if data.closed_on:
            values["closed_on"] = data.closed_on
    if "related_offers" in form.fields and data.offers is not None:
        values["related_offers"] = []
        for index, value in enumerate(data.offers):
            if offer := _offer(str(value).strip().casefold()):
                values["related_offers"].append(offer.pk)
            else:
                errors.append({
                    "loc": ["body", "data", "offers", index],
                    "msg": _("Unknown offer %r, expected an ID or a code like %s.")
                    % (value, "2026-0179-o02"),
                })
    elif data.offers:
        errors.append({
            "loc": ["body", "data", "offers"],
            "msg": _("Offers are only settled when closing a deal.")
            if deal.status == Deal.OPEN
            else _("This deal has no related offers to settle."),
        })
    if "delete_planned_work" in form.fields and data.delete_planned_work is not None:
        values["delete_planned_work"] = int(data.delete_planned_work)
    if errors:
        raise ValidationError(errors)

    form = SetStatusForm(values, instance=deal, request=request, status=deal.status)
    validate_form(
        form, fields={"related_offers": ["offers"]}, ignore_warnings=ignore_warnings
    )
    return _save_deal(form, request, dry_run=dry_run)


class RelatedOffers(InputSchema):
    offers: list[int | str] = Field(
        min_length=1,
        description="IDs or codes of offers, e.g. 2026-0179-o02.",
    )


def _offer(value):
    """The offer with this ID or code, or ``None``"""
    try:
        return by_id_or_code(Offer.objects.select_related("project"), value)
    except Http404:
        return None


def _project(value):
    """The project with this ID or code, or ``None``"""
    try:
        return by_id_or_code(Project.objects.all(), str(value).strip().casefold())
    except Http404:
        return None


def _project_pk(value, error):
    """The form value of the project given by ID or code, ``""`` for none"""
    if value is None:
        return ""
    if project := _project(value):
        return project.pk
    error(
        ["project"],
        _("Unknown project %r, expected an ID or a code like 2026-0179.") % value,
    )
    return ""


def _change_related_offers(request, deal_id, data, *, remove, ignore_warnings, dry_run):
    return _change_related(
        request,
        deal_id,
        data.offers,
        field="offer",
        lookup=_offer,
        form_class=RelatedOfferForm,
        unknown=_("Unknown offer %r, expected an ID or a code like %s."),
        example="2026-0179-o02",
        remove=remove,
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
    )


def _change_related(
    request,
    deal_id,
    values,
    *,
    field,
    lookup,
    form_class,
    unknown,
    example,
    remove,
    ignore_warnings,
    dry_run,
):
    """Link offers or projects to the deal or unlink them, all or nothing"""
    deal = get_object_or_404(Deal, pk=deal_id)
    errors = []
    forms = []
    seen = set()
    for index, value in enumerate(values):
        loc = ["body", "data", f"{field}s", index]
        obj = lookup(str(value).strip().casefold())
        if not obj:
            errors.append({"loc": loc, "msg": unknown % (value, example)})
            continue
        if obj.pk in seen:
            continue
        seen.add(obj.pk)
        form = form_class(
            {f"modal-{field}": obj.pk}, deal=deal, remove=remove, request=request
        )
        if form.is_valid(ignore_warnings=True) and not (
            set(form.warnings) - set(ignore_warnings)
        ):
            forms.append(form)
            continue
        for name, messages in form.errors.items():
            for message in messages:
                error = {
                    "loc": loc if name == field else ["body", "data"],
                    "msg": message,
                }
                if error not in errors:
                    errors.append(error)
        errors.extend(
            {"loc": loc, "msg": str(warning), "code": code}
            for code, warning in form.warnings.items()
            if code not in ignore_warnings
        )
    if errors:
        raise ValidationError(errors)

    with transaction.atomic():
        for form in forms:
            form.save()
        result = deal_out(with_related(Deal.objects.all()).get(pk=deal.pk), request)
        if dry_run:
            transaction.set_rollback(True)
    return result


@router.post("/deals/{deal_id}/offers/", response=DealOut)
def deal_offers_add(
    request,
    deal_id: int,
    data: RelatedOffers,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Link offers to an open or accepted deal like in the web interface

    Only offers which are in preparation, service groups or offered can be
    linked to open deals. Accepted deals take all offers which haven't been
    declined, e.g. the detailed offer of the contract the deal sums up;
    nothing changes but the accepted deals report doesn't count them
    twice. Offers of other customers' projects are a warning in the web
    interface (``other-customer``, e.g. of the end client when the deal is
    with an agency). Linking accepted offers the accepted deals report
    counts on their own warns (``counted-on-own``), they leave their month.
    Nothing is saved if anything is invalid or with ``dry_run``."""
    return _change_related_offers(
        request,
        deal_id,
        data,
        remove=False,
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
    )


@router.post("/deals/{deal_id}/offers/remove/", response=DealOut)
def deal_offers_remove(
    request,
    deal_id: int,
    data: RelatedOffers,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Unlink offers from an open deal like in the web interface

    Offers which aren't linked are rejected. Unlinking accepted offers warns
    that the accepted deals report counts them on their own again
    (``offers-count-on-own``). Nothing is saved if anything is invalid or
    with ``dry_run``."""
    return _change_related_offers(
        request,
        deal_id,
        data,
        remove=True,
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
    )


class RelatedProjects(InputSchema):
    projects: list[int | str] = Field(
        min_length=1, description="IDs or codes of projects, e.g. 2026-0179."
    )


def _change_related_projects(
    request, deal_id, data, *, remove, ignore_warnings, dry_run
):
    return _change_related(
        request,
        deal_id,
        data.projects,
        field="project",
        lookup=_project,
        form_class=RelatedProjectForm,
        unknown=_("Unknown project %r, expected an ID or a code like %s."),
        example="2026-0179",
        remove=remove,
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
    )


@router.post("/deals/{deal_id}/projects/", response=DealOut)
def deal_projects_add(
    request,
    deal_id: int,
    data: RelatedProjects,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Link projects to an open or accepted deal like in the web interface

    For work sold without offer, e.g. maintenance: the accepted deals report
    counts the invoices of maintenance projects without deal on their own,
    linked projects are covered by their deal. Nothing else changes. Internal
    projects are rejected, projects of other customers are a warning
    (``other-customer``). Nothing is saved if anything is invalid or with
    ``dry_run``."""
    return _change_related_projects(
        request,
        deal_id,
        data,
        remove=False,
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
    )


@router.post("/deals/{deal_id}/projects/remove/", response=DealOut)
def deal_projects_remove(
    request,
    deal_id: int,
    data: RelatedProjects,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Unlink projects from an open or accepted deal

    Projects which aren't linked are rejected. Unlinking from accepted deals
    warns (``deal-accepted``): the project's accepted offers or invoiced
    maintenance count on their own again, also in past months. Nothing is
    saved if anything is invalid or with ``dry_run``."""
    return _change_related_projects(
        request,
        deal_id,
        data,
        remove=True,
        ignore_warnings=ignore_warnings,
        dry_run=dry_run,
    )
