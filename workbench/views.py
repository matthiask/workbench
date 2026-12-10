import datetime as dt
import operator
from functools import reduce
from urllib.parse import urlencode

from django.apps import apps
from django.contrib import messages
from django.db import connections
from django.db.models import Q
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils.text import capfirst
from django.utils.translation import gettext as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.audit.models import LoggedAction
from workbench.awt.models import Absence
from workbench.deals.models import Deal
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.logbook.models import LoggedHours
from workbench.offers.models import Offer
from workbench.planning.models import PlannedWork
from workbench.projects.models import Project
from workbench.search import list_url, search_sources
from workbench.tools.formats import local_date_format
from workbench.tools.history import HISTORY, changes, generic_related
from workbench.tools.validation import in_days


# Long categories show their first entries, the others on request
NEEDS_ACTION_SHOWN = 3
OTHERS_HOURS_SHOWN = 10
OTHERS_HOURS_LIMIT = 30
SEARCH_SHOWN = 5
SEARCH_LIMIT = 100


def split_more(objects, shown):
    """The objects shown right away and those shown with the button of
    ``_show_more.html``; "Show 1 more" would take as much space as the
    object itself"""
    objects = list(objects)
    if len(objects) > shown + 1:
        return objects[:shown], objects[shown:]
    return objects, []


def _needs_action(user, *, viewer=None, shared=True):
    """What the user should act on, of what the viewer may see too. Without
    ``shared`` the lists everyone with the feature sees (``_shared_needs_action()``)
    are left out"""

    def has(feature):
        return user.features[feature] and (viewer is None or viewer.features[feature])

    rows = []
    if has(FEATURES.PLANNING):
        rows.append({
            "type": "provisional_planned_work",
            "verbose_name_plural": _("Provisional planned work in the near future"),
            "url": user.urls["planning"],
            "objects": PlannedWork.objects.maybe_actionable(user=user),
        })
    if has(FEATURES.DEALS):
        rows.extend((
            {
                "type": "deals",
                "verbose_name_plural": Deal._meta.verbose_name_plural,
                "url": Deal.urls["list"],
                "objects": Deal.objects.maybe_actionable(user=user, shared=shared),
            },
            {
                "type": "deals",
                "verbose_name_plural": _("Deals of closed projects"),
                "url": Deal.urls["list"],
                "objects": Deal.objects.projects_closed(user=user, shared=shared),
            },
        ))
    if has(FEATURES.CONTROLLING):
        rows.extend((
            {
                "type": "offers",
                "verbose_name_plural": Offer._meta.verbose_name_plural,
                "url": Offer.urls["list"],
                "objects": Offer.objects.maybe_actionable(user=user, shared=shared),
            },
            {
                "type": "invoices",
                "verbose_name_plural": Invoice._meta.verbose_name_plural,
                "url": Invoice.urls["list"],
                "objects": Invoice.objects.maybe_actionable(user=user, shared=shared),
            },
        ))
        if shared:
            rows.append(_recurring_invoices_row())
    if shared and has(FEATURES.PERSONNEL_ADMINISTRATION):
        rows.append(_unconfirmed_absences_row())
    rows.append({
        "type": "old_projects",
        "verbose_name_plural": _("Old projects"),
        "url": Project.urls["list"] + "?s=old-projects",
        "objects": Project.objects
        .old_projects()
        .filter(
            Q(owned_by=user) | Q(owned_by__is_active=False)
            if shared
            else Q(owned_by=user)
        )
        .select_related("owned_by"),
    })
    return _split_rows(rows)


def _shared_needs_action(viewer):
    """The lists of ``_needs_action()`` which are the same for everyone with
    the feature: what people who left leave behind, and paid leave to
    confirm"""
    rows = []
    if viewer.features[FEATURES.DEALS]:
        rows.extend((
            {
                "type": "deals",
                "verbose_name_plural": _("Deals of people who left"),
                "url": Deal.urls["list"],
                "objects": Deal.objects.maybe_actionable(),
            },
            {
                "type": "deals",
                "verbose_name_plural": _("Deals of closed projects of people who left"),
                "url": Deal.urls["list"],
                "objects": Deal.objects.projects_closed(shared=True),
            },
        ))
    if viewer.features[FEATURES.CONTROLLING]:
        rows.extend((
            {
                "type": "offers",
                "verbose_name_plural": _("Offers of people who left"),
                "url": Offer.urls["list"],
                "objects": Offer.objects.maybe_actionable(
                    deals=viewer.features[FEATURES.DEALS]
                ),
            },
            {
                "type": "invoices",
                "verbose_name_plural": _("Overdue invoices of people who left"),
                "url": Invoice.urls["list"],
                "objects": Invoice.objects.maybe_actionable(),
            },
            _recurring_invoices_row(),
        ))
    if viewer.features[FEATURES.PERSONNEL_ADMINISTRATION]:
        rows.append(_unconfirmed_absences_row())
    rows.append({
        "type": "old_projects",
        "verbose_name_plural": _("Old projects of people who left"),
        "url": Project.urls["list"] + "?s=old-projects",
        "objects": Project.objects
        .old_projects()
        .filter(owned_by__is_active=False)
        .select_related("owned_by"),
    })
    return _split_rows(rows)


def _recurring_invoices_row():
    return {
        "type": "recurringinvoices",
        "verbose_name_plural": RecurringInvoice._meta.verbose_name_plural,
        "url": RecurringInvoice.urls["list"],
        "objects": RecurringInvoice.objects.maybe_actionable(),
    }


def _unconfirmed_absences_row():
    return {
        "type": "unconfirmed_absences",
        "verbose_name_plural": _("Unconfirmed paid leave"),
        "url": Absence.urls["list"] + "?s=unconfirmed",
        "objects": Absence.objects.unconfirmed().select_related("user"),
    }


def _split_rows(rows):
    for row in rows:
        row["objects"], row["more"] = split_more(row["objects"], NEEDS_ACTION_SHOWN)
    return [row for row in rows if row["objects"]]


def _todays_hours(user):
    return (
        LoggedHours.objects
        .filter(rendered_by=user, rendered_on=dt.date.today())
        .select_related("service__project__owned_by", "rendered_by", "timestamp")
        .order_by("-created_at")[:15]
    )


def _others_hours(user):
    """What the others are doing, the user's own hours are listed separately"""
    return split_more(
        LoggedHours.objects
        .filter(rendered_on__gte=in_days(-7))
        .exclude(rendered_by=user)
        .select_related("service__project", "rendered_by")
        .order_by("-created_at")[:OTHERS_HOURS_LIMIT],
        OTHERS_HOURS_SHOWN,
    )


def _birthdays():
    with connections["default"].cursor() as cursor:
        cursor.execute(
            """
SELECT
    id, given_name, family_name, date_of_birth, year_of_birth_unknown, is_active_user
FROM (
    SELECT
        p.id,
        given_name,
        family_name,
        date_of_birth,
        year_of_birth_unknown,
        u.is_active AS is_active_user,
        -- Days since the last and until the next birthday (calendar years,
        -- 29 February is on the 28th in other years)
        %(today)s - (date_of_birth + make_interval(
            years => extract(year FROM age(%(today)s, date_of_birth))::int
        ))::date AS since,
        (date_of_birth + make_interval(
            years => extract(year FROM age(%(today)s, date_of_birth))::int + 1
        ))::date - %(today)s AS until
    FROM contacts_person p
    LEFT OUTER JOIN accounts_user u ON p.id=u.person_id
    WHERE date_of_birth is not null AND is_archived=FALSE
) AS subquery
WHERE since < 7 OR until <= 15
-- The recent ones first, then the next ones
ORDER BY CASE WHEN since < 7 THEN since ELSE -until END DESC
            """,
            {"today": dt.date.today()},
        )
        return [
            {
                "id": row[0],
                "given_name": row[1],
                "family_name": row[2],
                "birthday": local_date_format(row[3], fmt="d.m." if row[4] else None),
                "is_active_user": row[5],
            }
            for row in cursor
        ]


def start(request):
    request.user.take_a_break_warning(request=request)
    request.user.unlogged_timestamps_warning(request=request)

    others_hours, more_others_hours = _others_hours(request.user)
    return render(
        request,
        "start.html",
        {
            "needs_action": _needs_action(request.user),
            "todays_hours": _todays_hours(request.user),
            "others_hours": others_hours,
            "more_others_hours": more_others_hours,
            "birthdays": _birthdays(),
        },
    )


def needs_action(request):
    return render(
        request,
        "needs_action.html",
        {
            "shared_needs_action": _shared_needs_action(request.user),
            "needs_action_list": [
                {
                    "user": user,
                    "needs_action": _needs_action(
                        user, viewer=request.user, shared=False
                    ),
                }
                for user in User.objects.active()
            ],
        },
    )


def search(request):
    results = []
    if q := request.GET.get("q", ""):
        sources = search_sources(request.user)
        for queryset in sources:
            objects = list(queryset.search(q)[: SEARCH_LIMIT + 1])
            shown, more = split_more(objects[:SEARCH_LIMIT], SEARCH_SHOWN)
            results.append({
                "id": queryset.model._meta.model_name,
                "verbose_name_plural": queryset.model._meta.verbose_name_plural,
                "url": list_url(queryset.model, q),
                "count": len(objects[:SEARCH_LIMIT]),
                "objects": shown,
                "more": more,
                "truncated": len(objects) > SEARCH_LIMIT,
            })
    else:
        messages.error(request, _("Search query missing."))

    return render(
        request,
        "search.html",
        {
            "query": q,
            "results": results,
            "found": any(result["count"] for result in results),
        },
    )


# Including the tables of many-to-many relations, e.g. of deals and offers
DB_TABLE_TO_MODEL = {
    model._meta.db_table: model for model in apps.get_models(include_auto_created=True)
}


def history(request, db_table, attribute, id):
    try:
        model = DB_TABLE_TO_MODEL[db_table]
        cfg = HISTORY[model]
    except KeyError as exc:
        raise Http404 from exc

    if callable(cfg):
        cfg = cfg(request.user)
    fields = cfg.get("fields", set())

    # Only relations the user may see (or generic relations), no lookups.
    # Several relations joined with + match any of them, e.g. budget
    # transfers away from a project and to it.
    attributes = attribute.split("+")
    if attribute != "id":
        for name in attributes:
            field = next(
                (f for f in model._meta.concrete_fields if f.attname == name), None
            )
            if not field or not (
                (field.is_relation and field.name in fields)
                or (name == "object_id" and cfg.get("generic"))
            ):
                raise Http404

    instance = None
    title = None
    related = []

    if attribute == "id":
        try:
            instance = model._base_manager.get(**{attribute: id})
        except Exception:  # noqa: BLE001
            instance = None
            title = model._meta.verbose_name

        related = [
            (
                capfirst(model._meta.verbose_name_plural),
                reverse(
                    "history",
                    args=(
                        model._meta.db_table,
                        attribute
                        if isinstance(attribute, str)
                        else "+".join(attribute),
                        id,
                    ),
                )
                + (f"?{urlencode(filters[0])}" if filters else ""),
            )
            for model, attribute, *filters in [
                *cfg.get("related", []),
                *generic_related(model, request.user),
            ]
        ]
    else:
        title = _("%(model)s with %(attribute)s=%(id)s") % {
            "model": capfirst(model._meta.verbose_name_plural),
            "attribute": " / ".join(attributes),
            "id": id,
        }

    filters = {}
    if attribute != "id":
        # Generic relations need the content type too
        for key in cfg.get("generic", ()):
            if (value := request.GET.get(key, "")).isdigit():
                filters[key] = value
    actions = LoggedAction.objects.for_model(model).with_data(**filters)
    actions = reduce(
        operator.or_, (actions.with_data(**{name: id}) for name in attributes)
    )
    if restrict := cfg.get("actions"):
        actions = restrict(actions)
    if instance and (allow := cfg.get("allow")) and not allow(instance):
        raise Http404

    return render(
        request,
        "history_modal.html",
        {
            "instance": instance,
            "title": title,
            "changes": changes(model, fields, actions),
            "related": related,
        },
    )
