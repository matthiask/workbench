"""Clean-up: recommendations with the actions settling them, per person
(specs/cleanup.md)

``sections(owner, viewer=...)`` lists them for a user or, with ``owner=None``,
what people who left leave behind; the viewer only sees what their features
allow. Each item has its object, an optional note and its actions (dialogs
where possible, else links)."""

from django.db.models import Q
from django.utils.translation import gettext as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.awt.models import Absence
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.offers.models import Offer
from workbench.planning.models import PlannedWork
from workbench.projects.models import Project
from workbench.tools.formats import hours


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
    if has(FEATURES.CONTROLLING):
        rows.extend((
            _section(
                "offers",
                Offer._meta.verbose_name_plural,
                Offer.urls["list"],
                Offer.objects.maybe_actionable(
                    user=owner, shared=shared, deals=has(FEATURES.DEALS)
                ),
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
    return [row for row in rows if row["items"]]


# The order of sections(), also when merging
KEYS = [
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
