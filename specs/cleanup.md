# Clean-up

Recommendations for keeping Workbench's data in order, each with the action
which settles it, on one page per person instead of an ever longer "needs
action" card. Replaces the to-dos which controlling writes by hand
(«Geplante Umsätze eintragen», «Könnten diese Projekte geschlossen werden?»,
«Planung und Offertstatus nachführen?»).

## Page

- `/cleanup/?user=<id>`, `-1` for oneself, `0` for "People who left"
  (what nobody else takes care of: their deals, offers, invoices in
  preparation (e.g. of their recurring invoices) and overdue invoices
  without open project or on open projects of people who left nobody
  active worked on during the last 30 days,
  recurring invoices and old projects), everyone if empty (the default);
  the selector groups the users like the other user filters.
- Recommendations are grouped by kind, each with its object, a short reason
  with the figures behind it and its actions: buttons opening the dialog
  which settles it (set an offer's or deal's status, add a projected
  invoice, close the project, …) or a link where no dialog exists.
- Everyone may look at everyone's recommendations; kinds are filtered by
  the features of the viewer and of the owner, as before.
- The dashboard shows a badge "N clean-up actions" linking to the page
  instead of the needs action card; `/needs-action/` (everyone's needs
  action) goes away and redirects to the page.

- Mondays everyone with recommendations gets them by mail, linking to
  their page (old projects have their own Monday mail and are left out).

## Kinds

Moved from needs action (unchanged rules):

- Provisional planned work in the next four weeks: for the planned person,
  the creator and the project owner (people affected see it, not only
  project managers).
- Deals to decide, deals of closed projects: set the status.
- Offers to decide (sent or in preparation): set the status.
- Invoices in preparation (send) and overdue invoices (paid, postpone
  reminders).
- Recurring invoices of people who left, unconfirmed paid leave
  (personnel administration).
- Old projects (60 days without hours and costs, and some hours not invoiced,
  `Project.objects.old_projects()`, internal projects included): close.
  Only on the page, the closing task (`closing.py`) mails those it closes
  after 120 days without activity (decided 2026-12-14).

New:

- **Work started, offer not accepted**: hours logged on services of an
  offer which is still sent or in preparation. Action: accept the offer. (Done; also offers of listed deals, the
  offers section leaves them out.)
- **Projected invoices missing or too low**: open orders with logged hours
  whose projected invoices are lower than the accepted offers' gross margin
  (or than the logged services' value without accepted offers), or which
  have none. Action: add a projected invoice.
- **Projected invoices overdue**: projections of past months not reached by
  invoices. Action: create the invoice, or edit the projection. (Done, both from
  500, the missing part is the cash data's "not in planned invoicing" per
  project. Projects without accepted offers aren't checked: the down
  payment check covers those without invoices.)
- **Down payment missing**: open orders with an accepted offer or logged
  hours and no invoice yet. Without written agreements a paid down payment
  invoice is often the order, so this comes right at the start. Action:
  create a down payment invoice. (Done; listed first. In the snapshot about 20
  projects, so no age limit.)
- **Ready to close**: open projects without hours or costs for three weeks (or never
  logged on and older than three weeks), no planned work ahead, all
  projected invoices and all accepted, logged work invoiced (not for
  internal projects), no invoices in preparation. Action: close the
  project. Faster than the old projects rule, which stays. (Done; also no
  offers sent or in preparation, they're decided first. Logged work not
  invoiced up to 100 doesn't count. Accepted offers not invoiced and down
  payments not applied and not worked off keep projects open; internal
  projects after six weeks, decided 2026-12-11. Open deals with their
  decision ahead keep projects open, like when closing old projects.)
- **Order without hours budget**: orders with hours on services without
  service hours and outside of offers: they count as overdrawn hours in
  the key figures. Action: edit the service (add hours) or make the project
  a maintenance project. (Done as orders with hours and no budgeted
  service with hours or costs: add a service, or make it internal if it's
  acquisition.)
- **Maintenance not invoiced** (added): maintenance doesn't need a down
  payment, but shouldn't have uninvoiced entries older than 90 days
  (with at least 500 of logged work not invoiced). Action: create a
  services invoice.
- **Reminder without address**: overdue invoices whose contact has no email
  address, so reminders can't be sent. Action: edit the contact. (Done,
  also without contact; the customer's accounts payable and general
  addresses count, like in the reminder form.)

Not here: payments which don't match (bookkeeping's job).

## Later: flags for internal types

Projects are opened during acquisition and hours logged there; they
should be internal projects of the outreach type, not orders. Internal
types have `is_outreach` already (the clean-up names that type); they
might get a kind instead (outreach, internal, other), so that checks and
reports don't rely on the order of the types for the rest.

## Offer status

Offers get a status dialog like deals and invoices (accept, decline,
discard, back to preparation) without opening the offer form: the offer
form's rules and warnings apply (planned work of declined offers, deals,
closing dates), services and texts stay untouched.
