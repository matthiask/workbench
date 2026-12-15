import datetime as dt
from collections import defaultdict

from django.conf import settings
from django.utils import timezone

from workbench.invoices.models import Invoice
from workbench.projects.models import Project
from workbench.reporting.key_data import projected_gross_margin
from workbench.reporting.project_budget_statistics import project_budget_statistics
from workbench.reporting.squeeze import gross_margin_components
from workbench.reporting.utils import accepted_offers_by_project, sum_by
from workbench.tools.formats import Z2


PLANNED_INVOICING_MONTHS = 7


def is_overdue(invoice, cutoff_date):
    """Due before the cutoff date; credits and invoices whose down payments
    cover the total aren't paid by the customer, they're never overdue"""
    return bool(
        invoice.due_on
        and invoice.due_on < cutoff_date
        and invoice.type != Invoice.CREDIT
        and invoice.total > 0
    )


def open_invoices_totals(invoices, cutoff_date):
    totals = {"total_excl_tax": Z2, "total_incl_tax": Z2, "overdue_incl_tax": Z2}
    for invoice in invoices:
        totals["total_excl_tax"] += invoice.total_excl_tax
        totals["total_incl_tax"] += invoice.total
        if is_overdue(invoice, cutoff_date):
            totals["overdue_incl_tax"] += invoice.total
    return totals


def receivables_by_due_week(invoices):
    weeks = defaultdict(lambda: {"amount_excl_tax": Z2, "amount_incl_tax": Z2})
    for invoice in invoices:
        # Invoices without due date are treated as due on the invoice date
        iso_year, iso_week, _weekday = (
            invoice.due_on or invoice.invoiced_on
        ).isocalendar()
        weeks[(iso_year, iso_week)]["amount_excl_tax"] += invoice.total_excl_tax
        weeks[(iso_year, iso_week)]["amount_incl_tax"] += invoice.total
    return [
        {"iso_year": year, "iso_week": week} | amounts
        for (year, week), amounts in sorted(weeks.items())
        if amounts["amount_excl_tax"] or amounts["amount_incl_tax"]
    ]


def planned_invoicing(cutoff_date, pgm):
    """
    Projected gross margin not yet invoiced per month, starting with the month
    of the cutoff date: external projects only, invoices counted up to the
    cutoff date (see ``docs/metrics.md``, unlike the key data report).
    """
    this = (cutoff_date.year, cutoff_date.month)
    months = [this]
    while len(months) < PLANNED_INVOICING_MONTHS or months[-1] < max(
        pgm["monthly_overall"], default=this
    ):
        year, month = months[-1]
        months.append((year + 1, 1) if month == 12 else (year, month + 1))
    return [
        {
            "month": "{}-{:02}".format(*month),
            "amount_excl_tax": pgm["monthly_overall"].get(month, Z2),
        }
        for month in months
    ]


def planned_invoicing_overdue(cutoff_date, pgm):
    """
    Projected gross margin of months before the cutoff date which hasn't been
    invoiced yet. The key data report shows it in the original month.
    """
    this = (cutoff_date.year, cutoff_date.month)
    return sum(
        (amount for month, amount in pgm["monthly_overall"].items() if month < this),
        Z2,
    )


def not_in_planned_invoicing(projects, pgm, *, invoiced_until):
    """The offered gross margin of accepted offers neither invoiced nor
    projected per project (``pgm``: ``projected_gross_margin()``)"""
    # Like the projections' delta
    gross_margins = gross_margin_components(
        list(projects), invoiced_until=invoiced_until, planned=True
    )
    planned = {row["project"].id: row["delta"] for row in pgm["projects"]}
    result = {}
    for project in projects:
        gm = gross_margins[project]
        remaining_gross_margin = max(gm["offered"] - gm["invoiced"], Z2)
        result[project] = max(remaining_gross_margin - planned.get(project, Z2), Z2)
    return result


def accepted_offers_not_invoiced(pgm, *, invoiced_until):
    """
    Accepted offers of open projects minus everything invoiced on those
    projects already. The part not in planned invoicing is gross margin like
    planned invoicing: the offered gross margin minus the invoiced gross margin
    minus the projected gross margin which hasn't been invoiced yet.
    """
    projects = Project.objects.open().external()
    offered = {
        project: row["total"]
        for project, row in accepted_offers_by_project(projects).items()
    }
    invoiced = sum_by(
        Invoice.objects.invoiced().filter(
            project__in=offered.keys(), invoiced_on__lte=invoiced_until
        ),
        key="project",
    )
    not_planned = not_in_planned_invoicing(offered, pgm, invoiced_until=invoiced_until)
    totals = {"total_excl_tax": Z2, "not_in_planned_invoicing_excl_tax": Z2}
    for project, total in offered.items():
        totals["total_excl_tax"] += max(total - invoiced[project], Z2)
        totals["not_in_planned_invoicing_excl_tax"] += not_planned[project]
    return totals


def cash_data(date):
    """
    Dates in the current week are evaluated at the time of the request so that
    invoices paid since monday do not show up as open anymore. Projections and
    offers aren't versioned; they are only available for the current week.
    Figures based on projects leave out internal projects; open invoices are
    money owed regardless of the project.
    """
    today = dt.date.today()
    is_current = date >= today - dt.timedelta(days=today.weekday())
    cutoff_date = max(date, today) if is_current else date

    invoices = list(Invoice.objects.outstanding(on=cutoff_date).order_by("due_on"))
    # Internal projects are never invoiced
    statistics = project_budget_statistics(
        Project.objects.open(on=cutoff_date).external(), cutoff_date=cutoff_date
    )
    data = {
        "date": date,
        "generated_at": timezone.localtime().isoformat(timespec="seconds"),
        "currency": settings.WORKBENCH.CURRENCY,
        "open_invoices": open_invoices_totals(invoices, cutoff_date),
        "receivables_by_due_week": receivables_by_due_week(invoices),
        "accruals": statistics["overall"]["delta_negative"],
        "planned_invoicing_by_month": None,
        "planned_invoicing_overdue_excl_tax": None,
        "accepted_offers_not_invoiced": None,
        "work_not_invoiced": None,
    }
    if is_current:
        # Invoices dated after the cutoff date aren't open invoices yet, they
        # stay in planned invoicing and the offers not invoiced
        pgm = projected_gross_margin(
            Project.objects.open().external(), invoiced_until=cutoff_date
        )
        # Months relative to the time of the request like the open invoices,
        # also when the date is in the current week's previous month
        data["planned_invoicing_by_month"] = planned_invoicing(cutoff_date, pgm)
        data["planned_invoicing_overdue_excl_tax"] = planned_invoicing_overdue(
            cutoff_date, pgm
        )
        data["accepted_offers_not_invoiced"] = accepted_offers_not_invoiced(
            pgm, invoiced_until=cutoff_date
        )
        # Logged work valued at the effort rates which hasn't been invoiced
        # yet. The split into planned invoicing is an approximation (rates vs.
        # gross margin) and like the offers only available for the current week.
        overall = statistics["overall"]
        data["work_not_invoiced"] = {
            "total_excl_tax": overall["delta_positive"],
            "beyond_offers_excl_tax": overall["delta_beyond_offer"],
            "in_planned_invoicing_excl_tax": overall["delta_planned"],
        }
    return data
