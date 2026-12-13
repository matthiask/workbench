from django.db import migrations


def forwards(apps, schema_editor):
    """The notes of organizations are searchable, like
    ``Organization.fts_text()``. Only ``_fts`` changes, which the audit log
    ignores; the search vector follows through its trigger."""
    Organization = apps.get_model("contacts", "Organization")
    changed = []
    for organization in (
        Organization.objects.exclude(notes="").order_by("pk").iterator(chunk_size=500)
    ):
        organization._fts = " ".join(
            filter(None, [organization._fts, organization.notes])
        )
        changed.append(organization)
    Organization.objects.bulk_update(changed, ["_fts"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("contacts", "0039_remove_persondetail_weight"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
