import datetime as dt
from collections import defaultdict

from django.db.models import Prefetch
from django.utils import timezone

from workbench.audit.models import LoggedAction
from workbench.deals.models import (
    SWITCH_TO_PROJECTS,
    Contribution,
    Deal,
    Value,
    ValueType,
)
from workbench.invoices.models import Invoice
from workbench.logbook.models import LoggedCost
from workbench.offers.models import Offer
from workbench.projects.models import Project
from workbench.tools.formats import Z2
from workbench.tools.history import EVERYTHING, changes


def offers_without_deal(*, ignore=None):
    """Accepted offers without deal, e.g. follow-up orders, count as won too,
    so do those whose deals have all been declined (else they'd count
    nowhere); deals linking the offer's project directly cover it, so do
    deals of the project (``Deal.project``) created before the switch without
    old links, so that later deals and the project chosen for deals with old
    links leave past months alone

    The rule of the months before ``SWITCH_TO_PROJECTS`` with the old links,
    ``offers_beyond_deals()`` replaces it from then on. ``ignore`` leaves out
    a deal, e.g. one being deleted: the offers which would count on their
    own without it"""
    deals = Deal.objects.filter(status__in=[Deal.OPEN, Deal.ACCEPTED])
    if ignore:
        deals = deals.exclude(pk=ignore.pk)
    return (
        Offer.objects
        .accepted()
        .exclude(linked_deals__in=deals)
        .exclude(project__linked_deals__in=deals)
        .exclude(
            project__deals__in=deals.filter(
                created_at__date__lt=SWITCH_TO_PROJECTS,
                related_offers__isnull=True,
                related_projects__isnull=True,
            )
        )
        .exclude(project__type=Project.INTERNAL)
    )


def offers_beyond_deals(date_range):
    """Accepted offers from ``SWITCH_TO_PROJECTS`` on count where they exceed
    the accepted deals of their project (``Deal.project``, all of them):
    each offer with ``won``, the part of its gross margin beyond the deals
    and the offers accepted before it, and ``beyond_deals`` if the project
    has accepted deals. Projects with open deals wait for them; offers
    covered by the old links (accepted deals linking them or their project)
    stay covered."""
    covered = defaultdict(lambda: Z2)
    for project, value in Deal.objects.filter(
        status=Deal.ACCEPTED, project__isnull=False
    ).values_list("project", "value"):
        covered[project] += value
    offers = (
        Offer.objects
        .accepted()
        .filter(closed_on__gte=SWITCH_TO_PROJECTS)
        .exclude(project__type=Project.INTERNAL)
        .exclude(project__deals__status=Deal.OPEN)
        .exclude(linked_deals__status=Deal.ACCEPTED)
        .exclude(project__linked_deals__status=Deal.ACCEPTED)
        .select_related("owned_by", "project__customer")
        .prefetch_related("services")
        .order_by("closed_on", "pk")
    )
    won = []
    cumulative = defaultdict(lambda: Z2)
    for offer in offers:
        before = cumulative[offer.project_id]
        cumulative[offer.project_id] += offer.gross_margin
        offer.won = max(
            cumulative[offer.project_id] - max(covered[offer.project_id], before),
            Z2,
        )
        offer.beyond_deals = bool(covered[offer.project_id])
        if offer.won and date_range[0] <= offer.closed_on <= date_range[1]:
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

    # The old rule before the switch, the surplus over the deals from then on
    offers = list(
        offers_without_deal()
        .filter(
            closed_on__range=[
                date_range[0],
                min(date_range[1], SWITCH_TO_PROJECTS - dt.timedelta(days=1)),
            ]
        )
        .select_related("owned_by", "project__customer")
        .prefetch_related("services")
        .order_by("closed_on", "pk")
    )
    for offer in offers:
        offer.won, offer.beyond_deals = offer.gross_margin, False
    if date_range[1] >= SWITCH_TO_PROJECTS:
        offers.extend(offers_beyond_deals(date_range))

    if users is not None:
        queryset = queryset.filter(owned_by__in=users)
        offers = [offer for offer in offers if offer.owned_by in users]

    maintenance_by_user, maintenance_by_month, maintenance_by_project = (
        maintenance_without_deal(date_range, users=users)
    )

    by_user = defaultdict(dict)
    offers_by_user = defaultdict(dict)
    offers_by_month = defaultdict(lambda: Z2)
    by_month_and_valuetype = defaultdict(lambda: defaultdict(lambda: Z2))

    valuetypes = set()

    for deal in queryset:
        contributions = deal.contributions.all()
        weight = sum((c.weight for c in contributions), 0)
        for c in contributions:
            by_user[c.user][deal] = deal.value * c.weight / weight if weight else Z2

        month = deal.closed_on.replace(day=1)
        for value in deal.values.all():
            by_month_and_valuetype[month][value.type] += value.value
            valuetypes.add(value.type)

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
        "sum": sum((deal.value for deal in queryset), Z2)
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
    project owner. Linking the project (or an offer of it) to a deal says
    the deal covers it. Returns the gross margin by user and project, by
    month and the rows by project"""
    maintenance_projects = (
        Project.objects
        .filter(type=Project.MAINTENANCE)
        .exclude(offers__status=Offer.ACCEPTED)
        # Declined deals don't cover anything, like with offers
        .exclude(deals__status__in=[Deal.OPEN, Deal.ACCEPTED])
        .exclude(linked_deals__status__in=[Deal.OPEN, Deal.ACCEPTED])
        .exclude(offers__linked_deals__status__in=[Deal.OPEN, Deal.ACCEPTED])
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
    # deduct them once like the projects' invoiced gross margin: the growth
    # of gross_margin_components() from month end to month end
    for cutoff, before, after in maintenance_gross_margin(
        maintenance_by_project, date_range
    ):
        for project, row in maintenance_by_project.items():
            won = after[project.pk]["invoiced"] - before[project.pk]["invoiced"]
            if won:
                maintenance_by_user[project.owned_by][project] += won
                maintenance_by_month[cutoff.replace(day=1)] += won
                row["sum"] += won
    # Logged costs already covered by invoiced third party costs change nothing
    for project, row in list(maintenance_by_project.items()):
        if not row["invoices"] and not row["sum"]:
            del maintenance_by_project[project]

    return maintenance_by_user, maintenance_by_month, maintenance_by_project


def maintenance_gross_margin(projects, date_range):
    """The invoiced gross margin of the projects at the end of each month of
    the date range as ``(month_end, before, after)`` triples, ``before`` is
    the gross margin at the previous month's end (or the range's start)"""
    from workbench.reporting.squeeze import gross_margin_components

    if not projects:
        return []
    project_ids = [project.pk for project in projects]
    cutoffs = [date_range[0] - dt.timedelta(days=1)]
    month = date_range[0].replace(day=1)
    while month <= date_range[1]:
        next_month = (month + dt.timedelta(days=31)).replace(day=1)
        cutoffs.append(min(next_month - dt.timedelta(days=1), date_range[1]))
        month = next_month
    margins = [
        gross_margin_components(project_ids, invoiced_until=cutoff)
        for cutoff in cutoffs
    ]
    return list(zip(cutoffs[1:], margins[:-1], margins[1:], strict=True))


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
    }
    user_ids = EVERYTHING if users is None else {user.id for user in users} | {None}
    return [
        change
        for change in changes(Deal, fields, actions)
        if change.version.user_id in user_ids
    ]
