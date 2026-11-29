from django.db import migrations

from workbench.tools import search


# The searchable tables and the fields of their search documents. Earlier
# migrations defined the triggers in an order depending on the apps
# migrated, e.g. projects.0030_search_fix dropped ``_fts`` of credit
# entries again where it ran after credit_control.0007.
TABLES = {
    "contacts_organization": ["name"],
    "contacts_person": ["given_name", "family_name", "address", "notes", "_fts"],
    "credit_control_creditentry": [
        "reference_number",
        "total",
        "payment_notice",
        "notes",
        "_fts",
    ],
    "deals_deal": ["title", "description", "closing_notice", "_fts"],
    "invoices_invoice": ["title", "description", "postal_address", "_fts"],
    "invoices_recurringinvoice": ["title", "description", "postal_address"],
    "logbook_loggedcost": ["description"],
    "logbook_loggedhours": ["description"],
    "notes_note": ["title", "description"],
    "offers_offer": ["title", "description", "postal_address", "_fts"],
    "projects_campaign": ["title", "description", "_fts"],
    "projects_project": ["title", "description", "_fts"],
    "projects_service": ["title", "description", "external_reference"],
}


class Migration(migrations.Migration):
    """Words with umlauts are also searchable transliterated (Müller as
    Mueller). Only ``fts_document`` changes, which the audit log ignores."""

    dependencies = [
        ("projects", "0040_project_unique_code"),
        ("contacts", "0034_ordering_pk"),
        ("credit_control", "0009_ledger_is_active"),
        ("deals", "0011_audit_related"),
        ("invoices", "0045_ordering_pk"),
        ("logbook", "0024_rename_hours_for_invoicing"),
        ("notes", "0003_audit"),
        ("offers", "0024_refresh_fts"),
    ]

    operations = [
        migrations.RunSQL(
            "".join(
                search.fts(table, fields) + f"UPDATE {table} SET id=id;"
                for table, fields in TABLES.items()
            ),
            migrations.RunSQL.noop,
        )
    ]
