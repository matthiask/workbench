"""Anonymizing users ten years after they were deactivated

Personnel administration is notified at least 30 days ahead. The user stays
as a placeholder so that logged hours, owners and the figures still add up;
their working time data (absences, vacation day overrides, breaks,
timestamps), their name, initials, email and the history containing them
are removed. Employments stay for the full time equivalents, their notes are
emptied. See ``specs/anonymize-users.md``."""

import datetime as dt

from django.contrib.admin.models import LogEntry
from django.contrib.auth.hashers import make_password
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.db.models import Max, Q
from django.utils.crypto import get_random_string
from django.utils.translation import override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import APIToken, User
from workbench.audit.models import LoggedAction
from workbench.awt.models import Absence, Employment, VacationDaysOverride
from workbench.contacts.models import (
    NewsletterOutreach,
    Organization,
    Person,
    archive_organization_without_people,
    person_in_use,
)
from workbench.logbook.models import Break
from workbench.projects.models import InternalTypeUser
from workbench.timer.models import Timestamp
from workbench.tools.mails import render_mail
from workbench.tools.validation import month_range


ANONYMIZE_AFTER_YEARS = 10
NOTICE_DAYS = 30

# Audited tables with rows of the user (``user_id``) whose history goes too
USER_TABLES = [
    Absence,
    Break,
    Employment,
    InternalTypeUser,
    VacationDaysOverride,
]


def years_later(day, years):
    """The same day ``years`` later, February 29th becomes the 28th"""
    if (day.month, day.day) == (2, 29):
        day = day.replace(day=28)
    return day.replace(year=day.year + years)


def complete_since():
    """The first day whose working time data (absences, internal types) is
    complete: ten years ago, or later if someone anonymized was deactivated
    before their employment ended"""
    earliest = years_later(dt.date.today(), -ANONYMIZE_AFTER_YEARS)
    last = Employment.objects.filter(
        user__anonymized_on__isnull=False, date_until__lt=dt.date.max
    ).aggregate(last=Max("date_until"))["last"]
    if last and last >= earliest:
        return last + dt.timedelta(days=1)
    return earliest


def announce_anonymization():
    """Personnel administration (or the admins if nobody has it) learns
    which users will be anonymized: those due by the end of the month and
    not announced yet, anonymized at least ``NOTICE_DAYS`` later"""
    today = dt.date.today()
    cutoff = years_later(month_range(today)[1], -ANONYMIZE_AFTER_YEARS)
    users = list(
        User.objects.filter(
            is_active=False,
            anonymized_on=None,
            anonymize_on=None,
            deactivated_on__lte=cutoff,
        ).order_by("deactivated_on", "pk")
    )
    recipients = User.objects.with_feature(FEATURES.PERSONNEL_ADMINISTRATION) or list(
        User.objects.active().filter(is_admin=True)
    )
    if not users or not recipients:
        return

    earliest = today + dt.timedelta(days=NOTICE_DAYS)
    for user in users:
        user.anonymize_on = max(
            years_later(user.deactivated_on, ANONYMIZE_AFTER_YEARS), earliest
        )

    # A failing mail doesn't keep the others from being sent
    sent, error = False, None
    for recipient in recipients:
        try:
            with override(recipient.language):
                render_mail(
                    "accounts/anonymization_notice",
                    {"users": users, "years": ANONYMIZE_AFTER_YEARS},
                    to=[recipient.email],
                ).send()
        except Exception as exc:  # noqa: BLE001
            error = error or exc
        else:
            sent = True

    # Only once announced to someone: if every mail failed, they're
    # announced again the next day
    if sent:
        for user in users:
            User.objects.filter(pk=user.pk).update(anonymize_on=user.anonymize_on)
    if error:
        raise error


def anonymize_users():
    """Anonymizes the users announced for today or earlier"""
    users = list(
        User.objects.filter(
            is_active=False,
            anonymized_on=None,
            anonymize_on__lte=dt.date.today(),
        )
    )
    error = None
    for user in users:
        try:
            with transaction.atomic():
                anonymize(user)
                forget_audit_user_names([user.pk])
        except Exception as exc:  # noqa: BLE001
            # The others don't wait until this one has been fixed
            error = error or exc
    if error:
        raise error


def _archive_contacts(user):
    """Nobody reassigned them in ten years: archived, using them unarchives
    them. The last contacts for outages of active sites stay, so do people
    in use (``person_in_use()``: open projects or deals, running recurring
    invoices, active users) and organizations with active people of others or in use (open projects or
    deals, active sites, running recurring invoices), like when archiving
    contacts by hand; organizations left without active people are archived
    too"""
    from workbench.contacts.forms import last_outage_contact_warning

    organizations = set(
        Organization.objects.filter(primary_contact=user, is_archived=False)
    )
    for person in Person.objects.filter(
        primary_contact=user, is_archived=False
    ).select_related("organization"):
        if last_outage_contact_warning(person) or person_in_use(person):
            continue
        person.is_archived = True
        person.save()
        if person.organization:
            organizations.add(person.organization)
    for organization in sorted(organizations, key=lambda o: o.pk):
        archive_organization_without_people(organization)


def anonymize(user):
    # The IDs of their rows, before deleting them
    rows = {
        model: [
            str(pk)
            for pk in model.objects.filter(user=user).values_list("pk", flat=True)
        ]
        for model in USER_TABLES
    }
    # Admin log entries by the user and about the user and their rows
    about = Q(
        content_type=ContentType.objects.get_for_model(User), object_id=str(user.pk)
    )
    for model, pks in rows.items():
        about |= Q(
            content_type=ContentType.objects.get_for_model(model), object_id__in=pks
        )
    LogEntry.objects.filter(Q(user=user) | about).delete()
    for model in [Absence, Break, InternalTypeUser, Timestamp, VacationDaysOverride]:
        model.objects.filter(user=user).delete()
    APIToken.objects.filter(user=user).delete()
    # Percentages stay (full time equivalents), labor costs go: the rest of
    # the data for reports of their time is gone after ten years anyway
    Employment.objects.filter(user=user).update(
        notes="", hourly_labor_costs=None, green_hours_target=None
    )
    _archive_contacts(user)
    # Copies of the sender of newsletter outreaches
    NewsletterOutreach.objects.filter(primary_contact=user).update(
        primary_contact_name="", primary_contact_email="", portrait_url=""
    )
    user.pinned_projects.clear()
    user.pinned_services.clear()
    user.teams.clear()

    # update() instead of save(): save() refuses changing anonymized users
    User.objects.filter(pk=user.pk).update(
        _full_name="",
        _short_name="",
        email=f"user-{user.pk}@anonymized.invalid",
        password=make_password(None),
        token=f"{get_random_string(60)}-{user.pk}",
        date_of_employment=None,
        person=None,
        specialist_field=None,
        portrait_url="",
        _features=[],
        anonymized_on=dt.date.today(),
    )

    # The history of the user and their rows, the changes above included;
    # also from before rows were moved to them, and the part of rows moved
    # away which was theirs
    LoggedAction.objects.for_model(User).filter(row_data__id=str(user.pk)).delete()
    for model, pks in rows.items():
        LoggedAction.objects.filter(
            Q(row_data__id__in=pks) | Q(row_data__user_id=str(user.pk)),
            table_name=model._meta.db_table,
        ).delete()


def forget_audit_user_names(pks):
    """``user-17-ab`` (``-token-3``) becomes ``user-17-`` (``-token-3``):
    ``audit_user_id()`` still finds the user, the initials are gone"""
    prefix = "^user-(%s)-" % "|".join(str(int(pk)) for pk in pks)
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
UPDATE {LoggedAction._meta.db_table}
SET user_name=regexp_replace(user_name, %s, %s)
WHERE user_name ~ %s
            """,
            [prefix + ".*?(-token-[0-9]+)?$", r"user-\1-\2", prefix],
        )
