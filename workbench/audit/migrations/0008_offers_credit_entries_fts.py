from django.db import migrations


TABLES = "('offers_offer', 'credit_control_creditentry')"


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0007_statement_timestamp"),
        ("offers", "0020_backfill_item_order"),
        ("credit_control", "0009_ledger_is_active"),
    ]

    operations = [
        # The search index of offers and credit entries isn't audited, like
        # the one of the other tables; updates which only changed it are
        # removed (e.g. renaming a customer isn't a work session on offers)
        migrations.RunSQL(
            "SELECT audit_audit_table('offers_offer', ARRAY['fts_document', '_fts']);"
            "SELECT audit_audit_table("
            "'credit_control_creditentry', ARRAY['fts_document', '_fts']);"
            f"""
UPDATE audit_logged_actions
SET
    row_data=delete(row_data, '_fts'),
    changed_fields=delete(changed_fields, '_fts')
WHERE table_name IN {TABLES}
    AND (row_data ? '_fts' OR changed_fields ? '_fts');
DELETE FROM audit_logged_actions
WHERE table_name IN {TABLES}
    AND action='U'
    AND changed_fields=''::hstore;
""",
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
