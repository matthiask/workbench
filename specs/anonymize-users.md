# Anonymizing users who left

Status: decided 2026-12-03, implemented in
`workbench/accounts/anonymize.py`. The legal part is our reading of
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
| Employments (percentage, vacation weeks, notes, labor costs), vacation day overrides | `CASCADE` | annual working time, utilization, planning capacity |
| Absences | `CASCADE` | annual working time, planning |
| Breaks, timer timestamps | `CASCADE` | logging the current day; nothing reads old ones |
| API tokens, admin log entries, pinned projects and services, teams, internal type users | `CASCADE` or m2m | the user's own work while employed |
| Logged hours and costs (`rendered_by`, `created_by`), owner of projects, offers, invoices, recurring invoices, deals, contributions, expense reports, campaigns, notes, planned work | `PROTECT` | project figures, reports, squeeze, history; "Our reference" on offer and invoice PDFs |
| Audit log: `user_name` (`user-17-ab`, with initials) on every change they made, `row_data` of their user and employments | text | history |

The audit log of `accounts_user`, `awt_employment` and
`awt_vacationdaysoverride` is in `KEPT` (`workbench/audit/tasks.py`), so
every name and email a user ever had stays there. The other tables are
pruned after five years at the latest, with the initials in `user_name`.
The Django admin's log (`LogEntry`) names people in its descriptions, also
those of rows deleted since (e.g. the notes of vacation day overrides):
`prune_audit()` deletes it after five years too.
User names aren't in any search document.

## Requirements

### Done

- **Timer timestamps of everyone are deleted after a year**
  (`prune_timestamps()`, decided 2026-12-03): hours are
  logged in the current week, people allowed to log late may go back
  further, a year leaves room to look something up. The local copy had 200,969, 168,596 of them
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

1. **Delete their working time data:** absences, vacation day overrides
   and breaks (timestamps are gone after a year already). Its purpose
   ended after 5 years at the latest. Employments stay with their dates
   and percentages, their notes, hourly labor costs and green hours
   targets are emptied (decided 2026-12-03, labor costs in round 30: the
   rest of the data for reports of that time is gone too): the
   full time equivalents of key data and squeeze's employment percentages
   need them, and a percentage of a placeholder doesn't identify anyone
   by itself.
2. **Remove what identifies them from the user:** name, initials, email,
   password, start date, the link to their contact, their portrait and
   the copies of their name, email and portrait on newsletter outreaches. The user stays as a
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
  placeholder; deleting them is cheaper than reasoning about them.
  People and organizations still having them as their primary contact
  are archived (reassigning needs a short name, suggestions still
  work; using them unarchives them; organizations with active people
  of others stay), decided 2026-12-04. Like when archiving by hand, the
  last contacts for outages of active sites, people in use
  (`person_in_use()`) and organizations in use
  (`organization_in_use()`) stay, organizations left without active
  people are archived, decided 2026-12-09.
  Squeeze's expected figures read the absences and internal types (and
  the specialist field), so squeeze refuses periods starting more than
  ten years ago (decided 2026-12-04).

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
- **Pseudonymous rather than anonymous to insiders:** someone who worked
  here then can tell from the dates, percentages and logged hours who
  "Anonymized user 17" was. Removing that would mean deleting the logged
  hours, which the figures need; the law asks for what's proportionate.

## When a user is anonymized

A user is due when they're **inactive** and were **deactivated** 10 or
more years ago (decided 2026-12-03). Accounts are deactivated when people
leave; board members who log nothing but keep their account stay active
and are never anonymized.

A new field `User.deactivated_on` (date, null) holds that date.
`last_login` stays as it is: it isn't the last day someone used Workbench
(sessions slide with `SESSION_SAVE_EVERY_REQUEST`, API tokens and the
timestamp controller don't log in), and overloading it would change what
the admin shows.

- **Set on deactivation:** `User.save()` sets `deactivated_on` to today
  when `is_active` turns false and clears it when it turns true again.
  Deactivating late only delays the anonymization.
- **Backfill** for the users inactive already, in the migration adding
  the field: the latest of their last login, their last logged hours or
  costs (`rendered_on`) and the end of their last employment (ignoring
  open ones). Logins are recorded since August 2019 only (the local
  copy's earliest `last_login` is 2019-08-30) and the audit log knows no
  deactivations, so the other dates are needed: 108 of the 153 inactive
  users have no login, among them people who logged hours until 2018.
  Users with none of these dates get the migration's date minus 10
  years, so that the first notice announces them.
- **Without a date, never:** an inactive user without `deactivated_on`
  (deactivated by a bulk update bypassing `save()`) isn't anonymized.
  The safe side; `User.objects.update(is_active=False)` isn't used.

The local copy (data until 2026-11-27, evaluated 2026-12-03) has 153
inactive users. **96 would be anonymized** in the first month (computed
as the backfill would set `deactivated_on`): 60 with an ended employment, 24
because of logged hours or logins only and 12 without any activity. That deletes 984 absences (no
breaks: they're newer), empties the notes of their 136 employments and
keeps 170,569 logged hours, which point to the
placeholders afterwards. All 96 have a linked contact.

## Notice and timing

Users with `PERSONNEL_ADMINISTRATION` (the admins if nobody has it) get
a mail (`accounts/anonymization_notice`, `render_mail()`, in their
language) listing the users due by the end of the current month and not
announced yet, usually on the first of the month, later only for users
reactivated and deactivated again in between: name, initials, the
deactivation date and the date of the anonymization. That's ten years
after the deactivation, but at least 30 days after the notice, also on
the first run after deploying (the 96 above).

To stop it, reactivate the user before that date: only
inactive users are anonymized, and reactivating clears the announcement.
Someone kept that way is announced again 10 years after being deactivated
again. Once anonymized, a user can't be reactivated (see
[Interface](#interface)).

## Interface

Decided 2026-12-03:

- **User selects leave anonymized users out** (`User.objects.choices()`,
  `active_choices()`): the logbook's and notes' filters list inactive
  users by name and would otherwise end with dozens of placeholders,
  which nobody can choose between. The collapsed "Inactive users" choice
  (projects, offers, invoices, deals, expenses, planning) still includes
  them, so their projects are found.
- **The annual working time leaves them out,** the rows and the stats at
  the top alike (`active_users(year)` excludes anonymized users). Only
  personnel administration sees the years concerned: for the others the
  summary of everyone goes back one year (done, bdd4fe34). Their absences are deleted: their rows would show missing vacation and
  sick days as overtime, and the stats only sum absences, so counting
  their employments would only lower the sickness days per full time
  equivalent.
- **Incomplete years hide their sums:** in a year where an anonymized user
  has an employment (they stay, so it's known), the stats at the top and
  the totals row of the summary would count only the others. They're
  hidden, and a note says that the year leaves out anonymized users,
  with how many. The rows of the others stay.
- **Key data and squeeze keep counting them:** their employments stay,
  so the full time equivalents of old months don't change; squeeze and
  other reports of old periods show the placeholder (squeeze only goes
  back ten years, see above).
- **Everything else shows the placeholder:** logbook entries, owners of
  projects, offers and invoices, deal contributions, planned work, the
  history.
- **The API leaves them out of `/api/users/`,** also with
  `include_inactive`; elsewhere it outputs the placeholder.
  `user_by_short_name()` can't find them (no initials).
- **No reactivation, also not in the Django admin:** an anonymized user
  has no email, no contact and no history to come back to. `User.save()`
  refuses `is_active` turning true when `anonymized_on` is set (a
  `ValidationError` from `User.clean()` for the admin's form, an
  exception in `save()` for everything else), and the admin shows
  anonymized users read only. The admins of employments, absences,
  vacation day overrides, internal types and teams don't offer them and
  show their rows read only (`WithoutAnonymizedUsers`,
  `workbench/tools/admin.py`).

## Implementation

**Logbook:** only breaks are deleted (start, end, description), and
timestamps, which are gone after a year anyway. Logged hours and
costs stay as they are, with date, hours, description, service and rate;
`rendered_by` and `created_by` point to the placeholder. Breaks are
newer than the users due now: the first run deletes none.

**Model:** three nullable dates on `User`, one migration on a small
table (plus the backfill above):

- `deactivated_on`: see above.
- `anonymize_on`: set by the notice, cleared when the user is
  reactivated.
- `anonymized_on`: set by the anonymization, marks the placeholder and
  keeps it from running twice.

**Tasks** in `workbench/accounts/anonymize.py`, run by the fairy tasks
(`fairy_tasks.py`) daily and doing nothing when nobody is due, so a day
the fairy tasks miss doesn't matter:

- `announce_anonymization()`: the notice above, sets `anonymize_on` once at
  least one recipient got it; a failing mail doesn't stop the others (the
  task fails afterwards).
- `anonymize_users()`: users with `anonymize_on` today or earlier, still
  inactive and not anonymized yet. For each user, in
  one transaction:

  1. Delete vacation day overrides, absences, breaks, API tokens and
     admin log entries; empty the notes of employments; clear pinned
     projects and services, teams and internal type users.
  2. Update the user: `_full_name` and `_short_name` empty (the unique
     constraint excludes empty short names), email
     `user-<pk>@anonymized.invalid` (unique, can't receive mail),
     unusable password, a new `token`, `date_of_employment`, `person`,
     `specialist_field` and `_features` cleared, `anonymized_on` today.
  3. Delete the audit rows of the user, their employments and the
     deleted overrides (`row_data` with their IDs; the employments' rows
     hold the notes; by the rows' IDs, so the history from before a row
     was moved to the user goes too, and by `user_id`, so the part of
     rows moved away which was theirs goes), including the rows the steps
     above just wrote, like `clear_sickness_descriptions()` does. Rewrite
     `user_name` of the remaining audit rows from `user-<pk>-<initials>`
     to `user-<pk>-` (`audit_user_id()` still finds the user, the history
     shows the placeholder).

**Placeholder:** `get_full_name()` returns "Anonymized user {pk}"
("Anonymisierte:r Mitarbeiter:in {pk}"), `get_short_name()` "#{pk}",
translated while rendering instead of stored, so they follow the reader's
language. The number tells several apart in old reports (squeeze,
utilization). "Anonymized" rather than "Removed": the user's hours,
projects and invoices are still there, only who it was is gone. Where
it's shown and where not: see [Interface](#interface).

**Login:** impossible (inactive and never reactivated, unusable
password, an email nobody owns).

**Tests** (`workbench/accounts/test_anonymize.py`): due and not due
(active users, no `deactivated_on`, the 10 year boundary), the
backfill, deactivating and reactivating, the notice
(listed once, reactivating stops it), reactivating anonymized users
refused (model and admin), what's deleted, what's kept (logged hours,
invoices, project figures and FTE unchanged), selects, the annual
working time (without them, sums hidden in incomplete years) and
`/api/users/` without them, the audit rows, running
twice, PDFs and the history showing the placeholder.

**Docs:** `docs/absences(.de).md`, which covers employments and the
annual working time: what happens 10 years after deactivating someone.
AGENTS.md's domain rules get a line next to contact archiving.
