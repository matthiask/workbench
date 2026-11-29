from django.db import migrations


def forwards(apps, schema_editor):
    """Offers copy the search text of their project, which didn't refresh
    them when the project's customer or contact changed; like
    ``Offer.fts_text()``. Only ``_fts`` changes, which the audit log ignores;
    the search vector follows through its trigger."""
    Offer = apps.get_model("offers", "Offer")
    changed = []
    for offer in (
        Offer.objects.select_related("project").order_by("pk").iterator(chunk_size=500)
    ):
        project = offer.project
        code = "%s-%04d%s-o%02d%s" % (
            project.created_at.year,
            project._code,
            project._code_suffix,
            offer._code,
            offer._code_suffix,
        )
        fts = f"{code} {project._fts}"
        if fts != offer._fts:
            offer._fts = fts
            changed.append(offer)
    Offer.objects.bulk_update(changed, ["_fts"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("offers", "0023_offer_unique_code"),
        ("projects", "0040_project_unique_code"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
