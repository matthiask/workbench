import datetime as dt
from collections import defaultdict

from django.db import models
from django.db.models import Sum
from django.utils import timezone

from workbench.invoices.models import Invoice, ProjectedInvoice
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.projects.models import BudgetTransfer, Service
from workbench.reporting.squeeze import gross_margin_components
from workbench.reporting.utils import (
    accepted_offers_by_project,
    effort_cost_by_project,
    sum_by,
)
from workbench.tools.formats import Z1, Z2


def project_budget_statistics(projects, *, cutoff_date=None):
    cutoff_date = cutoff_date or dt.date.today()
    cutoff_dttm = timezone.make_aware(dt.datetime.combine(cutoff_date, dt.time.max))

    costs = LoggedCost.objects.filter(
        service__project__in=projects, rendered_on__lte=cutoff_dttm
    )
    cost_per_project = sum_by(costs, key="service__project", field="cost")
    third_party_costs_per_project = sum_by(
        # Not invoiced yet on the cutoff date (invoices in preparation don't
        # count as invoiced, like in the invoiced total)
        costs.filter(third_party_costs__isnull=False).exclude(
            invoice_service__invoice__status__in=Invoice.INVOICED_STATUSES,
            invoice_service__invoice__invoiced_on__lte=cutoff_date,
        ),
        key="service__project",
        field="third_party_costs",
    )

    effort = effort_cost_by_project(
        LoggedHours.objects.filter(
            service__project__in=projects, rendered_on__lte=cutoff_dttm
        )
    )

    service_hours = sum_by(
        Service.objects.budgeted().filter(project__in=projects),
        key="project",
        field="service_hours",
        default=Z1,
    )

    accepted = accepted_offers_by_project(projects)
    invoiced_per_project = sum_by(
        Invoice.objects.invoiced().filter(
            project__in=projects, invoiced_on__lte=cutoff_date
        ),
        key="project",
    )

    projected_gross_margin_on_cutoff_date = {}
    projected_gross_margin = defaultdict(lambda: Z2)
    for row in (
        ProjectedInvoice.objects
        .filter(project__in=projects, project__closed_on__isnull=True)
        .annotate(
            before_cutoff_date=models.ExpressionWrapper(
                models.Q(invoiced_on__lte=cutoff_date),
                output_field=models.BooleanField(),
            )
        )
        .order_by()
        .values("project", "before_cutoff_date")
        .annotate(Sum("gross_margin"))
    ):
        if row["before_cutoff_date"]:
            projected_gross_margin_on_cutoff_date[row["project"]] = row[
                "gross_margin__sum"
            ]
        projected_gross_margin[row["project"]] += row["gross_margin__sum"]

    # Budget which was invoiced on one project but is worked off on another
    # (or reserved for that) belongs to the project which does the work.
    budget_adjustments = BudgetTransfer.objects.adjustments(projects=projects)
    # The delta counts transfers as invoiced on the target project: the
    # invoices covering its work were sent on the source project. Only
    # transfers with a target (reserved budget stays an accrual of the source
    # project until someone does the work) and only from the day they were
    # created on, they have no date of their own.
    transferred = BudgetTransfer.objects.filter(
        to_project__isnull=False, created_at__lte=cutoff_dttm
    ).adjustments(projects=projects)
    # Projects with accepted offers or budget transfers have a budget, even
    # when transfers bring it to zero (before the defaultdicts fill up)
    with_budget = set(accepted) | set(budget_adjustments)

    statistics = [
        {
            "project": project,
            "logbook": cost_per_project[project.id] + effort[project.id]["cost"],
            "cost": cost_per_project[project.id],
            "effort_cost": effort[project.id]["cost"],
            "time_cost": effort[project.id]["time_cost"],
            "effort_hours_with_rate_undefined": effort[project.id][
                "hours_rate_undefined"
            ],
            "third_party_costs": third_party_costs_per_project[project.id],
            "sold": accepted[project.id]["total"] + budget_adjustments[project.id],
            "accepted": accepted[project.id]["total"],
            "discount": Z2 - accepted[project.id]["discount"],
            "invoiced": invoiced_per_project[project.id],
            "transferred": transferred[project.id],
            "hours": effort[project.id]["hours"],
            "service_hours": service_hours[project.id],
            "delta": cost_per_project[project.id]
            + effort[project.id]["cost"]
            - invoiced_per_project[project.id]
            - transferred[project.id],
            "projected_gross_margin": projected_gross_margin[project.id],
            "projected_gross_margin_on_cutoff_date": projected_gross_margin_on_cutoff_date.get(
                project.id, Z2
            ),
        }
        for project in projects
    ]
    overall = {
        key: sum(s[key] for s in statistics)
        for key in [
            "logbook",
            "cost",
            "effort_cost",
            "effort_hours_with_rate_undefined",
            "third_party_costs",
            "sold",
            "discount",
            "invoiced",
            "transferred",
            "hours",
            "service_hours",
            "projected_gross_margin",
            "projected_gross_margin_on_cutoff_date",
        ]
    }
    overall["delta_positive"] = sum(s["delta"] for s in statistics if s["delta"] > 0)
    overall["delta_negative"] = sum(s["delta"] for s in statistics if s["delta"] < 0)

    # Splits of the work which hasn't been invoiced yet: Covered by projected
    # gross margin which hasn't been invoiced yet (at most the projections
    # themselves, as in the planned invoicing per month), and of the rest the
    # part logged beyond what has been offered (hours over the offer,
    # discounts). Planned invoicing comes first because it may cover
    # additional work which has been agreed. Mixing logbook values with gross
    # margin is only an approximation. Third party costs logged after the
    # last invoice are passed on with the next one: planned too (not
    # ``planned=True``, which only keeps them off past projections' months)
    gross_margins = gross_margin_components(projects, invoiced_until=cutoff_date)

    def planned(s):
        projected = s["projected_gross_margin"]
        invoiced = gross_margins[s["project"].id]["invoiced"]
        return max(min(s["delta"], projected, projected - invoiced), Z2)

    def beyond_offer(s):
        if s["project"].id not in with_budget:
            return Z2
        # Invoiced including the transfers, like the delta
        invoiced = s["invoiced"] + s["transferred"]
        beyond = max(s["logbook"] - max(s["sold"], invoiced), Z2)
        return min(beyond, s["delta"] - planned(s))

    positive = [s for s in statistics if s["delta"] > 0]
    overall["delta_planned"] = sum((planned(s) for s in positive), Z2)
    overall["delta_beyond_offer"] = sum((beyond_offer(s) for s in positive), Z2)

    return {
        "statistics": sorted(statistics, key=lambda s: s["delta"], reverse=True),
        "overall": overall,
        "cutoff_date": cutoff_date,
    }
