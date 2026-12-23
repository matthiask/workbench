import datetime as dt
import operator
from functools import reduce

from django.conf import settings
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from requests import RequestException, api

from workbench.accounts.models import User
from workbench.audit.models import LoggedAction
from workbench.contacts.models import (
    EmailAddress,
    Group,
    NewsletterOutreach,
    Organization,
    Person,
    PhoneNumber,
    PostalAddress,
)
from workbench.contacts.outreach import (
    CORRECTED_ADDRESS,
    MERGED_ADDRESS,
    NEW_ADDRESS,
    NEW_PERSON,
    create_outreach_for_person,
    outreach_enabled,
    retry_failed_todos,
    send_approved_outreaches,
)
from workbench.deals.models import Deal
from workbench.hosting.models import Site, SiteContact
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.planning.models import ExternalWork
from workbench.projects.models import Campaign, Project


def _create_outreaches(*, since, inserted, left):
    """Outreaches for new people (their preferred address) and for
    addresses added to, corrected on or merged into existing people; the
    primary contact decides whether to send another mail (the to-do names
    the earlier ones) and may reject it"""
    # The address (``None``: the preferred one) and why, by person
    proposed = {(pk, None): NEW_PERSON for pk in inserted}
    for row in LoggedAction.objects.filter(
        created_at__gte=since, table_name=EmailAddress._meta.db_table
    ).order_by("event_id"):
        if row.action == "I":
            person_id = int(row.row_data["person_id"])
            if person_id not in inserted:
                proposed.setdefault((person_id, int(row.row_data["id"])), NEW_ADDRESS)
        elif row.action == "U" and row.changed_fields:
            # Merging moves the duplicate's addresses
            if "person_id" in row.changed_fields:
                proposed.setdefault(
                    (
                        int(row.changed_fields["person_id"]),
                        int(row.row_data["id"]),
                    ),
                    MERGED_ADDRESS,
                )
            elif "email" in row.changed_fields:
                proposed.setdefault(
                    (int(row.row_data["person_id"]), int(row.row_data["id"])),
                    CORRECTED_ADDRESS,
                )

    # People created with a primary contact who left get no outreach, also
    # when reassigned since (bulk reassignments mustn't send anything)
    excluded = {pk for pk, user in inserted.items() if user in left}
    people = Person.objects.active().select_related("primary_contact", "organization")
    people = people.in_bulk({pk for pk, _email in proposed} - excluded)
    addresses = EmailAddress.objects.in_bulk({
        email for _pk, email in proposed if email
    })
    for (person_id, email_id), reason in proposed.items():
        if not (person := people.get(person_id)):
            continue
        email = addresses.get(email_id) if email_id else None
        # Deleted or moved to another person since
        if email_id and (not email or email.person_id != person_id):
            continue
        try:
            create_outreach_for_person(person, email, reason=reason)
        except RequestException as err:  # pragma: no cover - defensive
            print(err)


def upload_contacts_to_brevo():
    # Determine persons that need to be updated. Get machting emails
    # and addresses
    since = timezone.now().replace(hour=0, minute=0, second=0)
    since -= dt.timedelta(days=1)

    inserted = {
        int(row.row_data["id"]): int(row.row_data.get("primary_contact_id") or 0)
        for row in LoggedAction.objects.filter(
            created_at__gte=since, table_name=Person._meta.db_table, action="I"
        )
    }
    person_ids = set(inserted)

    person_ids |= {
        int(row.row_data["person_id"])
        for row in LoggedAction.objects.filter(
            created_at__gte=since, table_name=EmailAddress._meta.db_table, action="I"
        )
    }

    # People created with a primary contact who left get no outreach, also
    # when reassigned since (bulk reassignments mustn't send anything)
    left = set(
        User.objects.filter(id__in=inserted.values(), is_active=False).values_list(
            "id", flat=True
        )
    )
    person_ids -= {pk for pk, user in inserted.items() if user in left}

    persons_to_sync = Person.objects.active().filter(id__in=person_ids)

    # In-app newsletter outreach (Basecamp + Brevo) replaces the Make webhook
    if outreach_enabled():
        retry_failed_todos()
        _create_outreaches(since=since, inserted=inserted, left=left)
        return

    # The preferred address of each person, like the contact list
    emails = {}
    for obj in EmailAddress.objects.filter(person__in=persons_to_sync).order_by(
        "position", "id"
    ):
        emails.setdefault(obj.person_id, obj)

    # Update person by person
    for person in persons_to_sync:
        email = emails.get(person.id)

        # Skip all persons that don't have an email
        if not email:
            continue

        # The audit log may not know the creation of old people (anymore)
        logged_action = LoggedAction.objects.filter(
            table_name=Person._meta.db_table, row_data__id=person.id, action="I"
        ).first()

        forward_data = {
            "email": email.email,
            "given_name": person.given_name,
            "family_name": person.family_name,
            "salutation": person.address,
            "full_salutation": person.salutation,
            "primary_contact": person.primary_contact.get_full_name(),
            "created_at": str(logged_action.created_at) if logged_action else "",
            "groups": ", ".join(
                g.title for g in person.all_groups() if not g.is_archived
            ),
            "organization": person.organization.name if person.organization else "",
        }

        # A failure doesn't stop the upload of the others
        try:
            api.post(
                settings.BREVO_WEBHOOK_URL, json=forward_data, timeout=30
            ).raise_for_status()
        except RequestException as err:
            print(err)


def send_newsletter_outreaches():
    """Send approved newsletter outreaches via Brevo (fairy task)."""
    send_approved_outreaches()


# Changes by people (also through the API), not those of data migrations or
# tasks (``set_user_name()``); creating contacts counts, whoever did it
BY_PEOPLE = Q(action="I") | Q(user_name__regex=r"^user-[0-9]+-")


def _changed_since(cutoff, model, *, key="id"):
    """IDs of the instances changed since the cutoff according to the audit
    log (which keeps contact changes for five years); rows moved to another
    instance (e.g. by merging) count for both"""
    return {
        int(data[key])
        for row_data, changed_fields in LoggedAction.objects.filter(
            BY_PEOPLE, table_name=model._meta.db_table, created_at__gte=cutoff
        ).values_list("row_data", "changed_fields")
        for data in (row_data, changed_fields or {})
        if data.get(key)
    }


# Contact details do not keep people active, their changes do (see below)
NEVER = Q(pk__in=[])


def _recent(cutoff):
    """Which related objects keep contacts active. Contacts referenced by
    models not listed here are always kept."""
    projects = (
        Q(closed_on__isnull=True) | Q(closed_on__gte=cutoff) | Q(created_at__gte=cutoff)
    )
    return {
        Project: projects,
        Campaign: Q(
            Exists(
                Project.objects.filter(projects, campaign=OuterRef("pk")),
            )
        ),
        Deal: Q(closed_on__isnull=True)
        | Q(closed_on__gte=cutoff)
        | Q(created_at__gte=cutoff),
        # Open invoices however old they are, they may still be dunned or
        # sent
        Invoice: Q(created_at__gte=cutoff)
        | Q(status__in=[Invoice.IN_PREPARATION, Invoice.SENT]),
        RecurringInvoice: Q(ends_on__isnull=True) | Q(ends_on__gte=cutoff),
        ExternalWork: Q(created_at__gte=cutoff),
        Site: Q(is_archived=False),
        SiteContact: Q(site__is_archived=False),
        User: Q(is_active=True),
        Person: Q(is_archived=False),
        PhoneNumber: NEVER,
        EmailAddress: NEVER,
        PostalAddress: NEVER,
        NewsletterOutreach: NEVER,
    }


def _reverse_relations(model):
    return [
        field
        for field in model._meta.get_fields()
        if field.auto_created and field.is_relation and not field.concrete
    ]


def _unused(model, cutoff, *, changed):
    """Active instances which aren't referenced by anything recent and weren't
    changed since the cutoff. Active groups keep people, but not organizations:
    those without active people are useless for mailings anyway"""
    recent = _recent(cutoff)
    keep = [
        Exists(
            field.related_model._base_manager.filter(
                recent.get(field.related_model, Q()),
                **{field.field.name: OuterRef("pk")},
            )
        )
        for field in _reverse_relations(model)
        if recent.get(field.related_model) is not NEVER
    ]
    if model is Person:
        active_groups = Group.objects.filter(is_archived=False)
        keep.extend((
            Exists(active_groups.filter(person=OuterRef("pk"))),
            Exists(
                active_groups.filter(
                    applies_to_organizations=True, organization=OuterRef("organization")
                )
            ),
        ))
    return (
        model.objects
        .filter(is_archived=False)
        .exclude(id__in=changed)
        .exclude(reduce(operator.or_, keep))
    )


def unused_people(cutoff):
    changed = _changed_since(cutoff, Person)
    for detail in [PhoneNumber, EmailAddress, PostalAddress]:
        changed |= _changed_since(cutoff, detail, key="person_id")
    return _unused(Person, cutoff, changed=changed)


def unused_organizations(cutoff):
    """Organizations with active people are kept, also those which people
    moved to recently (e.g. by merging)"""
    changed = _changed_since(cutoff, Organization) | {
        int(organization_id)
        for organization_id in LoggedAction.objects.filter(
            BY_PEOPLE,
            table_name=Person._meta.db_table,
            action="U",
            created_at__gte=cutoff,
            changed_fields__organization_id__isnull=False,
        ).values_list("changed_fields__organization_id", flat=True)
    }
    return _unused(Organization, cutoff, changed=changed)


def archive_unused_contacts():
    """Contacts nobody used for five years are archived (data minimization),
    people first because organizations with active people are kept"""
    cutoff = timezone.now() - dt.timedelta(days=5 * 365)
    Person.objects.filter(id__in=unused_people(cutoff)).update(is_archived=True)
    Organization.objects.filter(id__in=unused_organizations(cutoff)).update(
        is_archived=True
    )
