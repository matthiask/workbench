# Closing old projects

Projects stay open long after the work is done: their accepted offers count
as revenue still to be invoiced (cash data), their offers as open, their
logbook as work not invoiced. Closing them by hand is easily forgotten; the
start page's "Old projects" (60 days without logged hours) only hints at it
and stays as it is: 60 days is a hint, 120 days an action.
A weekly mail proposes closing old projects to their owners, the nightly
fairy task closes them two weeks later unless the owner keeps them open.

It replaces "This is the final invoice, close the project" (removed with
the invoice form's checkbox, which closed projects while their invoice was
still in preparation).

## Projects to close

An open project is to be closed when all of these hold:

- Its type is order or maintenance. Internal projects are closed by hand
  (e.g. one per year).
- Nothing happened for **120 days**: the latest of
  - logged hours and costs (`rendered_on`),
  - invoices (`invoiced_on`, all types and states),
  - offers (`offered_on`, else `created_at`; accepted offers'
    `closed_on`),
  - the project's `created_at`

  is 120 or more days ago. Offers are valid for 60 days, after 120 days
  their chance has passed.
- Nothing is left to do, which would get lost by closing:
  - no invoice in preparation (sent ones are fine, they're paid or
    reminded independently of the project),
  - no planned or external work after the current week, no projected
    invoice not used up by invoices (`invoiced_on` today or later),
  - the accepted offers have been invoiced: Σ accepted offers'
    `total_excl_tax` ≤ Σ invoiced `total_excl_tax` (SENT/PAID, all
    types), like the cash data's `accepted_offers_not_invoiced`.
- Its owner hasn't kept it open: `keep_open_until` is empty or in the past.

Projects which are inactive for 120 days but blocked by one of the
pending things above are *stale*: they are listed in the mail with the
reason, but never closed automatically.

The local data copy (data until 2026-11-27, evaluated on 2026-12-02) has
183 open orders and maintenance projects. 29 are inactive for 120 days:
21 would be announced (13 orders, 8 maintenance; 7 with sent offers nobody
answered, 5 with offers in preparation, 3 with nothing at all), 8 are
stale (7 with accepted offers not invoiced, 1 with future planning). Most
have small amounts of hours not invoiced (under 2h), two 6 and 12 hours.

Closing the 21 (simulated in a rolled back transaction):

| Figure | Change |
|---|---|
| Open offers | −5 (−CHF 39k of 797k) |
| Open deals (funnel) | −5 (−CHF 36k of 1.16M), declined |
| Work not invoiced (cash data) | −CHF 2.8k of 365k |
| Accruals (released, key data's current month) | +CHF 0.4k |
| Squeeze gross margin of the year | +CHF 0.8k (invoiced and logged instead of offered) |
| Accepted offers not invoiced, planned invoicing | unchanged (blockers) |

## Process

1. **Announcing** (weekly, Monday, with the other mails): every owner gets
   one mail listing
   - the projects which will be closed on a date (announcement + 14
     days), each with its last activity and what closing does (offers
     declined or discarded, hours and costs not invoiced, valued at the
     effort rates),
   - their stale projects with the reason they aren't closed
     automatically (e.g. "CHF 2,300 of accepted offers not invoiced").

   Announcing sets `close_announced_on` (today) on each project to close
   which hasn't got a current announcement. No mail without projects.
2. **The owner** may, from the mail or the project:
   - close the project now (the project form, as today),
   - keep it open: sets `keep_open_until` to today + 120 days (a button on
     the project and in the mail's link target, also in the API and `wb
     projects keep-open ID`),
   - do nothing.

   Any activity (logging, invoicing, an offer) means the project isn't to
   be closed anymore; the announcement lapses (see below).
3. **Closing** (nightly fairy task): projects which are still to be closed
   and whose
   announcement is current and 14 or more days old are closed:
   - `closed_on` = the day of closing,
   - offers in preparation are settled like when closing by hand
     (`discard_offers_in_preparation()`: accepted again if accepted before,
     else declined if sent before, else discarded),
   - offers sent and not answered (OFFERED) are declined too, unlike
     closing by hand: after 120 days their chance has passed,
   - open deals linked to these offers whose offers are now all declined or
     discarded are declined too, closed on the same day (with a closing
     type representing a loss, e.g. "No answer"; which one is configured
     per installation, else the deals stay open),
   - planned work: nothing to delete (future work blocks closing), past
     work stays,
   - the audit log records the fairy task as the user (`set_user_name`),
   - the owner gets a mail listing what has been closed, with links to
     reopen.

   An announcement is current when it's later than the project's last
   activity and `keep_open_until`; otherwise the project is announced again
   once it's to be closed again.

Logging stays possible for 14 days after closing, with a warning (decided
gap, `specs/verification.md`), so a project closed by mistake can still be
reopened in time; reopening is clearing "closed on" as today.

## Owners who left

Projects of inactive owners are announced to the people with CONTROLLING
in the same weekly mail (a section of their own), like the shared needs
action lists "Old projects of people who left". They're closed after the
same waiting period.

## Data

- `Project.close_announced_on` (date, null) and `Project.keep_open_until`
  (date, null). Projects are audited: both show in the history; no data
  migration.
- `Project.objects.old_projects()` (60 days without logged hours, the
  start page's hint and the project list filter) stays.
- A function returning the projects to close and the stale ones with
  their reasons, for the mail, the task and a project list filter ("To be
  closed").

## Web, API, CLI

- The project page shows "Will be closed on <date>" (`.wb-meta`) when
  announced, with "Keep open" in the kebab menu; "Kept open until <date>"
  when kept open.
- `POST /api/projects/{id}/keep-open/` (dry run like other changes),
  `wb projects keep-open ID`. Project output gets `close_announced_on` and
  `keep_open_until`.
- The help (`docs/projects.md`, `.de.md`) explains the rule in "Closing a
  project"; `docs/metrics.md` notes that closed projects' figures are
  ground truth (no change in the computations).

## Tests

- The definition: each activity resets the 120 days; each blocker keeps
  the project from being old (and makes it stale); internal projects are
  never old; `keep_open_until` excludes until the date.
- Announcing: mails per owner, people who left to CONTROLLING, no mail
  without projects, no second announcement while current.
- Closing: only after 14 days, not after activity or keep open in between,
  offers settled (in preparation and OFFERED), deals declined only when all
  their offers are declined or discarded, the mail to the owner.
- The fairy task runs both steps idempotently (runs on the same day twice
  change nothing).

## Open questions

- The closing type of deals declined with their projects: a setting, or a
  closing type flagged for it?
