from collections import defaultdict
from itertools import chain

from django.utils.text import capfirst, slugify
from django.utils.translation import gettext as _
from xlsxdocument import XLSXDocument

from workbench.contacts.models import (
    EmailAddress,
    Person,
    PhoneNumber,
    PostalAddress,
)
from workbench.logbook.models import HOURS_FOR_INVOICING
from workbench.templatetags.workbench import label
from workbench.tools.formats import Z1, Z2


class WorkbenchXLSXDocument(XLSXDocument):
    def add_sheet(self, title=None):
        # Excel doesn't allow longer names, openpyxl makes them unique by
        # adding numbers
        if title and len(title) > 31:
            title = title[:31]
            if title in self.workbook.sheetnames:
                title = title[:28]
        super().add_sheet(title)

    def table_from_queryset(self, queryset, additional=()):
        """Without the search index"""
        opts = queryset.model._meta
        fields = [field for field in opts.fields if field.name != "_fts"]
        self.add_sheet(slugify(str(opts.verbose_name_plural)))
        self.table(
            [
                "__str__",
                *(str(capfirst(field.verbose_name)) for field in fields),
                *(title for title, _value in additional),
            ],
            (
                [
                    str(instance),
                    *(
                        getattr(instance, f"get_{field.name}_display")()
                        if field.choices
                        else getattr(instance, field.name)
                        for field in fields
                    ),
                    *(value(instance) for _title, value in additional),
                ]
                for instance in queryset
            ),
        )

    def logged_hours(self, queryset):
        queryset = queryset.select_related(
            "created_by",
            "rendered_by",
            "service__project__owned_by",
            "invoice_service__invoice__owned_by",
            "invoice_service__invoice__project",
        )

        self.table_from_queryset(
            queryset,
            additional=[
                (capfirst(_("hourly rate")), lambda hours: hours.service.effort_rate),
                (capfirst(_("project")), lambda hours: hours.service.project),
                (
                    capfirst(_("invoice")),
                    lambda hours: (
                        hours.invoice_service.invoice if hours.invoice_service else None
                    ),
                ),
            ],
        )

        by_service_and_user = defaultdict(lambda: defaultdict(lambda: Z1))
        by_user = defaultdict(lambda: Z1)
        by_service_and_month = defaultdict(lambda: defaultdict(lambda: Z1))
        by_user_and_month = defaultdict(lambda: defaultdict(lambda: Z1))
        by_month = defaultdict(lambda: Z1)
        # Work is valued with the invoiced hours, everything else is time
        hours_for_invoicing_by_service = defaultdict(lambda: Z1)

        for h in queryset.annotate(hours_to_invoice=HOURS_FOR_INVOICING):
            hours_for_invoicing_by_service[h.service] += h.hours_to_invoice
            by_service_and_user[h.service][h.rendered_by] += h.hours
            by_user[h.rendered_by] += h.hours

            month = h.rendered_on.replace(day=1)
            by_service_and_month[h.service][month] += h.hours
            by_user_and_month[h.rendered_by][month] += h.hours
            by_month[month] += h.hours

        def value(service):
            return (
                None
                if service.effort_rate is None
                else hours_for_invoicing_by_service[service] * service.effort_rate
            )

        total_value = sum(
            (value(service) or Z2 for service in hours_for_invoicing_by_service), Z2
        )

        self.add_sheet(slugify(_("By service and user")))
        users = sorted(
            set(
                chain.from_iterable(
                    users.keys() for users in by_service_and_user.values()
                )
            )
        )

        self.table(
            [
                capfirst(t)
                for t in [
                    _("project"),
                    _("service"),
                    _("hourly rate"),
                    _("total hours"),
                    _("value"),
                ]
            ]
            + [user.get_short_name() for user in users],
            [
                [capfirst(_("total")), "", "", sum(by_user.values(), Z1), total_value]
                + [by_user.get(user) for user in users]
            ]
            + [
                [
                    service.project,
                    service,
                    service.effort_rate,
                    sum(by_users.values(), Z1),
                    value(service),
                ]
                + [by_users.get(user) for user in users]
                for service, by_users in sorted(
                    by_service_and_user.items(),
                    key=lambda row: (row[0].project_id, row[0].position),
                )
            ],
        )

        self.add_sheet(slugify(_("By service and month")))
        months = sorted(
            set(
                chain.from_iterable(
                    months.keys() for months in by_service_and_month.values()
                )
            )
        )
        self.table(
            [
                capfirst(t)
                for t in [
                    _("project"),
                    _("service"),
                    _("hourly rate"),
                    _("total hours"),
                    _("value"),
                ]
            ]
            + months,
            [
                [capfirst(_("total")), "", "", sum(by_month.values(), Z1), total_value]
                + [by_month.get(month) for month in months]
            ]
            + [
                [
                    service.project,
                    service,
                    service.effort_rate,
                    sum(by_months.values(), Z1),
                    value(service),
                ]
                + [by_months.get(month) for month in months]
                for service, by_months in sorted(
                    by_service_and_month.items(),
                    key=lambda row: (row[0].project_id, row[0].position),
                )
            ],
        )

        self.add_sheet(slugify(_("By user and month")))
        months = sorted(
            set(
                chain.from_iterable(
                    months.keys() for months in by_user_and_month.values()
                )
            )
        )
        self.table(
            [
                capfirst(t)
                for t in [
                    _("user"),
                    _("total"),
                ]
            ]
            + months,
            [
                [capfirst(_("total")), sum(by_month.values(), Z1)]
                + [by_month.get(month) for month in months]
            ]
            + [
                [
                    user,
                    sum(by_months.values(), Z1),
                ]
                + [by_months.get(month) for month in months]
                for user, by_months in sorted(
                    by_user_and_month.items(),
                    # key=lambda row: (row[0].project_id, row[0].position),
                )
            ],
        )

    def logged_costs(self, queryset):
        self.table_from_queryset(
            queryset.select_related(
                "created_by",
                "rendered_by",
                "service__project__owned_by",
                "invoice_service__invoice__owned_by",
                "invoice_service__invoice__project",
            ),
            additional=[
                (capfirst(_("service")), lambda cost: cost.service),
                (capfirst(_("project")), lambda cost: cost.service.project),
                (
                    capfirst(_("invoice")),
                    lambda cost: (
                        cost.invoice_service.invoice if cost.invoice_service else None
                    ),
                ),
            ],
        )

    def people(self, queryset):
        """The columns of a mailing list first (primary contact, organization,
        name, the complete postal address and its fields), then the other
        details"""
        people = queryset.select_related(
            "organization", "primary_contact"
        ).prefetch_related(
            "postaladdresses", "emailaddresses", "phonenumbers", "groups"
        )
        address_fields = [
            "street",
            "house_number",
            "address_suffix",
            "post_office_box",
            "postal_code",
            "city",
            "country",
            "postal_address_override",
        ]

        def lines(text):
            # Line breaks as LF, without the CR of the web forms' textareas
            return "\n".join(filter(None, (line.strip() for line in text.splitlines())))

        def first(details):
            # The first one is the primary one, like in the vCard export
            return next(iter(details.all()), None)

        def row(person):
            address = first(person.postaladdresses)
            return [
                person.primary_contact.get_full_name(),
                lines(person.organization.name) if person.organization else "",
                person.given_name,
                person.family_name,
                lines(address.postal_address) if address else "",
                *(
                    (
                        address.country.code
                        if field == "country"
                        else lines(getattr(address, field))
                    )
                    if address
                    else ""
                    for field in address_fields
                ),
                person.address,
                person.salutation,
                person.address_on_first_name_terms,
                person.job_title,
                # The organization's central ones if they have none
                person.contact_email,
                person.contact_phone_number,
                ", ".join(group.title for group in person.all_groups()),
                person.notes,
                person.birthday
                if person.year_of_birth_unknown
                else person.date_of_birth,
                person.is_archived,
                person.pk,
            ]

        self.add_sheet(slugify(_("people")))
        self.table(
            [
                str(label(Person, field))
                for field in [
                    "primary_contact",
                    "organization",
                    "given_name",
                    "family_name",
                ]
            ]
            + [str(capfirst(PostalAddress._meta.verbose_name))]
            + [str(label(PostalAddress, field)) for field in address_fields]
            + [
                str(label(Person, "address")),
                str(label(Person, "salutation")),
                str(label(Person, "address_on_first_name_terms")),
                str(label(Person, "job_title")),
                str(label(EmailAddress, "email")),
                str(label(PhoneNumber, "phone_number")),
                str(label(Person, "groups")),
                str(label(Person, "notes")),
                str(label(Person, "date_of_birth")),
                str(label(Person, "is_archived")),
                "ID",
            ],
            [row(person) for person in people],
        )

    def project_budget_statistics(self, statistics):
        self.add_sheet(_("projects"))
        self.table(
            [
                capfirst(_("project")),
                capfirst(_("owner")),
                _("sold"),
                _("discount"),
                _("Logbook"),
                _("Undefined rate"),
                capfirst(_("third party costs")),
                _("Invoiced"),
                capfirst(_("budget transfers")),
                _("Total hours"),
                capfirst(_("budgeted hours")),
                _("Delta"),
                capfirst(_("projected gross margin")),
                statistics["cutoff_date"],
            ],
            [
                (
                    project["project"],
                    project["project"].owned_by.get_short_name(),
                    project["sold"],
                    project["discount"],
                    project["logbook"],
                    project["effort_hours_with_rate_undefined"],
                    project["third_party_costs"],
                    project["invoiced"],
                    project["transferred"],
                    project["hours"],
                    project["service_hours"],
                    project["delta"],
                    project["projected_gross_margin"],
                    project["projected_gross_margin_on_cutoff_date"],
                )
                for project in statistics["statistics"]
            ],
        )
