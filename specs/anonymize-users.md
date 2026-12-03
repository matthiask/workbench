# Anonymizing users who left

Status: decided 2026-12-03, not implemented yet (except deleting
timestamps). The legal part is our reading of
the law, not legal advice: check it with whoever handles data protection
and payroll before building the "might be required" parts.

Workbench keeps everything about users forever: the user (name, initials,
email), their employments and absences, and the audit log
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

### Done

- **Timer timestamps of everyone are deleted after four weeks**
  (`prune_timestamps()`, decided 2026-12-03): hours are logged in the
  current week, people allowed to log late may go back further, nothing
  reads older timestamps. The local copy had 200,969, 168,596 of them
  older than a year.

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

So, for users who left 10 or more years ago (see [When](#when-a-user-is-anonymized)):

1. **Delete their working time data:** employments, vacation day
   overrides, absences and breaks (timestamps are gone after four weeks
   already). Its purpose ended after 5 years at the latest.
2. **Remove what identifies them from the user:** name, initials, email,
   password, start date, the link to their contact. The user stays as a
   placeholder ("Anonymized user 17") so that logged hours and owners still
   add up.
3. **Remove the history containing their identity:** the audit log rows of
   their user, employments and vacation day overrides, and their initials
   in `user_name` of the audit rows that stay.

### Nice to have, not required

- **A notice before it happens** (decided: yes): personnel
  administration gets the list of users anonymized next month, so that
  someone can look something up first or stop it. The law doesn't need
  it.
- **Deleting their API tokens, admin log entries, pins, team and internal
  type memberships.** They don't identify anyone once the user is a
  placeholder, but nothing needs them either; deleting them is cheaper
  than reasoning about them.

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

A user is due when they're **inactive** and their **last login** is 10
or more years ago (decided 2026-12-03). Accounts are deactivated when
people leave; board members who log nothing but keep their account stay
active and are never anonymized.

`last_login` then means the last time someone used Workbench, which
needs two changes:

- **Backfill:** logins are recorded since August 2019 only (the local
  copy's earliest `last_login` is 2019-08-30); 108 of the 153 inactive
  users have none, among them people who logged hours until 2018. A data
  migration sets `last_login` to the latest of the last logged hours or
  costs (`rendered_on`) and the end of the last employment (ignoring open
  ones) where that's later than the recorded login or there is none. A
  small table, quick despite the audit trigger.
- **Sessions count as logins:** sessions slide (`SESSION_SAVE_EVERY_REQUEST`,
  three days), so someone using Workbench every few days logs in once
  and keeps `last_login` at that date for as long as they stay. In the
  local copy logged hours come at most 36 days after the last login, but
  nothing limits it. Authenticated requests set `last_login` to now at
  most once a day, then it's the last day someone used Workbench.
- **Tokens count as logins:** API tokens (`wb`) and the timestamp
  controller (`User.token`) don't log in, so someone using only them
  would have a `last_login` years older than their last day. Token
  authentication sets `last_login` too, at most once a day.
  (`APIToken.last_used_at` doesn't do: expired tokens are deleted.)

Users without `last_login` after the backfill (no login, hours or
employment at all) are due right away.

The local copy (data until 2026-11-27, evaluated 2026-12-03) has 153
inactive users. **96 would be anonymized** in the first month (computed
as the backfill would set `last_login`): 60 with an ended employment, 24
because of logged hours or logins only and 12 without any activity. That deletes 136 employments and 984 absences (no
breaks: they're newer) and keeps 170,569 logged hours, which point to the
placeholders afterwards. All 96 have a linked contact.

## Notice and timing

Users with `PERSONNEL_ADMINISTRATION` get a mail
(`accounts/anonymization_notice`, `render_mail()`) listing the users due
by the end of the current month and not announced yet, usually on the
first of the month, later only for users deactivated in between: name, initials, the
last login. They're
anonymized on the first of the next month, so the notice comes at least
a month ahead, also on the first run after deploying (the 96 above).

To stop it, reactivate the user: only inactive users are anonymized, and
reactivating clears the announcement. Someone kept that way is announced
again once deactivated, unless they logged in since.

## Implementation

**Logbook:** only breaks are deleted (start, end, description), and
timestamps, which are gone after four weeks anyway. Logged hours and
costs stay as they are, with date, hours, description, service and rate;
`rendered_by` and `created_by` point to the placeholder. Breaks are
newer than the users due now: the first run deletes none.

**Model:** two nullable dates on `User`, one migration on a small table:

- `anonymize_on`: set by the notice to the first of the next month,
  cleared when the user is reactivated.
- `anonymized_on`: set by the anonymization, marks the placeholder and
  keeps it from running twice.

**Tasks** in `workbench/accounts/tasks.py`, run by the fairy tasks
(`fairy_tasks.py`) daily and doing nothing when nobody is due, so a day
the fairy tasks miss doesn't matter:

- `announce_anonymization()`: the notice above, sets `anonymize_on`.
- `anonymize_users()`: users with `anonymize_on` today or earlier, still
  inactive and not anonymized yet. For each user, in
  one transaction:

  1. Delete employments, vacation day overrides, absences, breaks, API
     tokens and admin log entries; clear pinned projects and services,
     teams and internal type users.
  2. Update the user: `_full_name` and `_short_name` empty (the unique
     constraint excludes empty short names), email
     `user-<pk>@anonymized.invalid` (unique, can't receive mail),
     unusable password, a new `token`, `date_of_employment`, `person`,
     `specialist_field` and `_features` cleared, `anonymized_on` today.
  3. Delete the audit rows of the user and of the deleted employments and
     overrides (`row_data` with their IDs), including the rows the steps
     above just wrote, like `clear_sickness_descriptions()` does. Rewrite
     `user_name` of the remaining audit rows from `user-<pk>-<initials>`
     to `user-<pk>-` (`audit_user_id()` still finds the user, the history
     shows the placeholder).

**Placeholder:** `get_full_name()` returns "Anonymized user {pk}"
("Anonymisierte:r Mitarbeiter:in {pk}"), `get_short_name()` "#{pk}",
translated while rendering instead of stored, so they follow the reader's
language. The number tells several apart in old reports (squeeze,
utilization). "Anonymized" rather than "Removed": the user's hours,
projects and invoices are still there, only who it was is gone. Selects
keep leaving out inactive users; filters and lists of old periods show
the placeholder. The API outputs the placeholder; `user_by_short_name()`
doesn't find anonymized users.

**Login:** impossible already (inactive, unusable password, an email
nobody owns); the user admin shows anonymized users read only and their
reactivation is refused.

**Tests** (`workbench/accounts/test_anonymize.py`): due and not due
(active users, no `last_login`, the 10 year boundary), the backfill,
sessions and tokens updating `last_login` once a day, the notice
(listed once, reactivating stops it), what's deleted, what's kept (logged
hours, invoices, project figures unchanged), the audit rows, running
twice, PDFs and the history showing the placeholder.

**Docs:** `docs/absences(.de).md`, which covers employments and the
annual working time: what happens 10 years after the last login.
AGENTS.md's domain rules get a line next to contact archiving.
