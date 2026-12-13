from django.db import migrations


def forwards(apps, schema_editor):
    """The customer and the server are searchable, like ``Site.fts_text()``.
    Only ``_fts`` changes, which the audit log ignores; the search vector
    follows through its trigger."""
    Site = apps.get_model("hosting", "Site")
    sites = list(Site.objects.select_related("customer", "server").order_by("pk"))
    for site in sites:
        site._fts = f"{site.customer.name} {site.server.title}"
    Site.objects.bulk_update(sites, ["_fts"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("hosting", "0003_site_fts"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
