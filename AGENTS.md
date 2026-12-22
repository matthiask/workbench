# Running tests

Use `./runtests.sh` to run the full test suite. Accepts an optional module argument:

```
./runtests.sh
./runtests.sh workbench.projects.test_projects
```

The tests need the local PostgreSQL container: `podman start local_postgres_1`.
Offers and invoices are rendered with WeasyPrint, which needs Pango
(`brew install pango`); `manage.py` restarts itself with Homebrew's
library path on macOS (uv drops `DYLD_*` variables).

The timer's JavaScript (`frontend/timer/`: reducers, store, helpers), the helpers of the
weeks field (`frontend/weeks.js`) and of the absence
calendar (`frontend/absences/utils.js`) have their own tests,
`*.test.js` next to the code: `yarn test` (`node --test`, no build).
Components aren't tested there; check them in a browser (see Screenshots).

# Screenshots

The dev server (`:8000`) needs a login. Sessions are signed cookies, so log in
with `Client().force_login(user)` in `./manage.py shell` and pass
`client.cookies["sessionid"].value` to a browser, e.g. Playwright through
`uv run --with playwright python script.py` (the browsers are installed).
Hide the debug toolbar with `localStorage.setItem('djdt.show', 'false')` in an
init script; removing its elements breaks its JavaScript. The timer keeps its
activities in local storage, fresh browser contexts start empty.

# Fixing bugs

1. Write a test which reproduces the bug.
2. Run it and make sure it fails, and fails for the right reason.
3. Simplify the test down to the essential behaviour.
4. Run it again and make sure it still fails.
5. Only then implement the fix and confirm the test passes.

# Verification rounds

From time to time (or when asked what we're missing), look for behaviour
the tests don't cover, above all scenarios combining features over time:
offers, services and their logged hours and costs, invoices (fixed amount,
services, down payments, credits, recurring), projected invoices, archiving,
closing projects and deals, the reports and key figures (`docs/metrics.md`),
absences and the annual working time, planning, contacts (merging,
archiving, groups), the audit log, the API and `wb`.

1. A fresh agent reads this file, `docs/metrics.md`, the specs in
   `specs/`, the code and the tests, read-only and without our hypotheses.
   Tell it what's covered already (the tests, `git log --grep=Test:`, the
   findings of earlier rounds in `specs/verification.md`) and to separate
   verified bugs (shown with a throwaway test it deletes afterwards) from
   untested risks. Split large areas between several agents.
2. Check its findings against the code before relying on them.
3. Ask the user where the behaviour is a decision rather than a bug.
4. Fix bugs as above (failing test first), one commit each, docs included
   (`docs/metrics.md` for computations). Tests go into the app's tests,
   API and CLI round trips into `workbench/test_cli.py`.
5. Keep the open findings in `specs/verification.md` until they're done,
   so that the next session continues there.

# Translations

Update and compile the translation catalog with:

```
fl mm   # makemessages
fl cm   # compilemessages
```

Labels mean the same in all languages and stay consistent across pages.
Renaming a model field's label doesn't need a migration: edit the old
migrations, which is fine as long as the generated SQL doesn't change
(`makemigrations --check`). Users are "Mitarbeiter:innen" in German,
never "Nutzer:innen" or "Benutzer:innen".

Edit `conf/locale/de/LC_MESSAGES/django.po` manually. Remove the `#, fuzzy` flag before any new entry or it won't be used.

# Conventions

## Code

- `grouped_services` (on `Project`) returns a **dict**: `gs["key"]` in
  Python, dot notation works in templates.
- `Z1 = Decimal("0.0")` for hours, `Z2 = Decimal("0.00")` for money
  (`workbench.tools.formats`).
- `Offer.is_accepted` (`status == ACCEPTED`), not `not is_declined`, for
  accepted-offer totals.
- Report helpers, prefer calling them over adding mixins or base classes:
  `Invoice.objects.outstanding(on=date)`; `sum_of()`, `sum_by()`,
  `sum_by_month()` and `effort_cost_by_project()` in
  `workbench/reporting/utils.py` (keyword-only after the queryset, pass
  `default=Z1` for hours); `month_range()` and `last_month_range()` in
  `workbench/tools/validation.py`; `gross_margin_components()`,
  `hours_components()` and `project_gross_margin()` in
  `workbench/reporting/squeeze.py` (don't duplicate squeeze logic).
- Template arithmetic isn't supported in `{% if %}`: precompute in the view.
  Bind querysets which are checked and iterated once with `{% with %}`.
- Pre-commit hooks run through `prek` (not `pre-commit`) and auto-fix
  formatting; re-stage the fixed files and commit again.
- Standalone scripts load `.env` with `speckenv.read_speckenv()`.
- No real client data (names, organizations, street addresses) in code,
  tests, docs or skills, also not in examples taken from a database copy;
  use made-up ones (Beispiel AG, Hans Muster, Musterweg 1).

## Web interface

- Page layout like `projects/project_detail.html`: `.wb-page-header`,
  `.wb-meta`, `.wb-page-actions` (one primary action, `btn-quiet` buttons, a
  "New" dropdown, a kebab menu for rare or destructive actions, no button
  bars at the bottom), `.wb-stats` tiles, `dl.wb-fields`, related lists as
  `list-group-flush` in cards. Cards are 1.5rem apart (`mb-4`, grids
  `row g-4`), which leaves room for the show more pill hanging below. List pages override the `rows` block of
  `generic/object_list.html` with `.wb-row` items. Reports extend
  `reporting/report.html`, tables in `section.card.wb-table-card` without
  zebra stripes, totals rows `.wb-total-row`. Styles in
  `frontend/styles/main.scss`, light and dark mode.
- Dialogs: links with `data-modal` load their view into one `<dialog>`
  with htmx (`frontend/modal.js`, `specs/htmx-dialogs.md`); views check
  `is_modal(request)` (`HX-Modal: true`, also sent by the timer and the
  tests, `MODAL` in `workbench/tools/testing.py`) and answer saved forms
  with `modal_saved()` (200, `HX-Refresh`) or `modal_redirect()` (200,
  `HX-Redirect`), no special status codes (`workbench/tools/modals.py`).
  Opened in their own tab (modifier keys), dialogs are shown in the page
  layout and those answers become redirects (`modal_page_middleware()`):
  tests of dialog flows send `MODAL`.
  Dialogs in the page
  are `<dialog class="modal wb-modal">` opened with `data-modal-show`.
- Collapsed content uses `hidden="until-found"` (not `.collapse` or line
  clamps) so the browser's search finds it; long descriptions use
  `{% clamped %}`. Textareas grow with their content, `.wb-no-autogrow`
  opts out.
- The help (`/help/`, `workbench/help.py`) renders `docs/name.md` (English)
  and `docs/name.de.md` (German) for users. It explains Workbench, not how
  an installation uses it (naming, rates, who plans whom belong into its
  handbook). Update both languages in the same commit as the behaviour
  they describe; no screenshots, they go stale.
- Amounts are excl. tax unless marked: what a customer owes (invoices in
  lists, reminders, recurring invoices) shows the total incl. tax with
  `{% total_incl_tax %}`, which adds a badge. Offers, deals, project
  figures and reports stay excl. tax. Third party costs and expenses get
  no badge: they're what we paid, whether tax was included is unknown.
- Charts are server-side SVG (`bar_chart()` in `workbench/tools/charts.py`,
  `charts/bar_chart.html`), colors `.wb-series-1`…`-8`, `-muted`,
  `-neutral` (good green/blue, bad orange, neutral grey).
- Mails to people using Workbench are `<name>.txt` (subject in the first
  line) plus `<name>.html` extending `mails/base.html`, sent with
  `render_mail()` (`workbench/tools/mails.py`) in the recipient's
  language; inline styles only, partials and `{% mail_amounts %}` in
  `mails/`. Tests check the HTML with `html_mail()`. Mails to customers
  (invoices, reminders) stay plain text (`specs/html-mails.md`).

## API

- django-ninja (`workbench/api.py`, `/api/`), one router per app, routes end
  with a slash. Personal API tokens (bearer, read only or read and write)
  are checked before the session (`user_auth()` in
  `workbench/accounts/api_auth.py`); endpoints require the same features as
  the web views (`user_auth(feature=...)`). The static `ReportingToken` only
  grants key data and cash data. The test client skips CSRF checks, use
  `Client(enforce_csrf_checks=True)` to test them.
- Request bodies derive from `InputSchema` (`workbench/tools/api.py`) and
  reject unknown fields, so data under a wrong key isn't lost silently;
  unknown query parameters are refused too (`unknown_parameter`,
  `reject_unknown_query_parameters()` in `workbench/api.py`), also the
  web interface's (`?copy=`, `?replaces=`).
  `""` empties text; null only empties fields whose empty value is null
  (dates, numbers, related objects) and is refused elsewhere with the code
  `null` (`null_errors()`, also in `validate_form()`), not ignored or
  turned into `""`; yes/no fields reject it too (unanswered questions like
  `delete_planned_work` excepted).
- Web forms validate the API too (`validate_form()`): their warnings are
  errors carrying a code, ignored only when listed in `ignore_warnings`.
  Changes go through the web form with `patch_with_form()`, deletions
  through `allow_delete()` and the view's delete form with
  `delete_with_form()` (`workbench/tools/api.py`). Every web view changing
  data has an API route or an entry in `NOT_IN_API`
  (`workbench/test_api_schema.py`).
- Decimals are strings (`Amount`, `Hours`, `Days`, `Percentage`), except
  key data and cash data (`jsonable()`, used by integrations, also at their
  old URLs). Numeric statuses and probabilities are output and accepted as
  stable keys (`workbench/api_keys.py`), choices get a localized `*_label`,
  never display strings; `/api/choices/` lists them.
- Errors are `{"detail": [{"loc", "msg", "code"}]}`, also for `HttpError`
  and 404, unknown paths and wrong methods too (`api_errors_middleware()`);
  only the upgrade notice for outdated CLIs stays plain.
- Schema class names are unique across routers, query parameters have
  descriptions (both checked by `workbench/test_api_schema.py`).
- Searches use `@paginate` with a `Serialized` queryset ordered
  unambiguously (add `pk`). Date filters use `DateRangeFilter`, user filters
  `UsersFilter`; cutoff dates are called `date`. Short names identify users,
  case-insensitively; unknown ones are rejected (`user_by_short_name()`).
- Organizations and projects are nested with ID, name or code and URL
  (`organization_out()`, `project_summary()`); nested projects include their
  customer's ID and name as part of their label (attributes stay in `show`). Querysets serializing projects
  `select_related("project__customer")` (`test_api_queries.py` checks).
- Messages added during API requests are dropped
  (`api_messages_middleware`).
- Forms and `save()` write all fields: views and routes changing an object
  lock its row and read it again first (`locked()` in
  `workbench/tools/models.py`; `UpdateView` and `patch_with_form()` do it).
- `dry_run` only rolls back the database: forms and models the API saves
  don't mail or change caches while saving, or defer it with
  `transaction.on_commit()` (rolled back callbacks don't run).
- Deletions check `allow_delete()` (`check_allow_delete()`,
  `delete_with_form()`; its messages become errors); forms reading the
  web interface's query parameters get `without_query(request)`.
- On purpose: dates of birth aren't in the API; creating people rejects
  duplicates (mostly fed by LLMs). Hours and costs are logged with the
  logbook forms, all of their warnings can be ignored by code (else
  agents go back to automating the browser, which ignores all at once).

## `wb` command line interface

- Lives in `cli/` (own package, one module per noun, shared helpers in
  `wb/core.py`). A thin client: keep the logic on the server.
- Commands changing or deleting something take `--ignore-warning`,
  `--dry-run` and `--json` (`change_options()`, `change_params()`);
  deletions ask for no confirmation and print what they deleted
  (`echo_deleted()`).
- `wb <noun> <verb>`: `search` (terms and filters, `--include-closed` etc.,
  `include_*` in the API), `show ID` (ID or code, `by_id_or_code()`),
  `create`, `update`. Nouns without a verb show the most common list.
- The Claude Code skills are in the package (`cli/wb/skills/`), `wb skills
  install` links them into Claude Code's skills (to the checkout for
  editable installs, else to uv's environment of the tool).
- New commands get a test in `workbench/test_cli.py` (real commands against
  the API through the test client).
- Bump the version in `cli/pyproject.toml` when changing the CLI (once per
  batch); raise `MINIMUM` in `workbench/cli_version.py` when older versions
  break. The CLI needs the server's Python (`UPGRADE` has `--python`).
- `wb offers guidelines` prints a private per-installation file: the
  guidelines are confidential and don't belong in this repository.
- `wb milestones` is the only command talking to GitHub (through `gh`).

## Domain rules

- `docs/metrics.md` documents every report and key figure. Update it in the
  same commit as the computation, remove fixed "Known inconsistencies".
- Offered amounts and hours only count for open projects; for closed ones
  invoiced amounts and logged hours are ground truth.
- Profitability rather underestimates: when in doubt count hours and leave
  out money. The overall rate counts all budgeted hours, the accepted rate
  only those of accepted offers (offered or logged, whichever is higher);
  hours on unbudgeted services (optional, declined) are added on top.
- Squeeze splits gross margin between people by `HOURS_FOR_INVOICING`
  weighted with the service's rate (`BASE_HOURLY_RATE` for rates of 0).
  Keep figures per person low-key in texts: they're volatile and need
  interpretation. Company-wide totals are fine.
- Third party costs are deducted once: the larger of invoiced and logged
  (`third_party_costs_components()`, `gross_margin_components()`), since logged costs can't be linked to fixed
  amount invoices. Offered gross margin: the larger of offered and logged.
- Projected invoices are gross margin without third party costs; not on
  closed projects nor on or before the freeze date. Invoicing uses up the
  oldest projections first; overdue ones stay in their month.
- Cash data API: `accepted_offers_not_invoiced.total_excl_tax` is revenue,
  `not_in_planned_invoicing_excl_tax` gross margin; never subtract one from
  the other. Project-based figures leave out internal projects.
- Value and invoice logged work with `HOURS_FOR_INVOICING`
  (`workbench/logbook/models.py`); everything about time (utilization,
  planning, budgets in hours) uses `hours`. Hours per customer and
  planning vs logbook can switch to `HOURS_FOR_INVOICING` (`?hours=invoicing`).
- Services invoices: services default to the offer if something has been
  offered (sent and not declined, or budgeted without offer or in a service
  group), otherwise to
  the logbook; invoicing the offer
  links the entries logged so far, later entries are the surplus. Services
  of sent or accepted offers only allow changing the external reference;
  invoiced services (`Service.objects.invoiced()`) aren't deleted or moved
  to another project and keep effort type and rate.
- Known gap, left alone on purpose: services can be created on closed
  projects, and logging stays possible for 14 days after closing. Don't
  "fix" it without asking.
- Planning ignores `Service.is_optional` (planned work has
  `is_provisional`). Closed projects get no new planned work; closing
  projects and declining offers deletes planned work after the current week
  (`delete_after_this_week()`), past work stays.
- The planning import prompt goes to external LLMs: people by short name
  only, absences without reason (`plannable_users()`).
- Descriptions of sickness absences may be health data: only the absent
  person and `PERSONNEL_ADMINISTRATION` see them (`details_visible_to()`,
  `description_for()`, `public_text()` for planning and mails;
  `Absence.__str__` has neither reason nor description). Paid leave needs a
  confirmation by `PERSONNEL_ADMINISTRATION`.
- Contacts: groups with `applies_to_organizations` belong to the
  organization, use `Person.all_groups()` / `Person.objects.in_group()`
  instead of `person.groups`. Unused contacts are archived after five years
  (`archive_unused_contacts()`; `_recent()` lists what counts as use, a test
  lists all relations). Merge duplicates (`workbench/contacts/merge.py`)
  instead of deleting: projects, deals and invoices `SET_NULL` their
  contact. Central email addresses and phone numbers of organizations
  aren't copied to their people. Group titles are unique (case-insensitive).
- Deals belong to at most one project (`Deal.project`), a project may
  have several; deals aren't linked to offers (the old links became data,
  `specs/deals-projects.md`). Closing a deal changes no offer, closing a
  project declines its open deals. The deal owner always contributes
  (`DealForm.clean()`).
- Accepted deals also count a project's accepted offers where they exceed
  its accepted deals (deals come first, offers later in the funnel; open
  deals make them wait), in their own column without value type:
  services only keep their effort type as free text, not their service
  type, so mapping offers to value types would be guesswork. Likewise the
  invoiced work on maintenance projects without accepted offer and without
  deal, credited to the project owner: it replaces the catch-all deals
  created only for the statistics. Deals selling maintenance or mandates
  belong to their projects.
  Both count their gross margin (`Offer.gross_margin`,
  `Invoice.gross_margin`: after discounts, without third party costs), like
  deal values.
- Offer headings share the positions of the services (`Offer.items()`,
  `save_positions()`; `reorder_services()` keeps headings in place).
- Audit log (`LoggedAction`, a database trigger) is keyed by column name:
  renaming a column loses its history unless the migration updates the
  keys. Data migrations of audited tables can't alter the table in the same
  transaction, put schema changes into a separate migration. New audited
  tables need an entry in `PRUNED` or `KEPT` (`workbench/audit/tasks.py`,
  a test checks the triggers) and possibly `HISTORY`
  (`workbench/tools/history.py`).
- Users are anonymized ten years after they were deactivated
  (`User.deactivated_on`, `workbench/accounts/anonymize.py`, announced to
  personnel administration at least 30 days ahead): working time data,
  names and their history go, logged hours, owners and employments (FTE)
  stay with a placeholder. Anonymized users can't be reactivated and are
  left out of selects, `/api/users/` and the annual working time
  (`specs/anonymize-users.md`).
- Creating notes sends no mail; owners get a daily digest
  (`send_notes_digest()`).

# Deployments

Each installation's deployed commit is the branch `origin/latest/<installation>`
(e.g. `latest/workbench-fhag`). Run `git fetch` and compare them with `main`
to see what is live where, e.g. `git rev-list --count
origin/latest/workbench-fhag..origin/main` for the commits not deployed yet.

workbench-fhag is the largest installation. Data migrations updating every
row of large audited tables (logbook, services, projects, invoices, offers,
e.g. `UPDATE … SET id=id` to refresh search documents) take minutes there:
every row runs the search and the audit trigger, and one transaction holds
the row locks, so changing existing rows waits until it commits. Do one pass
instead of several, batch by ID with `atomic = False` when it's large, and
say how long to expect when such migrations are deployed.

# Committing

- Commit feature by feature: one self-contained change per commit, not a single
  batch commit at the end of a session.
- No attribution trailers in commit messages (no `Co-Authored-By:`, no
  "Generated with ..." footers).
- Commit messages are written in English.
- Work on `main` directly, no feature branches. Fast-forward instead of
  creating merge commits whenever possible.
- Push in batches (a few finished commits at a time, not after every
  commit, nor everything at the end) and watch CI in the background
  (`gh run watch` with `run_in_background`); fix failures before pushing more.
