import datetime as dt
import operator
from collections import defaultdict
from decimal import Decimal
from functools import partial, reduce
from itertools import chain

from django.core.exceptions import FieldDoesNotExist
from django.db.models.expressions import RawSQL
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext as _, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.audit.models import LoggedAction, audit_user_id
from workbench.awt.models import Absence
from workbench.contacts.models import Organization
from workbench.logbook.models import LoggedHours
from workbench.offers.models import Offer
from workbench.planning.forms import MILESTONE_COLORS
from workbench.planning.models import (
    ExternalWork,
    Milestone,
    PlannedWork,
    week_ranges,
)
from workbench.projects.models import Project
from workbench.tools.formats import days as days_format, local_date_format
from workbench.tools.mails import render_mail
from workbench.tools.validation import monday


# Users who logged hours on a project inside this timeframe still count as
# working on the project when determining who should hear about absences.
RECENTLY_WORKED_DAYS = 90


def change_object_key(action):
    return (action.table_name, int(action.row_data["id"]))


CREATE_AND_DELETE = "CREATE_AND_DELETE"
CREATE = "CREATE"
DELETE = "DELETE"
UPDATE = "UPDATE"


def change_type(actions):
    types = {a.action for a in actions}

    if {"I", "D"} <= types:
        return CREATE_AND_DELETE
    if {"D"} <= types:
        return DELETE
    if {"U"} == types:
        return UPDATE
    if {"I"} <= types:
        return CREATE
    # pragma: no cover
    raise NotImplementedError


def updated_fields(actions):
    return reduce(operator.or_, (a.changed_fields for a in actions), {})


def changed_back(actions, *, ignore=()):
    """Whether updates changed all values back to what they were, apart from
    the ignored fields"""
    return all(
        actions[0].row_data[field] == updated
        for field, updated in updated_fields(actions).items()
        if field not in ignore
    )


# Fields whose changes alone aren't mailed (``pretty_changes_work()`` leaves
# them out)
NOT_MAILED = {
    "planning_plannedwork": {"notes", "service_type_id"},
    "planning_externalwork": {"notes", "service_type_id"},
}


def without_changed_back(actions_by_object):
    """The objects and their actions, except for updates changing all values
    back to what they were or changing only fields which aren't mailed"""
    for key, actions in actions_by_object.items():
        if change_type(actions) != UPDATE or not changed_back(
            actions, ignore=NOT_MAILED.get(key[0], ())
        ):
            yield key, actions


def change_obj(
    type,
    actions,
    *,
    aux,
    pretty_changes=lambda x: x,
    pretty_deleted_object=lambda x: x,
):
    """Summarize all changes to one object for the planning digest."""
    if type in {CREATE_AND_DELETE, DELETE}:
        return (
            {
                "type": type,
                "pretty_type": _("Deleted")
                if type == DELETE
                else _("Created and deleted"),
                "final": actions[-1].row_data,
            }
            | aux
            | {
                "object": pretty_deleted_object(actions[-1].row_data),
            }
        )

    if "object" in aux and aux["object"] is None:
        # Deleted after the period
        final = pretty_deleted_object(actions[-1].new_row_data)
        aux = aux | {"object": f"{final} ({_('deleted since')})"}

    if type == CREATE:
        return {
            "type": type,
            "pretty_type": _("Created"),
        } | aux

    if type == UPDATE:
        updates = updated_fields(actions)
        # An older snapshot may predate a nullable field such as hours_per_week.
        original = actions[0].row_data
        return {
            "type": type,
            "pretty_type": _("Updated"),
            "changes": pretty_changes([
                {"field": field, "old": original.get(field), "new": updated}
                for field, updated in updates.items()
                # Changed back to what it was
                if original.get(field) != updated
            ]),
        } | aux

    # pragma: no cover
    raise NotImplementedError


def _date(value):
    return local_date_format(parse_date(value)) if value else _("<no value>")


def _color(value):
    if not value:
        return _("<no value>")
    return dict(MILESTONE_COLORS).get(value.lower(), value)


def pretty_changes_milestone():
    def prettifier(changes):
        def _row(row):
            try:
                field = Milestone._meta.get_field(row["field"])
            except FieldDoesNotExist:
                pass
            else:
                row["pretty_field"] = field.verbose_name

            if row["field"] in {"date", "phase_starts_on"}:
                row["old"] = _date(row["old"])
                row["new"] = _date(row["new"])

            elif row["field"] == "color":
                row["old"] = _color(row["old"])
                row["new"] = _color(row["new"])

            return row

        return [_row(row) for row in changes]

    return prettifier


def _weeks(weeks):
    """The ranges of weeks, so that a week removed in the middle shows"""
    w = [parse_date(week) for week in weeks[1:-1].split(",")]
    return ", ".join(
        f"{local_date_format(start)} - {local_date_format(end + dt.timedelta(days=6))}"
        for start, end in week_ranges(w)
    )


def _bool(value):
    return {"t": _("yes"), "f": _("no")}.get(value, value)


def _object(objects, value):
    return objects.get(int(value), value) if value else _("<no value>")


def pretty_changes_work(*, users, milestones, offers, projects):
    # The audit log is keyed by column (total_hours is planned_hours)
    fields = {field.column: field for field in PlannedWork._meta.concrete_fields}

    def prettifier(changes):
        def _row(row):
            if field := fields.get(row["field"]):
                row["pretty_field"] = field.verbose_name

            if row["field"] == "user_id":
                row["old"] = users.get(int(row["old"]), row["old"])
                row["new"] = users.get(int(row["new"]), row["new"])

            elif row["field"] == "project_id":
                row["old"] = projects.get(int(row["old"]), row["old"])
                row["new"] = projects.get(int(row["new"]), row["new"])

            elif row["field"] == "weeks":
                row["old"] = _weeks(row["old"])
                row["new"] = _weeks(row["new"])

            elif row["field"] == "milestone_id":
                row["old"] = _object(milestones, row["old"])
                row["new"] = _object(milestones, row["new"])

            elif row["field"] == "offer_id":
                row["old"] = _object(offers, row["old"])
                row["new"] = _object(offers, row["new"])

            elif row["field"] == "is_provisional":
                row["old"] = _bool(row["old"])
                row["new"] = _bool(row["new"])

            # Either the total or the hours per week
            elif row["field"] in {"planned_hours", "hours_per_week"}:
                row["old"] = row["old"] or _("<no value>")
                row["new"] = row["new"] or _("<no value>")

            return row

        return [
            _row(row)
            for row in changes
            if row["field"] not in NOT_MAILED["planning_plannedwork"]
        ]

    return prettifier


def pretty_changes_external_work(*, organizations, milestones, projects):
    fields = {field.column: field for field in ExternalWork._meta.concrete_fields}

    def prettifier(changes):
        def _row(row):
            if field := fields.get(row["field"]):
                row["pretty_field"] = field.verbose_name

            if row["field"] == "provided_by_id":
                row["old"] = _object(organizations, row["old"])
                row["new"] = _object(organizations, row["new"])

            elif row["field"] == "project_id":
                row["old"] = _object(projects, row["old"])
                row["new"] = _object(projects, row["new"])

            elif row["field"] == "weeks":
                row["old"] = _weeks(row["old"])
                row["new"] = _weeks(row["new"])

            elif row["field"] == "milestone_id":
                row["old"] = _object(milestones, row["old"])
                row["new"] = _object(milestones, row["new"])

            return row

        return [
            _row(row)
            for row in changes
            if row["field"] not in NOT_MAILED["planning_externalwork"]
        ]

    return prettifier


def pretty_deleted_milestone(x):
    return f"{x['title']} ({_date(x['date'])})"


def pretty_deleted_object_external_work(x, *, organizations):
    provided_by = _object(organizations, x["provided_by_id"])
    return f"{x['title']} ({provided_by}, {_weeks(x['weeks'])})"


def pretty_deleted_object_work(x, *, users):
    u = users.get(int(x["user_id"]))
    u = u.get_short_name() if u else x["user_id"]
    weeks = _weeks(x["weeks"])
    # Either the total or the hours per week (older rows have no such key)
    h = (
        f"{x['planned_hours']}h"
        if x.get("planned_hours")
        else _("%sh per week") % x.get("hours_per_week")
    )
    return f"{x['title']} ({u}, {h}, {weeks})"


def _actions(since, until, **filters):
    """Audit log entries of the period (open-ended without ``until``)"""
    actions = LoggedAction.objects.filter(created_at__gte=since, **filters)
    return actions.filter(created_at__lt=until) if until else actions


def _by_id(queryset, actions_by_object):
    """The objects of the queryset's table changed, by ID"""
    table = queryset.model._meta.db_table
    return queryset.in_bulk([pk for name, pk in actions_by_object if name == table])


def _deleted_since(since, table, pretty):
    """Descriptions of the deleted objects by ID, work keeps naming them"""
    return {
        int(action.row_data["id"]): pretty(action.row_data)
        for action in _actions(since, None, table_name=table, action="D")
    }


def _providers(actions):
    """The organizations providing the external work of the actions, before
    and after them"""
    return Organization.objects.in_bulk({
        int(value)
        for action in actions
        if action.table_name == "planning_externalwork"
        for value in [
            action.row_data.get("provided_by_id"),
            (action.changed_fields or {}).get("provided_by_id"),
        ]
        if value
    })


def changes(*, since, until=None):
    users = {user.id: user for user in User.objects.all()}
    queryset = _actions(
        since,
        until,
        table_name__in=[
            "planning_milestone",
            "planning_plannedwork",
            "planning_externalwork",
        ],
    ).order_by("created_at", "event_id")
    projects = {
        project.id: project
        for project in Project.objects.filter(
            id__in={action.row_data["project_id"] for action in queryset}
            | {
                action.changed_fields["project_id"]
                for action in queryset
                if action.changed_fields and "project_id" in action.changed_fields
            }
        ).select_related("owned_by")
    }

    def project_for_action(action, *, current=False):
        """The project of the row before the action, or after it"""
        project_id = int(
            action.changed_fields["project_id"]
            if current
            and action.changed_fields
            and "project_id" in action.changed_fields
            else action.row_data["project_id"]
        )
        if project_id not in projects:
            projects[project_id] = Project(
                id=int(project_id),
                created_at=timezone.now(),
                _code=0,
                title="<Deleted>",
                owned_by=User(id=0),
            )
        return projects[project_id]

    actions_by_object = defaultdict(list)

    for action in queryset:
        key = change_object_key(action)
        actions_by_object[key].append(action)

    milestones_by_id = _by_id(Milestone.objects.all(), actions_by_object)
    work_by_id = _by_id(PlannedWork.objects.all(), actions_by_object)

    external_work_by_id = _by_id(
        ExternalWork.objects.select_related("provided_by"), actions_by_object
    )
    organizations = _providers(queryset)

    # Changes of milestones and external work concern everyone planned on
    # the project
    milestones = defaultdict(list)
    changes = defaultdict(lambda: defaultdict(lambda: {"objects": []}))
    project_milestones = _deleted_since(
        since, "planning_milestone", pretty_deleted_milestone
    ) | {m.id: m for m in Milestone.objects.filter(project__in=projects.keys())}
    project_offers = _deleted_since(
        since, Offer._meta.db_table, operator.itemgetter("title")
    ) | {
        o.id: o
        for o in Offer.objects.filter(project__in=projects.keys()).select_related(
            "owned_by", "project"
        )
    }

    # The objects and their formatting of the changes concerning everyone
    # planned on the project
    project_wide = {
        "planning_milestone": (
            milestones_by_id,
            {
                "pretty_changes": pretty_changes_milestone(),
                "pretty_deleted_object": pretty_deleted_milestone,
            },
        ),
        "planning_externalwork": (
            external_work_by_id,
            {
                "pretty_changes": pretty_changes_external_work(
                    organizations=organizations,
                    milestones=project_milestones,
                    projects=projects,
                ),
                "pretty_deleted_object": partial(
                    pretty_deleted_object_external_work,
                    organizations=organizations,
                ),
            },
        ),
    }

    for key, actions in without_changed_back(actions_by_object):
        type = change_type(actions)
        # Work moved to another project is reported there, or on the project
        # it has been moved from if the other one has no planning mails
        project = next(
            (
                project
                for project in [
                    project_for_action(actions[-1], current=True),
                    *(project_for_action(action) for action in reversed(actions)),
                ]
                if not project.suppress_planning_update_mails
            ),
            None,
        )
        if project is None:
            continue
        # Changes without a user (migrations, the shell) aren't attributed
        by = set(filter(None, (users.get(audit_user_id(a.user_name)) for a in actions)))

        if key[0] in project_wide:
            objects, formatting = project_wide[key[0]]
            milestones[project].append(
                change_obj(
                    type,
                    actions,
                    aux={"object": objects.get(key[1]), "by": by},
                    **formatting,
                )
            )

        elif key[0] == "planning_plannedwork":
            obj = change_obj(
                type,
                actions,
                aux={"object": work_by_id.get(key[1]), "by": by},
                pretty_changes=pretty_changes_work(
                    users=users,
                    milestones=project_milestones,
                    offers=project_offers,
                    projects=projects,
                ),
                pretty_deleted_object=partial(pretty_deleted_object_work, users=users),
            )
            affected = (
                {users.get(int(a.row_data["user_id"])) for a in actions}
                | {
                    users.get(int(a.changed_fields["user_id"]))
                    for a in actions
                    if a.changed_fields and "user_id" in a.changed_fields
                }
                | {project.owned_by}
                # The owners of the projects it has been moved from
                | {project_for_action(a).owned_by for a in actions}
            )
            for user in affected:
                # None if they have been deleted since
                if user and user.id:
                    changes[user][project]["objects"].append(obj)

        else:  # pragma: no cover
            raise NotImplementedError

    # Affected users are all those with planned work on the milestones' and
    # external work's projects
    affected = {
        p: {p.owned_by}
        | {
            w.user
            for w in p.planned_work.annotate(
                max_weeks=RawSQL(
                    "(select max(elements) from unnest(weeks) elements)", ()
                )
            ).filter(max_weeks__gte=dt.date.today())
        }
        for p in Project.objects.filter(id__in=[p.id for p in milestones])
    }

    for project, affected_users in affected.items():
        for user in affected_users:
            if user.id:
                changes[user][project]["objects"].extend(milestones[project])

    for user_changes in changes.values():
        for project_changes in user_changes.values():
            project_changes["by"] = sorted(
                reduce(
                    operator.or_,
                    (obj["by"] for obj in project_changes["objects"]),
                    set(),
                )
            )

    return dict(changes)


def _public_reasons():
    """Everyone may know that someone is sick, but not the description"""
    return dict(Absence.REASON_CHOICES)


def pretty_changes_absence(*, users):
    reasons = _public_reasons()

    def prettifier(changes):
        def _row(row):
            try:
                field = Absence._meta.get_field(row["field"])
            except FieldDoesNotExist:
                pass
            else:
                row["pretty_field"] = field.verbose_name

            if row["field"] == "user_id":
                row["old"] = users.get(int(row["old"]), row["old"])
                row["new"] = users.get(int(row["new"]), row["new"])

            elif row["field"] in {"starts_on", "ends_on"}:
                row["old"] = _date(row["old"])
                row["new"] = _date(row["new"])

            elif row["field"] == "reason":
                row["old"] = reasons.get(row["old"], row["old"])
                row["new"] = reasons.get(row["new"], row["new"])

            return row

        return [
            _row(row)
            for row in changes
            # Both fields are derived from the reason, the description may
            # contain health data, confirming paid leave doesn't change it.
            if row["field"]
            not in {
                "is_vacation",
                "is_working_time",
                "description",
                "confirmed_at",
                "confirmed_by_id",
            }
        ]

    return prettifier


def pretty_absence(x, *, users, hide_description=False):
    user = users.get(int(x["user_id"]))
    user = user.get_short_name() if user else x["user_id"]
    starts_on, ends_on = parse_date(x["starts_on"]), parse_date(x["ends_on"] or "")
    period = (
        f"{local_date_format(starts_on)} - {local_date_format(ends_on)}"
        if ends_on and ends_on != starts_on
        else local_date_format(starts_on)
    )
    reason = _public_reasons().get(x["reason"], x["reason"])
    absence = f"{user}: {reason}, {period} ({days_format(Decimal(x['days']))})"
    # The description of sickness absences may be health data
    if x["description"] and x["reason"] != Absence.SICKNESS and not hide_description:
        return f"{absence} {x['description']}"
    return absence


def absence_touches_future(actions, *, today):
    """Absences which are completely in the past do not concern the planning"""
    return any(
        (end := data["ends_on"] or data["starts_on"]) and parse_date(end) >= today
        for action in actions
        for data in (action.row_data, action.new_row_data)
    )


def project_involvement(*, today):
    """
    Return projects and the users involved in them

    Involved means either being planned on the project now or in the future, or
    having worked on the project recently. Project owners are involved in their
    own projects as soon as anyone else is.
    """
    projects = {
        project.id: project
        for project in Project.objects
        .open()
        .filter(suppress_planning_update_mails=False)
        .select_related("owned_by")
    }
    planned = (
        PlannedWork.objects
        .filter(project__in=projects.keys())
        .annotate(
            max_weeks=RawSQL("(select max(elements) from unnest(weeks) elements)", ())
        )
        .filter(max_weeks__gte=today)
        .values_list("project_id", "user_id")
    )
    worked = (
        LoggedHours.objects
        .filter(
            service__project__in=projects.keys(),
            rendered_on__gte=today - dt.timedelta(days=RECENTLY_WORKED_DAYS),
        )
        .values_list("service__project_id", "rendered_by_id")
        .distinct()
    )

    involved = defaultdict(set)
    for project_id, user_id in chain(planned, worked):
        involved[project_id].add(user_id)
    # Owners are only involved in projects where something is happening --
    # otherwise long-forgotten open projects would pad everyone's mail.
    for project_id, user_ids in involved.items():
        user_ids.add(projects[project_id].owned_by_id)
    return projects, involved


def _absence_change(actions, *, users, today):
    """The change of an absence for the planning mails, or None"""
    final = actions[-1].new_row_data
    type = change_type(actions)
    # Working time corrections aren't absences anyone has to plan around.
    # Absences changed into corrections are gone, they are reported as
    # deleted with their former values (the new ones are only visible to
    # the person and HR)
    deleted_as_correction = None
    if final["reason"] == Absence.CORRECTION:
        # Also if deleted afterwards
        if type == CREATE or actions[0].row_data["reason"] == Absence.CORRECTION:
            return None
        deleted_as_correction = actions[0].row_data
    if not absence_touches_future(actions, today=today):
        return None

    # Also if the reason has been changed from sickness to another reason
    was_sickness = any(
        data["reason"] == Absence.SICKNESS
        for action in actions
        for data in (action.row_data, action.new_row_data)
    )
    by = sorted(filter(None, (users.get(audit_user_id(a.user_name)) for a in actions)))
    if deleted_as_correction:
        return {
            "type": DELETE if type != CREATE_AND_DELETE else type,
            "pretty_type": _("Deleted")
            if type != CREATE_AND_DELETE
            else _("Created and deleted"),
            "final": deleted_as_correction,
            "object": pretty_absence(
                deleted_as_correction, users=users, hide_description=was_sickness
            ),
            "by": by,
        }

    # Former working time corrections are reported as created, their old
    # values are only visible to the person and HR
    if type == UPDATE and any(
        data["reason"] == Absence.CORRECTION
        for action in actions
        for data in (action.row_data, action.new_row_data)
    ):
        type = CREATE
    obj = change_obj(
        type,
        actions,
        aux={
            "object": pretty_absence(final, users=users, hide_description=was_sickness),
            "by": by,
        },
        pretty_changes=pretty_changes_absence(users=users),
        pretty_deleted_object=partial(
            pretty_absence, users=users, hide_description=was_sickness
        ),
    )
    # E.g. only confirmed
    if obj["type"] == UPDATE and not obj["changes"]:
        return None
    return obj


def absence_changes(*, since, until=None):
    """
    Absence changes of people one shares projects with

    Everyone involved in a project (see :func:`project_involvement`) hears about
    the absences of everyone else involved in the same project, the project
    owner included -- in both directions.
    """
    today = dt.date.today()
    users = {user.id: user for user in User.objects.all()}
    actions_by_object = defaultdict(list)

    for action in _actions(since, until, table_name="awt_absence"):
        actions_by_object[change_object_key(action)].append(action)

    if not actions_by_object:
        return {}

    _, involved = project_involvement(today=today)
    project_ids_of_user = defaultdict(list)
    for project_id, user_ids in involved.items():
        for user_id in user_ids:
            project_ids_of_user[user_id].append(project_id)

    changes = defaultdict(list)

    for actions in actions_by_object.values():
        if not (obj := _absence_change(actions, users=users, today=today)):
            continue

        # The absence may have been moved from one user to the other.
        absent = {
            int(data["user_id"])
            for action in actions
            for data in (action.row_data, action.new_row_data)
        }
        recipients = set()
        for user_id in absent:
            for project_id in project_ids_of_user[user_id]:
                for recipient_id in involved[project_id]:
                    if recipient := users.get(recipient_id):
                        recipients.add(recipient)

        for recipient in recipients:
            changes[recipient].append(obj)

    return {
        user: sorted(user_changes, key=lambda obj: obj["object"])
        for user, user_changes in changes.items()
    }


def start_of_monday():
    return timezone.make_aware(dt.datetime.combine(monday(), dt.time.min))


def changes_mails():
    # Only on mondays
    if dt.date.today().weekday() != 0:
        return

    # Last week, changes made this Monday before the mail come next Monday
    until = start_of_monday()
    since = until - dt.timedelta(days=7)
    # The texts of the changes are in the recipient's language
    languages = sorted(set(User.objects.active().values_list("language", flat=True)))
    error = None
    for language in languages:
        with override(language):
            failed = _send_changes_mails(
                changes(since=since, until=until),
                absence_changes(since=since, until=until),
                language=language,
            )
            error = error or failed
    if error:
        raise error


def _send_changes_mails(c, a, *, language):
    """Mail the changes, a failing mail doesn't stop the others: returns
    the first error"""
    error = None
    for user in sorted(set(c) | set(a)):
        if not user.is_active or user.language != language:
            continue
        if not user.features[FEATURES.PLANNING]:
            continue
        # No mail listing only the recipient's own changes
        objects = [
            obj for project in c.get(user, {}).values() for obj in project["objects"]
        ] + a.get(user, [])
        if all(set(obj["by"]) == {user} for obj in objects):
            continue
        # Replies go to the others who made the changes
        by = sorted({
            other.email
            for obj in objects
            for other in obj["by"]
            if other != user and other.is_active
        })
        mail = render_mail(
            "planning/changes_mail",
            {
                "user": user,
                "changes": sorted(c.get(user, {}).items()),
                "absences": a.get(user, []),
            },
            to=[user.email],
            reply_to=by or [user.email],
        )
        try:
            mail.send()
        except Exception as exc:  # noqa: BLE001
            # Mail the others, fail afterwards
            error = error or exc
    return error
