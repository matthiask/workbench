from django.contrib.admin.models import LogEntry

from workbench.audit.models import LoggedAction
from workbench.tools.validation import in_days


# Audited tables pruned after so many years
PRUNED = {
    2: [
        "accounts_specialistfield",
        "accounts_team",
        "logbook_break",
        "logbook_loggedcost",
        "logbook_loggedhours",
    ],
    3: [
        "awt_absence",
        "invoices_projectedinvoice",
        "deals_value",
        "deals_deal",
        "deals_contribution",
        "awt_holiday",
        "planning_milestone",
        "planning_plannedwork",
        "planning_externalwork",
    ],
    # The offer history (workbench/offers/history.py) goes back as far
    5: [
        "contacts_organization",
        "contacts_person",
        "contacts_phonenumber",
        "contacts_emailaddress",
        "contacts_postaladdress",
        "projects_service",
        "projects_project",
        "offers_offer",
        "offers_offerheading",
        "invoices_recurringinvoice",
        "invoices_invoice",
        "invoices_service",
        "credit_control_creditentry",
        "expenses_expensereport",
        "projects_budgettransfer",
        "projects_campaign",
        "notes_note",
        "hosting_server",
        "hosting_site",
        "hosting_sitecontact",
    ],
}

# The admin's log (``LogEntry``)
ADMIN_LOG_YEARS = 5

# Users, employments and the configuration stay
KEPT = [
    "accounts_user",
    "awt_employment",
    "awt_vacationdaysoverride",
    "awt_year",
    "deals_valuetype",
    "projects_internaltype",
    "projects_internaltypeuser",
    "reporting_costcenter",
    "reporting_freezedate",
    "services_servicetype",
]


def prune_audit():
    """Data is pruned after a while to keep the audit log small and for data
    protection. Users, employments and the configuration stay; revisit
    anonymizing users after about ten years."""
    for years, tables in PRUNED.items():
        LoggedAction.objects.filter(
            table_name__in=tables, created_at__lt=in_days(-years * 366)
        ).delete()
    # Tables dropped since (neither pruned nor kept) after the longest period
    LoggedAction.objects.filter(created_at__lt=in_days(-max(PRUNED) * 366)).exclude(
        table_name__in=[table for tables in PRUNED.values() for table in tables] + KEPT
    ).delete()
    # The admin's log names people in its descriptions, also those of rows
    # deleted since: gone before users are anonymized
    LogEntry.objects.filter(action_time__lt=in_days(-ADMIN_LOG_YEARS * 366)).delete()
