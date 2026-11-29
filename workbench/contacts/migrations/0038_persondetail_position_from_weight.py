from django.db import migrations


# Existing details keep their order: by the weight their type gave them
# (mobile, work, home, organization), then by ID. A data migration of its
# own, audited tables can't be altered in the same transaction.
SQL = """
UPDATE {table} SET position = ordered.position
FROM (
    SELECT id, ROW_NUMBER() OVER (
        PARTITION BY person_id ORDER BY weight DESC, id
    ) AS position
    FROM {table}
) AS ordered
WHERE {table}.id = ordered.id AND {table}.position <> ordered.position
"""


class Migration(migrations.Migration):
    dependencies = [
        ("contacts", "0037_persondetail_position"),
    ]

    operations = [
        migrations.RunSQL(SQL.format(table=table), migrations.RunSQL.noop)
        for table in [
            "contacts_emailaddress",
            "contacts_phonenumber",
            "contacts_postaladdress",
        ]
    ]
