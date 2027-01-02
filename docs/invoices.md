# Invoices

| Type | |
| --- | --- |
| Fixed amount | An amount, with a title and a description. The simplest type when the invoice doesn't have to list the services. |
| Down payment | An amount on a project, deducted from later invoices. |
| Services | Services of the project, as offered or as logged. |
| Credit | An amount credited to the customer, entered as a positive number. |

## Creating an invoice

On the project, "New" lists the types under "Invoice"; "Create invoice"
in an offer's menu creates a services invoice for that offer. Workbench warns when the project already has an invoice
in preparation and when mixing fixed amount and services invoices, which
risks invoicing the same work twice; when creating it too, also through
the API and `wb`.

Customers are always organizations. For a private person, create an
organization and tick "is private person": its name is then left out of
addresses. Invoices without a project (e.g. selling old equipment) are
created from a person or an organization with "New" → "Invoice"; they
can only be fixed amounts.

## Services invoices

At the top, choose the offer to invoice or "No offer, select services
yourself". Choosing an offer takes its title, description, services and
discount. The whole discount, until an invoice of the offer's services
(not cancelled) carries a discount: a first partial invoice without
discount doesn't use it up, invoicing the surplus doesn't get it again.
Invoices without offer start without discount. Per service,
**invoicing** chooses the source:

- **as offered**: the offered hours and costs. The default when something
  has been offered, the offer has been sent and hasn't been declined (or
  the service has no offer or belongs to a service group) and the service hasn't been invoiced yet (services without offer releasing an accepted budget
  retainer default to the logbook, the retainer has been invoiced). It
  also links the entries logged so far.
- **as logged**: the hours and costs logged and not invoiced yet. After
  the offer has been invoiced, that's the **surplus**: work logged
  afterwards.

The lines can be adjusted (hours, rate, costs, title, description).
Hints show logged hours and costs which aren't invoiced as offered, and
optional services (invoicing an offer selects them only when work has
been logged on them; as offered invoices the whole option). The
**logbook cutoff date** leaves later entries for the next invoice, and
"disable logging" closes a service for logging; the project marks it
"logging disabled", and "allow logging" in the service form opens it again. Only services with
something to invoice are listed, "List all services of the project"
shows the rest. A service invoiced with 0 still links its open entries,
which writes them off. Lowering a cost below its third party costs lowers
those too; third party costs higher than the cost warn, also on fixed
amount and recurring invoices. Hours logged on services without hourly rate
warn when invoicing them as logged: set a rate to invoice them.
Entries logged after opening the form stay for the next invoice; entries
changed, deleted or moved onto a service meanwhile warn, open the form
again.

Lines show their third party costs, the totals the services excl. third
party costs. If offers of the project have a discount, the discount's
help lists them (with their percentage of the services excl. third party
costs; offers in preparation as an information), compares what the accepted offers granted with the discounts of
the invoices sent so far (invoices in preparation listed separately) and fills in the remaining discount, the offers'
percentages of this invoice's services excl. third party costs, or any
other percentage. What matters is that the customer gets the discounts
once in total, not which invoice carries them; if less was delivered
than offered, a smaller discount may be right.

## Fixed amounts and down payments

The amount's help shows the total excl. tax of the accepted offers
(after their discounts) and what has been invoiced so far. "Invoiced so
far" is the work invoiced (subtotal minus discount of the fixed amount
and services invoices sent or paid, less the credits), down payments are listed separately
with the part which hasn't been applied yet, invoices in preparation
too: they haven't been invoiced yet. A fixed amount invoice can fill in
the rest: the down payments it applies are deducted from it, not counted
twice. While the invoice is in preparation its total may be negative, it
can't be sent then, and sent invoices can't become negative (credits
excepted).

A percentage fills in that share of the accepted offers or, if their
services have third party costs, of the accepted offers without third
party costs, rounded to 5 cents. Down payments and fixed amount invoices
show no discount: their base is after the offers' discounts already.

## Down payments

The clean-up page lists open orders with an accepted offer or logged
hours and no invoice yet, so that a down payment invoice is sent at the
start: without a written agreement, a paid down payment is often the
order. Hours logged during acquisition belong on an internal project
instead. Projects whose work is paid for by budget transfers (90% of the
logged work) need no down payment.

Fixed amount and services invoices on a project with down payments
offer "Apply down payment invoices": the down payments sent or paid and
not applied yet are deducted. Workbench warns when none of them is
ticked while creating the invoice, unticking them or sending it. A down payment applied to a sent invoice
can't be changed anymore; cancel that invoice first. Likewise, a sent
invoice keeps deducting the same down payments: they only change when
it's back in preparation, also when cancelling it. When the down
payments cover the whole total, the PDF and the mail don't ask for
payment and there's no QR bill.

## Sending, payments and cancelling

| Status | |
| --- | --- |
| In preparation | Being written, can be deleted. |
| Sent | Needs the invoice date and the due date. More than 31 days between them have to be confirmed. |
| Paid | Needs a payment notice. |
| Canceled | Needs a payment notice saying why. |

- **Release and send** mails the PDF to the recipient, marks the invoice
  as sent and sends its owner a copy. Further recipients, e.g. the
  accounts payable department, go into Cc. The invoice is dated today and
  keeps its due date, unless it was dated earlier and less than 14 days
  would remain: then its terms of payment start today too. The text states
  the due date and follows it when you change it in the dialog. If the invoice changed since the
  dialog was opened (e.g. in another tab), it warns: the proposed text
  states the total of then.
- **Mark as paid** in the invoice's menu, or by assigning a payment (see
  below). Payments and cancellations can't be dated after today.
- Invoices **in preparation** are deleted, sent ones are **cancelled**
  ("Cancel invoice"; their PDF has no QR bill anymore). Both release the logged entries and down payments
  for another invoice, also on closed projects whose logbook is locked:
  the entries count as not invoiced again until a new invoice takes
  them. A cancelled services invoice or one with down
  payments can't be reopened: create a new invoice instead. Deleting
  warns about invoices which have been sent before (cancel them if the
  customer has received them), invoices of recurring invoices (their
  period isn't created again, a project created for the invoice stays
  open without invoices) and invoices of closed projects (the project
  stays closed).

Workbench lets you change sent invoices, but warns. The warnings are
meant as help: if the changed invoice is what it should have been from
the beginning, choose "Ignore warnings". Be careful when the invoice has
been paid already or has reached the bookkeeping. Changing only the
owner (e.g. handing invoices over when someone leaves), the
status, "closed on", the payment notice or the third party costs
doesn't warn. Invoices on or before the freeze date are frozen: only
their status and a few fields can be changed. Paid ones can be set back to
sent once no payment is assigned to them anymore.

## Recurring invoices

"Payments" → "Recurring invoices" creates fixed amount invoices
periodically (yearly, quarterly, monthly or weekly), a number of days
before each period begins. The periods recur from the start date: one
starting on January 31st covers January 31st to February 28th, March 1st
to 30th, March 31st to April 30th and so on. Once invoices have been
created, the start date and the periodicity are fixed; end the recurring
invoice and copy it to change them (the copy keeps the site, how its
invoices are sent and whether it creates projects). Reactivating an ended
recurring invoice or creating invoices more days before their period
warns when it creates the invoices of several periods at once, so do
recurring invoices starting with a period which is over already.
The end date cancels the auto-renewal: the period running on that day is
still invoiced in full, no later one. Invoices are created in advance:
ending a recurring invoice or changing its amounts, customer or contact
warns about the invoices of later periods created already,
change, cancel or delete them too. Changing the customer also warns while
the recipient or the postal address are still the previous customer's.
Changing the owner offers changing the owner of the invoices in
preparation too (otherwise they keep theirs, a warning). New invoices are created in
preparation, marked as sent, or mailed automatically (the list filters by it); the
owner gets a mail (the people with bookkeeping if the owner has left, the
admins while nobody has bookkeeping; their mail tells them to give it to
someone). "Create invoices" creates them right away: it proposes as many as are due
and takes more, e.g. the twelve of a monthly invoice for a full year,
without changing when invoices are created otherwise. They are dated, due
and sent like all new ones; the dialog says what it creates and how many
emails it sends if it's not what is due. It and the daily run create each
period once, also when they run at the same time, the daily run continues
with the period after them. Invoices in preparation created in advance
appear in the clean-up only from the day they would have been created
otherwise. An invoice
whose mail can't be sent stays in preparation, the owner's mail and the
message after "Create invoices" say why; send it from the invoice, which proposes the recipient, subject and text of the recurring invoice.
Invoices are dated on the day their period starts and due 15 days later,
also when they're sent by hand:
marking them as sent or mailing them on day 15 of the period or later
warns, they'd be overdue at once; so does the warning about the invoices
of several periods for those of past periods.
Invoices get the tax rate of their service period, also when they're created
before a rate change or dated later because of the freeze date. If the rate
changes during the period, the higher rate applies to the whole invoice.
The recurring invoice shows the mail it sends, with
placeholders for the values of each invoice. As long as it's the
proposal, it follows the owner, the contact, the customer and the title; a
mail you changed stays, with a warning if it still contains the previous
ones and is sent automatically. It keeps the mail when the contact's salutation or
mode of address changes: "Propose again" below the text proposes it anew
for the recipient and contact in the form. With
"Create project?" each invoice gets its own maintenance project and is a
down payment on it, deducted when the work logged there is invoiced. Hours
and costs can be logged on the project until the service period ends
("logging until", see [projects](projects.md)).
The invoices link to their recurring invoice, which lists them.

## Payments and reminders

With access to bookkeeping:

- **Credit entries**: "Upload account statement" imports the bank's
  statement, "Assign credit entries" assigns each payment to the sent
  invoice with the same total, which marks it as paid (not to credits,
  they're paid by us). A payment assigned to an invoice marked as paid
  by hand (in the payment's form) sets its payment date to the value
  date and adds its details to the payment notice too. One payment per
  invoice: a payment differing from
  the invoice's total warns, removing the invoice from a payment warns
  that the invoice stays paid, and so does changing the status of a paid
  invoice with a payment (it would be overdue and get reminders).
  Payments which aren't for an invoice get a note. Only pending payments (without invoice and notes) can be
  deleted, e.g. those entered by mistake or uploaded to the wrong ledger;
  payments of a statement come back with the next upload containing them.
- **Reminders** lists invoices overdue by 15 days or more, by customer,
  and creates or mails the reminder. "Postpone reminders" on an invoice
  holds them off for up to 60 days. The clean-up page lists overdue
  invoices whose reminder can't be mailed: without contact or without any
  email address (contact, accounts payable, organization), but not those
  whose reminders are postponed. Credits and invoices whose down
  payments cover the total get no reminders. Every Tuesday a mail lists
  the contacts with invoices not reminded in the last 30 days, with the
  total of all their overdue invoices, and says how many payments haven't
  been assigned yet.

The list's defined searches find invoices to look at: overdue for more
than two weeks, with postponed reminders, due more than 31 days after
their invoice date, sent with an invoice date in the future, in
preparation for more than 30 days, and down payments of open projects
which no invoice deducts yet (without those of recurring invoices creating
their own project).

How invoices start: see [Offers](offers.md).
