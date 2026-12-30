import datetime as dt
import operator
from collections import defaultdict
from functools import reduce
from urllib.parse import urlencode

from django import forms
from django.apps import apps
from django.contrib import messages
from django.db import connections
from django.db.models import Max
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from django.utils.text import capfirst
from django.utils.translation import gettext as _

from workbench import cleanup
from workbench.accounts.models import User
from workbench.audit.models import LoggedAction
from workbench.logbook import wrapped
from workbench.logbook.models import LoggedHours
from workbench.search import list_url, search_sources
from workbench.tools.formats import Z1, local_date_format
from workbench.tools.history import HISTORY, changes, generic_related
from workbench.tools.validation import in_days


# Long lists show their first entries, the others on request
OWN_HOURS_SHOWN = 10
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


def _own_hours(user):
    """The user's hours of today and of the last day before with hours (on
    Mondays usually Friday), if it's in the last seven days: those shown
    right away, the others, and the totals per day"""
    today = dt.date.today()
    queryset = LoggedHours.objects.filter(rendered_by=user)
    previous = queryset.filter(
        rendered_on__gte=in_days(-7), rendered_on__lt=today
    ).aggregate(Max("rendered_on"))["rendered_on__max"]
    hours = list(
        queryset
        .filter(rendered_on__in=[day for day in (today, previous) if day])
        .select_related("service__project__owned_by", "rendered_by", "timestamp")
        .order_by("-rendered_on", "-created_at")
    )
    totals = defaultdict(lambda: Z1)
    for logged in hours:
        totals[logged.rendered_on] += logged.hours
    return *split_more(hours, OWN_HOURS_SHOWN), totals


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

    own_hours, more_own_hours, own_totals = _own_hours(request.user)
    others_hours, more_others_hours = _others_hours(request.user)
    return render(
        request,
        "start.html",
        {
            "cleanup_count": cleanup.cached_count(request.user),
            "own_hours": own_hours,
            "more_own_hours": more_own_hours,
            "own_totals": own_totals,
            "others_hours": others_hours,
            "more_others_hours": more_others_hours,
            "birthdays": _birthdays(),
            "wrapped_year": wrapped.offered_year(),
        },
    )


def cleanup_page(request):
    """``user``: an active user's ID, ``-1`` for oneself, ``0`` for people
    who left, everyone if empty"""
    value = request.GET.get("user", "")
    choices = User.objects.choices(collapse_inactive=True, myself=True)
    if not value:
        sections = cleanup.all_sections(viewer=request.user)
    elif value == "0":
        sections = cleanup.sections(None, viewer=request.user)
    elif value == "-1":
        sections = cleanup.sections(request.user, viewer=request.user)
        cleanup.refresh_count(request.user, sections)
    else:
        try:
            owner = User.objects.active().get(pk=value)
        except User.DoesNotExist, ValueError:
            raise Http404 from None
        sections = cleanup.sections(owner, viewer=request.user)
        if owner == request.user:
            cleanup.refresh_count(request.user, sections)
    return render(
        request,
        "cleanup.html",
        {
            "owner_select": forms.Select(
                choices=choices,
                attrs={"class": "form-select", "aria-label": _("Responsible")},
            ).render("user", value),
            "sections": sections,
        },
    )


def search(request):
    results = []
    if q := request.GET.get("q", "").replace("\0", ""):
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
            if (value := request.GET.get(key, "")).isdecimal():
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
