from django.db import migrations


# The search text started without the code (thus with a space) when an object
# has been created and never saved again. The search vector follows through
# its trigger.
SQL = """
UPDATE deals_deal
SET _fts = lpad(id::text, greatest(5, length(id::text)), '0') || _fts
WHERE _fts LIKE ' %'
"""


class Migration(migrations.Migration):
    dependencies = [("deals", "0019_audit_without_old_links")]

    operations = [migrations.RunSQL(SQL, "")]
