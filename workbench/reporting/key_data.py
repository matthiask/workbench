import datetime as dt
from collections import defaultdict
from itertools import pairwise, takewhile

from django.db.models import Q, Sum
from django.db.models.functions import ExtractMonth, ExtractYear

from workbench.awt.reporting import full_time_equivalents_by_month
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice, ProjectedInvoice
from workbench.invoices.utils import recurring
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.offers.models import Offer
from workbench.projects.models import Project, Service
from workbench.reporting.models import Accruals
from workbench.reporting.squeeze import (
    gross_margin_components,
    third_party_costs_components,
)
from workbench.reporting.utils import sum_by_month, sum_of
from workbench.tools.formats import Z1, Z2
from workbench.tools.validation import month_range


def gross_profit_by_month(date_range):
    return sum_by_month(
        Invoice.objects.invoiced().filter(invoiced_on__range=date_range),
        date_field="invoiced_on",
    )


def third_party_costs_by_month(date_range):
    """Third party costs as negative amounts per month

    Like ``gross_margin_components()`` in squeeze a project's third party costs are
    deducted once: the larger of those on invoices and the logged ones.
    Logged costs can't be linked to fixed amount invoices, so adding up both
    would count them twice. Final invoices contain the third party costs of
    down payments again, so of those the larger counts as well. Per project
    the deduction up to a month uses the sums up to that month, each month
    gets the increase.
    """
    by_project = defaultdict(
        lambda: defaultdict(lambda: {"dp": Z2, "inv": Z2, "log": Z2})
    )
    for project, year, month, total in (
        LoggedCost.objects
        .filter(rendered_on__lte=date_range[1], third_party_costs__isnull=False)
        # Overhead, left out like in accruals and the cash data
        .exclude(service__project__type=Project.INTERNAL)
        .order_by()
        .annotate(year=ExtractYear("rendered_on"), month=ExtractMonth("rendered_on"))
        .values("service__project", "year", "month")
        .annotate(s=Sum("third_party_costs"))
        .values_list("service__project", "year", "month", "s")
    ):
        by_project[project][year, month]["log"] += total
    for project, type, year, month, total in (
        Invoice.objects
        .invoiced()
        .filter(~Q(third_party_costs=Z2), invoiced_on__lte=date_range[1])
        .order_by()
        .annotate(year=ExtractYear("invoiced_on"), month=ExtractMonth("invoiced_on"))
        .values("project", "type", "year", "month")
        .annotate(s=Sum("third_party_costs"))
        .values_list("project", "type", "year", "month", "s")
    ):
        key = "dp" if type == Invoice.DOWN_PAYMENT else "inv"
        by_project[project][year, month][key] += total

    first = (date_range[0].year, date_range[0].month)
    costs = defaultdict(lambda: Z2)
    for months in by_project.values():
        down_payments = invoiced = logged = deducted = Z2
        for month in sorted(months):
            down_payments += months[month]["dp"]
            invoiced += months[month]["inv"]
            logged += months[month]["log"]
            total = max(down_payments, invoiced, logged)
            if month >= first:
                costs[month] -= total - deducted
            deducted = total
    return costs


def key_data_date_range(today):
    """The months the key data shows: this year and the three before"""
    return [dt.date(today.year - 3, 1, 1), dt.date(today.year, 12, 31)]


def accruals_by_month(date_range):
    accruals = {}
    for accrual in Accruals.objects.order_by("cutoff_date"):
        accruals[(accrual.cutoff_date.year, accrual.cutoff_date.month)] = {
            "accrual": accrual.accruals,
            # The first accruals aren't a change
            "delta": Z2,
        }

    # Today's accruals, unless the window ends before this month (a month's
    # delta only depends on the months before)
    today = dt.date.today()
    if today.replace(day=1) <= date_range[1]:
        accruals[(today.year, today.month)] = {
            "accrual": Accruals.objects.accruals(cutoff_date=today),
            "delta": Z2,
        }

    dates = sorted(accruals)
    for this, next in pairwise(dates):
        accruals[next]["delta"] = accruals[next]["accrual"] - accruals[this]["accrual"]

    return {
        month: accrual
        for month, accrual in accruals.items()
        if date_range[0] <= dt.date(month[0], month[1], 1) <= date_range[1]
    }


def gross_margin_by_month(date_range):
    gross = gross_profit_by_month(date_range)
    third = third_party_costs_by_month(date_range)
    accruals = accruals_by_month(date_range)
    fte = full_time_equivalents_by_month()

    # The months' gross margin contains invoices dated after today (up to the
    # end of the window), their projections aren't projected anymore (the
    # forecast matches projections with invoices up to today instead)
    pgm = projected_gross_margin(
        invoiced_until=max(date_range[1], month_range()[1]), forecast=True
    )

    first_of_months = list(
        takewhile(
            lambda day: day <= date_range[1],
            recurring(date_range[0], "monthly"),
        )
    )

    profit = []
    for day in first_of_months:
        month = (day.year, day.month)
        row = {
            "month": month,
            "key": "{}-{}".format(*month),
            "date": day,
            "gross_profit": gross[month],
            "third_party_costs": third[month],
            "accruals": accruals.get(month) or {"accrual": None, "delta": Z2},
            "fte": fte.get(day, Z2),
            "projected_gross_margin": pgm["monthly_overall"].get(month),
        }
        if not any((
            row["gross_profit"],
            row["third_party_costs"],
            row["accruals"]["delta"],
            row["projected_gross_margin"],
        )):
            continue

        row["gross_margin"] = (
            row["gross_profit"] + row["third_party_costs"] + row["accruals"]["delta"]
        )
        row["margin_per_fte"] = row["gross_margin"] / row["fte"] if row["fte"] else None
        profit.append(row)

    return profit


def service_hours_in_open_orders():
    return sum_of(
        Service.objects.budgeted().filter(
            project__type=Project.ORDER, project__closed_on__isnull=True
        ),
        field="service_hours",
        default=Z1,
    )


def projected_gross_margin(projects=None, *, invoiced_until=None, forecast=False):
    """Projections which haven't been invoiced yet. Invoices dated after
    ``invoiced_until`` (today by default) don't count as invoiced yet.

    Third party costs logged after a project's last invoice will be passed
    on with the next one, they don't count against past projections
    (``planned=True``). The key data deducted them in their month already:
    its ``forecast`` adds them to the next projection not invoiced yet (the
    oldest one still planned), at most up to the projections' total."""
    if projects is None:
        projects = Project.objects.open()
    open_projects = projects.select_related("owned_by", "customer")

    projected = ProjectedInvoice.objects.filter(
        project__in=open_projects
    ).select_related("project__owned_by", "project__customer")

    projects = defaultdict(lambda: {"projected": []})
    for pi in projected:
        projects[pi.project]["projected"].append(pi)

    ids = [project.id for project in projects]
    invoiced_until = invoiced_until or dt.date.today()
    gross_margins = gross_margin_components(
        ids, invoiced_until=invoiced_until, planned=True
    )
    # The forecast: third party costs logged after the last invoice (or
    # before the first one) have been deducted in their month, the next
    # invoice passes them on. Not floored like the invoiced gross margin;
    # internal projects' costs are overhead, never deducted
    pending = defaultdict(lambda: Z2)
    if forecast:
        invoiced_tpc, logged_tpc = third_party_costs_components(
            ids, until=invoiced_until
        )
        _invoiced, logged_planned_tpc = third_party_costs_components(
            ids, until=invoiced_until, planned=True
        )
        for project in projects:
            if project.type != Project.INTERNAL:
                pending[project] = max(
                    invoiced_tpc[project.id], logged_tpc[project.id]
                ) - max(invoiced_tpc[project.id], logged_planned_tpc[project.id])
    for project, data in projects.items():
        data["projected_total"] = gross_margins[project.id]["projected"]
        data["gross_margin"] = gross_margins[project.id]["invoiced"]

    monthly_overall = defaultdict(lambda: Z2)

    def _monthly(data):
        monthly = defaultdict(lambda: Z2)
        projected = sorted(
            data["projected"], key=lambda pi: pi.invoiced_on, reverse=True
        )
        delta = data["delta"]
        for pi in projected:
            if delta <= 0:
                break
            # Projections of zero or less (e.g. credits) are already part of
            # the delta and have nothing to allocate
            if pi.gross_margin <= 0:
                continue
            month = (pi.invoiced_on.year, pi.invoiced_on.month)
            d = min(delta, pi.gross_margin)
            monthly[month] += d
            monthly_overall[month] += d
            delta -= d
        # Like counting them in the delta: invoiced beyond the projections
        # takes them back, and at most the projections' total less the
        # invoiced gross margin with all logged costs deducted is planned
        room = sum((pi.gross_margin for pi in projected if pi.gross_margin > 0), Z2)
        if (
            projected
            and (
                extra := min(
                    pending[data["project"]] + min(data["delta"], Z2),
                    room
                    - data["gross_margin"]
                    + pending[data["project"]]
                    - sum(monthly.values(), Z2),
                )
            )
            > 0
        ):
            # The next invoice: the oldest projection still planned, else
            # the newest one, not before this month (it can't be invoiced
            # in the past)
            today = dt.date.today()
            month = (
                min(monthly)
                if monthly
                else max(
                    (projected[0].invoiced_on.year, projected[0].invoiced_on.month),
                    (today.year, today.month),
                )
            )
            monthly[month] += extra
            monthly_overall[month] += extra
        data["monthly"] = dict(monthly)
        return data

    projects = [
        _monthly(
            {
                "project": project,
                "delta": data["projected_total"] - data["gross_margin"],
            }
            | data
        )
        for project, data in projects.items()
        if data["projected_total"] > data["gross_margin"] - pending[project]
    ]

    return {
        "projects": projects,
        "monthly_overall": monthly_overall,
    }


def unsent_projected_invoices(cutoff_date, *, invoiced_until=None):
    """Projections of months before the cutoff date which haven't been
    invoiced (up to ``invoiced_until``, today by default)"""
    this = (cutoff_date.year, cutoff_date.month)

    def _filter():
        for project in projected_gross_margin(invoiced_until=invoiced_until)[
            "projects"
        ]:
            project["unsent"] = sum(
                (total for month, total in project["monthly"].items() if month < this),
                Z2,
            )
            if project["unsent"] > 0:
                yield project

    return _filter()


def logged_hours_in_open_orders():
    return sum_of(
        LoggedHours.objects.filter(
            service__project__type=Project.ORDER,
            service__project__closed_on__isnull=True,
        ),
        field="hours",
        default=Z1,
    )


def sent_invoices_total():
    return sum_of(Invoice.objects.filter(status=Invoice.SENT))


def due_invoices_total():
    return sum_of(Invoice.objects.due())


def open_offers_total():
    # Offers of projects with open or accepted deals are in the funnel with
    # their deal
    return sum_of(
        Offer.objects.offered().exclude(
            project__deals__status__in=[Deal.OPEN, Deal.ACCEPTED]
        )
    )
