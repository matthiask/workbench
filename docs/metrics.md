# Metrics

This document describes how the reports and key figures of Workbench are
computed: which records count, which fields and dates are used and where the
code lives. Labels are those of the English user interface.

Verified against the code in October 2026. When you change how a figure is
computed, update this document in the same commit.

Contents:

1. [Shared definitions](#shared-definitions)
2. [Financial overview](#financial-overview): key data, key data API, cash
   data API, projected gross margin, open items, third party costs
3. [Project budgets](#project-budgets): project budget statistics, project
   key figures, budget transfers, budget alerts
4. [Profitability](#profitability): squeeze, project profitability, labor costs
5. [Time and people](#time-and-people): annual working time,
   green hours, hours per customer and type, logging, planning vs. logbook,
   planning capacity, workload report
6. [Deals](#deals): accepted and declined deals, deal history
7. [Clean-up](#clean-up): the recommendations of the clean-up page
8. [Known inconsistencies](#known-inconsistencies)

## Shared definitions

### Hours and the value of logged work

- **Time** always uses `LoggedHours.hours` (utilization, productivity,
  planning, squeeze's hours and rates, budgets in hours). Squeeze splits a
  project's gross margin between people by the value of their work though.
- **Value** of logged hours uses `HOURS_FOR_INVOICING = Coalesce(hours_for_invoicing,
  hours)` (`workbench/logbook/models.py`): `hours_for_invoicing` is optional and
  says what the work is worth if that is more than the time spent.
- **Logbook value ("Logbook")** = Σ `LoggedCost.cost` + Σ `Service.effort_rate
  × HOURS_FOR_INVOICING`. Hours on services without an effort rate are not valued
  (no fallback rate) and are shown separately as hours with "Undefined rate"; a
  rate of 0.00 values them at 0. Archived entries are included.
  `workbench/reporting/utils.py:effort_cost_by_project`
- `LoggedCost.third_party_costs` ("Total incl. tax for third-party services")
  is a separate figure, never part of the logbook value. `invoice_service` is
  set once a logged cost is put on a services invoice.

### Offers, services and invoices

- **Service cost** (`ServiceBase.service_cost`, stored on save) = `cost` +
  `effort_hours × effort_rate`; `service_hours = effort_hours`.
  `workbench/services/models.py:ServiceBase.save`
- **Offer total** `total_excl_tax` = Σ `service_cost` of non-optional
  services − discount. **Invoice** `total_excl_tax` = subtotal − discount −
  applied down payments (so down payment invoices count as revenue when
  invoiced and the final invoice deducts them; applied down payments can only
  be cancelled or change their amount after the final invoice has been
  cancelled, which releases them, or while it is in preparation, which
  then deducts the new amount; likewise, the final invoice only changes
  which down payments it applies while in preparation). `total` adds VAT if
  `liable_to_vat`, rounded to 5 cents (exact halves up); the tax amount
  is `total − total_excl_tax`, so it absorbs the rounding and the printed
  lines add up.
  `workbench/tools/models.py:ModelWithTotal._calculate_total`
- **Invoiced** invoices: `Invoice.objects.invoiced()`, status SENT or PAID.
  This is the *current* status: canceled invoices never count, also not for
  past dates.
- **Outstanding on date D**: invoiced, `invoiced_on ≤ D`, `closed_on` empty
  or after D (`Invoice.objects.outstanding(on=D)`).
- `Invoice.third_party_costs` is entered by hand for statistics; on services
  invoices it is the sum of the invoiced services' third party costs. A line whose cost
  has been lowered contains at most this cost as third party costs.
- **Budgeted services** (`Service.objects.budgeted()`): not optional, and
  either without offer or on an offer which is neither declined nor a budget
  retainer. Services of offers in preparation or offered **do** count.
- **Discarded offers** (`Offer.DISCARDED`, never sent and not pursued, e.g.
  offers in preparation of projects being closed) count like declined ones
  everywhere: "declined" in this document means `Offer.NOT_PURSUED`.
- **Budget retainer** offers (`Offer.is_budget_retainer`, "is budget
  retainer") are only used for budgeting; their services don't count as budget,
  the actual services are created later, usually without offers of their own.
- **Accepted offers per project** (`accepted_offers_by_project()` in
  `workbench/reporting/utils.py`): Σ `total_excl_tax`, Σ `discount` and Σ
  `Service.third_party_costs` of the accepted offers, budget retainers
  included: retainers are released with services without offer, so they
  don't overlap with the other offers. Used by "Sold",
  the offered gross margin (squeeze, key data, cash data) and the cash data's
  accepted offers not invoiced.
- **Open projects**: `closed_on` empty. `open(on=D)`: `closed_on` empty or
  after D (the creation date doesn't matter, invoices and logged work may be
  dated before it). `external()` leaves out internal projects.
  Figures based on projects (accruals, planned invoicing, offers) leave out
  internal projects in the cash data API; open invoices always include all
  invoices.

### Gross margin and third party costs

Gross margin ("Umsatz bereinigt") is an amount excl. tax, after discounts,
without third party costs. A single document only knows its own third party
costs: `Offer.gross_margin` (`total_excl_tax` − Σ `third_party_costs` of the
non-optional services) and `Invoice.gross_margin` (`total_excl_tax` −
`third_party_costs`). Projects deduct the larger of those and the logged
third party costs instead, `workbench/reporting/squeeze.py`:

| Helper | Computes |
|---|---|
| Third party costs deducted (`third_party_costs_components(projects)`, the max in `gross_margin_components()`) | per project max(invoiced, Σ `LoggedCost.third_party_costs`), all time, with invoiced = max(Σ `Invoice.third_party_costs` of invoiced down payment invoices, Σ of the other invoiced invoices). Logged costs can't be linked to fixed amount invoices, so adding both would count them twice; final invoices repeat the third party costs of down payments, which may also be the only invoices (recurring invoices). `third_party_costs_components()` returns invoiced and logged separately. |
| `gross_margin_components(projects, invoiced_until=None)` | `offered` = total − max(third party costs of the non-optional services of the accepted offers, logged third party costs) per project (see `accepted_offers_by_project()`; 0 without accepted offers), so costs logged beyond the offered ones are deducted too; `projected` = Σ `ProjectedInvoice.gross_margin` (open projects only); `invoiced` = max(Σ `total_excl_tax` of invoiced invoices − the larger of invoiced and logged third party costs, 0), so third party costs logged before anything has been invoiced don't inflate the remaining gross margin. All time, or invoices and third party costs up to `invoiced_until` (the budget statistics' cutoff date). `planned=True` (comparisons with projections by month: the projected gross margin's delta, cash data's `not_in_planned_invoicing_excl_tax`, the projected vs. invoiced chart, the reminder of unsent projected invoices, reopening projects) leaves out of `invoiced` the third party costs logged after the project's last invoice (up to `invoiced_until`): they're invoiced with the next invoice, whose projection is gross margin without them, and would otherwise make past projections overdue; also all logged third party costs of internal projects, they're overhead (like in the key data). `offered` still deducts them. |
| `hours_components(projects)` | `hours_offered` = Σ `service_hours` of budgeted services; `hours_logged` = Σ `hours`; `hours_logged_budgeted` = Σ `hours` on budgeted services. |
| `relevant_hours(offered, logged, logged_budgeted)` | max(offered, logged_budgeted) + (logged − logged_budgeted): hours on unbudgeted services are added on top, so rates rather underestimate. |
| `BudgetTransfer.objects.adjustments(projects)` | per project Σ transfers in − Σ transfers out. A transfer without target project leaves the source immediately and arrives nowhere. Only money moves, hours stay. The budget statistics' delta uses it on the transfers with a target project created on or before the cutoff date only (`transferred`). |

**Gross margin of a project** (squeeze and the profitability modal):

```
gross_margin = max(max(offered if open else 0, projected, invoiced) + budget_adjustment, 0)
hours        = relevant_hours(hours_offered if open else 0, hours_logged, hours_logged_budgeted)
rate         = gross_margin / hours
```

Offered amounts and hours only count for open projects; for closed projects
the invoiced amount and the logged hours are ground truth. Whether a project
is open is its current state (except for figures with a cutoff date, which
use `Project.objects.open(on=...)`), so reopening a project or changing its
closing date changes past periods too, also frozen ones. The project form
asks for a confirmation when the project has been closed on or before the
freeze date.

**Projected invoices** (`ProjectedInvoice.gross_margin`) are gross margin:
invoice total excl. tax minus third party costs. The projected gross margin
not yet invoiced of a project (`workbench/reporting/key_data.py:projected_gross_margin`)
is Σ projections − invoiced gross margin, if positive; third party costs
dated (`rendered_on`) after the project's last invoice of any type (down
payments and credits too) don't lower the invoiced gross margin here,
they're invoiced with the next invoice (`planned=True`); costs dated
earlier but logged later count against past projections (decided, round
44). Invoices dated in the
future (after today, in the cash data after the cutoff date) aren't invoiced
yet: their projections stay planned. It is put on the
projections newest first, each at most its own amount, i.e. invoiced gross
margin uses up the oldest projections first. Projections not invoiced in
time stay in their original month. Projections of zero or less (e.g. credits)
are part of the sum but get nothing allocated.

### Project budget statistics delta

Per project at cutoff date C (`workbench/reporting/project_budget_statistics.py`):
Δ = logbook value (`rendered_on ≤ C`) − Σ `total_excl_tax` of invoiced
invoices (`invoiced_on ≤ C`) − net budget transfers (in − out; only
transfers with a target project, created on or before C). Positive deltas
are **work not invoiced**
("Work not invoiced"), negative deltas **accruals** ("Accruals",
invoiced ahead of work). Several reports reuse these figures, see
[Project budget statistics](#project-budget-statistics).

## Financial overview

### Key data

Web: `/report/key-data/` (URL name `report_key_data`), feature CONTROLLING. Detail modals: `key-data/gross-profit/YYYY.MM/`, `key-data/third-party-costs/YYYY.MM/`.
Answers: how much revenue, corrected for third party costs and accruals, did the agency make per month/year over the last four calendar years, per FTE, and how were hours distributed.

Period: 1 Jan of (current year − 3) to 31 Dec of the current year. `workbench/reporting/views.py:key_data_view`

#### Stat tiles

| Label | Computation |
|---|---|
| Budgeted hours in open orders | Σ Service.service_hours of budgeted services on open projects of type `order`. `key_data.py:service_hours_in_open_orders` |
| Logged hours in open orders | Σ LoggedHours.hours (time, not hours_for_invoicing; all dates) on services of open `order` projects. `key_data.py:logged_hours_in_open_orders` |
| Sent invoices total excl. tax | Σ Invoice.total_excl_tax with status `SENT` (any invoiced_on, any project/none). `key_data.py:sent_invoices_total` |
| Total excl. tax of all invoices due today or earlier | Σ Invoice.total_excl_tax with status `SENT` and `due_on <= today`, credits included (netted, like the open totals; also the invoice list's "Due" filter). `key_data.py:due_invoices_total` |
| Open offers total excl. tax | Σ Offer.total_excl_tax with status `OFFERED` on open projects (no valid_until check, internal projects not excluded), without offers of projects with an open or accepted deal (`Deal.project`: in the funnel with their deal, not counted twice). `key_data.py:open_offers_total`, `OfferQuerySet.offered` |
| Average employment duration of current users | SQL: per active user Σ (min(date_until + 1, current_date) − date_from) (the last day of an employment counts, today doesn't yet) over their `Employment` rows which have started (only the past part counts, open ends included); average over users / 365.24, in years, 2 decimals. `workbench/accounts/reporting.py:average_employment_duration` |
| Average employment duration of all users | Same over all users (active or not). |

#### Monthly table (and the two charts)

One row per month (`key_data.py:gross_margin_by_month`); a month is **left out** if gross profit, third party costs, accrual delta and projected gross margin are all zero/empty.

| Column | Computation |
|---|---|
| Gross profit | Σ Invoice.total_excl_tax of invoiced invoices (SENT/PAID) with `invoiced_on` in the month. All types (incl. down payments, credits), all projects incl. internal and invoices without project. `key_data.py:gross_profit_by_month`. Modal lists these invoices. |
| Third party costs | Negative. Per project, the deduction up to a month is max(Σ third party costs of invoiced down payment invoices, Σ of the other invoiced invoices, Σ `LoggedCost.third_party_costs`), each sum over `invoiced_on` / `rendered_on` up to the month, all time; each month gets the increase. Same rule as `gross_margin_components()` in squeeze. Logged third party costs of internal projects are overhead and left out (like accruals and the cash data); invoices count like in the gross profit. `key_data.py:third_party_costs_by_month`. The modal lists the logged costs and invoices of the month. |
| Accruals (muted value) | Accruals at month end: stored `Accruals.accruals` whose `cutoff_date` falls in the month; for the current month computed live with cutoff today. Value = `delta_negative` of project budget statistics over `Project.objects.open(on=cutoff).external()`. `key_data.py:accruals_by_month`, `reporting/models.py:AccrualsQuerySet.accruals` |
| (delta column, unlabelled) | Accrual of this month − accrual of the previous existing record (any earlier month; the first record has no change). Months without a record: delta 0. |
| Gross margin | Gross profit + third party costs (negative) + accrual delta. |
| Projected (links to projected gross margin report) | `projected_gross_margin(invoiced_until=end of the window or of the current month, whichever is later, forecast=True)["monthly_overall"]` for the month: projected gross margin not yet invoiced of all open projects (internal not excluded). Invoices dated after today (later this month or in a later month of the window) are in their month's gross margin already, so their projections don't count here (the forecast and the projected gross margin report match with invoices up to today). Third party costs logged after a project's last invoice or before its first one (`planned=True`) have been deducted in their month already and are passed on with the next invoice: `forecast` adds them to the month of the project's next projection (the oldest one still planned, else the newest one but not before the current month), less what has been invoiced beyond the projections, i.e. the total of Σ projections − invoiced gross margin with all logged costs deducted (not floored at zero: costs beyond what has been invoiced count in full). Internal projects' costs are overhead, never deducted, so nothing is added for them; the projected gross margin report leaves them out. Only shown if non-zero. |
| FTE | Σ over all `Employment` rows of percentage/100 × (employment days in month / days in month). `workbench/awt/reporting.py:full_time_equivalents_by_month` |
| Margin / FTE | Gross margin / FTE (empty if FTE 0). |

**Year rows**: Σ of the displayed months for gross profit, third party costs, accrual deltas, gross margin, projected; FTE = arithmetic mean of the FTE of the displayed months only; Margin / FTE = year gross margin / mean FTE. `views.py:key_data_view`

**Projection row** (current year extrapolation), factor f = 365.24 / (1 + days since 1 Jan). It only uses what is dated up to today: invoices and logged third party costs with a future date are shown in their month but neither extrapolated nor part of "so far".
- Gross profit: gross profit so far × f
- Gross margin: gross margin so far × f
- Projected column: gross margin so far (not extrapolated) + Σ projected gross margin not invoiced yet of the months up to the end of the current year, including earlier years' projections still expected (they're invoiced this year). Adding the projections to the extrapolation would count the rest of the year twice. It errs on the low side on purpose: the gross margin so far is net of today's accruals, while invoices use up projections by their gross margin. A down payment sent as projected before any work is done leaves both at 0 until the work is logged (its accrual isn't assumed to be released by the year end). It never counts twice: work not invoiced isn't an accrual.
- Margin / FTE: projected / mean FTE of the year

**Chart "Revenue minus third party costs and accruals"**: gross margin per calendar month; current year as bars plus the current year's projected gross margin as an extra bar series ("Projected gross margin", the table's column: invoices dated later this month aren't projected anymore), the three earlier years as lines. `views.py:_years_chart`
**Chart "… per FTE"**: per quarter, Σ of the monthly Margin / FTE values (months not displayed contribute 0); current year bars, earlier years lines.

#### Hours distribution (chart + table)

From `workbench/reporting/green_hours.py:green_hours_by_month` (SQL), all logged hours of all users, by month of `rendered_on`:
- Total = Σ LoggedHours.hours in month.
- Profitable = Σ hours on `order` projects × project factor; factor = (Σ budgeted service_hours of the project, lifetime) / (Σ logged hours of the project, lifetime) if < 1, else 1. Budgeted here = not optional and (no offer or offer not declined and not budget retainer).
- Maintenance = Σ hours on `maintenance` projects. Internal = Σ hours on `internal` projects.
- Overdrawn = Total − profitable − maintenance − internal.
- Green % = 100 × (profitable + maintenance) / Total, rounded to integer. Year row: sums of months, same formula. Percent columns next to each figure: share of total.
- Chart: monthly shares in % of total.

#### Caveats from code
- Accruals are snapshots: the fairy tasks recompute (`update_or_create`) the stored accruals of every month-end the key data shows (this year and the three before, `key_data_date_range()`) and of the month-end before them, the base of the first month's delta, on each run (`reporting/tasks.py:create_accruals_for_last_month`), with current data (current invoice status, current project types). Late changes to old data (e.g. cancelling an old down payment) therefore show in their own month in gross margin and accruals alike. Older stored records stay as they were: changes reaching further back show in the month before the window, which the key data doesn't show. The key data API also answers for months before the window: their accruals (and deltas) are the stored records as they were, gross profit and third party costs are computed with current data.
- Last month's figures are final only after the fairy tasks have run in the new month. Before, last month has no stored record: its gross margin lacks the accrual delta, the current month's delta (live, cutoff today) is taken against the month before last instead, and the key data API's `accruals` (computed live at the month end) doesn't match the delta in its `gross_margin`. The month in progress uses the cutoff today in both. Months before the first stored record behave the same way. Computing the missing record live would cost another run of the project budget statistics for every request, for a gap of a few hours a month.
- Projections not invoiced in time stay in their original month (AGENTS.md; `projected_gross_margin`).

---

### Key data API (JSON)

`GET /api/reports/key-data/?month=YYYY-MM` (also `/api/key-data/`, hidden). Auth: static `ReportingToken` (settings.KEY_DATA_API_TOKEN) or user with CONTROLLING. Default month: last month; months which haven't started are an error (open invoices and accruals are today's). Decimals as floats (`jsonable()`). `workbench/reporting/api.py:key_data`, `workbench/reporting/key_data_api.py:key_data_for_month`
Answers: the key figures of one month for integrations.

Users get `squeeze_gross_margin` only with the productivity feature and
`deals_funnel` and `accepted_deals` only with the deals feature, like in the
web interface; the static reporting token gets everything.

| Field | Computation |
|---|---|
| `gross_margin` | "Gross margin" of the month exactly as in the web view (0.00 if the month row is left out). |
| `green_hours_percentage` | Green % of the month (null if no hours). |
| `previous_months[3]` | For each of the 3 preceding months: `green_hours_percentage`, `canceled_invoices_total_excl_tax`. |
| `open_invoices_total_excl_tax` | Σ total_excl_tax of invoices outstanding on the last day of the month, today for the month in progress (current status: later canceled ones excluded). |
| `canceled_invoices_total_excl_tax` | Σ total_excl_tax of invoices with status `CANCELED` and `closed_on` in the month. Invoices in preparation can't be cancelled (they are deleted) since November 2026; older data may contain invoices cancelled before they were sent. |
| `accruals` | Stored `Accruals` with `cutoff_date` = last day of month, else computed live (`delta_negative` of external projects, with today's data); for the month in progress with cutoff today, like the key data report. |
| `full_time_equivalents` | FTE of the month (see above). |
| `squeeze_gross_margin` | `squeeze_data(month)["totals"]["gross_margin"]` (see squeeze documentation). |
| `deals_funnel` | Open deals as of **today** (not the requested month, on purpose: the funnel looks ahead from today, and probabilities and expected decision dates aren't versioned), Σ Deal.value: `high_probability_next_4_weeks` (HIGH, decision_expected_on − today ≤ 28 days, overdue included), `_next_12_weeks` (≤ 84 days), `_later` (later or no date), `normal_probability` (NORMAL). LOW/UNKNOWN left out. `key_data_api.py:deals_funnel`, `templatetags/workbench.py:deal_group` |
| `accepted_deals` | Deals with status ACCEPTED and `closed_on` in the month: id, title, customer name, value, closed_on. Deals only, on purpose: unlike the accepted deals report, accepted offers and maintenance without deal aren't listed, so the sum can be lower than the report's total. |
| `month`, `generated_at` | Month string, ISO timestamp. |

---

### Cash data API (no web UI label)

`GET /api/reports/cash-data/?date=YYYY-MM-DD` (also `/api/cash-data/`, hidden). Auth: `ReportingToken` or CONTROLLING. Default today; future dates are an error (open invoices and overdue projections depend on what has happened). Floats via `jsonable()`. `workbench/reporting/cash_data_api.py:cash_data`
Answers: what money is owed to the agency and what is expected to be invoiced, as of a date.

`is_current` = date ≥ Monday of the current week. Cutoff = max(date, today) if current, else date. Projections/offers/work-not-invoiced are only returned when current (null otherwise) because they aren't versioned.

| Field | Computation |
|---|---|
| `currency` | `settings.WORKBENCH.CURRENCY` |
| `open_invoices.total_excl_tax` / `total_incl_tax` | Σ total_excl_tax / Σ total of invoices outstanding on cutoff (all invoices incl. internal/no project). |
| `open_invoices.overdue_incl_tax` | Σ total of those with `due_on < cutoff`, without credits and totals ≤ 0 (customers don't pay them, like reminders). |
| `receivables_by_due_week[]` | Same invoices grouped by ISO year/week of `due_on` (fallback `invoiced_on`): `amount_excl_tax`, `amount_incl_tax`; empty weeks dropped; past weeks included. |
| `accruals` | `delta_negative` of project budget statistics over `Project.objects.open(on=cutoff).external()` at cutoff (negative; internal projects excluded, always computed live; budget transfers with a target count as invoiced on the target). |
| `planned_invoicing_by_month[]` | `monthly_overall` of projected gross margin not yet invoiced of open **external** projects, from the month of the cutoff (today's month also for a `date` in the current week's previous month, like the open invoices), at least 7 months, extended to the last month with projections. `amount_excl_tax` is gross margin (third party costs not included). |
| `planned_invoicing_overdue_excl_tax` | Σ `monthly_overall` of months before the month of the cutoff. |
| `accepted_offers_not_invoiced.total_excl_tax` | Revenue: Σ over open external projects of max(accepted offers total − Σ invoiced Invoice.total_excl_tax up to the cutoff date, 0). Accepted offers per project as defined above (budget retainers included). |
| `accepted_offers_not_invoiced.not_in_planned_invoicing_excl_tax` | Gross margin: Σ over the same projects of max(max(offered GM − invoiced GM, 0) − projected-not-invoiced delta of the project, 0). |
| `work_not_invoiced.total_excl_tax` | `delta_positive` (logged costs + effort cost − invoiced − net budget transfers, positive projects only) of open external projects at cutoff. |
| `work_not_invoiced.in_planned_invoicing_excl_tax` | "thereof planned" of the [project budget statistics](#project-budget-statistics). |
| `work_not_invoiced.beyond_offers_excl_tax` | "thereof beyond offers" of the project budget statistics; doesn't overlap with the planned part. |

Credits are invoices with a negative total and aren't applied to services: they lower what has been invoiced, so they raise `accepted_offers_not_invoiced` and `work_not_invoiced` of their project.

Caveats from code: "The split into planned invoicing is an approximation (rates vs. gross margin)"; figures based on projects leave out internal projects, open invoices include all invoices; "Dates in the current week are evaluated at the time of the request so that invoices paid since monday do not show up as open anymore."

---

### Projected gross margin

Web: `/report/projected-gross-margin/` (`report_projected_gross_margin`), CONTROLLING. API: `GET /api/reports/projected-gross-margin/` (CONTROLLING). `workbench/reporting/views.py:projected_gross_margin`, `key_data.py:projected_gross_margin`
Answers: which projected invoicing (as gross margin) of open projects has not been invoiced yet, and in which month it is planned.

Projects: all open projects (internal not excluded) with at least one ProjectedInvoice and delta > 0.

| Column | Computation |
|---|---|
| Projected | Σ ProjectedInvoice.gross_margin of the project (all dates). |
| Gross margin | Invoiced gross margin (invoices dated up to today, minus max(invoice TPC, TPC logged up to the last invoice), `gross_margin_components(planned=True)`). |
| Delta | Projected − gross margin (API: `not_invoiced`). |
| Month columns | Delta allocated to the projections newest-first (see definitions), summed per month of `ProjectedInvoice.invoiced_on`. Only months with any allocation are shown. |
| Total row | `monthly_overall` per month. |

Sorting (web): by the list of monthly values descending (i.e. by the earliest month's amount first). API: by delta descending.

Chart (web, `_projected_gross_margin_chart`): `monthly_overall` per month; months before the current month (projections not invoiced in time) as "overdue".

Projected vs. invoiced chart of a project (projected invoices modal, `workbench/projects/charts.py:projected_vs_invoiced_chart`): cumulative Σ ProjectedInvoice.gross_margin by `invoiced_on`, and the cumulative invoiced gross margin at each invoice date (`gross_margin_components(invoiced_until=date, planned=True)["invoiced"]`, so third party costs are deducted once, also those of down payments repeated on the final invoice; logged costs count with the next invoice, so its end is above the profitability's "Invoiced" by the costs logged after the last invoice); invoices dated after today aren't drawn yet, the profitability counts them already.

---

### Open items list

Web: `/report/open-items-list/` (`report_open_items_list`), CONTROLLING, XLSX export. API: `GET /api/reports/open-items/?date=` (CONTROLLING). `views.py:OpenItemsForm.open_items_list`
Answers: which invoices were sent but not paid on the cutoff date (default today).

- List: invoices outstanding on the cutoff date (status SENT/PAID now, invoiced_on ≤ cutoff, closed_on > cutoff or empty), ordered by invoiced_on. Columns: Invoice, Invoiced on, Total excl. tax (`total_excl_tax`), Total (`total`, incl. tax).
- Tiles "Total excl. tax" / "Total": Σ total_excl_tax / Σ total of the list.
- "Due in calendar week": per Monday of the week of `due_on` (missing due_on → current week via `monday(None)`), Σ total_excl_tax and Σ total.
- Chart (web, `_open_items_chart`): "overdue" = Σ total_excl_tax of invoices with `due_on` before the cutoff date, without credits and totals ≤ 0 (like the cash data), as one bar, then Σ total_excl_tax per week of `due_on` from the cutoff date's week on (weeks without invoices shown as empty).
- Note: invoices canceled after the cutoff date are missing for past cutoff dates (status is current).

---

### Third party costs ("Playing bank")

Web: `/report/playing-bank/` (URL name `report_third_party_costs`, menu "Playing bank"), CONTROLLING. API: `GET /api/reports/third-party-costs/?include_closed_this_year=` (CONTROLLING). `workbench/reporting/third_party_costs.py:playing_bank`, `views.py:PlayingBankForm`
Answers: per project, how much third party costs the agency has advanced (logged) vs. passed on to customers (invoiced).

Project filter: "Open" (default: open projects) or "Still open or closed during the current year" (closed_on empty or ≥ 1 Jan this year). All project types. Only projects with any of the three sums are listed.

| Column | Computation |
|---|---|
| Offered | Σ Service.third_party_costs (≠ 0) of budgeted services. |
| Logged (past) | Σ LoggedCost.third_party_costs (≠ 0) with rendered_on ≤ today (linked to invoice services or not). |
| Logged (future) | Same with rendered_on > today. |
| Invoiced | Invoiced third party costs from `third_party_costs_components()`: the larger of those on down payment invoices and on the other invoices. |
| Delta | (logged past + future) − invoiced; positive = not yet passed on. |
| Header totals | Σ of each column; Delta header shows Σ negative deltas (API `total_invoiced_too_much`) and Σ positive deltas (`total_not_invoiced`). |

Sorting: web by delta ascending; API by delta descending.

## Project budgets

### Project budget statistics

- Web: `report_project_budget_statistics` (`/report/project-budget-statistics/`, XLSX export via `?export=xlsx`), feature **CONTROLLING** (`controlling_only`). API: `GET /api/reports/budget/` (`auth=CONTROLLING`), params `date`, `owned_by` (short name), `inactive_owners`, `internal`, `closed_during_last_year`, `filter` (`no-invoices`, `maintenance`, `old-projects`, `no-projected-gross-margin`). The campaign page reuses the table (`Campaign.statistics`, without discount/projection columns). Accruals snapshots and budget alerts reuse the function.
- Answers: per project, how much work (valued at effort rates) has been logged vs. what was sold and what was invoiced, i.e. which work is not invoiced yet and where we invoiced ahead (accruals).

**Project selection** (`workbench/reporting/views.py:ProjectBudgetStatisticsForm.queryset`): default = projects open on the cutoff date (`closed_on IS NULL or closed_on > date`, also projects created later: invoices and logbook entries may be dated before their project was created); `closed` = projects closed during the last 366 days (cutoff still applied to logbook/invoices). Internal projects are excluded unless `internal` (then only internal ones). Cutoff date defaults to today. The cleanup filters `old-projects` and `no-projected-gross-margin` only work for open projects today; `no-invoices` (orders without any invoice, i.e. projects to invoice now) only for today, also with `closed`; it leaves out projects with incoming budget transfers (with a target, counted as of today) whose Δ is ≤ 0: the transfers count as invoiced and cover their work, nothing to invoice. Projects with incoming transfers and a positive Δ stay.

**Per-project figures** (`workbench/reporting/project_budget_statistics.py:project_budget_statistics`):

| Label | Key | Formula |
|---|---|---|
| Sold (tooltip "Offered and accepted") | `sold` | total of the accepted offers per project (`accepted_offers_by_project()`: budget retainers included; discount already deducted; optional services not in total) **+ net budget transfers** (`BudgetTransfer.objects.adjustments`). Transfers out of a project can make it negative (e.g. a project invoiced with a fixed amount without offers); the transfer form warns (`budget-transfer-beyond-offers`), since all work not invoiced then counts as "thereof beyond offers". No cutoff date filter on offers or transfers. |
| Discount (not on campaigns) | `discount` | −Σ `Offer.discount` of the same accepted offers as "Sold" (`accepted_offers_by_project()`). Shown as a negative number. No cutoff. |
| Logbook | `logbook` | `cost` + `effort_cost` (see building blocks), entries with `rendered_on <= cutoff`. |
| (hidden in table, API/XLSX) | `cost` | Σ `LoggedCost.cost`, `rendered_on <= cutoff` |
| (hidden, API) | `effort_cost` | Σ `effort_rate × HOURS_FOR_INVOICING`, `rendered_on <= cutoff`, rate NULL skipped |
| "(+x h)" undefined rate | `effort_hours_with_rate_undefined` | Σ `hours` on services with `effort_rate IS NULL`, `rendered_on <= cutoff` |
| Third party costs | `third_party_costs` | Σ `LoggedCost.third_party_costs` (not NULL) not yet invoiced on the cutoff date (not on a services invoice, or its invoice is in preparation, cancelled or dated after the cutoff), `rendered_on <= cutoff`. Display only, not deducted from anything. |
| Invoiced | `invoiced` | Σ `Invoice.total_excl_tax`, status SENT/PAID, `invoiced_on <= cutoff`. Third party costs on invoices are **not** deducted. |
| Budgeted hours: "logged / budgeted" | `hours` / `service_hours` | `hours` = Σ `LoggedHours.hours` (all services, incl. declined/optional/rate-less), `rendered_on <= cutoff`; `service_hours` = Σ `service_hours` of budgeted services (no cutoff). |
| Budget transfers (small note below Δ, XLSX column, API) | `transferred` | Net budget transfers counted in the delta: Σ in − Σ out of the transfers **with a target project** whose `created_at` (local date) is on or before the cutoff date (`BudgetTransfer.objects.filter(to_project__isnull=False, created_at__lte=…).adjustments()`). Transfers have no date of their own. Reserved budget (no target yet) doesn't count: it stays an accrual on the source project until a target is named, otherwise money invoiced for work nobody has done yet would drop out of the accruals. Unlike "Sold", where reserved budget leaves the source immediately. |
| Δ | `delta` | `logbook − invoiced − transferred` (`cost + effort_cost − (invoiced + transferred)`). Positive = work not invoiced, negative = accruals. Transfers count as invoiced on the project which does the work: the invoices were sent on the source project. "Invoiced" itself stays without transfers. |
| Projected gross margin (not on campaigns) | `projected_gross_margin` | Σ `ProjectedInvoice.gross_margin`, **open projects only** (`closed_on IS NULL` today), all dates. |
| column headed with cutoff date "dd.mm." | `projected_gross_margin_on_cutoff_date` | same, only projections with `invoiced_on <= cutoff`. |

Sorted by `delta` descending (closed-filter: by `closed_on` descending).

**Overall figures (tiles + total row):**

| Label | Key | Formula |
|---|---|---|
| Sold, Logbook, Invoiced, Discount, Third party costs, hours, … | same keys | plain sum of the per-project values |
| Work not invoiced | `delta_positive` | Σ `delta` of projects with `delta > 0` |
| Accruals | `delta_negative` | Σ `delta` of projects with `delta < 0` (negative number) |
| Thereof planned (tooltip "Covered by projected gross margin which has not been invoiced yet (approximation)") | `delta_planned` | Σ over projects with `delta > 0` of `planned = max(min(delta, P, P − I), 0)`, `P` = `projected_gross_margin` (all projections, open projects only), `I` = invoiced gross margin from `gross_margin_components()["invoiced"]` = SENT/PAID invoices with `invoiced_on <= cutoff` − `max(invoiced third party costs, logged third party costs with rendered_on <= cutoff)`, invoiced = max(Σ of down payments, Σ of the other invoices) (`gross_margin_components(invoiced_until=cutoff)`, `workbench/reporting/squeeze.py:third_party_costs_components`). Not `planned=True`: third party costs logged after the last invoice are passed on with the next one, so they count as planned (there are no months to become overdue). |
| Thereof beyond offers (tooltip "Logged beyond the accepted offers and the invoiced total, e.g. hours over the offer and discounts") | `delta_beyond_offer` | Σ over projects with `delta > 0` **and accepted offers or budget transfers** of `min(max(logbook − max(sold, invoiced + transferred), 0), delta − planned)`: the rest not covered by planned invoicing which was logged beyond the offers. Projects without accepted offers and without budget transfers contribute nothing; a project whose whole offer was transferred away (sold 0) counts all its work not invoiced. |

The two "thereof" figures don't overlap: planned invoicing comes first because it may cover additional work which has been agreed, "beyond offers" is taken from the rest. Together they are at most `delta_positive`.

With a past cutoff date the totals (Logbook, Invoiced, delta, accruals) are as of the cutoff date (the delta's budget transfers by their creation date, changes of a transfer's amount or target aren't versioned), but "Sold" and the splits "thereof planned" and "thereof beyond offers" use today's offers, projections and budget transfers: they aren't versioned. The cash data API therefore leaves these splits out for past dates.

**Worked example** (one open project, cutoff today):
- Accepted offer: subtotal 10,500, discount 500 → total 10,000. Budget transfer in from another project: +1,000. → **Sold 11,000**, Discount −500.
- Logged 100 h at effort rate 120 (hours_for_invoicing empty) = 12,000; 5 h on a service without rate; logged cost 800 with third party costs 600, not yet invoiced. → **Logbook 12,800 (+5 h)**, third party costs 600.
- Invoiced (sent): 8,000. → **Δ = 12,800 − 8,000 − 1,000 = +3,800** (the transfer counts as invoiced) → counts toward "Work not invoiced".
- Projected gross margin 9,000; invoiced GM = 8,000 − max(0, 600) = 7,400; planned = max(9,000 − 7,400, 0) = 1,600 → thereof planned = min(3,800, 1,600) = **1,600**.
- thereof beyond offers = min(max(12,800 − max(11,000, 8,000 + 1,000), 0), 3,800 − 1,600) = **1,800**.
- If instead 14,000 had been invoiced: Δ = −2,200 → counted in **Accruals** −2,200, nothing in the "thereof" figures. The source project of the transfer has 1,000 less accruals (or work not invoiced 1,000 more).

**Caveats (from code comments/docs):**
- "thereof planned" mixes logbook values (effort rates) with gross margin and "is only an approximation" (comment at `project_budget_statistics.py:132-136`).
- Hours on services without effort rate are not valued (`effort_cost_by_project` docstring); the logbook understates such projects.
- Budget transfers: "Budget which was invoiced on one project but is worked off on another (or reserved for that) belongs to the project which does the work." Only money moves; hours stay where they were logged. Example: A has a fixed invoice of 10,000 and 6,000 of work and transfers 4,000 to B; B logs 4,000 of work and has no invoice → both deltas are 0 (without the transfer: A −4,000 accruals, B +4,000 work not invoiced which would never be invoiced). While the transfer has no target, A keeps its −4,000. With an internal target project, the accruals and the cash data (external projects only) lose the source's accrual without a counterpart.
- Figures use the logbook value at effort rates, i.e. revenue-like, not cost/gross margin; third party costs are neither deducted from `logbook` nor from `invoiced`.

**Accruals snapshots** (`workbench/reporting/models.py:AccrualsQuerySet.accruals`): `delta_negative` of `Project.objects.open(on=cutoff).external()` on each month end; `create_accruals_for_last_month()` (fairy tasks) recomputes the month ends the key data shows and the one before (see the key data's accruals).

**Campaign page** (`Campaign.statistics`): same function over all projects of the campaign (open and closed, internal included, cutoff today), plus `gross_margin_per_hour` = Σ invoiced gross margin up to today (`gross_margin_components(invoiced_until=today)`) / Σ `hours`.

**Organization page** (`Organization.statistics`, CONTROLLING): the same over the organization's projects (overall row only): "Sold", "Gross profit" (invoiced), logged hours and the gross margin per hour, plus its invoices without project up to today in "invoiced" and the gross margin per hour. "Sold" is the accepted offers without budget transfers (`accepted_offers_by_project()`). No third party costs tile: the budget statistics' third party costs (logged, not invoiced yet) aren't what the gross margin deducts.

Code: `workbench/reporting/project_budget_statistics.py:project_budget_statistics`, `workbench/reporting/views.py:project_budget_statistics_view`, `workbench/reporting/api.py:budget`, `workbench/tools/xlsx.py:project_budget_statistics`, `workbench/templates/reporting/project_budget_statistics.html`, `workbench/templates/reporting/_budget_statistics_table.html`.

---

### Project key figures (project detail `.wb-stats`)

- `projects_project_detail`, `workbench/templates/projects/project_detail.html`; "Hours" and "Cost" tiles visible to everyone, the rest requires **CONTROLLING**. No cutoff date: everything as of now, archived entries included unless stated.
- Answers: how far the project's logged hours and logged value have progressed against its budgeted services and accepted offers, and how much has been invoiced.

Source: `Project.grouped_services` (dict, `workbench/projects/models.py:Project.grouped_services`), `Project.not_archived_total`, `Project.project_invoices_total_excl_tax`.

| Label | Template value | Formula |
|---|---|---|
| Hours: "logged / budgeted" | `gs.logged_hours` / `gs.service_hours` | Σ `LoggedHours.hours` over all services of the project / Σ `service_hours` of services that are not declined, not optional, not on a budget retainer offer (same as `budgeted()`). The bar adds `gs.surcharge` (Σ `hours_for_invoicing − hours` of entries whose hours for invoicing are higher) as a lighter segment: work invoiced above the time spent uses up the budget too. Lower hours for invoicing don't shorten the bar. The bars of offers and services on the project page and in the statistics, the project list and the logbook form do the same (`{% bar value one surcharge=… %}`). |
| Cost: "logged / budgeted" (only if either ≠ 0) | `gs.logged_cost` / `gs.service_cost` | Σ `LoggedCost.cost` / Σ `Service.cost` (fixed cost part only, no effort) of budgeted services. |
| Logged work and costs (+x h undefined rate) | `gs.total_logged_cost` | Σ `LoggedCost.cost` + Σ `effort_rate × HOURS_FOR_INVOICING` per service with a rate; hours on rate-less services shown as `total_logged_hours_rate_undefined`. Same as report "Logbook" without cutoff. Bar against `total_service_cost`. |
| Budgeted work and costs (+x h undefined rate) | `gs.total_service_cost` | Σ `service_cost` of budgeted services (all offer statuses except declined; incl. services without offer). Rate-less hours: Σ `service_hours` of rate-less services not declined, not optional and not retainer. |
| Not accepted yet (note) | `gs.not_accepted_service_cost` | `total_service_cost − accepted_offers_service_cost`, where the latter = Σ `service_cost` of budgeted services on ACCEPTED offers. So it covers services without offer **and** services on offers in preparation / offered. |
| Budget retainment (only if any offer `is_budget_retainer`) | `gs.budget_retainment` | `budget_retainer_total − released_service_cost`; `budget_retainer_total` = Σ `total_excl_tax` of **accepted** retainer offers, `released_service_cost` = Σ `service_cost` of budgeted services **without offer** (services of other offers aren't released from the retainer). Note: "<retainer total> sold, <released_service_cost> freed (incl. <discount> discount)" with discount = Σ discount of accepted retainer offers. |
| Accepted offer total (if no retainer offers) | `gs.accepted_offers_total_excl_tax` | Σ `total_excl_tax` of ACCEPTED offers; note "includes discount of" Σ discount of accepted offers. Budget transfers are **not** included here. |
| Not assigned to an invoice | `project.not_archived_total.total` | Σ `LoggedCost.cost` + effort value (`effort_cost_by_project`) of entries with `archived_at IS NULL`; plus rate-less hours. |
| Total invoiced excl. tax | `project.project_invoices_total_excl_tax` | Σ `total_excl_tax` of the project's SENT/PAID invoices (all dates). |
| Budget alert at X – sent at … | `project.budget_alert_at`, `budget_alert_sent_at` | see Budget alerts |

Warning (retainers): if `budget_retainment > 0` and `total_logged_cost > 1.1 × total_service_cost` → "This project uses budget retaining offers. The logged cost is significantly larger than the allocated cost."

Per offer (service list): `service_hours`, `logged_hours`, `service_cost` (Σ `Service.cost`), `logged_cost` (Σ `LoggedCost.cost`) per offer, budgeted services only for the service side.

Statistics modal (`projects/project_statistics.html`, everyone): per service, offer and the project the scheduled and logged hours, the logged hours per person, and "Not assigned to an invoice": Σ `HOURS_FOR_INVOICING` and Σ `LoggedCost.cost` of entries with `archived_at IS NULL` (`not_archived_logged_hours`, `not_archived_logged_cost`), i.e. what an invoice from the logbook would take, without valuing the hours (the value is the "Not assigned to an invoice" tile, which requires CONTROLLING). All services count, also declined and optional ones. The figures link to the logbook filtered by `not_archived=1`. "Only not assigned to an invoice" hides the services and offers without such entries (CSS only).

**Worked example:** services A (20 h × 150 = 3,000, accepted offer), B (10 h × 150 = 1,500, offer still "offered"), C (optional, 5 h, accepted offer). Logged 25 h × 150 + 200 cost = 3,950. → Hours 25 / 30; Budgeted work and costs 4,500, Not accepted yet 1,500; Logged work and costs 3,950; Accepted offer total 3,000 (if no discount).

Caveats: Budget retainer offers hold budget, real services are added later ("services without offer release it with their budgeted hours or costs", `Offer.is_budget_retainer` help text); retainment is the part of the retainer not yet released into services without an offer of their own. Other offers are added to the retainer (see `accepted_offers_by_project()`), the offer form warns when a project gets both (`budget-retainer`).

Chart (CONTROLLING, `workbench/projects/charts.py:budget_chart`): cumulative per week (per month if the project spans more than 26 weeks) from the first logged entry, invoice or accepted offer until today or the closing date, or later until the last of them dated after it (e.g. an invoice dated later): logbook value (Σ `LoggedCost.cost` + Σ `effort_rate × HOURS_FOR_INVOICING`, hours without effort rate not valued, like the tiles), invoiced (Σ `total_excl_tax` of invoiced invoices by `invoiced_on`) and accepted offers (Σ `total_excl_tax` by `closed_on`, else `offered_on`, else the project's creation date, budget retainers included). Not shown if nothing valued has been logged.

Projected invoices warnings (open projects, at most one, the first which applies). With budgeted services, Σ `ProjectedInvoice.gross_margin` is compared to the services' gross margin = `gs.total_service_cost` − `gs.total_discount` (Σ discount of the offers not declined and not budget retainers, i.e. of the offers whose services `total_service_cost` counts) − `gs.total_service_third_party_costs` and to the invoiced gross margin of `project_gross_margin()`:

Projects with an accepted budget retainer compare the projections to what has been sold instead (`project_gross_margin(project)["offered"]`, the accepted offers including the retainer minus their third party costs) when that's larger than the services' gross margin, also before anything has been released: releasing the retainer is internal, the projections are about money. The warnings below then show the accepted offers' gross margin, "exceed" reads "Projected invoices exceed what has been sold".

Budget transferred in (net, `project_gross_margin(project)["budget_adjustment"]` when positive) covers that much of the basis like an invoice: the warnings below compare the projections to the basis minus it (projections only concern the project's own invoices, transfers never use them up, so projections on top would count the budget twice). Transfers out don't raise the basis, the services are still invoiced on this project. The warnings show the budget transferred in.

- "No projected invoices have been entered": no projections and nothing invoiced, and budget transferred in doesn't cover the basis.
- "Projected invoices exceed the budgeted work and costs": larger than the larger of the services' gross margin (minus budget transferred in) and the invoiced gross margin (what has been invoiced beyond the budget may have been projected).
- "Projected invoices appear to be incomplete": fall short of the services' gross margin (minus budget transferred in) by more than 1,000 (`PROJECTED_INVOICE_LEEWAY`) while that exceeds the invoiced gross margin.
- "Projected invoices exceed the accepted offer total" (projects with accepted offers): larger than the larger of `project_gross_margin(project)["offered"]` and the invoiced gross margin by more than 1,000; the third party costs it shows are the total of the counting side of `accepted_offers_by_project()` minus `offered`.

Without budgeted services (not internal projects): "Projected invoice total isn't large enough to cover logged work" when the logbook value (`gs.total_logged_cost`) without third party costs (the larger of those logged and invoiced, like the gross margin) exceeds the larger of the invoiced gross margin and the projections plus the net budget transfers (`budget_adjustment`: in − out, also reserved ones, like the project's gross margin) by more than 1,000; budget transferred in covers logged work like invoices, transfers out leave less.

---

### Cost by month and service (XLSX)

- `cost_by_month_and_service_xlsx` (`workbench/projects/views.py`, project page, **CONTROLLING**): the project, its offers and their services, each with the logbook value per month (Σ `LoggedCost.cost` + Σ `effort_rate × HOURS_FOR_INVOICING`, "Logged work and costs"), "Budgeted work and costs" and "Invoiced excl. tax". All budgeted services are listed; those of declined offers only with logged work or invoice lines.
- Project row: budgeted = `gs.total_service_cost` + max(`gs.budget_retainment`, 0), the project page's "Budgeted work and costs" plus what's left of accepted budget retainers (before discounts); invoiced = `project_invoices_total_excl_tax`, the project page's "Total invoiced excl. tax" (all invoiced invoices: fixed amounts, down payments, after discounts).
- Offer and service rows: budgeted = Σ `service_cost` of the budgeted services (`Service.is_budgeted`, empty for others), accepted budget retainers their `total_excl_tax`; invoiced = Σ `service_cost` of the lines of invoiced services invoices linked to the service, before the invoice's discount, so the rows don't add up to the project's total. Declined offers are listed only with logged or invoiced work, services without offer only with logged work or invoice lines.

### Budget transfers

- Created from the project's "New" dropdown (`projects_project_createbudgettransfer`), edited/deleted via `projects_budgettransfer_update/delete`. Requires `CONTROLLING` (the form shows the project's gross margin). Fields: to project (optional), title, amount, notes; the source is the project the transfer was created on. No date.
- Answers: which share of a project's invoiced budget is worked off on (or reserved for) another project.

Formula (`workbench/projects/models.py:BudgetTransferQuerySet.adjustments`): per transfer, `from_project −= amount` immediately; `to_project += amount` only if set (otherwise "reserved", money has left but arrived nowhere).

Used in:
- Report `sold` += adjustment (all transfers, no cutoff date).
- Report `delta` (and everything built on it: accruals, the key data's accruals, the cash data's `accruals` and `work_not_invoiced`, the "thereof" splits, the API's `not_invoiced` of projects): only transfers with a target project, from their `created_at` on; the target counts them as invoiced, the source as not invoiced (`transferred`, see [Project budget statistics](#project-budget-statistics)). "Invoiced" stays as it is.
- Squeeze / `project_gross_margin`: `gross_margin = max(gross_margin + adjustment, 0)` (`workbench/reporting/squeeze.py:project_gross_margin`, and the bulk squeeze).
- Form: "Available" = `project_gross_margin(project, without_transfer=edited)["gross_margin"]` (the gross margin with all other transfers); larger amounts only give a warning "… leaves … with a negative budget" (`workbench/projects/forms.py:BudgetTransferForm`). A target project with services without hourly rate (none or 0) which have hours (budgeted or logged) warns too (`budget-transfer-services-without-rate`): the budget statistics value their hours at 0, so the transferred budget would count as its accruals. Amounts backed by invoices dated after today warn (`invoices-dated-later`, decided): until their date the budget statistics count the transferred budget as work not invoiced on the source, since they count invoices from their date on and transfers from their creation. The amount warnings only come up when the amount changes, the rate warning only when the target changes, so changing the title or the notes doesn't ask again. Closed projects can't become the target (transfers have no date, they would change closed projects' figures); transfers to projects closed later stay changeable.
- Errors (`BudgetTransferForm.clean()`): at most what has been invoiced on the source project less its other transfers can move (`budget_available(project, without_transfer=edited)`; budget which never was on the project can't move, else it could silence warnings elsewhere). No chains: a project which received budget doesn't transfer any itself, and a project transferring budget away doesn't receive any.
- Invoices: cancelling or crediting invoices, lowering their amounts or applying down payments is refused when it would leave the source project with less invoiced than has been transferred away (`budget_transferred_error()` in `workbench/invoices/forms.py`: "Lower or delete the transfers first"), unless it was below already.
- Not used in project detail tiles (`accepted_offers_total_excl_tax`), nor in the budget alert's cost-cap help text, nor in `gross_margin_components`.

Example: Project A sold 50,000; transfer 10,000 to B → A sold 40,000, B sold +10,000. With `to_project` empty: A 40,000, nobody +10,000 (the deltas don't change until B is named).

---

### Budget alerts

- Field `Project.budget_alert_at` ("Send a mail when the logged cost reaches"), sent by `workbench/projects/tasks.py:send_budget_alerts` from `fairy_tasks`.
- Answers: has a project's logged value reached the threshold its owner configured?

Logic:
- Candidates: open projects (`closed_on IS NULL`) with `budget_alert_at` set and `budget_alert_sent_at` empty (internal projects included).
- Trigger: `project_budget_statistics(projects)` with cutoff today; alert if `logbook >= budget_alert_at` (logbook = logged cost + effort value incl. HOURS_FOR_INVOICING; rate-less hours not counted).
- One mail per owner listing project, URL, Logbook, Alert at, Sold (= report `sold`, incl. budget transfers); projects of owners who left go to the active users with BOOKKEEPING, else to the active admins (`bookkeeping_or_admins()`), whose mail then carries a note asking them to give someone bookkeeping or to reassign the projects and invoices (`ADMIN_FALLBACK_NOTE`; only for recipients with at least one such project, likewise in the recurring invoices and unsent projected invoices mails). `budget_alert_sent_at = now` as soon as one of the recipients of a project has been mailed (the others don't get it every night because one mail keeps failing); a failing mail doesn't keep the other mails from being sent, the task fails afterwards and the next run only mails the projects not marked yet.
- Re-armed when `budget_alert_at` changes (`Project.save` clears `budget_alert_sent_at`).
- Form help text "Cost cap" = total of the accepted offers per project (`accepted_offers_by_project()`), with 75/80/90 % shortcuts (`workbench/projects/forms.py`); like "Sold" but without budget transfers.

## Profitability

### Squeeze

Web: `report_squeeze` (`/report/squeeze/`, `productivity_only`, i.e. feature
`PRODUCTIVITY`), XLSX via `?export=xlsx`; API `GET /api/reports/squeeze/`
(`user_auth(feature=FEATURES.PRODUCTIVITY)`); management command `squeeze`;
`totals.gross_margin` is also `squeeze_gross_margin` in the key data API
(`workbench/reporting/key_data_api.py`). Default period: last month
(`LastMonthDateRangeFilterForm` / `last_month_range()`). Periods starting
more than ten years ago, or before the end of an employment of someone
anonymized (deactivated before it ended), are refused (`too_far_back()`,
`complete_since()`; the web redirects to
last month, the API answers 422, the command stops): anonymizing users
deletes their absences and internal type memberships and clears their
specialist field, which would change the expected figures of those
periods. The key data's `squeeze_gross_margin` (the total, which doesn't
depend on them) isn't limited.

Answers: how much (estimated, all-time) project gross margin each person
"earned" through the hours they logged in the period, compared with what is
expected of them.

Warning shown if today < 9th of the month after the period end ("Invoices for
the selected period may not be complete yet (cutoff: …)"); the API returns the same as `may_be_incomplete`
(`workbench/reporting/views.py:squeeze_view`, `workbench/reporting/api.py:squeeze_api`).

#### Which projects

Every project with at least one `LoggedHours` row with `rendered_on` in the
period (any project type, including internal projects, which usually have
gross margin 0). Gross margin and hours of these projects are **all-time**.

#### Split of gross margin between people (period slice)

Per project (`squeeze_data`):

```
weight(row)          = HOURS_FOR_INVOICING × COALESCE(NULLIF(service.effort_rate, 0.00), 150)
hours_in_range_total = Σ hours logged on the project in the period (all people)
period_margin        = hours_in_range_total / hours × gross_margin          (0 if hours == 0)
person's margin      = Σ weight(person, period) / Σ weight(all, period) × period_margin
                       (by hours instead if Σ weight(all, period) == 0, e.g. all
                       hours for invoicing are 0)
person's rate        = person's margin / person's hours on the project
hours_rate_unknown   = person's period hours on services with effort_rate NULL or 0
```

The total attributed per project equals the hours-only slice; the weighting
with the value of the work (hours for invoicing times the rate) only shifts it
between people. Since the slice is proportional to hours, the project's period
rate always equals its all-time rate. Someone whose work is worth more than
the time spent (`hours_for_invoicing > hours`) gets a larger share and so a higher
rate per hour spent, at the expense of the others on the project.

**Worked example.** Project, open, gross margin 60'000, relevant hours 400 →
rate 150/h. In the period Anna logs 20h on a service at 200/h (weight 4'000),
Ben 20h on a service at 0.00/h (weight 20 × 150 = 3'000, counted as "Without
rate").
`period_margin = 40 / 400 × 60'000 = 6'000`.
Anna: `4'000 / 7'000 × 6'000 = 3'428.57` (171.43/h); Ben: `3'000 / 7'000 ×
6'000 = 2'571.43` (128.57/h).

#### Projects table ("Projects"), sorted by period gross margin desc

| Label | Computation |
|---|---|
| Project | project |
| Offered | `offered` (accepted offers per project − the larger of their service third party costs and the logged ones, see `accepted_offers_by_project()`); 0 for closed projects |
| Projected *open* | `projected` = Σ `ProjectedInvoice.gross_margin`, open projects only |
| Invoiced | `invoiced` = SENT/PAID invoices `total_excl_tax` − the larger of invoiced and logged third party costs (`gross_margin_components()`), also invoices dated after today (unlike the budget statistics, key data and the projected vs. invoiced chart, which stop at today) |
| Gross margin *estimated* | `gross_margin` (formula above; incl. budget transfers, floored at 0) |
| Relevant hours | `hours` = `relevant_hours(...)` (offered hours only for open projects) |
| Rate | `gross_margin / hours`; red if < 150 |
| Period hours | Σ hours of all people in the period |
| Period gross margin | Σ attributed person margins = `period_margin`; links to the per-person modal |
| Total row | Σ period hours, Σ period gross margin |

Per-project modal ("User breakdown"): header Gross margin /
Hours (= relevant hours) / Rate; per person Hours, Hours for invoicing
(`HOURS_FOR_INVOICING` in the period), Without rate
(`hours_rate_unknown`: hours on services with an empty rate or 0.00, which
`BASE_HOURLY_RATE` values; unlike "undefined rate" on the project page,
which only counts empty rates), Gross margin (person margin), Rate (person
rate, red < 150); footer shows period totals and the project rate. Note "Hours
on services without rate (empty or 0.00) are valued at 150/h" if any.

XLSX additionally: offered hours (only open projects), logged hours (all
time), period hours for invoicing, period rate (`gross_margin_in_range /
hours_in_range`), hours without rate (valued at 150/h), and per user hours /
hours for invoicing / gross margin / rate / hours without rate.

#### Users table ("Users"), sorted by Delta desc

Everyone who logged hours in the period (also only on internal projects).

| Label | Computation |
|---|---|
| User | user |
| Specialist field | `specialist_field.name`, else "<unknown>" |
| Employment % | the employments' percentages weighted with their calendar days in the period, divided by the period's days (also periods which don't cover whole months, and months of next year) |
| Absence days | Σ absence days in the period (see below) |
| Hours | `hours_in_range` = Σ all hours the person logged in the period on **all** projects (internal ones too) |
| Rate | `gross_margin / hours_in_range`: the overall rate of the person, internal hours included on purpose (not only the rate on profitable projects) |
| Gross margin | Σ the person's attributed period margins over all projects; links to the per-project modal (per project Hours, Hours for invoicing, Without rate, Gross margin, Rate) |
| External % | `100 × external_hours / total_hours` (external = hours on non-internal projects, `workbench/projects/reporting.py:hours_per_type`) |
| Target ext. % | `profitable_percentage = 100 − Σ InternalTypeUser.percentage` over the internal types the user is assigned to (`InternalTypeUser`; its percentage, else the internal type's default). Users assigned to none count as 100 % external. |
| Δ ext. % | `External % − Target ext. %`, red if < 0 |
| Expected rate | `specialist_field.expected_hourly_rate`, else 150 |
| Expected margin | `expected_rate × 8 × max(0, working_days × employment% / 100 − absence_days) × profitable% / 100`, with `working_days = (date_until − date_from + 1) × 250 / 365.24`. Absence days are full days, also for part-time employments (like the annual working time and planning). |
| Delta | `Gross margin − Expected margin`, red if < 0 |
| Total row | Σ employment %, Σ absence days, Σ hours, total rate = Σ margin / Σ hours, Σ margin, total External % from `hours_per_type` totals, Σ expected margin, Σ delta |

Absence days: absences overlapping the period (or without `ends_on` starting in
it) with reason vacation, paid, school, or correction with `days > 0`
(sickness and other are **not** deducted). Each absence's `days` is spread
evenly over its weekdays (Monday to Friday, like planning), and those within
the period are counted (`absence_weekdays()`: absences only on a weekend count
fully on their start day, in the annual working time's months too).

API/XLSX only: `invoiced_per_external_hour = gross_margin / hours_in_range /
(1 − internal_hours / total_hours)` (≈ gross margin per external hour), 0
without external hours.

#### Specialist fields, sorted by rate desc

Σ over the users of the field: Hours (`hours_in_range`), Gross margin,
Rate = Σ margin / Σ hours, External % = `100 × Σ external / Σ total hours`.
Users without a field are grouped as "unknown".

#### Organizations, sorted by rate desc

Per `project.customer`: Σ of the person contributions (margin, period hours) of
its projects; Rate = margin / hours. Internal projects count with their
(usually 0) margin under the own organization.

#### Outreach, sorted by deals per hour desc

Only shown if internal types are marked `is_outreach`. Per person: Outreach
hours = Σ `hours` (not hours for invoicing) logged in the period on projects
with an outreach internal type; Accepted deals = the person's share of
the deals accepted (`closed_on`) in the period, `deal.value` split by
contribution weight like the accepted deals report
(`accepted_deals()["by_user"]`, its offers without deal aren't counted); Per hour = deals / hours ("–" without
hours). Everyone with outreach hours or contributions is listed, those
without outreach hours last (by deals desc). The info button explains the
columns; the rate links to a modal per person with the outreach projects
(hours) and the deals (value, share). The total row sums the rows, deals
without contributions are left out. Deal values are gross margin (without
third party costs), outreach also contains work which serves acquisition only
indirectly (e.g. company communications), and deals are often won long
after the outreach, so the ratio only means something over longer periods.
The section (also in `/api/reports/squeeze/`) shows deal values and
summaries to everyone who sees squeeze, also without the deals feature
(unlike the key data API): squeeze has a small audience.

#### Caveats from the code

- All figures are estimates that should rather underestimate (`relevant_hours`
  docstring, profitability modal "Assumptions").
- Gross margin and relevant hours are all-time, only the slice is per period;
  invoices of the period may be incomplete until the 9th of the next month.
- A rate of 0.00 means "paid elsewhere (package price)", not worthless, hence
  the 150 fallback in the weight.
- Budget transfers move margin so that the source project doesn't get "too high
  a rate and the target project none".
- Third party costs: larger of invoiced vs. logged, because logged costs can't
  be linked to fixed amount invoices and adding both would double count.

Code: `workbench/reporting/squeeze.py:squeeze_data`, `:outreach`, `:build_xlsx`,
`:gross_margin_components`, `:hours_components`, `:third_party_costs_components`,
`:relevant_hours`, `:working_days_estimation`;
`workbench/reporting/views.py:squeeze_view`;
`workbench/templates/reporting/squeeze.html`;
`workbench/reporting/api.py:squeeze_api`;
`workbench/projects/reporting.py:hours_per_type`;
`workbench/awt/reporting.py:employment_percentages`.

---

### Project profitability modal

URL `projects_project_profitability` (`/projects/<pk>/profitability/`,
`controlling_only`, button shown with feature `CONTROLLING`). The same dict
also feeds the project detail page (warnings about projected invoices) and
`gross_margin` in `GET /api/projects/stats/` (`CONTROLLING`, fields
gross_margin, rate, offered, projected, invoiced, budget_adjustment, quantized
to 0.01; `amounts.sold` includes the budget adjustment too).

The other figures of `GET /api/projects/stats/` (and `summary/` below it,
without services, people and invoices) are those of the project
budget statistics up to today, plus:

| Field | Computation |
|---|---|
| `hours.accepted` | `hours_accepted_offered` below; `hours.offered` are all budgeted hours |
| `amounts.accepted` | total of the accepted offers (`accepted_offers_by_project()`), `amounts.sold` without budget transfers |
| `amounts.time_cost` | Σ `effort_rate × hours`: the time spent, while `effort_cost` uses `HOURS_FOR_INVOICING`. Hours without rate aren't valued in either (`hours.logged_rate_undefined`) |
| `amounts.own_cost` | Σ `LoggedCost.cost` − Σ `LoggedCost.third_party_costs`, invoiced or not; `amounts.third_party_costs` are only those not invoiced yet |

Answers: how profitable is this single project over its whole life, overall
and counting accepted offers only.

`project_gross_margin(project)`:

| Label | Computation |
|---|---|
| **Gross margin** section | |
| Accepted offers | `offered` (accepted offers − the larger of their service third party costs and the logged ones); shown also for closed projects with "(not used for closed projects)" |
| Projected invoices | `projected` (0 for closed projects) |
| Invoiced | `invoiced` (SENT/PAID − the larger of invoiced and logged third party costs), invoices dated after today included |
| Budget transfers | `budget_adjustment` (only shown if ≠ 0) |
| Gross margin | `max(max(offered if open else 0, projected, invoiced) + budget_adjustment, 0)` |
| **Hours** section | |
| Budgeted hours | `hours_offered` = budgeted service hours (displayed for closed projects too, but not used there) |
| Hours logged on these services | `hours_logged_budgeted` |
| Hours logged on other services | `hours_logged − hours_logged_budgeted` |
| Relevant hours | `relevant_hours(hours_offered if open else 0, hours_logged, hours_logged_budgeted)` |
| Rate (overall rate) | `gross_margin / hours` |
| **Accepted offers only** (shown if `offered` ≠ 0) | |
| Gross margin | `offered` (no budget adjustment, no max(); also for closed projects) |
| Offered hours | `hours_accepted_offered` = Σ `service_hours` of budgeted services of accepted offers; with an accepted budget retainer offer also of the services without offer, which their budget pays for (retainer services themselves are never budgeted) |
| Logged hours | `hours_accepted_logged` = Σ hours logged on services of accepted offers (optional services included; with a retainer also on services without offer) |
| Relevant hours | `relevant_hours(hours_accepted_offered, hours_accepted_logged, hours logged on budgeted services of accepted offers)` |
| Rate (rate on accepted offers) | `offered / hours_accepted` |

Overall rate vs. accepted-offers rate: the overall rate divides the best
margin estimate by all budgeted hours (offers not yet accepted and services
without offer included, though their amount is not) plus unbudgeted logged
hours; the accepted-offers rate uses only accepted offers' amount and hours,
"how profitable the project is if no further offers are accepted and no work
happens outside of the accepted offers" (modal text).

Squeeze uses the same overall rate; it has no accepted-offers rate.

Code: `workbench/reporting/squeeze.py:project_gross_margin` (`:projects_gross_margin` for several projects, e.g. the API's project stats);
`workbench/projects/views.py:ProjectProfitabilityView`, `:ProjectDetailView`;
`workbench/templates/projects/project_profitability.html`;
`workbench/projects/api.py:_stats_figures`; also used by
`workbench/projects/forms.py` (budget transfer form: "Available" =
`project_gross_margin(project, without_transfer=edited)["gross_margin"]`, the
gross margin with all other transfers; larger amounts only get a warning, the
cap is what has been invoiced, see [Budget transfers](#budget-transfers)).

---

### Labor costs

Web: `report_labor_costs` (`/report/labor-costs/`, `labor_costs_only`, i.e.
feature `LABOR_COSTS`). No API, no CLI. Default period: the current week
(Monday–Sunday, `DateRangeFilterForm`). Modals via `?project=<id>`,
`?cost_center=<id>`, `?users=all` (all render `labor_costs_by_user.html`).

Answers: what the hours logged in the period cost in salaries, per cost center
and project, against a rough revenue.

Basis: `LoggedHours` with `rendered_on` in the period, joined to the person's
`Employment` valid on `rendered_on` (`date_from ≤ rendered_on ≤ date_until`),
which supplies `hourly_labor_costs` (HLC) and `green_hours_target` (GHT, both set
or both empty; anonymizing users empties them). Uses `hours`, not `hours_for_invoicing`. Raw SQL in
`LABOR_COSTS_SQL` / `REVENUE_SQL`.

| Label | Computation |
|---|---|
| Project / cost center row ("No cost center defined" if none) | projects grouped by `project.cost_center`, cost centers ordered by id (none last), projects by net cost desc; cost center rows and Total are sums |
| Hours | Σ hours in the period |
| Undefined rate | Σ hours without an employment with HLC on that day |
| Net cost | Σ `hours × HLC` |
| Productivity costs | Σ `hours × HLC × 100 / GHT` (labor cost grossed up for the share of productive "green" hours) |
| Third party costs | Σ `LoggedCost.third_party_costs` (not NULL) with `rendered_on` in the period |
| Cost | `productivity costs + third party costs` (template `addf`) |
| Revenue | Σ per entry max(`hours × HLC`, `HOURS_FOR_INVOICING × service.effort_rate`) (missing values count as 0) + Σ `LoggedCost.cost` with `rendered_on` in the period |

User modal ("Labor costs"): per user Hours, Undefined rate, Net cost,
Productivity costs for the selected project / cost center / everything, plus
a third party costs row and a total row.

Caveats: hours without HLC add to hours but not to costs; revenue values
work at least at its labor cost (so work at 0.00/h still counts at cost).

Code: `workbench/reporting/labor_costs.py:_labor_costs_by_project_id`,
`:labor_costs_by_cost_center`, `:labor_costs_by_user`;
`workbench/reporting/views.py:labor_costs_view`;
`workbench/templates/reporting/labor_costs.html`,
`workbench/templates/reporting/labor_costs_by_user.html`;
`workbench/awt/models.py:Employment`.

## Time and people

Productivity in the sense of the `PRODUCTIVITY` feature ("Productivity") is the squeeze report (`report_squeeze`, `/api/reports/squeeze/`), see [Squeeze](#squeeze).

---

### Annual working time

- Where: web `/report/annual-working-time/` (`awt_year_report`, `workbench/awt/views.py:annual_working_time_view`), with `?year=`, `?user=<id>|active` and `?export=pdf` (one PDF, or a ZIP of PDFs plus an XLSX sheet "Running balance" and a holiday list, `workbench/awt/pdf.py:annual_working_time_pdf`). API: `GET /api/reports/working-time/?year=&user=&all=&weekly=` (`workbench/awt/api.py:working_time`), CLI `wb reports working-time`.
- Access: your own report needs no feature. Everyone sees the summary of everyone (web `active`, API `all` with `summary`) of the current and the previous year for planning (older years need `PERSONNEL_ADMINISTRATION`; the web shows your own report instead, the API answers 403): employment, balance as of the cutoff and its trend, vacation days left and planned, other planned absences and the vacation planning warning. The details of others (monthly figures, absences, sickness days, unconfirmed paid leave, the company-wide tiles and the PDF/ZIP) require `PERSONNEL_ADMINISTRATION`; without, the web ignores `?user=<id>` and shows your own report, the API answers 403 and returns `all` without `users`.
- Answers: did the person work their target time this year, counting absences, and how many vacation days are left?
- Anonymized users (`User.anonymized_on`, `workbench/accounts/anonymize.py`) are left out (`active_users()`): their absences are deleted. In years with employments of anonymized users the summary hides the company-wide tiles and the totals row and says how many are missing (`anonymized_users_count()`), the API (`all`) in its `warnings`. Their employments stay, so the FTE of key data and squeeze don't change; squeeze doesn't go back more than ten years (see [Squeeze](#squeeze)), its expected figures read their absences and internal types.

#### Inputs
- `Year` per working time model (WTM) and year: `january…december` = target days for full-time employment ("Target days for full time employment"; `create_holidays` fills these with the weekday count) and `working_time_per_day` (wtpd). Years with wtpd ≤ 0 are reported as misconfigured and skipped. Users without a `Year` for their WTM show up as warnings and are left out.
- `Employment`: `date_from`, `date_until` (default `date.max`), `percentage`, `vacation_weeks` (for a full year). Saving an employment cuts the previous one off the day before; the saved one stays as it is, overlapping a later employment is a validation error (change the later one first; the user's admin page checks with the starts entered in the same save where they move later).
- `Holiday` per WTM: `date`, `fraction` (e.g. 0.25 for Maundy Thursday), `kind` public/company. They are generated by `workbench/awt/holidays.py:get_public_holidays` + `get_zurich_holidays` (Easter by Lichtenberg's formula; Sechseläuten and Knabenschiessen are 0.5) through `workbench/awt/tasks.py:create_holidays` for this year and the next two years.
- `Absence`: `starts_on`, `ends_on` (optional), `days` (working days as entered, not scaled by percentage), `reason`. The reason `other` sets `is_working_time=False`, and those absences don't count ("Only shown for completeness"). Start and end must be in the same year.
- `VacationDaysOverride` per user and year: `absolute` (replaces) or `relative` (adds days).

#### Per month m (all 12 months, summed over the employments in that month)
`partial = calendar days employed in m / calendar days of m` (`monthly_days`, `days_per_month`). `pct = percentage/100`.

| Figure | Computation |
|---|---|
| Target days for full time employment | `Year.<month>`, shown as is |
| Public holiday days / company holiday days | `Σ fraction` of the WTM's holidays of that kind on weekdays (Mon–Fri) **within the employment period** (`holiday_days_by_month`), at most one day per date (several holidays on the same day count once). Not scaled by pct. |
| Pensum | `Σ 100 × pct × partial`. The total column is the 12-month average. |
| Vacation days available | `Σ vacation_weeks × 5 / 12 × pct × partial`. The total is replaced or adjusted by the override ("Vacation days override"). |
| Target time | `Σ (Year.month × partial − (public + company holiday days in the employment)) × pct × wtpd`. Holidays are not scaled by `partial` because they are already restricted to the employment. |
| Vacation days taken, sickness days, paid leave, school attendance of apprentices, working time correction | `Σ absence.days` per reason (`absence_<reason>`) for absences with `starts_on` in the year and `is_working_time`. Absences spanning months are split **by calendar days**: `days × calendar_days_in_month / total_calendar_days`. Absences only on a weekend aren't split, they count in their start month (like `absence_weekdays()`). Employments aren't checked: absences outside them count against a target of zero, so the absence form warns about them (`outside-employment`, only for users with employments). |
| Vacation days correction | Vacation absences are processed in `starts_on` order, per month chunk `d`. If `d > remaining` then `correction += remaining − d` (≤ 0), and then `remaining = max(0, remaining − d)`. `remaining` starts at the available vacation days (after the override). Vacation beyond the entitlement doesn't count as working time. |
| Countable absence hours | `(vacation + sickness + paid + school + correction + vacation_days_correction) × wtpd` |
| Logged hours | `Σ LoggedHours.hours` with `rendered_on` in that month |
| Working time | `logged hours + countable absence hours` |
| Balance per month | `working time − target time` |
| Running balance | cumulative sum of the monthly balances from January. The total is `Σ` of all 12 months, rounded to 0.1 (`Z1`). |
| Vacation days credit | `remaining` after all vacation, if > 0. The display is rounded **up** to 0.01. |
| Balance | `Σ monthly balances + wtpd × vacation days credit`. "balance_days" = `balance / wtpd`, rounded up to 0.01. |

As of figures (`balance_cutoff`, `vacation_days_taken_and_planned`); hours and vacation days are separate, unused vacation days can't be converted into hours:

- `as_of` = the end of the last completed month for the current year, December 31 for past years, none for future years and in January.
- `balance_as_of` = the running balance at the end of the month of `as_of` (hours logged in advance in later months don't count).
- Expected balance (`expected_balance()`, only the web report of a person, in the current year if employed in the current month) = the running balance at the end of the current month (everything entered so far against the month's full target, "without further hours") + the target time left from today: Σ over the month's remaining weekdays including today of `wtpd × percentage/100 × (1 − holiday fraction)` − absences (spread over their weekdays less holidays; corrections are left out, absences which aren't working time free at most the day's target) − hours logged from today on. Neither today nor the total goes below 0, so overtime today raises the expected balance. Part-time employments count evenly on all weekdays, so the hours left may be off within a week, and until the end of the month after a full day off which isn't working time (it frees at most the day's even share). Vacation days left aren't included.
- `vacation_days_taken` = `Σ days` of vacation absences ending today or earlier, `vacation_days_planned` those starting after today. A vacation spanning today is split by weekdays (`absence_weekdays()`; one only on a weekend counts on its start day). Rounded to 0.01.
- `vacation_days_left` = available vacation days (after the override) − taken − planned, may be negative. Rounded to 0.01.
- `absences_planned` ("other planned absences") = days of sickness, paid leave, school and `other` absences (not working time, e.g. unpaid leave) after today, split like vacations. Corrections are left out, they aren't absences.

The web report of a person (`workbench/awt/charts.py`) shows these as tiles, the running balance per week (`working_time_by_week`, weeks after `as_of` lighter) with dashed lines at ±40 h (`BALANCE_LIMIT`, the limit of the contracts, only a hint), and per month the logged hours and countable absence hours by reason (vacation less the vacation days correction) against the target time, and hatched on top the absences which aren't working time (`absence_other`, split between months like the others; only for information, they count nowhere). The monthly table above is in the collapsed "Details" section, the PDF is unchanged.

The overview of everyone (`?user=active`, `workbench/awt/views.py:overview`) lists one row per person (active people first): pensum, `balance_as_of` (beyond ±40 h marked), a sparkline of the running balance up to `as_of`, vacation days left and planned, sickness days, and notes (vacation planning, unconfirmed paid leave, inactive), with a totals row. Tiles above it: sickness days, plus "Estimated X days per full time equivalent per year" = `Σ sickness days / (Σ working time / 250 / 8)` (hard-coded 250 days × 8 h), paid leave, school attendance, working time correction and the vacation days taken. Hours and vacation days are never added up here.

Vacation planning warning ("Vacation planning!", `vacation_planning_warnings`, only for active users). It fires if `Σ planned vacation days / available days < 0.5` ("Less than half of all vacation days planned."), or if the vacation absences contain no two weeks in one piece (`two_consecutive_weeks()`: adjacent absences join, weekends between and around them count, public holidays don't, so enter one absence across them; a span of at least 14 calendar days, `ends_on − starts_on ≥ 13`, not across the year end). The second check is only made if vacation entitlement exists in more than 6 months.

Monthly warning mails (`annual_working_time_warnings`, `workbench/awt/tasks.py:annual_working_time_warnings_mails`) go out on the day the previous month gets locked. They cover active users employed during last month (not those who already left, their balance doesn't change anymore) without `DISABLE_AWT_MONITORING` whose `|running balance at the end of last month| > 40 h`.

#### Weekly view (API `weekly=true` and the web report's balance chart, `working_time_by_week`)
This view covers January 1 up to today, per Monday-week. Each weekday contributes `target = wtpd × percentage/100 × (1 − min(Σ holiday fractions that day, 1))` per employment that covers it. Hours are logged hours. Absences (`is_working_time`) are spread evenly over the weekdays they span (`absence_weekdays()`, weekend-only absences on their start day), `days / n_weekdays × wtpd`, and only days ≤ today count. `delta = hours + absences − target`, and `running_delta` is its cumulative sum. There is no vacation correction or credit, and the view uses weekdays instead of `Year.months`.

#### Worked example (made-up)
Assume wtpd = 8 h and March has `Year.march` = 22 days. The person works 80% all year with 5 vacation weeks. There is one public holiday (fraction 1, a Monday) in March, and a vacation from Tuesday to Friday of the same week. The person logged 110 h in March.
- Target time March = (22 × 1 − 1) × 0.8 × 8 = **134.4 h**
- Vacation days available per month = 5 × 5 / 12 × 0.8 = 1.667, which makes **20 days** per year
- The vacation: absence days are full days at wtpd, so the four weekdays at 80% are entered as `days = 3.2` (4 × 6.4 h = 25.6 h = 3.2 × 8 h). Countable absence hours = 3.2 × 8 = **25.6 h**
- Working time = 110 + 25.6 = 135.6 h. **Balance per month = 135.6 − 134.4 = +1.2 h**
- The week view of that week: target = 4 weekdays × 6.4 = 25.6 h, and the 3.2 vacation days are spread over the 4 weekdays they span = 0.8 days/day × 8 h = 25.6 h, the week is even.
- Year end: suppose these were the only vacation days. Then the credit is 20 − 3.2 = 16.8 days, and `balance = Σ monthly balances + 16.8 × 8 = Σ + 134.4 h`.

#### Caveats (from code and template)
- "Monthly sums may not be exact: absences spanning month boundaries are split by calendar days, not by working days. The annual total is correct." (template note)
- The employment `partial` factor is calendar days, not working days.
- Future months of the current year already carry their full target. So the "Net work hours" total / "Balance" mid-year is strongly negative, and only the running balance up to the current month is meaningful during the year (unclear whether this is intended).
- Older `Year.months` values may have had holidays baked in. `manage.py import_holidays` raises them back towards the weekday count so that holidays aren't subtracted twice (`workbench/management/commands/import_holidays.py:_adjust_year_months_smart`).

Code: `workbench/awt/reporting.py:annual_working_time`, `Months`, `holiday_days_by_month`, `holidays_of_year`, `working_time_by_week`, `vacation_planning_warnings`, `annual_working_time_warnings`. Helpers: `employment_percentages`, `full_time_equivalents_by_month`, `workbench/awt/utils.py:monthly_days`.

---

### Green hours

- Where: `/report/green-hours/` (`report_green_hours`), `GET /api/reports/green-hours/`. Feature: `CONTROLLING`.
- Answers: how much of each person's logged time in the period was within budget, beyond budget, maintenance or internal.

Project factor, computed over **all time** rather than the period:
`budget = Σ service_hours` of non-optional services whose offer is either absent or (not declined **and** not a budget retainer). Offers in preparation or offered count. `logged = Σ hours` of all logged hours on the project. `factor = budget / logged` if that is < 1, else 1. Projects without any qualifying service have a NULL budget, which means factor 1.

This is intended: green hours only say whether the hours fit the planned budget, so projects without budgeted services count as profitable and offers which aren't accepted yet count as budget. Whether the hours are paid for is only known once they are invoiced, which is what squeeze looks at.

Since the factor covers all time, past months change with the offers: closing a project (by hand or by the closing task) declines sent offers nobody answered, their services stop counting as budget and hours of past months move from profitable to overdrawn. (Without any other budgeted service it's the other way round: the budget is NULL again and all hours count as profitable.) Mark the offers accepted before closing if they were.

| Figure | Computation (hours in the period, per user) |
|---|---|
| Profitable | `factor × hours` on Order projects |
| Overdrawn | `(1 − factor) × hours` on Order projects |
| Maintenance | hours on Maintenance projects |
| Internal | hours on Internal projects |
| Total | sum of the four |
| Green | `100 × (profitable + maintenance) / total` |
| external_percentage (API only) | `100 − 100 × internal / total` |

The users are the filter's users, or everyone who logged hours. The total row (key 0) sums the listed users, and rows with total 0 are dropped. Per-column percentages in the template are `x / total`.
`green_hours_by_month()` (same file, used by key data) gives the same figures per calendar month for all users with `p.type='order'`, `overdrawn = total − green − maintenance − internal`, and the percentage rounded to integers.
Code: `workbench/reporting/green_hours.py:green_hours`, `green_hours_by_month`.

---

### Hours per customer

- Where: `/report/hours-per-customer/` (`report_hours_per_customer`), `GET /api/reports/hours-per-customer/`. No feature, any logged-in user.
- Answers: who logged how many hours for which customer in the period.
- `Σ hours` (`?hours=invoicing`, `wb --for-invoicing`: `Σ HOURS_FOR_INVOICING`, chosen in a low-key menu in the page header) grouped by `service.project.customer` and `rendered_by`, with `rendered_on` in the period and optional user filter. Internal projects count under their customer (usually the own organization). Customers are sorted by total, descending. The users columns are those with hours in the period. Totals: per customer, per user and overall.
- Code: `workbench/projects/reporting.py:hours_per_customer`.

---

### Hours per type

- Where: `/report/hours-per-type/` (`report_hours_per_type`), `GET /api/reports/hours-per-type/`. Feature: `CONTROLLING`.
- Answers: how each person's hours split between external work and the internal types, compared with their target shares.

| Figure | Computation |
|---|---|
| External (hours) | hours on non-internal projects (Order + Maintenance) |
| per internal type (hours) | hours on internal projects grouped by `project.internal_type` |
| Target value, internal type | `InternalTypeUser.percentage` (the user's own value, or the type's default if empty), 0 if not assigned |
| Target value, external | `100 − Σ` of the user's internal target values |
| Reached | `100 × hours of the type / user's total hours` |
| Total / external / internal | per user and summed over users |
| Target value, total row | the users' target values weighted with their total hours in the period, `Σ (user's hours × target value) / Σ hours`: the shares if everyone reached their own |
| Reached, total row | `100 × hours of the type / all users' hours` |

Periods before `complete_since()` are refused like squeeze's (`hours_per_type_too_far_back()`): the internal types of anonymized users are gone. The target values are today's for any period.

Highlights: external is green if reached ≥ target value and orange if it is more than 10 points below. Internal types are blue if above and orange if below half. The last internal type turns orange if it is more than 5 points above. The target percentages are not scaled by employment.
Code: `workbench/projects/reporting.py:hours_per_type`, `highlight_external`, `highlight_internal`.

---

### Logging statistics

- Where: `/report/logging/` (`report_logging`), `GET /api/reports/logging/`. Feature: `CONTROLLING`. All users, no team filter.
- Answers: how much, how promptly and with which breaks people log their time.

| Figure | Computation (logged hours with `rendered_on` in the period) |
|---|---|
| Count / Sum / Average | `COUNT(hours)`, `SUM(hours)`, `AVG(hours)` per user. The total average is `Σ sum / Σ count`. |
| Point in time of logging | `AVG(created_at − (rendered_on + 12 h))` in hours: "Same day" if < 8 h, "Next day" if < 30 h, otherwise "Late" (shown in days) |
| Days with insufficient breaks | days with logged hours where `hours > 9 and breaks < 60 min`, `> 7 and < 30 min`, or `> 5.5 and < 15 min` (more than, like the law). Breaks are `logbook_break` per day of `starts_at`. The figure is shown as "X of Y logged days", with a warning if the ratio is > 20%. Only for users with `BREAKS_NAG` (null in the API otherwise, left out of the total); the column is hidden if nobody listed has it. |

Code: `workbench/logbook/reporting.py:logbook_stats`, `mean_logging_delay`, `classify_logging_delay`, `logged_hours_stats`, `insufficient_breaks`.

---

### Planning vs logbook

- Where: `/report/planning-vs-logbook/` (`report_planning_vs_logbook`), `GET /api/reports/planning-vs-logbook/`. No feature. Users come from the filter, or all users.
- Answers: per customer, how the logged hours compare with the planned hours in the period.

| Figure | Computation |
|---|---|
| Planned | `PlannedWork` of the users (provisional included, any project state). `planned_hours / n_weeks / 5` per weekday, times the number of weekdays of that week inside the period, so partial first and last weeks are prorated. Grouped by `project.customer` and week. |
| Logged | `Σ hours` of the users' logged hours in the period by `project.customer` and week (internal projects included); `?hours=invoicing` (`wb --for-invoicing`): `Σ HOURS_FOR_INVOICING`, then diff, allocation and the overall ratio compare planned time with the value of the work |
| Diff | `logged − planned`. Red if `|diff| ≥ 16 h` or `≥ 20%` of `max(planned, logged)`, orange if `≥ 8 h` or `≥ 10%`, and orange if one side is zero. Rows are sorted by `|diff|`. |
| Allocation | `(logged_c / total_logged) / (planned_c / total_planned) × 100`, rounded to an integer. It is ∞ (None) if there are logged hours without planned hours, and 0 if nothing was logged. Red at ≥ 20 points from 100, orange at ≥ 10. Rows are faded if `planned_c < 0.25 × √total_planned`. |
| overall ratio (`logged_percentage`) | `total_logged / total_planned × 100`, rounded to an integer |

Code: `workbench/planning/reporting.py:planning_vs_logbook`, `_add_allocation`, `_diff_css_class`.

---

### Planning capacity (Remaining capacity per week)

- Where: the user planning (`/users/<pk>/planning/`, `accounts_user_planning`) and the team planning (`/teams/<pk>/planning/`, active members, plus those who left with planned work in the shown weeks, overbooked after their employment ended) use the range today − 14 days … the end of the week two years ahead (`WEEKS_AHEAD`, as far as work and milestones may be planned), and the retrospective uses −180 … +14 days. API: `capacity` in `GET /api/planning/export/` when users or a team are given (active ones, plus those who left with planned work in the period, like the team planning). XLSX export sheet "Capacity Analysis" ("Total Capacity"). Label from `djangojs.po`. No feature.
- Answers: how many hours per week each person still has free after planned work, absences and holidays (negative means overbooked).

Per user and week (Monday to Friday), over all employments touching the week (`date_until` inclusive):

```
working_days = Σ percentage / 100 × (weekdays of the week within the employment
                                     − Σ min(Σ holiday.fraction per day, 1) on those days)
capacity = working_days × planning_hours_per_day
         − Σ planned_hours / cardinality(weeks)              (all PlannedWork of the user with that week)
         − Σ absence.days × planning_hours_per_day
             × employed weekdays of the absence in that week / its weekdays   (no corrections)
```

- `planning_hours_per_day` is a per-user field (default 8), separate from the WTM's `working_time_per_day`.
- Planned work counts whether it is provisional or not and whatever state the project has, distributed evenly over its weeks. Planned work stores either its total or its hours per week, never both; with hours per week the total is computed on the fly, `planned_hours = hours_per_week × number of weeks` (`PlannedWork.planned_hours`, `PLANNED_HOURS` in queries, `coalesce()` in the raw SQL). Resizing this work changes the total. For work entered as a total, resizing changes the share per week.
- Absences of all reasons count (including `other`) except working time corrections (`correction`), which aren't absences. Their days are not scaled by the percentage (days as entered) and are distributed over their weeks by the weekdays (Monday to Friday, holidays not left out) they cover in each week, from `starts_on` to `ends_on` (`starts_on` if there is no end date): an absence from a Friday to the Monday two weeks later takes 1/7, 5/7 and 1/7 of its hours. Absences only on a weekend count in their week, in the shown absences too (`absence_week_shares()`). Only weekdays within an employment are subtracted (weekend-only absences if their week's days are): days without employment have no working days already, so an absence after someone left doesn't lower the capacity twice. The absences shown in the planning (their hours per week) count the same days (`absence_week_shares(employed=...)`), weeks without such days show none; people without any employment (e.g. freelancers) see their absences with all their days.
- Holidays: those of the user's WTM on the weekdays of an employment (both kinds), scaled by that employment's percentage. A public and a company holiday on the same day free it only once, like in the annual working time.
- Weeks without an employment (e.g. after someone left) have no working days: their capacity is minus the planned work, so it shows as overbooked. Employments starting or ending during a week count for their weekdays only, e.g. a change from 50% to 100% on Wednesday gives 2 days at 50% and 3 at 100%.
- `total` = sum over users per week.

Worked example (made-up): 80%, `planning_hours_per_day` 8. In this week there is a public holiday on Monday (fraction 1), a vacation from Tuesday to Wednesday (`days = 2`, `ends_on` set), and planned work of 30 h spread over 3 weeks.
working days `0.8 × (5 − 1) = 3.2`, `3.2 × 8 = 25.6` − `30 / 3 = 10` − `2 × 8 = 16` = **−0.4 h** (slightly overbooked).

The display rows "absences" and "by week" in the same planning (`add_absences`, `add_public_holidays`) are computed in Python and distribute absences over their weeks the same way, also over the weeks which aren't shown.
Code: `workbench/planning/reporting.py:Planning.capacity`, `Planning.add_absences`, `Planning.add_public_holidays`, `user_planning`, `team_planning`. API: `workbench/planning/api.py:planning_export`.

### Workload report

- Where: the `workload` management command mails a spreadsheet (`--mailto`) for the active users, this week and the next 26 weeks, per user and per specialist field, also averaged over four weeks. No feature.
- Per user and week: external and internal planned work (`planned_hours / len(weeks)`, internal = projects of type internal), absences and holidays in planning hours, plus `5 × employment % × (8 − planning_hours_per_day)` internal hours (the rest of an 8-hour day).
- Absences are spread over their weeks by weekdays and working time corrections left out, holidays on weekends don't count and a day is free at most once, like the planning capacity (`absence_week_shares()`).
- workload = 100 × (external + internal + absences) / (5 × employment % of the week's month × 8); empty without employment. Specialist fields sum hours and capacities of their users.
- An approximation by month (decided): the employment percentage, the internal hours and holidays use the month's average percentage, so weeks before an employment starts or after it ends in the same month get a workload, and holidays there count, unlike in the planning. The four-week averages are empty when one of their weeks is; the last group has the remaining weeks.

Code: `workbench/management/commands/workload.py`.

### Workbench Wrapped

- Where: web `/logbook/wrapped/` and `/logbook/wrapped/<year>/` (`logbook_wrapped`, `workbench/logbook/wrapped.py`), linked on the dashboard from December 10 to January 10 (`offered_year()`, while `ON_DASHBOARD` is set). Without `<year>` the current year from November on, else the previous one (`default_year()`). No feature, everyone sees only their own year; the team card has company-wide totals. No money, and few figures on purpose: it should be fun and surprising, the reports have the facts.
- Inputs: the person's logged hours with `rendered_on` in the year, vacation absences starting in the year.
- Hours and entries. The longest day (most hours) only shows when it has more than 12 h, with a hint that it may be a few days logged at once.
- Words: the descriptions split into words of at least four letters, numbers, German and English stop words and the words of the customers' names left out (`words()`); the most frequent and the three after it.
- Projects and customers leave out internal projects: the loyal project has entries in the most ISO weeks (ties: more entries); the favorite customer and the two after it by entries.
- Starring: the two service types with the most hours, the main and the supporting role (`roles()`). Services only keep the effort type as free text, it is matched with the service types' titles (case-insensitively, else the title it begins or which begins it, for older titles); flat rates and services without effort type are left out, and the card too when less than a tenth of the hours remain.
- Behind the scenes: the internal type where the person went furthest beyond the average (`internal()`): its share of the person's internal hours divided by its share of everyone's internal hours in the year, at least 8 hours and a factor of at least 1, else no card. The internal type with the most hours company-wide (the catch-all everybody has) is left out. With the internal types' emojis of the celebrations.
- Most chopped-up day: the weekday with the most entries per day with entries (bars relative to it), the calmest day the one with the fewest, of the weekdays Monday to Friday worked at least five times (`calm_weekday()`).
- Logging habits use `created_at` in Zurich time: the most frequent hour, the largest delay in days (shown from 7 days). Streak: the longest run of weekdays with entries, weekends neither count nor break it.
- Soul animal, the first rule which applies (`ANIMALS`): squirrel (≥ 30% logged three or more days later), owl (≥ 15% logged from 19 to 5 o'clock), rooster (≥ 10% from 5 to 8 o'clock), beaver (≥ 35% of the entries on one project, internal ones included), hummingbird (≥ 6.5 projects per day with entries), ant (streak ≥ 30), else dolphin.
- Buddy: the active user with entries on the most of the person's projects in the year (ties: more entries), internal projects left out (everyone shares them).
- Team: hours of everyone, the number of people and the three most frequent words.
- Sayings for the next year are templates filled with these facts, shuffled with the user and the year as seed.

## Deals

### Accepted deals

Web: `/report/accepted-deals/` (`report_accepted_deals`), feature DEALS; per-user modal `accepted-deals/deals/?user=ID`. API: `GET /api/deals/stats/` → `accepted` (DEALS; the `users` filter selects the deals they contribute to and counts the users' shares, in `by_user`, the totals and by value type and month, like the web interface filters deals by contributor; accepted offers and maintenance without deal by their owner, declined deals by contributor). `workbench/deals/reporting.py:accepted_deals`, `workbench/deals/api.py:deal_stats`
Answers: what value of deals was won in the period, per value type, month and person, vs. targets.

Deals: status ACCEPTED, `closed_on` in [Date from, Date until] (default this week Mon–Sun). `Deal.value` = Σ of its `Value.value` rows (recomputed on save unless `skip_value_calculation`). Changing a deal between accepted and declined dates it today unless another date is entered, so that past months don't change; declining an accepted deal warns (`deal-accepted`) like reopening it.

Accepted offers (`offers_beyond_deals()`, `specs/deals-projects.md`; follow-up orders are often accepted without a deal): deals belong to one project (`Deal.project`). Per project, the accepted offers (by `closed_on`, then ID; not on internal projects: like all reports, by the project's current type, so changing a project's type changes past months, here and for maintenance without deal) count where their cumulative gross margin exceeds the values of all accepted deals of the project (also those accepted earlier or later, declined deals cover nothing): each offer counts `won` = the part beyond the deals and the offers before it (`offers_beyond()`, also on the deal page: offers with a negative gross margin count nothing and don't take back what earlier ones counted, later offers count beyond the highest total so far), in its month and for its owner (`owned_by`, also for the users filter); offers of projects without accepted deal count in full. Projects with an open deal wait for it (their offers count nothing yet, else months would change once the deal is accepted). The comparison runs over all time, so months change when a deal is accepted later. Amounts are `total_excl_tax` without the `third_party_costs` of their non-optional services (`Offer.gross_margin`, also in the API: the discount is already deducted, third party costs aren't discounted; gross margin, like deal values, which don't contain third party costs either). They have no value type and no target. Offers covered completely by their project's deals aren't listed. The deal list labels them "Offer beyond deals" when the project has accepted deals. Until December 2026 deals were linked to offers and projects; the migration turned the links into the deal's project and split deals linked to several projects into one deal per project (values divided by the accepted offers, else by the offers, else evenly). API: `accepted.offers_without_deal` with `won`, `beyond_deals` (`gross_margin` stays the offer's whole gross margin), `by_month[].offers_without_deal`.

Maintenance without deal (replaces deals created only for the statistics, e.g. quarterly catch-all deals): the invoiced gross margin of `gross_margin_components()` (squeeze; Σ `total_excl_tax` of invoiced invoices minus the larger of invoiced and logged third party costs, so that final invoices repeating the third party costs of their down payments don't deduct them twice) at the end of each month of the period minus at the end of the month before (the period's start for the first month), for `MAINTENANCE` projects with invoiced invoices (SENT/PAID, all types) with `invoiced_on` in the period or logged third party costs with `rendered_on` in the period (so that the months add up to longer periods; projects whose logged costs change nothing aren't listed), without accepted offer and without deal, not the project of an open or accepted deal (`Deal.project`; declined deals don't cover anything, like with accepted offers); attributed in full to the project's owner (also for the users filter), each month gets its growth (logged third party costs may make it negative). No value type, no target. Projects with an accepted offer count through the offer, invoiced work beyond it isn't counted (underestimates); accepting the first offer therefore takes the maintenance out of its months, also past ones, and warns (`counted-on-own`). Deals selling maintenance or a mandate without offer belong to the project, then the deal counts instead. API: `accepted.maintenance_without_deal`, `by_month[].maintenance_without_deal`.

In other words, maintenance without deal counts when it's invoiced, not
when it's logged or sold:

- An invoice counts once it's sent (or paid), in the month of its invoice
  date. Invoices in preparation don't count yet; an invoice set back to in
  preparation or cancelled drops out again. Credits are deducted.
- It counts with its gross margin: the total excl. tax after the discount,
  without the invoice's third party costs. Hours logged but not invoiced
  yet don't count. Third party costs logged beyond those invoiced are
  deducted once something has been invoiced: the gross margin is never
  below zero (`gross_margin_components()`), so costs logged before the
  first invoice are deducted from it, the totals agree.
- The whole amount is credited to the project's owner, not to the people
  who logged the hours.
- The project drops out as soon as it has an accepted offer (the offer
  counts instead, when it's accepted) or an open or accepted deal (the
  deal counts instead, when it's accepted). This also removes invoices of
  earlier periods from the report, so figures of past periods can change.
  A maintenance contract sold with a deal should therefore be the deal's
  project so that it's counted once, with the deal.
- There's nothing to maintain by hand: every maintenance project
  (project type "Maintenance") qualifies automatically.

| Figure | Computation |
|---|---|
| Month × value type cells | Σ Value.value per value type, by month of `closed_on`. The web shows this table in TCHF (one decimal), the lists below in whole francs; the API keeps cents. Columns: value types occurring in the deals plus all value types with a `weekly_target`, also archived ones: remove the target when archiving a value type. |
| Month "Offers without deal" | Σ `won` of the month's offers: their gross margin beyond the accepted deals of their project (column only shown if there are any). |
| Month "Maintenance without deal" | Σ invoiced in the month on maintenance projects without deal (column only shown if there are any). |
| Month "Total" | Σ of the month's values, offers and maintenance without deal included. |
| Total row per type | Σ over months; pie = sum vs. target. |
| Total row, overall cell | `stats.sum` = Σ Deal.value of the deals + Σ `won` of the offers + Σ maintenance without deal (both without third party costs); the pie compares it with the target. |
| Target (n weeks) | Per type: weekly_target × (days in period)/7; overall: Σ weekly_targets of the shown types × days/7. |
| Per user: Value | Σ over deals the user contributed to of Deal.value × contribution weight / Σ weights of that deal (0 if the weights add up to 0). |
| Per user: Count | Number of deals the user contributed to + listed offers the user owns (also those whose `won` is 0) + maintenance projects without deal the user owns (their `won` and invoiced totals are added to Value). |
| Total row (users) | Count = number of deals, listed offers and maintenance projects without deal; Value = `stats.sum` (deals with several or no contributors count once). |
| Deal list | Each deal's value, then the offers without deal, then the maintenance projects without deal (invoiced in the period); total row = `stats.sum`. |
| Modal per user | Deal, contact/customer, Award of contract (closing type + notice), Value, Contribution (the user's share); offers and maintenance projects without deal with their customer and amount. |

Chart (web, `_accepted_deals_chart`): the month × value type cells (and the offers and maintenance without deal) cumulated from the start of the period as stacked bars for every month, and the cumulated target, per month Σ weekly_targets × (days of the month within the period)/7. Only shown if the period contains at least two complete months (and at most 36 months).

API additionally: declined `count`, `sum` (Σ Deal.value) and per closing type.

---

### Declined deals

Web: `/report/declined-deals/` (`report_declined_deals`), DEALS. API: `/api/deals/stats/` → `declined`. `deals/reporting.py:declined_deals`
Answers: which deals were lost in the period and why.

Deals with status DECLINED and `closed_on` in the period (default this week), newest first. Columns: Deal, Customer (contact with organization, else customer), Reason for losing (closing_type + closing_notice), Value (Deal.value). No totals in the web view; API: count, Σ value, count/Σ per closing type.

---

### Deal history

Web: `/report/deal-history/` (`report_deal_history`), DEALS. API: `GET /api/deals/history/`. `deals/reporting.py:deal_history`
Answers: what changed on deals in the period, and who changed it.

Audit log entries (`LoggedAction` for Deal) with `created_at` between Date from 00:00 and Date until 23:59:59.999 (local time; default this week). Tracked fields: title, value, probability, decision_expected_on, status, closing_type, closing_notice, project, owned_by, customer (plus id). Team/user filter filters by the **user who made the change**; changes without a user are always included. No computed figures.

## Clean-up

Web: `/cleanup/` (`cleanup`), all users; `?user=` an active user, `-1` oneself, `0` inactive users (what people who left leave behind), empty everyone (every object matching, whoever it belongs to, computed once). The start page shows the count of the current user's recommendations, cached for 15 minutes; their page refreshes it. Mondays, active users with recommendations get them by mail (`send_cleanup_mails()`, fairy tasks), without the old projects, which have their own mail; the people with BOOKKEEPING (else the admins) also get those of inactive users. A failing mail doesn't stop the others (the task fails afterwards). `workbench/cleanup.py`
Answers: what to settle next, with the action settling it.

Sections need the feature of the viewer and of the user (CONTROLLING unless noted: provisional planned work PLANNING, deals DEALS, unconfirmed paid leave PERSONNEL_ADMINISTRATION and not for people who left, ready to close and old projects none); projects of people who left go to "inactive users". In this order:

| Section | Computation |
|---|---|
| Down payment missing | Open orders (`ORDER`) of the user without invoice (cancelled ones don't count) with Σ accepted offers' `total_excl_tax` > 0, or Σ logged hours > 0 unless budget transfers (net, `BudgetTransfer.objects.adjustments()`) cover at least 90% of the logged work (budget statistics' logbook value). Sorted by accepted total, then hours. Without accepted offers the note suggests an internal project (acquisition) and links the project form. |
| Orders without budget | Open orders of the user with logged hours but no budgeted service (`Service.objects.budgeted()`: not optional, offer not declined, discarded or a budget retainer) with `service_hours` or `service_cost` > 0, unless budget transfers cover 90% of the logged work like above. In the [green hours](#green-hours) their hours count as overdrawn if they have budgeted services adding up to 0h, as profitable without any (e.g. only declined offers). |
| Maintenance not invoiced | Open maintenance projects of the user with logged hours older than 90 days not on any invoice (`invoice_service` empty) and a [project budget statistics](#project-budget-statistics) delta ≥ 500 (fixed amount invoices don't link entries but count as invoiced; invoices dated up to the end of the current month count, like in the key data, and so do hours and costs logged until then). Oldest such entry first. |
| Work started, offer not accepted | The user's offers of the offers section (sent or in preparation, open project, work not completed; also those of listed deals) with Σ logged hours on their services > 0; left out of the offers section. |
| Projected invoices overdue | PROJECTED_GROSS_MARGIN. Open projects of the user (internal ones too, like the reminder of unsent projected invoices): Σ of the [projected gross margin](#projected-gross-margin) months before the current month ≥ 500, invoices dated up to the end of the current month count as invoiced (like the key data and the reminder at the end of the month). |
| Projected invoices missing | PROJECTED_GROSS_MARGIN. Open external projects of the user with accepted offers: max(max(offered GM − invoiced GM, 0) − projected-not-invoiced delta, 0) ≥ 500, the per-project `not_in_planned_invoicing_excl_tax` of the [cash data API](#cash-data-api-no-web-ui-label), except that invoices dated later this month count like in the other sections (the cash data counts them until today). |
| Reminders without email address | The user's invoices of the invoices section which are overdue (`overdue_q()`) and have no contact, or neither an email address of the contact nor the customer's accounts payable or general email address (the addresses the reminder form offers); left out of the invoices section. |
| Ready to close | Open orders of the user created more than 21 days ago without hours or costs in the last 21 days, internal projects likewise with 42 days; without invoices in preparation, offers sent or in preparation, open deals of the project (`Deal.project`) with their decision ahead (closing would decline them, the task closing old projects keeps them open too), planned or external work after this week, not old projects. Orders also without projected gross margin not invoiced and, in the [project budget statistics](#project-budget-statistics), with a delta ≤ 100 (logged work invoiced), accepted offers minus invoiced ≤ 100 (accepted offers invoiced, also before any work has been logged; budget transferred in isn't owed by the customer, it counts as invoiced in the delta) and, while invoiced down payments haven't been applied to an invoice, a delta ≥ −100 (worked off). Hours on services with an empty rate (no value in the delta) keep an order off the list until it has an invoice; a rate of 0.00 means paid elsewhere. Invoices dated up to the end of the current month count as invoiced, like in the key data. Fixed amounts invoiced below their offer, or offers invoiced from a smaller logbook, keep the project off the list until it's an old project. Listed before the old projects. |
| Provisional planned work, deals, deals of closed projects, offers, invoices, recurring invoices, paid leave, old projects | `maybe_actionable()` of each model (planned work: of the planned person, its creator and the project owner, next four weeks; old projects: `Project.objects.old_projects()`). |

## Known inconsistencies

Found while writing this document (October 2026). The figures above
describe the current behaviour, including these. Remove an entry when it is
fixed or decided to be intended. Entries marked *(checked)* were confirmed
against the code or the database; the others were found by reading the code
and not checked a second time.

- The invoiced gross margin is never negative, also when third party costs
  have really been paid before invoicing (rare: they are paid once the
  customer has paid). Accepted, decided in November 2026.
