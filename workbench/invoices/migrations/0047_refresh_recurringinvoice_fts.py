from django.db import migrations


# Like ``RecurringInvoice.fts_text()``; the search vector follows through its
# trigger
SQL = """
UPDATE invoices_recurringinvoice ri
SET _fts = concat_ws(' ', c.name, nullif(p.given_name, ''), nullif(p.family_name, ''))
FROM invoices_recurringinvoice r
JOIN contacts_organization c ON c.id = r.customer_id
LEFT JOIN contacts_person p ON p.id = r.contact_id
WHERE r.id = ri.id
"""


class Migration(migrations.Migration):
    dependencies = [("invoices", "0046_recurringinvoice_fts")]

    operations = [migrations.RunSQL(SQL, migrations.RunSQL.noop)]
