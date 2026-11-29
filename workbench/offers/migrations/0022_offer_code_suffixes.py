from django.db import migrations


class Migration(migrations.Migration):
    """Duplicate codes from before Workbench get letters in the order the
    offers were created: 2013-0669-o01a, 2013-0669-o01b"""

    dependencies = [
        ("offers", "0021_offer__code_suffix"),
        # The project codes in the search index have their letters already
        ("projects", "0039_project_code_suffixes"),
    ]

    operations = [
        migrations.RunSQL(
            r"""
WITH groups AS (
    SELECT
        id,
        chr(96 + (row_number() OVER w)::int) AS suffix,
        count(*) OVER w AS duplicates
    FROM offers_offer
    WINDOW w AS (
        PARTITION BY project_id, _code
        ORDER BY id
        ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
    )
)
UPDATE offers_offer o
SET _code_suffix = groups.suffix
FROM groups
WHERE groups.id = o.id AND groups.duplicates > 1;

UPDATE offers_offer o
SET _fts = regexp_replace(
    o._fts, '\m' || c.old || '(?![0-9a-z])', c.old || o._code_suffix, 'g'
)
FROM (
    SELECT
        x.id,
        to_char(p.created_at AT TIME ZONE 'UTC', 'YYYY') || '-'
        || lpad(p._code::text, greatest(length(p._code::text), 4), '0')
        || p._code_suffix || '-o'
        || lpad(x._code::text, greatest(length(x._code::text), 2), '0') AS old
    FROM offers_offer x
    JOIN projects_project p ON p.id = x.project_id
    WHERE x._code_suffix <> ''
) c
WHERE c.id = o.id;
""",
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]
