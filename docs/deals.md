# Deals

Deals are the sales pipeline: what might become an order, how likely and
when it's decided. They need access to deals.

## Creating a deal

"Deals" → "+ Deal", or "New" → "Deal" on an organization, a person or a
project.

- **Customer** and **contact** (the customer's person); the **owner** is
  who's responsible for the deal, you by default.
- **Project**: the project the deal sells work on, if there is one. A
  project can have several deals, a deal belongs to one project at most.
  Internal projects can't have deals (nor can projects of deals become
  internal); a project of another customer
  needs a confirmation (e.g. an agency and its client).
- **Probability**: low, normal or high. High needs the expected
  decision date.
- **Decision expected on**, with shortcuts for one week to three months.
- **Value**: an amount per value type (e.g. per kind of work); the
  deal's value is their sum. Enter gross margin, without third party
  costs: reports compare it with the gross margin of offers.
- **Driving force**: who contributes, normally or as main driving force.
  The owner always contributes. The accepted deals report
  splits won values by these contributions.

## The pipeline

The deals list shows open deals grouped by probability and expected
decision: high in the next 4 weeks (overdue ones included), in the next
12 weeks, later, then normal and low probability, each with its sum.
Filter by contributor to see your deals. A deal's badge turns orange
when its decision is overdue or when it has been open for long. The start
page lists open deals you contribute to, their offers aren't listed
again. Deals whose decision is expected in more than four weeks only
appear there once it's closer. Open deals whose project is closed are listed on their own:
nothing closes the deal then; decide whether it was won or lost. Closing
a project declines its open deals.

## Deals and offers

The deal page compares the accepted offers of its project (gross margin,
without third party costs) with the deals selling it: the accepted ones
and the deal itself. The accepted deals report counts a project's
accepted offers where they exceed its accepted deals, so a deal
value which is too low shows up there; the deal page counts them the same
way. Offers with a negative gross margin (e.g. credits) count nothing:
they don't take back what earlier offers counted. While a project has an open deal,
its accepted offers wait for it; accepting such an offer warns, and so
does linking a deal to a project whose accepted offers or invoiced
maintenance count on their own (they leave their months, also past
ones), reopening or accepting a declined deal of such a project, and
moving an open or accepted deal off a project, declining an open
(also by closing the project by hand) or an accepted deal or deleting it when its offers then
count on their own (they enter
their months). Accepting the first offer of a maintenance project without
deal warns as well: the invoiced maintenance leaves its months, also past
ones, and the offer counts instead. The project shows its deals in its header.

Until December 2026, deals were linked to offers and projects instead.
These links were turned into the deal's project; deals linked to several
projects were split into one deal per project, their values divided by
the accepted offers.

## Closing a deal

The status buttons show the deal's status. **Accepted** closes the deal
with the award of contract, **Declined** with the reason for losing, both
on a date and with an optional notice. Offers keep their status: accept
or decline them on their own.

On closed deals, the button of their status changes the date, type and
notice without reopening, **Open** reopens them. Changing a deal from
accepted to declined or back is dated today unless you enter another
date; declining an accepted deal warns, it leaves the accepted deals of
its month, also in past months. Reopening a deal clears its closing date,
type and notice; closing it again offers its last closing date. Deleting
an accepted deal warns: the reports count it, also in past months. Delete
only duplicates. Reopening an accepted deal warns too: until it's closed
again, it doesn't count, also in past months. Changing the values, the
contributions, the owner or the project of an accepted deal warns as
well, the reports' past months change.
