# Projects

Everything for a customer happens in a project: its services and logged
hours and costs, offers, invoices and planning.

## Creating a project

"Projects" → "+ Project", or "New" → "Project" on an organization or a
person, which fills in the customer. "Copy" in a project's menu starts a
new project with its details and settings (also the campaign, the cost
center and the budget alert). Projects are numbered per year
(e.g. 2026-0042).

| Type | |
| --- | --- |
| Order | Work for a customer with a budget, usually from offers. |
| Maintenance | Normally fully chargeable, no cost ceiling. |
| Internal | Work for the company itself; where enabled with an internal type (e.g. outreach). |

The project description describes the project for the team; offers have
their own descriptions. Depending on your access, a project also has a
**campaign** (grouping projects of a customer; a campaign of another
customer warns), a cost center, a flat
rate for all its services and a [budget alert](reports.md#projects).

## Services

Hours and costs are always logged on a service. Create services with
"+ Service" on the project, in the [offer form](offers.md) or while
[logging hours](hours.md). A service's menu reassigns its logbook
entries to other services (invoiced ones only if you say so), merges it into another service or moves it to another project
(only services without offer and not invoiced; on closed projects only
services without logged hours or costs). Reassigning and merging warn on
projects closed too long ago to change their logbook, and when invoiced
hours would be valued at another rate. Merging an invoiced service into a
service of a sent or accepted offer which hasn't been invoiced warns too:
the offer would count as invoiced. So does merging into a service which
doesn't allow logging anymore: nobody could log on the work afterwards.
Services which have
been invoiced can't be deleted.

When in doubt, create a new service: merging is quick, splitting takes
more work (create the new service, then reassign the entries from the old
one's menu). The service type suggests the effort type and rate; both can
be changed per service, e.g. for an agreed rate. Note the reason in the
description or a note, so the next person understands it. A **flat rate**
on the project applies to all its services: new ones get it, and setting
or changing it overwrites the effort type and rate of the existing ones,
except invoiced services and those of sent or accepted offers.

Maintenance projects don't need a down payment, but the clean-up page
lists them when hours older than three months haven't been invoiced (and
at least 500 of logged work isn't).

The clean-up page lists orders with logged hours but without budgeted
hours or costs, which are in the red right away: add a service with a
budget, make the project internal if it's acquisition, or maintenance
for ongoing work invoiced by effort. Budget
transfers covering 90% of the logged work count as budget.

## Ending logging without closing

Yearly projects (maintenance, mandates, internal projects) often have to
stay open in January: they're still being invoiced, and hours moved. Set
**logging until** in the project's form (e.g. to 31 December) so that
nobody logs the new year's work on the old project: hours and costs dated
later are refused, for everyone and also with the timer, the API and `wb`
(`wb projects update ID --logging-until 2026-12-31`). Everything else stays
possible:

- logging up to the date, as far as it's allowed otherwise (hours of the
  past year can only be logged by people allowed to log late),
- invoicing, and correcting entries or moving them, within the project or
  to others; entries and services with entries dated later can't be moved
  to the project.

If hours or costs are dated later already, the form warns; they stay until
you move them. It also warns about work planned in later weeks, and so
does the planning when work is planned after the date. Copies of the project don't
take the date over. Clear the date to allow logging again.

## Closing a project

Choose "Close project" in the project's menu, or set "closed on" in the
project's form ("today" fills it in). Closing:

- discards offers in preparation and declines those sent before
  (those accepted before and put back into preparation for editing are
  accepted again; service groups stay as they are),
- declines sent offers nobody answered (with a warning first),
- declines the open deals of the project (with a warning first),
- asks whether to delete the planned work after the current week,
- keeps logging possible for 14 days, with a warning, then locks it,
- warns about down payments which haven't been applied to an invoice
  (unless they're the only invoices, i.e. prepayments), about invoices
  still in preparation and about projected invoices not invoiced yet
  (closed projects leave the planned invoicing), and about hours, costs
  and invoices dated after a closing date in the past (the project
  leaves the accruals and the budget statistics from that date on; also
  when correcting the closing date to an earlier one).

Closed projects get no new offers, and their offers can't be put back
into preparation, offered again or turned into service groups (nothing
would settle them); reopen the project first.

Clear the date to reopen the project; its projected invoices not
invoiced yet count again, also those planned for past months (with a
warning). Deals closing declined stay declined, reopening names them (also the
API and `wb`). The project list shows open
projects by default; "Old projects" lists those without activity for 60
days, which the clean-up page also suggests closing. It suggests closing
orders sooner, after three weeks without hours, and internal projects
after six weeks, when nothing is planned, offered or left to invoice and
no down payment pays for work which hasn't been done yet.

Workbench closes old orders and maintenance projects itself: projects
without activity (hours and costs, also when entered later than their
date, invoices not cancelled, offers, new or accepted deals) for 120
days are
announced to their owner on Mondays and closed two weeks later. Projects
paid in advance with down payments for a service period are announced as
soon as the period has ended without activity since; the mail says
until when they were paid. The mail
lists what closing does, like above: offers in preparation are settled,
sent offers nobody answered and the project's open deals are declined. Work not invoiced of CHF 500 or more stands out:
invoice it in time, else it's written off. Any activity stops the
closing: log the time you spend on the project (also a short follow-up
mail or a call), invoice what's left or check the open to-dos.
Projects with an invoice in preparation, open deals of the project with
their decision ahead, sent offers
still valid (also those being revised), planned work in the future,
projected invoices not invoiced yet (also overdue ones), or accepted offers not fully invoiced are never
closed automatically; the mail lists them with the reason. "To be closed"
in the project list shows both, the mail links to it. The people with productivity get a list
of what has been closed, of the invoices whose dates were set last week
with more than 31 days between invoice date and due date, and, every
week, of those in preparation for more than 30 days.
