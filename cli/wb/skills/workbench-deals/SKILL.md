---
name: workbench-deals
description: Keep the Workbench sales pipeline up to date with the `wb` CLI. Use when the user wants to review, update, clean up, close, win or lose deals, update probabilities or expected decision dates, set the project of a deal, compare deals with the accepted offers of their project, create deals for accepted or offered offers and maintenance without deal (so that their values count by value type and the funnel shows them), or asks about the state of the pipeline or of a deal in Workbench.
---

# Keeping the Workbench sales pipeline up to date

The `wb` CLI talks to Workbench (see `wb --help`); deals require the deals
feature. If `wb` isn't installed or configured, tell the user to run
`uv tool install "git+https://github.com/matthiask/workbench#subdirectory=cli"`
and `wb login URL --write`. Only looking at deals works with `--read` too; if
`wb` answers that the token only allows reading, ask the user to log in with
`--write` instead of working around it.

If a `wb` command which changes something fails (timeout, connection
error, server error), check with `show` or `search` whether it was saved
before running it again: `wb` has retried it already, a new command could
do it twice.

## 1. Look at the pipeline

    wb deals search                          # Open deals, earliest decision first
    wb deals search --owned-by <short name>
    wb deals search --status accepted --project <project_id>
    wb deals search --period this-month      # Decision expected (or closed) this month
    wb deals show <deal_id>
    wb notes search --deal <deal_id>         # What happened so far

Point out what looks stale:

- Open deals whose expected decision is in the past.
- High probability deals without an expected decision date.
- Deals without notes for a long time, deals whose values are missing.

Summarize per owner and ask the user what they know about each deal. Don't
guess outcomes, probabilities or dates; the user or the deal's owner knows.

## 2. Update deals

Change only what the user told you, one command per deal, first with
`--dry-run`:

    wb deals update <deal_id> --probability high --decision-expected-on 2026-12-15 --dry-run
    wb deals update <deal_id> --value Design=6000 --value Hosting= --dry-run

- `--value TYPE=AMOUNT` sets the value of a value type, `TYPE=` removes it.
  `wb deals value-types` lists the value types, `wb deals attributes` the
  attribute groups and attributes `--attribute GROUP=ATTRIBUTE` takes.
- High probability requires an expected decision date.
- Contributions say who won the deal: the accepted deals report (`wb deals
  stats`) splits a deal's value between its contributors by weight (100 main
  driving force, 50 contributing force). `wb deals show` lists them;
  `--contribution ab=100 --contribution cd=50` sets them, `cd=0` removes
  one. The owner always contributes; a new owner (`--owned-by`) takes over
  the old owner's contribution unless you change either of them in the same
  command. Ask the user who contributed when a deal is won or changes hands.
- Changing the values, contributions, owner or project of an accepted deal
  warns (`deal-accepted`): past months of the report change. Only correct them
  when the user asks, then add `--ignore-warning deal-accepted`.
- Add what you learned as a note so others see it:
  `wb notes create --deal <deal_id> --title "<title>" --description "<text>"`.
  The deal's owner finds it in the daily notes digest mail (no mail of its
  own), mention that to the user.

## 3. Deals and projects

A deal belongs to one project at most, the project it sells work on; a
project can have several deals. Set it when the deal is created or once the
project exists, by ID or code:

    wb deals update <deal_id> --project <project> --dry-run
    wb deals update <deal_id> --project "" --dry-run    # Removes it

- Ask the user which project a deal belongs to when the customer has
  several; never pick one on your own.
- Internal projects are refused. A project of another customer (agencies
  and their clients, departments of the same city) warns; add
  `--ignore-warning other-customer` only after the user confirmed it.
- Changing the project of an accepted deal warns (`deal-accepted`), see
  above.
- A project whose accepted offers or invoiced maintenance count on their own
  in the report warns (`counted-on-own`): linked, they count with the deal
  instead and leave their months, also past ones. Reopening or accepting a
  declined deal of such a project warns the same way, and so does moving
  an open deal off a project whose offers then count on their own (they
  enter their months). Tell the user which months change and add
  `--ignore-warning counted-on-own` once they confirmed it.

### What the accepted deals report counts

The report (`wb deals stats`) counts a project's accepted
offers where their gross margin (`total_excl_tax` less the third party costs
of their non-optional services) exceeds the values of the project's accepted
deals, all of them, in the month of the offer which goes over. Offers of
projects without deal count in full. While a project has an open deal, its
accepted offers wait for it: accepting such an offer warns (`open-deal`),
pass `--ignore-warning open-deal` only after the user confirmed it, and
remind them to close the deal. In `wb deals stats --json`,
`offers_without_deal` lists these offers with `won` (what counts) and
`beyond_deals` (the project has accepted deals).

So a deal whose value is lower than the accepted offers of its project
shows up as offers beyond the deals; the deal page in Workbench compares
them, `wb offers search --project <project_id> --status accepted --json` lists
the offers. Point out the large differences in reviews, but
change deal values only when the user says so: the difference may well be a
follow-up order, which is won business of its own.

### Maintenance without deal

The report also counts what was invoiced on maintenance projects without
accepted offer and without deal (neither the deal's project nor an old
link), credited to the project owner. Catch-all deals summing up such work
for the statistics aren't needed anymore; don't create new ones. A deal
which sells maintenance or a mandate without offer gets the project, so
that its invoices aren't counted a second time, **in all periods**: for
the rare project running for several years, that also removes its earlier
invoices from the report. Point those out and leave them alone unless the
user decides otherwise.

## 4. Deals for everything that's going on

The accepted deals report counts offers and maintenance without deal, but
only in their sum: they have no value type, so the targets per value type
(e.g. programming) don't see them. The funnel only sees open deals. When the
user wants the pipeline to show all the work, sold or about to be, create
the missing deals from what Workbench already knows. Each deal gets the
project it's made from.

### Values by value type

Deal values are gross margin: an offer's services without their third party
costs, after the discount (spread over the services in proportion). Split
them by value type using the services' `service_type` (`wb offers show
<offer> --json`), or their `effort_type` when the rate deviates from the
service type's and `service_type` is empty. Propose a mapping from service types to `wb deals
value-types` once, e.g. programming services to programming and project
management to the value type of the work it manages, let the user correct
it, then use it for the whole session. Consulting, concepts and project
management usually follow the project: web consulting when it includes
programming, communication consulting otherwise. Flat rate services and
services without effort type are assigned by their titles (a "Paketpreis
Website" is programming and web consulting, half each unless the hours say
otherwise). Services which fit no value type are the user's
call; never drop them silently.

### Attributes and contributions

Required attributes (`wb deals attributes`) come from the customer's earlier
deals (`wb deals search --customer <id> --status accepted`, same industry;
the source of follow-up orders is usually existing customers). Ask when the
customer has no earlier deals. The offer's or project's owner owns the deal;
ask who takes over for owners who left, and who else contributed only when
the user wants to.

### Accepted offers without deal

    wb offers search --status accepted --without-deal --period <period> --json

First check each offer against the deals of the customer, accepted and open
(`wb deals search --customer <id> --status accepted --since <period start>`;
`--since` only: mandates close at the start of their period, e.g. on
2027-01-01, and may already have their deal): a deal without project which
sells the offer's work gets the project (section 3), not a new deal. For the
rest, one deal per project:

    wb deals create --title "<offer title>" --customer <id> --contact <person_id> \
      --project <project> --owned-by <owner> --probability high \
      --decision-expected-on <closed_on> --value "<type>=<amount>" ... \
      --attribute "<group>=<attribute>" ... --description "Created from offer <code>" --dry-run
    wb deals close <deal_id> accepted --closing-type "<type>" --closed-on <offer closed_on> --dry-run

The contact is usually the project's contact. Without one, creating the deal
warns (`no-contact`); pass `--ignore-warning no-contact` only after the user
confirmed that the deal has no contact. Say in the summary that the offer's
value moves to the deal's month if their dates differ.
The closing date is about when the work can start: usually the offer's
closing date, but mandates and maintenance for a period (a year, a quarter,
"… 2027") are closed on the start of that period, even when the offer was
accepted earlier, and open ones expect the decision then. Follow-up orders are mostly direct requests without competition;
ask when unsure.

### Maintenance without deal

    wb deals stats --period <period> --json     # maintenance_without_deal
    wb projected-invoices search --period <period> --json

The stats find what was invoiced; the planned invoicing also finds what's
expected. Before creating a deal, also search the deals by title (`wb deals
search "Wartung 2026" --status accepted`): earlier deals for the same
maintenance may be filed under a slightly different customer or belong to
other projects of it. Its projects which are maintenance (`wb projects show
<id> --json`: `type`) and have no accepted or offered offer (`offers`) nor a
deal (`deals`) are candidates too, before anything is invoiced. Planned invoicing is
gross margin already, like deal values.

Most maintenance projects are yearly mandates ("… 2027") and get one deal
for what they're expected to bring in that year, with the project. A
project's invoices count with its deal only, **in all periods** (section 3).

The value is the project's planned invoicing for the period (`wb
projected-invoices search --project <id> --period <period>`), which is
already a conservative estimate; without any, what was invoiced in the
previous period, rounded down. Don't correct
it upwards later unless the difference is large. Split it by value type
by who did the work: the hours logged on the projects (`wb hours search
--project <id>`) by the `value_type` of each person's specialist field
(`wb users search --json`, `--include-inactive` for people who left); hours of
people without one (e.g. interns) are left out of the split. Maintenance deals are
closed on the start of their period (`--closed-on 2026-01-01` for 2026), not
on the first invoice; mandates sold before the period starts are open deals
with high probability and the period's start as decision date, accepted
when the period starts, with that date. A deal belongs to one project, so a
customer with several maintenance projects in a year gets one deal per
project; leave customers with only a few thousand francs a year as
maintenance without deal.

Recurring invoices are mostly third party costs passed on (hosting,
licenses) and have little gross margin: ignore them unless their margin is
significant, then treat them like maintenance.

### Offered offers without deal

    wb offers search --status offered --without-deal --json

Offers sent long ago whose validity has expired belong to their owners for
declining, not into the funnel: list them separately. Several offers of a
project sent together (areas, quarters of a mandate) make one deal. Compare the
others with all deals of the customer by title and amount, the open ones and
the accepted ones of the last year: the owner may have created the deal
before the offer, then that deal gets the offer's project. Only the rest get
new open deals with the project, so the funnel sees them: probability and
decision date from the user, or normal and the offer's `valid_until` as a
proposal. Deals and offers are closed separately: look for open deals whose
project's offers are all settled and close them like the offers.

### Present before creating

List the proposed deals in a table (customer, title, project, owner, values
per value type, attributes, closing date) and create them only
after the user approved the list, one `--dry-run` per command first. Deals
created this way are visible to everyone like any other deal, and count in
the outreach report of their contributors; mention that.

## 5. Close deals

Closing works like in Workbench; the offers keep their status, accept or
decline them on their own (`wb offers update`). Closing a project declines
its open deals.

    wb deals close <deal_id> accepted --closing-type "<award of contract>" --dry-run
    wb deals close <deal_id> declined --closing-type "<reason>" --notice "<why>" --dry-run
    wb deals reopen <deal_id>

- `wb deals closing-types` lists the closing types; ask the user which one
  applies, especially the reason for losing.

## Rules

- Deleting deals (`wb deals delete <deal> --dry-run`) is only for duplicates
  and mistakes, and only after the user confirmed each one: deals which were
  lost are declined, so that the reports keep them.

- Run every change with `--dry-run` first, show the user what changes and
  only run it without `--dry-run` after their explicit approval.
- Never close, decline or reopen deals on your own, and never invent values,
  probabilities, dates or reasons. Values derived from offers, invoices and
  the planned invoicing (section 4) are proposals the user approves.
- `wb deals stats --period last-month` and `wb deals history --period
  this-week` show what was won, lost and changed, e.g. for a weekly review.
