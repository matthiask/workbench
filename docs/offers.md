# Offers

Workbench offers and invoices **services**: work packages such as "Contact
form", priced with hours and an hourly rate and with costs, not bare
hours. An offer belongs to a project and consists of some of its services.
Offers and invoices need access to controlling.

## Creating an offer

On the project, "New" → "Offer" (or "+ Offer" next to "Not offered yet")
opens the offer form. Its title defaults to the project's. Below the
offer's details you add the services:

- **New service** adds an empty row.
- **Existing service** adds one of the project's services which isn't in
  an offer yet.
- **Heading** adds a heading between the services, with a title and a
  description and without amounts.

Drag the rows to sort them. The cross removes a service from the offer,
it goes back to "Not offered yet" and isn't deleted.

On the project, drag services between offers in preparation, service
groups and "Not offered yet" to move them; the menu next to "+ Offer"
moves all services not offered yet into an offer. Services of offers
which have been sent stay where they are.

Each service has a title, a description, the effort type and the hourly
rate (the service type fills in both), hours, costs and whether it's
optional. Third party costs, "allow logging" and the external reference
are set in the service's own form on the project.

## Prices

- A service costs its hours times its hourly rate plus its costs.
- A service has **one** effort type and hourly rate, which also applies to
  the hours logged on it. Offer work at different rates as separate
  services.
- **Third party costs** are the part of the costs paid to others
  (including tax), not added on top.
- **Optional** services don't count towards the total; the PDF lists
  them with their own total.
- The total is the sum of the services minus the discount, plus VAT,
  rounded to five cents.
- The **discount** is an amount. It can be entered as a percentage of the
  services excl. third party costs (the non-optional services, what we pay
  others doesn't count), rounded to five cents. The percentage shows what
  the amount amounts to and follows the services; the amount doesn't
  change when the services change. It can't be larger than the
  services, also not by moving services out of the offer.
- On projects with a [flat rate](projects.md#services), new services get the flat rate.

## Statuses

| Status | |
| --- | --- |
| In preparation | Being written, the services can be changed. |
| Service group | Never sent: groups services, e.g. for logging and budgets. The services can be changed. |
| Offered | Sent to the customer; needs "offered on" and "valid until". |
| Accepted | The customer agreed. |
| Declined | The customer said no, or a sent offer isn't pursued anymore. |
| Discarded | Never sent and not pursued anymore. |

The clean-up page lists offers sent or in preparation with logged hours
on their services: the work started, so the offer has probably been
accepted. Offers accepted before and put back into preparation for
editing are accepted again there, proposing the date they were accepted
on.

"Set status" in the offer's menu on the project changes the status
without opening the offer, asking only for the dates the new status needs
(sent offers are valid for 60 days unless you change it). Sending an offer
with another tax rate than the one valid that day warns, e.g. if it was
prepared before a rate change.

The services, the discount and the tax settings of offered, accepted
and declined offers stay as they were sent. To change them, set the offer back to "In preparation" and save,
then edit the services and set the offer back to its status. "Closed on"
offers the date it was last accepted or declined, so that reports
still count it in the month it was accepted; dates more than three
months ahead warn, like for deals. That's
expected: offers should reflect the best current knowledge, e.g. when
an optional service is ordered after all, a service is dropped or the
hours change, so that budgets and reports stay right. Offered and
accepted offers can't be deleted.

Declining or discarding an offer asks whether to delete its planned work
after the current week; kept planned work stays, later changes don't ask
again. Closing a project discards its offers in
preparation and declines those sent before; those accepted before are
accepted again. Sent offers nobody answered are declined too.

**Work completed on** ends logging on the offer's services.

## Kinds of offers

- **Offers** are sent to the customer, who accepts or declines them.
  Accepted offers are what has been sold.
- **Service groups** are never sent. They group services, e.g. per year
  or per milestone, so that hours, budgets and invoices can be followed
  per group. Their services stay editable, and new services can be
  created in them while logging. Their services count as budget, but not
  as sold. The offer list only shows them when filtering by their status.
  Making a sent offer a service group (in the offer form) warns.
- **Budget retainers** ("is budget retainer") are accepted offers which
  only retain budget and release none for work: no hours are logged on
  their services, so services with logged hours or costs can't be moved
  into them. Services without offer release the retained budget
  with their budgeted hours or costs, the work is logged on them. The
  project shows the budget still retained; that's internal, the
  projected invoices are compared to what has been sold. Other
  offers of the project are added to the retained budget, the offer form
  warns when a project gets both.

## Copies, PDFs and deals

- "Copy" in the offer's menu copies it with its services and headings
  into an open project, in preparation and without dates; logging is
  allowed on the copied services. Budget retainers warn like in the offer
  form. Copying into the same project (e.g. to replace the offer) warns
  when services of the offer have been invoiced: invoicing the copy as
  offered would invoice them again.
- "PDF" shows the offer, its menu downloads it, also with a signature
  line. Offers which haven't been offered or accepted carry their status
  as a watermark. "Project offers" in the project's menu combines the
  offers of the project, without the declined and discarded ones.
- "Offer history" in the project's menu lists the project's offers after
  each work session of the last five years, from the audit log, with the
  PDF of every offer and of the project offers as they were then. A work
  session is all changes by one person without a break of more than half
  an hour. These PDFs say
  which version they show. Before November 2026 moving services alone
  wasn't recorded, so the order of services in older versions can differ
  from back then; services deleted since are ordered by the list of
  service types.
- Deals belong to projects, not to offers (see [Deals](deals.md)).
  Closing a deal leaves the offers alone. Accepting an offer while its
  project has an open deal warns: the accepted deals report counts the
  offer once the deal is closed.

How offers become invoices: see [Invoices](invoices.md).
