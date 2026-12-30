"""Merging duplicate people and organizations"""

import itertools
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Prefetch, Q, Value
from django.db.models.functions import Concat, Lower, Trim
from django.utils.text import capfirst
from django.utils.translation import gettext as _, ngettext

from workbench.contacts.models import (
    ADDRESS_FIELDS,
    EmailAddress,
    Organization,
    Person,
    PhoneNumber,
    archive_organization_without_people,
    organization_in_use,
    person_in_use,
    renumber,
    unarchive_organization,
)
from workbench.contacts.reassign import take_over_organization
from workbench.tools.substitute_with import substitute_with


def merge_errors(*, duplicate, keep):
    """Reasons why the duplicate can't be merged into the person to keep"""
    from workbench.accounts.models import User

    if duplicate.pk == keep.pk:
        return [_("A person cannot be merged with themselves.")]
    if (
        User.objects.filter(person=duplicate).exists()
        and User.objects.filter(person=keep).exists()
    ):
        return [
            _(
                "Both people are linked to a user, unlink one of them in the"
                " user's profile first."
            )
        ]
    return []


def contact_of(person, *, user):
    """``["2 projects", "1 deal"]`` of the objects the person is the contact
    of, which lose their contact when deleting the person; sites only for
    users with the ``HOSTING`` feature"""
    from workbench.accounts.features import FEATURES
    from workbench.deals.models import Deal
    from workbench.hosting.models import Site
    from workbench.invoices.models import Invoice, RecurringInvoice
    from workbench.projects.models import Project

    querysets = [
        model.objects.filter(contact=person)
        for model in [Project, Deal, Invoice, RecurringInvoice]
    ]
    if user.features[FEATURES.HOSTING]:
        querysets.append(Site.objects.filter(contacts__person=person).distinct())
    return [
        f"{count} {ngettext(meta.verbose_name, meta.verbose_name_plural, count)}"
        for queryset in querysets
        if (count := queryset.count()) and (meta := queryset.model._meta)
    ]


def merge_warnings(*, duplicate, keep, user):
    """``(message, code)`` of things to confirm before merging"""
    if keep.organization_id in {None, duplicate.organization_id}:
        # Without organization they get the duplicate's
        return []
    warnings = []
    if related := contact_of(duplicate, user=user):
        warnings.append((
            _(
                "%(keep)s doesn't belong to the organization of %(duplicate)s."
                " The %(related)s of %(duplicate)s will need a new contact when"
                " changing their customer or contact."
            )
            % {"keep": keep, "duplicate": duplicate, "related": ", ".join(related)},
            "other-organization",
        ))
    # Moved work addresses become addresses of the other organization, e.g.
    # proposed for its invoices (details the person kept has are dropped)
    if not keep.organization.is_private_person:
        existing = _detail_keys(keep.postaladdresses.all(), ADDRESS_FIELDS)
        if addresses := [
            address
            for address in duplicate.postaladdresses.all()
            if not address.is_private
            and _detail_keys([address], ADDRESS_FIELDS).pop() not in existing
        ]:
            warnings.append((
                _(
                    "The work addresses of %(duplicate)s become addresses of"
                    " %(organization)s, e.g. proposed for its invoices:"
                    " %(addresses)s. Delete or change them before merging if"
                    " they don't belong there."
                )
                % {
                    "duplicate": duplicate,
                    "organization": keep.organization,
                    "addresses": "; ".join(
                        ", ".join(address.address_lines()) for address in addresses
                    ),
                },
                "work-addresses",
            ))
    return warnings


def organization_merge_warnings(*, duplicate, keep):
    """``(message, code)`` of things to confirm before merging: running
    recurring invoices keep their postal address with the previous name"""
    from workbench.invoices.models import RecurringInvoice

    name = duplicate.name.strip()
    if not name or name.casefold() in keep.name.casefold():
        return []
    titles = list(
        RecurringInvoice.objects
        .open()
        .filter(customer=duplicate, postal_address__icontains=name)
        .order_by("title", "pk")
        .values_list("title", flat=True)
    )
    if not titles:
        return []
    return [
        (
            _(
                "New invoices of these recurring invoices are still addressed to"
                " %(duplicate)s: %(titles)s. Update their postal address after"
                " merging."
            )
            % {"duplicate": name, "titles": ", ".join(titles)},
            "recurring-invoice-address",
        )
    ]


def _take_primary_contact(*, duplicate, keep):
    """The duplicate's primary contact replaces an inactive one, returns
    whether it did"""
    if not keep.primary_contact.is_active and duplicate.primary_contact.is_active:
        keep.primary_contact = duplicate.primary_contact
        return True
    return False


def merge_organizations(*, duplicate, keep):
    """Move everything of the duplicate organization (people, projects,
    deals, invoices, ...) to the organization to keep and delete it; the
    primary contact stays unless it's an inactive user and the duplicate's
    is active, missing email addresses, the phone number and the billing
    address are taken over, differing ones go into the notes"""
    if duplicate.pk == keep.pk:
        raise ValidationError(_("An organization cannot be merged with itself."))
    with transaction.atomic():
        # Groups (e.g. industries) aren't moved by substitute_with()
        keep.groups.add(*duplicate.groups.all())
        changed = _take_primary_contact(duplicate=duplicate, keep=keep)
        central = False
        notes = [duplicate.notes.strip()]
        for field in [
            "email",
            "accounts_payable_email",
            "phone_number",
            "default_billing_address",
        ]:
            value = getattr(duplicate, field)
            if not getattr(keep, field) and value:
                setattr(keep, field, value)
                changed = True
                central = central or field != "default_billing_address"
            elif value and value != getattr(keep, field):
                # Differing central details aren't lost
                label = capfirst(Organization._meta.get_field(field).verbose_name)
                notes.append(f"{label}: {value}")
        for note in filter(None, notes):
            if note not in keep.notes:
                keep.notes = "\n\n".join(filter(None, (keep.notes, note)))
                changed = True
        # Active people and open projects etc. unarchive their organization,
        # also merged ones
        if keep.is_archived and (
            duplicate.people.filter(is_archived=False).exists()
            or organization_in_use(duplicate)
        ):
            keep.is_archived = False
            changed = True
        if changed:
            keep.save()
        moved = list(duplicate.people.values_list("pk", flat=True))
        substitute_with(to_delete=duplicate, keep=keep)
        # Central details belong to the organization: the people moved in
        # don't keep the central details of the organization kept, and its
        # people don't keep the ones taken over
        people = Person.objects.filter(organization=keep)
        if not central:
            people = people.filter(pk__in=moved)
        for model in [EmailAddress, PhoneNumber]:
            for detail in model.objects.filter(person__in=people):
                if _is_central(detail, keep):
                    detail.delete()
        keep.refresh_related_fts()


def _is_central(detail, organization):
    """Whether the email address or phone number is one of the organization's
    own, which people don't get (``central_detail_error()``)"""
    from workbench.contacts.forms import central_detail_error

    if isinstance(detail, EmailAddress):
        return bool(central_detail_error(organization, email=detail.email))
    if isinstance(detail, PhoneNumber):
        return bool(
            central_detail_error(organization, phone_number=detail.phone_number)
        )
    return False


def _detail_key(detail, field):
    return str(getattr(detail, field)).strip().casefold()


def _detail_keys(details, fields):
    return {tuple(_detail_key(detail, field) for field in fields) for detail in details}


DETAILS = [
    ("emailaddresses", ["email"]),
    ("phonenumbers", ["phone_number"]),
    ("postaladdresses", ADDRESS_FIELDS),
]


def merge_people(*, duplicate, keep):
    """Move everything of the duplicate to the person to keep and delete it

    Projects, deals, invoices, site contacts, the linked user and the contact details move
    (details the person to keep has already are dropped, the moved ones come
    after those of the person to keep), groups are added
    like in the person form, notes are appended, the organization and the job
    title are taken over if the person to keep has none and the date of birth if the person to
    keep has none or one without the year. The person kept is archived
    only if both were and the duplicate isn't in use (``person_in_use()``). The name stays the one of the person to
    keep, the primary contact too unless it's an inactive user and the
    duplicate's is active."""
    if errors := merge_errors(duplicate=duplicate, keep=keep):
        raise ValidationError(errors)

    with transaction.atomic():
        # First, the organization's central details aren't moved
        if not keep.organization:
            keep.organization = duplicate.organization

        # The details of the person to keep come first, then the moved ones
        # of the duplicate in their order
        ordered_details = []
        for related_name, fields in DETAILS:
            details = list(getattr(keep, related_name).all())
            existing = _detail_keys(details, fields)
            for detail in getattr(duplicate, related_name).all():
                if (
                    key := _detail_keys([detail], fields).pop()
                ) in existing or _is_central(detail, keep.organization):
                    detail.delete()
                else:
                    existing.add(key)
                    details.append(detail)
            ordered_details.append(details)

        # Also the kept person's: the organization may be new to them
        for group in [*keep.groups.all(), *duplicate.groups.all()]:
            keep.add_to_group(group)

        # One newsletter outreach per address (only one mail is sent), the
        # one which has been sent wins
        # (addresses differing only in case are the same)
        keep.newsletter_outreaches.filter(
            Exists(
                duplicate.newsletter_outreaches.filter(
                    email_sent=True, email__iexact=OuterRef("email")
                )
            ),
            email_sent=False,
        ).delete()
        duplicate.newsletter_outreaches.filter(
            Exists(keep.newsletter_outreaches.filter(email__iexact=OuterRef("email"))),
            email_sent=False,
        ).delete()

        # Site contacts are unique per site, person and role
        duplicate.site_contacts.filter(
            Exists(
                keep.site_contacts.filter(site=OuterRef("site"), role=OuterRef("role"))
            )
        ).delete()

        if duplicate.notes.strip() and duplicate.notes.strip() not in keep.notes:
            keep.notes = "\n\n".join(filter(None, (keep.notes, duplicate.notes)))
        if duplicate.date_of_birth and (
            not keep.date_of_birth
            or (keep.year_of_birth_unknown and not duplicate.year_of_birth_unknown)
        ):
            keep.date_of_birth = duplicate.date_of_birth
            keep.year_of_birth_unknown = duplicate.year_of_birth_unknown
        if not keep.job_title.strip():
            keep.job_title = duplicate.job_title
        # Archived only if both were archived and the duplicate isn't in use,
        # like merging organizations
        keep.is_archived = (
            keep.is_archived and duplicate.is_archived and not person_in_use(duplicate)
        )
        took_primary_contact = _take_primary_contact(duplicate=duplicate, keep=keep)

        organization = duplicate.organization
        substitute_with(to_delete=duplicate, keep=keep)
        for details in ordered_details:
            renumber(details)
        # Updates the full text search with the moved details
        keep.save()
        keep.refresh_related_fts()
        # Like changing the primary contact in the form
        if took_primary_contact:
            take_over_organization(keep)
        unarchive_organization(keep)
        # Like archiving the duplicate, its organization may have no active
        # people anymore
        if organization and organization != keep.organization:
            archive_organization_without_people(organization)


def _name():
    return Lower(Concat(Trim("given_name"), Value(" "), Trim("family_name")))


def _duplicates_queryset():
    return (
        Person.objects
        .select_related("organization", "primary_contact")
        .prefetch_related("emailaddresses")
        .order_by("is_archived", "pk")
    )


def _name_parts(person):
    return {
        part
        for part in (
            person.given_name.strip().lower(),
            person.family_name.strip().lower(),
        )
        if part
    }


def _may_be_duplicates(a, b):
    """Archived people of other organizations than active people probably
    changed their job, the person form recommends a new person then"""
    return a.is_archived == b.is_archived or a.organization_id == b.organization_id


def duplicates_of(person):
    """People with the same name as the person, or with the same email
    address and a common given or family name (shared addresses like info@
    aren't a reason)"""
    emails = {email.email.strip().lower() for email in person.emailaddresses.all()}
    name = Person.objects.annotate(n=_name()).values("n").get(pk=person.pk)["n"]
    parts = _name_parts(person)
    return [
        other
        for other in _duplicates_queryset()
        .annotate(n=_name())
        .filter(
            Q(n=name)
            | Q(
                pk__in=EmailAddress.objects
                .annotate(e=Lower(Trim("email")))
                .filter(e__in=emails)
                .values("person")
            )
        )
        .exclude(pk=person.pk)
        if (other.n == name or parts & _name_parts(other))
        and _may_be_duplicates(person, other)
    ]


def possible_duplicates():
    """Groups of people with the same name, or with the same email address
    and a common given or family name (also through others: A has B's name
    and C's email address), with at least one person who isn't archived"""
    names = (
        Person.objects
        .annotate(key=_name())
        .values("key")
        .annotate(count=Count("pk"))
        .filter(count__gt=1)
        .values("key")
    )
    emails = (
        EmailAddress.objects
        .annotate(key=Lower(Trim("email")))
        .values("key")
        .annotate(count=Count("person", distinct=True))
        .filter(count__gt=1)
        .values("key")
    )
    by_email = defaultdict(set)
    for pk, key in (
        EmailAddress.objects
        .annotate(key=Lower(Trim("email")))
        .filter(key__in=emails)
        .values_list("person", "key")
    ):
        by_email[key].add(pk)
    parts = {
        person.pk: _name_parts(person)
        for person in Person.objects.filter(
            pk__in=set().union(*by_email.values())
        ).only("given_name", "family_name")
    }

    # Union find of people and the names they share
    parent = {}

    def find(node):
        while parent.setdefault(node, node) != node:
            parent[node] = node = parent[parent[node]]
        return node

    def union(a, b):
        parent[find(a)] = find(b)

    for pk, key in (
        Person.objects
        .annotate(key=_name())
        .filter(key__in=names)
        .values_list("pk", "key")
    ):
        union(("person", pk), ("name", key))
    for pks in by_email.values():
        for a, b in itertools.combinations(sorted(pks), 2):
            if parts[a] & parts[b]:
                union(("person", a), ("person", b))

    groups = defaultdict(list)
    people = _duplicates_queryset().filter(
        pk__in=[pk for kind, pk in parent if kind == "person"]
    )
    for person in people:
        groups[find(("person", person.pk))].append(person)
    for key, group in groups.items():
        organizations = {p.organization_id for p in group if not p.is_archived}
        groups[key] = [
            p for p in group if not p.is_archived or p.organization_id in organizations
        ]
    return sorted(
        (group for group in groups.values() if len(group) > 1),
        key=lambda group: group[0].full_name.casefold(),
    )


def _organization_name(name):
    return " ".join(name.casefold().split())


def possible_organization_duplicates():
    """Groups of organizations with the same name or the same central email
    address, archived ones included (also through others: A has B's name and
    C's email address)"""
    parent = {}

    def find(node):
        while parent.setdefault(node, node) != node:
            parent[node] = node = parent[parent[node]]
        return node

    for pk, name, email in Organization.objects.values_list("pk", "name", "email"):
        parent[find(("organization", pk))] = find(("name", _organization_name(name)))
        if email := email.strip().lower():
            parent[find(("organization", pk))] = find(("email", email))

    groups = defaultdict(list)
    for node in list(parent):
        if node[0] == "organization":
            groups[find(node)].append(node[1])
    pks = [pk for group in groups.values() if len(group) > 1 for pk in group]
    organizations = defaultdict(list)
    for organization in (
        Organization.objects
        .filter(pk__in=pks)
        .select_related("primary_contact")
        .prefetch_related(Prefetch("people", queryset=Person.objects.active()))
        .order_by("is_archived", "pk")
    ):
        organizations[find(("organization", organization.pk))].append(organization)
    return sorted(organizations.values(), key=lambda group: group[0].name.casefold())
