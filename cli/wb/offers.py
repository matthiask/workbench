"""Offers and their services"""

import datetime as dt
from pathlib import Path

import click

from wb import core
from wb.core import (
    NUMBER,
    announce_installation,
    change_options,
    change_params,
    cli,
    complete_short_names,
    current_installation,
    download,
    echo_actionable,
    echo_csv,
    echo_deleted,
    echo_json,
    echo_more,
    echo_offer,
    echo_offer_list,
    format_bool,
    format_error,
    ignore_warnings_option,
    load,
    page_options,
    page_params,
    period_options,
    period_params,
    read_config,
    request,
    terminate,
    text_or_stdin,
    write_config,
)


@cli.group(invoke_without_command=True)
@click.pass_context
def offers(ctx):
    """Create and update offers

    Without a command, lists your offers which may need action."""
    if ctx.invoked_subcommand is None:
        echo_actionable("offers", "controlling")


@offers.command()
@click.argument("project_id", type=int)
def context(project_id):
    """Print the project, its offers, service types and the offer schema

    Feed this to an LLM together with the specification of the offer."""
    echo_json(request("GET", f"projects/{project_id}/offers/context/"))


@offers.command()
@click.option(
    "--set",
    "path",
    type=click.Path(path_type=Path),
    help="Use this file for the current installation.",
)
@click.option("--clear", is_flag=True, help="Stop using a file.")
def guidelines(path, clear):
    """Print the private offer guidelines of the current installation

    Guidelines (rules, benchmarks from past projects) often contain
    confidential figures, so they are kept in a file of your own instead of
    in Workbench. Configure it once with --set PATH."""
    url = current_installation()
    announce_installation(url)
    if path or clear:
        config = read_config()
        if url not in config["installations"]:
            terminate("Not configured yet. Run `wb login URL` first.")
        installation = config["installations"][url]
        if clear:
            installation.pop("offer_guidelines", None)
        else:
            path = path.expanduser().resolve()
            if not path.is_file():
                terminate(f"{path} does not exist.")
            installation["offer_guidelines"] = str(path)
        write_config(config)
        click.echo(f"Saved {core.CONFIG}", err=True)
        return
    configured = read_config()["installations"].get(url, {}).get("offer_guidelines")
    if not configured:
        click.echo(
            f"No offer guidelines configured for {url}."
            " Use `wb offers guidelines --set PATH` to add your own.",
            err=True,
        )
        return
    if not Path(configured).is_file():
        terminate(f"{configured} does not exist.")
    click.echo(f"Offer guidelines for {url} from {configured}", err=True)
    click.echo(Path(configured).read_text(encoding="utf-8"), nl=False)


@offers.command("search")
@click.argument("query", nargs=-1)
@click.option(
    "--status",
    type=click.Choice([
        "in_preparation",
        "service_group",
        "offered",
        "accepted",
        "declined",
        "discarded",
    ]),
)
@click.option("--project", type=int, help="Project ID.")
@click.option("--customer", type=int, help="Organization ID.")
@click.option("--owned-by", help="Short name.", shell_complete=complete_short_names)
@click.option("--external-reference", help="Exact match of one of the URLs.")
@click.option(
    "--without-deal",
    is_flag=True,
    help="Only offers whose project has no open or accepted deal, not"
    " internal; accepted ones count in full in `wb deals stats`.",
)
@period_options("filters the offer date")
@page_options
@click.option("--csv", "as_csv", is_flag=True, help="One row per result.")
@click.option("--json", "as_json", is_flag=True)
def search_offers(
    query,
    status,
    project,
    customer,
    owned_by,
    external_reference,
    without_deal,
    period,
    since,
    until,
    limit,
    offset,
    as_csv,
    as_json,
):
    """Search offers, newest first"""
    params = {"q": " ".join(query)}
    if status:
        params["status"] = status
    if project is not None:
        params["project"] = project
    if customer is not None:
        params["customer"] = customer
    if owned_by:
        params["owned_by"] = owned_by
    if external_reference:
        params["external_reference"] = external_reference
    if without_deal:
        params["without_deal"] = "true"
    params |= period_params(period, since, until)
    data = request("GET", "offers/", params=params | page_params(limit, offset))
    if as_csv:
        echo_csv(data["items"])
        echo_more(data, offset)
        return
    if as_json:
        echo_json(data)
        return
    echo_offer_list(data["items"])
    echo_more(data, offset, "offers")


@offers.command()
@click.argument("offer_id")
@click.option("--json", "as_json", is_flag=True)
def show(offer_id, as_json):
    """Show an offer, by ID or code (2026-0042-o01)"""
    data = request("GET", f"offers/{offer_id}/")
    echo_json(data) if as_json else echo_offer(data)


@offers.command()
@click.argument("offer_id")
@click.option(
    "-o",
    "--output",
    type=click.Path(),
    help="File or directory, defaults to the offer's file name here.",
)
@click.option(
    "--signature-line",
    is_flag=True,
    help="Add a signature line for the customer's agreement.",
)
def pdf(offer_id, output, signature_line):
    """Save the PDF of an offer, by ID or code"""
    download(
        f"offers/{offer_id}/pdf/",
        output,
        params={"signature_line": format_bool(signature_line)},
    )


@offers.command()
@click.argument("project_id", type=int)
@click.argument("file", type=click.File("r"))
@click.option("--dry-run", is_flag=True, help="Validate and show totals only.")
@ignore_warnings_option
@click.option("--json", "as_json", is_flag=True)
def create(project_id, file, dry_run, ignore_warnings, as_json):
    """Create an offer in preparation from a YAML or JSON file

    Projects with a budget retainer warn (budget-retainer): the new offer is
    added to the retainer."""
    data = request(
        "POST",
        f"projects/{project_id}/offers/",
        params=change_params(dry_run, ignore_warnings),
        json=load(file),
    )
    _echo_changed_offer(data, dry_run=dry_run, as_json=as_json)


@offers.command()
@click.argument("offer_id")
@click.argument("file", type=click.File("r"))
@click.option("--dry-run", is_flag=True, help="Validate and show totals only.")
@click.option("--json", "as_json", is_flag=True)
def replace(offer_id, file, dry_run, as_json):
    """Replace an offer in preparation (ID or code) and all its services

    Use this for a new version of the whole offer; `wb offers update` and
    `wb services` change parts of it."""
    data = request(
        "PUT",
        f"offers/{offer_id}/",
        params={"dry_run": format_bool(dry_run)},
        json=load(file),
    )
    _echo_changed_offer(data, dry_run=dry_run, as_json=as_json)


def _echo_changed_offer(data, *, dry_run, as_json):
    if as_json:
        echo_json(data)
        return
    echo_offer(data)
    for warning in data["warnings"]:
        click.secho(f"Warning: {format_error(warning)}", fg="yellow", err=True)
    if dry_run:
        click.secho("Dry run, nothing has been saved.", fg="yellow", err=True)


OFFER_STATUSES = [
    "in_preparation",
    "service_group",
    "offered",
    "accepted",
    "declined",
    "discarded",
]


def _date_or_empty(ctx, param, value):
    """A date, "" empties the field"""
    if not value:
        return value
    try:
        return dt.date.fromisoformat(value).isoformat()
    except ValueError:
        raise click.BadParameter('expected YYYY-MM-DD, or "" to empty it.') from None


def _date_option(name, help=None):
    return click.option(name, callback=_date_or_empty, metavar="YYYY-MM-DD", help=help)


@offers.command("update")
@click.argument("offer_id")
@click.option("--title")
@click.option("--description", help="The text, or - to read it from stdin.")
@click.option(
    "--status",
    type=click.Choice(OFFER_STATUSES),
    help="in_preparation puts sent or accepted offers back into preparation"
    " to revise them.",
)
@_date_option("--offered-on")
@_date_option("--valid-until")
@_date_option("--closed-on", help="Date of acceptance or decline.")
@_date_option("--work-completed-on", help='Stops logging on the services, "" resumes.')
@click.option("--postal-address", help="The text, or - to read it from stdin.")
@click.option(
    "--discount", type=NUMBER, help="Amount excl. tax, 0 removes the discount."
)
@click.option("--liable-to-vat/--not-liable-to-vat", default=None)
@click.option("--tax-rate", type=NUMBER, help="E.g. 8.1.")
@click.option("--show-service-details/--hide-service-details", default=None)
@click.option("--budget-retainer/--no-budget-retainer", default=None)
@click.option(
    "--delete-planned-work/--keep-planned-work",
    default=None,
    help="Required when declining or discarding an offer with planned work"
    " after this week.",
)
@click.option("--owned-by", help="Short name of an active user.")
@click.option(
    "--external-reference",
    multiple=True,
    help="URL, e.g. of an issue; repeat it for several. Replaces the existing"
    ' ones, "" removes them.',
)
@change_options()
def update_offer(
    offer_id,
    title,
    description,
    status,
    offered_on,
    valid_until,
    closed_on,
    work_completed_on,
    postal_address,
    discount,
    liable_to_vat,
    tax_rate,
    show_service_details,
    budget_retainer,
    delete_planned_work,
    owned_by,
    external_reference,
    ignore_warnings,
    dry_run,
    as_json,
):
    """Change an offer (ID or code) in any status, only the given fields

    Services of offers which have been sent stay as they were sent. To
    revise a sent or accepted offer, put it back into preparation with
    `--status in_preparation` (accepted offers: `--ignore-warning
    status-change-but-already-closed`), change it with `wb offers replace`
    or `wb services`, then send it again with `--status offered`."""
    data = {
        key: value
        for key, value in [
            ("title", title),
            ("description", text_or_stdin(description)),
            ("status", status),
            ("postal_address", text_or_stdin(postal_address)),
            ("discount", discount),
            ("liable_to_vat", liable_to_vat),
            ("tax_rate", tax_rate),
            ("show_service_details", show_service_details),
            ("is_budget_retainer", budget_retainer),
            ("delete_planned_work", delete_planned_work),
            ("owned_by", owned_by),
            (
                "external_reference",
                "\n".join(external_reference) if external_reference else None,
            ),
        ]
        if value is not None
    }
    for key, value in [
        ("offered_on", offered_on),
        ("valid_until", valid_until),
        ("closed_on", closed_on),
        ("work_completed_on", work_completed_on),
    ]:
        if value is not None:
            data[key] = value or None
    if not data:
        terminate("Nothing to change, see --help.")
    data = request(
        "PATCH",
        f"offers/{offer_id}/",
        params=change_params(dry_run, ignore_warnings),
        json=data,
    )
    _echo_changed_offer(data, dry_run=dry_run, as_json=as_json)


@offers.command("copy")
@click.argument("offer_id")
@click.option("--project", required=True, help="ID or code of an open project.")
@change_options()
def copy_offer(offer_id, project, ignore_warnings, dry_run, as_json):
    """Copy an offer (by ID or code) with its services to a project

    The copy is in preparation and belongs to you. Copying it to its own
    project is a warning (same-project)."""
    data = request(
        "POST",
        f"offers/{offer_id}/copy/",
        params=change_params(dry_run, ignore_warnings),
        json={"project": project},
    )
    _echo_changed_offer(data, dry_run=dry_run, as_json=as_json)


@offers.command("delete")
@click.argument("offer_id")
@click.option(
    "--delete-services",
    is_flag=True,
    help="Delete the services too, else they stay on the project without offer.",
)
@click.option(
    "--delete-planned-work",
    is_flag=True,
    help="Required if the offer has planned work, it is deleted too.",
)
@change_options(warnings=False)
def delete_offer(offer_id, delete_services, delete_planned_work, dry_run, as_json):
    """Delete an offer in preparation or a service group, by ID or code

    Sent offers are declined or discarded instead (`wb offers update ID
    --status declined`)."""
    data = request(
        "DELETE",
        f"offers/{offer_id}/",
        params=change_params(dry_run)
        | {
            "delete_services": format_bool(delete_services),
            "delete_planned_work": format_bool(delete_planned_work),
        },
    )
    echo_deleted(data, echo_offer, what=data["code"], dry_run=dry_run, as_json=as_json)


def _offer_codes(ctx, param, value):
    codes = {}
    for item in value:
        offer, sep, number = item.rpartition("=")
        if not sep or not offer or not (number.isascii() and number.isdigit()):
            raise click.BadParameter(f"expected OFFER=NUMBER, got {item!r}.")
        if offer in codes:
            raise click.BadParameter(f"{offer} is listed twice.")
        codes[offer] = int(number)
    return codes


@offers.command("renumber")
@click.argument("project_id", type=int)
@click.argument("codes", nargs=-1, required=True, callback=_offer_codes)
@change_options(warnings=False)
def renumber_offers(project_id, codes, dry_run, as_json):
    """Renumber the offers of a project, e.g. to order them

    CODES are OFFER=NUMBER with the offer's ID or code, e.g.
    `wb offers renumber 42 2026-0042-o03=1 2026-0042-o01=3`; the other
    offers keep their numbers, numbers are unique within the project."""
    data = request(
        "POST",
        f"projects/{project_id}/offers/renumber/",
        params=change_params(dry_run),
        json={"codes": codes},
    )
    if as_json:
        echo_json(data)
        return
    echo_offer_list(data)
    if dry_run:
        click.secho("Dry run, nothing has been saved.", fg="yellow", err=True)


@offers.group("headings")
def headings():
    """Add, change and delete the headings between the services of an offer

    Headings structure the services, they have no amounts. `wb offers show`
    lists them with their IDs."""


@headings.command("create")
@click.argument("offer_id")
@click.option("--title", required=True)
@click.option("--description", help="The text, or - to read it from stdin.")
@click.option(
    "--before",
    type=int,
    help="ID of the service the heading comes before, at the end otherwise.",
)
@click.option("--dry-run", is_flag=True, help="Validate only.")
@click.option("--json", "as_json", is_flag=True)
def create_heading(offer_id, title, description, before, dry_run, as_json):
    """Add a heading to an offer (by ID or code) in preparation"""
    data = {"title": title, "before": before}
    if description is not None:
        data["description"] = text_or_stdin(description)
    data = request(
        "POST",
        f"offers/{offer_id}/headings/",
        params={"dry_run": format_bool(dry_run)},
        json=data,
    )
    _echo_changed_offer(data, dry_run=dry_run, as_json=as_json)


@headings.command("update")
@click.argument("heading_id", type=int)
@click.option("--title")
@click.option("--description", help="The text, or - to read it from stdin.")
@click.option("--before", type=int, help="Move it in front of this service (by ID).")
@click.option("--to-end", is_flag=True, help="Move it after the last service.")
@click.option("--dry-run", is_flag=True, help="Validate only.")
@click.option("--json", "as_json", is_flag=True)
def update_heading(heading_id, title, description, before, to_end, dry_run, as_json):
    """Change a heading or move it, only the given fields"""
    if before is not None and to_end:
        terminate("--before and --to-end contradict each other.")
    data = {}
    if title is not None:
        data["title"] = title
    if description is not None:
        data["description"] = text_or_stdin(description)
    if before is not None or to_end:
        data["before"] = before
    if not data:
        terminate("Nothing to change.")
    data = request(
        "PATCH",
        f"offers/headings/{heading_id}/",
        params={"dry_run": format_bool(dry_run)},
        json=data,
    )
    _echo_changed_offer(data, dry_run=dry_run, as_json=as_json)


@headings.command("delete")
@click.argument("heading_id", type=int)
@click.option("--dry-run", is_flag=True, help="Validate only.")
@click.option("--json", "as_json", is_flag=True)
def delete_heading(heading_id, dry_run, as_json):
    """Delete a heading, the services stay where they are"""
    data = request(
        "DELETE",
        f"offers/headings/{heading_id}/",
        params={"dry_run": format_bool(dry_run)},
    )
    _echo_changed_offer(data, dry_run=dry_run, as_json=as_json)
