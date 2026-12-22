import re
from collections import namedtuple
from decimal import Decimal

from django.db import models
from django.db.models import Q
from django.http import Http404
from django.urls import reverse
from django.utils import dateparse
from django.utils.html import conditional_escape, format_html, mark_safe
from django.utils.text import capfirst
from django.utils.translation import gettext as _

from workbench.accounts.features import FEATURES, LABELS
from workbench.accounts.models import SpecialistField, Team, User
from workbench.awt.models import (
    Absence,
    Employment,
    Holiday,
    VacationDaysOverride,
    Year,
)
from workbench.contacts.models import (
    EmailAddress,
    Organization,
    Person,
    PhoneNumber,
    PostalAddress,
)
from workbench.credit_control.models import CreditEntry
from workbench.deals.models import Contribution, Deal, Value, ValueType
from workbench.expenses.models import ExpenseReport
from workbench.hosting.models import Server, Site, SiteContact
from workbench.invoices.models import (
    Invoice,
    ProjectedInvoice,
    RecurringInvoice,
    Service as InvoiceService,
)
from workbench.logbook.models import Break, LoggedCost, LoggedHours
from workbench.notes.models import TARGETS as NOTE_TARGETS, Note, visible_content_types
from workbench.offers.models import Offer, OfferHeading
from workbench.planning.models import (
    ExternalWork,
    Milestone,
    PlannedWork,
)
from workbench.projects.models import (
    BudgetTransfer,
    Campaign,
    InternalType,
    InternalTypeUser,
    Project,
    Service as ProjectService,
)
from workbench.reporting.models import CostCenter
from workbench.tools.formats import local_date_format


# This is an object which __contains__ everything
EVERYTHING = type("c", (), {"__contains__": lambda *a: True})()

Change = namedtuple("Change", "changes created_at pretty_user_name values version")


def default_if_none(value, default):
    return default if value is None else value


ARRAY_ELEMENT_RE = re.compile(r'"((?:[^"\\]|\\.)*)"|([^,{}]+)')


def parse_array(value):
    """Parse the text representation of a one-dimensional PostgreSQL array"""
    return [
        re.sub(r"\\(.)", r"\1", quoted) if unquoted is None else unquoted.strip()
        for quoted, unquoted in (
            (m[1], m[2]) for m in ARRAY_ELEMENT_RE.finditer(value.strip("{}"))
        )
    ]


class Prettifier:
    def __init__(self):
        self._flatchoices = {}
        self._prettified_instances = {}

    def handle_bool(self, values, field):
        value = values.get(field.attname)
        if value in {True, "t"}:
            values[field.attname] = True
            return _("yes")
        if value in {False, "f"}:
            values[field.attname] = False
            return _("no")
        if value is None:
            values[field.attname] = None
            return _("<no value>")
        return value

    def handle_choice(self, values, field):
        if field not in self._flatchoices:
            self._flatchoices[field] = {
                str(key): (key, value) for key, value in field.flatchoices
            }
        value = values.get(field.attname)
        if value in self._flatchoices[field]:
            key, value = self._flatchoices[field][value]
            values[field.attname] = key

        return default_if_none(value, _("<no value>"))

    def handle_datetime(self, values, field):
        value = values.get(field.attname)
        if value is None:
            return _("<no value>")
        dt = dateparse.parse_datetime(value)
        if dt:
            values[field.attname] = dt
            return local_date_format(dt)
        return value

    def handle_date(self, values, field):
        value = values.get(field.attname)
        if value is None:
            return _("<no value>")
        dt = dateparse.parse_date(value)
        if dt:
            values[field.attname] = dt
            return local_date_format(dt)
        return value

    def handle_decimal(self, values, field):
        value = values.get(field.attname)
        if value:
            value = Decimal(value)
            values[field.attname] = value
        return default_if_none(value, _("<no value>"))

    def handle_related_model(self, values, field):
        value = values.get(field.attname)
        if value is None:
            return _("<no value>")

        model = field.related_model
        key = (model, value)
        if key not in self._prettified_instances:
            self.preload(model, [value])
        instance, pretty = self._prettified_instances[key]
        if instance is not None:
            values[field.attname] = instance
        return pretty

    def preload(self, model, values):
        """Fetch the related instances of ``values`` (their primary keys as
        stored in the audit log) in one query"""
        values = {
            value
            for value in values
            if value is not None and (model, value) not in self._prettified_instances
        }
        if not values:
            return
        pk = model._meta.pk
        instances = model._default_manager.select_related(
            *(f.name for f in model._meta.concrete_fields if f.many_to_one)
        ).in_bulk([pk.to_python(value) for value in values])
        for value in values:
            instance = instances.get(pk.to_python(value))
            pretty = (
                str(instance)
                if instance is not None
                else _("Deleted %s instance") % model._meta.verbose_name
            )
            if model in HISTORY:
                pretty = format_html(
                    '<a href="{}" data-modal>{}</a>',
                    reverse("history", args=(model._meta.db_table, "id", value)),
                    pretty,
                )
            self._prettified_instances[model, value] = (instance, pretty)

    def handle_features(self, values, field):
        value = values.get(field.attname)
        if not value:
            return _("<no value>")
        features = [
            str(LABELS[feature]["label"]) if feature in LABELS else feature
            for feature in parse_array(value)
        ]
        return ", ".join(sorted(features, key=str.casefold)) or _("<no value>")

    def format(self, values, field):
        value = values.get(field.attname)

        if field.model is User and field.name == "_features":
            return self.handle_features(values, field)

        if field.choices:
            return self.handle_choice(values, field)

        if field.related_model:
            return self.handle_related_model(values, field)

        if isinstance(field, models.BooleanField | models.NullBooleanField):
            return self.handle_bool(values, field)

        if isinstance(field, models.DateTimeField):
            return self.handle_datetime(values, field)

        if isinstance(field, models.DateField):
            return self.handle_date(values, field)

        if isinstance(field, models.DecimalField):
            return self.handle_decimal(values, field)

        return default_if_none(value, _("<no value>"))


def changes(model, fields, actions):
    changes = []

    if not actions:
        return changes

    users = {u.pk: u.get_full_name() for u in User.objects.all()}
    users[0] = _("<anonymous>")
    fields = [
        f
        for f in model._meta.get_fields()
        if hasattr(f, "attname") and not f.primary_key and f.name in fields
    ]

    prettifier = Prettifier()
    actions = list(actions)
    # The audit log is keyed by column, the prettifier by attribute name
    if renamed := {f.column: f.attname for f in fields if f.column != f.attname}:
        for action in actions:
            for attr in ("row_data", "changed_fields"):
                if data := getattr(action, attr):
                    setattr(
                        action,
                        attr,
                        {renamed.get(key, key): value for key, value in data.items()},
                    )
    # Related instances in one query per field, not one per value
    for f in fields:
        if f.related_model:
            prettifier.preload(
                f.related_model,
                [
                    values.get(f.attname)
                    for action in actions
                    for values in (action.row_data or {}, action.changed_fields or {})
                ],
            )

    for action in actions:
        if action.action == "I":
            values = action.row_data
            version_changes = [
                mark_safe(
                    _("Initial value of '%(field)s' was '%(current)s'.")
                    % {
                        "field": conditional_escape(capfirst(f.verbose_name)),
                        "current": conditional_escape(prettifier.format(values, f)),
                    }
                )
                for f in fields
                if f.attname in values
            ]

        elif action.action == "U":
            values = action.changed_fields or {}
            version_changes = [
                mark_safe(
                    _("New value of '%(field)s' was '%(current)s'.")
                    % {
                        "field": conditional_escape(capfirst(f.verbose_name)),
                        "current": conditional_escape(prettifier.format(values, f)),
                    }
                )
                for f in fields
                if f.attname in values
            ]

        else:  # Deletion or truncation
            values = action.row_data
            version_changes = [
                mark_safe(
                    _("Final value of '%(field)s' was '%(current)s'.")
                    % {
                        "field": conditional_escape(capfirst(f.verbose_name)),
                        "current": conditional_escape(prettifier.format(values, f)),
                    }
                )
                for f in fields
                if f.attname in values
            ]

        if version_changes:
            changes.append(
                Change(
                    changes=version_changes,
                    created_at=action.created_at,
                    pretty_user_name=users.get(action.user_id) or action.user_name,
                    values={
                        f.attname: values.get(f.attname)
                        for f in fields
                        if f.attname in values
                    },
                    version=action,
                )
            )

    return changes


def _accounts_user_cfg(user):
    fields = {
        "email",
        "is_active",
        "is_admin",
        "_short_name",
        "_full_name",
        "language",
        "working_time_model",
        "planning_hours_per_day",
        "person",
        "_features",
        "date_of_employment",
        "specialist_field",
        "portrait_url",
        "deactivated_on",
        "anonymize_on",
        "anonymized_on",
    }
    related = [
        (Employment, "user_id"),
        (VacationDaysOverride, "user_id"),
        (Absence, "user_id"),
    ]
    if user.features[FEATURES.PLANNING]:
        related.extend([(PlannedWork, "user_id")])
    return {"fields": fields, "related": related}


def _awt_absence_cfg(user):
    # The description may be health data
    if user.features[FEATURES.PERSONNEL_ADMINISTRATION]:
        return {"fields": EVERYTHING}

    # Working time corrections of others are hidden completely, also
    # versions before or after changing the reason
    # (``Absence.objects.visible_to()``)
    def actions(actions):
        corrections = (
            actions.model.objects
            .for_model(Absence)
            .filter(
                Q(row_data__reason=Absence.CORRECTION)
                | Q(changed_fields__reason=Absence.CORRECTION)
            )
            .exclude(row_data__user_id=str(user.pk))
            .values("row_data__id")
        )
        return actions.exclude(row_data__id__in=corrections)

    return {
        "allow": lambda absence: (
            absence.reason != Absence.CORRECTION or absence.user_id == user.pk
        ),
        "fields": {"user", "starts_on", "ends_on", "days", "reason"},
        "actions": actions,
    }


def _awt_own_cfg(fields):
    """Employments and vacation days overrides of others are only visible
    with personnel administration, like their annual working time"""

    def cfg(user):
        if user.features[FEATURES.PERSONNEL_ADMINISTRATION]:
            return {"fields": fields}
        return {
            "allow": lambda instance: instance.user_id == user.pk,
            "fields": fields,
            "actions": lambda actions: actions.filter(row_data__user_id=str(user.pk)),
        }

    return cfg


def _targets_cfg(fields):
    """The targets of people are only visible with productivity, like in
    squeeze"""

    def cfg(user):
        return {
            "fields": EVERYTHING if user.features[FEATURES.PRODUCTIVITY] else fields
        }

    return cfg


def _contacts_organization_cfg(user):
    related = [(Person, "organization_id")]
    if user.features[FEATURES.HOSTING]:
        related.append((Site, "customer_id"))
    return {"fields": EVERYTHING, "related": related}


def _contacts_person_cfg(user):
    related = [
        (PhoneNumber, "person_id"),
        (EmailAddress, "person_id"),
        (PostalAddress, "person_id"),
    ]
    if user.features[FEATURES.HOSTING]:
        related.append((SiteContact, "person_id"))
    return {"fields": EVERYTHING, "related": related}


def _credit_control_creditentry_cfg(user):
    if not user.features[FEATURES.CONTROLLING]:
        raise Http404
    return {
        "fields": {
            "ledger",
            "reference_number",
            "value_date",
            "total",
            "payment_notice",
            "invoice",
            "notes",
        }
    }


def _deals_contribution_cfg(user):
    if not user.features[FEATURES.DEALS]:
        raise Http404
    # The deal's history lists its values and contributions
    return {"fields": EVERYTHING}


def _deals_deal_cfg(user):
    if not user.features[FEATURES.DEALS]:
        raise Http404
    return {
        "fields": EVERYTHING,
        "related": [
            (Value, "deal_id"),
            (Contribution, "deal_id"),
        ],
    }


def _deals_value_cfg(user):
    if not user.features[FEATURES.DEALS]:
        raise Http404
    return {"fields": EVERYTHING}


def _deals_valuetype_cfg(user):
    if not user.features[FEATURES.DEALS]:
        raise Http404
    return {"fields": EVERYTHING}


def _invoices_invoice_cfg(user):
    if not user.features[FEATURES.CONTROLLING]:
        raise Http404
    return {
        "fields": EVERYTHING,
        "related": [(CreditEntry, "invoice_id")],
    }


def _projects_budgettransfer_cfg(user):
    if not user.features[FEATURES.CONTROLLING]:
        raise Http404
    return {"fields": EVERYTHING}


def _invoices_service_cfg(user):
    if not user.features[FEATURES.CONTROLLING]:
        raise Http404
    return {"fields": EVERYTHING}


def _invoices_recurringinvoice_cfg(user):
    if not user.features[FEATURES.CONTROLLING]:
        raise Http404
    return {
        "fields": EVERYTHING,
        "related": [(Invoice, "recurring_invoice_id")],
    }


def _invoices_projectedinvoice_cfg(user):
    if (
        not user.features[FEATURES.CONTROLLING]
        or not user.features[FEATURES.PROJECTED_GROSS_MARGIN]
    ):
        raise Http404
    return {"fields": EVERYTHING}


def _logbook_loggedcost_cfg(user):
    fields = {
        "service",
        "created_at",
        "created_by",
        "rendered_on",
        "rendered_by",
        "cost",
        "third_party_costs",
        "description",
    }
    if user.features[FEATURES.CONTROLLING]:
        fields |= {"invoice_service", "archived_at"}
    if user.features[FEATURES.EXPENSES]:
        fields |= {"expense_report", "are_expenses"}
    if user.features[FEATURES.FOREIGN_CURRENCIES]:
        fields |= {"expense_currency", "expense_cost"}
    return {"fields": fields}


def _logbook_loggedhours_cfg(user):
    fields = {
        "service",
        "created_at",
        "created_by",
        "rendered_on",
        "rendered_by",
        "hours",
        "hours_for_invoicing",
        "description",
    }
    if user.features[FEATURES.CONTROLLING]:
        fields |= {"invoice_service", "archived_at"}
    return {"fields": fields}


def _offers_offer_cfg(user):
    fields = {
        "created_at",
        "project",
        "offered_on",
        "valid_until",
        "closed_on",
        "work_completed_on",
        "is_budget_retainer",
        "external_reference",
        "title",
        "description",
        "owned_by",
        "status",
        "postal_address",
    }
    if user.features[FEATURES.CONTROLLING]:
        fields |= WITH_TOTAL
    return {
        "fields": fields,
        "related": [
            (ProjectService, "offer_id"),
            (OfferHeading, "offer_id"),
        ],
    }


def _projects_campaign_cfg(user):
    if not user.features[FEATURES.CAMPAIGNS]:
        raise Http404
    return {
        "fields": {"customer", "title", "description", "owned_by"},
        "related": [(Project, "campaign_id")],
    }


def _projects_project_cfg(user):
    fields = {
        "customer",
        "contact",
        "title",
        "description",
        "owned_by",
        "type",
        "created_at",
        "closed_on",
        "close_announced_on",
        "budget_alert_at",
        "budget_alert_sent_at",
    }
    related = []
    if user.features[FEATURES.CONTROLLING]:
        related.extend([
            (Offer, "project_id"),
            (Invoice, "project_id"),
            (ProjectService, "project_id"),
            # Away from the project and to it
            (BudgetTransfer, ("from_project_id", "to_project_id")),
        ])
        fields |= {"flat_rate"}
    if user.features[FEATURES.CAMPAIGNS]:
        fields |= {"campaign"}
    if user.features[FEATURES.INTERNAL_TYPES]:
        fields |= {"internal_type"}
    if user.features[FEATURES.LABOR_COSTS]:
        fields |= {"cost_center"}
    if user.features[FEATURES.PLANNING]:
        fields |= {"suppress_planning_update_mails"}
        related.extend([
            (PlannedWork, "project_id"),
            (Milestone, "project_id"),
            (ExternalWork, "project_id"),
        ])
    if user.features[FEATURES.PROJECTED_GROSS_MARGIN]:
        related.append((ProjectedInvoice, "project_id"))
    if user.features[FEATURES.DEALS]:
        related.append((Deal, "project_id"))
    return {"fields": fields, "related": related}


def _projects_service_cfg(user):
    fields = {
        "created_at",
        "title",
        "description",
        "external_reference",
        "service_hours",
        "project",
        "offer",
        "allow_logging",
        "is_optional",
    }
    if user.features[FEATURES.CONTROLLING]:
        fields |= {
            "service_cost",
            "effort_type",
            "effort_rate",
            "effort_hours",
            "cost",
            "third_party_costs",
        }
    return {
        "fields": fields,
        "related": [
            (LoggedHours, "service_id"),
            (LoggedCost, "service_id"),
        ],
    }


def _expenses_expensereport_cfg(user):
    # The logged costs' history has expense_report only with EXPENSES
    related = []
    if user.features[FEATURES.EXPENSES]:
        related.append((LoggedCost, "expense_report_id"))
    return {"fields": EVERYTHING, "related": related}


def _reporting_costcenter_cfg(user):
    if not user.features[FEATURES.LABOR_COSTS]:
        raise Http404
    return {"fields": {"title"}}


WITH_TOTAL = {
    "subtotal",
    "discount",
    "liable_to_vat",
    "total_excl_tax",
    "tax_rate",
    "total",
    "show_service_details",
}


def _hosting_cfg(related=()):
    def cfg(user):
        if not user.features[FEATURES.HOSTING]:
            raise Http404
        return {"fields": EVERYTHING, "related": list(related)}

    return cfg


def _planning_cfg(user):
    # Like the planning views
    if not user.features[FEATURES.PLANNING]:
        raise Http404
    return {"fields": EVERYTHING}


def _notes_note_cfg(user):
    # Only notes of objects the user may see, also of deleted notes
    visible = visible_content_types(user)
    types = [str(pk) for pk in visible]
    return {
        "allow": lambda note: note.content_type_id in visible,
        "fields": {
            "title",
            "description",
            "created_by",
            "created_at",
            "content_type",
            "object_id",
        },
        "actions": lambda actions: actions.filter(row_data__content_type_id__in=types),
        # The notes of an object are found by object_id and content_type_id
        "generic": {"content_type_id"},
    }


def generic_related(model, user):
    """Related objects through generic relations (notes) as
    ``(model, attribute, filters)``"""
    from django.contrib.contenttypes.models import ContentType

    if model not in {target for target, _feature in NOTE_TARGETS.values()}:
        return []
    content_type = ContentType.objects.get_for_model(model)
    if content_type.pk not in visible_content_types(user):
        return []
    return [(Note, "object_id", {"content_type_id": content_type.pk})]


HISTORY = {
    User: _accounts_user_cfg,
    Team: {"fields": EVERYTHING},
    SpecialistField: _targets_cfg({"name", "value_type"}),
    Absence: _awt_absence_cfg,
    Year: {"fields": EVERYTHING},
    CreditEntry: _credit_control_creditentry_cfg,
    Contribution: _deals_contribution_cfg,
    Deal: _deals_deal_cfg,
    Value: _deals_value_cfg,
    ValueType: _deals_valuetype_cfg,
    ExpenseReport: _expenses_expensereport_cfg,
    Employment: _awt_own_cfg({
        "user",
        "date_from",
        "date_until",
        "percentage",
        "vacation_weeks",
        "notes",
    }),
    VacationDaysOverride: _awt_own_cfg(EVERYTHING),
    EmailAddress: {"fields": EVERYTHING},
    PhoneNumber: {"fields": EVERYTHING},
    PostalAddress: {"fields": EVERYTHING},
    Organization: _contacts_organization_cfg,
    Person: _contacts_person_cfg,
    Invoice: _invoices_invoice_cfg,
    InvoiceService: _invoices_service_cfg,
    RecurringInvoice: _invoices_recurringinvoice_cfg,
    ProjectedInvoice: _invoices_projectedinvoice_cfg,
    Break: {"fields": EVERYTHING},
    LoggedCost: _logbook_loggedcost_cfg,
    LoggedHours: _logbook_loggedhours_cfg,
    Offer: _offers_offer_cfg,
    OfferHeading: {"fields": EVERYTHING},
    PlannedWork: _planning_cfg,
    ExternalWork: _planning_cfg,
    Holiday: {"fields": EVERYTHING},
    Milestone: _planning_cfg,
    Campaign: _projects_campaign_cfg,
    Project: _projects_project_cfg,
    BudgetTransfer: _projects_budgettransfer_cfg,
    ProjectService: _projects_service_cfg,
    InternalType: {"fields": EVERYTHING},
    InternalTypeUser: _targets_cfg({"internal_type", "user"}),
    CostCenter: _reporting_costcenter_cfg,
    Note: _notes_note_cfg,
    Server: _hosting_cfg([(Site, "server_id")]),
    Site: _hosting_cfg([(SiteContact, "site_id")]),
    SiteContact: _hosting_cfg(),
}
