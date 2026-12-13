"""Deals"""

import datetime as dt

import click

from wb.core import (
    change_options,
    change_params,
    cli,
    complete_short_names,
    console,
    echo_actionable,
    echo_csv,
    echo_deleted,
    echo_fields,
    echo_json,
    echo_more,
    echo_period,
    format_amount,
    format_bool,
    ignore_warnings_option,
    link,
    make_table,
    page_options,
    page_params,
    period_options,
    period_params,
    request,
    terminate,
    text_or_stdin,
    users_options,
)


@cli.group(invoke_without_command=True)
@click.pass_context
def deals(ctx):
    """Look at and add to the sales pipeline

    Without a command, lists your deals which may need action."""
    if ctx.invoked_subcommand is None:
        echo_actionable("deals", "deals")


@deals.command("search")
@click.argument("query", nargs=-1)
@click.option(
    "--status", type=click.Choice(["open", "accepted", "declined"]), default="open"
)
@click.option("--customer", type=int, help="Organization ID.")
@click.option("--owned-by", help="Short name.", shell_complete=complete_short_names)
@click.option(
    "--contributor",
    help="Short name of someone contributing.",
    shell_complete=complete_short_names,
)
@period_options("filters the decision date (closed or expected)")
@page_options
@click.option("--csv", "as_csv", is_flag=True, help="One row per result.")
@click.option("--json", "as_json", is_flag=True)
def search_deals(
    query,
    status,
    customer,
    owned_by,
    contributor,
    period,
    since,
    until,
    limit,
    offset,
    as_csv,
    as_json,
):
    """Search deals, open deals by default"""
    params = {"q": " ".join(query), "status": status}
    if customer:
        params["customer"] = customer
    if owned_by:
        params["owned_by"] = owned_by
    if contributor:
        params["contributor"] = contributor
    params |= period_params(period, since, until)
    data = request("GET", "deals/", params=params | page_params(limit, offset))
    if as_csv:
        echo_csv(data["items"])
        echo_more(data, offset)
        return
    if as_json:
        echo_json(data)
        return
    table = make_table(
        "ID>",
        "Title",
        "Customer",
        "Owned by",
        "Probability",
        "Decision expected on",
        "Value>",
    )
    for deal in data["items"]:
        table.add_row(
            link(deal["id"], deal["url"]),
            deal["title"],
            link(deal["customer"]["name"], deal["customer"]["url"]),
            deal["owned_by"],
            deal["probability_label"],
            deal["decision_expected_on"] or "",
            deal["value"],
        )
    console.print(table)
    echo_more(data, offset, "deals")


@deals.command("show")
@click.argument("deal_id")
@click.option("--json", "as_json", is_flag=True)
def show_deal(deal_id, as_json):
    """Show a deal, by ID or code (00042)"""
    data = request("GET", f"deals/{deal_id}/")
    echo_json(data) if as_json else _echo_deal(data)


@deals.command("delete")
@click.argument("deal_id")
@change_options()
def delete_deal(deal_id, ignore_warnings, dry_run, as_json):
    """Delete a deal, by ID or code, e.g. a duplicate

    Deals which have been lost are declined instead (`wb deals close`), so
    that the reports keep them. Linked offers and projects stay. Deleting
    accepted deals warns, they count in the reports."""
    data = request(
        "DELETE",
        f"deals/{deal_id}/",
        params=change_params(dry_run, ignore_warnings),
    )
    echo_deleted(data, _echo_deal, what=data["code"], dry_run=dry_run, as_json=as_json)


def _key_values(values, option):
    """Parse ``KEY=VALUE`` options into a dict"""
    result = {}
    for pair in values:
        key, sep, value = pair.partition("=")
        if not sep:
            terminate(f"{option} expects KEY=VALUE, got {pair!r}.")
        result[key.strip()] = value.strip()
    return result


def _echo_saved_deal(data, *, dry_run, as_json):
    if as_json:
        echo_json(data)
        return
    _echo_deal(data)
    if dry_run:
        console.print("Dry run, nothing has been saved.")


def _int_or_none(value, option):
    if not value.strip():
        return None
    try:
        return int(value)
    except ValueError:
        terminate(f"{option} expects an ID or an empty string, got {value!r}.")


def _date_or_none(value, option):
    if not value.strip():
        return None
    try:
        return dt.date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        terminate(f"{option} expects YYYY-MM-DD or an empty string, got {value!r}.")


@deals.command("update")
@click.argument("deal_id", type=int)
@click.option("--title")
@click.option("--description", help="The text, or - to read it from stdin.")
@click.option("--customer", type=int, help="Organization ID.")
@click.option("--contact", help="Person ID; an empty string removes the contact.")
@click.option(
    "--project",
    help="ID or code of the project the deal sells work on; an empty string"
    " removes it.",
)
@click.option("--probability", type=click.Choice(["low", "normal", "high"]))
@click.option(
    "--decision-expected-on",
    help="YYYY-MM-DD, required for a high probability; an empty string removes it.",
)
@click.option(
    "--value",
    "values",
    multiple=True,
    help="TYPE=AMOUNT by the title of the value type (see `wb deals"
    " value-types`), e.g. Design=5000; TYPE= removes the value.",
)
@click.option(
    "--attribute",
    "attributes",
    multiple=True,
    help="GROUP=ATTRIBUTE by their titles, see `wb deals attributes`.",
)
@click.option(
    "--owned-by",
    help="Short name, the new owner takes over the old owner's contribution"
    " (unless --contribution changes either of them).",
    shell_complete=complete_short_names,
)
@click.option(
    "--contribution",
    "contributions",
    multiple=True,
    help="SHORT_NAME=WEIGHT: 100 main driving force, 50 contributing force,"
    " 0 removes the contribution.",
)
@change_options()
def update_deal(
    deal_id,
    title,
    description,
    customer,
    contact,
    project,
    probability,
    decision_expected_on,
    values,
    attributes,
    owned_by,
    contributions,
    ignore_warnings,
    dry_run,
    as_json,
):
    """Change a deal, only the given fields

    Close or reopen deals with `wb deals close` and `wb deals reopen`."""
    data = {
        key: value
        for key, value in [
            ("title", title),
            ("description", text_or_stdin(description)),
            ("customer", customer),
            ("probability", probability),
            ("owned_by", owned_by),
        ]
        if value is not None
    }
    if contact is not None:
        data["contact"] = _int_or_none(contact, "--contact")
    if project is not None:
        data["project"] = project.strip() or None
    if decision_expected_on is not None:
        data["decision_expected_on"] = _date_or_none(
            decision_expected_on, "--decision-expected-on"
        )
    if values:
        data["values"] = {
            key: value or None for key, value in _key_values(values, "--value").items()
        }
    if attributes:
        data["attributes"] = _key_values(attributes, "--attribute")
    if contributions:
        data["contributions"] = {}
        for key, value in _key_values(contributions, "--contribution").items():
            if value not in {"0", "50", "100"}:
                terminate(
                    f"--contribution expects a weight of 0, 50 or 100, got {value!r}."
                )
            data["contributions"][key] = int(value)
    if not data:
        terminate("Nothing to change.")
    data = request(
        "PATCH",
        f"deals/{deal_id}/",
        params=change_params(dry_run, ignore_warnings),
        json=data,
    )
    _echo_saved_deal(data, dry_run=dry_run, as_json=as_json)


@deals.command("close")
@click.argument("deal_id", type=int)
@click.argument("status", type=click.Choice(["accepted", "declined"]))
@click.option(
    "--closing-type",
    required=True,
    help="Title of the award of contract or the reason for losing, see `wb"
    " deals closing-types`.",
)
@click.option("--notice", default="", help="The text, or - to read it from stdin.")
@click.option(
    "--closed-on",
    type=click.DateTime(formats=["%Y-%m-%d"]),
    help="Defaults to today, or the date the deal has been closed on.",
)
@click.option(
    "--offer",
    "offers",
    multiple=True,
    help="ID or code of a related offer to accept or decline too, can be"
    " repeated. Defaults to"
    " those in preparation or offered; settled offers (e.g. before reopening"
    " the deal) only when given.",
)
@click.option("--keep-offers", is_flag=True, help="Leave the related offers alone.")
@click.option(
    "--delete-planned-work/--keep-planned-work",
    default=None,
    help="Required when declining offers with planned work.",
)
@ignore_warnings_option
@click.option("--dry-run", is_flag=True, help="Validate only.")
@click.option("--json", "as_json", is_flag=True)
def close_deal(
    deal_id,
    status,
    closing_type,
    notice,
    closed_on,
    offers,
    keep_offers,
    delete_planned_work,
    ignore_warnings,
    dry_run,
    as_json,
):
    """Accept or decline a deal and its related offers like in Workbench"""
    if offers and keep_offers:
        terminate("--offer and --keep-offers contradict each other.")
    data = {
        "status": status,
        "closing_type": closing_type,
        "closing_notice": text_or_stdin(notice),
        "delete_planned_work": delete_planned_work,
    }
    if closed_on:
        data["closed_on"] = closed_on.date().isoformat()
    if offers or keep_offers:
        data["offers"] = list(offers)
    data = request(
        "POST",
        f"deals/{deal_id}/status/",
        params={
            "dry_run": format_bool(dry_run),
            "ignore_warnings": list(ignore_warnings),
        },
        json=data,
    )
    _echo_saved_deal(data, dry_run=dry_run, as_json=as_json)


@deals.command("reopen")
@click.argument("deal_id", type=int)
@change_options()
def reopen_deal(deal_id, ignore_warnings, dry_run, as_json):
    """Open a closed deal again (accepted deals warn: past months of the
    accepted deals change)"""
    data = request(
        "POST",
        f"deals/{deal_id}/status/",
        params=change_params(dry_run, ignore_warnings),
        json={"status": "open"},
    )
    _echo_saved_deal(data, dry_run=dry_run, as_json=as_json)


@deals.command("closing-types")
@click.option("--json", "as_json", is_flag=True)
def list_closing_types(as_json):
    """List the closing types, `wb deals close --closing-type` takes their
    titles"""
    data = request("GET", "deals/closing-types/")
    if as_json:
        echo_json(data)
        return
    table = make_table("ID>", "Title", "For")
    for row in data:
        table.add_row(
            str(row["id"]),
            row["title"],
            "accepted" if row["represents_a_win"] else "declined",
        )
    console.print(table)


@deals.command("value-types")
@click.option("--json", "as_json", is_flag=True)
def list_value_types(as_json):
    """List the value types of deals, `--value` takes their titles"""
    data = request("GET", "deals/value-types/")
    if as_json:
        echo_json(data)
        return
    table = make_table("ID>", "Title")
    for row in data:
        table.add_row(str(row["id"]), row["title"])
    console.print(table)


@deals.command("attributes")
@click.option("--json", "as_json", is_flag=True)
def list_attributes(as_json):
    """List the attribute groups of deals and their attributes, `--attribute`
    takes their titles"""
    data = request("GET", "deals/attributes/")
    if as_json:
        echo_json(data)
        return
    table = make_table("Group", "Required", "Attributes")
    for group in data:
        table.add_row(
            group["title"],
            "yes" if group["is_required"] else "",
            ", ".join(attribute["title"] for attribute in group["attributes"]),
        )
    console.print(table)


@deals.group("offers")
def deal_offers():
    """Link offers to deals and unlink them

    Offers are given by ID or code (e.g. 2026-0179-o02), like `wb deals show`
    prints them."""


@deal_offers.command("add")
@click.argument("deal_id", type=int)
@click.argument("offers", nargs=-1, required=True)
@ignore_warnings_option
@click.option("--dry-run", is_flag=True, help="Validate only.")
@click.option("--json", "as_json", is_flag=True)
def add_deal_offers(deal_id, offers, ignore_warnings, dry_run, as_json):
    """Link offers to an open or accepted deal

    Only offers in preparation, service groups and offered offers can be
    linked to open deals; closing the deal accepts or declines them.
    Accepted deals take all offers which haven't been declined (nothing
    changes), e.g. the detailed offer of the contract the deal sums up, so
    that the accepted deals report doesn't count them twice. Offers of other
    customers' projects are a warning (other-customer), e.g. of the end
    client when the deal is with an agency."""
    data = request(
        "POST",
        f"deals/{deal_id}/offers/",
        params={
            "dry_run": format_bool(dry_run),
            "ignore_warnings": list(ignore_warnings),
        },
        json={"offers": list(offers)},
    )
    _echo_saved_deal(data, dry_run=dry_run, as_json=as_json)


@deal_offers.command("remove")
@click.argument("deal_id", type=int)
@click.argument("offers", nargs=-1, required=True)
@change_options()
def remove_deal_offers(deal_id, offers, ignore_warnings, dry_run, as_json):
    """Unlink offers from an open deal

    Unlinking accepted offers warns (offers-count-on-own): the accepted
    deals report counts them on their own again."""
    data = request(
        "POST",
        f"deals/{deal_id}/offers/remove/",
        params=change_params(dry_run, ignore_warnings),
        json={"offers": list(offers)},
    )
    _echo_saved_deal(data, dry_run=dry_run, as_json=as_json)


@deals.group("projects")
def deal_projects():
    """Link projects to deals and unlink them

    For work sold without offer, e.g. maintenance: `wb deals stats` counts
    the invoices of maintenance projects without deal on their own, linked
    projects are covered by their deal. Projects are given by ID or code."""


@deal_projects.command("add")
@click.argument("deal_id", type=int)
@click.argument("projects", nargs=-1, required=True)
@ignore_warnings_option
@click.option("--dry-run", is_flag=True, help="Validate only.")
@click.option("--json", "as_json", is_flag=True)
def add_deal_projects(deal_id, projects, ignore_warnings, dry_run, as_json):
    """Link projects to an open or accepted deal

    Nothing else changes. Internal projects are rejected, projects of other
    customers are a warning (other-customer)."""
    data = request(
        "POST",
        f"deals/{deal_id}/projects/",
        params={
            "dry_run": format_bool(dry_run),
            "ignore_warnings": list(ignore_warnings),
        },
        json={"projects": list(projects)},
    )
    _echo_saved_deal(data, dry_run=dry_run, as_json=as_json)


@deal_projects.command("remove")
@click.argument("deal_id", type=int)
@click.argument("projects", nargs=-1, required=True)
@change_options()
def remove_deal_projects(deal_id, projects, ignore_warnings, dry_run, as_json):
    """Unlink projects from an open or accepted deal

    Accepted deals warn (deal-accepted): the projects' accepted offers or
    invoiced maintenance count on their own again, also in past months."""
    data = request(
        "POST",
        f"deals/{deal_id}/projects/remove/",
        params=change_params(dry_run, ignore_warnings),
        json={"projects": list(projects)},
    )
    _echo_saved_deal(data, dry_run=dry_run, as_json=as_json)


@deals.command("stats")
@period_options("defaults to this week")
@users_options
@click.option("--csv", "as_csv", is_flag=True, help="The rows of the main table.")
@click.option("--json", "as_json", is_flag=True)
def deal_stats(period, since, until, users, team, as_csv, as_json):
    """Deals accepted and declined in a period

    Users filter the deals' owners; accepted deals are split between users
    by their contributions. Accepted offers without deal count towards the
    totals, attributed to their owners, and so does the invoiced work on
    maintenance projects without deal and accepted offer, attributed to the
    project owners."""
    data = request(
        "GET",
        "deals/stats/",
        params=period_params(period, since, until, users=users, team=team),
    )
    if as_csv:
        echo_csv(
            [deal | {"status": "accepted"} for deal in data["accepted"]["deals"]]
            + [deal | {"status": "declined"} for deal in data["declined"]["deals"]]
        )
        return
    if as_json:
        echo_json(data)
        return
    echo_period(data)
    accepted = data["accepted"]
    console.print(
        f"Accepted: {accepted['count']} deals, {format_amount(accepted['sum'])}"
        + (
            f" (target {format_amount(accepted['target'])})"
            if float(accepted["target"])
            else ""
        )
    )
    maintenance = accepted.get("maintenance_without_deal", [])
    if accepted["deals"] or accepted["offers_without_deal"] or maintenance:
        table = make_table("Value type", "Accepted>", "Target>")
        for row in accepted["by_value_type"]:
            table.add_row(
                row["type"], format_amount(row["sum"]), format_amount(row["target"])
            )
        console.print(table)
        table = make_table("User", "Deals>", "Accepted>")
        for row in accepted["by_user"]:
            table.add_row(row["user"], str(row["count"]), format_amount(row["sum"]))
        console.print(table)
        table = make_table(
            "ID>",
            "Code",
            "Title",
            "Customer",
            "Owner",
            "Closed on",
            "Value>",
            title="Accepted",
        )
        for deal in accepted["deals"]:
            table.add_row(
                link(deal["id"], deal["url"]),
                link(deal["code"], deal["url"]),
                deal["title"],
                link(deal["customer"]["name"], deal["customer"]["url"]),
                deal["owned_by"],
                deal["closed_on"],
                format_amount(deal["value"]),
            )
        console.print(table)
    if accepted["offers_without_deal"]:
        table = make_table(
            "ID>",
            "Code",
            "Title",
            "Project",
            "Owner",
            "Closed on",
            "Total>",
            title="Accepted offers without deal",
        )
        for offer in accepted["offers_without_deal"]:
            table.add_row(
                link(offer["id"], offer["url"]),
                link(offer["code"], offer["url"]),
                offer["title"],
                link(offer["project"]["code"], offer["project"]["url"]),
                offer["owned_by"],
                offer["closed_on"],
                format_amount(offer.get("gross_margin") or offer["total_excl_tax"]),
            )
        console.print(table)
    if maintenance:
        table = make_table(
            "Project",
            "Title",
            "Owner",
            "Gross margin>",
            title="Maintenance without deal",
        )
        for row in maintenance:
            project = row["project"]
            table.add_row(
                link(project["code"], project["url"]),
                project["title"],
                row["owned_by"],
                format_amount(row["gross_margin"]),
            )
        console.print(table)
    declined = data["declined"]
    console.print(
        f"Declined: {declined['count']} deals, {format_amount(declined['sum'])}"
    )
    if declined["deals"]:
        table = make_table(
            "ID>",
            "Code",
            "Title",
            "Customer",
            "Closing type",
            "Value>",
            title="Declined",
        )
        for deal in declined["deals"]:
            table.add_row(
                link(deal["id"], deal["url"]),
                link(deal["code"], deal["url"]),
                deal["title"],
                link(deal["customer"]["name"], deal["customer"]["url"]),
                deal["closing_type"],
                format_amount(deal["value"]),
            )
        console.print(table)


@deals.command("history")
@period_options("defaults to this week")
@users_options
@click.option("--json", "as_json", is_flag=True)
def deal_history(period, since, until, users, team, as_json):
    """Changes of deals in a period, users filter who made them"""
    data = request(
        "GET",
        "deals/history/",
        params=period_params(period, since, until, users=users, team=team),
    )
    if as_json:
        echo_json(data)
        return
    echo_period(data)
    for change in data["changes"]:
        deal = change["deal"]
        console.print(
            link(f"{deal['code']} {deal['title']}", deal["url"])
            if deal
            else "(deleted deal)",
            style="bold",
        )
        console.print(
            f"{change['created_at'][:16].replace('T', ' ')}, {change['user']}",
            style="dim",
        )
        for text in change["changes"]:
            console.print(f"  {text}")


@deals.command("create")
@click.option("--title", required=True)
@click.option(
    "--customer", type=int, help="Organization ID, defaults to the contact's."
)
@click.option("--contact", type=int, help="Person ID.")
@click.option(
    "--project",
    help="ID or code of the project the deal sells work on: from 2027 its"
    " accepted offers count where they exceed its accepted deals.",
)
@click.option(
    "--probability", type=click.Choice(["low", "normal", "high"]), required=True
)
@click.option(
    "--decision-expected-on",
    type=click.DateTime(formats=["%Y-%m-%d"]),
    help="Required for a high probability.",
)
@click.option(
    "--value",
    "values",
    multiple=True,
    help="TYPE=AMOUNT by the title of the value type (see `wb deals"
    " value-types`), e.g. Design=5000.",
)
@click.option(
    "--attribute",
    "attributes",
    multiple=True,
    help="GROUP=ATTRIBUTE by their titles, see `wb deals attributes`.",
)
@click.option(
    "--owned-by",
    help="Short name, defaults to you.",
    shell_complete=complete_short_names,
)
@click.option("--description", default="")
@ignore_warnings_option
@click.option("--dry-run", is_flag=True, help="Validate only.")
@click.option("--json", "as_json", is_flag=True)
def create_deal(
    title,
    customer,
    contact,
    project,
    probability,
    decision_expected_on,
    values,
    attributes,
    owned_by,
    description,
    ignore_warnings,
    dry_run,
    as_json,
):
    """Create a deal, its owner (you by default) is its main driving force

    Find the customer and the contact with `wb contacts search`. Unknown
    value types and attributes are rejected with a list of the choices."""
    data = request(
        "POST",
        "deals/",
        params={
            "dry_run": format_bool(dry_run),
            "ignore_warnings": list(ignore_warnings),
        },
        json={
            "title": title,
            "description": description,
            "customer": customer,
            "contact": contact,
            "project": project,
            "owned_by": owned_by,
            "probability": probability,
            "decision_expected_on": decision_expected_on.date().isoformat()
            if decision_expected_on
            else None,
            "values": _key_values(values, "--value"),
            "attributes": _key_values(attributes, "--attribute"),
        },
    )
    _echo_saved_deal(data, dry_run=dry_run, as_json=as_json)


def _echo_deal(data):
    echo_fields(
        f"{data['code'] or '(new deal)'} {data['title']}",
        [
            ("ID", data["id"]),
            ("Customer", link(data["customer"]["name"], data["customer"]["url"])),
            (
                "Contact",
                link(data["contact"]["full_name"], data["contact"]["url"])
                if data.get("contact")
                else None,
            ),
            (
                "Project",
                link(
                    f"{data['project']['code']} {data['project']['title']}",
                    data["project"]["url"],
                )
                if data.get("project")
                else None,
            ),
            ("Owned by", data["owned_by"]),
            (
                "Contributions",
                ", ".join(
                    f"{row['user']} ({row['weight']})" for row in data["contributions"]
                ),
            ),
            ("Status", data["status_label"]),
            ("Probability", data["probability_label"]),
            ("Decision expected on", data["decision_expected_on"]),
            ("Closed on", data["closed_on"]),
            ("Closing type", data["closing_type"]),
            (
                "Attributes",
                ", ".join(
                    f"{group}={attribute}"
                    for group, attribute in data.get("attributes", {}).items()
                ),
            ),
            (
                "Related offers",
                ", ".join(
                    f"{offer['code']} (ID {offer['id']}, {offer['status']})"
                    for offer in data["related_offers"]
                ),
            ),
            (
                "Related projects",
                ", ".join(
                    f"{project['code']} {project['title']}"
                    for project in data.get("related_projects", [])
                ),
            ),
            ("URL", data["url"]),
        ],
        url=data["url"],
    )
    table = make_table("Value type", "Value>", show_footer=True)
    for value in data["values"]:
        table.add_row(value["type"], value["value"])
    table.columns[0].footer = "Total"
    table.columns[1].footer = data["value"]
    console.print(table)
    for text in (data["description"], data["closing_notice"]):
        if text:
            console.print(text)
