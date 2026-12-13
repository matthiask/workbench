from django.db import migrations, models

from workbench.tools import search


class Migration(migrations.Migration):
    dependencies = [
        ("hosting", "0002_server_unique_title"),
        # Defines the search functions
        ("projects", "0042_search_stop_words"),
    ]

    operations = [
        migrations.AddField(
            model_name="site",
            name="_fts",
            field=models.TextField(blank=True, editable=False),
        ),
        migrations.RunSQL(search.create_structure("hosting_site")),
        migrations.RunSQL(
            search.fts("hosting_site", ["title", "domains", "notes", "_fts"])
        ),
        # The search texts aren't audited
        migrations.RunSQL(
            "SELECT audit_audit_table('hosting_site', ARRAY['_fts', 'fts_document']);",
            "SELECT audit_audit_table('hosting_site');",
        ),
    ]
