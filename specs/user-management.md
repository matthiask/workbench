# User management in the web interface

Status: draft, decisions pending (see the end).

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
  employment, specialist field, person (address book), teams, internal
  types with their percentages. The existing user page
  (`/users/<pk>/`, `accounts_user_detail`) gets the personnel figures
  for personnel administration instead of a second page.
- **Employments:** a list per user (on the user page), create, change,
  delete, with helpers (below).
- **Vacation day overrides:** per user and year, like employments.
- **Working time models, their years and holidays:** probably stay in
  the admin for now (rare, yearly, `create_holidays` fills them); open
  question below.

Stays in the Django admin: features and `is_admin` (who may do what is a
security decision, see questions), API tokens, idempotency keys, the
anonymization dates (read only anyway). Teams: see questions.

Self-registration through the SSO domain (`oauth2()` →
`UserUpdateView`) stays; personnel administration completes the new user
(working time model, employment) afterwards. A notice to personnel
administration about new users without employment would close the gap
(question).

## Employment helpers

Employments are a sequence of periods per user; editing them one by one
is where errors happen. The form works on the sequence:

- **Change from a date:** "50 % from July 1" ends the current employment
  on June 30 and starts a new one with the other values copied (vacation
  weeks, labor costs, green hours target), in one step. This replaces
  editing `date_until` and adding a row by hand.
- **Deleting an employment** offers to extend the previous one (the one
  ending the day before) to the deleted one's end; default on, the
  confirmation says what happens. Gaps stay possible on purpose (unpaid
  leave), but only explicitly.
- **Leaving:** "Ends on" sets `date_until` of the current employment;
  deactivating needs it (already a rule). Deactivating could offer
  ending the employment on the last day in the same form.
- **Warnings** (acknowledged by code, web and API alike):
  - `absences-change`: absences whose suggested days change (today's
    `AbsencesCheck`, before and after),
  - `employment-gap`: the change leaves days without employment between
    employments,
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
3. User form (fields above), deactivation, API and `wb`.
4. Vacation day overrides.
5. Remove the employment and override inlines from the admin (or make
   them read only), keep the rest there.

## Questions

1. **Features and `is_admin`:** stay admin-only (recommended: granting
   `CONTROLLING` or `PERSONNEL_ADMINISTRATION` is a different
   responsibility), or may personnel administration grant some features
   (e.g. `LATE_LOGGING`, `BREAKS_NAG`)?
2. **Deleting an employment:** extend the previous one by default (the
   form offers it, recommended), or only warn as the admin does now?
3. **Working time models, years and holidays:** stay in the admin
   (recommended for now), or part of this?
4. **Creating users:** only through self-registration (SSO) plus
   completion by personnel administration, or also created by personnel
   administration ahead of the first day (then the login takes over the
   existing user by email)?
5. **New users without employment:** a notice to personnel administration
   (weekly, in an existing mail), or a "needs action" entry?
6. **Teams:** managed by personnel administration too, or by everyone as
   today's API allows (`POST /api/teams/`)?
