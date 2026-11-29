"""
PostgreSQL full text search support

An example migration for adding full text search support to a model would
look like this::

    # -*- coding: utf-8 -*-
    from __future__ import unicode_literals
    from django.db import models, migrations
    from workbench.tools import search

    class Migration(migrations.Migration):
        dependencies = [
            # ...
        ]

        operations = [
            migrations.RunSQL(
                search.create_structure("database_table")
            ),
            migrations.RunSQL(
                search.fts("database_table", ["field1", "field"])
            ),
        ]
"""

import re
import string
import unicodedata


def drop_old_fts(table):
    return f"""\
DROP TRIGGER IF EXISTS {table}_fts_update_trigger ON {table};
DROP TRIGGER IF EXISTS {table}_fts_insert_trigger ON {table};
DROP FUNCTION IF EXISTS {table}_fts_document (integer);
DROP FUNCTION IF EXISTS {table}_fts_document_trigger ();
"""


def create_structure(table):
    return f"""\
ALTER TABLE {table} DROP COLUMN IF EXISTS fts_document;
DROP INDEX IF EXISTS {table}_fts_index;

ALTER TABLE {table} ADD COLUMN fts_document tsvector;
CREATE INDEX {table}_fts_index ON {table} USING gin(fts_document);
"""


# The normalization of stored texts and of queries, used by the triggers of
# all searchable tables and by ``search()``:
#
# - ``workbench_search_words()`` normalizes texts and query terms alike:
#   composed (NFC), unaccented (ü becomes u, ß ss) and everything except
#   letters and digits (of any script, e.g. Cyrillic) replaced by spaces.
# - ``workbench_search_text()`` adds the words with umlauts transliterated
#   (Müller also as Mueller), so that both spellings find them.
# - Documents contain the words stemmed (``german``) and as they are
#   (``simple``), queries search both: stemming finds Rechnungen by
#   Rechnung, the words as they are find stop words (die, und) and prefixes
#   which are stop words (an of Andreas), which stemming drops.
#
# Changing them needs a migration which runs ``FUNCTIONS`` again and updates
# the rows of all searchable tables (``UPDATE ... SET id=id``).
FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION workbench_search_words(value text) RETURNS text AS $$
  SELECT trim(regexp_replace(
    unaccent(normalize(value, NFC)), '[^[:alnum:]]+', ' ', 'g'
  ))
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION workbench_search_text(value text) RETURNS text AS $$
  SELECT concat_ws(
    ' ',
    normalize(value, NFC),
    (
      SELECT string_agg(
        replace(replace(replace(replace(replace(replace(
          word[1], 'ä', 'ae'), 'ö', 'oe'), 'ü', 'ue'),
          'Ä', 'Ae'), 'Ö', 'Oe'), 'Ü', 'Ue'),
        ' '
      )
      FROM regexp_matches(normalize(value, NFC), '(\S*[äöüÄÖÜ]\S*)', 'g') word
    )
  )
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION workbench_search_document(value text)
RETURNS tsvector AS $$
  SELECT to_tsvector('pg_catalog.german', words)
    || to_tsvector('pg_catalog.simple', words)
  FROM (SELECT workbench_search_words(workbench_search_text(value)) AS words) w
$$ LANGUAGE sql STABLE;

-- The terms of process_query(): the words of a term (after normalizing)
-- follow each other, terms which normalize to nothing are left out
CREATE OR REPLACE FUNCTION workbench_search_query(
  terms text[], prefix boolean, digits text
) RETURNS tsquery AS $$
DECLARE
  parts text[] := ARRAY[]::text[];
  words text;
  query text;
BEGIN
  FOR i IN 1 .. coalesce(array_length(terms, 1), 0) LOOP
    words := workbench_search_words(terms[i]);
    IF words <> '' THEN
      parts := parts || (
        regexp_replace(words, ' ', ' <-> ', 'g')
        || CASE WHEN prefix AND i = array_length(terms, 1) THEN ':*' ELSE '' END
      );
    END IF;
  END LOOP;
  query := array_to_string(parts, ' & ');
  IF digits IS NOT NULL THEN
    query := CASE
      WHEN query = '' THEN digits || ':*'
      ELSE '(' || query || ') | ' || digits || ':*'
    END;
  END IF;
  IF query = '' THEN
    RETURN NULL;
  END IF;
  RETURN to_tsquery('pg_catalog.german', query)
    || to_tsquery('pg_catalog.simple', query);
END
$$ LANGUAGE plpgsql STABLE;
"""


def fts(table, fields):
    return (
        FUNCTIONS
        + """
CREATE OR REPLACE FUNCTION {table}_fts() RETURNS trigger AS $$
begin
  new.fts_document:=workbench_search_document(concat_ws(' ', {fields}));
  return new;
end
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS {table}_fts_trigger ON {table};
CREATE TRIGGER {table}_fts_trigger BEFORE INSERT OR UPDATE
  ON {table} FOR EACH ROW EXECUTE PROCEDURE {table}_fts();
""".format(table=table, fields=", ".join(f"new.{field}" for field in fields))
    )


# Phone numbers as people type them: +41 79 555 12 34, 079/555 12 34
PHONE_NUMBER = re.compile(r"^\s*(?:\+|00)?[\d\s()/.-]+$")
# Codes of projects (2026-0001, 2026-0001a), invoices (2026-0001-0001) and
# offers (2026-0001-o01, 2026-0001a-o01b), complete or partly typed
CODE = re.compile(r"\d{4}(?:-[0-9a-z]+)+", re.IGNORECASE)
COMPLETE_CODE = re.compile(
    r"\d{4}-\d{4,}[a-z]*(?:-\d{4,}|-o\d{2,}[a-z]*)?", re.IGNORECASE
)


def process_query(s):
    """
    Splits the user's search string into terms (words, or the parts of a
    code separated by spaces), whether the last term is a prefix and the
    digits of phone numbers; ``workbench_search_query()`` normalizes the
    terms like the stored text and builds the tsquery.
    """
    # Thanks https://www.fusionbox.com/blog/detail/partial-word-search-with-postgres-full-text-search-in-django/632/
    # Composed like the stored text, e.g. umlauts typed on macOS
    s = unicodedata.normalize("NFC", s)
    terms = []  # (term, may be a prefix)
    for word in s.split():
        if CODE.fullmatch(code := word.strip(string.punctuation)):
            # The parts of a code follow each other: 2026-0001 doesn't match
            # 2026-0002-0001. Complete codes aren't prefixes of codes with a
            # suffix (2026-0001 of 2026-0001a); the codes of their invoices
            # and offers (2026-0001-0001) contain them anyway.
            terms.append((
                " ".join(code.split("-")),
                not COMPLETE_CODE.fullmatch(code),
            ))
        else:
            terms.extend(
                (term, True) for term in re.sub(r"[^+@\w]+", " ", word).split()
            )
    # Support prefix search on the last word. A tsquery of 'toda:*' will
    # match against any words that start with 'toda', which is good for
    # search-as-you-type.
    prefix = bool(terms) and terms[-1][1]
    digits = None
    if (
        PHONE_NUMBER.match(s)
        and not CODE.fullmatch(s.strip())
        and len(number := re.sub(r"\D", "", s)) >= 6
    ):
        # Phone numbers are indexed as digits, internationally (without +
        # or 00) and nationally (with and without trunk prefix), see
        # ``phone_number_search_text()``. Also searches the words, the
        # digits may be something else.
        digits = number[2:] if s.strip().startswith("00") else number
    return [term for term, _prefix in terms], prefix, digits


def search(queryset, terms):
    # The query is a subquery, built once and not for each row
    return (
        queryset.extra(
            where=[
                (
                    f"{queryset.model._meta.db_table}.fts_document"
                    " @@ (SELECT workbench_search_query(%s::text[], %s, %s))"
                )
            ],
            params=list(process_query(terms)),
        )
        if terms
        else queryset
    )


def refresh_fts(queryset):
    """Recompute ``_fts`` (and through the trigger the search vector) of
    objects whose search text depends on related objects, without saving
    them"""
    for instance in queryset:
        queryset.model._base_manager.filter(pk=instance.pk).update(
            _fts=instance.fts_text()
        )
