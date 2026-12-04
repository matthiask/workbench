# User management in the web interface

Status: draft; decided 2026-12-04 except the holidays (see the end).

## Why

Users, their employments and everything personnel administration keeps
about them are only editable in the Django admin. The admin bypasses most
of the rules the web forms enforce, and every rule added there has to be
bolted on (`save_model()`, `save_formset()`, `delete_queryset()`):

- Saving an employment cuts the previous one off the day before
  (`Employment.save()`); deleting it doesn't extend the previous one again,
  the admin only warns since 2026-12-04.
- The absence warnings after changing holidays, employments or the working
  time model (`AbsencesCheck`) exist twice, for the user admin and the
  employment admin.
- Inactive users can't have an employment without end (2026-12-04), a model
  validation error which the admin shows on the inline row instead of next
  to "is active".
- No warnings which can be acknowledged (`WarningsForm`), no
  `changed-since-loaded`, no API, no `wb`, no help page.
- The admin needs `is_admin`, so personnel administration either has
  admin rights (everything) or asks someone who has them.

Personnel administration (`PERSONNEL_ADMINISTRATION`) should manage users
in the web interface, with the rules in forms (web and API alike).

## Scope

In the web interface, for `PERSONNEL_ADMINISTRATION`:

- **Users:** list (active, inactive, anonymized as placeholders),
  detail, create, change, deactivate. Fields: full name, initials, email,
  language, working time model, planning hours per day, date of
  employment, specialist field (chosen from the list), person (address
  book), internal types with their percentages. The existing user page
  (`/users/<pk>/`, `accounts_user_detail`) gets the personnel figures
  for personnel administration instead of a second page.
- **Employments:** a list per user (on the user page), create, change,
  delete, with helpers (below).
- **Vacation day overrides:** per user and year, like employments.
- **Company holidays** (proposed, see the end): years and public holidays
  are filled automatically (`create_holidays()`, three years ahead), the
  yearly manual work is company holidays (bridge days, the Christmas
  closing) and fractions. A page per working time model and year for
  personnel administration, with the absence warnings (`AbsencesCheck`).

Stays in the Django admin (admins): features and `is_admin` (who may do
what is a security decision), the list of specialist fields, working time
models and their years (set up once), API tokens, idempotency keys, the
anonymization dates (read only anyway). Teams stay as they are: everyone
manages them (web and `POST /api/teams/`).

**Creating users:** personnel administration creates users ahead of
their first day: planning needs them before they log in, and
self-registration doesn't set the working time model, planning hours or
employment. The form creates the user with their first employment in one
step. Self-registration through the SSO domain (`oauth2()` →
`UserUpdateView` for an unknown email) is removed: an unknown email gets
"No user with email address … found", also within the SSO domain;
`UserUpdateView` stays for one's own settings. Users without employment
don't occur then.

## Employment helpers

Employments are a sequence of periods per user; editing them one by one
is where errors happen. The form works on the sequence:

- **Change from a date:** "50 % from July 1" ends the current employment
  on June 30 and starts a new one with the other values copied (vacation
  weeks, labor costs, green hours target), in one step. This replaces
  editing `date_until` and adding a row by hand.
- **Gaps:** gaps between employments may be intended (unpaid leave), so
  nothing is extended automatically. Where an employment ends the day
  before a gap (e.g. after deleting the one which cut it off), the
  employments list shows the gap with a button "Extend until …" which
  extends the previous employment to the day before the next one starts
  (or without end). Deleting an employment shows the same button in its
  confirmation.
- **Leaving:** "Ends on" sets `date_until` of the current employment;
  deactivating needs it (already a rule). Deactivating could offer
  ending the employment on the last day in the same form.
- **Warnings** (acknowledged by code, web and API alike):
  - `absences-change`: absences whose suggested days change (today's
    `AbsencesCheck`, before and after),
  - `employment-gap`: the change leaves days without employment between
    employments (the list then offers extending),
  - `past-years-employment`: the change touches a past year (annual
    working time, like hours and absences of past years),
  - `planned-work-outside-employment`: planned work after the end.
- **Overlaps** stay an error, the cut-off of the previous employment
  stays automatic (`Employment.save()`), the form says it happened.

## Rules carried over

- Anonymized users are read only and can't be reactivated
  (`User.clean()`, `_track_deactivation()`).
- Deactivating sets `deactivated_on`, reactivating clears it and the
  announcement (`specs/anonymize-users.md`).
- Inactive users have no employment without end.
- Changes to employments, overrides and users are audited already
  (`LoggedAction`); the history links (`workbench/tools/history.py`)
  work for the new pages without changes.
- Employment notes and vacation day overrides are only visible to the
  person and personnel administration (as decided for the history).

## API and `wb`

Like everywhere (`AGENTS.md`): the forms validate the API
(`validate_form()`, `patch_with_form()`, `delete_with_form()`), routes
`/api/users/` (extended, write for personnel administration),
`/api/users/{id}/employments/`, `/api/users/{id}/vacation-overrides/`;
`wb users show|update`, `wb employments …`. Every view changing data gets
a route or an entry in `NOT_IN_API`. `/api/users/` keeps leaving out
anonymized users.

## Help

`docs/users.md` and `docs/users.de.md`: what personnel administration
does when someone joins, changes their percentage, takes unpaid leave and
leaves, in Workbench's terms (not the installation's handbook).

## Order of work

1. User page for personnel administration with employments and overrides
   (read only), links to the admin.
2. Employment forms with the helpers and warnings, API and `wb`.
3. User form (fields above), creating users with their first
   employment, deactivation, API and `wb`; remove self-registration.
4. Vacation day overrides, company holidays.
5. Remove the employment and override inlines from the admin (or make
   them read only), keep the rest there.

## Decisions (2026-12-04)

1. Features and `is_admin` stay admin-only.
2. Deleting an employment extends nothing: gaps can be intended; the
   employments list (and the delete confirmation) offers a button to
   extend the previous employment.
3. Working time models and their years stay in the admin. Company
   holidays: proposed for the web interface (open).
4. Personnel administration creates users; self-registration is removed.
5. New users without employment don't occur (created with their first
   employment).
6. Specialist fields: the list is managed by admins in the admin,
   personnel administration assigns them. Teams: everyone, as now.
