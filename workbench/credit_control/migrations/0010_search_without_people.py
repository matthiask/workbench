from django.db import migrations


# The search text of assigned payments ended with "<code> <title> - <initials
# of the invoice's owner> <total>", initials stayed when people were anonymized.
# The search vector follows through its trigger.
SQL = r"""
UPDATE credit_control_creditentry
SET _fts = regexp_replace(_fts, ' - [^ ]+ (-?[0-9.]+)$', ' \1')
WHERE invoice_id IS NOT NULL AND _fts ~ ' - [^ ]+ -?[0-9.]+$'
"""


class Migration(migrations.Migration):
    dependencies = [("credit_control", "0009_ledger_is_active")]

    operations = [migrations.RunSQL(SQL, "")]
