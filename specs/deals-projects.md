# Deals linked to projects only

Status: built (2026-12-13), then simplified the same day: **one rule for
all time**, the old links became data (see "Simplified" below). The switch
date and the old rules before it are gone; the sections after "Why"
describe the first plan, kept for its reasoning.

## Simplified: one rule for all time (2026-12-13)

Verification round 37 found the old links still acting after the switch
(offers of open deals not waiting, deals accepted after the switch
covering their old-linked offers and their project twice). Rather than
more rules, the data changed so that one simple rule gives about the
same past figures ("nothing has to be exact, deals are about overall
stats").

- **Migration:** every deal with old links gets the project of its
  links (`Deal.project`, kept where set). Deals linking several projects
  (23 on the data copy) are split into one deal per project, the values
  divided by the accepted offers per project (else by the offers, else
  evenly); projects linked directly without offers get a piece without
  value, so that the deal still covers their maintenance. The pieces keep
  everything else (status, dates, owner, contributors, attributes). Then
  the old links are deleted and their fields dropped.
- **The rule, for all months:** per project, the accepted deals count with
  their values in the month they were accepted; the project's accepted
  offers count where their cumulative gross margin exceeds the accepted
  deals of the project, in the month of the offer which goes over. Open
  deals make their project's offers wait. Deals without project count
  with their value and cover nothing. Maintenance without deal: projects
  with an open or accepted deal are covered.
- **Simulated on the data copy** against today's report: 2019 −0.1%,
  2020 −3.3%, 2021 +2.1%, 2022 +1.7%, 2023 ±0.0%, 2024 +0.3%, 2025 +2.8%,
  2026 +4.5%; maintenance unchanged. The increases are almost all accepted
  offers beyond the value of the deal linking them, which counted nowhere
  before.
- **Rejected:** offers replacing deals once accepted (timeline, "the
  pessimistic way"): close in totals, but deals are often dated after
  their offers (e.g. offers of November 2024, deals of 2025-01-01) and
  deal values entered by hand are usually higher than the offers' gross
  margin, so 300k–660k a year of negative corrections. Deals only for
  projects with deals: −6% to −15%, additional orders got lost.

## Why

Deals are linked to offers and to projects today. The links to offers
carry most of the special cases: closing a deal settles its offers,
accepted deals take every offer which hasn't been declined, unlinking
needs an open deal, `closed-before-offered`, offers of declined deals
counting as offers without deal, accepted offers of open deals counting
nowhere (`open-deal`), the clean-up's exceptions for offers of deals, and
the accepted deals report avoiding double counts between deals and
offers. Linking deals to one project removes them for everything new.

## Decided

- A deal belongs to **at most one project** (none while the project
  doesn't exist yet, e.g. early in sales). A project may have several
  deals. Deals aren't linked to offers anymore.
- **The past stays as it is.** Old deals keep their links to offers and
  projects (shown on the deal page, not editable anymore). Many links to
  several projects were added afterwards for the statistics; nobody
  resolves them by hand. The accepted deals report computes the months
  before the **switch date** from the old links, exactly as today, so
  past reports don't change.
- **From the switch date: the surplus rule.** Per project, the accepted
  deals count with their values (by value type, in the month the deal was
  accepted, as now); the project's accepted offers count only where they
  exceed the deals: the **surplus** counts without value type in the
  month of the offer which goes over. Projects without accepted deal
  count their accepted offers like offers without deal today. So the
  total is the larger of accepted deals and accepted offers per project.
- **Open deals make their project's offers wait**: while a project has an
  open deal, its accepted offers don't count yet, else amounts would move
  from past months to the deal's month once it's accepted.
- **The comparison runs over all time per project** (from the switch
  date): months can still change when a deal is accepted later.
- **Funnel and probabilities:** open deals keep the value entered by
  hand; offers don't change it.
- **Pipeline (`key_data`, "offered"):** offered offers count unless their
  project has an open or accepted deal (today: unless their deal is
  accepted), so the funnel and the offered amount don't count the same
  sale twice.

## Recommendations for building

1. **Switch date 2027-01-01**, the same for all installations (a constant,
   deployed before): 2026 stays computed as today, 2027 is the first year
   with the new rule, and years compare like for like.
2. **At the boundary:** deals still open at the switch get one project by
   the migration (the directly linked project, else the project with the
   largest accepted offers, else of the most offers) and follow the new
   rule. Offers accepted from the switch on which are linked (old links)
   to a deal accepted before it stay covered by that deal, as today, so
   offers of December's deals don't count again in January.
3. **Declined deals cover nothing**, as now. Closing a project still
   declines its open deals (closing type "project closed"); declining a
   deal doesn't touch any offer anymore.
4. **Planning:** provisional work of offers uses the decision dates of the
   open deals of its project (today: of the offer's deals).
5. **Maintenance without deal** stays as it is: projects linked to an open
   or accepted deal are covered (old links count too).
6. **Deal form, API and `wb`:** one optional `project` field
   (autocomplete; API: project ID or code) replaces `related_offers` and
   `related_projects` for editing; the API still outputs the old links of
   old deals. `wb deals` gets `--project`, the CLI's `MINIMUM` is raised
   (older versions send the removed fields).
7. **Deal page:** shows its project with the project's accepted offers and
   the surplus, so the owner sees whether the deal value is too low; old
   deals list their old links below.

## Data copy (2026-12-13)

2,612 deals: 2,086 accepted, 482 declined, 44 open. 1,311 are linked to
offers, 45 directly to projects, 23 to more than one project (21
accepted, 2 declined). 1,005 accepted deals have no project at all.

Simulated on the past (for an idea of the size, the past won't be
recomputed): the surplus rule changes yearly totals by 0 to +8% (2022
+1.7%, 2023 ±0.0%, 2024 +0.3%, 2025 +7.7%, 2026 +4.5%, deals on several
projects split by their accepted offers). In 2025 about half of it is 32
accepted offers which exceed their project's accepted deals: they count
nowhere today, from the switch they count as surplus.

## What changes in the code

The old rules stay for the months before the switch
(`offers_without_deal()` and the deal-offer links in
`deals/reporting.py`, maintenance without deal). Everything else uses
`Deal.project`: `deals/forms.py`, `deals/api.py`, `deals/models.py`,
`deals/admin.py`, `projects/closing.py`, `projects/forms.py`,
`projects/api.py`, `offers/forms.py`, `offers/models.py` (clean-up),
`offers/api.py`, `planning/reporting.py`, `reporting/key_data.py`,
`tools/history.py`, the deal and project templates and `cli/wb/deals.py`.

Gone for new deals: settling offers when closing deals (`_settle_offers`,
the accepted-deal exception), `closed-before-offered` and
`accepted-offers-stay` on deals, `declined-deal`, `open-deal` and
`not-in-deal` on offers, the related offers formset and API routes, the
offers part of the clean-up's deal logic.

## Steps

1. `Deal.project` (nullable FK, audited, `HISTORY`); a data migration
   fills it for open deals (recommendation 2). Accepted deals report with
   the switch date (`docs/metrics.md`, help in both languages), pipeline
   and planning.
2. Form, API, `wb`, templates and the removed warnings; old links
   read-only.
