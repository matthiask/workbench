# Deals linked to projects only

Status: proposal (2026-12-13), not implemented. Decided points are marked
as such; the rest are recommendations to decide before building.

## Why

Deals are linked to offers and to projects today. The links to offers
carry most of the special cases: closing a deal settles its offers,
accepted deals take every offer which hasn't been declined, unlinking
needs an open deal, `closed-before-offered`, offers of declined deals
counting as offers without deal, accepted offers of open deals counting
nowhere (`open-deal`), the clean-up's exceptions for offers of deals, and
the accepted deals report avoiding double counts between deals and
offers. Linking deals to projects only removes all of them.

## Decided

- A deal belongs to **at most one project** (none while the project
  doesn't exist yet, e.g. early in sales). A project may have several
  deals.
- Deals aren't linked to offers anymore.
- **Accepted deals report:** per project, the accepted deals count with
  their values (by value type, in the month the deal was accepted, as
  now); the project's accepted offers count only where they exceed the
  deals: the **surplus** counts without value type in the month of the
  offer which goes over. Projects without accepted deal count their
  accepted offers like offers without deal today. So the total is the
  larger of accepted deals and accepted offers per project.
- **Funnel and probabilities:** open deals keep the value entered by
  hand; offers don't change it.
- **Migration:** links to offers become links to their project; accepted
  deals keep their values. Checked against a data copy before switching
  (below).

## Recommendations to decide

1. **Open deals make their project's offers wait.** While a project has an
   open deal, its accepted offers don't count yet (like offers of open
   deals today). Counting them right away would move amounts from past
   months to the deal's month once it's accepted (the surplus shrinks).
2. **The comparison is over all time per project**, not per period: deal
   values and offers of all months. Past months can change when a deal
   is accepted later or an offer is accepted on an old project, like
   linking offers changes them today.
3. **Declined deals cover nothing**, as now. Closing a project still
   declines its open deals (closing type "project closed"); declining a
   deal doesn't touch any offer anymore.
4. **Deals on several projects are resolved by hand before migrating.**
   The clean-up lists them ("Deals on several projects") until none are
   left; then the migration links each deal to its project. For anything
   left over, the migration falls back to the directly linked project,
   else the project with the largest accepted offers. Resolving means
   choosing the project or splitting the deal into one deal per project.
5. **Pipeline (`key_data`, "offered"):** offered offers count unless their
   project has an open or accepted deal (today: unless their deal is
   accepted), so the funnel and the offered amount don't count the same
   sale twice.
6. **Planning:** provisional work of offers uses the decision dates of the
   open deals of its project (today: of the offer's deals).
7. **Maintenance without deal** stays as it is: projects linked to an open
   or accepted deal are covered.
8. **Deal form, API and `wb`:** one optional `project` field
   (autocomplete; API: project ID or code) replaces `related_offers` and
   `related_projects`. `wb deals` gets `--project`, the CLI's `MINIMUM`
   is raised (older versions send the removed fields).
9. **Deal page:** shows its project with the project's accepted offers and
   the surplus, so the owner sees whether the deal value is too low.

## Data copy (2026-12-13)

2,612 deals: 2,086 accepted, 482 declined, 44 open. 1,311 are linked to
offers, 45 directly to projects. 1,005 accepted deals have no project at
all; they keep counting as they do.

24 deals are linked to more than one project (through their offers or
directly): 22 accepted, 2 declined. Resolving them is the manual step of
recommendation 4.

Simulated accepted deals report (deals on several projects split by their
accepted offers, as resolving them by hand would roughly do), change of
the yearly total against today:

| Year | Change |
|------|--------|
| 2022 | +1.7% |
| 2023 | ±0.0% |
| 2024 | +0.3% |
| 2025 | +7.7% |
| 2026 | +4.5% |

2025 by cause: 32 accepted offers exceed the value of their project's
accepted deals and count as surplus (new: today they count nowhere),
about half of the increase; offers which count today count a bit less
(their project's deals cover part of them); two offers of a deal on two
projects make up the rest until that deal is resolved by hand. Without
resolving the deals on several projects first, the migration would count
those offers twice (2025 +8.3%).

The simulation: `accepted_deals()` for each year, with today's offers
without deal replaced by the surplus per project.

## What changes in the code

Links to offers are used in `deals/forms.py`, `deals/api.py`,
`deals/models.py`, `deals/reporting.py`, `deals/admin.py`,
`projects/closing.py`, `projects/forms.py`, `projects/api.py`,
`offers/forms.py`, `offers/models.py` (clean-up), `offers/api.py`,
`planning/reporting.py`, `reporting/key_data.py`, `tools/history.py`,
`audit/tasks.py`, the deal and project templates and `cli/wb/deals.py`;
about 110 test lines.

Gone: settling offers when closing deals (`_settle_offers`, the
accepted-deal exception), `closed-before-offered` and
`accepted-offers-stay` on deals, `declined-deal`, `open-deal` and
`not-in-deal` on offers, `offers_without_deal()`, the related offers
formset and API routes, the offers part of the clean-up's deal logic.

## Steps

1. Clean-up section "Deals on several projects" (and `wb` can resolve
   them: set the project, split). Deploy, resolve by hand.
2. `Deal.project` (nullable FK, audited, `HISTORY`), filled by a data
   migration from the links; the reports switch to the surplus rule
   (`docs/metrics.md`, help in both languages). Old links stay one
   release for comparison.
3. Form, API, `wb`, templates and the removed warnings.
4. Drop the link tables.
