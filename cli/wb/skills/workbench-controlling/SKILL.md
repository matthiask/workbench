---
name: workbench-controlling
description: Summarize the financial state of the agency from Workbench reports using the `wb` CLI, e.g. a monthly controlling summary for the team. Use when the user asks about key figures, gross margin, open invoices, cash flow, accruals, project budgets or utilization in Workbench, or wants a controlling report.
---

# Controlling summaries from Workbench reports

The `wb` CLI talks to Workbench (see `wb --help`). Most reports require the
controlling feature. Reading is enough: `wb login URL --read`. If a report
answers 403, the user lacks the feature; say so and leave that part out.

Ask which month or period the summary is about and who reads it (the
management, the whole team). Default to the last month.

## 1. Collect the figures

Use `--json` for exact numbers, the tables for a quick look:

    wb reports key-data --month 2026-09 --json        # Gross margin, green hours, deals, open invoices
    wb reports cash-data --json                       # Open and overdue invoices, planned invoicing, accruals
    wb reports budget --json                          # Logged work vs. offers and invoices per project
    wb reports projected-gross-margin --json          # Planned invoicing per month
    wb reports third-party-costs --json               # Costs paid for customers, not invoiced yet
    wb reports hours-per-type --period 2026-09 --json # External vs. internal hours per person
    wb reports green-hours --period 2026-09 --json    # Hours within budgets
    wb invoices reminders --json                      # Invoices to remind customers of
    wb deals stats --period 2026-09 --json            # Deals won and lost

Periods are years (`2026`), months (`2026-09`), quarters (`2026-Q3`) or
relative (`last-month`, `this-quarter`).

For details behind a figure, filter logged hours and costs on the server
(`--customer`, `--project`, `--offer`, `--rendered-by`, `--period`). Write
large results to a file and sum them with a tool rather than reading them:

    wb hours search --rendered-by <short name> --period 2026 --limit 10000 --csv > <scratchpad>/hours.csv

Each row has the project with its customer (`project.customer.name`), the
service and its offer (`offer_id`); the total is in the table footer or in
`total_hours` of `--json`.

For overdue invoices, look at their notes: customers' payment promises or
disputes change how an open invoice should be described.

    wb notes search --invoice <invoice_id>

## 2. Read the figures correctly

- Amounts are excl. tax unless a field says `incl_tax`. Gross margin is
  revenue minus third party costs, not profit.
- In cash data, `accepted_offers_not_invoiced.total_excl_tax` is revenue, but
  `not_in_planned_invoicing_excl_tax` and planned invoicing are gross margin.
  Never subtract gross margin from revenue.
- Planned invoicing, accepted offers and work which hasn't been invoiced are
  only available for the current week.
- In the budget report, `delta` is the logbook minus the invoiced amount
  minus `transferred`; a positive one is work which hasn't been invoiced
  yet, a negative one accruals. Offered amounts only count for open projects.
- Budget transfers move budget invoiced on one project to the project doing
  the work (or reserve it), the hours don't move. "Sold" and the gross margin
  include all of them. The delta (`transferred`, in minus out) only counts
  transfers with a target project, created on or before the cutoff date: the
  target counts them as invoiced, the source as not invoiced; reserved budget
  stays an accrual on the source until a target is named. "Invoiced" itself
  stays without transfers. `wb projects show <project>` shows them and their
  net effect (`budget_adjustment` in `--json`).
- Profitability estimates should rather underestimate than overestimate.

## 3. Write the summary

Lead with the three or four things which need attention, then the figures:

- Gross margin of the period compared to the previous months and the
  projection, full-time equivalents and green hours.
- Liquidity: open and overdue invoices, invoices to remind, planned invoicing
  of the next months.
- Projects needing attention: large positive deltas (work not invoiced),
  projects over their offers, third party costs not passed on.
- Sales: deals won and lost, the funnel.
- Hours per person only if the user asked for it.

Link projects, invoices and deals with the URLs from the JSON. Don't change
anything in Workbench while preparing a summary.

## Payment reminders

`wb` doesn't send anything to customers. List the overdue invoices with
`wb invoices reminders`, check their notes (`wb notes search --invoice
<invoice_id>`) and mention payment promises or disputes. The dunning
letters are sent and recorded in the web interface; `wb invoices
postpone-reminders` leaves an invoice out while a question is being
clarified.

## Changing invoices

Only when asked, e.g. to mark a payment or to hand invoices over to someone
else; try with `--dry-run` first. Warnings are errors with a code, ignore
one with `--ignore-warning CODE` only after telling the user what it says.

    wb invoices update <id> --status paid --closed-on 2026-11-20 --payment-notice "Bank transfer"
    wb invoices update <id> --owned-by <short name>
    wb invoices delete <id>    # Only invoices in preparation, sent ones are canceled

`--status sent` only records the status; invoices are sent from the web
interface.
