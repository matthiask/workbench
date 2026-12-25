from django.db import migrations


# The search text started without the code (thus with a space) when an object
# has been created and never saved again. The search vector follows through
# its trigger.
SQL = """
UPDATE projects_campaign
SET _fts = lpad(id::text, greatest(5, length(id::text)), '0') || _fts
WHERE _fts LIKE ' %'
"""


class Migration(migrations.Migration):
    dependencies = [("projects", "0044_audit_service_without_search")]

    operations = [migrations.RunSQL(SQL, "")]
