import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.db.models import Prefetch
from django.utils import timezone

from workbench.audit.models import LoggedAction
from workbench.deals.models import (
    Contribution,
    Deal,
    Value,
    ValueType,
    offers_beyond,
)
from workbench.invoices.models import Invoice
from workbench.logbook.models import LoggedCost
from workbench.offers.models import Offer
from workbench.projects.models import Project
from workbench.tools.formats import Z2
from workbench.tools.history import EVERYTHING, changes


def offers_beyond_deals(date_range):
    """Accepted offers count where they exceed the accepted deals of their
    project (``Deal.project``, all of them, ``specs/deals-projects.md``):
    each offer with ``won``, the part of its gross margin beyond the deals
    and the offers accepted before it, and ``beyond_deals`` if the project
    has accepted deals. Projects with open deals wait for them, offers of
    projects without deal count in full"""
    # Only projects with offers accepted in the period, their earlier offers
    # decide how much is beyond the deals
    projects = Offer.objects.accepted().filter(closed_on__range=date_range)
    covered = defaultdict(lambda: Z2)
    # Accepted deals of zero cover nothing but still make offers beyond deals
    with_deals = set()
    for project, value in Deal.objects.filter(
        status=Deal.ACCEPTED, project__in=projects.values("project")
    ).values_list("project", "value"):
        covered[project] += value
        with_deals.add(project)
    offers = (
        Offer.objects
        .accepted()
        .filter(project__in=projects.values("project"), closed_on__lte=date_range[1])
        .exclude(project__type=Project.INTERNAL)
        .exclude(project__deals__status=Deal.OPEN)
        .select_related("owned_by", "project__customer")
        .prefetch_related("services")
        .order_by("closed_on", "pk")
    )
    by_project = defaultdict(list)
    for offer in offers:
        by_project[offer.project_id].append(offer)
    for project, project_offers in by_project.items():
        offers_beyond(project_offers, covered[project])
    won = []
    for offer in offers:
        offer.beyond_deals = offer.project_id in with_deals
        # Offers covered by the deals count nothing, all others are listed
        if (offer.won or not offer.beyond_deals) and date_range[0] <= offer.closed_on:
            won.append(offer)
    return won


def accepted_deals(date_range, *, users=None):
    queryset = (
        Deal.objects
        .filter(status=Deal.ACCEPTED, closed_on__range=date_range)
        .select_related("customer", "contact__organization", "owned_by")
        .prefetch_related(
            Prefetch(
                "contributions", queryset=Contribution.objects.select_related("user")
            ),
            Prefetch("values", queryset=Value.objects.select_related("type")),
        )
        .order_by("closed_on")
    )

    offers = offers_beyond_deals(date_range)

    if users is not None:
        # The users' contributions, also to deals of others (like the web
        # interface filters deals); offers and maintenance by their owner
        queryset = queryset.filter(
            pk__in=Contribution.objects.filter(user__in=users).values("deal")
        )
        offers = [offer for offer in offers if offer.owned_by in users]

    maintenance_by_user, maintenance_by_month, maintenance_by_project = (
        maintenance_without_deal(date_range, users=users)
    )

    by_user = defaultdict(dict)
    offers_by_user = defaultdict(dict)
    offers_by_month = defaultdict(lambda: Z2)
    by_month_and_valuetype = defaultdict(lambda: defaultdict(lambda: Z2))

    valuetypes = set()

    deals_sum = Z2
    for deal in queryset:
        contributions = deal.contributions.all()
        weight = sum((c.weight for c in contributions), 0)
        # The share of the users when filtered, else the whole deal (also
        # without contributors)
        share = 1
        if users is not None:
            contributions = [c for c in contributions if c.user in users]
            share = (
                Decimal(sum((c.weight for c in contributions), 0)) / weight
                if weight
                else 0
            )
        for c in contributions:
            by_user[c.user][deal] = deal.value * c.weight / weight if weight else Z2

        month = deal.closed_on.replace(day=1)
        for value in deal.values.all():
            by_month_and_valuetype[month][value.type] += value.value * share
            valuetypes.add(value.type)
        deals_sum += deal.value * share

    # Third party costs aren't won business, deals don't contain them either
    for offer in offers:
        won = offer.won
        offers_by_user[offer.owned_by][offer] = won
        offers_by_month[offer.closed_on.replace(day=1)] += won

    def user_row(user):
        user_deals = by_user.get(user, {})
        user_offers = offers_by_user.get(user, {})
        user_maintenance = dict(maintenance_by_user.get(user, {}))
        return {
            "user": user,
            "user_id": str(user.id),
            "deals": user_deals,
            "offers": user_offers,
            "maintenance": user_maintenance,
            "count": len(user_deals) + len(user_offers) + len(user_maintenance),
            "sum": sum(user_deals.values(), Z2)
            + sum(user_offers.values(), Z2)
            + sum(user_maintenance.values(), Z2),
        }

    deals = [
        user_row(user)
        for user in by_user.keys() | offers_by_user.keys() | maintenance_by_user.keys()
    ]

    valuetypes |= set(ValueType.objects.filter(weekly_target__isnull=False))
    valuetypes = sorted(valuetypes)
    months = [
        {
            "month": month,
            "sum": sum(by_month_and_valuetype[month].values(), Z2)
            + offers_by_month[month]
            + maintenance_by_month[month],
            "values": [
                {"type": type, "value": by_month_and_valuetype[month].get(type, Z2)}
                for type in valuetypes
            ],
            "offers": offers_by_month[month],
            "maintenance": maintenance_by_month[month],
        }
        for month in by_month_and_valuetype.keys()
        | offers_by_month.keys()
        | maintenance_by_month.keys()
    ]
    date_range_length = (date_range[1] - date_range[0]).days + 1

    return {
        "deals": queryset,
        "by_user": sorted(deals, key=lambda row: row["sum"], reverse=True),
        "by_month_and_valuetype": sorted(months, key=lambda row: row["month"]),
        "by_valuetype": [
            {
                "type": type,
                "sum": sum(
                    by_valuetype[type]
                    for by_valuetype in by_month_and_valuetype.values()
                ),
                "target": type.weekly_target * date_range_length / 7
                if type.weekly_target is not None
                else None,
            }
            for type in valuetypes
        ],
        "valuetypes": valuetypes,
        "offers": offers,
        "offers_sum": sum(offers_by_month.values(), Z2),
        "maintenance": sorted(
            maintenance_by_project.values(), key=lambda row: row["project"].code
        ),
        "maintenance_sum": sum(maintenance_by_month.values(), Z2),
        # Deals may have several or no contributors
        "sum": deals_sum
        + sum(offers_by_month.values(), Z2)
        + sum(maintenance_by_month.values(), Z2),
        "count": len(queryset) + len(offers) + len(maintenance_by_project),
        "target": sum(type.weekly_target or 0 for type in valuetypes)
        * date_range_length
        / 7,
        "weeks": date_range_length / 7,
    }


def maintenance_without_deal(date_range, *, users=None):
    """Maintenance sold without deal and without offer, e.g. ongoing work for
    existing customers: what was invoiced in the period, credited to the
    project owner. A deal of the project says the deal covers it. Returns the gross margin by user and project, by
    month and the rows by project"""
    maintenance_projects = (
        Project.objects
        .filter(type=Project.MAINTENANCE)
        .exclude(offers__status=Offer.ACCEPTED)
        # Declined deals don't cover anything, like with offers
        .exclude(deals__status__in=[Deal.OPEN, Deal.ACCEPTED])
    )

    if users is not None:
        maintenance_projects = maintenance_projects.filter(owned_by__in=users)

    maintenance = (
        Invoice.objects
        .invoiced()
        .filter(invoiced_on__range=date_range, project__in=maintenance_projects)
        .select_related("project__owned_by", "project__customer")
        .order_by("invoiced_on", "pk")
    )
    # Logged third party costs reduce the gross margin also in periods
    # without invoice, else the months wouldn't add up to longer periods
    maintenance_with_costs = maintenance_projects.filter(
        pk__in=LoggedCost.objects.filter(
            rendered_on__range=date_range, third_party_costs__isnull=False
        ).values("service__project")
    ).select_related("owned_by", "customer")

    maintenance_by_user = defaultdict(lambda: defaultdict(lambda: Z2))
    maintenance_by_month = defaultdict(lambda: Z2)
    maintenance_by_project = {}

    for invoice in maintenance:
        project = invoice.project
        maintenance_by_user[project.owned_by][project] += Z2
        row = maintenance_by_project.setdefault(
            project, {"project": project, "sum": Z2, "invoices": []}
        )
        row["invoices"].append(invoice)
    for project in maintenance_with_costs:
        maintenance_by_project.setdefault(
            project, {"project": project, "sum": Z2, "invoices": []}
        )

    # Final invoices repeat the third party costs of their down payments,
    # deduct them once like the projects' invoiced gross margin
    projects = {project.pk: project for project in maintenance_by_project}
    for pk, month, won in maintenance_gross_margin(projects, date_range):
        project = projects[pk]
        maintenance_by_user[project.owned_by][project] += won
        maintenance_by_month[month] += won
        maintenance_by_project[project]["sum"] += won
    # Logged costs already covered by invoiced third party costs change nothing
    for project, row in list(maintenance_by_project.items()):
        if not row["invoices"] and not row["sum"]:
            del maintenance_by_project[project]

    return maintenance_by_user, maintenance_by_month, maintenance_by_project


def maintenance_gross_margin(projects, date_range):
    """The growth of the projects' (by ID) invoiced gross margin, the same as
    in ``gross_margin_components()``, in the months of the date range as
    ``(project_id, month, growth)``. Computed in one go: a query per month
    takes too long for many years."""
    before = dt.date.min

    def month(day):
        return before if day < date_range[0] else day.replace(day=1)

    # Invoiced, third party costs of down payments and of other invoices,
    # logged third party costs
    sums = defaultdict(lambda: defaultdict(lambda: [Z2, Z2, Z2, Z2]))
    for project, day, type, total, third_party_costs in (
        Invoice.objects
        .invoiced()
        .filter(project__in=projects, invoiced_on__lte=date_range[1])
        .order_by()
        .values_list(
            "project", "invoiced_on", "type", "total_excl_tax", "third_party_costs"
        )
    ):
        row = sums[project][month(day)]
        row[0] += total
        row[1 if type == Invoice.DOWN_PAYMENT else 2] += third_party_costs
    for project, day, third_party_costs in (
        LoggedCost.objects
        .filter(
            service__project__in=projects,
            rendered_on__lte=date_range[1],
            third_party_costs__isnull=False,
        )
        .order_by()
        .values_list("service__project", "rendered_on", "third_party_costs")
    ):
        sums[project][month(day)][3] += third_party_costs

    for project, months in sums.items():
        totals = [Z2, Z2, Z2, Z2]
        margin = Z2
        for current, row in sorted(months.items()):
            totals = [a + b for a, b in zip(totals, row, strict=True)]
            previous, margin = margin, max(totals[0] - max(totals[1:]), Z2)
            if current != before and margin != previous:
                yield project, current, margin - previous


def declined_deals(date_range, *, users=None):
    return (
        Deal.objects
        .filter(status=Deal.DECLINED, closed_on__range=date_range)
        .select_related("customer", "contact__organization", "owned_by")
        .prefetch_related(
            Prefetch("values", queryset=Value.objects.select_related("type"))
        )
        .order_by("-closed_on")
    )


def deal_history(date_range, *, users=None):
    actions = LoggedAction.objects.for_model(Deal).filter(
        created_at__range=[
            timezone.make_aware(dt.datetime.combine(day, time))
            for day, time in zip(date_range, [dt.time.min, dt.time.max])
        ]
    )
    fields = {
        "id",
        "title",
        "value",
        "probability",
        "decision_expected_on",
        "status",
        "closing_type",
        "closing_notice",
        # They change what the accepted deals report counts and for whom
        "project",
        "owned_by",
        "customer",
    }
    user_ids = EVERYTHING if users is None else {user.id for user in users} | {None}
    return [
        change
        for change in changes(Deal, fields, actions)
        if change.version.user_id in user_ids
    ]
