import datetime as dt
import secrets
from typing import Literal

from django.conf import settings
from django.utils.translation import gettext as _
from ninja import Field, P, Query, Router, Schema
from ninja.errors import ValidationError
from ninja.security import HttpBearer

from workbench.accounts.api_auth import user_auth
from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.contacts.api import OrganizationOut, organization_out
from workbench.deals.api import DealSummary, deal_summary
from workbench.invoices.api import InvoiceOut, invoice_out
from workbench.logbook.reporting import logbook_stats
from workbench.planning.reporting import planning_vs_logbook
from workbench.projects.api import ProjectSummary, project_summary
from workbench.projects.reporting import (
    hours_per_customer,
    hours_per_type,
    hours_per_type_too_far_back,
)
from workbench.reporting import (
    key_data as key_data_module,
    squeeze,
    third_party_costs,
)
from workbench.reporting.cash_data_api import cash_data
from workbench.reporting.green_hours import green_hours
from workbench.reporting.key_data_api import key_data_for_month
from workbench.reporting.views import (
    OpenItemsForm,
    PlayingBankForm,
    ProjectBudgetStatisticsForm,
)
from workbench.tools.api import (
    DATES,
    Amount,
    DateRangeFilter,
    Days,
    Hours,
    Percentage,
    ShortName,
    UsersFilter,
    date_range,
    dates_error,
    filter_users,
    form_errors,
    user_by_short_name,
)
from workbench.tools.validation import last_month_range, monday


def jsonable(value):
    """Convert report data to JSON: dates as ISO strings, decimals as numbers"""
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    if isinstance(value, dt.date):
        return value.isoformat()
    if value is None or isinstance(value, (str, int)):
        return value
    return float(value)


class ReportingToken(HttpBearer):
    """The reporting APIs authenticate with a static bearer token"""

    def authenticate(self, request, token):
        expected = settings.KEY_DATA_API_TOKEN
        return bool(expected) and secrets.compare_digest(
            token.encode(), expected.encode()
        )


# The static token for integrations, or users with the controlling feature
# like in the web interface
router = Router(
    auth=[ReportingToken(), *user_auth(feature=FEATURES.CONTROLLING)],
    tags=["reporting"],
)


# The old URLs keep working for integrations, but aren't documented anymore
@router.get("/key-data/", include_in_schema=False)
@router.get("/reports/key-data/")
def key_data(
    request,
    month: Query[
        str | None,
        P(
            description="The month like 2026-09, last month by default"
            " (not in the future)."
        ),
    ] = None,
):
    """Key data of the given month (2026-09), the last month by default"""
    if month:
        try:
            first = dt.datetime.strptime(month, "%Y-%m").date()
        except ValueError:
            raise ValidationError([
                {"loc": ["query", "month"], "msg": _("Expected a month like 2026-09.")}
            ]) from None
        if not DATES[0] <= first <= DATES[1]:
            raise dates_error(["query", "month"])
        if first > dt.date.today():
            # Open invoices and accruals are today's
            raise ValidationError([
                {
                    "loc": ["query", "month"],
                    "msg": _("Key data can't be computed for the future."),
                }
            ])
    else:
        first = last_month_range()[0]
    # The static token gets everything, users only the figures their
    # features allow (deals and squeeze aren't controlling)
    user = request.auth if isinstance(request.auth, User) else None
    return jsonable(
        key_data_for_month(
            first,
            deals=not user or user.features[FEATURES.DEALS],
            squeeze_data=not user or user.features[FEATURES.PRODUCTIVITY],
        )
    )


@router.get("/cash-data/", include_in_schema=False)
@router.get("/reports/cash-data/")
def cash_data_api(
    request,
    date: Query[
        dt.date | None,
        P(description="Cutoff date, today by default (not in the future)."),
    ] = None,
):
    """Cash data as of the given date, today by default (not in the future)"""
    today = dt.date.today()
    if date and date > today:
        # Open invoices, overdue projections etc. depend on what has happened
        raise ValidationError([
            {
                "loc": ["query", "date"],
                "msg": _("Cash data can't be computed for the future."),
            }
        ])
    return jsonable(cash_data(date or today))


# The reports below are for users only, with the features of the web
# interface's reports. The static token is for the integrations above.
CONTROLLING = user_auth(feature=FEATURES.CONTROLLING)


def _user(user):
    return user.get_short_name()


# The web interface's form fields and their names in the API
FORM_FIELDS = {
    "cutoff_date": ["date"],
    "s": ["filter"],
    "closed_during_the_last_year": ["closed"],
}


def _form(form_class, request, data):
    """Validate the filters with the web interface's form"""
    form = form_class({k: v for k, v in data.items() if v is not None}, request=request)
    if not form.is_valid():
        raise ValidationError([
            {"loc": ["query", "filters", *error["loc"][2:]], "msg": error["msg"]}
            for error in form_errors(form, fields=FORM_FIELDS)
        ])
    return form


def _month(month):
    return f"{month[0]}-{month[1]:02d}"


class ProjectedProject(Schema):
    project: ProjectSummary
    owned_by: str
    projected_total: Amount
    gross_margin: Amount
    not_invoiced: Amount
    monthly: dict[str, Amount]


class ProjectedGrossMargin(Schema):
    monthly: dict[str, Amount]
    projects: list[ProjectedProject]


@router.get(
    "/reports/projected-gross-margin/",
    response=ProjectedGrossMargin,
    auth=CONTROLLING,
)
def projected_gross_margin(request):
    """Planned invoicing of open projects which hasn't been invoiced yet, by
    month (gross margin, third party costs are not included)"""
    data = key_data_module.projected_gross_margin()
    return {
        "monthly": {
            _month(month): value
            for month, value in sorted(data["monthly_overall"].items())
        },
        "projects": [
            {
                "project": project_summary(row["project"], request),
                "owned_by": _user(row["project"].owned_by),
                "projected_total": row["projected_total"],
                "gross_margin": row["gross_margin"],
                "not_invoiced": row["delta"],
                "monthly": {
                    _month(month): value
                    for month, value in sorted(row["monthly"].items())
                },
            }
            for row in sorted(data["projects"], key=lambda row: -row["delta"])
        ],
    }


class BudgetFilter(Schema):
    date: dt.date | None = Field(default=None, description="Today by default.")
    owned_by: ShortName = None
    inactive_owners: bool = Field(
        default=False, description="Projects of users who are inactive."
    )
    internal: bool = Field(default=False, description="Internal projects only.")
    closed_during_last_year: bool = Field(
        default=False,
        description="Projects closed during the last year instead of open ones.",
    )
    filter: (
        Literal[
            "no-invoices", "maintenance", "old-projects", "no-projected-gross-margin"
        ]
        | None
    ) = Field(
        default=None,
        description="For cleaning up open projects, not with closed projects or"
        " other cutoff dates.",
    )


class BudgetFigures(Schema):
    logbook: Amount
    cost: Amount
    effort_cost: Amount
    effort_hours_with_rate_undefined: Hours
    third_party_costs: Amount
    sold: Amount
    discount: Amount
    invoiced: Amount
    transferred: Amount
    hours: Hours
    service_hours: Hours
    projected_gross_margin: Amount
    projected_gross_margin_on_cutoff_date: Amount


class BudgetProject(BudgetFigures):
    project: ProjectSummary
    owned_by: str
    closed_on: dt.date | None
    delta: Amount


class BudgetOverall(BudgetFigures):
    delta_positive: Amount
    delta_negative: Amount
    delta_beyond_offer: Amount
    delta_planned: Amount


class Budget(Schema):
    date: dt.date
    overall: BudgetOverall
    projects: list[BudgetProject]


@router.get("/reports/budget/", response=Budget, auth=CONTROLLING)
def budget(request, filters: Query[BudgetFilter]):
    """Project budget statistics: Logged effort and costs compared to what has
    been offered and invoiced, per open project on the cutoff ``date`` (today
    by default), or per project closed during the last year.
    ``delta`` is the logbook minus the invoiced amount and the budget
    transfers (``transferred``: in minus out, transfers with a target project
    created on or before the cutoff date): work which hasn't been invoiced yet
    if positive, accruals if negative."""
    owned_by = None
    if filters.owned_by and filters.inactive_owners:
        raise ValidationError([
            {
                "loc": ["query", "filters", "inactive_owners"],
                "msg": _("Either a user or the inactive users."),
            }
        ])
    if filters.inactive_owners:
        owned_by = 0
    elif filters.owned_by:
        owned_by = user_by_short_name(filters.owned_by, param="owned_by").id
    form = _form(
        ProjectBudgetStatisticsForm,
        request,
        {
            "cutoff_date": filters.date,
            "owned_by": owned_by,
            "internal": filters.internal or None,
            "closed_during_the_last_year": filters.closed_during_last_year or None,
            "s": filters.filter,
        },
    )
    statistics = form.statistics()
    return {
        "date": statistics["cutoff_date"],
        "overall": statistics["overall"],
        "projects": [
            row
            | {
                "project": project_summary(row["project"], request),
                "owned_by": _user(row["project"].owned_by),
                "closed_on": row["project"].closed_on,
            }
            for row in statistics["statistics"]
        ],
    }


class ThirdPartyCostsFilter(Schema):
    include_closed_this_year: bool = Field(
        default=False, description="Also projects closed during the current year."
    )


class LoggedThirdPartyCosts(Schema):
    past: Amount
    future: Amount


class ThirdPartyCostsProject(Schema):
    project: ProjectSummary
    owned_by: str
    offered: Amount
    logged: LoggedThirdPartyCosts
    invoiced: Amount
    delta: Amount


class ThirdPartyCosts(Schema):
    total_not_invoiced: Amount
    total_invoiced_too_much: Amount
    total_offered: Amount
    total_logged: LoggedThirdPartyCosts
    total_invoiced: Amount
    projects: list[ThirdPartyCostsProject]


@router.get("/reports/third-party-costs/", response=ThirdPartyCosts, auth=CONTROLLING)
def third_party_costs_api(request, filters: Query[ThirdPartyCostsFilter]):
    """Third party costs logged and invoiced per open project (or also closed
    during the current year); ``delta`` is positive for costs which haven't
    been invoiced yet. Logged costs are split into the past and the future."""
    form = _form(
        PlayingBankForm,
        request,
        {"s": "this-year" if filters.include_closed_this_year else ""},
    )
    statistics = third_party_costs.playing_bank(projects=form.queryset())
    return {
        "total_not_invoiced": statistics["total_plus"],
        "total_invoiced_too_much": statistics["total_minus"],
        "total_offered": statistics["total_offered"],
        "total_logged": statistics["total_logged"],
        "total_invoiced": statistics["total_invoiced"],
        "projects": [
            {
                "project": project_summary(row["project"], request),
                "owned_by": _user(row["project"].owned_by),
                "offered": row["offered"],
                "logged": row["logged"],
                "invoiced": row["invoiced"],
                "delta": row["delta"],
            }
            for row in sorted(statistics["projects"], key=lambda row: -row["delta"])
        ],
    }


class CutoffFilter(Schema):
    date: dt.date | None = Field(
        default=None, description="Cutoff date, today by default."
    )


class OpenItemsWeek(Schema):
    week: dt.date
    total_excl_tax: Amount
    total: Amount


class OpenItems(Schema):
    date: dt.date
    total_excl_tax: Amount
    total: Amount
    weeks: list[OpenItemsWeek]
    invoices: list[InvoiceOut]


@router.get("/reports/open-items/", response=OpenItems, auth=CONTROLLING)
def open_items(request, filters: Query[CutoffFilter]):
    """Invoices which have been sent but not paid on the cutoff ``date`` (today
    by default), with totals per week of their due date"""
    form = _form(OpenItemsForm, request, {"cutoff_date": filters.date})
    data = form.open_items_list()
    return {
        "date": form.cleaned_data["cutoff_date"],
        "total_excl_tax": data["total_excl_tax"],
        "total": data["total"],
        "weeks": [{"week": week} | totals for week, totals in data["weeks"]],
        "invoices": [invoice_out(invoice, request) for invoice in data["list"]],
    }


class PeriodFilter(DateRangeFilter, UsersFilter):
    pass


class HoursPeriodFilter(PeriodFilter):
    hours: Literal["worked", "invoicing"] = Field(
        "worked",
        description="worked (default) or invoicing: the hours for invoicing"
        " (hours_for_invoicing, else the worked hours).",
    )


class Period(Schema):
    since: dt.date
    until: dt.date


class HoursPeriod(Period):
    hours: Literal["worked", "invoicing"] = Field(
        description="Which hours: worked or invoicing (the hours for invoicing)."
    )


def _this_week():
    return [monday(), monday() + dt.timedelta(days=6)]


class CustomerHours(Schema):
    customer: OrganizationOut
    total_hours: Hours
    users: dict[str, Hours]


class HoursPerCustomer(HoursPeriod):
    total_hours: Hours
    users: dict[str, Hours]
    customers: list[CustomerHours]


# Not restricted in the web interface either
@router.get("/reports/hours-per-customer/", response=HoursPerCustomer, auth=user_auth())
def hours_per_customer_api(request, filters: Query[HoursPeriodFilter]):
    """Logged hours per customer and user, this week by default"""
    period = date_range(filters, default=_this_week())
    stats = hours_per_customer(
        period,
        users=filter_users(filters),
        for_invoicing=filters.hours == "invoicing",
    )
    return {
        "since": period[0],
        "until": period[1],
        "hours": filters.hours,
        "total_hours": stats["total_hours"],
        "users": {_user(user): hours for user, hours in stats["user_hours"]},
        "customers": [
            {
                "customer": organization_out(row["organization"], request),
                "total_hours": row["total_hours"],
                "users": {
                    _user(user): hours for user, hours in row["user_hours"] if hours
                },
            }
            for row in stats["organizations"]
        ],
    }


class TypeHours(Schema):
    type: str
    hours: Hours
    expected_percentage: Percentage
    reached_percentage: Percentage


class HoursSplit(Schema):
    total: Hours
    external: Hours
    internal: Hours


class UserTypeHours(HoursSplit):
    user: str
    types: list[TypeHours]


class TotalTypeHours(HoursSplit):
    types: list[TypeHours] = Field(
        description="Over all users; the expected percentages are the users'"
        " weighted with their hours"
    )


class HoursPerType(Period):
    total: TotalTypeHours
    users: list[UserTypeHours]


@router.get("/reports/hours-per-type/", response=HoursPerType, auth=CONTROLLING)
def hours_per_type_api(request, filters: Query[PeriodFilter]):
    """Logged hours per user, external and per internal type, with the
    expected and reached percentages, this week by default"""
    period = date_range(filters, default=_this_week())
    if error := hours_per_type_too_far_back(period):
        raise ValidationError([
            {
                "loc": ["query", "filters", "since" if filters.since else "period"],
                "msg": error,
            }
        ])
    stats = hours_per_type(period, users=filter_users(filters))
    return {
        "since": period[0],
        "until": period[1],
        "total": {
            **stats["total"],
            "types": [
                {
                    "type": str(type.name),
                    "hours": row["hours"],
                    "expected_percentage": row["expected"],
                    "reached_percentage": row["reached"],
                }
                for type, row in zip(stats["types"], stats["overall"], strict=True)
            ],
        },
        "users": [
            {
                "user": _user(row["user"]),
                "total": row["total"],
                "external": row["external"],
                "internal": row["internal"],
                "types": [
                    {
                        "type": str(getattr(type["type"], "name", type["type"])),
                        "hours": type["hours"],
                        "expected_percentage": type["expected"],
                        "reached_percentage": type["reached"],
                    }
                    for type in row["hours_per_type"]
                ],
            }
            for row in stats["users"]
        ],
    }


class GreenHoursRow(Schema):
    profitable: Hours
    overdrawn: Hours
    maintenance: Hours
    internal: Hours
    total: Hours
    percentage: Percentage
    external_percentage: Percentage


class UserGreenHours(GreenHoursRow):
    user: str


class GreenHours(Period):
    total: GreenHoursRow | None
    users: list[UserGreenHours]


@router.get("/reports/green-hours/", response=GreenHours, auth=CONTROLLING)
def green_hours_api(request, filters: Query[PeriodFilter]):
    """Logged hours per user: profitable (within the budget), overdrawn
    (beyond the budget), maintenance and internal, this week by default"""
    period = date_range(filters, default=_this_week())
    rows = green_hours(period, users=filter_users(filters))
    return {
        "since": period[0],
        "until": period[1],
        "total": next((rec for user, rec in rows if user == 0), None),
        "users": [{"user": _user(user)} | rec for user, rec in rows if user != 0],
    }


class PlanningWeek(Schema):
    week: dt.date
    planned: Hours | None
    logged: Hours | None


class CustomerPlanning(Schema):
    customer: OrganizationOut
    planned: Hours
    logged: Hours
    diff: Hours
    allocation: Percentage | None
    weeks: list[PlanningWeek]


class PlanningVsLogbook(HoursPeriod):
    planned: Hours
    logged: Hours
    diff: Hours
    logged_percentage: Percentage | None
    customers: list[CustomerPlanning]


# Not restricted in the web interface either
@router.get(
    "/reports/planning-vs-logbook/", response=PlanningVsLogbook, auth=user_auth()
)
def planning_vs_logbook_api(request, filters: Query[HoursPeriodFilter]):
    """Planned and logged hours per customer and week, this week by default.
    ``allocation`` is the customer's share of the logged hours relative to its
    share of the planned hours in percent."""
    period = date_range(filters, default=_this_week())
    users = filter_users(filters)
    stats = planning_vs_logbook(
        period,
        users=User.objects.all() if users is None else users,
        for_invoicing=filters.hours == "invoicing",
    )

    def _week(week):
        return week.date() if isinstance(week, dt.datetime) else week

    return {
        "since": period[0],
        "until": period[1],
        "hours": filters.hours,
        "planned": stats["planned"],
        "logged": stats["logged"],
        "diff": stats["diff"],
        "logged_percentage": stats["overall_ratio"],
        "customers": [
            {
                "customer": organization_out(row["customer"], request),
                "planned": row["planned"],
                "logged": row["logged"],
                "diff": row["diff"],
                "allocation": row["allocation"],
                "weeks": [
                    {
                        "week": _week(week["week"]),
                        "planned": week["planned"],
                        "logged": week["logged"],
                    }
                    for week in row["per_week"]
                    if week["planned"] or week["logged"]
                ],
            }
            for row in stats["per_customer"]
        ],
    }


class ReportLoggedHours(Schema):
    count: int
    sum: Hours
    avg: Hours | None


class InsufficientBreaksTotal(Schema):
    days_count: int
    of: int


class InsufficientBreaks(Schema):
    days: list[dt.date]
    of: int
    warning: bool


class UserLogging(Schema):
    user: str
    logged_hours: ReportLoggedHours
    mean_logging_delay_hours: Hours
    logging: Literal["same_day", "next_day", "late"] = Field(
        description="When hours are logged on average: same_day, next_day or late."
    )
    logging_label: str
    insufficient_breaks: InsufficientBreaks | None = Field(
        description="Null where breaks aren't nagged about."
    )


class Logging(Period):
    logged_hours: ReportLoggedHours
    insufficient_breaks: InsufficientBreaksTotal
    users: list[UserLogging]


@router.get("/reports/logging/", response=Logging, auth=CONTROLLING)
def logging_api(request, filters: Query[DateRangeFilter]):
    """How and when users log their hours, this week by default. The delay is
    the average time in hours between noon of the day the work was done and
    logging it; insufficient breaks are days with too short breaks for the
    hours worked."""
    period = date_range(filters, default=_this_week())
    stats = logbook_stats(period)
    return {
        "since": period[0],
        "until": period[1],
        "logged_hours": stats["logged_hours_stats"],
        "insufficient_breaks": stats["insufficient_breaks"],
        "users": [
            {
                "user": _user(row["user"]),
                "logged_hours": row["logged_hours_stats"],
                "mean_logging_delay_hours": row["mean_logging_delay"]["delay"],
                "logging": row["mean_logging_delay"]["classification"][3],
                "logging_label": str(row["mean_logging_delay"]["classification"][0]),
                "insufficient_breaks": {
                    "days": breaks["days"],
                    "of": breaks["of"],
                    "warning": breaks["danger"],
                }
                if (breaks := row["insufficient_breaks"])
                else None,
            }
            for row in sorted(stats["users"], key=lambda row: row["user"])
        ],
    }


class SqueezeContribution(Schema):
    hours: Hours
    hours_for_invoicing: Hours
    gross_margin: Amount
    rate: Amount
    hours_rate_unknown: Hours


class SqueezeUserProject(SqueezeContribution):
    project: ProjectSummary


class SqueezeFigures(Schema):
    employment_percentage: Percentage
    absence_days: Days
    gross_margin: Amount
    hours_in_range: Hours
    rate: Amount
    internal_hours: Hours
    external_hours: Hours
    total_hours: Hours
    external_percentage: Percentage
    invoiced_per_external_hour: Amount
    expected_gross_margin: Amount
    delta: Amount


class SqueezeUser(SqueezeFigures):
    user: str
    specialist_field: str | None
    hours_for_invoicing_in_range: Hours
    profitable_percentage: Percentage
    expected_hourly_rate: Amount
    hours_rate_unknown: Hours
    projects: list[SqueezeUserProject]


class SqueezeProject(Schema):
    project: ProjectSummary
    offered: Amount
    projected: Amount
    invoiced: Amount
    gross_margin: Amount
    hours_offered: Hours
    hours_logged: Hours
    hours: Hours
    rate: Amount
    hours_in_range: Hours
    hours_for_invoicing_in_range: Hours
    gross_margin_in_range: Amount
    hours_rate_unknown: Hours
    users: dict[str, SqueezeContribution]


class SqueezeCustomer(Schema):
    customer: OrganizationOut
    gross_margin: Amount
    hours_in_range: Hours
    rate: Amount


class SqueezeField(Schema):
    name: str
    users: str
    gross_margin: Amount
    hours_in_range: Hours
    rate: Amount
    external_percentage: Percentage


class SqueezeOutreachFigures(Schema):
    hours: Hours
    deals: Amount
    deals_per_hour: Amount | None


class SqueezeOutreachProject(Schema):
    project: ProjectSummary
    hours: Hours


class SqueezeOutreachDeal(Schema):
    deal: DealSummary
    share: Amount


class SqueezeOutreachUser(SqueezeOutreachFigures):
    user: str
    projects: list[SqueezeOutreachProject]
    deals_accepted: list[SqueezeOutreachDeal]


class SqueezeOutreach(Schema):
    internal_types: list[str]
    users: list[SqueezeOutreachUser]
    totals: SqueezeOutreachFigures


class Squeeze(Period):
    may_be_incomplete: bool
    default_hourly_rate: Amount
    totals: SqueezeFigures
    users: list[SqueezeUser]
    projects: list[SqueezeProject]
    customers: list[SqueezeCustomer]
    specialist_fields: list[SqueezeField]
    outreach: SqueezeOutreach


@router.get(
    "/reports/squeeze/",
    response=Squeeze,
    auth=user_auth(feature=FEATURES.PRODUCTIVITY),
)
def squeeze_api(request, filters: Query[DateRangeFilter]):
    """Productivity, the last month by default. Invoices of a period may be
    incomplete until the 9th of the following month."""
    period = date_range(filters, default=last_month_range())
    if error := squeeze.too_far_back(period):
        raise ValidationError([
            {
                "loc": ["query", "filters", "since" if filters.since else "period"],
                "msg": error,
            }
        ])
    data = squeeze.squeeze_data(period)
    return {
        "since": period[0],
        "until": period[1],
        # Like the web interface's warning
        "may_be_incomplete": dt.date.today()
        < (period[1].replace(day=1) + dt.timedelta(days=32)).replace(day=9),
        "default_hourly_rate": data["default_hourly_rate"],
        "totals": data["totals"],
        "users": [
            row
            | {
                "user": _user(row["user"]),
                "projects": [
                    contrib | {"project": project_summary(project, request)}
                    for project, contrib in row["by_project"].items()
                ],
            }
            for row in data["users"]
        ],
        "projects": [
            row
            | {
                "project": project_summary(row["project"], request),
                "users": {
                    _user(user): contrib for user, contrib in row["by_user"].items()
                },
            }
            for row in data["projects"]
        ],
        "customers": [
            row | {"customer": organization_out(row["organization"], request)}
            for row in data["organizations"]
        ],
        "specialist_fields": data["fields"],
        "outreach": {
            "internal_types": [
                type.name for type in data["outreach"]["internal_types"]
            ],
            "users": [
                row
                | {
                    "user": _user(row["user"]),
                    "projects": [
                        {"project": project_summary(project, request), "hours": hours}
                        for project, hours in row["by_project"].items()
                    ],
                    "deals_accepted": [
                        {"deal": deal_summary(deal, request), "share": share}
                        for deal, share in row["by_deal"].items()
                    ],
                }
                for row in data["outreach"]["users"]
            ],
            "totals": data["outreach"]["totals"],
        },
    }
