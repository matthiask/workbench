"""Clean-up: recommendations with the actions settling them, per person
(specs/cleanup.md)

``sections(owner, viewer=...)`` lists them for a user or, with ``owner=None``,
what people who left leave behind; the viewer only sees what their features
allow. Each item has its object, an optional note and its actions (dialogs
where possible, else links)."""

import datetime as dt
from decimal import Decimal

from django.db.models import Exists, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils.translation import gettext as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.awt.models import Absence
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.logbook.models import LoggedHours
from workbench.offers.models import Offer
from workbench.planning.models import PlannedWork
from workbench.projects.models import Project
from workbench.reporting.cash_data_api import not_in_planned_invoicing
from workbench.reporting.key_data import projected_gross_margin
from workbench.reporting.utils import accepted_offers_by_project
from workbench.tools.formats import Z1, Z2, currency, hours


def action(label, url, *, modal=True):
    return {"label": label, "url": url, "modal": modal}


def item(obj, *, note="", label=None, badge=None, actions=()):
    return {
        "object": obj,
        "label": label,
        "note": note,
        "badge": badge if badge is not None else getattr(obj, "status_badge", ""),
        "actions": list(actions),
    }


def _planned_work(work):
    return item(
        work,
        label=work.title,
        note=f"{work.user.get_short_name()}, {hours(work.planned_hours)},"
        f" {work.pretty_from_until}",
        # Some work may still happen, but the offer has been declined
        badge=work.offer.status_badge
        if work.offer and work.offer.status == work.offer.DECLINED
        else "",
        actions=[action(_("Update"), work.urls["update"])],
    )


def _deal(deal):
    url = deal.urls["set_status"]
    return item(
        deal,
        actions=[
            action(_("Accepted"), f"{url}?status={Deal.ACCEPTED}"),
            action(_("Declined"), f"{url}?status={Deal.DECLINED}"),
            action(_("Update"), deal.urls["update"], modal=False),
        ],
    )


def work_started(owner):
    """Offers sent or in preparation with logged hours on their services:
    the work started, probably the offer has been accepted"""
    return (
        Offer.objects
        .maybe_actionable(user=owner, shared=owner is None, deals=False)
        .annotate(logged=_sum_per_offer(LoggedHours.objects.all(), "hours", Z1))
        .filter(logged__gt=0)
    )


def _sum_per_offer(queryset, field, default):
    return Coalesce(
        Subquery(
            queryset
            .filter(service__offer=OuterRef("pk"))
            .order_by()
            .values("service__offer")
            .annotate(total=Sum(field))
            .values("total")
        ),
        default,
    )


def _work_started(offer):
    url = offer.urls["set_status"]
    return item(
        offer,
        note=_("%(hours)s logged") % {"hours": hours(offer.logged)},
        actions=[action(_("Accepted"), f"{url}?status={Offer.ACCEPTED}")],
    )


def _offer(offer):
    url = offer.urls["set_status"]
    statuses = (
        [Offer.ACCEPTED, Offer.DECLINED]
        if offer.status == Offer.OFFERED
        else [Offer.OFFERED, Offer.DISCARDED]
    )
    labels = dict(Offer.STATUS_CHOICES)
    return item(
        offer,
        actions=[
            action(labels[status], f"{url}?status={status}") for status in statuses
        ],
    )


def _invoice(invoice):
    if invoice.status == Invoice.IN_PREPARATION:
        return item(invoice)
    # Payments are assigned by bookkeeping from the credit entries
    return item(
        invoice,
        actions=[action(_("Postpone reminders"), invoice.urls["postpone_reminders"])],
    )


def _sum_per_project(queryset, project, field, default):
    """The sum of ``field`` for the project of the outer query"""
    return Coalesce(
        Subquery(
            queryset
            .filter(**{project: OuterRef("pk")})
            .order_by()
            .values(project)
            .annotate(total=Sum(field))
            .values("total")
        ),
        default,
    )


def down_payment_missing(owner):
    """Open orders with an accepted offer or logged hours and no invoice
    yet: without written agreements a paid down payment invoice is often
    the order"""
    return (
        Project.objects
        .filter(
            Q(owned_by=owner) if owner else Q(owned_by__is_active=False),
            closed_on__isnull=True,
            type=Project.ORDER,
        )
        .exclude(
            Exists(
                Invoice.objects.filter(project=OuterRef("pk")).exclude(
                    status=Invoice.CANCELED
                )
            )
        )
        .annotate(
            accepted=_sum_per_project(
                Offer.objects.filter(status=Offer.ACCEPTED),
                "project",
                "total_excl_tax",
                Z2,
            ),
            logged=_sum_per_project(
                LoggedHours.objects.all(), "service__project", "hours", Z1
            ),
        )
        .filter(Q(accepted__gt=0) | Q(logged__gt=0))
        .select_related("owned_by")
        .order_by("-accepted", "-logged", "pk")
    )


def _down_payment(project):
    return item(
        project,
        note=_("Accepted offers: %(amount)s, logged: %(hours)s")
        % {"amount": currency(project.accepted), "hours": hours(project.logged)},
        actions=[
            action(
                _("Create down payment invoice"),
                f"{project.urls['createinvoice']}?type={Invoice.DOWN_PAYMENT}",
                modal=False,
            )
        ],
    )


# Smaller differences in projected invoices aren't worth the trouble
PROJECTION_THRESHOLD = Decimal(500)


def _owned_projects(owner):
    return (
        Project.objects
        .open()
        .external()
        .filter(Q(owned_by=owner) if owner else Q(owned_by__is_active=False))
    )


def _with(projects, values, attribute):
    """The projects with their value as ``attribute``, largest first"""
    result = list(Project.objects.filter(pk__in=values).select_related("owned_by"))
    for project in result:
        setattr(project, attribute, values[project.pk])
    return sorted(result, key=lambda project: -getattr(project, attribute))


def projections_missing(owner):
    """Projects whose accepted offers' gross margin hasn't been invoiced nor
    projected (the cash data's "not in planned invoicing")"""
    projects = _owned_projects(owner)
    missing = not_in_planned_invoicing(
        list(accepted_offers_by_project(projects)),
        projected_gross_margin(projects),
        invoiced_until=dt.date.today(),
    )
    return _with(
        projects,
        {
            pk: amount
            for pk, amount in missing.items()
            if amount >= PROJECTION_THRESHOLD
        },
        "missing",
    )


def projections_overdue(owner):
    """Projections of past months which haven't been invoiced yet"""
    today = dt.date.today()
    this = (today.year, today.month)
    overdue = {}
    for row in projected_gross_margin(_owned_projects(owner))["projects"]:
        amount = sum(
            (total for month, total in row["monthly"].items() if month < this), Z2
        )
        if amount >= PROJECTION_THRESHOLD:
            overdue[row["project"].pk] = amount
    return _with(_owned_projects(owner), overdue, "overdue")


def _projections_missing(project):
    return item(
        project,
        note=_("Not projected: %(amount)s") % {"amount": currency(project.missing)},
        actions=[
            action(
                _("projected gross margin").capitalize(),
                project.urls["projected_invoices"],
                modal=False,
            )
        ],
    )


def _projections_overdue(project):
    return item(
        project,
        note=_("Projected in past months, not invoiced: %(amount)s")
        % {"amount": currency(project.overdue)},
        actions=[
            action(
                _("projected gross margin").capitalize(),
                project.urls["projected_invoices"],
                modal=False,
            )
        ],
    )


def _project(project):
    return item(project, actions=[action(_("Close project"), project.urls["close"])])


def _section(key, title, url, objects, build=item):
    return {
        "key": key,
        "title": title,
        "url": url,
        "items": [build(o) for o in objects],
    }


def sections(owner, *, viewer):
    """The recommendations for ``owner`` (``None``: people who left) which
    ``viewer`` may see, sections without items left out"""

    def has(feature):
        return viewer.features[feature] and (owner is None or owner.features[feature])

    # Lists of people who left are listed once, not for everyone
    shared = owner is None
    rows = []
    if owner and has(FEATURES.PLANNING):
        rows.append(
            _section(
                "planned-work",
                _("Provisional planned work in the near future"),
                owner.urls["planning"],
                PlannedWork.objects.maybe_actionable(user=owner),
                _planned_work,
            )
        )
    if has(FEATURES.DEALS):
        rows.extend((
            _section(
                "deals",
                Deal._meta.verbose_name_plural,
                Deal.urls["list"],
                Deal.objects.maybe_actionable(user=owner, shared=shared),
                _deal,
            ),
            _section(
                "deals-closed-projects",
                _("Deals of closed projects"),
                Deal.urls["list"],
                Deal.objects.projects_closed(user=owner, shared=shared),
                _deal,
            ),
        ))
    if has(FEATURES.PROJECTED_GROSS_MARGIN):
        rows.extend((
            _section(
                "projections-overdue",
                _("Projected invoices overdue"),
                Project.urls["list"],
                projections_overdue(owner),
                _projections_overdue,
            ),
            _section(
                "projections-missing",
                _("Projected invoices missing"),
                Project.urls["list"],
                projections_missing(owner),
                _projections_missing,
            ),
        ))
    if has(FEATURES.CONTROLLING):
        rows.extend((
            _section(
                "down-payments",
                _("Down payment missing"),
                Project.urls["list"],
                down_payment_missing(owner),
                _down_payment,
            ),
            _section(
                "work-started",
                _("Work started, offer not accepted"),
                Offer.urls["list"],
                work_started(owner),
                _work_started,
            ),
            _section(
                "offers",
                Offer._meta.verbose_name_plural,
                Offer.urls["list"],
                Offer.objects.maybe_actionable(
                    user=owner, shared=shared, deals=has(FEATURES.DEALS)
                ).exclude(pk__in=work_started(owner).values("pk")),
                _offer,
            ),
            _section(
                "invoices",
                Invoice._meta.verbose_name_plural,
                Invoice.urls["list"],
                Invoice.objects.maybe_actionable(user=owner, shared=shared),
                _invoice,
            ),
        ))
        if owner is None:
            rows.append(
                _section(
                    "recurring-invoices",
                    RecurringInvoice._meta.verbose_name_plural,
                    RecurringInvoice.urls["list"],
                    RecurringInvoice.objects.maybe_actionable(),
                )
            )
    if owner and has(FEATURES.PERSONNEL_ADMINISTRATION):
        rows.append(
            _section(
                "unconfirmed-absences",
                _("Unconfirmed paid leave"),
                Absence.urls["list"] + "?s=unconfirmed",
                Absence.objects.unconfirmed().select_related("user"),
            )
        )
    rows.append(
        _section(
            "old-projects",
            _("Old projects"),
            Project.urls["list"] + "?s=old-projects",
            Project.objects
            .old_projects()
            .filter(Q(owned_by=owner) if owner else Q(owned_by__is_active=False))
            .select_related("owned_by"),
            _project,
        )
    )
    return sorted(
        (row for row in rows if row["items"]),
        key=lambda section: KEYS.index(section["key"]),
    )


# The order of the sections, the important ones first
KEYS = [
    "down-payments",
    "work-started",
    "projections-overdue",
    "projections-missing",
    "planned-work",
    "deals",
    "deals-closed-projects",
    "offers",
    "invoices",
    "recurring-invoices",
    "unconfirmed-absences",
    "old-projects",
]


def all_sections(*, viewer):
    """Everyone's recommendations, each object once"""
    merged = {}
    for owner in [*User.objects.active(), None]:
        for section in sections(owner, viewer=viewer):
            if row := merged.get(section["key"]):
                seen = {item["object"] for item in row["items"]}
                row["items"].extend(
                    item for item in section["items"] if item["object"] not in seen
                )
            else:
                merged[section["key"]] = section
    return sorted(merged.values(), key=lambda section: KEYS.index(section["key"]))


def count(sections):
    return sum(len(section["items"]) for section in sections)
