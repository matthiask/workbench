from django.db import migrations

from workbench.tools import search


TABLES = [
    "contacts_organization",
    "contacts_person",
    "credit_control_creditentry",
    "deals_deal",
    "invoices_invoice",
    "invoices_recurringinvoice",
    "logbook_loggedcost",
    "logbook_loggedhours",
    "notes_note",
    "offers_offer",
    "projects_campaign",
    "projects_project",
    "projects_service",
]


class Migration(migrations.Migration):
    """Search documents also contain the words as they are (stop words
    too) and letters of other scripts. Only ``fts_document`` changes, which
    the audit log ignores."""

    dependencies = [("projects", "0041_search_umlauts")]

    operations = [
        migrations.RunSQL(
            search.FUNCTIONS
            + "".join(f"UPDATE {table} SET id=id;" for table in TABLES),
            migrations.RunSQL.noop,
        )
    ]
