# Reports

The "Reports" menu shows the reports you have access to. Most figures
are estimates which rather underestimate: when in doubt, Workbench
counts hours and leaves out money.

[Metrics](metrics.md) explains how each report and key figure is
computed: which records count, which fields and dates.

## Reading the figures

- **Hours and hours for invoicing**: everything about time (working
  time, planning, budgets in hours, green hours) uses the hours worked.
  Everything about value (logged work, invoicing) uses the hours for
  invoicing where they're filled in.
- **Offered and logged**: budgets count offers in preparation and
  offered ones too; "sold" and "accepted offers total" only count
  accepted offers.
- **Closed projects**: offered amounts no longer count, invoiced amounts
  and logged hours are what remains.
- **Gross margin** is revenue without third party costs. Third party
  costs are deducted once, the larger of invoiced and logged.
- Cancelled invoices never count.

## Keeping the figures right

Every report is only as good as what is entered:

- Log hours promptly and on the right service, also beyond its budget:
  hours logged elsewhere make budgets and profitability look better than
  they are.
- Every service needs a rate: hours on services without rate are worth
  nothing in the reports about logged work.
- Keep the status of offers current: forgotten offers in preparation
  inflate budgets.
- Enter projected invoices and close finished projects: open projects
  distort accruals and profitability.
- Enter absences: they lower the capacity in planning.

## Working time

- **Annual working time** and the **absence calendar**: see [Absences and
  working time](absences.md).

## Controlling

- **Key data**: revenue per month over the last years, corrected for
  third party costs and accruals, full-time equivalents, a projection of
  the current year and the split of the hours. Last month is final once
  the nightly tasks of the new month have run. Accruals make work count
  when it's done, not when it's invoiced: a down payment of 10'000 in
  March without work yet earns nothing in March, 6'000 of work in April
  without invoice earn 6'000 in April. Without them, March would look
  like a record and April like a slump.
- **Project budget statistics**: per project what was sold, the logged
  work valued at the services' rates, what was invoiced and the
  difference: work not invoiced yet, or invoiced ahead (accruals). Hours
  on services whose rate is undefined aren't valued and are listed separately.
  Budget transfers count as invoiced on the project which does the work
  as soon as their target project is named. Give the target's services
  an hourly rate, otherwise their hours are worth nothing and the
  transferred budget counts as accruals (the transfer warns). Only budget which has been
  invoiced on a project can be transferred away, and only once:
  transfers aren't chained. Cancelling, crediting or lowering invoices is
  refused while their budget is transferred away; lower or delete the
  transfer first.
- **Projected gross margin**: the planned invoicing of open projects
  which hasn't been invoiced yet, per month, as gross margin. Invoicing
  uses up the oldest projections first; those not invoiced in time stay
  in their month as overdue. Third party costs dated after the last
  invoice (of any type) count with the next invoice, not against past
  projections; those dated earlier count against them, also when logged
  later.
  The clean-up page lists overdue projections
  and accepted offers neither invoiced nor projected (from 500).
- **Playing bank**: per project the third party costs offered, logged
  and invoiced; a positive difference is money advanced and not passed
  on yet.
- **Open items list**: invoices sent and not paid on a date, with what's
  due when.

## Logbook

- **Hours per customer**: hours per customer and person in a period.
  Like planning vs logbook, it counts the worked hours; the "Hours" menu
  next to the heading switches to the hours for invoicing.
- **Hours per type**: per person external and internal hours against
  the target shares. The total row weighs everybody's target shares with
  their hours: the shares if everyone reached their own. It goes back ten years at most: the internal types
  of people who left are deleted then.
- **Planning vs logbook**: planned and logged hours per customer;
  "allocation" is a customer's share of the logged hours divided by its
  share of the planned hours. With the hours for invoicing it compares
  the planned time with the value of the work, not with the time spent.
- **Green hours**: hours within the budget of orders, beyond it,
  maintenance and internal. The budget is the project's whole budget,
  not the period's, and it says nothing about whether the hours are
  paid.
- **Logging statistics**: how many entries, how promptly they were
  logged and days with too few breaks.

## Deals

With access to deals: **accepted deals** (won value per value type
against the targets, also of archived value types: remove the target when
archiving one; accepted offers without deal, e.g. follow-up orders,
and the invoiced work on maintenance projects without deal and without
accepted offer are added with their own columns, without third party
costs, and count towards the totals),
**declined deals** (with the reasons) and the
**deal history** (changes to deals; the person filter is who made the
change).

Deals belong to one project: a project's accepted offers count where
they exceed its accepted deals ("Offer beyond deals"), in the month of
the offer which goes over; while the project has an open deal, its offers
wait for it. Offers of projects without deal count in full.

## Projects

The tiles on a project show the logged hours against the budgeted ones
and, with access to controlling, the logged work and costs, the
budgeted work (some of it not accepted yet), the accepted offers total,
what isn't part of a services invoice yet and the total invoiced.
"Profitability" estimates the project's rate per hour: its gross margin
divided by the hours it takes, the larger of the budgeted and the logged
hours on its budgeted services plus the hours on other services. It
shows two views, everything budgeted and the accepted offers only (as if
no further offers were accepted and no work happened outside of them).
Compare it with your expected rate: below it, renegotiate, check the
scope or learn for the next offer. A **budget
alert** on the project mails its owner once when the logged work
reaches the amount set (the people with bookkeeping if the owner has
left, the admins while nobody has bookkeeping, whose mail says why);
changing the amount sets it again.
