from django.db import migrations


# The code as Project.code formats it, without the suffix
PROJECT_CODE = (
    "to_char(p.created_at AT TIME ZONE 'UTC', 'YYYY') || '-'"
    " || lpad(p._code::text, greatest(length(p._code::text), 4), '0')"
)


def replace_code(table, alias, join):
    """Replaces the old project code in the search index of the table's rows
    of the projects which got a suffix"""
    return rf"""
UPDATE {table} {alias}
SET _fts = regexp_replace(
    {alias}._fts, '\m' || c.old || '(?![0-9a-z])', c.old || c.suffix, 'g'
)
FROM (
    SELECT p.id, {PROJECT_CODE} AS old, p._code_suffix AS suffix
    FROM projects_project p
    WHERE p._code_suffix <> ''
) c
WHERE {join};
"""


class Migration(migrations.Migration):
    """Duplicate codes from before Workbench (e.g. projects imported in
    2008) get letters in the order they were created: 2008-0001a,
    2008-0001b"""

    dependencies = [
        ("projects", "0038_project__code_suffix"),
        ("offers", "0020_backfill_item_order"),
        ("invoices", "0043_invoice_unique_codes"),
        ("credit_control", "0009_ledger_is_active"),
    ]

    operations = [
        migrations.RunSQL(
            """
WITH groups AS (
    SELECT
        id,
        chr(96 + (row_number() OVER w)::int) AS suffix,
        count(*) OVER w AS duplicates
    FROM projects_project
    WINDOW w AS (
        PARTITION BY extract(year FROM created_at AT TIME ZONE 'UTC'), _code
        ORDER BY id
        ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
    )
)
UPDATE projects_project p
SET _code_suffix = groups.suffix
FROM groups
WHERE groups.id = p.id AND groups.duplicates > 1;
"""
            + replace_code("projects_project", "x", "x.id = c.id")
            + replace_code("offers_offer", "x", "x.project_id = c.id")
            + replace_code("invoices_invoice", "x", "x.project_id = c.id")
            + r"""
UPDATE credit_control_creditentry x
SET _fts = regexp_replace(
    x._fts, '\m' || c.old || '(?![0-9a-z])', c.old || c.suffix, 'g'
)
FROM invoices_invoice i, (
    SELECT p.id, """
            + PROJECT_CODE
            + r""" AS old, p._code_suffix AS suffix
    FROM projects_project p
    WHERE p._code_suffix <> ''
) c
WHERE x.invoice_id = i.id AND i.project_id = c.id;
""",
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
