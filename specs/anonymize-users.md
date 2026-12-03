# Anonymizing users who left

Status: proposal, nothing implemented yet. The legal part is our reading of
the law, not legal advice: check it with whoever handles data protection
and payroll before building the "might be required" parts.

Workbench keeps everything about users forever: the user (name, initials,
email), their employments, absences and timer timestamps, and the audit log
of the user table. Logged hours, projects, offers and invoices point to
them with `PROTECT`, so users can't be deleted without losing the project
figures. What's in place already: sickness descriptions are cleared after
three years (`clear_sickness_descriptions()`), the audit log of most tables
is pruned after two to five years (`prune_audit()`), contacts nobody uses
are archived after five years (`archive_unused_contacts()`).

## What Workbench keeps about a user

| Data | Relation | Needed for |
|---|---|---|
| Name, initials, email, password, language, start date, features, specialist field | `accounts_user` | logging in, mails, showing who did what |
| Linked contact (`User.person`) | `PROTECT` | private address and birthday in the address book |
| Employments (percentage, vacation weeks, notes), vacation day overrides | `CASCADE` | annual working time, utilization, planning capacity |
| Absences | `CASCADE` | annual working time, planning |
| Breaks, timer timestamps | `CASCADE` | logging the current day; nothing reads old ones |
| API tokens, admin log entries, pinned projects and services, teams, internal type users | `CASCADE` or m2m | the user's own work while employed |
| Logged hours and costs (`rendered_by`, `created_by`), owner of projects, offers, invoices, recurring invoices, deals, contributions, expense reports, campaigns, notes, planned work | `PROTECT` | project figures, reports, squeeze, history; "Our reference" on offer and invoice PDFs |
| Audit log: `user_name` (`user-17-ab`, with initials) on every change they made, `row_data` of their user and employments | text | history |

The audit log of `accounts_user`, `awt_employment` and
`awt_vacationdaysoverride` is in `KEPT` (`workbench/audit/tasks.py`), so
every name and email a user ever had stays there. The other tables are
pruned after five years at the latest, with the initials in `user_name`.
User names aren't in any search document.

## Requirements

### Required, or very likely required

Swiss data protection law (DSG Art. 6 para. 4) wants personal data deleted
or anonymized as soon as it's no longer needed for its purpose. It sets no
deadline and no method. The deadlines come from the duties to keep records:

- business records, including what invoices are based on: 10 years
  (OR 958f),
- records of working time: at least 5 years (ArGV 1 Art. 73),
- payroll and social insurance: usually 10 years, but they live in the
  payroll software, not in Workbench.

After **10 years** past someone leaving, none of these needs the person
anymore: the figures need hours and amounts, not a name. Keeping data that
identifies them then needs another reason, and Workbench has none. Not
deleting isn't fined directly (the DSG's fines are for duties like
informing people or answering access requests), at most the data
protection commissioner orders it. The GDPR (employees in the EU) is
stricter about it, but needs the same minimum.

So, for users who left 10 or more years ago:

1. **Delete their working time data:** employments, vacation day
   overrides, absences, breaks and timer timestamps. Its purpose ended
   after 5 years at the latest.
2. **Remove what identifies them from the user:** name, initials, email,
   password, start date, the link to their contact. The user stays as a
   placeholder ("Former user 17") so that logged hours and owners still
   add up.
3. **Remove the history containing their identity:** the audit log rows of
   their user, employments and vacation day overrides, and their initials
   in `user_name` of the audit rows that stay.

### Nice to have, not required

- **Choosing between automatic and reviewed.** The law doesn't care. We
  propose automatic, like archiving contacts, and documented in the help.
- **A notice before it happens,** e.g. personnel administration gets a list
  of the users anonymized next month. Useful if someone wants to look
  something up first; not needed for the rule.
- **Deleting their API tokens, admin log entries, pins, team and internal
  type memberships.** They don't identify anyone once the user is a
  placeholder, but nothing needs them either; deleting them is cheaper
  than reasoning about them.
- **Pruning old timer timestamps of everyone,** not only of anonymized
  users: nothing reads timestamps older than a few days, the local copy
  has 200,969, 168,596 of them older than a year. A separate rule (e.g.
  after one year); only nice to have because the logged hours keep the
  working time anyway.

### Out of scope

- **Free text naming people:** descriptions of logged hours, notes, offer
  and invoice texts. Can't be found reliably; it's business records anyway.
- **Stored documents:** sent invoices and offers keep their text where
  they're stored (PDFs sent by mail, accounting). PDFs generated anew show
  the placeholder as "Our reference".
- **The linked contact:** unlinked only. `archive_unused_contacts()` then
  archives it like any other contact (an inactive user doesn't count as
  use). That archived contacts are never deleted is a question for the
  whole address book, not this spec.
- **Planned work and deal contributions:** kept with the placeholder, like
  logged hours.

## When a user is anonymized

A user is due when they're inactive and their **last activity** is 10 or
more years ago (3653 days):

- the end of their last employment (ignoring open ones, `date.max`),
- their last logged hours or costs (`rendered_on`),
- their last login.

Users without any of these are due right away. Active users are never
anonymized, whatever the dates.

The local copy (data until 2026-11-27, evaluated 2026-12-03) has 153
inactive users. **96 would be anonymized** on the first run: 60 with an
ended employment, 24 because of logged hours or logins only and
12 without any activity. That deletes 136 employments and 984 absences
(no breaks or timestamps: they're newer) and keeps 170,569 logged hours,
which point to the placeholders afterwards. All 96 have a linked contact.

## Implementation

**Model:** `User.anonymized_on` (date, null). It marks the placeholder
and keeps the task from running twice; a small migration on a small
table.

**Task:** `anonymize_users()` in `workbench/accounts/tasks.py`, run by
the fairy tasks (`fairy_tasks.py`), daily. For each due user, in one
transaction:

1. Delete employments, vacation day overrides, absences, breaks, timer
   timestamps, API tokens and admin log entries; clear pinned projects
   and services, teams and internal type users.
2. Update the user: `_full_name` and `_short_name` empty (the unique
   constraint excludes empty short names), email
   `user-<pk>@anonymized.invalid` (unique, can't receive mail), unusable
   password, a new `token`, `date_of_employment`, `person`,
   `specialist_field` and `_features` cleared, `anonymized_on` today.
3. Delete the audit rows of the user and of the deleted employments and
   overrides (`row_data` with their IDs), including the rows the steps
   above just wrote, like `clear_sickness_descriptions()` does. Rewrite
   `user_name` of the remaining audit rows from `user-<pk>-<initials>`
   to `user-<pk>-` (`audit_user_id()` still finds the user, the history
   shows the placeholder).

**Placeholder:** `get_full_name()` returns "Former user {pk}"
("Ehemalige:r Mitarbeiter:in {pk}"), `get_short_name()` "#{pk}", both
translated while rendering instead of stored, so they follow the
reader's language. Selects keep leaving out inactive users; filters and
lists of old periods show the placeholder. The API outputs the
placeholder; `user_by_short_name()` doesn't find anonymized users.

**Login:** impossible already (inactive, unusable password, an email
nobody owns); the user admin shows anonymized users read only.

**Tests** (`workbench/accounts/test_anonymize.py`): due and not due
(every activity date, active users, 3652 vs 3653 days), what's deleted,
what's kept (logged hours, invoices, project figures unchanged), the
audit rows, running twice, PDFs and the history showing the placeholder.

**Docs:** `docs/absences(.de).md`, which covers employments and the annual
working time: what happens 10 years after leaving. AGENTS.md's domain rules get a line next to
contact archiving.

## Decisions open

1. 10 years after the last activity: confirm the period and the
   activities counted.
2. Automatic, or with a notice to personnel administration first.
3. Old timer timestamps of everyone: a separate rule, now or later.
4. The placeholder's wording.
