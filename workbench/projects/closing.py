"""Closing old projects (specs/close-old-projects.md)

On Mondays, projects announced two weeks ago which are still to be closed
are closed, then the projects to be closed are announced to their owners;
people with PRODUCTIVITY get a digest of what has been closed, those with
CONTROLLING also of the invoices which got a late due date in the week
before and of those in preparation for more than 30 days."""

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Max, Q
from django.db.models.signals import post_delete, post_save
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_noop, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import ADMIN_FALLBACK_NOTE, User
from workbench.audit.models import LoggedAction
from workbench.deals.models import ClosingType, Deal
from workbench.invoices.models import Invoice, ProjectedInvoice
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.offers.models import Offer
from workbench.planning.models import ExternalWork, PlannedWork
from workbench.projects.forms import settle_offers
from workbench.projects.models import BudgetTransfer, Project
from workbench.reporting.key_data import projected_gross_margin
from workbench.reporting.project_budget_statistics import project_budget_statistics
from workbench.reporting.utils import accepted_offers_by_project, sum_by
from workbench.tools.formats import Z1, Z2, currency, local_date_format, round_half_up
from workbench.tools.mails import render_mail
from workbench.tools.validation import monday


# Without activity for this long a project is old; offers are valid for 60
# days, after 120 days their chance has passed
INACTIVE_DAYS = 120
# Announced projects are closed after two weeks (on the Monday)
WAIT_DAYS = 14


def _latest(queryset, key, field):
    return {
        row[key]: row["latest"]
        for row in queryset.values(key).annotate(latest=Max(field)).order_by()
    }


def last_activity(projects):
    """The latest of logged hours and costs (dated or entered, e.g.
    forgotten work), invoices (not cancelled), offers (sent, created,
    accepted), deals (created, accepted) and the project's creation per
    project ID"""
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
        # Cancelled invoices aren't activity, e.g. created too early
        _latest(
            Invoice.objects.filter(project__in=ids).exclude(status=Invoice.CANCELED),
            "project",
            "invoiced_on",
        ),
        _latest(Offer.objects.filter(project__in=ids), "project", "offered_on"),
        _latest(
            Offer.objects.filter(project__in=ids, status=Offer.ACCEPTED),
            "project",
            "closed_on",
        ),
        # Deals sell the work, like offers
        _latest(
            Deal.objects.filter(project__in=ids, status=Deal.ACCEPTED),
            "project",
            "closed_on",
        ),
        *(
            {
                project: timezone.localdate(created_at)
                for project, created_at in _latest(
                    queryset.filter(**{f"{key}__in": ids}), key, "created_at"
                ).items()
            }
            for queryset, key in [
                (Offer.objects.all(), "project"),
                (Deal.objects.all(), "project"),
                (LoggedHours.objects.all(), "service__project"),
                (LoggedCost.objects.all(), "service__project"),
            ]
        ),
    ]
    return {
        project.id: max(
            [source[project.id] for source in sources if source.get(project.id)]
            + [timezone.localdate(project.created_at)]
        )
        for project in projects
    }


def work_not_invoiced(projects):
    """Work not invoiced per project ID, like the cash data: ``value`` is the
    logbook (hours at their rates plus costs) minus everything invoiced, not
    below zero (fixed amounts and down payments don't link logged work);
    ``hours_without_rate`` aren't valued"""
    ids = [project.id for project in projects]
    statistics = {
        row["project"].id: row
        for row in project_budget_statistics(Project.objects.filter(id__in=ids))[
            "statistics"
        ]
    }
    without_rate = sum_by(
        LoggedHours.objects.filter(
            service__project__in=ids,
            service__effort_rate__isnull=True,
            invoice_service__isnull=True,
            archived_at__isnull=True,
        ),
        key="service__project",
        field="hours",
        default=Z1,
    )
    return {
        project_id: {
            "value": round_half_up(max(statistics[project_id]["delta"], Z2))
            if project_id in statistics
            else Z2,
            "hours_without_rate": without_rate[project_id],
        }
        for project_id in ids
    }


DECISION_EXPECTED = gettext_noop(
    "The decision on the deal %(deal)s is expected on %(date)s."
)


class Reason:
    """A reason keeping a project open, translated when rendered (in the
    language of the mail's recipient, not the task's)"""

    def __init__(self, message, **params):
        self.message = message
        self.params = params

    def __eq__(self, other):
        return isinstance(other, Reason) and (self.message, self.params) == (
            other.message,
            other.params,
        )

    __hash__ = None

    def __str__(self):
        params = {
            key: local_date_format(value)
            if isinstance(value, dt.date)
            else f"{settings.WORKBENCH.CURRENCY} {currency(value)}"
            if isinstance(value, Decimal)
            else value
            for key, value in self.params.items()
        }
        return _(self.message) % params if params else _(self.message)


def _deal_blockers(ids, today, reasons):
    """Open deals of the projects with their decision ahead keep them open,
    added to ``reasons``: the deal decides, not closing the project"""
    for deal in Deal.objects.filter(
        project__in=ids, status=Deal.OPEN, decision_expected_on__gte=today
    ).order_by("pk"):
        reasons[deal.project_id].append(
            Reason(DECISION_EXPECTED, deal=deal, date=deal.decision_expected_on)
        )


def _blockers(projects, today):
    """What keeps projects open, as ``{project_id: [reason, ...]}``"""
    ids = [project.id for project in projects]
    reasons = defaultdict(list)
    for project_id in set(
        Invoice.objects.filter(
            project__in=ids, status=Invoice.IN_PREPARATION
        ).values_list("project", flat=True)
    ):
        reasons[project_id].append(
            Reason(gettext_noop("An invoice is in preparation."))
        )
    this_week = monday(today)
    planned = {
        work.project_id
        for model in [PlannedWork, ExternalWork]
        for work in model.objects.filter(project__in=ids)
        if work.weeks and max(work.weeks) > this_week
    } | {
        # Projections not invoiced yet, also overdue ones, like the key data
        row["project"].id
        for row in projected_gross_margin(Project.objects.filter(id__in=ids))[
            "projects"
        ]
    }
    for project_id in planned:
        reasons[project_id].append(
            Reason(
                gettext_noop(
                    "Work is planned in the future or projected invoices are open."
                )
            )
        )
    # Closing would accept them again without invoicing them
    for offer in Offer.objects.filter(
        project__in=ids, status=Offer.IN_PREPARATION
    ).order_by("pk"):
        if (last := offer.last_closed()) and last[0] == Offer.ACCEPTED:
            reasons[offer.project_id].append(
                Reason(
                    gettext_noop(
                        "The accepted offer %(offer)s has been put back into"
                        " preparation."
                    ),
                    offer=offer,
                )
            )
    # Closing would decline sent offers which are still valid, also those
    # being revised
    for offer in Offer.objects.filter(
        Q(status=Offer.OFFERED)
        | Q(status=Offer.IN_PREPARATION, offered_on__isnull=False),
        project__in=ids,
        valid_until__gte=today,
    ).order_by("pk"):
        reasons[offer.project_id].append(
            Reason(
                gettext_noop("The offer %(offer)s is valid until %(date)s."),
                offer=offer,
                date=offer.valid_until,
            )
        )
    _deal_blockers(ids, today, reasons)
    offered = accepted_offers_by_project(ids)
    invoiced = sum_by(Invoice.objects.invoiced().filter(project__in=ids), key="project")
    for project_id, row in offered.items():
        if (missing := row["total"] - invoiced[project_id]) > 0:
            reasons[project_id].append(
                Reason(
                    gettext_noop(
                        "%(amount)s of accepted offers haven't been invoiced."
                    ),
                    amount=missing,
                )
            )
    return reasons


def old_projects(today=None, *, projects=None):
    """Open orders and maintenance projects without activity for 120 days,
    as two lists of rows: ``to_close`` (nothing is left to do
    which closing would lose) and ``stale`` (with the ``reasons`` keeping
    them open). Rows have the ``project``, its ``last_activity``, the
    ``work`` not invoiced and its open ``offers``; ``paid_until`` is the end
    of the service period paid in advance if that made it old."""
    today = today or dt.date.today()
    projects = list(
        (Project.objects.all() if projects is None else projects)
        .open()
        .filter(type__in=[Project.ORDER, Project.MAINTENANCE])
        .select_related("owned_by", "customer")
    )
    activity = last_activity(projects)
    # Paid in advance for a service period (e.g. recurring invoices): open
    # while it runs, old as soon as it ended without activity since
    periods = _latest(
        Invoice.objects.invoiced().filter(
            project__in=projects,
            type=Invoice.DOWN_PAYMENT,
            service_period_until__isnull=False,
        ),
        "project",
        "service_period_until",
    )

    def paid_until(project):
        """The end of the period paid in advance if nothing happened since"""
        period = periods.get(project.id)
        if period is not None and activity[project.id] <= period:
            return period
        return None

    def is_old(project):
        if period := paid_until(project):
            return period < today
        # Activity since the period ended: the usual 120 days
        return (today - activity[project.id]).days >= INACTIVE_DAYS

    projects = [project for project in projects if is_old(project)]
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
            "paid_until": paid_until(project),
            "work": work[project.id],
            "heads_up": work[project.id]["value"] >= settings.CLOSING_HEADS_UP,
            "offers": offers[project.id],
            "reasons": blockers.get(project.id, []),
        }
        result["stale" if row["reasons"] else "to_close"].append(row)
    return result


# The projects to close and the stale ones (IDs) are cached: the project page
# and the project list's filter don't compute them each time
CACHE_TIMEOUT = 3600


def _cache_key(today):
    return f"old-projects:v2:{today.isoformat()}"


def _summary(rows):
    return {
        kind: {row["project"].id: row["last_activity"] for row in rows[kind]}
        for kind in ["to_close", "stale"]
    }


def old_project_ids(today=None):
    """The IDs of ``old_projects()`` with their last activity, cached;
    activity on a project doesn't clear them (check ``is_announced()`` or
    use ``without_activity_since()``), changes to what keeps projects open
    do"""
    today = today or dt.date.today()
    return cache.get_or_set(
        _cache_key(today), lambda: _summary(old_projects(today)), CACHE_TIMEOUT
    )


def without_activity_since(ids):
    """The project IDs of ``old_project_ids()`` without activity since they
    have been cached"""
    projects = Project.objects.filter(id__in=ids)
    return {
        project_id
        for project_id, activity in last_activity(projects).items()
        if activity <= ids[project_id]
    }


def forget_old_projects(**kwargs):
    """Now and after the commit again: requests running meanwhile may have
    cached what has been committed before"""
    key = _cache_key(dt.date.today())
    cache.delete(key)
    transaction.on_commit(lambda: cache.delete(key))


def connect_signals():
    """Changes to what keeps projects open clear the cached IDs"""
    for model in [
        Invoice,
        Offer,
        Deal,
        PlannedWork,
        ExternalWork,
        ProjectedInvoice,
        Project,
        BudgetTransfer,
        LoggedCost,
    ]:
        post_save.connect(forget_old_projects, sender=model)
        post_delete.connect(forget_old_projects, sender=model)


def is_announced(row):
    """Whether the closing has been announced since the last activity"""
    announced = row["project"].close_announced_on
    return bool(announced and announced > row["last_activity"])


def close(project, today):
    """Close the project like by hand (which settles its offers) and decline
    its deals; returns what has been settled"""
    with transaction.atomic():
        project.closed_on = today
        project.save()
        settled = settle_offers(project, request=None, delete_planned_work=False)
        settled["deals"] = decline_deals(deals_settled_by([project]), today)
    return settled


def decline_deals(deals, day):
    """Declines the deals with the closing type of closed projects"""
    for deal in deals:
        deal.status = Deal.DECLINED
        deal.closed_on = day
        deal.closing_type = ClosingType.objects.project_closed()
        deal.save()
    return deals


def deals_settled_by(projects):
    """Open deals which closing the projects declines: their deals"""
    return list(
        Deal.objects.filter(project__in=projects, status=Deal.OPEN).order_by("pk")
    )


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
    # Announcements lapse with activity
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
        # What closing will decline, like close()
        row["deals"] = deals_settled_by([row["project"]])
    cache.set(_cache_key(today), _summary(rows), CACHE_TIMEOUT)

    # A failing mail doesn't keep the others from being sent
    errors = [
        _mail_owners(closed=closed, to_close=rows["to_close"], stale=rows["stale"]),
        _mail_productivity(closed, late_due_dates(today), old_drafts(today)),
    ]
    if error := next(filter(None, errors), None):
        raise error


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

    error = None
    for user, sections in by_user.items():
        with override(user.language):
            try:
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
            except Exception as exc:  # noqa: BLE001
                error = error or exc
    return error


def late_due_dates(today):
    """Invoices due unusually long after their invoice date whose dates were
    set in the seven days before, so that each is reported once"""
    start, end = (
        timezone.make_aware(dt.datetime.combine(day, dt.time.min))
        for day in [today - dt.timedelta(days=7), today]
    )
    actions = LoggedAction.objects.for_model(Invoice).filter(
        Q(action="I")
        | Q(action="U", changed_fields__has_any_keys=["invoiced_on", "due_on"]),
        created_at__gte=start,
        created_at__lt=end,
    )
    invoices = (
        Invoice.objects
        .late_due_date()
        .filter(id__in={int(action.row_data["id"]) for action in actions})
        .select_related("project", "owned_by", "customer")
    )
    return [
        {"invoice": invoice, "days": (invoice.due_on - invoice.invoiced_on).days}
        for invoice in sorted(invoices, key=lambda i: (str(i.owned_by), i.pk))
    ]


def old_drafts(today):
    """Invoices in preparation for long, reported every week: their owners
    know them already (from the clean-up mail)"""
    return [
        {
            "invoice": invoice,
            "days": (today - timezone.localdate(invoice.created_at)).days,
        }
        for invoice in Invoice.objects
        .old_drafts()
        .select_related("project", "owned_by", "customer")
        .order_by("created_at", "pk")
    ]


def _mail_productivity(closed, late_due_dates, old_drafts):
    error = None
    for user in User.objects.with_feature(FEATURES.PRODUCTIVITY):
        # Only those who may open the invoices
        controlling = user.features[FEATURES.CONTROLLING]
        invoices = {
            "late_due_dates": late_due_dates if controlling else [],
            "old_drafts": old_drafts if controlling else [],
        }
        if not closed and not any(invoices.values()):
            continue
        with override(user.language):
            try:
                render_mail(
                    "projects/closed_projects_digest",
                    {
                        "user": user,
                        "closed": sorted(
                            closed, key=lambda row: str(row["project"].owned_by)
                        ),
                        "total": sum((row["work"]["value"] for row in closed), Z2),
                        **invoices,
                        "heads_up": settings.CLOSING_HEADS_UP,
                    },
                    to=[user.email],
                ).send()
            except Exception as exc:  # noqa: BLE001
                error = error or exc
    return error
