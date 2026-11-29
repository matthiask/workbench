from django.db import migrations


def _project_code(project):
    """Like ``Project.code`` (migrations have no properties)"""
    return "%s-%04d%s" % (project.created_at.year, project._code, project._code_suffix)


def forwards(apps, schema_editor):
    """Changing the customer of a project changed the customer of its
    invoices with ``update()`` and renaming projects didn't touch their
    invoices, which kept the old customer and title in their search text;
    like ``Invoice.fts_text()``. Only ``_fts`` changes, which the audit log
    ignores; the search vector follows through its trigger."""
    Invoice = apps.get_model("invoices", "Invoice")
    changed = []
    for invoice in (
        Invoice.objects
        .select_related("customer", "contact", "project")
        .order_by("pk")
        .iterator(chunk_size=500)
    ):
        project = invoice.project
        fts = " ".join([
            "%s-%04d" % (_project_code(project), invoice._code)
            if project
            else "%05d" % invoice._code,
            invoice.customer.name,
            " ".join(
                filter(None, (invoice.contact.given_name, invoice.contact.family_name))
            )
            if invoice.contact
            else "",
            project.title if project else "",
        ])
        if fts != invoice._fts:
            invoice._fts = fts
            changed.append(invoice)
    Invoice.objects.bulk_update(changed, ["_fts"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("invoices", "0043_invoice_unique_codes"),
        ("projects", "0040_project_unique_code"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
