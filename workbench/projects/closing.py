"""Closing old projects (specs/close-old-projects.md)

On Mondays, projects announced two weeks ago which are still to be closed
are closed, then the projects to be closed are announced to their owners;
people with PRODUCTIVITY get a digest of what has been closed."""

import datetime as dt
from collections import defaultdict

from django.conf import settings
from django.db import transaction
from django.db.models import F, Max
from django.utils.translation import gettext as _, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import ADMIN_FALLBACK_NOTE, User
from workbench.deals.models import ClosingType, Deal
from workbench.invoices.models import Invoice, ProjectedInvoice
from workbench.logbook.models import HOURS_FOR_INVOICING, LoggedCost, LoggedHours
from workbench.offers.models import Offer
from workbench.planning.models import ExternalWork, PlannedWork
from workbench.projects.forms import discard_offers_in_preparation
from workbench.projects.models import Project
from workbench.reporting.utils import accepted_offers_by_project, sum_by
from workbench.tools.formats import Z1, Z2, currency
from workbench.tools.mails import render_mail
from workbench.tools.validation import monday


# Without activity for this long a project is old; offers are valid for 60
# days, after 120 days their chance has passed
INACTIVE_DAYS = 120
# Announced projects are closed after two weeks (on the Monday)
WAIT_DAYS = 14
# Owners keep projects open for as long as they'd be old again
KEEP_OPEN_DAYS = INACTIVE_DAYS


def _latest(queryset, key, field):
    return {
        row[key]: row["latest"]
        for row in queryset.values(key).annotate(latest=Max(field)).order_by()
    }


def last_activity(projects):
    """The latest of logged hours and costs, invoices, offers (sent,
    created, accepted) and the project's creation per project ID"""
    ids = [project.id for project in projects]
    sources = [
        _latest(
            LoggedHours.objects.filter(service__project__in=ids),
            "service__project",
            "rendered_on",
        ),
        _latest(
            LoggedCost.objects.filter(service__project__in=ids),
            "service__project",
            "rendered_on",
        ),
        _latest(Invoice.objects.filter(project__in=ids), "project", "invoiced_on"),
        _latest(Offer.objects.filter(project__in=ids), "project", "offered_on"),
        _latest(
            Offer.objects.filter(project__in=ids, status=Offer.ACCEPTED),
            "project",
            "closed_on",
        ),
        {
            project: created_at.date()
            for project, created_at in _latest(
                Offer.objects.filter(project__in=ids), "project", "created_at"
            ).items()
        },
    ]
    return {
        project.id: max(
            [source[project.id] for source in sources if source.get(project.id)]
            + [project.created_at.date()]
        )
        for project in projects
    }


def work_not_invoiced(projects):
    """Logged hours and costs not invoiced per project ID: ``value`` (hours
    for invoicing at the service's rate plus costs) and ``hours_without_rate``
    (not valued)"""
    ids = [project.id for project in projects]
    hours = LoggedHours.objects.filter(
        service__project__in=ids, invoice_service__isnull=True, archived_at__isnull=True
    )
    valued = sum_by(
        hours.filter(service__effort_rate__isnull=False),
        key="service__project",
        field=HOURS_FOR_INVOICING * F("service__effort_rate"),
    )
    without_rate = sum_by(
        hours.filter(service__effort_rate__isnull=True),
        key="service__project",
        field="hours",
        default=Z1,
    )
    costs = sum_by(
        LoggedCost.objects.filter(
            service__project__in=ids,
            invoice_service__isnull=True,
            archived_at__isnull=True,
        ),
        key="service__project",
        field="cost",
    )
    return {
        project_id: {
            "value": (valued[project_id] + costs[project_id]).quantize(Z2),
            "hours_without_rate": without_rate[project_id],
        }
        for project_id in ids
    }


def _blockers(projects, today):
    """What keeps projects open, as ``{project_id: [reason, ...]}``"""
    ids = [project.id for project in projects]
    reasons = defaultdict(list)
    for project_id in set(
        Invoice.objects.filter(
            project__in=ids, status=Invoice.IN_PREPARATION
        ).values_list("project", flat=True)
    ):
        reasons[project_id].append(_("An invoice is in preparation."))
    this_week = monday(today)
    planned = {
        work.project_id
        for model in [PlannedWork, ExternalWork]
        for work in model.objects.filter(project__in=ids)
        if work.weeks and max(work.weeks) > this_week
    } | set(
        ProjectedInvoice.objects.filter(
            project__in=ids, invoiced_on__gte=today
        ).values_list("project", flat=True)
    )
    for project_id in planned:
        reasons[project_id].append(_("Work or invoices are planned in the future."))
    # Closing would accept them again without invoicing them
    for offer in Offer.objects.filter(
        project__in=ids, status=Offer.IN_PREPARATION
    ).order_by("pk"):
        if (last := offer.last_closed()) and last[0] == Offer.ACCEPTED:
            reasons[offer.project_id].append(
                _("The accepted offer %(offer)s has been put back into preparation.")
                % {"offer": offer}
            )
    offered = accepted_offers_by_project(ids)
    invoiced = sum_by(Invoice.objects.invoiced().filter(project__in=ids), key="project")
    for project_id, row in offered.items():
        if (missing := row["total"] - invoiced[project_id]) > 0:
            reasons[project_id].append(
                _("%(amount)s of accepted offers haven't been invoiced.")
                % {"amount": f"{settings.WORKBENCH.CURRENCY} {currency(missing)}"}
            )
    return reasons


def old_projects(today=None, *, projects=None):
    """Open orders and maintenance projects without activity for 120 days,
    not kept open, as two lists of rows: ``to_close`` (nothing is left to do
    which closing would lose) and ``stale`` (with the ``reasons`` keeping
    them open). Rows have the ``project``, its ``last_activity``, the
    ``work`` not invoiced and its open ``offers``."""
    today = today or dt.date.today()
    projects = list(
        (Project.objects.all() if projects is None else projects)
        .open()
        .filter(type__in=[Project.ORDER, Project.MAINTENANCE])
        .exclude(keep_open_until__gte=today)
        .select_related("owned_by", "customer")
    )
    activity = last_activity(projects)
    projects = [
        project
        for project in projects
        if (today - activity[project.id]).days >= INACTIVE_DAYS
    ]
    blockers = _blockers(projects, today)
    work = work_not_invoiced(projects)
    offers = defaultdict(list)
    for offer in Offer.objects.filter(
        project__in=projects, status__in=[Offer.IN_PREPARATION, Offer.OFFERED]
    ).select_related("owned_by"):
        offers[offer.project_id].append(offer)

    result = {"to_close": [], "stale": []}
    for project in sorted(projects, key=lambda project: activity[project.id]):
        row = {
            "project": project,
            "last_activity": activity[project.id],
            "work": work[project.id],
            "heads_up": work[project.id]["value"] >= settings.CLOSING_HEADS_UP,
            "offers": offers[project.id],
            "reasons": blockers.get(project.id, []),
        }
        result["stale" if row["reasons"] else "to_close"].append(row)
    return result


def is_announced(row):
    """Whether the closing has been announced since the last activity (and
    since the project was kept open)"""
    announced = row["project"].close_announced_on
    kept_open = row["project"].keep_open_until
    return bool(
        announced
        and announced > row["last_activity"]
        and not (kept_open and announced <= kept_open)
    )


def close(project, today):
    """Close the project like by hand, decline offers nobody answered and
    deals whose offers aren't pursued anymore; returns what has been
    settled"""
    with transaction.atomic():
        project.closed_on = today
        project.save()
        settled = discard_offers_in_preparation(
            project, request=None, delete_planned_work=False
        )
        # After 120 days the chance has passed, unlike when closing by hand
        for offer in project.offers.filter(status=Offer.OFFERED):
            offer.status = Offer.DECLINED
            offer.closed_on = today
            offer.save()
            settled["declined"].append(offer)
        settled["deals"] = []
        offers = [
            offer
            for offers in settled.values()
            for offer in offers
            if isinstance(offer, Offer)
        ]
        for deal in Deal.objects.filter(
            status=Deal.OPEN, related_offers__in=offers
        ).distinct():
            if deal.related_offers.exclude(status__in=Offer.NOT_PURSUED).exists():
                continue
            deal.status = Deal.DECLINED
            deal.closed_on = today
            deal.closing_type = ClosingType.objects.project_closed()
            deal.save()
            settled["deals"].append(deal)
    return settled


def close_old_projects(*, today=None):
    """Mondays: close the projects announced two weeks ago, announce the
    new ones, mail owners and the people with PRODUCTIVITY"""
    today = today or dt.date.today()
    if today.weekday() != 0:
        return

    closed = []
    for row in old_projects(today)["to_close"]:
        announced = row["project"].close_announced_on
        if is_announced(row) and announced <= today - dt.timedelta(days=WAIT_DAYS):
            row["settled"] = close(row["project"], today)
            closed.append(row)

    rows = old_projects(today)
    # Announcements lapse with activity (or when the project is kept open)
    Project.objects.filter(close_announced_on__isnull=False).exclude(
        id__in=[row["project"].id for row in rows["to_close"] if is_announced(row)]
    ).update(close_announced_on=None)
    announce = [row for row in rows["to_close"] if not is_announced(row)]
    Project.objects.filter(id__in=[row["project"].id for row in announce]).update(
        close_announced_on=today
    )
    for row in announce:
        row["project"].close_announced_on = today
    for row in rows["to_close"]:
        row["closes_on"] = row["project"].close_announced_on + dt.timedelta(
            days=WAIT_DAYS
        )

    _mail_owners(closed=closed, to_close=rows["to_close"], stale=rows["stale"])
    _mail_productivity(closed)


def _mail_owners(*, closed, to_close, stale):
    """One mail per owner (the people responsible if the owner has left)"""
    by_user = defaultdict(lambda: {"closed": [], "to_close": [], "stale": []})
    via_admins = set()
    for kind, rows in [("closed", closed), ("to_close", to_close), ("stale", stale)]:
        for row in rows:
            owner = row["project"].owned_by
            for user in User.objects.responsible(owner):
                by_user[user][kind].append(row)
                if User.objects.via_admins(owner):
                    via_admins.add(user)

    for user, sections in by_user.items():
        with override(user.language):
            render_mail(
                "projects/old_projects_mail",
                sections
                | {
                    "user": user,
                    "heads_up": settings.CLOSING_HEADS_UP,
                    "admin_fallback_note": ADMIN_FALLBACK_NOTE
                    if user in via_admins
                    else "",
                },
                to=[user.email],
                reply_to=[user.email],
            ).send()


def _mail_productivity(closed):
    if not closed:
        return
    for user in User.objects.with_feature(FEATURES.PRODUCTIVITY):
        with override(user.language):
            render_mail(
                "projects/closed_projects_digest",
                {
                    "user": user,
                    "closed": sorted(
                        closed, key=lambda row: str(row["project"].owned_by)
                    ),
                    "total": sum((row["work"]["value"] for row in closed), Z2),
                    "heads_up": settings.CLOSING_HEADS_UP,
                },
                to=[user.email],
            ).send()


def keep_open(project, today=None):
    """The owner keeps the project open for another 120 days"""
    today = today or dt.date.today()
    project.keep_open_until = today + dt.timedelta(days=KEEP_OPEN_DAYS)
    project.save(update_fields=["keep_open_until"])
    return project
