"""Reports"""

from collections import defaultdict
from decimal import Decimal

import click

from wb.core import (
    cli,
    complete_short_names,
    console,
    echo_csv,
    echo_fields,
    echo_invoice_list,
    echo_json,
    echo_period,
    echo_section,
    format_amount,
    format_bool,
    format_days,
    format_hours,
    format_number,
    format_percentage,
    link,
    make_table,
    period_options,
    period_params,
    request,
    users_options,
    without,
)


# The CSV header without rows (nested objects flattened like echo_csv() does)
PROJECT = [
    "project.id",
    "project.code",
    "project.title",
    "project.url",
    "project.customer.id",
    "project.customer.name",
]
CUSTOMER = ["customer.id", "customer.url", "customer.name", "customer.is_archived"]
COLUMNS = {
    "projected-gross-margin": [
        *PROJECT,
        "owned_by",
        "projected_total",
        "gross_margin",
        "not_invoiced",
    ],
    "budget": [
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
        *PROJECT,
        "owned_by",
        "closed_on",
        "delta",
    ],
    "third-party-costs": [
        *PROJECT,
        "owned_by",
        "offered",
        "logged.past",
        "logged.future",
        "invoiced",
        "delta",
    ],
    "open-items": [
        "id",
        "code",
        "url",
        "title",
        "description",
        "type",
        "type_label",
        "status",
        "status_label",
        *PROJECT,
        "recurring_invoice",
        *CUSTOMER,
        "owned_by",
        "invoiced_on",
        "due_on",
        "closed_on",
        "service_period_from",
        "service_period_until",
        "total_excl_tax",
        "total",
        "third_party_costs",
        "postpone_reminders_until",
    ],
    "hours-per-customer": [*CUSTOMER, "total_hours"],
    "hours-per-type": ["total", "external", "internal", "user"],
    "green-hours": [
        "profitable",
        "overdrawn",
        "maintenance",
        "internal",
        "total",
        "percentage",
        "external_percentage",
        "user",
    ],
    "planning-vs-logbook": [*CUSTOMER, "planned", "logged", "diff", "allocation"],
    "logging": [
        "user",
        "logged_hours.count",
        "logged_hours.sum",
        "logged_hours.avg",
        "mean_logging_delay_hours",
        "logging",
        "logging_label",
        "insufficient_breaks.days",
        "insufficient_breaks.of",
        "insufficient_breaks.warning",
    ],
    "squeeze": [
        "employment_percentage",
        "absence_days",
        "gross_margin",
        "hours_in_range",
        "rate",
        "internal_hours",
        "external_hours",
        "total_hours",
        "external_percentage",
        "invoiced_per_external_hour",
        "expected_gross_margin",
        "delta",
        "user",
        "specialist_field",
        "hours_for_invoicing_in_range",
        "profitable_percentage",
        "expected_hourly_rate",
        "hours_rate_unknown",
    ],
}


@cli.group()
def reports():
    """Reports, some of them require features like in the web interface"""


@reports.command("key-data")
@click.option("--month", help="Month like 2026-09, defaults to the last month.")
@click.option("--json", "as_json", is_flag=True)
def key_data(month, as_json):
    """Key data of a month: Gross margin, green hours, deals etc."""
    data = request("GET", "reports/key-data/", params={"month": month} if month else {})
    if as_json:
        echo_json(data)
        return
    echo_fields(
        f"Key data {data['month']}",
        [
            ("Gross margin", format_amount(data["gross_margin"])),
            # Squeeze and deals require their features
            *(
                [("Squeeze gross margin", format_amount(data["squeeze_gross_margin"]))]
                if "squeeze_gross_margin" in data
                else []
            ),
            ("Full-time equivalents", format_number(data["full_time_equivalents"], 2)),
            ("Green hours", format_percentage(data["green_hours_percentage"])),
            (
                "Open invoices excl. tax",
                format_amount(data["open_invoices_total_excl_tax"]),
            ),
            (
                "Canceled invoices",
                format_amount(data["canceled_invoices_total_excl_tax"]),
            ),
            ("Accruals", format_amount(data["accruals"])),
        ],
    )
    table = make_table("Month", "Green hours>", "Canceled invoices>", title="Before")
    for row in data["previous_months"]:
        table.add_row(
            row["month"],
            format_percentage(row["green_hours_percentage"]),
            format_amount(row["canceled_invoices_total_excl_tax"]),
        )
    console.print(table)
    if "deals_funnel" not in data:
        return
    funnel = data["deals_funnel"]
    table = make_table("Deals", "Value>", title="Deals funnel")
    for label, key in [
        ("High probability, next 4 weeks", "high_probability_next_4_weeks"),
        ("High probability, next 12 weeks", "high_probability_next_12_weeks"),
        ("High probability, later", "high_probability_later"),
        ("Normal probability", "normal_probability"),
    ]:
        table.add_row(label, format_amount(funnel[key]))
    console.print(table)
    if data["accepted_deals"]:
        table = make_table("Closed on", "Title", "Customer", "Value>", title="Accepted")
        for deal in data["accepted_deals"]:
            table.add_row(
                deal["closed_on"],
                deal["title"],
                deal["customer"],
                format_amount(deal["value"]),
            )
        console.print(table)


@reports.command("cash-data")
@click.option(
    "--date",
    type=click.DateTime(formats=["%Y-%m-%d"]),
    help="Cutoff date, defaults to today.",
)
@click.option("--json", "as_json", is_flag=True)
def cash_data(date, as_json):
    """Cash data: Open invoices, planned invoicing, accruals etc.

    Planned invoicing, accepted offers and work which hasn't been invoiced
    are only available for the current week."""
    params = {"date": date.date().isoformat()} if date else {}
    data = request("GET", "reports/cash-data/", params=params)
    if as_json:
        echo_json(data)
        return
    open_invoices = data["open_invoices"]
    offers = data["accepted_offers_not_invoiced"] or {}
    work = data["work_not_invoiced"] or {}
    echo_fields(
        f"Cash data {data['date']} ({data['currency']})",
        [
            ("Open invoices excl. tax", format_amount(open_invoices["total_excl_tax"])),
            ("Open invoices incl. tax", format_amount(open_invoices["total_incl_tax"])),
            ("Overdue incl. tax", format_amount(open_invoices["overdue_incl_tax"])),
            ("Accruals", format_amount(data["accruals"])),
            ("Work not invoiced", format_amount(work.get("total_excl_tax"))),
            ("  beyond the offers", format_amount(work.get("beyond_offers_excl_tax"))),
            (
                "  in planned invoicing",
                format_amount(work.get("in_planned_invoicing_excl_tax")),
            ),
            (
                "Accepted offers not invoiced",
                format_amount(offers.get("total_excl_tax")),
            ),
            (
                "  not in planned invoicing (gross margin)",
                format_amount(offers.get("not_in_planned_invoicing_excl_tax")),
            ),
            (
                "Planned invoicing overdue",
                format_amount(data["planned_invoicing_overdue_excl_tax"]),
            ),
        ],
    )
    if data["planned_invoicing_by_month"]:
        table = make_table("Month", "Gross margin>", title="Planned invoicing")
        for row in data["planned_invoicing_by_month"]:
            table.add_row(row["month"], format_amount(row["amount_excl_tax"]))
        console.print(table)
    table = make_table(
        "Week", "Excl. tax>", "Incl. tax>", title="Receivables by due week"
    )
    for row in data["receivables_by_due_week"]:
        table.add_row(
            f"{row['iso_year']}-W{row['iso_week']:02d}",
            format_amount(row["amount_excl_tax"]),
            format_amount(row["amount_incl_tax"]),
        )
    console.print(table)


def _working_time_summary(data, *, as_csv):
    if as_csv:
        echo_csv(data["summary"])
        return
    for warning in data["warnings"]:
        click.secho(warning, fg="yellow", err=True)
    as_of = next((row["as_of"] for row in data["summary"] if row["as_of"]), None)
    table = make_table(
        "User",
        "Employment>",
        f"Balance {as_of}>" if as_of else "Balance>",
        "Vacation left>",
        "Vacation planned>",
        "Other absences planned>",
        "Notes",
    )
    for row in data["summary"]:
        notes = []
        if not row["is_active"]:
            notes.append("inactive")
        elif not row["vacation_planning_fine"]:
            notes.append("Vacation planning!")
        table.add_row(
            row["user"],
            format_percentage(row["percentage"]),
            format_hours(row["balance_as_of"])
            if row["balance_as_of"] is not None
            else "",
            format_days(row["vacation_days_left"]),
            format_days(row["vacation_days_planned"]),
            format_days(row["absences_planned"]),
            ", ".join(notes),
        )
    console.print(f"{data['year']}", style="bold")
    console.print(table)


@reports.command("working-time")
@click.option("--year", type=int, help="Defaults to the current year.")
@click.option(
    "--user",
    help="Short name, defaults to you. Others require the personnel"
    " administration feature.",
    shell_complete=complete_short_names,
)
@click.option(
    "--all",
    "all_",
    is_flag=True,
    help="Summary of everyone employed during the year: Balance, vacation and"
    " planned absences. Years before the previous one need the personnel"
    " administration feature.",
)
@click.option("--weekly", is_flag=True, help="Show the hours per week.")
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def working_time(year, user, all_, weekly, as_csv, as_json):
    """Annual working time: Target, logged hours, absences and balance

    The balance per week compares the working time to a target based on the
    working time per day, the employment and the holidays."""
    params = {
        "year": year,
        "user": user,
        "all": format_bool(all_) if all_ else None,
        "weekly": format_bool(weekly) if weekly else None,
    }
    data = request(
        "GET",
        "reports/working-time/",
        params={key: value for key, value in params.items() if value},
    )
    if all_ and not as_json:
        _working_time_summary(data, as_csv=as_csv)
        return
    if as_csv:
        echo_csv([
            {"user": row["user"]} | entry
            for row in data["users"]
            for entry in (row["weeks"] if weekly else row["months"])
        ])
        return
    if as_json:
        echo_json(data)
        return
    for warning in data["warnings"]:
        click.secho(warning, fg="yellow", err=True)
    for row in data["users"]:
        console.print(f"{row['user']} {data['year']}", style="bold")
        totals = row["totals"]
        if weekly:
            table = make_table(
                "Week", "Target>", "Logged>", "Absences>", "Balance>", "Running>"
            )
            for week in row["weeks"]:
                table.add_row(
                    week["week"],
                    format_hours(week["target"]),
                    format_hours(week["hours"]),
                    format_hours(week["absences"]),
                    format_hours(week["delta"]),
                    format_hours(week["running_delta"]),
                )
            console.print(table)
            continue
        table = make_table(
            "Month",
            "Employment>",
            "Target>",
            "Logged>",
            "Absences>",
            "Working time>",
            "Balance>",
            "Running>",
            "Vacation days>",
            "Sick days>",
            show_footer=True,
        )
        for month in row["months"]:
            table.add_row(
                month["month"],
                format_percentage(month["percentage"]),
                format_hours(month["target"]),
                format_hours(month["hours"]),
                format_hours(month["absences_time"]),
                format_hours(month["working_time"]),
                format_hours(month["balance"]),
                format_hours(month["running_balance"]),
                format_days(month["vacation_days"]),
                format_days(month["sickness_days"]),
            )
        table.columns[0].footer = "Total"
        table.columns[1].footer = format_percentage(totals["percentage"])
        table.columns[2].footer = format_hours(totals["target"])
        table.columns[3].footer = format_hours(totals["hours"])
        table.columns[4].footer = format_hours(totals["absences_time"])
        table.columns[5].footer = format_hours(totals["working_time"])
        table.columns[6].footer = format_hours(totals["running_sum"])
        table.columns[8].footer = format_days(totals["absence_vacation"])
        table.columns[9].footer = format_days(totals["absence_sickness"])
        console.print(table)
        console.print(
            f"Vacation days: {format_days(totals['available_vacation_days'])} available,"
            f" {format_days(totals['vacation_days_taken'])} taken,"
            f" {format_days(totals['vacation_days_planned'])} planned,"
            f" {format_days(totals['vacation_days_left'])} left"
        )
        if row["as_of"]:
            console.print(
                f"Balance on {row['as_of']}: {format_hours(totals['balance_as_of'])}h",
                style="bold",
            )
        echo_section()


@reports.command("projected-gross-margin")
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def projected_gross_margin(as_csv, as_json):
    """Planned invoicing of open projects which hasn't been invoiced yet"""
    data = request("GET", "reports/projected-gross-margin/")
    if as_csv:
        echo_csv(
            data["projects"],
            COLUMNS["projected-gross-margin"]
            + [f"monthly.{month}" for month in data["monthly"]],
        )
        return
    if as_json:
        echo_json(data)
        return
    table = make_table("Month", "Gross margin>", show_footer=True)
    for month, value in data["monthly"].items():
        table.add_row(month, format_amount(value))
    table.columns[0].footer = "Total"
    table.columns[1].footer = format_amount(sum(map(float, data["monthly"].values())))
    console.print(table)
    table = make_table(
        "Code", "Title", "Owner", "Projected>", "Invoiced>", "Not invoiced>"
    )
    for row in data["projects"]:
        project = row["project"]
        table.add_row(
            link(project["code"], project["url"]),
            project["title"],
            row["owned_by"],
            format_amount(row["projected_total"]),
            format_amount(row["gross_margin"]),
            format_amount(row["not_invoiced"]),
        )
    console.print(table)


@reports.command("budget")
@click.option(
    "--date",
    type=click.DateTime(formats=["%Y-%m-%d"]),
    help="Cutoff date, defaults to today.",
)
@click.option("--owned-by", help="Short name.", shell_complete=complete_short_names)
@click.option("--inactive-owners", is_flag=True, help="Projects of inactive users.")
@click.option("--internal", is_flag=True, help="Internal projects only.")
@click.option(
    "--closed-during-last-year",
    is_flag=True,
    help="Projects closed during the last year instead of open ones.",
)
@click.option(
    "--filter",
    "filter_",
    type=click.Choice([
        "no-invoices",
        "maintenance",
        "old-projects",
        "no-projected-gross-margin",
    ]),
)
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def budget(
    date,
    owned_by,
    inactive_owners,
    internal,
    closed_during_last_year,
    filter_,
    as_csv,
    as_json,
):
    """Project budget statistics: Logged work compared to offers and invoices

    Delta is the logbook minus the invoiced amount and the budget transferred
    to the project (in minus out, only transfers with a target project),
    positive for work which hasn't been invoiced yet."""
    params = {
        "owned_by": owned_by,
        "internal": format_bool(internal) if internal else None,
        "inactive_owners": format_bool(inactive_owners) if inactive_owners else None,
        "closed_during_last_year": format_bool(closed_during_last_year)
        if closed_during_last_year
        else None,
        "filter": filter_,
    }
    if date:
        params["date"] = date.date().isoformat()
    data = request(
        "GET",
        "reports/budget/",
        params={key: value for key, value in params.items() if value},
    )
    if as_csv:
        echo_csv(data["projects"], COLUMNS["budget"])
        return
    if as_json:
        echo_json(data)
        return
    table = make_table(
        "Code",
        "Title",
        "Owner",
        "Offered h>",
        "Logged h>",
        "Logbook>",
        "Sold>",
        "Invoiced>",
        "Transferred>",
        "Delta>",
        "Projected>",
        show_footer=True,
    )
    for row in data["projects"]:
        project = row["project"]
        table.add_row(
            link(project["code"], project["url"]),
            project["title"],
            row["owned_by"],
            format_hours(row["service_hours"]),
            format_hours(row["hours"]),
            format_amount(row["logbook"]),
            format_amount(row["sold"]),
            format_amount(row["invoiced"]),
            format_amount(row["transferred"]),
            format_amount(row["delta"]),
            format_amount(row["projected_gross_margin"]),
        )
    overall = data["overall"]
    table.columns[0].footer = "Total"
    for index, key, fmt in [
        (3, "service_hours", format_hours),
        (4, "hours", format_hours),
        (5, "logbook", format_amount),
        (6, "sold", format_amount),
        (7, "invoiced", format_amount),
        (8, "transferred", format_amount),
        (10, "projected_gross_margin", format_amount),
    ]:
        table.columns[index].footer = fmt(overall[key])
    console.print(table)
    console.print(
        f"Not invoiced yet: {format_amount(overall['delta_positive'])},"
        f" accruals: {format_amount(overall['delta_negative'])}"
    )


@reports.command("third-party-costs")
@click.option(
    "--include-closed-this-year",
    is_flag=True,
    help="Also projects closed during the current year.",
)
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def third_party_costs(include_closed_this_year, as_csv, as_json):
    """Third party costs logged and invoiced per project

    Delta is positive for costs which haven't been invoiced yet."""
    data = request(
        "GET",
        "reports/third-party-costs/",
        params={"include_closed_this_year": format_bool(include_closed_this_year)}
        if include_closed_this_year
        else {},
    )
    if as_csv:
        echo_csv(data["projects"], COLUMNS["third-party-costs"])
        return
    if as_json:
        echo_json(data)
        return
    table = make_table(
        "Code",
        "Title",
        "Owner",
        "Offered>",
        "Logged>",
        "Logged (future)>",
        "Invoiced>",
        "Delta>",
        show_footer=True,
    )
    for row in data["projects"]:
        project = row["project"]
        table.add_row(
            link(project["code"], project["url"]),
            project["title"],
            row["owned_by"],
            format_amount(row["offered"]),
            format_amount(row["logged"]["past"]),
            format_amount(row["logged"]["future"]),
            format_amount(row["invoiced"]),
            format_amount(row["delta"]),
        )
    table.columns[0].footer = "Total"
    table.columns[3].footer = format_amount(data["total_offered"])
    table.columns[4].footer = format_amount(data["total_logged"]["past"])
    table.columns[5].footer = format_amount(data["total_logged"]["future"])
    table.columns[6].footer = format_amount(data["total_invoiced"])
    console.print(table)
    console.print(
        f"Not invoiced yet: {format_amount(data['total_not_invoiced'])},"
        f" invoiced too much: {format_amount(data['total_invoiced_too_much'])}"
    )


@reports.command("open-items")
@click.option(
    "--date",
    type=click.DateTime(formats=["%Y-%m-%d"]),
    help="Cutoff date, defaults to today.",
)
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def open_items(date, as_csv, as_json):
    """Invoices sent but not paid on the cutoff date"""
    data = request(
        "GET",
        "reports/open-items/",
        params={"date": date.date().isoformat()} if date else {},
    )
    if as_csv:
        echo_csv(data["invoices"], COLUMNS["open-items"])
        return
    if as_json:
        echo_json(data)
        return
    echo_invoice_list(data["invoices"])
    table = make_table("Due in the week of", "Total excl. tax>", "Total>")
    for week in data["weeks"]:
        table.add_row(
            week["week"],
            format_amount(week["total_excl_tax"]),
            format_amount(week["total"]),
        )
    console.print(table)
    console.print(
        f"Total excl. tax: {format_amount(data['total_excl_tax'])},"
        f" total: {format_amount(data['total'])}"
    )


for_invoicing_option = click.option(
    "--for-invoicing",
    is_flag=True,
    help="Hours for invoicing instead of the worked hours.",
)


@reports.command("hours-per-customer")
@period_options("defaults to this week")
@users_options
@for_invoicing_option
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def hours_per_customer(
    period, since, until, users, team, for_invoicing, as_csv, as_json
):
    """Logged hours per customer and user"""
    data = request(
        "GET",
        "reports/hours-per-customer/",
        params=period_params(period, since, until, users=users, team=team)
        | ({"hours": "invoicing"} if for_invoicing else {}),
    )
    if as_csv:
        echo_csv(
            data["customers"],
            COLUMNS["hours-per-customer"] + [f"users.{user}" for user in data["users"]],
        )
        return
    if as_json:
        echo_json(data)
        return
    echo_period(data)
    table = make_table(
        "Customer", "Total>", *(f"{user}>" for user in data["users"]), show_footer=True
    )
    for row in data["customers"]:
        table.add_row(
            link(row["customer"]["name"], row["customer"]["url"]),
            format_hours(row["total_hours"]),
            *(format_hours(row["users"].get(user)) for user in data["users"]),
        )
    table.columns[0].footer = "Total"
    table.columns[1].footer = format_hours(data["total_hours"])
    for index, hours in enumerate(data["users"].values(), 2):
        table.columns[index].footer = format_hours(hours)
    console.print(table)


def _hours_by_type(types):
    """Different internal types may have the same name"""
    hours = defaultdict(Decimal)
    for type in types:
        hours[type["type"]] += Decimal(type["hours"])
    return hours


@reports.command("hours-per-type")
@period_options("defaults to this week")
@users_options
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def hours_per_type(period, since, until, users, team, as_csv, as_json):
    """Logged hours per user, external and per internal type

    Shows the percentage reached and expected (in parentheses)."""
    data = request(
        "GET",
        "reports/hours-per-type/",
        params=period_params(period, since, until, users=users, team=team),
    )
    if as_csv:
        echo_csv(
            [row | {"types": _hours_by_type(row["types"])} for row in data["users"]],
            COLUMNS["hours-per-type"],
        )
        return
    if as_json:
        echo_json(data)
        return
    echo_period(data)
    types = (
        [type["type"] for type in data["users"][0]["types"]] if data["users"] else []
    )
    table = make_table(
        "User",
        "Total>",
        *(f"{type}>" for type in types),
        show_footer=bool(data["users"]),
    )

    def cells(row):
        return [
            format_hours(row["total"]),
            *(
                f"{format_hours(type['hours'])} {format_percentage(type['reached_percentage'])}"
                f" ({format_percentage(type['expected_percentage'])})"
                for type in row["types"]
            ),
        ]

    for row in data["users"]:
        table.add_row(row["user"], *cells(row))
    if data["users"]:
        # The expected percentages are the users' weighted with their hours
        table.columns[0].footer = "Total"
        for index, value in enumerate(cells(data["total"]), 1):
            table.columns[index].footer = value
    console.print(table)


@reports.command("green-hours")
@period_options("defaults to this week")
@users_options
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def green_hours(period, since, until, users, team, as_csv, as_json):
    """Profitable, overdrawn, maintenance and internal hours per user

    Green hours are profitable and maintenance hours."""
    data = request(
        "GET",
        "reports/green-hours/",
        params=period_params(period, since, until, users=users, team=team),
    )
    if as_csv:
        echo_csv(data["users"], COLUMNS["green-hours"])
        return
    if as_json:
        echo_json(data)
        return
    echo_period(data)
    table = make_table(
        "User",
        "Profitable>",
        "Overdrawn>",
        "Maintenance>",
        "Internal>",
        "Total>",
        "Green>",
        show_footer=True,
    )

    def cells(row):
        return [
            format_hours(row["profitable"]),
            format_hours(row["overdrawn"]),
            format_hours(row["maintenance"]),
            format_hours(row["internal"]),
            format_hours(row["total"]),
            format_percentage(row["percentage"]),
        ]

    for row in data["users"]:
        table.add_row(row["user"], *cells(row))
    if data["total"]:
        table.columns[0].footer = "Total"
        for index, value in enumerate(cells(data["total"]), 1):
            table.columns[index].footer = value
    console.print(table)


@reports.command("planning-vs-logbook")
@period_options("defaults to this week")
@users_options
@for_invoicing_option
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def planning_vs_logbook(
    period, since, until, users, team, for_invoicing, as_csv, as_json
):
    """Planned and logged hours per customer

    The allocation is the customer's share of the logged hours relative to
    its share of the planned hours."""
    data = request(
        "GET",
        "reports/planning-vs-logbook/",
        params=period_params(period, since, until, users=users, team=team)
        | ({"hours": "invoicing"} if for_invoicing else {}),
    )
    if as_csv:
        echo_csv(
            [without(row, "weeks") for row in data["customers"]],
            COLUMNS["planning-vs-logbook"],
        )
        return
    if as_json:
        echo_json(data)
        return
    echo_period(data)
    table = make_table(
        "Customer", "Planned>", "Logged>", "Diff>", "Allocation>", show_footer=True
    )
    for row in data["customers"]:
        table.add_row(
            link(row["customer"]["name"], row["customer"]["url"]),
            format_hours(row["planned"]),
            format_hours(row["logged"]),
            format_hours(row["diff"]),
            format_percentage(row["allocation"]),
        )
    table.columns[0].footer = "Total"
    table.columns[1].footer = format_hours(data["planned"])
    table.columns[2].footer = format_hours(data["logged"])
    table.columns[3].footer = format_hours(data["diff"])
    # The shares of everything, like in the web interface
    table.columns[4].footer = "100%"
    console.print(table)
    if data["logged_percentage"] is not None:
        console.print(
            f"Logged of planned: {format_percentage(data['logged_percentage'])}"
        )


@reports.command("logging")
@period_options("defaults to this week")
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def logging_report(period, since, until, as_csv, as_json):
    """How and when users log their hours, and insufficient breaks"""
    data = request(
        "GET", "reports/logging/", params=period_params(period, since, until)
    )
    if as_csv:
        echo_csv(data["users"], COLUMNS["logging"])
        return
    if as_json:
        echo_json(data)
        return
    echo_period(data)
    table = make_table(
        "User",
        "Entries>",
        "Hours>",
        "Per entry>",
        "Delay>",
        "Logging",
        "Breaks too short>",
    )
    for row in data["users"]:
        breaks = row["insufficient_breaks"]
        table.add_row(
            row["user"],
            str(row["logged_hours"]["count"]),
            format_hours(row["logged_hours"]["sum"]),
            format_hours(row["logged_hours"]["avg"]),
            f"{format_number(row['mean_logging_delay_hours'], 0)}h",
            row["logging_label"],
            # Not everyone is reminded of breaks
            f"{len(breaks['days'])}/{breaks['of']} days" if breaks else "",
            style="red" if breaks and breaks["warning"] else None,
        )
    console.print(table)


@reports.command("squeeze")
@period_options("defaults to the last month")
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def squeeze(period, since, until, as_csv, as_json):
    """Productivity, requires the productivity feature"""
    data = request(
        "GET", "reports/squeeze/", params=period_params(period, since, until)
    )
    if as_csv:
        echo_csv(
            [without(row, "projects") for row in data["users"]], COLUMNS["squeeze"]
        )
        return
    if as_json:
        echo_json(data)
        return
    echo_period(data)
    if data["may_be_incomplete"]:
        click.secho(
            "Invoices for the selected period may not be complete yet.",
            fg="yellow",
            err=True,
        )
    table = make_table(
        "User",
        "Hours>",
        "Gross margin>",
        "Rate>",
        "Expected>",
        "Delta>",
        "External>",
        show_footer=True,
    )

    def cells(row):
        return [
            format_hours(row["hours_in_range"]),
            format_amount(row["gross_margin"]),
            format_amount(row["rate"]),
            format_amount(row["expected_gross_margin"]),
            format_amount(row["delta"]),
            format_percentage(row["external_percentage"]),
        ]

    for row in data["users"]:
        table.add_row(row["user"], *cells(row))
    table.columns[0].footer = "Total"
    for index, value in enumerate(cells(data["totals"]), 1):
        table.columns[index].footer = value
    console.print(table)
    table = make_table("Code", "Title", "Hours>", "Gross margin>", "Rate>", "Users")
    for row in data["projects"]:
        project = row["project"]
        table.add_row(
            link(project["code"], project["url"]),
            project["title"],
            format_hours(row["hours_in_range"]),
            format_amount(row["gross_margin_in_range"]),
            format_amount(row["rate"]),
            ", ".join(row["users"]),
        )
    console.print(table)
    outreach = data["outreach"]
    if outreach["internal_types"]:
        totals = outreach["totals"]
        echo_fields(
            "Outreach",
            [
                ("Outreach hours", format_hours(totals["hours"])),
                ("Accepted deals", format_amount(totals["deals"])),
                (
                    "Per hour",
                    format_amount(totals["deals_per_hour"])
                    if totals["deals_per_hour"] is not None
                    else "",
                ),
            ],
        )
