"""Closing old projects (specs/close-old-projects.md)

On Mondays, projects announced two weeks ago which are still to be closed
are closed, then the projects to be closed are announced to their owners;
people with PRODUCTIVITY get a digest of what has been closed."""

import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F, Max, Q
from django.db.models.signals import m2m_changed, post_delete, post_save
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_noop, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import ADMIN_FALLBACK_NOTE, User
from workbench.deals.models import ClosingType, Deal
from workbench.invoices.models import Invoice, ProjectedInvoice
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.offers.models import Offer
from workbench.planning.models import ExternalWork, PlannedWork
from workbench.projects.forms import discard_offers_in_preparation
from workbench.projects.models import BudgetTransfer, Project
from workbench.reporting.key_data import projected_gross_margin
from workbench.reporting.project_budget_statistics import project_budget_statistics
from workbench.reporting.utils import accepted_offers_by_project, sum_by
from workbench.tools.formats import Z1, Z2, currency, local_date_format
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
    """The latest of logged hours and costs, invoices (not cancelled),
    offers (sent, created, accepted) and the project's creation per project
    ID"""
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
        {
            project: timezone.localdate(created_at)
            for project, created_at in _latest(
                Offer.objects.filter(project__in=ids), "project", "created_at"
            ).items()
        },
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
            "value": max(statistics[project_id]["delta"], Z2).quantize(Z2)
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
    """Open deals keeping projects open, added to ``reasons``"""
    # Offers (also service groups) of open deals with their decision ahead,
    # sent offers of open deals still pursued with offers elsewhere: the
    # deal decides, not closing the project
    for offer in Offer.objects.filter(
        project__in=ids,
        status__in=[Offer.IN_PREPARATION, Offer.OFFERED, Offer.SERVICE_GROUP],
    ).prefetch_related("linked_deals"):
        for deal in offer.linked_deals.all():
            if deal.status != Deal.OPEN:
                continue
            if deal.decision_expected_on and deal.decision_expected_on >= today:
                reasons[offer.project_id].append(
                    Reason(DECISION_EXPECTED, deal=deal, date=deal.decision_expected_on)
                )
            elif (
                offer.status == Offer.OFFERED
                and deal.related_offers
                .exclude(project=offer.project_id)
                .exclude(status__in=Offer.NOT_PURSUED)
                .exists()
            ):
                reasons[offer.project_id].append(
                    Reason(
                        gettext_noop(
                            "The offer %(offer)s belongs to the open deal %(deal)s."
                        ),
                        offer=offer,
                        deal=deal,
                    )
                )
    # Deals of the project or linking it directly (maintenance, mandates)
    # likewise
    for deal in Deal.objects.filter(
        Q(project__in=ids) | Q(related_projects__in=ids),
        status=Deal.OPEN,
        decision_expected_on__gte=today,
    ).annotate(linked_project_id=F("related_projects")):
        reason = Reason(DECISION_EXPECTED, deal=deal, date=deal.decision_expected_on)
        for project_id in {deal.project_id, deal.linked_project_id} & set(ids):
            if reason not in reasons[project_id]:  # Also linked by offers
                reasons[project_id].append(reason)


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
    # being revised (offers of accepted deals keep their status)
    for offer in (
        Offer.objects
        .filter(
            Q(status=Offer.OFFERED)
            | Q(status=Offer.IN_PREPARATION, offered_on__isnull=False),
            project__in=ids,
            valid_until__gte=today,
        )
        .exclude(linked_deals__status=Deal.ACCEPTED)
        .order_by("pk")
    ):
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
    for offer in (
        Offer.objects
        .filter(project__in=projects, status__in=[Offer.IN_PREPARATION, Offer.OFFERED])
        .exclude(linked_deals__status=Deal.ACCEPTED)
        .select_related("owned_by")
    ):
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
    m2m_changed.connect(forget_old_projects, sender=Deal.related_offers.through)
    m2m_changed.connect(forget_old_projects, sender=Deal.related_projects.through)


def is_announced(row):
    """Whether the closing has been announced since the last activity"""
    announced = row["project"].close_announced_on
    return bool(announced and announced > row["last_activity"])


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
        for offer in project.offers.filter(status=Offer.OFFERED).exclude(
            linked_deals__status=Deal.ACCEPTED
        ):
            offer.status = Offer.DECLINED
            offer.closed_on = today
            offer.save()
            settled["declined"].append(offer)
        # Offers accepted again are still pursued, like when closing by hand
        settled["deals"] = decline_deals(
            deals_settled_by(
                settled["discarded"] + settled["declined"], projects=[project]
            ),
            today,
        )
    return settled


def decline_deals(deals, day):
    """Declines the deals with the closing type of closed projects"""
    for deal in deals:
        deal.status = Deal.DECLINED
        deal.closed_on = day
        deal.closing_type = ClosingType.objects.project_closed()
        deal.save()
    return deals


def deals_settled_by(offers, *, projects=()):
    """Open deals which aren't pursued anymore once the offers are settled
    and the projects closed (also before they are): deals of the projects
    (``Deal.project``), of the offers or linking the projects directly, none
    of their other offers is pursued
    and they link no other open project directly. Service groups of the
    offers' projects or of closed projects stay service groups, they can't
    lead anywhere"""
    project_ids = {offer.project_id for offer in offers} | {
        project.pk for project in projects
    }
    return [
        deal
        for deal in Deal.objects
        .filter(
            Q(project__in=projects)
            | Q(related_offers__in=offers)
            | Q(related_projects__in=projects),
            status=Deal.OPEN,
        )
        .distinct()
        .order_by("pk")
        if not deal.related_offers
        .exclude(status__in=Offer.NOT_PURSUED)
        .exclude(pk__in=[offer.pk for offer in offers])
        .exclude(
            Q(project__in=project_ids) | Q(project__closed_on__isnull=False),
            status=Offer.SERVICE_GROUP,
        )
        .exists()
        and not deal.related_projects.open().exclude(id__in=project_ids).exists()
    ]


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
        row["deals"] = deals_settled_by(row["offers"], projects=[row["project"]])
    cache.set(_cache_key(today), _summary(rows), CACHE_TIMEOUT)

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
