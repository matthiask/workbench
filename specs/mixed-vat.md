# Spec: Invoices with several VAT rates

Status (December 2026): researched, **not worth building now**. One rate per
invoice, the higher one when in doubt. The design below is for the day one
of the triggers at the end occurs.

## Question

Offers and invoices have one `tax_rate` for everything
(`ModelWithTotal`, `workbench/tools/models.py`). Is that enough, or do we
need invoices whose lines have different rates?

There are two reasons for several rates on one invoice:

1. **A rate change**: work done before and after it is on the same invoice,
   or a subscription's period spans it.
2. **Different kinds of services**: 8.1% (standard), 2.6% (reduced, e.g.
   books and newspapers without advertising character), 3.8%
   (accommodation), or services without VAT beside taxed ones.

## What the rules say

From the Swiss Federal Tax Administration's
[MWST-Info 19](https://www.gate.estv.admin.ch/mwst-webpublikationen/public/pages/taxInfos/cipherDisplay.xhtml?publicationId=1003601&componentId=1003638)
on the change of 2024, section 2.1 (read December 2026):

- The time of the service decides (for periodic services its period), not
  the date of the invoice or of the payment.
- An invoice with services of both rates shows the date or period and the
  amount of each part separately. **Otherwise everything is taxed at the new
  rate.** So one rate for the whole invoice is allowed, if it's the new
  (higher) one.
- Whoever shows too much tax owes the tax shown. It isn't a problem to put
  right, we pass on what the customer pays. Going back to the lower rate
  needs a corrected invoice (art. 27 para. 2 VAT act).
- Subscriptions spanning the change are split pro rata temporis in principle
  (section 2.4). The old rate for the whole period is too little tax.

So the higher rate costs us nothing. Customers who deduct input tax get it
back (we haven't found this confirmed for the case of a rate which is too
high, but it's only the tax shown on a valid invoice); customers who can't
(foundations, associations, public authorities) pay the difference.

## Is it relevant for us?

Checked with a copy of a database, around the change from 7.7% to 8.1%:

| Case | Result |
| --- | --- |
| Period spans the change, new rate for everything | 52 invoices, about CHF 270 too much VAT in total, split by days |
| Services invoices of 2024 containing logged work of 2023 | 33 invoices, about CHF 550 too much VAT in total |
| Period spans the change, old rate for everything | 26 invoices, about CHF 35 too **little** VAT in total |
| Other rates than the standard rate | none, only invoices not liable to VAT |

The first two rows overlap. That's a few hundred francs, paid by all
customers together, once per rate change. Building and testing several rates
everywhere costs far more.

**The next change** isn't in sight. Raising the standard rate to 8.5% for the
13th AHV pension, from 2028 at the earliest, was rejected by the vote of
[November 29, 2026](https://www.srf.ch/news/abstimmungssonntag-zweite-hochrechnung-finanzierung-der-13-ahv-wird-abgelehnt)
(press reports, the official final result wasn't checked). The
[tax administration](https://www.estv.admin.ch/de/mwst-steuersaetze-schweiz)
lists no other change; proposals for the AHV or the army may come.

**Different kinds of services**: agency work, software and hosting have the
standard rate as far as we know. Reselling something with a reduced rate
(e.g. printing a book) would be the case to ask the fiduciary about.

## Decision

- One rate per invoice stays: a few hundred francs per rate change are nothing
  compared with the added danger of incorrect invoices.
- The higher rate applies when an invoice covers work of both rates.
- The 26 invoices with too little VAT are mostly recurring ones: they took
  the rate of the first day of their period. They take the higher rate of
  their period's first and last day.
- Whoever needs both rates (a large invoice, a customer who can't deduct
  input tax and asks) creates **two invoices**, one per period, each with its
  rate. That works today, also for services invoices (the logbook cutoff date
  separates the work).

## If we need it after all

The smallest design which is right:

- `Service.tax_rate` on the invoice's lines, null meaning the invoice's
  rate. Existing invoices don't change. Offers keep one rate, they're
  estimates; their lines get the invoice's rate.
- Only for services invoices. Fixed amount invoices have no lines: two
  invoices, or a services invoice.
- The discount and the down payments reduce the parts proportionally to
  their net amounts. Down payments with a rate of their own would be more
  exact, but are taxed already.
- `total` stays the only rounded amount (five centimes); the tax of the
  largest part absorbs the rounding, so that the parts add up.
- A `tax_breakdown` (rate, net, tax) computed in one place. Everything which
  shows `tax_rate` and `tax_amount` today uses it: both PDF renderers
  (`tools/pdf.py`, `tools/documents.py`), detail pages, the forms' live totals
  (`frontend/invoices.js`), API and `wb`. `offers_total()` groups by rate
  already.
- The API keeps `tax_rate` (null with several rates) and adds the breakdown.
- Credits and copies take over the rates of the lines.
- The line shows its service period, the tax administration asks for it.
- Reports aren't affected, they're excl. tax. Accounts receivable, reminders
  and credit entries only use `total`. The QR bill contains no billing
  information (Swico S1), so no rates.

Roughly: a migration, about ten files of code, every test of totals. A week
rather than a day.

## Triggers to look at this again

- A rate change is decided, **and** the difference is larger than in 2024 or
  customers without input tax deduction ask for it.
- We sell something with a reduced rate regularly.
- An installation needs it.

A rate change itself only needs the new rate in `default_tax_rate()` and in
the choices of `ModelWithTotal.tax_rate`, before the first invoice for a
period after the change is created.
