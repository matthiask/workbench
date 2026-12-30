import datetime as dt
import itertools
import re
from urllib.parse import urlencode

import phonenumbers
from django.db import models
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext, gettext_lazy as _, ngettext
from django_countries.fields import CountryField

from workbench.accounts.models import User
from workbench.tools.formats import Z2, local_date_format
from workbench.tools.models import Model, SearchQuerySet
from workbench.tools.search import refresh_fts
from workbench.tools.urls import model_urls
from workbench.tools.validation import raise_if_errors


@model_urls
class Group(Model):
    open_in_modal = True

    title = models.CharField(_("title"), max_length=100)
    is_archived = models.BooleanField(
        _("is archived"),
        default=False,
        help_text=_(
            "People only in archived groups are archived automatically after"
            " five years without use. Groups don't keep organizations without"
            " active people."
        ),
    )

    applies_to_organizations = models.BooleanField(
        _("applies to organizations"),
        default=False,
        help_text=_(
            "For example industries: people are in the group through their"
            " organization, changes on people go to the organization."
        ),
    )

    is_pinned = models.BooleanField(
        _("is pinned"),
        default=False,
        help_text=_("Pinned groups are listed first, e.g. those of the company."),
    )

    class Meta:
        constraints = [
            # The APIs find groups by their title, GroupForm validates it
            models.UniqueConstraint(Lower("title"), name="contacts_group_unique_title")
        ]
        ordering = ("-is_pinned", Lower("title"), "pk")
        verbose_name = _("group")
        verbose_name_plural = _("groups")

    def __str__(self):
        return self.title

    def move_people_to_organizations(self):
        """People with an organization are in groups which apply to
        organizations through their organization"""
        memberships = Person.groups.through.objects.filter(
            group=self, person__organization__isnull=False
        )
        self.organization_set.add(
            *Organization.objects.filter(
                people__in=memberships.values("person")
            ).distinct()
        )
        memberships.delete()

    def move_organizations_to_people(self):
        """Groups which don't apply to organizations anymore keep their
        members: the people of the organizations join them"""
        self.person_set.add(
            *Person.objects.filter(organization__groups=self).exclude(groups=self)
        )
        self.organization_set.clear()

    def get_absolute_url(self):
        # Groups are lists of people
        return Person.urls["list"] + f"?g={self.pk}"


class OrganizationQuerySet(SearchQuerySet):
    def active(self):
        return self.filter(is_archived=False)


@model_urls
class Organization(Model):
    is_archived = models.BooleanField(
        _("is archived"),
        default=False,
        help_text=_("It is preferrable to archive records instead of deleting them."),
    )
    name = models.TextField(_("name"))
    is_private_person = models.BooleanField(_("is private person"), default=False)
    notes = models.TextField(_("notes"), blank=True)
    primary_contact = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name=_("primary contact"),
    )
    default_billing_address = models.TextField(
        _("default billing address"),
        blank=True,
        help_text=_(
            "Mainly useful for organizations with a centralized"
            " accounts payable departement."
        ),
    )
    email = models.EmailField(
        _("email address"),
        blank=True,
        help_text=_(
            "Central address, e.g. info@. It's shown on the organization's"
            " people too, don't add it to them."
        ),
    )
    accounts_payable_email = models.EmailField(
        _("accounts payable email address"),
        blank=True,
        help_text=_("Optional, e.g. for invoices and payment reminders."),
    )
    phone_number = models.CharField(
        _("phone number"),
        max_length=100,
        blank=True,
        help_text=_(
            "Central number, e.g. the reception. It's shown on the"
            " organization's people too, don't add it to them."
        ),
    )
    groups = models.ManyToManyField(Group, verbose_name=_("groups"), blank=True)

    _fts = models.TextField(editable=False, blank=True)

    objects = OrganizationQuerySet.as_manager()

    class Meta:
        ordering = ("name", "pk")
        verbose_name = _("organization")
        verbose_name_plural = _("organizations")

    def __str__(self):
        parts = [self.name.replace("\n", " ")]
        if self.is_archived:
            parts.append(gettext("(archived)"))
        return " ".join(parts)

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude)
        errors = {}
        if self.phone_number and "phone_number" not in (exclude or ()):
            self.phone_number = normalize_phone_number(
                self.phone_number, "phone_number", errors
            )
        raise_if_errors(errors)

    @property
    def pretty_phone_number(self):
        return pretty_phone_number(self.phone_number)

    def fts_text(self):
        """The central phone number, email addresses and the notes are
        searchable"""
        return " ".join(
            filter(
                None,
                [
                    phone_number_search_text(self.phone_number)
                    if self.phone_number
                    else "",
                    self.email,
                    self.accounts_payable_email,
                    self.notes,
                ],
            )
        )

    def save(self, *args, **kwargs):
        renamed = (
            self.pk
            and Organization.objects.filter(pk=self.pk).exclude(name=self.name).exists()
        )
        self._fts = self.fts_text()
        if (update_fields := kwargs.get("update_fields")) is not None:
            kwargs["update_fields"] = {*update_fields, "_fts"}
        super().save(*args, **kwargs)
        if renamed:
            self.refresh_related_fts()

    save.alters_data = True

    def archive_warning(self):
        """Archiving an organization archives its active people too, see
        ``archive_people()``"""
        if count := self.people.active().count():
            return ngettext(
                "%(count)s person of this organization is still active and"
                " will be archived too.",
                "%(count)s people of this organization are still active and"
                " will be archived too.",
                count,
            ) % {"count": count}
        return None

    def active_sites_and_running_recurring_invoices(self):
        """Querysets of what still runs for the organization, which keep it
        active"""
        from workbench.hosting.models import Site
        from workbench.invoices.models import RecurringInvoice

        return (
            Site.objects.active().filter(customer=self),
            RecurringInvoice.objects.open().filter(customer=self),
        )

    def archive_running_warning(self, user):
        """Archiving an organization warns about its active sites (only for
        users with the ``HOSTING`` feature) and running recurring invoices"""
        from workbench.accounts.features import FEATURES

        sites, recurring = self.active_sites_and_running_recurring_invoices()
        related = []
        if user.features[FEATURES.HOSTING] and (count := sites.count()):
            related.append(
                ngettext("%(count)s active site", "%(count)s active sites", count)
                % {"count": count}
            )
        if count := recurring.count():
            related.append(
                ngettext(
                    "%(count)s running recurring invoice",
                    "%(count)s running recurring invoices",
                    count,
                )
                % {"count": count}
            )
        if not related:
            return None
        return _("This organization still has %(related)s.") % {
            "related": ", ".join(related)
        }

    def archive_open_warning(self):
        """Archiving an organization warns about its open projects, deals and
        invoices and its external work on open projects, see
        ``organization_in_use()``"""
        from workbench.deals.models import Deal
        from workbench.invoices.models import Invoice
        from workbench.projects.models import Project

        related = []
        if count := Project.objects.open().filter(customer=self).count():
            related.append(
                ngettext("%(count)s open project", "%(count)s open projects", count)
                % {"count": count}
            )
        if count := Deal.objects.filter(customer=self, status=Deal.OPEN).count():
            related.append(
                ngettext("%(count)s open deal", "%(count)s open deals", count)
                % {"count": count}
            )
        if count := Invoice.objects.open().filter(customer=self).count():
            related.append(
                ngettext("%(count)s open invoice", "%(count)s open invoices", count)
                % {"count": count}
            )
        if count := (
            Project.objects
            .open()
            .filter(external_work__provided_by=self)
            .distinct()
            .count()
        ):
            related.append(
                ngettext(
                    "external work on %(count)s open project",
                    "external work on %(count)s open projects",
                    count,
                )
                % {"count": count}
            )
        if not related:
            return None
        return _("This organization still has %(related)s.") % {
            "related": ", ".join(related)
        }

    def archive_people(self):
        return self.people.active().update(is_archived=True)

    archive_people.alters_data = True

    def refresh_related_fts(self):
        """The search texts of related objects contain the name"""
        from workbench.deals.models import Deal
        from workbench.invoices.models import Invoice, RecurringInvoice
        from workbench.offers.models import Offer
        from workbench.projects.models import Campaign, Project

        refresh_fts(self.people.all())
        refresh_fts(Campaign.objects.filter(customer=self))
        refresh_fts(Project.objects.filter(customer=self))
        refresh_fts(Offer.objects.filter(project__customer=self))
        refresh_fts(Deal.objects.filter(customer=self))
        refresh_fts(Invoice.objects.filter(customer=self))
        refresh_fts(RecurringInvoice.objects.filter(customer=self))
        refresh_fts(self.sites.all())

    @classmethod
    def allow_delete(cls, instance, request):
        return None

    def recent_projects(self):
        return self.project_set.select_related("owned_by")[:10]

    def recent_invoices(self):
        return self.invoice_set.select_related("owned_by")[:10]

    def open_recurring_invoices(self):
        return self.recurringinvoice_set.open().select_related("owned_by")

    def postal_addresses(self):
        return organization_postal_addresses(self)

    def recent_offers(self):
        from workbench.offers.models import Offer

        return Offer.objects.filter(project__customer=self).select_related(
            "project", "owned_by"
        )[:10]

    def recent_deals(self):
        return self.deal_set.select_related("owned_by").order_by("-pk")[:10]

    @cached_property
    def statistics(self):
        from workbench.reporting.project_budget_statistics import (
            project_budget_statistics,
        )
        from workbench.reporting.squeeze import gross_margin_components
        from workbench.reporting.utils import accepted_offers_by_project

        pbs = project_budget_statistics(self.project_set.all())["overall"]
        # The accepted offers, budget transfers to and from projects of other
        # organizations aren't sold to this one
        pbs["sold"] = sum(
            (
                row["total"]
                for row in accepted_offers_by_project(self.project_set.all()).values()
            ),
            Z2,
        )
        # As of today like the hours and the budget statistics
        today = dt.date.today()
        gross_margin = sum(
            (
                row["invoiced"]
                for row in gross_margin_components(
                    self.project_set.all(), invoiced_until=today
                ).values()
            ),
            Z2,
        )

        invoices = (
            self.invoice_set
            .invoiced()
            .filter(project__isnull=True, invoiced_on__lte=today)
            .order_by()
            .aggregate(Sum("total_excl_tax"), Sum("third_party_costs"))
        )

        pbs["invoiced"] += invoices["total_excl_tax__sum"] or Z2
        gross_margin += (invoices["total_excl_tax__sum"] or Z2) - (
            invoices["third_party_costs__sum"] or Z2
        )

        pbs["gross_margin_per_hour"] = (
            gross_margin / pbs["hours"] if pbs["hours"] else None
        )
        return pbs


class PersonQuerySet(SearchQuerySet):
    def active(self):
        return self.filter(is_archived=False)

    def in_group(self, group):
        """People in the group, also through their organization if the group
        applies to organizations"""
        return self.filter(in_group_q(group))

    def without_complete_postal_address(self):
        """People without a postal address with postal code and city (street
        and post office box are optional; or one which is overridden
        completely), or with an address which doesn't print well, e.g. for
        mailings"""
        addresses = PostalAddress.objects.filter(person=OuterRef("pk"))
        return self.filter(
            ~Exists(
                addresses.filter(
                    ~Q(postal_address_override="") | (~Q(postal_code="") & ~Q(city=""))
                )
            )
            | Exists(addresses.filter(postal_address_to_check_q()))
            # A whole address in the name of the organization
            | Q(organization__name__regex=r"\n\s*[0-9]{4,5}\s")
        )

    def without_groups(self):
        """People in no active group, also not through their organization"""
        return self.exclude(groups__is_archived=False).exclude(
            organization__in=Organization.objects.filter(
                groups__is_archived=False, groups__applies_to_organizations=True
            )
        )


def postal_address_to_check_q():
    """Postal addresses which don't print well: line breaks in fields,
    placeholders instead of a street, Swiss postal codes without four digits,
    an address suffix repeating the organization, overrides without postal
    code"""
    line_breaks = Q()
    for field in [
        "street",
        "house_number",
        "address_suffix",
        "post_office_box",
        "postal_code",
        "city",
    ]:
        line_breaks |= Q(**{f"{field}__contains": "\n"})
    placeholder = r"^([^[:alnum:]]+|x)$"
    return (
        line_breaks
        | (
            Q(postal_address_override="")
            & (
                Q(street__iregex=placeholder)
                | Q(house_number__iregex=placeholder)
                | (Q(country="CH") & ~Q(postal_code__regex=r"^[0-9]{4}$"))
                | (
                    ~Q(address_suffix="")
                    & Q(address_suffix__icontains=F("person__organization__name"))
                )
            )
        )
        | (
            ~Q(postal_address_override="")
            & ~Q(postal_address_override__regex=r"[0-9]{4,5}\s+\S")
        )
    )


def in_group_q(group):
    """``group`` may be a group or an expression (e.g. ``OuterRef``)"""
    return Q(
        id__in=Person.groups.through.objects.filter(group=group).values("person")
    ) | Q(
        organization__in=Organization.groups.through.objects.filter(
            group=group, group__applies_to_organizations=True
        ).values("organization")
    )


@model_urls
class Person(Model):
    is_archived = models.BooleanField(
        _("is archived"),
        default=False,
        help_text=_("It is preferrable to archive records instead of deleting them."),
    )
    given_name = models.CharField(_("given name"), max_length=100)
    family_name = models.CharField(_("family name"), max_length=100)
    address = models.CharField(
        _("address"), max_length=100, blank=True, help_text=_("Mr./Ms./...")
    )
    address_on_first_name_terms = models.BooleanField(
        _("address on first-name terms"), default=False
    )
    salutation = models.CharField(
        _("complete salutation"),
        max_length=100,
        help_text=_("Dear John/Dear Ms Smith"),
    )
    job_title = models.CharField(
        _("job title"),
        max_length=100,
        blank=True,
        help_text=_("Not part of the postal address."),
    )
    date_of_birth = models.DateField(_("date of birth"), blank=True, null=True)
    year_of_birth_unknown = models.BooleanField(
        _("year of birth unknown"),
        default=False,
        help_text=_("Only the day and the month of the date of birth are known."),
    )
    notes = models.TextField(_("notes"), blank=True)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("organization"),
        related_name="people",
    )
    primary_contact = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name=_("primary contact"),
    )
    groups = models.ManyToManyField(Group, verbose_name=_("groups"), blank=True)
    _fts = models.TextField(editable=False, blank=True)

    objects = PersonQuerySet.as_manager()

    class Meta:
        ordering = ["given_name", "family_name", "pk"]
        verbose_name = _("person")
        verbose_name_plural = _("people")

    def __str__(self):
        parts = [self.full_name]
        if self.is_archived:
            parts.append(gettext("(archived)"))
        return " ".join(parts)

    @property
    def birthday(self):
        """The date of birth formatted without the year if it isn't known"""
        return local_date_format(
            self.date_of_birth, fmt="d.m." if self.year_of_birth_unknown else None
        )

    @property
    def full_name(self):
        return " ".join(filter(None, (self.given_name, self.family_name)))

    def all_groups(self):
        """The person's groups and those of their organization which apply to
        organizations"""
        groups = {group.pk: group for group in self.groups.all()}
        if self.organization:
            groups |= {
                group.pk: group
                for group in self.organization.groups.all()
                if group.applies_to_organizations
            }
        return sorted(
            groups.values(),
            key=lambda group: (not group.is_pinned, group.title.lower(), group.pk),
        )

    def add_to_group(self, group):
        """Groups which apply to organizations go to the organization, like in
        the person form; only people without organization are members
        themselves (also those who move into one)"""
        if group.applies_to_organizations and self.organization:
            self.organization.groups.add(group)
            self.groups.remove(group)
        else:
            self.groups.add(group)

    def remove_from_group(self, group, *, from_organization=True):
        """Also removes groups which apply to organizations from the
        organization, like unchecking them in the person form"""
        self.groups.remove(group)
        if from_organization and group.applies_to_organizations and self.organization:
            self.organization.groups.remove(group)

    @property
    def name_with_organization(self):
        if self.organization and not self.organization.is_private_person:
            return f"{self.organization} / {self.full_name}"
        return self.full_name

    @property
    def contact_email(self):
        """The first email address, else the organization's central one
        (central details aren't copied to the people)"""
        return next(
            (detail.email for detail in self.emailaddresses.all()),
            self.organization.email if self.organization else "",
        )

    @property
    def contact_phone_number(self):
        """The first phone number, else the organization's central one"""
        return next(
            (detail.phone_number for detail in self.phonenumbers.all()),
            self.organization.phone_number if self.organization else "",
        )

    @property
    def pretty_contact_phone_number(self):
        return pretty_phone_number(self.contact_phone_number)

    @classmethod
    def allow_delete(cls, instance, request):
        return None

    def recent_projects(self):
        return self.project_set.select_related("owned_by")[:10]

    def possible_duplicates(self):
        from workbench.contacts.merge import duplicates_of

        return duplicates_of(self)

    def recent_deals(self):
        return self.deal_set.select_related("owned_by").order_by("-pk")[:10]

    def recent_invoices(self):
        return self.invoice_set.select_related("owned_by")[:10]

    def fts_text(self):
        return " ".join(
            itertools.chain(
                [self.organization.name if self.organization else ""],
                [self.job_title],
                (
                    phone_number_search_text(detail.phone_number)
                    for detail in self.phonenumbers.all()
                ),
                (detail.email for detail in self.emailaddresses.all()),
                (detail.postal_address for detail in self.postaladdresses.all()),
            )
        )

    def _related_fts(self):
        """The related objects whose search texts contain the name"""
        from workbench.deals.models import Deal
        from workbench.invoices.models import Invoice, RecurringInvoice
        from workbench.offers.models import Offer
        from workbench.projects.models import Project

        return [
            Project.objects.filter(contact=self),
            Offer.objects.filter(project__contact=self),
            Deal.objects.filter(contact=self),
            Invoice.objects.filter(contact=self),
            RecurringInvoice.objects.filter(contact=self),
        ]

    def refresh_related_fts(self):
        """The search texts of related objects contain the name"""
        for queryset in self._related_fts():
            refresh_fts(queryset)

    def delete(self, *args, **kwargs):
        # The deleted name shouldn't be found in the objects it was the
        # contact of anymore
        related = [
            (queryset.model, list(queryset.values_list("pk", flat=True)))
            for queryset in self._related_fts()
        ]
        # Undecided outreaches have nobody to send to anymore, also those
        # skipped for now (retried every night); decided ones stay without
        # the person
        self.newsletter_outreaches.filter(email_sent=False).exclude(
            skipped_reason=NewsletterOutreach.SKIP_REJECTED
        ).delete()
        result = super().delete(*args, **kwargs)
        for model, pks in related:
            refresh_fts(model.objects.filter(pk__in=pks))
        return result

    delete.alters_data = True

    def save(self, *args, **kwargs):
        renamed = (
            self.pk
            and Person.objects
            .filter(pk=self.pk)
            .exclude(given_name=self.given_name, family_name=self.family_name)
            .exists()
        )
        if self.pk:
            self._fts = self.fts_text()
        super().save(*args, **kwargs)
        if renamed:
            self.refresh_related_fts()

    save.alters_data = True


def update_organization_archival(person):
    """Archive the organization with its last active person, unless it has
    open projects or deals (someone will add a new contact), active sites or
    running recurring invoices, and unarchive
    it with one of its people. Returns the organization if it changed."""
    organization = person.organization
    if not organization:
        return None
    if person.is_archived:
        return archive_organization_without_people(organization)
    return unarchive_organization(person)


def archive_organization_without_people(organization):
    """Archive the organization if it has no active people anymore, unless it
    has open projects or deals, active sites or running recurring invoices.
    Returns the organization if it changed."""
    if (
        organization.is_archived
        or organization.people.active().exists()
        or organization_in_use(organization)
    ):
        return None
    organization.is_archived = True
    organization.save()
    return organization


def organization_in_use(organization):
    """Open projects or deals, external work of open projects, active sites,
    running recurring invoices or open invoices (in preparation or sent, like
    in the automatic archiving) keep organizations active"""
    from workbench.deals.models import Deal
    from workbench.invoices.models import Invoice
    from workbench.planning.models import ExternalWork
    from workbench.projects.models import Project

    return (
        Project.objects.open().filter(customer=organization).exists()
        or Invoice.objects.open().filter(customer=organization).exists()
        or ExternalWork.objects.filter(
            provided_by=organization, project__closed_on__isnull=True
        ).exists()
        or Deal.objects.filter(customer=organization, status=Deal.OPEN).exists()
        or any(
            queryset.exists()
            for queryset in organization.active_sites_and_running_recurring_invoices()
        )
    )


def person_open_projects_and_deals(person):
    """Open projects and open deals of the person (as their contact)"""
    from workbench.deals.models import Deal
    from workbench.projects.models import Project

    return (
        Project.objects.open().filter(contact=person),
        Deal.objects.filter(contact=person, status=Deal.OPEN),
    )


def person_in_use(person):
    """Open projects, deals and invoices, running recurring invoices and
    active users linked to them keep people active, like
    ``organization_in_use()``"""
    from workbench.accounts.models import User
    from workbench.invoices.models import Invoice, RecurringInvoice

    return any(
        queryset.exists()
        for queryset in [
            *person_open_projects_and_deals(person),
            Invoice.objects.open().filter(contact=person),
            RecurringInvoice.objects.open().filter(contact=person),
            User.objects.filter(person=person, is_active=True),
        ]
    )


def person_archive_open_warning(person, *, exclude_customer=None):
    """Warning (``archive-open``) when archiving the contact of open projects,
    deals and invoices, like ``Organization.archive_open_warning()``, or None;
    those of ``exclude_customer`` are left out (archiving it warns about
    them)"""
    from workbench.invoices.models import Invoice

    projects, deals = (
        queryset.exclude(customer=exclude_customer) if exclude_customer else queryset
        for queryset in person_open_projects_and_deals(person)
    )
    related = []
    if count := projects.count():
        related.append(
            ngettext("%(count)s open project", "%(count)s open projects", count)
            % {"count": count}
        )
    if count := deals.count():
        related.append(
            ngettext("%(count)s open deal", "%(count)s open deals", count)
            % {"count": count}
        )
    invoices = Invoice.objects.open().filter(contact=person)
    if exclude_customer:
        invoices = invoices.exclude(customer=exclude_customer)
    if count := invoices.count():
        related.append(
            ngettext("%(count)s open invoice", "%(count)s open invoices", count)
            % {"count": count}
        )
    if not related:
        return None
    return _("%(person)s is the contact of %(related)s.") % {
        "person": person,
        "related": ", ".join(related),
    }


def unarchive_organization(person):
    """Active people (also new ones, moved or merged) unarchive their
    organization. Returns the organization if it changed."""
    organization = person.organization
    if person.is_archived or not organization or not organization.is_archived:
        return None
    organization.is_archived = False
    organization.save()
    return organization


# Types of private addresses, e.g. Home, Privat or Zuhause
HOME_TYPE = re.compile(r"(home|hause|privat)", re.IGNORECASE)


class PersonDetail(Model):
    """Email addresses, phone numbers and postal addresses of people, in the
    order of their ``position`` per person and kind: the first one is the
    primary one, e.g. for mailings and integrations"""

    # Suggested in the forms, other types can still be entered
    TYPES = ("Work", "Home")

    type = models.CharField(_("type"), max_length=40, default="Work")
    position = models.PositiveIntegerField(_("position"), default=0)

    class Meta:
        abstract = True

    @property
    def urls(self):
        return self.person.urls

    def get_absolute_url(self):
        return self.person.urls["detail"]

    def save(self, *args, **kwargs):
        # The suggested types in their spelling, e.g. Home instead of home
        self.type = str(self.type).strip()
        self.type = next(
            (type for type in self.TYPES if type.casefold() == self.type.casefold()),
            self.type,
        )
        if not self.pk and not self.position:
            # New details go at the end
            self.position = (
                self.siblings().aggregate(models.Max("position"))["position__max"] or 0
            ) + 1
        super().save(*args, **kwargs)

    save.alters_data = True

    def siblings(self):
        """The person's details of the same kind, including this one"""
        return type(self)._default_manager.filter(person=self.person_id)

    def move_to(self, position):
        """Moves the detail to the position (1 is the first, positions beyond
        the end move it to the end) and numbers the person's details of the
        same kind 1, 2, 3, ..."""
        # Earlier moves may have renumbered this detail in the database
        self.refresh_from_db(fields=["position"])
        details = list(self.siblings().exclude(pk=self.pk))
        details.insert(max(position, 1) - 1, self)
        renumber(details)

    move_to.alters_data = True


def renumber(details):
    """Numbers the details (of one person and kind) 1, 2, 3, ... in the order
    given; ``update()`` leaves the person's search text alone, the order
    doesn't change it"""
    for index, detail in enumerate(details, 1):
        if detail.position != index:
            type(detail)._default_manager.filter(pk=detail.pk).update(position=index)
            detail.position = index


def normalize_phone_number(value, field, errors):
    """The number in E.164 format, Swiss numbers don't need the country
    code; adds an error for invalid numbers and returns them unchanged"""
    try:
        number = phonenumbers.parse(value, "CH")
    except phonenumbers.NumberParseException as exc:
        errors[field] = str(exc)
        return value
    if not phonenumbers.is_valid_number(number):
        errors[field] = _("Phone number invalid.")
        return value
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def pretty_phone_number(value):
    try:
        return phonenumbers.format_number(
            phonenumbers.parse(value), phonenumbers.PhoneNumberFormat.INTERNATIONAL
        )
    except Exception:  # noqa: BLE001
        return value


def phone_number_search_text(value):
    """The number as stored (E.164) and in national notation with and without
    the trunk prefix, e.g. ``+41795551234 0795551234 795551234``: the search
    ignores the + and finds numbers by the beginning of their digits, see
    ``workbench.tools.search.process_query()``"""
    try:
        number = phonenumbers.parse(value, "CH")
    except phonenumbers.NumberParseException:
        return value
    national = phonenumbers.format_number(
        number, phonenumbers.PhoneNumberFormat.NATIONAL
    )
    return " ".join(
        dict.fromkeys([
            value,
            re.sub(r"\D", "", national),
            phonenumbers.national_significant_number(number),
        ])
    )


class PhoneNumber(PersonDetail):
    TYPES = ("Work", "Mobile", "Home")

    person = models.ForeignKey(
        Person,
        on_delete=models.CASCADE,
        verbose_name=_("person"),
        related_name="phonenumbers",
    )
    phone_number = models.CharField(_("phone number"), max_length=100)

    class Meta:
        ordering = ("position", "id")
        verbose_name = _("phone number")
        verbose_name_plural = _("phone numbers")

    def __str__(self):
        return self.phone_number

    def clean_fields(self, exclude):
        super().clean_fields(exclude)
        errors = {}
        self.phone_number = normalize_phone_number(
            self.phone_number, "phone_number", errors
        )
        raise_if_errors(errors, exclude)

    @property
    def pretty_number(self):
        return pretty_phone_number(self.phone_number)


class EmailAddress(PersonDetail):
    person = models.ForeignKey(
        Person,
        on_delete=models.CASCADE,
        verbose_name=_("person"),
        related_name="emailaddresses",
    )
    email = models.EmailField(_("email"), max_length=254)

    class Meta:
        ordering = ("position", "id")
        verbose_name = _("email address")
        verbose_name_plural = _("email addresses")

    def __str__(self):
        return self.email


class PostalAddress(PersonDetail):
    person = models.ForeignKey(
        Person,
        on_delete=models.CASCADE,
        verbose_name=_("person"),
        related_name="postaladdresses",
    )
    street = models.CharField(_("street"), max_length=100, blank=True)
    house_number = models.CharField(_("house number"), max_length=20, blank=True)
    address_suffix = models.CharField(
        _("address suffix"),
        max_length=100,
        blank=True,
        help_text=_("E.g. c/o, a department or a building; above the street."),
    )
    post_office_box = models.CharField(
        _("post office box"),
        max_length=100,
        blank=True,
        help_text=_("E.g. Postfach or Postfach 686; below the street."),
    )
    postal_code = models.CharField(_("postal code"), max_length=20)
    city = models.CharField(_("city"), max_length=100)
    country = CountryField(_("country"), default="CH")
    postal_address_override = models.TextField(
        _("override"),
        blank=True,
        help_text=_("Completely overrides the postal address if set."),
    )

    class Meta:
        ordering = ("position", "id")
        verbose_name = _("postal address")
        verbose_name_plural = _("postal addresses")

    def __str__(self):
        return self.postal_address

    def address_lines(self):
        """The lines below the name, in the order of Swiss Post"""
        return list(
            filter(
                None,
                [
                    self.address_suffix,
                    " ".join(filter(None, (self.street, self.house_number))),
                    self.post_office_box,
                    " ".join(filter(None, (self.postal_code, self.city))),
                    self.country.name if self.country.code != "CH" else "",
                ],
            )
        )

    @property
    def is_private(self):
        """Private addresses (by their type, e.g. Home, Privat or Zuhause)
        leave out the organization and aren't the organization's addresses"""
        return bool(HOME_TYPE.search(self.type))

    @property
    def postal_address(self):
        if self.postal_address_override:
            return self.postal_address_override
        lines = [
            self.person.organization.name
            if self.person.organization
            and not self.person.organization.is_private_person
            and not self.is_private
            else "",
            self.person.full_name,
            *self.address_lines(),
        ]
        return "\n".join(filter(None, lines))

    def get_maps_url(self):
        parts = [self.street, self.house_number, self.postal_code, self.city]
        if any(parts):
            return "https://www.google.com/maps?{}".format(
                urlencode({"q": " ".join(parts)})
            )
        return None


ADDRESS_FIELDS = (
    "street",
    "house_number",
    "address_suffix",
    "post_office_box",
    "postal_code",
    "city",
    "country",
    "postal_address_override",
)


def organization_postal_addresses(organization, *, exclude_person=None):
    """Distinct postal addresses of the organization's active people, those
    of most people first, without private addresses (e.g. Home) and those
    ``exclude_person`` has already

    Returns dicts with the ``fields`` of ``ADDRESS_FIELDS``, the ``type``,
    the address on one ``line``, the ``people`` who have it (and their
    ``names``) and their ``addresses``."""
    addresses = {}
    for address in (
        PostalAddress.objects
        .filter(person__organization=organization, person__is_archived=False)
        # Private addresses aren't the organization's
        .exclude(type__iregex=HOME_TYPE.pattern)
        .select_related("person")
        .order_by("person__given_name", "person__family_name", "position", "pk")
    ):
        fields = {
            field: str(getattr(address, field)).strip() for field in ADDRESS_FIELDS
        }
        entry = addresses.setdefault(
            tuple(value.casefold() for value in fields.values()),
            {
                "fields": fields,
                "type": address.type,
                "line": ", ".join(
                    line.strip()
                    for line in address.postal_address_override.splitlines()
                    if line.strip()
                )
                or ", ".join(address.address_lines()),
                "people": [],
                "addresses": [],
            },
        )
        entry["addresses"].append(address)
        if address.person not in entry["people"]:
            entry["people"].append(address.person)
    if exclude_person:
        for key, entry in list(addresses.items()):
            if exclude_person in entry["people"]:
                del addresses[key]
    for entry in addresses.values():
        entry["names"] = ", ".join(person.full_name for person in entry["people"])
    return sorted(addresses.values(), key=lambda entry: -len(entry["people"]))


def default_billing_address(*, organization=None, person=None):
    """The first postal address for billing (``postal_address_choices()``)
    which isn't the person's private address, unless the organization is a
    private person, else the organization's; or None"""
    private_ok = bool(organization and organization.is_private_person)
    for type, address in postal_address_choices(
        person=person, organization=organization, for_billing=True
    ):
        if private_ok or not HOME_TYPE.search(str(type)):
            return address
    if person and organization:
        return default_billing_address(organization=organization)
    return None


def postal_address_choices(*, organization=None, person=None, for_billing=False):
    """Postal addresses of the person, or of the organization's people

    Returns a list of ``(type, postal_address)`` tuples."""
    postal_addresses = []

    if person:
        if (
            for_billing
            and person.organization
            and person.organization.default_billing_address
        ):
            postal_addresses.append((
                _("default billing address"),
                person.organization.default_billing_address,
            ))
        postal_addresses.extend(
            (pa.type, pa.postal_address)
            for pa in PostalAddress.objects.filter(person=person).select_related(
                "person__organization"
            )
        )

    if organization and (not person or not postal_addresses):
        if for_billing and organization.default_billing_address:
            postal_addresses.append((
                _("default billing address"),
                organization.default_billing_address,
            ))
        postal_addresses.extend(
            (pa.type, pa.postal_address)
            for pa in PostalAddress.objects
            .filter(person__organization=organization)
            .exclude(person=person)
            .exclude(person__is_archived=True)
            # Private addresses aren't the organization's
            .exclude(type__iregex=HOME_TYPE.pattern)
            .select_related("person__organization")
        )

    return postal_addresses


class NewsletterOutreach(Model):
    """Transactional newsletter onboarding for a person (ex-Make Zwischenstation).

    Created when a contact is synced for outreach; a Basecamp to-do collects the
    greeting. Completing the to-do approves sending via Brevo.
    """

    SKIP_REJECTED = "rejected"

    # Kept without the person when it's deleted once decided (sent or
    # rejected): one mail per address, also for a person created again
    person = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="newsletter_outreaches",
        verbose_name=_("person"),
    )
    email = models.EmailField(_("email"))
    given_name = models.CharField(_("given name"), max_length=200)
    family_name = models.CharField(_("family name"), max_length=200)
    address = models.CharField(_("address"), max_length=200, blank=True)
    salutation = models.CharField(_("salutation"), max_length=200, blank=True)
    organization_name = models.CharField(_("organization"), max_length=200, blank=True)
    primary_contact = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name=_("primary contact"),
    )
    primary_contact_name = models.CharField(
        _("primary contact name"), max_length=200, blank=True
    )
    primary_contact_email = models.EmailField(_("primary contact email"), blank=True)
    portrait_url = models.URLField(_("portrait URL"), blank=True)
    greeting_message = models.TextField(_("greeting message"), blank=True)
    basecamp_todo_id = models.BigIntegerField(
        _("Basecamp to-do ID"),
        blank=True,
        null=True,
        unique=True,
    )
    send_approved = models.BooleanField(_("send approved"), default=False)
    approved_at = models.DateTimeField(_("approved at"), blank=True, null=True)
    email_sent = models.BooleanField(_("email sent"), default=False)
    sent_at = models.DateTimeField(_("sent at"), blank=True, null=True)
    skipped_reason = models.CharField(_("skipped reason"), max_length=100, blank=True)
    created_at = models.DateTimeField(_("created at"), default=timezone.now)

    class Meta:
        ordering = ("-created_at", "pk")
        verbose_name = _("newsletter outreach")
        verbose_name_plural = _("newsletter outreaches")
        constraints = [
            models.UniqueConstraint(
                fields=["person", "email"],
                condition=models.Q(email_sent=False),
                name="contacts_newsletteroutreach_open_person_email",
            ),
        ]

    def __str__(self):
        return f"{self.given_name} {self.family_name} <{self.email}>"

    # Copies of the primary contact, as of approving and sending
    SENDER_FIELDS = ["primary_contact_name", "primary_contact_email", "portrait_url"]

    # Copies of the person, as of sending
    RECIPIENT_FIELDS = [
        "given_name",
        "family_name",
        "address",
        "salutation",
        "organization_name",
    ]

    def refresh_recipient_from_person(self):
        """The recipient's current names and organization, e.g. corrected
        since creating the to-do"""
        person = self.person
        self.given_name = person.given_name
        self.family_name = person.family_name
        self.address = person.address
        self.salutation = person.salutation
        self.organization_name = person.organization.name if person.organization else ""

    def refresh_sender_from_user(self):
        """The sender's current name, email and portrait (kept if the user
        has none)"""
        user = self.primary_contact
        self.primary_contact_name = user.get_full_name() or self.primary_contact_name
        self.primary_contact_email = user.email or self.primary_contact_email
        self.portrait_url = user.portrait_url or self.portrait_url
