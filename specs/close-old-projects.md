# Closing old projects

Projects stay open long after the work is done: their accepted offers count
as revenue still to be invoiced (cash data), their offers as open, their
logbook as work not invoiced. Closing them by hand is easily forgotten; the
start page's "Old projects" (60 days without logged hours) only hints at it
and stays as it is: 60 days is a hint, 120 days an action.
A weekly mail proposes closing old projects to their owners, the fairy
tasks close them two weeks later unless something happens on them; people with PRODUCTIVITY get a digest of what has
been closed.

It replaces "This is the final invoice, close the project" (removed with
the invoice form's checkbox, which closed projects while their invoice was
still in preparation).

## Projects to close

An open project is to be closed when all of these hold:

- Its type is order or maintenance. Internal projects are closed by hand
  (e.g. one per year).
- Nothing happened for **120 days**: the latest of
  - logged hours and costs (`rendered_on`, and `created_at` for
    forgotten work entered later, since 2026-12-16),
  - invoices (`invoiced_on`, all types and states except cancelled),
  - offers (`offered_on`, else `created_at`; accepted offers'
    `closed_on`),
  - deals (`created_at`, accepted deals' `closed_on`; a deal created
    after the announcement wasn't listed in it, since 2026-12-16),
  - the project's `created_at`

  is 120 or more days ago. Offers are valid for 60 days, after 120 days
  their chance has passed. Projects paid in advance with down payments
  for a service period (e.g. recurring invoices) are old as soon as the
  period ended without activity since, and not before (decided
  2026-12-02).
- Nothing is left to do, which would get lost by closing:
  - no invoice in preparation (sent ones are fine, they're paid or
    reminded independently of the project),
  - no planned or external work after the current week, no projected
    invoice not used up by invoices (`invoiced_on` today or later),
  - the accepted offers have been invoiced: Σ accepted offers'
    `total_excl_tax` ≤ Σ invoiced `total_excl_tax` (SENT/PAID, all
    types), like the cash data's `accepted_offers_not_invoiced`.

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

Everything happens on Mondays in the fairy tasks, closing first, then
announcing, so that everyone gets at most one mail per week and the 14 days
are exactly two weeks.

1. **Announcing**: `close_announced_on` is set (today) on each project to
   close which hasn't got a current announcement. An announcement is
   current when it's later than the project's last activity, otherwise the
   project is announced again once it's to be closed again.
2. **The owner** may, from the mail or the project:
   - close the project now (the project form, as today),
   - work on it: log the time spent (also a short follow-up mail or a
     call), invoice what's left, check the open to-dos (the mail says so),
   - do nothing.

   There's no "keep open" (decided 2026-12-02): people should do some work
   on the project instead.

   Any activity (logging, invoicing, an offer, a new or accepted deal) means the project isn't to
   be closed anymore; the announcement lapses.
3. **Closing**: projects which are still to be closed and whose
   announcement is current and 14 or more days old are closed:
   - `closed_on` = the day of closing,
   - offers are settled like when closing by hand (`settle_offers()`):
     offers in preparation are accepted again if accepted before, else
     declined if sent before, else discarded,
   - offers sent and not answered (OFFERED) are declined too, like
     closing by hand (since 2026-12-14): after 120 days their chance has
     passed (offers of
     open deals with offers still pursued on other projects or with their
     decision expected today or later keep the project open instead, the
     deal decides; decided 2026-12-02; service groups linked to open deals
     with their decision ahead too, decided 2026-12-03; projects linked to
     open deals directly with their decision ahead too, decided
     2026-12-04; offers still valid, i.e. `valid_until` today or later,
     too, decided 2026-12-09, also sent offers being revised, i.e. in
     preparation with an `offered_on` date, decided in round 30),
   - the open deals of the project are declined too (`deals_settled_by()`;
     deals belong to one project since December 2026,
     `specs/deals-projects.md`), closed on the same day, with the automatic
     closing type (see Data),
   - planned work: nothing to delete (future work blocks closing), past
     work stays,
   - the audit log records the fairy task as the user (`set_user_name`).

Logging stays possible for 14 days after closing, with a warning (decided
gap, `specs/verification.md`), so a project closed by mistake can still be
reopened in time; reopening is clearing "closed on" as today.

## Work not invoiced

What closing writes off, like the cash data's work not invoiced: the
logbook (hours with `HOURS_FOR_INVOICING` × the service's effort rate,
plus logged costs) minus everything invoiced on the project, not below
zero (decided 2026-12-02: fixed amount invoices and down payments don't
link logged work, counting unlinked hours asked to invoice work paid
already). Hours on services without rate are listed in hours, not valued. **CHF 500** or more (a setting next to the other thresholds;
local copy: 2 of 21 projects, the others have CHF 74–370) gets a heads-up;
the project is still closed after the 14 days unless it's invoiced or kept
open.

## Mails

- **Owners** (Monday, one mail, none without content):
  - closed today: each project with what has been settled (offers
    declined or discarded, deals declined) and the work written off, with
    a link to reopen it,
  - to be closed in 14 days (date): each project with its last activity
    and what closing will do; work not invoiced of CHF 500 or more stands
    out: "CHF 2,164 not invoiced: invoice it by <date>, else it's written
    off",
  - stale projects with the reason they aren't closed automatically (e.g.
    "CHF 2,300 of accepted offers not invoiced"); they keep appearing
    weekly until someone acts. The mail links to the project list filtered
    by "To be closed".
- **People with PRODUCTIVITY** (Monday, the closed projects digest, none
  if there's nothing to list): with CONTROLLING, which opening the invoices
  needs, invoices which got a late due date in the
  week before, those in preparation for more than 30 days (every week, some
  are left there on purpose and their owners know them), and the projects closed that day by owner, with the
  work written off (total, CHF 500 or more highlighted), offers and deals
  declined. They learn about decisions, not open questions: the heads-up
  goes only to the owner, and stale projects aren't in the digest (they're
  in the "To be closed" filter and the cash data's accepted offers not
  invoiced).

Mail rendering follows the existing mails (`render_to_mail()`, the
recipient's language, like the unsent projected invoices mail).

## Owners who left

The owners' mail of projects whose owner left goes to the people
responsible (`User.objects.responsible()`, like the unsent projected
invoices mail: bookkeeping, else the admins), in a section of its own.
They're closed after the same waiting period.

## Data

- `Project.close_announced_on` (date, null). Projects are audited, it shows
  in the history; no data migration.
- `Project.objects.old_projects()` (60 days without logged hours, the
  start page's hint and the project list filter) stays.
- A function returning the projects to close and the stale ones with
  their reasons and the work not invoiced, for the mails, the task and a
  project list filter ("To be closed").
- The heads-up threshold (CHF 500) is a setting.
- A closing type for deals declined with their projects, like the
  discarded status of offers: machine-only. `ClosingType.key` (unique,
  empty for the others) marks it; it's created when it's needed the first
  time (not a win, title "Project closed without answer" in the
  installation's language, editable in the admin, not deletable).
  The status form and the API leave it out of their choices; deals declined
  by the task count as declined everywhere, the closing type tells why.

## Web, API, CLI

- The project page shows "Will be closed on <date>" (`.wb-meta`) while the
  project is announced and still to be closed. The IDs of the projects to
  close and the stale ones are cached in the shared Redis (`CACHE_URL`)
  for an hour, so that the page (reloaded after each modal) and the "To be
  closed" filter don't compute the rule each time; changes to what keeps
  projects open (invoices, offers, deals and their offers, planned and
  external work, projected invoices, projects, budget transfers, logged
  costs) clear them, activity is checked live for the project shown and
  for the filter (against the last activity cached with the IDs). The announcement date stays in the database. Project output in the API
  gets `close_announced_on`.
- The help (`docs/projects.md`, `.de.md`) explains the rule in "Closing a
  project"; `docs/metrics.md` notes that closed projects' figures are
  ground truth (no change in the computations).

## Tests

- The definition: each activity resets the 120 days; each blocker keeps
  the project from being old (and makes it stale); internal projects are
  never old.
- Announcing: mails per owner, owners who left to the people responsible,
  no mail without content, no second announcement while current, work not
  invoiced valued with `HOURS_FOR_INVOICING`, the heads-up from CHF 500.
- Closing: only after 14 days, not after activity in between,
  offers settled (in preparation and OFFERED), the project's open deals
  declined, listed in the owner's mail and the
  PRODUCTIVITY digest.
- The fairy task runs on Mondays only; a second run on the same day
  announces and closes nothing more (it mails again, like the other Monday
  mails); a missed Monday catches up the next one.
