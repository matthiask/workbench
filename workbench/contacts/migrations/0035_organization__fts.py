from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("contacts", "0034_ordering_pk"),
    ]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="_fts",
            field=models.TextField(blank=True, editable=False),
        ),
        # The search text isn't audited, like the one of people
        migrations.RunSQL(
            "SELECT audit_audit_table("
            "'contacts_organization', ARRAY['fts_document', '_fts']);",
            "SELECT audit_audit_table('contacts_organization', ARRAY['fts_document']);",
        ),
    ]
