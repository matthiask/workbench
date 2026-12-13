from django.db import migrations


class Migration(migrations.Migration):
    """Databases migrated from scratch audited the search document of
    services: audit/0003 ran after projects/0018 and set the trigger again
    without it. Setting it again changes nothing on the others."""

    dependencies = [
        ("audit", "0008_offers_credit_entries_fts"),
        ("projects", "0043_close_old_projects"),
    ]

    operations = [
        migrations.RunSQL(
            "SELECT audit_audit_table('projects_service', ARRAY['fts_document', 'position']);",
            migrations.RunSQL.noop,
        ),
    ]
