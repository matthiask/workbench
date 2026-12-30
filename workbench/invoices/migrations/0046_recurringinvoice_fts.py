from django.db import migrations, models

from workbench.tools import search


class Migration(migrations.Migration):
    """Recurring invoices are found by their customer and contact, like
    invoices; the search index isn't audited"""

    dependencies = [
        ("invoices", "0045_ordering_pk"),
        ("projects", "0042_search_stop_words"),
        ("audit", "0009_excluded_columns"),
    ]

    operations = [
        migrations.AddField(
            model_name="recurringinvoice",
            name="_fts",
            field=models.TextField(blank=True, editable=False, default=""),
            preserve_default=False,
        ),
        migrations.RunSQL(
            search.fts(
                "invoices_recurringinvoice",
                ["title", "description", "postal_address", "_fts"],
            )
            + "SELECT audit_audit_table("
            "'invoices_recurringinvoice', ARRAY['fts_document', '_fts']);",
            migrations.RunSQL.noop,
        ),
    ]
