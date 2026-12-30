import datetime as dt
import itertools
from collections import defaultdict
from typing import Literal

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count, Prefetch, Q, TextField, Value
from django.db.models.functions import Concat, Lower, Trim
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _
from ninja import Field, P, Query, Router, Schema
from ninja.errors import ValidationError
from ninja.pagination import paginate

from workbench.accounts.models import User
from workbench.contacts.forms import (
    EmailAddressFormset,
    GroupForm,
    GroupSearchForm,
    OrganizationForm,
    OrganizationMergeForm,
    OrganizationPostalAddressForm,
    PersonForm,
    PersonMergeForm,
    PhoneNumberFormset,
    PostalAddressForm,
    central_detail_error,
    email_in_use_warning,
    last_outage_contact_warning,
    organization_update_warning,
    recent_projects_or_deals,
    recurring_invoice_contact_warning,
    short_salutation_warning,
)
from workbench.contacts.merge import (
    possible_duplicates,
    possible_organization_duplicates,
)
from workbench.contacts.models import (
    ADDRESS_FIELDS,
    HOME_TYPE,
    EmailAddress,
    Group,
    Organization,
    Person,
    PhoneNumber,
    PostalAddress,
    archive_organization_without_people,
    normalize_phone_number,
    organization_postal_addresses,
    person_archive_open_warning,
    unarchive_organization,
    update_organization_archival,
)
from workbench.contacts.reassign import (
    primary_contact_suggestions,
    take_over_organization,
)
from workbench.tools.api import (
    IGNORE_WARNINGS,
    DryRun,
    InputSchema,
    OrganizationID,
    SearchQuery,
    Serialized,
    active_user_or,
    form_data,
    full_clean,
    null_error,
    null_errors,
    patch_with_form,
    raise_form_errors,
    validate_form,
)


router = Router(tags=["contacts"])


class OrganizationOut(Schema):
    id: int
    url: str
    name: str
    is_archived: bool


class PersonSummary(Schema):
    id: int
    url: str
    full_name: str
    is_archived: bool


class PersonOut(PersonSummary):
    given_name: str
    family_name: str
    organization: OrganizationOut | None


class PostalAddressOut(Schema):
    type: str
    street: str
    house_number: str
    address_suffix: str
    post_office_box: str
    postal_code: str
    city: str
    country: str = Field(description="ISO 3166-1 code, e.g. CH")
    postal_address_override: str
    value: str = Field(description="The formatted address")


class PersonListOut(PersonOut):
    primary_contact: str
    groups: list[str] = Field(
        description="Active groups, also those of the organization which apply"
        " to organizations"
    )
    postal_address: PostalAddressOut | None = Field(
        description="The first (primary) address, like the XLSX export"
        " of the people list"
    )


def _postal_address_out(person):
    if not (address := next(iter(person.postaladdresses.all()), None)):
        return None
    return {
        field: getattr(address, field)
        for field in [
            "type",
            "street",
            "house_number",
            "address_suffix",
            "post_office_box",
            "postal_code",
            "city",
            "postal_address_override",
        ]
    } | {
        "country": address.country.code or "",
        "value": address.postal_address,
    }


def organization_out(organization, request):
    return {
        "id": organization.id,
        "url": request.build_absolute_uri(organization.get_absolute_url()),
        "name": organization.name,
        "is_archived": organization.is_archived,
    }


def person_summary(person, request):
    return {
        "id": person.id,
        "url": request.build_absolute_uri(person.get_absolute_url()),
        "full_name": person.full_name,
        "is_archived": person.is_archived,
    }


def person_list_out(person, request):
    return person_summary(person, request) | {
        "given_name": person.given_name,
        "family_name": person.family_name,
        "organization": organization_out(person.organization, request)
        if person.organization
        else None,
    }


class OrganizationFilter(Schema):
    q: SearchQuery = ""
    include_archived: bool = Field(default=False, description="Also archived contacts.")


class OrganizationSearchFilter(OrganizationFilter):
    without_active_people: bool = Field(
        default=False,
        description="Only organizations without active people, like the defined"
        " search of the web interface",
    )
    primary_contact: str | None = Field(default=None, description="Short name")
    several_postal_addresses: bool = Field(
        default=False,
        description="Only organizations whose active people have different postal"
        " addresses, e.g. old ones; private addresses (e.g. Home) don't count",
    )


@router.get("/contacts/organizations/", response=list[OrganizationOut])
@paginate
def organization_list(request, filters: Query[OrganizationSearchFilter]):
    """Search organizations, e.g. the customer of a new project"""
    organizations = Organization.objects.order_by("name", "pk")
    if not filters.include_archived:
        organizations = organizations.active()
    if filters.q:
        organizations = organizations.search(filters.q)
    if filters.without_active_people:
        organizations = organizations.exclude(people__is_archived=False)
    if filters.primary_contact:
        user = User.objects.by_short_name(filters.primary_contact).first()
        if not user:
            raise _query_error(
                "primary_contact", _("Unknown user %r.") % filters.primary_contact
            )
        organizations = organizations.filter(primary_contact=user)
    if filters.several_postal_addresses:
        address = Concat(
            *itertools.chain.from_iterable(
                (Lower(Trim(f"people__postaladdresses__{field}")), Value("|"))
                for field in ADDRESS_FIELDS
            ),
            output_field=TextField(),
        )
        # Private addresses are supposed to differ
        organizations = organizations.annotate(
            addresses=Count(
                address,
                distinct=True,
                filter=Q(people__is_archived=False)
                # People without address don't have a different one
                & Q(people__postaladdresses__isnull=False)
                & ~Q(people__postaladdresses__type__iregex=HOME_TYPE.pattern),
            )
        ).filter(addresses__gt=1)
    return Serialized(
        organizations, lambda organization: organization_out(organization, request)
    )


class PersonFilter(OrganizationFilter):
    organization: OrganizationID = None
    group: str | None = Field(
        default=None,
        description="Title or ID of a group; also people who are in it through"
        " their organization",
    )
    without_groups: bool = Field(
        default=False, description="Only people in no active group"
    )
    missing_postal_address: bool = Field(
        default=False,
        description="Only people without a complete postal address or with one"
        " which doesn't print well (line breaks, placeholders, an address in the"
        " organization's name, ...), like the defined search",
    )
    primary_contact: str | None = Field(default=None, description="Short name")
    projects_or_deals_since: dt.date | None = Field(
        default=None,
        description="Only contacts of projects or deals created since the date,"
        " like the defined search of the web interface (5 years)",
    )


def _group(value):
    """The group with this title (titles are unique), otherwise the group
    with this ID, or ``None``

    Titles come first so that groups with numeric titles (e.g. 2026) can be
    found, every group can be found by its title."""
    groups = Group.objects.all()
    if group := groups.filter(title__iexact=value).first():
        return group
    if value.isascii() and value.isdigit():
        return groups.filter(pk=value).first()
    return None


def _query_error(field, msg):
    return ValidationError([{"loc": ["query", field], "msg": msg}])


@router.get("/contacts/people/", response=list[PersonListOut])
@paginate
def person_list(request, filters: Query[PersonFilter]):
    """Search people, e.g. the contact of a new project, or the members of a
    group like the list of people in the web interface"""
    active_groups = Group.objects.filter(is_archived=False)
    people = (
        Person.objects
        .select_related("organization", "primary_contact")
        .prefetch_related(
            Prefetch("groups", queryset=active_groups),
            Prefetch(
                "organization__groups",
                queryset=active_groups.filter(applies_to_organizations=True),
            ),
            "postaladdresses",
        )
        .order_by("given_name", "family_name", "pk")
    )
    if not filters.include_archived:
        people = people.active()
    if filters.organization is not None:
        people = people.filter(organization=filters.organization)
    if filters.group:
        group = _group(filters.group)
        if not group:
            raise _query_error("group", _("Unknown group %r.") % filters.group)
        people = people.in_group(group)
    if filters.without_groups:
        people = people.without_groups()
    if filters.missing_postal_address:
        people = people.without_complete_postal_address()
    if filters.primary_contact:
        user = User.objects.by_short_name(filters.primary_contact).first()
        if not user:
            raise _query_error(
                "primary_contact", _("Unknown user %r.") % filters.primary_contact
            )
        people = people.filter(primary_contact=user)
    if since := filters.projects_or_deals_since:
        people = people.filter(recent_projects_or_deals("contact", since=since))
    if filters.q:
        people = people.search(filters.q)
    return Serialized(
        people,
        lambda person: (
            person_list_out(person, request)
            | {
                "primary_contact": person.primary_contact.get_short_name(),
                "groups": [group.title for group in person.all_groups()],
                "postal_address": _postal_address_out(person),
            }
        ),
    )


class PersonDuplicateOut(PersonOut):
    primary_contact: str
    email_addresses: list[str]


class DuplicatesOut(Schema):
    people: list[PersonDuplicateOut]


@router.get("/contacts/people/duplicates/", response=list[DuplicatesOut])
@paginate
def person_duplicates(request):
    """Groups of possible duplicates like in the web interface: people with
    the same name, or with the same email address and a common given or
    family name; archived people only with active people of their
    organization. The person to keep is usually the first (active, oldest)."""
    return [
        {
            "people": [
                person_list_out(person, request)
                | {
                    "primary_contact": person.primary_contact.get_short_name(),
                    "email_addresses": [
                        email.email for email in person.emailaddresses.all()
                    ],
                }
                for person in group
            ]
        }
        for group in possible_duplicates()
    ]


class OrganizationDuplicateOut(OrganizationOut):
    email: str
    primary_contact: str
    people: list[PersonSummary] = Field(description="Active people")


class OrganizationDuplicatesOut(Schema):
    organizations: list[OrganizationDuplicateOut]


@router.get(
    "/contacts/organizations/duplicates/",
    response=list[OrganizationDuplicatesOut],
)
@paginate
def organization_duplicates(request):
    """Groups of possible duplicates like in the web interface: organizations
    with the same name (case and whitespace ignored) or the same central
    email address, archived ones included. Active organizations come first,
    then the oldest."""
    return [
        {
            "organizations": [
                organization_out(organization, request)
                | {
                    "email": organization.email,
                    "primary_contact": (organization.primary_contact.get_short_name()),
                    "people": [
                        person_summary(person, request)
                        for person in organization.people.all()
                    ],
                }
                for organization in group
            ]
        }
        for group in possible_organization_duplicates()
    ]


class SharedEmailOut(Schema):
    email: str
    organization: OrganizationOut | None
    is_organization_email: bool = Field(
        description="The central address of the organization, it belongs to the"
        " organization and not on its people"
    )
    people: list[PersonSummary]


def _shared_details(details, value, central):
    """``(value, organization, is_central, people)`` of contact details of
    several active people of the same organization (or without one), or one
    of the central values of their organization (``central`` returns them)"""
    rows = defaultdict(list)
    for detail in (
        details
        .filter(person__is_archived=False)
        .select_related("person__organization")
        .order_by("person__given_name", "person__family_name", "person")
    ):
        person = detail.person
        key = (value(detail), person.organization_id)
        # Empty values would match organizations without a central value
        if key[0] and person not in rows[key]:
            rows[key].append(person)
    for (detail, _organization_id), people in sorted(
        rows.items(), key=lambda item: (item[0][0], item[0][1] or 0)
    ):
        organization = people[0].organization
        is_central = bool(organization and detail in central(organization))
        if len(people) > 1 or is_central:
            yield detail, organization, is_central, people


def _shared_out(organization, people, request):
    return {
        "organization": organization_out(organization, request)
        if organization
        else None,
        "people": [person_summary(person, request) for person in people],
    }


@router.get("/contacts/people/shared-email-addresses/", response=list[SharedEmailOut])
@paginate
def shared_email_addresses(request):
    """Email addresses of several active people of the same organization (or
    without one), or the central address of their organization; usually generic addresses like info@ which belong to the
    organization"""
    return [
        {"email": email, "is_organization_email": is_central}
        | _shared_out(organization, people, request)
        for email, organization, is_central, people in _shared_details(
            EmailAddress.objects.all(),
            lambda detail: detail.email.strip().lower(),
            lambda organization: {organization.email.strip().lower()},
        )
    ]


class SharedPhoneNumberOut(Schema):
    phone_number: str
    organization: OrganizationOut | None
    is_organization_phone_number: bool = Field(
        description="The central number of the organization, it's shown on its"
        " people and doesn't belong on them"
    )
    people: list[PersonSummary]


@router.get(
    "/contacts/people/shared-phone-numbers/", response=list[SharedPhoneNumberOut]
)
@paginate
def shared_phone_numbers(request):
    """Phone numbers of several active people of the same organization (or
    without one), or the central number of their organization; usually the
    reception, which belongs to the organization"""
    return [
        {"phone_number": number, "is_organization_phone_number": is_central}
        | _shared_out(organization, people, request)
        for number, organization, is_central, people in _shared_details(
            PhoneNumber.objects.all(),
            lambda detail: detail.phone_number,
            lambda organization: {organization.phone_number},
        )
    ]


class OrganizationPostalAddressOut(Schema):
    id: int = Field(
        description="ID of one of the people's postal addresses, identifies the"
        " address when changing it"
    )
    value: str = Field(description="The address on one line")
    street: str
    house_number: str
    address_suffix: str
    post_office_box: str
    postal_code: str
    city: str
    country: str = Field(description="ISO 3166-1 code, e.g. CH")
    postal_address_override: str
    types: list[str] = Field(
        description="Types of the people's addresses, e.g. Work or Home (private)"
    )
    people: list[PersonSummary]


class OrganizationDetail(OrganizationOut):
    is_private_person: bool
    notes: str
    email: str = Field(description="Central address, e.g. info@")
    accounts_payable_email: str = Field(
        description="Optional, for invoices and payment reminders"
    )
    phone_number: str = Field(
        description="Central number in E.164 format, e.g. the reception"
    )
    default_billing_address: str = Field(
        description="E.g. of a centralized accounts payable department"
    )
    primary_contact: str
    groups: list[str]
    people: list[PersonSummary]
    postal_addresses: list[OrganizationPostalAddressOut] = Field(
        description="The distinct postal addresses of the active people without"
        " private ones (e.g. Home), those of most people first"
    )


@router.get(
    "/contacts/organizations/{int:organization_id}/", response=OrganizationDetail
)
def organization_detail(request, organization_id: int):
    organization = get_object_or_404(
        Organization.objects.select_related("primary_contact"), pk=organization_id
    )
    return organization_out(organization, request) | {
        "is_private_person": organization.is_private_person,
        "notes": organization.notes,
        "email": organization.email,
        "accounts_payable_email": organization.accounts_payable_email,
        "phone_number": organization.phone_number,
        "default_billing_address": organization.default_billing_address,
        "primary_contact": organization.primary_contact.get_short_name(),
        "groups": [group.title for group in organization.groups.all()],
        "people": [
            person_summary(person, request) for person in organization.people.all()
        ],
        "postal_addresses": [
            address["fields"]
            | {
                "id": address["addresses"][0].pk,
                "value": address["line"],
                "types": list(dict.fromkeys(a.type for a in address["addresses"])),
                "people": [
                    person_summary(person, request) for person in address["people"]
                ],
            }
            for address in organization_postal_addresses(organization)
        ],
    }


class MergeIn(InputSchema):
    into: int = Field(description="ID of the person or organization to keep")


class OrganizationPatch(InputSchema):
    """Fields which aren't given are left alone"""

    name: str | None = None
    is_private_person: bool | None = None
    notes: str | None = Field(default=None, description="Replaces the notes")
    primary_contact: str | None = Field(
        default=None, description="Short name of an active user"
    )
    is_archived: bool | None = None
    email: str | None = Field(
        default=None,
        description="Central address, e.g. info@. Copies on the people of the"
        " organization are removed, it's shown on them",
    )
    accounts_payable_email: str | None = Field(
        default=None, description="For invoices and payment reminders"
    )
    phone_number: str | None = Field(
        default=None,
        description="Central number, e.g. the reception. Copies on the people"
        " of the organization are removed, it's shown on them",
    )
    default_billing_address: str | None = Field(
        default=None,
        description="E.g. of a centralized accounts payable department",
    )
    add_groups: list[str] = Field(
        default=[], description="Titles or IDs of active groups"
    )
    remove_groups: list[str] = Field(default=[], description="Titles or IDs of groups")


def _duplicate_name_warnings(duplicates, ignore_warnings):
    """Renaming to the name of someone else is a warning, also of archived
    ones (rather unarchive them), the API rejects creating duplicates;
    returns the errors"""
    if "duplicate-name" in ignore_warnings:
        return []
    return [
        {
            "loc": ["body", "data"],
            "msg": (
                _(
                    "%(name)s (ID %(id)s) has the same name and has been"
                    " archived. Unarchive and merge them if they are the same."
                )
                if duplicate.is_archived
                else _(
                    "%(name)s (ID %(id)s) has the same name. Merge them if they"
                    " are the same."
                )
            )
            % {
                "name": getattr(duplicate, "name_with_organization", None)
                or str(duplicate),
                "id": duplicate.pk,
            },
            "code": "duplicate-name",
        }
        for duplicate in duplicates
    ]


def _organization_detail_out(organization, request):
    return organization_detail(request, organization.pk)


class RemovedCentralCopy(Schema):
    person: PersonSummary
    detail: str = Field(description="The email address or phone number.")


class OrganizationUpdated(OrganizationDetail):
    removed_from_people: list[RemovedCentralCopy] = Field(
        description="Copies of the central email address or phone number which"
        " have been removed from the organization's people (shown on them)."
    )


@router.patch(
    "/contacts/organizations/{int:organization_id}/", response=OrganizationUpdated
)
def organization_update(
    request,
    organization_id: int,
    data: OrganizationPatch,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Change the name, the notes, the primary contact, the email addresses,
    the phone number, the billing address and the groups of an organization
    or archive it, with the rules of the organization form. Setting the
    central email address or phone number removes the people's copies
    (`removed_from_people`). The name of
    another organization, also an archived one, is a warning
    (``duplicate-name``). Archiving warns
    about active people (`archive-people`), ignoring the warning archives them
    too, about active sites and running recurring invoices
    (`archive-running`), about open projects, deals and invoices and external
    work on open projects (`archive-open`) and about people who are the last active contacts
    for outages of active sites (`last-outage-contact`)."""
    organization = get_object_or_404(Organization, pk=organization_id)
    errors = []

    def error(loc, msg):
        errors.append({"loc": ["body", "data", *loc], "msg": msg})

    current = {group.pk for group in organization.groups.all()}
    add, remove = _groups_to_change(current, data, error)
    if errors:
        raise ValidationError(errors)
    # patch_with_form() refuses null where it isn't valid
    patch = data.model_dump(exclude_unset=True, exclude={"add_groups", "remove_groups"})
    if add or remove:
        # The form takes the groups as a whole
        patch["groups"] = sorted(
            (current | {group.pk for group in add}) - {group.pk for group in remove}
        )
    warnings = []
    if (name := (patch.get("name") or "").strip()) and name != organization.name:
        warnings = _duplicate_name_warnings(
            Organization.objects.filter(name__iexact=name).exclude(pk=organization.pk),
            ignore_warnings,
        )

    def patch_organization(*, dry_run):
        # Saving also updates the search texts of related objects when
        # renamed, archiving also archives the people (archive-people)
        return patch_with_form(
            OrganizationForm,
            organization,
            patch,
            request,
            out=lambda organization: (
                _organization_detail_out(organization, request)
                | {
                    "removed_from_people": [
                        {
                            "person": person_summary(detail.person, request),
                            "detail": str(detail),
                        }
                        for detail in getattr(
                            organization, "removed_central_copies", ()
                        )
                    ]
                }
            ),
            ignore_warnings=ignore_warnings,
            dry_run=dry_run,
            field_map={"primary_contact": active_user_or(organization.primary_contact)},
        )

    if warnings:
        # All warnings at once, like the form: the form's from a dry run
        try:
            patch_organization(dry_run=True)
        except ValidationError as exc:
            warnings = [*warnings, *exc.errors]
        raise ValidationError(warnings)
    return patch_organization(dry_run=dry_run)


class OrganizationIn(InputSchema):
    name: str
    is_private_person: bool = False
    notes: str = ""
    primary_contact: str | None = Field(
        default=None,
        description="Short name, defaults to the current user. May be someone"
        " who isn't active anymore, like for people.",
    )
    email: str = Field(
        default="",
        description="Central address, e.g. info@; it's shown on the people of"
        " the organization, don't add it to them",
    )
    accounts_payable_email: str = Field(
        default="", description="For invoices and payment reminders"
    )
    phone_number: str = Field(
        default="",
        description="Central number, e.g. the reception; it's shown on the"
        " people of the organization, don't add it to them",
    )
    default_billing_address: str = Field(
        default="", description="E.g. of a centralized accounts payable department"
    )
    groups: list[str] = Field(default=[], description="Titles or IDs of active groups")


class OrganizationCreated(OrganizationDetail):
    id: int | None
    url: str | None


@router.post("/contacts/organizations/", response=OrganizationCreated)
def organization_create(
    request,
    data: OrganizationIn,
    *,
    dry_run: DryRun = False,
    allow_duplicates: Query[
        bool,
        P(
            description="Create the organization although one with the same"
            " name exists."
        ),
    ] = False,
):
    """Create an organization with the rules of the organization form;
    organizations with the same name are rejected (also archived ones, which
    should rather be unarchived), nothing is saved if anything is invalid or
    with ``dry_run``. People are added with their organization's ID."""
    errors = []

    def error(loc, msg):
        errors.append({"loc": ["body", "data", *loc], "msg": msg})

    if not allow_duplicates:
        for organization in Organization.objects.filter(name__iexact=data.name.strip()):
            error(
                [],
                (
                    _(
                        "%(organization)s (ID %(id)s) has been archived. Unarchive"
                        " it instead, or allow duplicates."
                    )
                    if organization.is_archived
                    else _(
                        "%(organization)s (ID %(id)s) exists already. Use its ID or"
                        " allow duplicates."
                    )
                )
                % {"organization": organization.name, "id": organization.pk},
            )
    primary_contact = request.user
    if "primary_contact" in data.model_fields_set and data.primary_contact is None:
        errors.append({
            "loc": ["body", "data", "primary_contact"],
            "msg": _("This field cannot be null."),
            "code": "null",
        })
    elif data.primary_contact:
        # People who left are fine (like for people), anonymized users are
        # left out of selects
        if user := (
            User.objects
            .by_short_name(data.primary_contact)
            .filter(anonymized_on=None)
            .first()
        ):
            primary_contact = user
        else:
            error(["primary_contact"], _("Unknown user %r.") % data.primary_contact)
    groups = []
    for index, value in enumerate(data.groups):
        group = _group(value)
        if not group:
            error(["groups", index], _("Unknown group %r.") % value)
        elif group.is_archived:
            error(["groups", index], _("The group %r is archived.") % group.title)
        else:
            groups.append(group.pk)
    form = OrganizationForm(
        {
            **data.dict(exclude={"primary_contact", "groups"}),
            "primary_contact": primary_contact.pk,
            "groups": groups,
        },
        # The form offers users who left only if they're set already
        instance=Organization(primary_contact=primary_contact),
        request=request,
    )
    try:
        validate_form(form)
    except ValidationError as exc:
        errors.extend(exc.errors)
    if errors:
        raise ValidationError(errors)
    with transaction.atomic():
        organization = form.save()
        result = _organization_detail_out(organization, request)
        if dry_run:
            transaction.set_rollback(True)
            result |= {"id": None, "url": None}
    return result


@router.post(
    "/contacts/organizations/{int:organization_id}/merge/",
    response=OrganizationDetail,
)
def organization_merge(
    request,
    organization_id: int,
    data: MergeIn,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Merge a duplicate organization into the organization to keep, like
    in the web interface: people, projects, deals, invoices and groups move,
    the duplicate is deleted. An inactive primary contact of the
    organization kept is replaced by the duplicate's active one.

    Running recurring invoices with the duplicate's name in their postal
    address are a warning (``recurring-invoice-address``), they keep it."""
    duplicate = get_object_or_404(Organization, pk=organization_id)
    form = OrganizationMergeForm(
        {"into": data.into}, instance=duplicate, request=request, prefix=""
    )
    validate_form(form, ignore_warnings=ignore_warnings)
    with transaction.atomic():
        keep = form.save()
        result = _organization_detail_out(keep, request)
        if dry_run:
            transaction.set_rollback(True)
    return result


class OrganizationPostalAddressIn(InputSchema):
    """Fields which aren't given keep their current value"""

    address: int = Field(description="ID from the organization's postal_addresses")
    street: str | None = None
    house_number: str | None = None
    address_suffix: str | None = None
    post_office_box: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country: str | None = Field(default=None, description="ISO 3166-1 code, e.g. CH")
    postal_address_override: str | None = None
    people: list[int] | None = Field(
        default=None,
        description="IDs of the people whose address changes, defaults to all who"
        " have it",
    )


@router.post(
    "/contacts/organizations/{int:organization_id}/postal-address/",
    response=OrganizationDetail,
)
def organization_change_postal_address(
    request,
    organization_id: int,
    data: OrganizationPostalAddressIn,
    *,
    dry_run: DryRun = False,
):
    """Change a postal address of several people of the organization at once,
    e.g. when it moves, like in the web interface"""
    organization = get_object_or_404(Organization, pk=organization_id)
    kwargs = {"instance": organization, "request": request, "address": data.address}
    try:
        values = form_data(OrganizationPostalAddressForm(**kwargs))
    except Http404:
        raise ValidationError([
            {
                "loc": ["body", "data", "address"],
                "msg": _("%(organization)s has no postal address with the ID %(id)r.")
                % {"organization": organization, "id": data.address},
            }
        ]) from None
    # validate_form() refuses null where it isn't valid
    values.update(data.dict(exclude={"address"}, exclude_unset=True))
    form = OrganizationPostalAddressForm(values, **kwargs)
    validate_form(form)
    with transaction.atomic():
        form.save()
        result = _organization_detail_out(organization, request)
        if dry_run:
            transaction.set_rollback(True)
    return result


class ContactDetail(Schema):
    id: int | None = Field(description="Null for new ones with dry_run.")
    type: str = Field(
        description="Free text; Work, Mobile and Home are suggested and"
        " keep their spelling, details copied from the organization start with"
        " organization."
    )
    value: str
    position: int = Field(
        description="1, 2, 3, ... in the order of the person's details of"
        " this kind; the first one is the primary one, e.g. for mailings"
    )


class PersonDetailOut(PersonOut):
    address: str = Field(description="Mr./Ms./...")
    salutation: str
    address_on_first_name_terms: bool
    job_title: str
    notes: str
    primary_contact: str
    groups: list[str]
    email_addresses: list[ContactDetail]
    phone_numbers: list[ContactDetail]
    postal_addresses: list[ContactDetail]


@router.get("/contacts/people/{int:person_id}/", response=PersonDetailOut)
def person_detail(request, person_id: int):
    return person_out(
        get_object_or_404(
            Person.objects.select_related("organization", "primary_contact"),
            pk=person_id,
        ),
        request,
    )


def person_out(person, request):
    return person_list_out(person, request) | {
        "address": person.address,
        "salutation": person.salutation,
        "address_on_first_name_terms": person.address_on_first_name_terms,
        "job_title": person.job_title,
        "notes": person.notes,
        "primary_contact": person.primary_contact.get_short_name(),
        "groups": [group.title for group in person.all_groups()],
        "email_addresses": _details_out(person.emailaddresses.all(), "email"),
        "phone_numbers": _details_out(person.phonenumbers.all(), "phone_number"),
        "postal_addresses": _details_out(
            person.postaladdresses.all(), "postal_address"
        ),
    }


def _details_out(details, field):
    """In their order, numbered from 1 (stored positions may have gaps)"""
    return [
        {
            "id": detail.id,
            "type": detail.type,
            "value": getattr(detail, field),
            "position": position,
        }
        for position, detail in enumerate(details, 1)
    ]


class EmailAddressIn(InputSchema):
    type: str | None = Field(
        default=None, max_length=40, description="E.g. Work or Home."
    )
    email: str
    position: int | None = Field(
        default=None,
        ge=1,
        description="1 adds it as the first one, the primary one; new"
        " details go at the end by default.",
    )


class PhoneNumberIn(InputSchema):
    type: str | None = Field(
        default=None, max_length=40, description="E.g. Work, Mobile or Home."
    )
    phone_number: str = Field(
        description="Numbers without a country code are Swiss numbers."
    )
    position: int | None = Field(
        default=None,
        ge=1,
        description="1 adds it as the first one, the primary one; new"
        " details go at the end by default.",
    )


class PostalAddressIn(InputSchema):
    type: str | None = Field(
        default=None, max_length=40, description="E.g. Work or Home."
    )
    street: str = Field(
        default="", description="May be empty if there is a post office box."
    )
    house_number: str = ""
    address_suffix: str = Field(
        default="",
        description="E.g. c/o, a department or a building; above the street.",
    )
    post_office_box: str = Field(
        default="", description="E.g. Postfach or Postfach 686; below the street."
    )
    postal_code: str
    city: str
    country: str = Field(default="CH", description="ISO 3166-1 alpha-2 code.")
    position: int | None = Field(
        default=None,
        ge=1,
        description="1 adds it as the first one, the primary one; new"
        " details go at the end by default.",
    )


class DetailsIn(InputSchema):
    email_addresses: list[EmailAddressIn] = []
    phone_numbers: list[PhoneNumberIn] = []
    postal_addresses: list[PostalAddressIn] = []


class PersonIn(DetailsIn):
    given_name: str = Field(min_length=1, max_length=100)
    family_name: str = Field(min_length=1, max_length=100)
    address: str = Field(
        default="",
        max_length=100,
        description="Mr./Ms./... in the language of the correspondence, e.g."
        " Herr or Frau.",
    )
    salutation: str = Field(
        min_length=1,
        max_length=100,
        description="Complete salutation in the language of the correspondence,"
        " e.g. Lieber Hans or Sehr geehrte Frau Muster.",
    )
    address_on_first_name_terms: bool = False
    job_title: str = Field(
        default="",
        max_length=100,
        description="E.g. Head of Communications; not part of the postal address.",
    )
    notes: str = ""
    organization: int | None = Field(
        default=None,
        description="ID of an existing organization, find it with wb contacts search.",
    )
    new_organization: str | None = Field(
        default=None,
        min_length=1,
        description="Name of an organization to create with the person.",
    )
    primary_contact: str | None = Field(
        default=None,
        description="Short name, defaults to the current user. May be someone"
        " who isn't active anymore, e.g. who used to know the person, so that"
        " the contact can be found and reassigned later (the warning"
        " primary-contact-left: such people get no newsletter outreach).",
    )


class OrganizationCreated(OrganizationOut):
    id: int | None = Field(description="Null for a new one with dry_run.")
    url: str | None = Field(description="Null for a new one with dry_run.")


class PersonCreated(PersonDetailOut):
    id: int | None
    url: str | None
    organization: OrganizationCreated | None


class PersonContext(Schema):
    import_schema: dict


@router.get("/contacts/people/context/", response=PersonContext)
def person_context(request):
    """The schema of a person to create, e.g. from an email signature"""
    return {"import_schema": PersonIn.model_json_schema()}


def _email_errors(data, *, ignore_warnings, person=None, organization=None):
    """An address the person has already or the central address of their
    organization is an error; one another person or organization uses
    already is a warning (``email-in-use``) like when changing addresses"""
    own = (
        {
            email.strip().casefold()
            for email in person.emailaddresses.values_list("email", flat=True)
        }
        if person
        else set()
    )
    errors = []
    for index, item in enumerate(data.email_addresses):
        loc = ["body", "data", "email_addresses", index, "email"]
        if item.email.strip().casefold() in own:
            errors.append({
                "loc": loc,
                "msg": _("%(person)s has this email address already.")
                % {"person": person},
            })
        elif error := central_detail_error(organization, email=item.email):
            errors.append({"loc": loc, "msg": error})
        elif "email-in-use" not in ignore_warnings and (
            warning := email_in_use_warning(
                item.email, person=person, organization=organization
            )
        ):
            errors.append({"loc": loc, "msg": warning, "code": "email-in-use"})
    return errors


def _duplicates(data, *, allow_duplicates):
    errors = []

    def error(loc, msg):
        errors.append({"loc": ["body", "data", *loc], "msg": msg})

    if allow_duplicates:
        return errors
    # Saved stripped (PersonForm, person_create())
    given_name, family_name = data.given_name.strip(), data.family_name.strip()
    new_organization = (data.new_organization or "").strip()
    for person in Person.objects.active().filter(
        given_name__iexact=given_name, family_name__iexact=family_name
    ):
        error(
            [],
            _(
                "%(person)s (ID %(id)s) exists already. Allow duplicates if this"
                " is someone else."
            )
            % {"person": person.name_with_organization, "id": person.pk},
        )
    # Archived people of the same organization (or without, like the new
    # one) should rather be unarchived
    archived = Person.objects.filter(
        is_archived=True, given_name__iexact=given_name, family_name__iexact=family_name
    )
    if data.organization is not None:
        archived = archived.filter(organization=data.organization)
    elif new_organization:
        archived = archived.filter(organization__name__iexact=new_organization)
    else:
        archived = archived.filter(organization__isnull=True)
    for person in archived.select_related("organization"):
        error(
            [],
            _(
                "%(person)s (ID %(id)s) has been archived. Unarchive them"
                " instead, or allow duplicates if this is someone else."
            )
            % {"person": person.name_with_organization, "id": person.pk},
        )
    if new_organization:
        # Archived ones too, like organization_create()
        for organization in Organization.objects.filter(name__iexact=new_organization):
            error(
                ["new_organization"],
                (
                    _(
                        "%(organization)s (ID %(id)s) has been archived. Unarchive"
                        " it instead, or allow duplicates."
                    )
                    if organization.is_archived
                    else _(
                        "%(organization)s (ID %(id)s) exists already. Use its ID or"
                        " allow duplicates."
                    )
                )
                % {"organization": organization.name, "id": organization.pk},
            )
    return errors


def _details(data, errors):
    """Validated, unsaved email addresses, phone numbers and postal
    addresses"""
    details = []
    seen = set()
    for key, model, items, field in [
        ("email_addresses", EmailAddress, data.email_addresses, "email"),
        ("phone_numbers", PhoneNumber, data.phone_numbers, "phone_number"),
        ("postal_addresses", PostalAddress, data.postal_addresses, None),
    ]:
        for index, item in enumerate(items):
            detail = model(**item.dict(exclude_none=True, exclude={"position"}))
            # Moved there once saved, see _save_details()
            detail.move_to_position = item.position
            full_clean(detail, ["body", "data", key, index], errors, exclude=["person"])
            details.append(detail)
            # Phone numbers have been normalized by full_clean()
            if field and (value := str(getattr(detail, field)).casefold()):
                if (key, value) in seen:
                    errors.append({
                        "loc": ["body", "data", key, index, field],
                        "msg": _("Listed twice."),
                    })
                seen.add((key, value))
    return details


def _central_phone_errors(details, organization_id):
    """The central phone number of the organization is shown on its people
    already"""
    organization = (
        Organization.objects.filter(pk=organization_id).first()
        if organization_id
        else None
    )
    return [
        {"loc": ["body", "data", "phone_numbers", index, "phone_number"], "msg": error}
        for index, detail in enumerate(d for d in details if isinstance(d, PhoneNumber))
        # Phone numbers have been normalized by full_clean()
        if (
            error := central_detail_error(
                organization, phone_number=detail.phone_number
            )
        )
    ]


def _without_new_ids(result, details):
    """Details saved by a dry run have no ID yet"""
    new = {(type(detail), detail.pk) for detail in details}
    for field, model in [
        ("email_addresses", EmailAddress),
        ("phone_numbers", PhoneNumber),
        ("postal_addresses", PostalAddress),
    ]:
        for detail in result[field]:
            if (model, detail["id"]) in new:
                detail["id"] = None


def _save_details(person, details):
    """New details go at the end unless they have a position"""
    for detail in details:
        detail.person = person
        detail.save()
        if position := getattr(detail, "move_to_position", None):
            detail.move_to(position)
    # Update the search index with the details
    person.save()


@router.post("/contacts/people/", response=PersonCreated)
def person_create(
    request,
    data: PersonIn,
    *,
    dry_run: DryRun = False,
    allow_duplicates: Query[
        bool,
        P(
            description="Create the person (and the new organization) although"
            " someone (something) with the same name exists."
        ),
    ] = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Create a person with their contact details, and their organization
    if it doesn't exist yet

    Validated like in the web interface, warnings are errors here unless
    they are ignored. People and organizations with the same name are
    rejected unless duplicates are allowed; email addresses another person
    or an organization (centrally) uses already are a warning
    (``email-in-use``). Nothing is saved if anything is invalid or with
    ``dry_run``."""
    errors = []
    if data.organization is not None and data.new_organization:
        errors.append({
            "loc": ["body", "data", "new_organization"],
            "msg": _("Either use an existing organization or create a new one."),
        })
    errors.extend(
        _email_errors(
            data,
            ignore_warnings=ignore_warnings,
            organization=Organization.objects.filter(pk=data.organization).first()
            if data.organization
            else None,
        )
    )
    errors.extend(_duplicates(data, allow_duplicates=allow_duplicates))
    primary_contact = request.user
    if "primary_contact" in data.model_fields_set and data.primary_contact is None:
        errors.append({
            "loc": ["body", "data", "primary_contact"],
            "msg": _("This field cannot be null."),
            "code": "null",
        })
    elif data.primary_contact:
        # People who left are fine, anonymized users are left out of selects
        primary_contact = (
            User.objects
            .by_short_name(data.primary_contact)
            .filter(anonymized_on=None)
            .first()
        )
        if not primary_contact:
            errors.append({
                "loc": ["body", "data", "primary_contact"],
                "msg": _("Unknown user %r.") % data.primary_contact,
            })
        elif (
            not primary_contact.is_active
            and "primary-contact-left" not in ignore_warnings
        ):
            # Nothing is sent in the name of a user who left
            errors.append({
                "loc": ["body", "data", "primary_contact"],
                "msg": _(
                    "%(user)s has left, the person gets no newsletter outreach."
                    " Choose an active primary contact unless it's an old"
                    " contact."
                )
                % {"user": primary_contact.get_full_name()},
                "code": "primary-contact-left",
            })

    details = _details(data, errors)
    errors.extend(_central_phone_errors(details, data.organization))

    with transaction.atomic():
        organization = data.organization
        if data.new_organization:
            new = Organization(
                name=data.new_organization.strip(),
                primary_contact=primary_contact or request.user,
            )
            full_clean(new, ["body", "data", "new_organization"], errors)
            if not errors:
                new.save()
                organization = new.pk

        form = PersonForm(
            {
                "given_name": data.given_name,
                "family_name": data.family_name,
                "address": data.address,
                "salutation": data.salutation,
                "address_on_first_name_terms": data.address_on_first_name_terms,
                "job_title": data.job_title,
                "notes": data.notes,
                "organization": "" if organization is None else organization,
                "primary_contact": (primary_contact or request.user).pk,
            },
            # The form offers users who left only if they're set already
            instance=Person(primary_contact=primary_contact or request.user),
            request=request,
        )
        try:
            validate_form(form, ignore_warnings=ignore_warnings)
        except ValidationError as exc:
            errors.extend(exc.errors)
        if errors:
            # Rolls back the new organization
            raise ValidationError(errors)

        person = form.save()
        _save_details(person, details)

        result = person_out(person, request)
        if dry_run:
            transaction.set_rollback(True)
            _without_new_ids(result, details)
            result |= {"id": None, "url": None}
            if data.new_organization:
                result["organization"] |= {"id": None, "url": None}
    return result


@router.post("/contacts/people/{int:person_id}/details/", response=PersonCreated)
def person_add_details(
    request,
    person_id: int,
    data: DetailsIn,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Add email addresses, phone numbers and postal addresses to a person

    Never changes or removes existing details. Email addresses and phone
    numbers the person has already and the central ones of their
    organization are rejected; email addresses another person or
    organization uses already are a warning (``email-in-use``)."""
    person = get_object_or_404(
        Person.objects.select_related("organization", "primary_contact"), pk=person_id
    )
    errors = _email_errors(
        data,
        ignore_warnings=ignore_warnings,
        person=person,
        organization=person.organization,
    )
    details = _details(data, errors)
    errors.extend(_central_phone_errors(details, person.organization_id))
    numbers = set(person.phonenumbers.values_list("phone_number", flat=True))
    errors.extend(
        {
            "loc": ["body", "data", "phone_numbers", index, "phone_number"],
            "msg": _("%(person)s has this phone number already.") % {"person": person},
        }
        for index, detail in enumerate(d for d in details if isinstance(d, PhoneNumber))
        # Phone numbers have been normalized by full_clean()
        if detail.phone_number in numbers
    )
    if errors:
        raise ValidationError(errors)

    with transaction.atomic():
        _save_details(person, details)
        result = person_out(person, request)
        if dry_run:
            transaction.set_rollback(True)
            _without_new_ids(result, details)
    return result


class PersonPatch(InputSchema):
    """Fields which aren't given are left alone"""

    given_name: str | None = None
    family_name: str | None = None
    address: str | None = Field(
        default=None,
        description="Mr./Ms./... in the language of the correspondence, e.g."
        " Herr or Frau.",
    )
    salutation: str | None = Field(
        default=None,
        description="Complete salutation in the language of the correspondence,"
        " e.g. Lieber Hans or Sehr geehrte Frau Muster.",
    )
    address_on_first_name_terms: bool | None = None
    job_title: str | None = Field(
        default=None, description="Replaces the job title, an empty string removes it"
    )
    notes: str | None = Field(default=None, description="Replaces the notes")
    primary_contact: str | None = Field(
        default=None, description="Short name of an active user"
    )
    add_groups: list[str] = Field(
        default=[],
        description="Titles or IDs of active groups. Groups which apply to"
        " organizations are added to the organization, like in the person form.",
    )
    remove_groups: list[str] = Field(
        default=[],
        description="Titles or IDs of groups. Groups which apply to"
        " organizations are removed from the organization, so all its people"
        " lose them.",
    )
    remove_email_addresses: list[str] = Field(
        default=[],
        description="Email addresses to remove, e.g. generic ones like info@"
        " which belong to the organization",
    )
    remove_phone_numbers: list[str] = Field(
        default=[],
        description="Phone numbers to remove, e.g. the reception which belongs"
        " to the organization",
    )
    remove_postal_addresses: list[int] = Field(
        default=[],
        description="IDs of postal addresses to remove, e.g. old ones of the"
        " organization",
    )
    email_address_types: dict[int, str] = Field(
        default={},
        description="New types of email addresses by their ID, e.g. Home for a"
        " private address saved as a work address",
    )
    phone_number_types: dict[int, str] = Field(
        default={},
        description="New types of phone numbers by their ID, e.g. Mobile",
    )
    postal_address_types: dict[int, str] = Field(
        default={},
        description="New types of postal addresses by their ID, e.g. Home for a"
        " private address saved as a work address",
    )
    email_address_positions: dict[int, int] = Field(
        default={},
        description="New positions of email addresses by their ID; 1 moves it"
        " to the top, it's the primary one",
    )
    phone_number_positions: dict[int, int] = Field(
        default={},
        description="New positions of phone numbers by their ID; 1 moves it"
        " to the top, it's the primary one",
    )
    postal_address_positions: dict[int, int] = Field(
        default={},
        description="New positions of postal addresses by their ID; 1 moves it"
        " to the top, it's the primary one",
    )
    organization: int | None = Field(
        default=None,
        description="ID of the organization, e.g. the new employer of someone"
        " who left; null removes the person from their organization",
    )
    is_archived: bool | None = None


def _email_addresses_to_remove(person, values, error):
    """The person's email addresses matching the values (case-insensitive)"""
    remove = []
    for index, value in enumerate(values):
        emails = [
            email
            for email in person.emailaddresses.all()
            if email.email.strip().lower() == value.strip().lower()
        ]
        if emails:
            remove.extend(emails)
        else:
            error(
                ["remove_email_addresses", index],
                _("The person has no email address %r.") % value,
            )
    return remove


def _phone_numbers_to_remove(person, values, error):
    """The person's phone numbers matching the values, however they're
    written"""
    remove = []
    for index, value in enumerate(values):
        number = normalize_phone_number(value.strip(), "phone_number", {})
        numbers = [
            detail
            for detail in person.phonenumbers.all()
            if detail.phone_number == number
        ]
        if numbers:
            remove.extend(numbers)
        else:
            error(
                ["remove_phone_numbers", index],
                _("The person has no phone number %r.") % value,
            )
    return remove


def _postal_addresses_to_remove(person, ids, error):
    addresses = {address.pk: address for address in person.postaladdresses.all()}
    for index, pk in enumerate(ids):
        if pk not in addresses:
            error(
                ["remove_postal_addresses", index],
                _("The person has no postal address with the ID %r.") % pk,
            )
    return [addresses[pk] for pk in ids if pk in addresses]


def _detail_types(details, key, types, removed, error):
    """The person's ``details`` (a queryset of email addresses, phone numbers
    or postal addresses) with their new types, not those which are removed"""
    model = details.model
    details = {detail.pk: detail for detail in details}
    max_length = model._meta.get_field("type").max_length
    changed = []
    for pk, value in types.items():
        type = value.strip()
        if pk not in details:
            error(
                [key, pk],
                _("The person has no %(detail)s with the ID %(id)r.")
                % {"detail": model._meta.verbose_name, "id": pk},
            )
        elif details[pk] in removed:
            error(
                [key, pk],
                _("The %(detail)s %(id)r is removed.")
                % {"detail": model._meta.verbose_name, "id": pk},
            )
        elif not type or len(type) > max_length:
            error(
                [key, pk],
                _("The type must have between 1 and %s characters.") % max_length,
            )
        else:
            details[pk].type = type
            changed.append(details[pk])
    return changed


def _detail_positions(details, key, positions, removed, error):
    """The person's ``details`` (a queryset of email addresses, phone
    numbers or postal addresses) and the positions to move them to, not
    those which are removed"""
    model = details.model
    details = {detail.pk: detail for detail in details}
    moves = []
    for pk, position in positions.items():
        if pk not in details:
            error(
                [key, pk],
                _("The person has no %(detail)s with the ID %(id)r.")
                % {"detail": model._meta.verbose_name, "id": pk},
            )
        elif details[pk] in removed:
            error(
                [key, pk],
                _("The %(detail)s %(id)r is removed.")
                % {"detail": model._meta.verbose_name, "id": pk},
            )
        elif position < 1:
            error([key, pk], _("Positions start at 1."))
        else:
            moves.append((details[pk], position))
    return moves


def _groups_to_change(current, data, error):
    """The groups to add to and to remove from a person or an organization
    which is in the ``current`` groups (primary keys)"""
    add, remove = [], []
    for key, values, target in [
        ("add_groups", data.add_groups, add),
        ("remove_groups", data.remove_groups, remove),
    ]:
        for index, value in enumerate(values):
            group = _group(value)
            if not group:
                error([key, index], _("Unknown group %r.") % value)
            elif key == "add_groups" and group.is_archived and group.pk not in current:
                # Like the form, which only offers archived groups to members
                error([key, index], _("The group %r is archived.") % group.title)
            else:
                target.append(group)
    return add, remove


def _move_to_organization(person, data, error):
    """Sets the person's new organization (or none), returns whether it
    changes"""
    if (
        "organization" not in data.model_fields_set
        or data.organization == person.organization_id
    ):
        return False
    if data.organization is None:
        person.organization = None
    elif organization := Organization.objects.filter(pk=data.organization).first():
        person.organization = organization
    else:
        error(["organization"], _("Unknown organization %r.") % data.organization)
    return True


PERSON_FIELDS = [
    "given_name",
    "family_name",
    "address",
    "salutation",
    "address_on_first_name_terms",
    "job_title",
    "notes",
]


def _change_person_fields(person, data, error):
    """Sets the given fields, validated with the model's rules; text is
    emptied with "", null is refused (none of the fields can be null)"""
    changed = [field for field in PERSON_FIELDS if field in data.model_fields_set]
    for field in [field for field in changed if getattr(data, field) is None]:
        changed.remove(field)
        error([field], null_error([])["msg"], code="null")
    for field in changed:
        value = getattr(data, field)
        setattr(person, field, value.strip() if isinstance(value, str) else value)
    errors = []
    full_clean(
        person,
        [],
        errors,
        exclude=[f.name for f in Person._meta.fields if f.name not in changed],
    )
    for e in errors:
        error(e["loc"], e["msg"])


class PersonUpdated(PersonDetailOut):
    changed_organizations: list[OrganizationOut] = Field(
        description="Organizations which have been archived with their last"
        " active person or reactivated by this change."
    )


def _update_organizations_archival(person, *, previous, archival_changed, moving):
    """Like the person form, returns the organizations which changed"""
    changed = []
    if archival_changed:
        changed.append(update_organization_archival(person))
    elif moving:
        changed.append(unarchive_organization(person))
    if moving and previous:
        # Like merging, it may have no active people anymore
        changed.append(archive_organization_without_people(previous))
    return [organization for organization in changed if organization]


def _person_update_warnings(person, data, *, name, moving, ignore_warnings, user):
    """Warnings of the person form (and for duplicate names) are errors
    unless they are ignored, all at once like the forms; ``name`` is the name
    before the update"""
    warnings = []
    if (person.given_name, person.family_name) != name:
        warnings.extend(
            _duplicate_name_warnings(
                Person.objects
                .filter(
                    given_name__iexact=person.given_name,
                    family_name__iexact=person.family_name,
                )
                .exclude(pk=person.pk)
                .select_related("organization"),
                ignore_warnings,
            )
        )
    archiving = data.is_archived and not person.is_archived
    for applies, loc, code, warning in [
        (
            data.salutation is not None,
            ["salutation"],
            "short-salutation",
            lambda: short_salutation_warning(person.salutation),
        ),
        (
            moving,
            [],
            "organization-update",
            lambda: organization_update_warning(person, user=user),
        ),
        (
            archiving,
            ["is_archived"],
            "last-outage-contact",
            lambda: last_outage_contact_warning(person),
        ),
        (
            archiving,
            ["is_archived"],
            "archive-running",
            lambda: recurring_invoice_contact_warning(person),
        ),
        (
            archiving,
            ["is_archived"],
            "archive-open",
            lambda: person_archive_open_warning(person),
        ),
    ]:
        if applies and code not in ignore_warnings and (msg := warning()):
            warnings.append({"loc": ["body", "data", *loc], "msg": msg, "code": code})
    if warnings:
        raise ValidationError(warnings)


@router.patch("/contacts/people/{int:person_id}/", response=PersonUpdated)
def person_update(
    request,
    person_id: int,
    data: PersonPatch,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Change the names, the salutation, the job title, the notes, the primary
    contact, the organization and the groups of a person (short salutations are a
    warning, ``short-salutation``, so are names of other active people,
    ``duplicate-name``), remove email addresses, phone numbers
    and postal addresses, change their types (e.g. home for private ones)
    or archive them, with the rules of the person form; contact details are
    added with ``details/``. Archiving the
    last active person of an organization without open projects, deals or invoices,
    active sites or running recurring invoices archives the organization too;
    archiving the last active contact for outages of active sites is a
    warning (``last-outage-contact``), so is archiving the contact of open
    projects, deals or invoices (``archive-open``) or of running recurring invoices
    (``archive-running``). Unarchiving a person unarchives their
    organization, so does moving an active person into it. A new primary
    contact also replaces the organization's if it isn't active anymore.
    Moving the contact of projects, deals or invoices is a warning
    (``organization-update``), they keep their customer and contact. Groups
    which apply to organizations are carried over to the new organization
    (the previous one keeps them too), like in the person form."""
    person = get_object_or_404(
        Person.objects.select_related("organization"), pk=person_id
    )
    errors = []

    def error(loc, msg, **extra):
        errors.append({"loc": ["body", "data", *loc], "msg": msg, **extra})

    name = (person.given_name, person.family_name)
    groups = person.all_groups()
    add, remove = _groups_to_change({group.pk for group in groups}, data, error)
    _change_person_fields(person, data, error)
    if "primary_contact" in data.model_fields_set and data.primary_contact is None:
        error(["primary_contact"], _("This field cannot be null."), code="null")
    elif data.primary_contact is not None:
        try:
            person.primary_contact_id = active_user_or(person.primary_contact)(
                data.primary_contact
            )
        except DjangoValidationError as exc:
            error(["primary_contact"], exc.messages[0])
    remove_emails = _email_addresses_to_remove(
        person, data.remove_email_addresses, error
    )
    remove_phones = _phone_numbers_to_remove(person, data.remove_phone_numbers, error)
    remove_addresses = _postal_addresses_to_remove(
        person, data.remove_postal_addresses, error
    )
    retyped = [
        *_detail_types(
            person.emailaddresses.all(),
            "email_address_types",
            data.email_address_types,
            remove_emails,
            error,
        ),
        *_detail_types(
            person.phonenumbers.all(),
            "phone_number_types",
            data.phone_number_types,
            remove_phones,
            error,
        ),
        *_detail_types(
            person.postaladdresses.all(),
            "postal_address_types",
            data.postal_address_types,
            remove_addresses,
            error,
        ),
    ]
    moves = [
        *_detail_positions(
            person.emailaddresses.all(),
            "email_address_positions",
            data.email_address_positions,
            remove_emails,
            error,
        ),
        *_detail_positions(
            person.phonenumbers.all(),
            "phone_number_positions",
            data.phone_number_positions,
            remove_phones,
            error,
        ),
        *_detail_positions(
            person.postaladdresses.all(),
            "postal_address_positions",
            data.postal_address_positions,
            remove_addresses,
            error,
        ),
    ]
    previous = person.organization
    moving = _move_to_organization(person, data, error)
    if moving:
        # Like the person form, the groups which apply to organizations go
        # along to the new organization (the previous one keeps them)
        add = [
            *add,
            *(
                group
                for group in groups
                if group.applies_to_organizations and group not in remove
            ),
        ]
    if errors:
        raise ValidationError(errors)
    _person_update_warnings(
        person,
        data,
        name=name,
        moving=moving,
        ignore_warnings=ignore_warnings,
        user=request.user,
    )

    archival_changed = (
        data.is_archived is not None and data.is_archived != person.is_archived
    )
    if data.is_archived is not None:
        person.is_archived = data.is_archived
    with transaction.atomic():
        for detail in [*remove_emails, *remove_phones, *remove_addresses]:
            detail.delete()
        for detail in retyped:
            detail.save()
        for detail, position in moves:
            detail.move_to(position)
        # Also updates the full text search
        person.save()
        if data.primary_contact is not None:
            take_over_organization(person)
        changed = _update_organizations_archival(
            person, previous=previous, archival_changed=archival_changed, moving=moving
        )
        for group in add:
            person.add_to_group(group)
        for group in remove:
            # Like the person form, a new organization keeps its groups
            person.remove_from_group(group, from_organization=not moving)
        person = Person.objects.select_related("organization", "primary_contact").get(
            pk=person.pk
        )
        result = person_out(person, request) | {
            "changed_organizations": [
                organization_out(organization, request) for organization in changed
            ]
        }
        if dry_run:
            transaction.set_rollback(True)
    return result


class EmailAddressPatch(InputSchema):
    """Fields which aren't given keep their current value"""

    type: str | None = Field(default=None, description="E.g. Work or Home")
    email: str | None = None
    position: int | None = Field(
        default=None,
        ge=1,
        description="Moves it, 1 to the top: the first one is the primary one",
    )


class PhoneNumberPatch(InputSchema):
    """Fields which aren't given keep their current value"""

    type: str | None = Field(default=None, description="E.g. Work, Mobile or Home")
    phone_number: str | None = Field(
        default=None, description="Numbers without a country code are Swiss numbers."
    )
    position: int | None = Field(
        default=None,
        ge=1,
        description="Moves it, 1 to the top: the first one is the primary one",
    )


class PostalAddressPatch(InputSchema):
    """Fields which aren't given keep their current value"""

    type: str | None = Field(default=None, description="E.g. Work or Home")
    street: str | None = None
    house_number: str | None = None
    address_suffix: str | None = None
    post_office_box: str | None = None
    postal_code: str | None = None
    city: str | None = None
    country: str | None = Field(default=None, description="ISO 3166-1 code, e.g. CH")
    postal_address_override: str | None = Field(
        default=None, description="Completely overrides the postal address if set"
    )
    position: int | None = Field(
        default=None,
        ge=1,
        description="Moves it, 1 to the top: the first one is the primary one",
    )


def _person_detail_out(person_id, request):
    return person_out(
        Person.objects.select_related("organization", "primary_contact").get(
            pk=person_id
        ),
        request,
    )


def _change_detail(form_class, detail, data, request, *, dry_run, check=None):
    """Change an email address, a phone number or a postal address with the
    form of the person form's formset, so that the rules are the same as in
    the web interface (e.g. phone numbers are normalized); ``check(form)``
    raises the warnings of the person form about the valid form"""
    patch = data.dict(exclude_unset=True, exclude={"position"})
    values = form_data(form_class(instance=detail)) | patch
    form = form_class(values, instance=detail)
    errors = null_errors(form, patch)
    if "position" in data.model_fields_set and data.position is None:
        # A position can't be emptied
        errors.append({
            "loc": ["body", "data", "position"],
            "msg": _("This field cannot be null."),
            "code": "null",
        })
    if errors:
        raise ValidationError(errors)
    if not form.is_valid():
        raise ValidationError([
            {
                "loc": ["body", "data"] + ([] if field == "__all__" else [field]),
                "msg": message,
            }
            for field, messages in form.errors.items()
            for message in messages
        ])
    if check:
        check(form)
    with transaction.atomic():
        form.save()
        if data.position:
            detail.move_to(data.position)
        # Updates the full text search
        detail.person.save()
        result = _person_detail_out(detail.person_id, request)
        if dry_run:
            transaction.set_rollback(True)
    return result


def _remove_detail(detail, request, *, dry_run):
    with transaction.atomic():
        detail.delete()
        # Updates the full text search
        detail.person.save()
        result = _person_detail_out(detail.person_id, request)
        if dry_run:
            transaction.set_rollback(True)
    return result


@router.patch(
    "/contacts/people/{int:person_id}/email-addresses/{int:email_id}/",
    response=PersonDetailOut,
)
def person_change_email_address(
    request,
    person_id: int,
    email_id: int,
    data: EmailAddressPatch,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Change an email address of a person, like in the web interface: an
    address another person or an organization (centrally) uses already is a
    warning (``email-in-use``), another address of the same person an
    error"""
    email = get_object_or_404(
        EmailAddress.objects.select_related("person"), pk=email_id, person=person_id
    )

    def check(form):
        if (
            "email" in form.changed_data
            and email.person.emailaddresses
            .exclude(pk=email.pk)
            .filter(email__iexact=form.cleaned_data["email"].strip())
            .exists()
        ):
            raise ValidationError([
                {
                    "loc": ["body", "data", "email"],
                    "msg": _("%(person)s has this email address already.")
                    % {"person": email.person},
                }
            ])
        if "email" in form.changed_data and (
            error := central_detail_error(
                email.person.organization, email=form.cleaned_data["email"]
            )
        ):
            raise ValidationError([{"loc": ["body", "data", "email"], "msg": error}])
        if (
            "email" in form.changed_data
            and "email-in-use" not in ignore_warnings
            and (
                warning := email_in_use_warning(
                    form.cleaned_data["email"], person=email.person
                )
            )
        ):
            raise ValidationError([
                {
                    "loc": ["body", "data", "email"],
                    "msg": warning,
                    "code": "email-in-use",
                }
            ])

    return _change_detail(
        EmailAddressFormset.form, email, data, request, dry_run=dry_run, check=check
    )


@router.delete(
    "/contacts/people/{int:person_id}/email-addresses/{int:email_id}/",
    response=PersonDetailOut,
)
def person_remove_email_address(
    request, person_id: int, email_id: int, *, dry_run: DryRun = False
):
    """Remove an email address of a person; returns the person"""
    email = get_object_or_404(
        EmailAddress.objects.select_related("person"), pk=email_id, person=person_id
    )
    return _remove_detail(email, request, dry_run=dry_run)


@router.patch(
    "/contacts/people/{int:person_id}/phone-numbers/{int:phone_id}/",
    response=PersonDetailOut,
)
def person_change_phone_number(
    request,
    person_id: int,
    phone_id: int,
    data: PhoneNumberPatch,
    *,
    dry_run: DryRun = False,
):
    """Change a phone number of a person, like in the web interface: another
    number of the same person or the central number of their organization
    is an error"""
    phone = get_object_or_404(
        PhoneNumber.objects.select_related("person__organization"),
        pk=phone_id,
        person=person_id,
    )

    def check(form):
        if "phone_number" not in form.changed_data:
            return
        # Normalized when validating the form
        number = form.instance.phone_number
        if (
            phone.person.phonenumbers
            .exclude(pk=phone.pk)
            .filter(phone_number=number)
            .exists()
        ):
            error = _("%(person)s has this phone number already.") % {
                "person": phone.person
            }
        else:
            error = central_detail_error(phone.person.organization, phone_number=number)
        if error:
            raise ValidationError([
                {"loc": ["body", "data", "phone_number"], "msg": error}
            ])

    return _change_detail(
        PhoneNumberFormset.form, phone, data, request, dry_run=dry_run, check=check
    )


@router.delete(
    "/contacts/people/{int:person_id}/phone-numbers/{int:phone_id}/",
    response=PersonDetailOut,
)
def person_remove_phone_number(
    request, person_id: int, phone_id: int, *, dry_run: DryRun = False
):
    """Remove a phone number of a person; returns the person"""
    phone = get_object_or_404(
        PhoneNumber.objects.select_related("person"), pk=phone_id, person=person_id
    )
    return _remove_detail(phone, request, dry_run=dry_run)


@router.patch(
    "/contacts/people/{int:person_id}/postal-addresses/{int:address_id}/",
    response=PersonDetailOut,
)
def person_change_postal_address(
    request,
    person_id: int,
    address_id: int,
    data: PostalAddressPatch,
    *,
    dry_run: DryRun = False,
):
    """Change a postal address of a person; ``organizations/<id>/postal-address/``
    changes an address of several people of an organization at once"""
    address = get_object_or_404(
        PostalAddress.objects.select_related("person"),
        pk=address_id,
        person=person_id,
    )
    return _change_detail(PostalAddressForm, address, data, request, dry_run=dry_run)


@router.delete(
    "/contacts/people/{int:person_id}/postal-addresses/{int:address_id}/",
    response=PersonDetailOut,
)
def person_remove_postal_address(
    request, person_id: int, address_id: int, *, dry_run: DryRun = False
):
    """Remove a postal address of a person; returns the person"""
    address = get_object_or_404(
        PostalAddress.objects.select_related("person"),
        pk=address_id,
        person=person_id,
    )
    return _remove_detail(address, request, dry_run=dry_run)


@router.post("/contacts/people/{int:person_id}/merge/", response=PersonDetailOut)
def person_merge(
    request,
    person_id: int,
    data: MergeIn,
    *,
    dry_run: DryRun = False,
    ignore_warnings: list[str] = IGNORE_WARNINGS,
):
    """Merge a duplicate into the person to keep, like in the web interface: projects, deals, invoices, the linked user, contact
    details (except those the person to keep has already) and groups move,
    notes are appended; the duplicate is deleted

    Merging into someone of another organization is a warning
    (``other-organization``) if the duplicate is the contact of projects,
    deals or invoices."""
    duplicate = get_object_or_404(Person, pk=person_id)
    keep = Person.objects.filter(pk=data.into).first()
    if not keep:
        raise ValidationError([
            {
                "loc": ["body", "data", "into"],
                "msg": _("Unknown person %r.") % data.into,
            }
        ])
    form = PersonMergeForm(
        {"into": keep.pk}, instance=duplicate, request=request, prefix=""
    )
    validate_form(form, ignore_warnings=ignore_warnings)
    with transaction.atomic():
        form.save()
        keep = Person.objects.select_related("organization", "primary_contact").get(
            pk=keep.pk
        )
        result = person_out(keep, request)
        if dry_run:
            transaction.set_rollback(True)
    return result


class GroupOut(Schema):
    id: int | None = Field(description="Null with dry_run when creating.")
    url: str | None = Field(description="Null with dry_run when creating.")
    title: str
    is_archived: bool
    applies_to_organizations: bool
    is_pinned: bool = Field(description="Pinned groups are listed first")
    people_count: int | None = Field(
        default=None, description="Active people, also through organizations"
    )
    organizations_count: int | None = Field(
        default=None, description="Active organizations"
    )


class GroupFilter(Schema):
    q: SearchQuery = ""
    include_archived: bool = Field(default=False, description="Also archived groups.")


def _group_out(group, request):
    return {
        "id": group.id,
        "url": request.build_absolute_uri(group.get_absolute_url()),
        "title": group.title,
        "is_archived": group.is_archived,
        "applies_to_organizations": group.applies_to_organizations,
        "is_pinned": group.is_pinned,
        "people_count": getattr(group, "people_count", None),
        "organizations_count": getattr(group, "organizations_count", None),
    }


@router.get("/contacts/groups/", response=list[GroupOut])
@paginate
def group_list(request, filters: Query[GroupFilter]):
    """Groups with their active members, like the list of groups in the web
    interface"""
    form = GroupSearchForm(
        {"q": filters.q, "s": "all" if filters.include_archived else ""},
        request=request,
    )
    form.is_valid()
    return Serialized(
        form.filter(Group.objects.all()), lambda group: _group_out(group, request)
    )


class GroupIn(InputSchema):
    title: str = Field(min_length=1, max_length=100)
    applies_to_organizations: bool = False


class GroupPatch(InputSchema):
    """Fields which aren't given are left alone"""

    title: str | None = Field(default=None, min_length=1, max_length=100)
    applies_to_organizations: bool | None = Field(
        default=None,
        description="Turning it on moves the people's memberships to their"
        " organizations, like in the web interface.",
    )
    is_pinned: bool | None = Field(
        default=None, description="Pinned groups are listed first"
    )
    is_archived: bool | None = None


def _save_group(request, group, values, *, dry_run):
    """Validate with the group form of the web interface, which also keeps
    titles unique because the APIs find groups by their title"""
    # The form has a prefix (it's shown in modals)
    prefix = GroupForm(request=request).add_prefix
    form = GroupForm(
        {prefix(name): value for name, value in values.items()},
        instance=group,
        request=request,
    )
    if not form.is_valid(ignore_warnings=True):
        raise_form_errors(form)
    created = not group.pk
    with transaction.atomic():
        group = form.save()
        result = _group_out(group, request)
        if dry_run:
            transaction.set_rollback(True)
    # It doesn't exist
    return result | ({"id": None, "url": None} if dry_run and created else {})


def _group_values(group, request):
    """The group's current values, keyed by field name"""
    form = GroupForm(instance=group, request=request)
    return {name: form[name].value() for name in form.fields}


@router.post("/contacts/groups/", response=GroupOut)
def group_create(request, data: GroupIn, *, dry_run: DryRun = False):
    """Create a group, e.g. for a mailing"""
    group = Group()
    values = _group_values(group, request) | data.dict()
    return _save_group(request, group, values, dry_run=dry_run)


@router.patch("/contacts/groups/{int:group_id}/", response=GroupOut)
def group_update(request, group_id: int, data: GroupPatch, *, dry_run: DryRun = False):
    """Rename, pin or archive a group, or let it apply to organizations"""
    group = get_object_or_404(Group, pk=group_id)
    values = _group_values(group, request) | data.dict(exclude_unset=True)
    return _save_group(request, group, values, dry_run=dry_run)


class SuggestionOut(Schema):
    short_name: str
    source: Literal["project", "deal", "organization_project", "organization_deal"]
    title: str = Field(description="The project or deal")
    url: str
    created_at: dt.datetime


class ReassignSuggestionOut(Schema):
    person: PersonOut
    primary_contact: str
    suggestion: SuggestionOut | None


class ReassignFilter(Schema):
    primary_contact: str | None = Field(
        default=None,
        description="Short name; defaults to all users who aren't active anymore",
    )
    since: dt.date | None = Field(
        default=None, description="Only projects and deals created since the date"
    )


def _user(short_name, loc, *, active_only=False):
    users = User.objects.by_short_name(short_name)
    if active_only:
        users = users.filter(is_active=True)
    if user := users.first():
        return user
    raise ValidationError([
        {
            "loc": loc,
            "msg": (
                _("Unknown or inactive user %r.")
                if active_only
                else _("Unknown user %r.")
            )
            % short_name,
        }
    ])


def _suggestion_out(suggestion, request):
    if not suggestion:
        return None
    item = suggestion["item"]
    return {
        "short_name": suggestion["user"].get_short_name(),
        "source": suggestion["source"],
        "title": str(item),
        "url": request.build_absolute_uri(item.get_absolute_url()),
        "created_at": item.created_at,
    }


@router.get("/contacts/people/reassign/", response=list[ReassignSuggestionOut])
@paginate
def person_reassign_suggestions(request, filters: Query[ReassignFilter]):
    """Active people whose primary contact isn't active anymore (or the given
    user), with a suggestion for a new primary contact: the lead of the
    latest project or the owner of the latest deal, the person's own before
    those of their organization"""
    people = (
        Person.objects
        .active()
        .select_related("organization", "primary_contact")
        .order_by("primary_contact", "given_name", "family_name", "pk")
    )
    if filters.primary_contact:
        people = people.filter(
            primary_contact=_user(filters.primary_contact, ["query", "primary_contact"])
        )
    else:
        people = people.filter(primary_contact__is_active=False)
    people = list(people)
    suggestions = primary_contact_suggestions(people, since=filters.since)
    return [
        {
            "person": person_list_out(person, request),
            "primary_contact": person.primary_contact.get_short_name(),
            "suggestion": _suggestion_out(suggestions.get(person.pk), request),
        }
        for person in people
    ]


class ReassignIn(InputSchema):
    from_: str | None = Field(
        default=None,
        alias="from",
        description="Short name, also of inactive users; with suggested it"
        " defaults to everyone who isn't active anymore",
    )
    to: str | None = Field(default=None, description="Short name of an active user")
    suggested: bool = Field(
        default=False,
        description="Reassign to the suggestions instead (see the GET endpoint);"
        " people without a suggestion stay",
    )
    since: dt.date | None = Field(
        default=None, description="With suggested: only projects and deals since"
    )


class ReassignChange(Schema):
    id: int
    full_name: str
    to: str


class ReassignOut(Schema):
    changes: list[ReassignChange]


@router.post("/contacts/people/reassign/", response=ReassignOut)
def person_reassign(request, data: ReassignIn, *, dry_run: DryRun = False):
    """Reassign the active people of a user to another active user or to the
    suggestions, e.g. when someone left; organizations whose primary contact
    isn't active anymore get their people's new one"""
    if bool(data.to) == data.suggested:
        raise ValidationError([
            {
                "loc": ["body", "data", "to"],
                "msg": _("Either reassign to someone or to the suggestions."),
            }
        ])
    if data.to and not data.from_:
        raise ValidationError([
            {"loc": ["body", "data", "from"], "msg": _("This field is required.")}
        ])
    if data.since and not data.suggested:
        # Not ignored: everyone would be reassigned
        raise ValidationError([
            {
                "loc": ["body", "data", "since"],
                "msg": _("Only when reassigning to the suggestions."),
            }
        ])
    people = Person.objects.active().select_related("primary_contact").order_by("pk")
    if data.from_:
        people = people.filter(
            primary_contact=_user(data.from_, ["body", "data", "from"])
        )
    else:
        people = people.filter(primary_contact__is_active=False)
    people = list(people)
    if data.to:
        user = _user(data.to, ["body", "data", "to"], active_only=True)
        targets = {person.pk: user for person in people}
    else:
        targets = {
            pk: suggestion["user"]
            for pk, suggestion in primary_contact_suggestions(
                people, since=data.since
            ).items()
        }
    changes = []
    with transaction.atomic():
        for person in people:
            if (user := targets.get(person.pk)) and user != person.primary_contact:
                person.primary_contact = user
                person.save(update_fields=["primary_contact"])
                take_over_organization(person)
                changes.append({
                    "id": person.pk,
                    "full_name": person.full_name,
                    "to": user.get_short_name(),
                })
        if dry_run:
            transaction.set_rollback(True)
    return {"changes": changes}
