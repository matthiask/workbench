import os

from django.conf import settings
from django.db import migrations


# Updates leave out the excluded columns in row_data too, like inserts and
# deletes; remove the users' password hashes, timer tokens and last logins
# stored before (also by the initial import of the table)
with open(
    os.path.join(settings.BASE_DIR, "workbench", "tools", "audit.sql"), encoding="utf-8"
) as f:
    AUDIT_SQL = f.read()


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0008_offers_credit_entries_fts"),
    ]

    operations = [
        migrations.RunSQL(AUDIT_SQL, reverse_sql=migrations.RunSQL.noop),
        migrations.RunSQL(
            """
UPDATE audit_logged_actions
SET row_data=delete(row_data, ARRAY['password', 'token', 'last_login'])
WHERE table_name='accounts_user'
    AND row_data ?| ARRAY['password', 'token', 'last_login'];
""",
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
