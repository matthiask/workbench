"""Clean-up: recommendations with the actions settling them, per person
(specs/cleanup.md)

``sections(owner, viewer=...)`` lists them for a user or, with ``owner=None``,
what people who left leave behind; the viewer only sees what their features
allow. Each item has its object, an optional note and its actions (dialogs
where possible, else links)."""

import datetime as dt
from decimal import Decimal
from functools import partial

from django.core.cache import cache
from django.db.models import Exists, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce, Greatest
from django.urls import reverse
from django.utils.text import capfirst
from django.utils.translation import gettext as _, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import ADMIN_FALLBACK_NOTE, User
from workbench.awt.models import Absence
from workbench.contacts.models import EmailAddress
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice, RecurringInvoice, overdue_q
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.offers.models import Offer
from workbench.planning.models import ExternalWork, PlannedWork
from workbench.projects.closing import DECISION_EXPECTED, _blockers
from workbench.projects.models import (
    BudgetTransfer,
    InternalType,
    Project,
    Service,
)
from workbench.reporting.cash_data_api import not_in_planned_invoicing
from workbench.reporting.key_data import projected_gross_margin
from workbench.reporting.project_budget_statistics import project_budget_statistics
from workbench.reporting.utils import accepted_offers_by_project, sum_by
from workbench.tools.formats import Z1, Z2, currency, hours, local_date_format
from workbench.tools.mails import render_mail
from workbench.tools.validation import in_days, month_range


# Everybody's recommendations, each object once
EVERYONE = object()


def owned_by_q(owner, field="owned_by"):
    """Filters by owner: a user, ``None`` for people who left, or
    ``EVERYONE``"""
    if owner is EVERYONE:
        return Q()
    if owner is None:
        return Q(**{f"{field}__is_active": False})
    return Q(**{field: owner})


def actionable(owner):
    """The arguments of the ``maybe_actionable()`` methods for ``owner``"""
    return {
        "user": None if owner is EVERYONE else owner,
        "shared": owner is None,
        "everyone": owner is EVERYONE,
    }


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


def _deal_on_several_projects(deal):
    projects = Project.objects.filter(Q(deals=deal) | Q(offers__deals=deal)).distinct()
    return item(
        deal,
        note=_("Projects: %s. Choose one or split the deal.")
        % ", ".join(f"{project.code} {project.title}" for project in projects),
        actions=[action(_("Update"), deal.urls["update"], modal=False)],
    )


def work_started(owner):
    """Offers sent or in preparation with logged hours on their services:
    the work started, probably the offer has been accepted"""
    offers = list(Offer.objects.maybe_actionable(**actionable(owner), deals=False))
    logged = sum_by(
        LoggedHours.objects.filter(service__offer__in=offers),
        key="service__offer",
        field="hours",
        default=Z1,
    )
    for offer in offers:
        offer.logged = logged[offer.pk]
    return [offer for offer in offers if offer.logged > 0]


def _work_started(offer):
    url = offer.urls["set_status"]
    return item(
        offer,
        note=_("%(hours)s logged") % {"hours": hours(offer.logged)},
        actions=[action(_("Accepted"), f"{url}?status={Offer.ACCEPTED}")],
    )


def _offer(offer):
    url = offer.urls["set_status"]
    note = ""
    if offer.status == Offer.OFFERED:
        statuses = [Offer.ACCEPTED, Offer.DECLINED]
    elif (
        offer.offered_on and (last := offer.last_closed()) and last[0] == Offer.ACCEPTED
    ):
        # Accepted before and put back into preparation for editing: the
        # status dialog proposes the date it was accepted on
        statuses = [Offer.ACCEPTED, Offer.DECLINED]
        note = _("Last accepted on %s.") % local_date_format(last[1])
    else:
        # Offers which have been sent are declined, not discarded
        statuses = [
            Offer.OFFERED,
            Offer.DECLINED if offer.offered_on else Offer.DISCARDED,
        ]
    labels = dict(Offer.STATUS_CHOICES)
    return item(
        offer,
        note=note,
        actions=[
            action(labels[status], f"{url}?status={status}") for status in statuses
        ],
    )


def without_email(owner):
    """Overdue invoices of the user whose reminder can't be mailed: no
    contact, or no email address of the contact, nor of the customer's
    accounts payable or the customer"""
    return (
        Invoice.objects
        .maybe_actionable(**actionable(owner))
        .filter(overdue_q())
        .filter(
            Q(contact__isnull=True)
            | (
                ~Exists(EmailAddress.objects.filter(person=OuterRef("contact")))
                & Q(customer__accounts_payable_email="")
                & Q(customer__email="")
            )
        )
        .select_related("contact", "customer", "owned_by")
    )


def _without_email(invoice):
    if invoice.contact:
        note = _("%(person)s has no email address") % {"person": invoice.contact}
        fix = action(_("Update contact"), invoice.contact.urls["update"], modal=False)
    else:
        note = _("The invoice has no contact")
        fix = action(_("Update"), invoice.urls["update"], modal=False)
    return item(
        invoice,
        note=note,
        actions=[
            fix,
            action(_("Postpone reminders"), invoice.urls["postpone_reminders"]),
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


# Budget transfers covering most of the logged work pay for it
TRANSFERS_COVERING = Decimal("0.9")


def covered_by_transfers(projects):
    """IDs of projects whose logged work is paid for (90%) by budget
    transferred to them (net): transfers have nothing to do with offers"""
    ids = [project.pk for project in projects]
    adjustments = BudgetTransfer.objects.adjustments(projects=ids)
    if not any(amount > 0 for amount in adjustments.values()):
        return set()
    return {
        row["project"].pk
        for row in project_budget_statistics(Project.objects.filter(pk__in=ids))[
            "statistics"
        ]
        if row["logbook"] > 0
        and adjustments.get(row["project"].pk, Z2)
        >= row["logbook"] * TRANSFERS_COVERING
    }


def down_payment_missing(owner):
    """Open orders with an accepted offer or logged hours (not covered by
    budget transfers) and no invoice yet: without written agreements a paid
    down payment invoice is often the order"""
    projects = list(
        Project.objects
        .filter(
            owned_by_q(owner),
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
        .select_related("owned_by")
    )
    # Summed for these projects only, the logbook is large
    accepted = sum_by(
        Offer.objects.filter(status=Offer.ACCEPTED, project__in=projects),
        key="project",
    )
    logged = sum_by(
        LoggedHours.objects.filter(service__project__in=projects),
        key="service__project",
        field="hours",
        default=Z1,
    )
    covered = covered_by_transfers(projects)
    result = []
    for project in projects:
        project.accepted = accepted[project.pk]
        project.logged = logged[project.pk]
        # Without accepted offers, budget transfers may pay for the work
        if project.accepted > 0 or (project.logged > 0 and project.pk not in covered):
            result.append(project)
    return sorted(
        result, key=lambda project: (-project.accepted, -project.logged, project.pk)
    )


def acquisition():
    """Acquisition happens on internal projects of an outreach type, ongoing
    work invoiced by effort on maintenance projects"""
    if type := InternalType.objects.filter(is_outreach=True).first():
        internal = _(
            "Acquisition work belongs on an internal project, internal type %(type)s."
        ) % {"type": type.name}
    else:
        internal = _("Acquisition work belongs on an internal project.")
    maintenance = _('Ongoing work invoiced by effort is of type "%(type)s".') % {
        "type": dict(Project.TYPE_CHOICES)[Project.MAINTENANCE]
    }
    return f"{internal} {maintenance}"


def _down_payment(project, *, acquisition):
    actions = [
        action(
            _("Create down payment invoice"),
            f"{project.urls['createinvoice']}?type={Invoice.DOWN_PAYMENT}",
            modal=False,
        )
    ]
    if project.accepted:
        note = _("Accepted offers: %(amount)s, logged: %(hours)s") % {
            "amount": currency(project.accepted),
            "hours": hours(project.logged),
        }
    else:
        note = " ".join((
            _("%(hours)s logged without accepted offer.")
            % {"hours": hours(project.logged)},
            acquisition,
        ))
        actions.append(action(_("Update"), project.urls["update"], modal=False))
    return item(project, note=note, actions=actions)


# Smaller differences in projected invoices aren't worth the trouble
PROJECTION_THRESHOLD = Decimal(500)


def _owned_projects(owner):
    return Project.objects.open().external().filter(owned_by_q(owner))


def _with(projects, values, attribute):
    """The projects with their value as ``attribute``, largest first"""
    result = list(Project.objects.filter(pk__in=values).select_related("owned_by"))
    for project in result:
        setattr(project, attribute, values[project.pk])
    return sorted(result, key=lambda project: -getattr(project, attribute))


def projections_missing(owner):
    """Projects whose accepted offers' gross margin hasn't been invoiced nor
    projected (the cash data's "not in planned invoicing"); invoices dated
    later this month count, like in the other sections"""
    projects = _owned_projects(owner)
    until = month_range()[1]
    missing = not_in_planned_invoicing(
        list(accepted_offers_by_project(projects)),
        projected_gross_margin(projects, invoiced_until=until),
        invoiced_until=until,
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
    """Projections of past months which haven't been invoiced yet, invoices
    dated later this month count (like in the key data)"""
    today = dt.date.today()
    this = (today.year, today.month)
    overdue = {}
    for row in projected_gross_margin(
        _owned_projects(owner), invoiced_until=month_range()[1]
    )["projects"]:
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
                capfirst(_("projected gross margin")),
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
                capfirst(_("projected gross margin")),
                project.urls["projected_invoices"],
                modal=False,
            )
        ],
    )


def without_budget(owner):
    """Open orders with logged hours but without budgeted hours or costs
    (nor budget transfers covering the logged work): their hours count as
    overdrawn right away"""
    projects = list(
        Project.objects
        .open()
        .filter(
            owned_by_q(owner),
            type=Project.ORDER,
        )
        .filter(Exists(LoggedHours.objects.filter(service__project=OuterRef("pk"))))
        .exclude(
            Exists(
                Service.objects
                .budgeted()
                .filter(project=OuterRef("pk"))
                .filter(Q(service_hours__gt=0) | Q(service_cost__gt=0))
            )
        )
        .annotate(
            logged=_sum_per_project(
                LoggedHours.objects.all(), "service__project", "hours", Z1
            )
        )
        .select_related("owned_by")
        .order_by("-logged", "pk")
    )
    covered = covered_by_transfers(projects)
    return [project for project in projects if project.pk not in covered]


def _without_budget(project, *, acquisition):
    return item(
        project,
        note=" ".join((
            _("%(hours)s logged, nothing budgeted.") % {"hours": hours(project.logged)},
            acquisition,
        )),
        actions=[
            action(_("Add service"), project.urls["createservice"]),
            action(_("Update"), project.urls["update"], modal=False),
        ],
    )


# Maintenance is invoiced regularly, work logged this long ago should be
MAINTENANCE_INVOICING_DAYS = 90
MAINTENANCE_INVOICING_THRESHOLD = Decimal(500)


def maintenance_not_invoiced(owner):
    """Open maintenance projects with entries older than 90 days which
    aren't on an invoice and logged work not invoiced of at least 500 (fixed
    amount invoices don't link entries)"""
    old = LoggedHours.objects.filter(
        service__project=OuterRef("pk"),
        invoice_service__isnull=True,
        rendered_on__lt=in_days(-MAINTENANCE_INVOICING_DAYS),
    )
    projects = list(
        Project.objects
        .open()
        .filter(
            owned_by_q(owner),
            type=Project.MAINTENANCE,
        )
        .filter(Exists(old))
        .annotate(
            oldest=Subquery(old.order_by("rendered_on").values("rendered_on")[:1])
        )
        .select_related("owned_by")
    )
    deltas = {
        row["project"].pk: row["delta"]
        # Invoices dated later this month count, like in the key data
        for row in project_budget_statistics(
            Project.objects.filter(pk__in=[project.pk for project in projects]),
            cutoff_date=month_range()[1],
        )["statistics"]
    }
    result = []
    for project in projects:
        project.not_invoiced = deltas.get(project.pk, Z2)
        if project.not_invoiced >= MAINTENANCE_INVOICING_THRESHOLD:
            result.append(project)
    return sorted(result, key=lambda project: project.oldest)


def _maintenance_not_invoiced(project):
    return item(
        project,
        note=_("Not invoiced: %(amount)s, oldest entry %(date)s")
        % {
            "amount": currency(project.not_invoiced),
            "date": local_date_format(project.oldest),
        },
        actions=[
            action(
                _("Create invoice"),
                f"{project.urls['createinvoice']}?type={Invoice.SERVICES}",
                modal=False,
            )
        ],
    )


# Projects without hours for this long and nothing left to invoice can be
# closed (old projects are closed after 60 days by themselves); internal
# projects are often used rarely, they get more time
READY_TO_CLOSE_DAYS = 21
READY_TO_CLOSE_INTERNAL_DAYS = 42
# Logged work not invoiced up to this value doesn't keep a project open
READY_TO_CLOSE_THRESHOLD = Decimal(100)


def ready_to_close(owner):
    """Open orders without hours or costs for three weeks and internal
    projects likewise for six weeks (or never logged on and created before), without
    planned work after this week, invoices in preparation, offers and deals
    waiting for a decision, whose projections, accepted offers and logged work have
    been invoiced and down payments worked off; not maintenance, nor the old
    projects"""
    cutoff = in_days(-READY_TO_CLOSE_DAYS)
    internal_cutoff = in_days(-READY_TO_CLOSE_INTERNAL_DAYS)
    # Hours and costs are activity
    logged = [
        model.objects.filter(service__project=OuterRef("pk"))
        for model in [LoggedHours, LoggedCost]
    ]
    projects = list(
        Project.objects
        .open()
        .filter(owned_by_q(owner))
        .filter(
            Q(type=Project.ORDER, created_at__date__lt=cutoff)
            | Q(type=Project.INTERNAL, created_at__date__lt=internal_cutoff)
        )
        .exclude(
            Q(type=Project.INTERNAL)
            & (
                Exists(logged[0].filter(rendered_on__gte=internal_cutoff))
                | Exists(logged[1].filter(rendered_on__gte=internal_cutoff))
            )
        )
        # Offers waiting for a decision are listed in their own section first
        .exclude(
            Exists(
                Offer.objects.filter(
                    project=OuterRef("pk"),
                    status__in=[Offer.IN_PREPARATION, Offer.OFFERED],
                )
            )
        )
        .exclude(Exists(logged[0].filter(rendered_on__gte=cutoff)))
        .exclude(Exists(logged[1].filter(rendered_on__gte=cutoff)))
        .exclude(
            Exists(
                Invoice.objects.filter(
                    project=OuterRef("pk"), status=Invoice.IN_PREPARATION
                )
            )
        )
        .exclude(pk__in=Project.objects.old_projects().values("pk"))
        .annotate(
            # NULLs are left out
            last_logged=Greatest(
                *(
                    Subquery(qs.order_by("-rendered_on").values("rendered_on")[:1])
                    for qs in logged
                )
            )
        )
        .select_related("owned_by")
    )
    planned = {
        work.project_id
        for work in PlannedWork.objects.filter(project__in=projects).after_this_week()
    } | {
        work.project_id
        for work in ExternalWork.objects.filter(project__in=projects).after_this_week()
    }
    projects = [project for project in projects if project.pk not in planned]
    # Closing would decline open deals with their decision ahead, the task
    # closing old projects keeps them open too
    deciding = {
        project_id
        for project_id, reasons in _blockers(projects, dt.date.today()).items()
        if any(reason.message == DECISION_EXPECTED for reason in reasons)
    }
    projects = [project for project in projects if project.pk not in deciding]
    external = [project for project in projects if project.type != Project.INTERNAL]
    statistics = {
        row["project"].pk: row
        # Invoices dated later this month count, like in the key data
        for row in project_budget_statistics(
            Project.objects.filter(pk__in=[project.pk for project in external]),
            cutoff_date=month_range()[1],
        )["statistics"]
    }
    # Down payments not applied to a final invoice yet may pay for work
    # which hasn't been done
    down_payments = set(
        Invoice.objects
        .invoiced()
        .filter(
            project__in=external,
            type=Invoice.DOWN_PAYMENT,
            down_payment_applied_to__isnull=True,
        )
        .values_list("project", flat=True)
    )

    def invoiced(project):
        if not (row := statistics.get(project.pk)):
            return True
        return (
            # Logged work invoiced
            row["delta"] <= READY_TO_CLOSE_THRESHOLD
            # Accepted offers invoiced (budget transferred in counts as
            # invoiced in the delta, it isn't owed by the customer)
            and row["accepted"] - row["invoiced"] <= READY_TO_CLOSE_THRESHOLD
            # Down payments worked off
            and (
                project.pk not in down_payments
                or row["delta"] >= -READY_TO_CLOSE_THRESHOLD
            )
        )

    projected = {
        row["project"].pk
        for row in projected_gross_margin(
            Project.objects.filter(pk__in=[project.pk for project in external]),
            invoiced_until=month_range()[1],
        )["projects"]
    }
    return [
        project
        for project in projects
        if project.type == Project.INTERNAL
        or (project.pk not in projected and invoiced(project))
    ]


def _ready_to_close(project):
    return item(
        project,
        note=_("Nothing logged since %(date)s")
        % {"date": local_date_format(project.last_logged)}
        if project.last_logged
        else _("Nothing logged"),
        actions=[action(_("Close project"), project.urls["close"])],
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

    user = owner if owner not in {None, EVERYONE} else None

    def has(feature):
        return viewer.features[feature] and (user is None or user.features[feature])

    rows = []
    if owner is not None and has(FEATURES.PLANNING):
        rows.append(
            _section(
                "planned-work",
                _("Provisional planned work in the near future"),
                user.urls["planning"] if user else reverse("planning_plannedwork_list"),
                PlannedWork.objects.maybe_actionable(
                    user=user, everyone=owner is EVERYONE
                ),
                _planned_work,
            )
        )
    if has(FEATURES.DEALS):
        rows.extend((
            _section(
                "deals",
                Deal._meta.verbose_name_plural,
                Deal.urls["list"],
                Deal.objects.maybe_actionable(**actionable(owner)),
                _deal,
            ),
            _section(
                "deals-closed-projects",
                _("Deals of closed projects"),
                Deal.urls["list"],
                Deal.objects.projects_closed(**actionable(owner)),
                _deal,
            ),
            _section(
                "deals-several-projects",
                _("Deals on several projects"),
                Deal.urls["list"],
                Deal.objects.on_several_projects(**actionable(owner)),
                _deal_on_several_projects,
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
        # Once, not per project
        acquisition_note = acquisition()
        # Listed in their own sections instead of the offers and invoices
        started = work_started(owner)
        no_email = list(without_email(owner))
        rows.extend((
            _section(
                "down-payments",
                _("Down payment missing"),
                Project.urls["list"],
                down_payment_missing(owner),
                partial(_down_payment, acquisition=acquisition_note),
            ),
            _section(
                "without-budget",
                _("Orders without budget"),
                Project.urls["list"],
                without_budget(owner),
                partial(_without_budget, acquisition=acquisition_note),
            ),
            _section(
                "maintenance-not-invoiced",
                _("Maintenance not invoiced"),
                Project.urls["list"],
                maintenance_not_invoiced(owner),
                _maintenance_not_invoiced,
            ),
            _section(
                "work-started",
                _("Work started, offer not accepted"),
                Offer.urls["list"],
                started,
                _work_started,
            ),
            _section(
                "offers",
                Offer._meta.verbose_name_plural,
                Offer.urls["list"],
                Offer.objects.maybe_actionable(
                    **actionable(owner), deals=has(FEATURES.DEALS)
                ).exclude(pk__in=[offer.pk for offer in started]),
                _offer,
            ),
            _section(
                "reminders-without-email",
                _("Reminders without email address"),
                reverse("invoices_reminders"),
                no_email,
                _without_email,
            ),
            _section(
                "invoices",
                Invoice._meta.verbose_name_plural,
                Invoice.urls["list"],
                Invoice.objects.maybe_actionable(**actionable(owner)).exclude(
                    pk__in=[invoice.pk for invoice in no_email]
                ),
                _invoice,
            ),
        ))
        if user is None:
            rows.append(
                _section(
                    "recurring-invoices",
                    RecurringInvoice._meta.verbose_name_plural,
                    RecurringInvoice.urls["list"],
                    RecurringInvoice.objects.maybe_actionable(),
                )
            )
    if owner is not None and has(FEATURES.PERSONNEL_ADMINISTRATION):
        rows.append(
            _section(
                "unconfirmed-absences",
                _("Unconfirmed paid leave"),
                Absence.urls["list"] + "?s=unconfirmed",
                Absence.objects.unconfirmed().select_related("user"),
            )
        )
    rows.extend((
        _section(
            "ready-to-close",
            _("Ready to close"),
            Project.urls["list"],
            ready_to_close(owner),
            _ready_to_close,
        ),
        _section(
            "old-projects",
            _("Old projects"),
            Project.urls["list"] + "?s=old-projects",
            Project.objects
            .old_projects()
            .filter(owned_by_q(owner))
            .select_related("owned_by"),
            _project,
        ),
    ))
    return sorted(
        (row for row in rows if row["items"]),
        key=lambda section: KEYS.index(section["key"]),
    )


# The order of the sections, the important ones first
KEYS = [
    "down-payments",
    "without-budget",
    "maintenance-not-invoiced",
    "work-started",
    "projections-overdue",
    "projections-missing",
    "planned-work",
    "deals",
    "deals-closed-projects",
    "deals-several-projects",
    "offers",
    "reminders-without-email",
    "invoices",
    "recurring-invoices",
    "unconfirmed-absences",
    "ready-to-close",
    "old-projects",
]


def all_sections(*, viewer):
    return sections(EVERYONE, viewer=viewer)


def count(sections):
    return sum(len(section["items"]) for section in sections)


# The start page shows the count of the user's recommendations; their page
# refreshes it
COUNT_TIMEOUT = 15 * 60


def _count_key(user):
    return f"cleanup-count-{user.pk}"


def cached_count(user):
    value = cache.get(_count_key(user))
    if value is None:
        value = refresh_count(user, sections(user, viewer=user))
    return value


def refresh_count(user, sections):
    value = count(sections)
    cache.set(_count_key(user), value, COUNT_TIMEOUT)
    return value


# Old projects have their own Monday mail (closing.py), with the closing date
NOT_MAILED = {"old-projects"}


def send_cleanup_mails(*, today=None):
    """Mondays: everyone with recommendations gets them by mail, with the
    actions on their clean-up page; bookkeeping (else the admins) also gets
    what people who left leave behind"""
    today = today or dt.date.today()
    if today.weekday() != 0:
        return
    responsible = User.objects.bookkeeping_or_admins()
    via_admins = not User.objects.with_feature(FEATURES.BOOKKEEPING)
    error = None
    for user in User.objects.active():
        try:
            _send_cleanup_mail(
                user, responsible=user in responsible, via_admins=via_admins
            )
        except Exception as exc:  # noqa: BLE001
            # Mail the others, fail afterwards
            error = error or exc
    if error:
        raise error


def _send_cleanup_mail(user, *, responsible, via_admins):
    # The sections' titles and notes too
    with override(user.language):
        rows = _mailed(sections(user, viewer=user))
        left = _mailed(sections(None, viewer=user)) if responsible else []
        if not rows and not left:
            return
        render_mail(
            "cleanup_mail",
            {
                "user": user,
                "sections": rows,
                "count": count(rows),
                "url": reverse("cleanup") + "?user=-1",
                "left": left,
                "left_count": count(left),
                "left_url": reverse("cleanup") + "?user=0",
                "admin_fallback_note": ADMIN_FALLBACK_NOTE
                if left and via_admins
                else "",
            },
            to=[user.email],
        ).send()


def _mailed(rows):
    return [section for section in rows if section["key"] not in NOT_MAILED]
