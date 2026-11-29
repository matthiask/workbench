# Verification rounds

Open findings of the verification rounds (see `AGENTS.md`), removed when
they're fixed or decided.

## Round 1 (2026-11-07)

### Decided, no change

- Reopening a project doesn't restore its discarded offers.
- Deleting or cancelling a services invoice doesn't undo `disable_logging`.
- Recurring invoices with `create_project` aren't closed automatically (see
  the journal note about closing projects automatically).
- Entries with `hours_for_invoicing=0` stay unarchived if their service has
  nothing else to invoice.
- CLI versions are plain numbers (`0.29.0`), no pre-releases.
- The history of sickness absences is only visible with
  `PERSONNEL_ADMINISTRATION` and pruned after three years.
- Services can still be created on closed projects (documented as a known
  gap in `AGENTS.md`).

### Data

- 2023-0161 has a flat rate (166) but six services of service groups at
  140/180 (since ae288a6c, saving the project applies the flat rate to
  them too).

## Round 2 (2026-11-07)

All verified bugs have been fixed and the decisions implemented (see the
commits of 2026-11-07 after "Verification: Findings of the second round").
The untested risks have been tested and fixed or decided too (the commits
after "Verification: The second round's bugs are fixed").

### Decided, no change

- Changing a person's organization carries the industry groups shown in the
  form over to the new organization.
- The invoiced gross margin is never negative, also when third party costs
  have been paid before invoicing (see `docs/metrics.md`).
- Merging people doesn't carry over the industry groups of the duplicate's
  organization: they describe that organization.
- Reassigning primary contacts to active users counts as use of the contact
  (it keeps them from being archived).
- Overlapping absences aren't detected: a vacation day on a sickness day
  uses up the vacation day and counts the sickness, which evens out in the
  balance. Duplicate sickness entries don't, and the planning capacity of
  that week is too low.
- The annual working time uses the user's current working time model for
  past years; changing a user's model rewrites them. Moving the model to
  the employments waits for a real case (models changing during the year
  complicate the computation).
- Last month's key data are final after the fairy tasks have run in the new
  month (documented in `docs/metrics.md`).
- Turning `applies_to_organizations` on also moves the memberships of
  archived people to their organizations, which keeps the rule that only
  people without an organization are members themselves.
- Moving milestones earlier through the planning import only warns about
  the work in the import; the `workbench-planning` skill checks the rest.
- The groups form has no warnings, so its API skips nothing.

## Round 3 (2026-11-07)

Four agents (invoices, reports, time, contacts/deals/API), then two agents
testing the untested risks. The verified bugs and the real risks have been
fixed (the commits after "Verification: Findings of the third round").

### Decided

- Closing a deal only preselects offers in preparation or offered; settled
  offers (also of reopened deals) only when selected.
- Squeeze deducts absence days as full days from the employment's working
  days (like the annual working time).
- Invoicing an offer doesn't preselect optional services (from the logbook
  they are, work has been logged on them) and starts with its discount.
- The key data API leaves out deals and squeeze without their features.
- Recurring invoices may mark their invoices as sent directly
  (`mark_as_sent`, off by default, never the standard behaviour). Payments
  are only assigned to sent invoices again (round 4: invoices in preparation
  became unsavable without a due date, and recurring invoices can create
  sent invoices now).
- Hours logged on another day than they were rendered on are listed at the
  end of the day, outside the timeline.
- Declining offers and deals deletes only the planned work after the current
  week, like closing projects (full-year reservations may have to be redone).
- Third party costs stay editable in frozen invoices and projections:
  incorrect third party costs make the reporting incorrect.
- Recurring invoices with `create_project` stay accruals as long as their
  projects are open; people should close them, this will be fixed another
  way.
- Unassigning a payment leaves the invoice paid (bookkeeping notices), the
  form warns.
- Green hours: projects whose budgeted services add up to 0h count all hours
  as overdrawn. Taking invoiced hours into account would rebuild squeeze.
- Team filters use the current membership, also for past periods.
- `LATE_LOGGING` means that the hours of the person who has the feature
  (`rendered_by`, whoever enters them) can be logged late: logging them in
  past weeks and changing their hours and date there. Logged costs aren't
  affected and have no week lock (until they're archived or invoiced, or
  14 days after the project was closed). Deleting hours follows the same
  rule as changing them.
- Absences can't span the year end, so vacations across it are two
  absences.
- Statuses and probabilities are stable keys in the API (`workbench/api_keys.py`).
- The tax amount is the total minus the total excl. tax, so it absorbs the
  rounding to 5 cents (no rounding line).
- The planned gross margin of the year (Hochrechnung "Geplant") is the
  gross margin so far plus the projections not invoiced yet.
- Past years' absences are locked by the absent person's `LATE_LOGGING`:
  the feature is for people who don't log themselves, someone else is
  responsible; personnel administration doesn't matter.
- `hours_for_invoicing` isn't editable on projects closed > 14 days ago.
- Planned work of closed projects doesn't get weeks after the current one.
- Declining a deal only asks about planned work of the offers declined.
- Accepting offers of closed projects (through deals or the offer form) is
  fine.
- `wb people create` reports archived people with the same name and
  organization (or both without).
- Changing a deal's owner adds the new one to the contributions; the API
  and `wb deals update --contribution` change them.
- The budget statistics' cleanup filters don't combine with the closed
  projects or other cutoff dates (cleanup vs. reporting).
- Absences on a weekend count in their week.
- The annual working time keeps scaling partial months by calendar days:
  changing balances needs a lot of consideration (short partial months
  with holidays can have a negative target).

## Round 4 (2026-11-08)

Four agents (invoices/offers/logbook, reports, time, contacts/deals/API).
Fixed: margin per FTE by calendar quarter, invoiced services in the offer
pricing form, the old offer service API and the offer form, auto dunning
without contact, batch assignment of credit entries, blank short names in
the APIs, malformed parameters of the annual working time, offers given when
closing deals without related offers, recurring invoices in the merge
warning (the commits after "Verification: Findings of the fourth round").

### Decided

- Invoice lines know whether they were invoiced from the offer
  (`from_offer`, backfilled: lines without linked entries, and lines which
  still have the offered hours and cost and don't sum up their entries);
  invoicing the logbook warns about them.
- Changing the reason of a sickness absence while keeping the description
  is an error with a link to a new absence without the description, which
  replaces the old one.
- The Hochrechnung only extrapolates what is dated up to today.
- Request bodies reject unknown fields (`InputSchema`).
- Invoiced services may move between the offers of their project (offer
  form and service form): reassigning their logbook entries already moved
  the work and left empty services behind which couldn't be deleted.
- Deleting offers stays as it is: invoiced services lose their offer
  (`SET_NULL`), the services of a deleted declined offer become budgeted,
  and all planned work of the offer is deleted, past weeks too. Whether
  that's right depends on how the services were invoiced (deleting may be
  fine when invoicing from the logbook) and on whether the planned hours
  have been logged or invoiced; not worth the complexity for now.

### Ideas

- Contact details could be sorted explicitly (drag and drop, handles always
  visible) instead of weights by type; merging would then put the kept
  person's details first.
- Revisit anonymizing users after about ten years: there may be no reason
  to keep their data after that.

### Risks and questions, done

Fixed (the commits after "Verification: Deleting offers stays as it is"):
budget transfers beyond the accepted offers warn, the key data API computes
the month in progress as of today, the budget statistics' third party costs
at past cutoff dates, cash data rejects future dates, the squeeze XLSX
totals row, no future `work_completed_on`, payments only for sent invoices,
deleting invoice lines warns about the service period, down payments
exceeding the invoice warn, auto dunning sums totals incl. tax, external
work on closed projects, inactive users' timer tokens, archived value types
and attribute groups in the deals API, audit log pruning of data tables,
query parameter descriptions and a `wb deals show` test, cancelled invoices
don't make services invoiced, a new deal owner takes over the old owner's
contribution, the `wb people update` help.

Decided, no change:

- `clear_sickness_descriptions()`: absences can't be changed away from
  sickness with a description anymore (5c494f48); the history of emptied
  descriptions is pruned with the audit log.
- Merged contact details keep the weight of their type (see the idea above).
- Credits don't carry the third party costs of the credited invoice: key
  data keeps deducting them, which underestimates the gross margin (squeeze
  floors at 0).
- Changing a project's customer changes the customer of its invoices, also
  sent ones (a warning); their documents (postal address) stay as they are.
- "School attendance of apprentices" counts as working time without
  confirmation (apprentices have a special status, no weekly approvals);
  HR's own paid leave is confirmed automatically; paid leave descriptions
  are public.
- `POST /api/deals/` adds only the owner as contributor (you by default).
- The timer token endpoints stay: the controller uses them.

## Round 5 (2026-11-13): invoicing services

One agent on the reworked creation of services invoices. Fixed: the
surplus source is gone (everything logged after invoicing the offer is
invoiced as logged; the separate computation could invoice reassigned
entries twice), the offer's discount is only proposed once, services of
declined offers default to the logbook, services without anything offered
can't be invoiced as offered, logged work of another kind than offered is a
hint in the row, the API rejects `sources` and `disable_logging` of
services which aren't invoiced, rows with errors aren't hidden, an emptied
description stays empty.

Postponed:

- The API and `wb invoices create` can't override the lines (title,
  description, effort type, hours, rate, cost); creating invoices through
  the API is special, revisit later. Closing projects through it isn't
  needed.

Decided:

- The logbook cutoff date applies to lines invoiced as offered too (fixed).
- Migration `0038` only copies an external reference if the whole reference
  isn't in the description yet; that's fine.
- A final invoice ("close the project") discards offers in preparation,
  also the one whose services it invoices as offered; their services then
  count as declined. Offers should be marked as accepted, but the accepted
  offers total doesn't matter much (deals and invoices do).
- Selected services are invoiced, also with 0 (their entries are written
  off); only unselected ones are skipped.
- The total in the browser is informative, it may differ from the server's
  rounding by 5 cents.
- Offers aren't invoiced in instalments: partial payments are down
  payments (without service lines), so the final invoice still defaults to
  the offer and deducts them; additional work is offered as new services.
- Credits aren't applied to services, the form's "invoiced" doesn't
  include them.

## Round 6 (2026-11-28)

Four agents (API write routes, planning/time, invoices/reports,
contacts/hosting/audit). The verified bugs and the decisions below have
been implemented (the commits after "Verification: Findings of the sixth
round", up to wb 0.58.0).

### Decided

- `LATE_LOGGING` only skips the logbook lock, not the future checks.
- Old breaks can't be changed or deleted.
- Final invoices closing a project warn about unapplied down payments.
- Accepted deals' maintenance without deal uses the invoiced gross margin
  of `gross_margin_components()`, so third party costs are deducted once
  (the larger of invoiced and logged); a month can be negative when
  logged costs grow without an invoice.
- Needs action respects postponed reminders; overdue invoices of people
  who left without open project go to the active owner of the closed
  project, else to those with `BOOKKEEPING`. Invoices in preparation of
  people who left stay unassigned.
- The planning batch update warns like the planned work form; deleting
  planned or external work deletes emptied future milestones; milestones
  warn about external work after them; the planning API requires a service
  type (null stays fine for legacy work without one) and warns about
  declined offers (only when setting them, so re-imports aren't blocked).
- Recurring invoices warn about a backlog when `create_invoice_on_day`
  changes.
- Moving a service warns whenever a flat rate changes its rate; services
  with logged work don't move out of closed projects (empty ones do).
- Working time corrections are only visible to the person and
  `PERSONNEL_ADMINISTRATION`; absence days beyond the weekdays warn.
- Archiving organizations warns about active sites and running recurring
  invoices, which also keep organizations from being archived with their
  last person; duplicate site titles warn.
- Projects with budget transfers can't be deleted.
- Declined and discarded offers ask about planned work and confirm
  declining only when the status changes.
- Projected invoices on or before the freeze date stay changeable and
  deletable (only dates are frozen).
- The annual working time overview includes working time corrections in
  everyone's balances (totals only, the corrections themselves are
  hidden).

## Round 7 (2026-11-28)

Four agents (offers to invoices, reports, time, contacts/deals/API). The
verified bugs and the decisions below have been implemented (the commits
after "Verification: Findings of the seventh round", up to wb 0.59.0).

### Decided

- Deleting logbook entries follows changing them: refused once the
  project's logbook is locked (closed > 14 days), regardless of
  `LATE_LOGGING`.
- Planning capacity outside an employment is minus the planned work; the
  planned work form, the batch update and the API warn
  (`weeks-outside-employment`), only for people who have employments.
- Bulk moves (reassigning the logbook, merging services) stay possible for
  clean ups, but warn about projects whose logbook is locked
  (`logbook-locked`) and invoiced hours valued at another rate
  (`different-rate`).
- The creation date of projects doesn't matter for cutoff dates
  (`Project.objects.open(on=)`): invoices and logbook entries may be dated
  before their project was created.
- Accepted offers whose deals are all declined count like offers without
  deal; accepting an offer linked to declined deals warns
  (`declined-deal`).
- Using an archived organization or person as customer or contact
  unarchives them (`ModelForm.save()`), so does reopening projects and
  deals, unarchiving sites and running recurring invoices again
  (`_in_use_again()`).
- `PATCH /api/contacts/people/` carries the groups of organizations over to
  the new organization like the web form.
- Recurring invoices with `create_project`: the project a deal links counts
  with the deal, the projects of later periods count as maintenance without
  deal.
- Copied offers allow logging and stay budget retainers.

### Smaller risks and questions, done

- Fixed: cash data for a date in the current week but in the previous
  month starts planned invoicing with the month of the request, like the
  open invoices.
- Fixed: `wb deals update` removes the contact or the expected decision
  date with an empty string.
- Fixed: the Hochrechnung's "Planned" includes earlier years' projections
  which haven't been invoiced yet.
- Fixed: merging away the last active person of an organization archives
  it, like archiving the person (unless it has open projects or deals,
  active sites or running recurring invoices).
- Documented: the key data API's `accepted_deals` lists deals only, the
  report also counts offers and maintenance without deal.
- Documented: credits raise "work not invoiced" and "accepted offers not
  invoiced" (credits aren't applied to services).
- Left alone: a negative override of the vacation balance is taken by the
  first vacation as a correction and has no effect without vacation
  (`awt/reporting.py`); overrides are only used to add vacation.
- Left alone: group memberships aren't audited.
- Left alone: a timestamp linked to hours moved to another day shows on
  both days.

## Round 8 (2026-11-28)

Four agents (money lifecycle, reports, time, contacts/deals/API). The
verified bugs and the decisions below have been implemented (the commits
after "Verification: Findings of the eighth round", up to wb 0.61.0, which
older CLIs have to upgrade to: `/api/deals/stats/` returns maintenance
without deal as `gross_margin`).

### Decided

- Maintenance is only kept out of "maintenance without deal" by open or
  accepted deals, like offers.
- Moving the last active person to another organization archives the old
  one, like merging.
- The history shows others' employments and vacation days overrides only
  with `PERSONNEL_ADMINISTRATION`.
- Absences with more days than working days (weekdays without holidays)
  warn; the code stays `more-days-than-weekdays`.
- Site contacts and providers of external work are unarchived when used.
- Warnings: closing a project in the project form with unapplied down
  payments or invoices in preparation; deleting an invoice which has been
  sent, of a recurring invoice or of a closed project (deleting a final
  invoice doesn't reopen its project); linking an offer which is linked
  to another open deal.
- No warning for final invoices deducting a down payment dated after them.
- The reminders overview stays available without `CONTROLLING` (only
  overdue invoices are marked as reminded); credit entries and the invoice
  autocomplete require it. The offer autocomplete stays open (deals).
- The budget statistics XLSX's "contact person" is `Project.owned_by`'s
  label, not a bug.

### Risks, settled in round 9

Fixed or decided in round 9 (employments, contacts with open invoices,
budget transfers, the merge warning, the timer token); dismissed there:
moving single entries, the absence changes mail of both users; left
alone: the cancelled offer invoice, key data vs. cash data at month
ends.

- Moving single logbook entries (`LoggedMoveForm`) doesn't check the week
  lock and has no `different-rate` warning, unlike the bulk moves.
- The absence changes mail goes to the projects of both users when an
  absence moves to another user.
- `Employment.save()` only trims overlaps, shortening or deleting the later
  employment leaves a gap; overlapping employments of old data count labor
  costs twice.
- `archive_unused_contacts()` counts invoices by `created_at`, not by being
  open or dunned.
- `BudgetTransferForm.available_amount()` adds the edited transfer back
  onto a margin floored at 0.
- After cancelling an offer invoice whose service has a later surplus
  invoice, the next invoice defaults to the logbook.
- Merging an invoiced service into a service of an accepted offer makes it
  count as invoiced.
- Open invoices at the end of a month differ between the key data API and
  cash data during the first days of the next month; the project's logged
  costs include future-dated ones, the budget statistics don't.
- `create_timestamp` is CSRF exempt and prefers the session over the token.

## Round 9 (2026-11-29)

Four agents (money lifecycle, reports, time, contacts/deals/API). Also
fixed: creation dates and SQL's `current_date` were UTC dates, a day off
after midnight (CI failed on it). The verified bugs and the decisions
below have been implemented (the commits after "Verification: Findings of
the ninth round", up to wb 0.62.0). The local database copy has no
overlapping employments.

Left alone (decided): cancelling the invoice of an offer whose service
also has a later invoice from the logbook makes the next invoice default
to the logbook. Unlikely, the discrepancy is obvious and a correct invoice
is easy to create; telling lines invoiced from the offer apart would need
the `from_offer` flag removed in b214f9b6.

### Decided

- Merging an organization with open projects or deals, active sites or
  running recurring invoices into an archived one unarchives it.
- Open invoices (sent, not paid) keep their contacts from being archived.
- New recurring invoices starting in the past warn about the backlog.
- Closing a project restores accepted offers which were put back into
  preparation instead of declining them.
- Merging services moving invoice lines into a service of a sent or
  accepted offer warns.
- Employments: saving cuts the previous one off, the edited one stays as
  it is; overlapping a later one is a validation error.
- `create_timestamp` rejects a token of another user than the session's:
  timestamps aren't created for others.
- Squeeze's outreach section shows deal values without `DEALS`: documented
  (small audience).
- Credits after fully invoiced projections make the newest projection
  overdue again: whoever credits lowers the projections.
- `/awt/suggested-days/` shows employment percentages to everyone (needed
  to enter absences for others).
- The vacation warning's two consecutive weeks also count adjacent
  absences and weekends within the year (OR 329c).
- Left alone: key data and cash data differ for last month's open invoices
  during the first days of the next month; green hours of projects with
  only declined offers vs. 0h budgets.

### Risks, settled in rounds 10 and 11

Checked by the agents of round 10 and fixed or decided there and in
round 11 (users who left in forms, budget transfers to closed projects,
retainers, timestamps in the future, the absence changes mail).

- `LoggedCostForm` leaves `are_expenses` and the expense currency editable
  on archived costs.
- `ServiceMoveForm.save()` sets "flat rate" without `override(PDF_LANGUAGE)`.
- Deleting the invoice in preparation of a recurring invoice with
  `create_project` leaves an empty open project.
- `BudgetTransfer.to_project` accepts closed projects (only the
  autocomplete limits them).
- Services without offer releasing a budget retainer default to "as
  offered".
- `amount_help_text()` ignores credits for fixed amount invoices.
- A vacation changed into a working time correction isn't announced in the
  absence changes mail.
- `?replaces=` of the absence form doesn't check that the replaced absence
  is a sickness absence of the same user.
- Timestamps accept times in the future, the API ±1440 minutes.
- Users without employments get no `weeks-outside-employment` warning but
  zero capacity.
- Web forms restrict user fields' choices, not their querysets, to active
  users; creating organizations through the API accepts inactive primary
  contacts (undocumented).
- Break history is visible to everyone (`tools/history.py`).
- `Campaign.statistics` divides future-dated invoices by hours up to today.

## Round 10 (2026-11-29)

Four agents (money lifecycle, reports, time, contacts/deals/API). The
verified bugs and the decisions below have been implemented (the commits
after "Verification: Findings of the tenth round", up to wb 0.63.0).

### Decided

- Users who left are rejected as primary contacts of organizations and for
  logging (API and web forms by their queryset, not only their choices);
  people's primary contacts may still be users who left.
- Budget transfers to closed projects are rejected.
- Timestamps in the future stay possible (`wb timestamps stop +15`); who
  creates them lives with the consequences. The hours prefill stays as it
  is, it's a helper: working through midnight is allowed in exceptional
  cases, the 12 hours maximum handles the standard case.
- Breaks stay visible to everyone.
- The fixed amount form's "invoiced so far" leaves out credits (like
  round 5): a credit means the customer doesn't pay that amount.
- Services releasing a budget retainer default to the logbook.
- Closing a project whose only invoices are down payments (prepayments)
  doesn't warn about unapplied down payments.
- Deleting the invoice in preparation of a recurring invoice with
  `create_project` warns about the empty project left behind.
- Budget alerts of owners who left go to the active project owner, else to
  `CONTROLLING`, like needs action.
- Payments aren't assigned to credits.
- The notes API's object filters stay combined with OR (documented): a
  note is on one object, AND would never match.
- Left alone: invoices dated later in the month in progress count in its
  gross margin (documented).

### Risks, settled in round 11

Checked by the agents of round 11 and fixed or decided there.

- Recurring invoices don't copy a tax rate, every invoice gets today's
  default rate (matters when the rate changes, also for backlogs).
- Partial payments mark invoices as paid without a warning; dunning
  letters ignore credits on the same project.
- Projects can join campaigns of other customers.
- `LoggedHoursForm` / `BreakForm` with `?timestamp=` re-link timestamps
  already linked to other entries.
- `Absence.days` has `max_digits=4` (at most 99.99 days).
- `POST /api/notes/` and postponing reminders have no `dry_run`.
- `deal_delete` catches `ProtectedError` instead of using
  `check_allow_delete()`.
- The Brevo upload only catches `HTTPError` (never raised without
  `raise_for_status()`), only syncs inserted people and email addresses.
- Histories of planned work, milestones and external work don't require
  `PLANNING`; expense reports are open to everyone.
- Open items: sent invoices without due date (old data) would crash
  `_open_items_chart`; `employment_percentages()` stops at the current
  year (squeeze periods reaching into next year).

## Round 11 (2026-11-29)

Four agents with new splits (sales end to end, invoices and payments, time
and capacity, permissions/API/CLI/contacts). The verified bugs and the
decisions below have been implemented (the commits after "Verification:
Findings of the eleventh round", up to wb 0.64.0).

### Decided

- Absences may have up to 999.99 days (they don't span calendar years).
- Recurring invoices get the tax rate of their invoice date.
- Payments differing from the invoice total warn; one payment per invoice
  stays the rule.
- Dunning letters don't net credits (rare, handled by bookkeeping).
- Projects joining a campaign of another customer warn.
- Only the owner and `BOOKKEEPING` change or close expense reports.
- Brevo only receives new people and email addresses.
- Service groups stay in the project offers PDFs.
- Offers switched between declined and accepted keep their closing date.
- Re-accepting a reopened deal shows its last closing date as a hint.
- Changing an accepted deal's closing preselects offers put back into
  preparation as before, the form notes it.
- Archived value types with a weekly target count in the targets
  (documented: remove the target when archiving).

### Risks, done

Fixed: empty exchange rates aren't stored; PostFinance payments with the
same notice on one day stay apart (the first keeps its reference, so
re-imports stay idempotent), malformed amounts skip their row; invoice
codes are unique (invoices, projects and offers; the duplicates from
before Workbench, 223 projects of the 2008 import and 33 offers up to
2018, got letters in the order they were created: 2008-0001a,
2008-0001b); auto dunning counts weekdays; down
payment lines don't show the owner; the home currency is listed once in
expense reports; histories are only filtered by visible relations; "Enter
hours" uses the working time per day (not checked in a browser: the
frontend bundle wasn't built); late logging into past years warns
(`past-years-hours`); copies warn about budget retainers; closing dates
before the offered date warn (`closed-before-offered`, offers and deals);
accepting or declining again without a date warns (`last-closed`).

Dismissed: the batch assignment of credit entries rebuilds its choices
when posted (only simultaneous requests can collide, the one-to-one
constraint catches them); the API routes without `ignore_warnings` use
forms without warnings (replacing an offer creates its services anew,
`work-completed` is about attaching existing ones).

## Round 12 (2026-11-29)

Four agents on what earlier rounds covered least: the nightly tasks and
mails, PDFs and exports, history and the migrations not deployed yet
(tested on a copy of the database), views/permissions/JavaScript (a
spider over all URLs with malformed parameters). Fixed so far: planning
changes without a user crashed the Monday mail and all tasks after it
(tasks are isolated now), changes on Mondays were mailed twice, dunning
letters and the individual AWT warning in the wrong language, the
unsent projections reminder's cutoffs, the offers PDF's total label, the
Gantt chart without planned work, the cost XLSX's invoiced amounts,
absences changed into corrections in histories, the planning histories
and the project statistics without their features, needs action of
everyone, assigning service types around the service form, malformed
IDs, the migrations' speed (0039), language (contacts 0031) and offer
history noise. CI also runs nightly just after midnight in Zurich. The
decisions below have been implemented too.

### Decided

- QR bills use structured debtor addresses (SIX, since November 2025).
- PDFs of cancelled invoices show their down payment deduction as sent.
- The debtors export keeps listing all cancelled invoices.
- The expense report PDF stays as it is, with totals per currency:
  expenses in a foreign currency may be reimbursed in that currency
  directly.
- Dunning letters stay without a total row.
- The work anniversaries mail goes to personnel administration.
- Mails to colleagues are in their language (budget alert, unsent
  projections reminder, planning changes mail get translated bodies);
  mails and documents to customers in the PDF language.
- The notes digest leaves out notes on objects of owners who left (needs
  action covers those).
- A deferred unique constraint can make two offers created at the same
  time on one project fail at commit (500) instead of sharing a code.

### Risks, settled in round 13

Checked in round 13 and fixed or decided there: the timer's breaks across
midnight and time input, recurring invoices overdue at once, mails without
bookkeeping, `pdf_response()`, the vCard export, the logged hours XLSX;
dismissed: the debtors ZIP (one entry per invoice), `Deal.last_closed()`
(only deals reopened for more than 3 years lose the hint).

## Round 13 (2026-11-29)

Four agents (round 12's open risks, money in and out, project timelines
through the reports, user lifecycles/planning/contacts/API). The timeline
through all reports (down payment, invoice from the offer, surplus, credit,
accruals at every month end) found no inconsistencies. Fixed: PDF errors in
the PDF language (`pdf_response()` is a context manager now), the logged
hours XLSX's two "total" columns, QR bills assuming Switzerland for unknown
country prefixes, the proposed mail asking to pay credits, the planning
import deleting milestones it updates, a stale line in `docs/metrics.md`.

### Decided

Implemented in the commits after "Verification: Findings of the
thirteenth round", up to wb 0.65.0.

- Mails of owners who left fall back to the admins when nobody has
  bookkeeping; the admins are reminded on Mondays to give someone
  bookkeeping while people who left still own open things.
- The timer refuses breaks across midnight (an alert, the break stays;
  its form opens on the start's day, the end defaults to now); its time
  input reads decimals as hours and rejects negative values.
- Recurring invoices sent or marked as sent automatically on day 15 or
  later warn that they'd be overdue at once (`recurring-invoice-overdue`,
  only when changing these settings); dates stay as they are (the 15 days
  are hard-coded).
- Leaving "paid" with an assigned payment warns (`has-payment`).
- Cancelled invoices get no QR bill.
- The people vCard export has no limit.
- Planned work in or after its milestone's week is the coded warning
  `weeks-after-milestone` in the API too.
- Reopening projects and reactivating sites unarchives their contacts.
- ZKB rows with an empty reference get one derived from the row.
- User text in PDFs is escaped.

### Decided, no change

- No warning for payment dates before the invoice date, nor for invoices
  going from preparation straight to paid.
- The notes digest only covers yesterday, the Brevo upload window stays.
- `Deal.last_closed()` / `Offer.last_closed()` lose their hint after audit
  pruning (3/5 years): negligible.
- The expense report PDF stays in the PDF language.

### Open questions

- Budget transfers are ignored by the budget statistics' delta: the source
  keeps an accrual (invoiced more than worked) until it's closed, the target
  shows work not invoiced (also in cash data) which will never be invoiced.
  The statistics answer whether invoices should be sent, squeeze whether
  the work was profitable; to be thought through.
- Copied offers don't take over the deal links: with the original declined
  and the copy accepted, the copy counts as "offer without deal" next to
  the deal (counted twice) until someone links it. Revisited in isolation:
  https://github.com/matthiask/workbench/issues/152

### Risks, settled

Investigated after the round. Fixed: the projected vs. invoiced chart
steps on days with logged third party costs too (its end matches the
profitability's "Invoiced") and labels decreases without "+"; bookkeeping
creates expense reports for others and for people who left; active sites
of people who left have the problem "Owner has left"; members who left
with planned work in the range get capacity rows in the team planning and
the planning export API.

Decided:

- The budget statistics' "No invoices" filter finds projects to invoice
  now (a task, not a look back): other cutoff dates are rejected, closed
  projects stay possible.
- The Hochrechnung's "Planned" stays pessimistic, net of today's accruals
  (documented): Workbench rather underestimates, like the bookkeeping.
- ZKB collective credits stay one entry: none in the data so far, and the
  details have no reference; bookkeeping marks the invoices paid by hand.

Open:

- Budget retainers: services without offer releasing a retainer count
  their hours as accepted, their third party costs only once logged, so
  the offered gross margin is too high until then (retainer 20,000,
  released service with 3,000 third party costs: 20,000 instead of
  17,000). Options: offered third party costs = max(the retainer's, the
  released services') plus other accepted offers', or the released ones
  on top. Partly released retainers also make the project page warn that
  the projections exceed the budgeted work and costs (the services' gross
  margin leaves out the unreleased part of the retainer).
