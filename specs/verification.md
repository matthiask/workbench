# Verification rounds

What the verification rounds (see `AGENTS.md`) left open, and what has been
decided about behaviour which may look like a bug or a gap when reading the
code. Verification agents read this file before they start: don't report
decided behaviour again unless something changed. Open findings stay in
"Open" until they're done; decisions are recorded by area, in their latest
state.

## Open

Round 33 (2026-12-11, money over time, time and planning, contacts, the
API and `wb`) fixed its verified bugs (several postal addresses counting
people without address, deleted people staying in the search texts,
full names of absences in the external planning, ready to close with
budget transferred in, null in the API) and decided the rest, below.

The external planning views have been replaced by the Gantt chart for
customers (`gantt_chart(customer=True)`, 2026-12-11): customers get a
file, nothing shows planned hours, people or capacity to them.

The untested risks of rounds 32 and 33 have been tested (2026-12-11):
fixed were the API's HTML 404 and plain 405, null for text in offer
headings and deals, accepted deals accepting service groups, the project
cost by month export (now with the project page's figures and labels),
the planning import prompt (free hours per person and week), the average
employment duration, Wrapped with an empty buddy name or an internal type
on a project which isn't internal, expired sessions in dialogs (back to
the page behind the dialog) and ready to close with costs only.

Round 34 (2026-12-11, invoices over time, offers, deals and the
clean-up, planning and the Gantt chart for customers, users) fixed its
verified bugs (external work outside milestones and three-digit colors in
the Gantt chart, ready to close ignoring open deals with their decision
ahead, discarding sent offers from the clean-up, invoices dated after
today in the projected vs. invoiced chart) and decided the rest, below.

The untested risks of round 34 have been tested (2026-12-11): fixed were
moving planned work to its own project in the batch update (it lost its
offer and milestone), the closing task declining deals of offers it
accepted again, the clean-up's maintenance not invoiced and ready to
close with invoices dated later this month, and the Gantt chart's sheet
names (translated). Fine as they were: services bound to offers can't be
moved (also not by POST or the API), bookkeeping without CONTROLLING
gets only the deals in the Monday mail, the closing task keeps projects
with future planned work open, existing projections of closed projects
stay editable (reopening counts them again).

Round 35 (2026-12-13, everything: invoices, reports, lifecycle, time,
contacts, the API and `wb`) fixed its verified bugs: correcting the
closing date of a closed project declined deals again, merging
organizations dropped notes, merging recent duplicates didn't keep the
contacts kept from being archived, the warning about unbudgeted work
without projections included third party costs, the API showed cost
centers without labor costs, the absence calendar's year missed its last
days and crashed on a single week (not checked in a browser), key data
details of invalid months failed, invoicing an unsent offer preselected
services with nothing to invoice, and sending invoices of recurring
invoices by hand ignored their configured mail. Decided and done: private
addresses aren't the organization's, payments and cancellations can't be
dated after today, service groups default to "as offered", "Projected
invoices missing" counts invoices dated later this month, sending
invoices of recurring invoices by hand keeps the dates of their period,
the API refuses unknown query parameters, deactivating deletes API
tokens, private postal addresses get a badge.

The open decisions of round 35 are done (2026-12-13): reopening names
the deals closing declined (they stay declined), backdated closing warns
(`closed-before-offered`), the absence calendar of a year lists everyone
employed that year, Wrapped's buddy leaves out internal projects, the
organization's "Sold" leaves out budget transfers, organization notes
and sites are searched in full text (archived sites found and marked),
merging organizations keeps the duplicate's differing central details in
the notes, the clean-up accepts offers accepted before again on their
date, invoices in preparation keep their contacts, and `docs/metrics.md`
describes the floor for maintenance without deal.

The untested risks of round 35 have been tested (2026-12-13): fixed were
the changes mail and the notes digest stopping at a failing recipient,
ZIP entries of people with the same name, `{total}` in mails of credits
(negative), chart colors beyond eight series, the audit trigger of
services migrated from scratch auditing the search document and the
deleted milestones missing in the planning API. Can't happen: audit rows
without user name, offers declined by the closing task without
`valid_until`.

Round 36 (2026-12-13, money over time, reports, lifecycle and planning,
time and users, contacts, the API and `wb`) fixed its verified bugs:
colleagues' private addresses proposed for billing, null in the site API
(crash, emptied text), the search's list of all sites without the
archived ones, padded duplicates and archived namesakes when creating
people, deleted milestones missing in the planning batch route and wrong
in the import, reopening missing declined deals after a corrected
closing date, payments dated after today marking invoices as paid, the
debtors export freezing the future, and the workload report's
percentage. Decided and done: archived sites are marked in their name,
reactivating sites unarchives their contacts for outages, moving site
contacts to another organization warns, changing a recurring invoice's
customer warns, accepting offers of open deals warns, the docs say that
the profitability counts invoices dated after today, that the hours
prefill counts yesterday evening and that the weekly balance chart has no
vacation correction.

Round 37 (2026-12-13, the deals switch, money over time, time and
planning, contacts, the API and `wb`) found the old links of deals still
acting after the switch to deals linked to projects (offers of open deals
not waiting, deals accepted after the switch covering twice, deleting
open deals not warning). Instead of more rules the data changed: one rule
for all time, the old links became the deal's project
(`specs/deals-projects.md`, "Simplified"). Fixed besides: correcting a
payment's value date and ledger at once, `employment_percentages`
without employments, the workload report's last week and last group,
the site of recurring invoices without the hosting feature, null for a
team's members, another organization's accounts payable address not
warning as in use. Decided and done: budget transfers backed by invoices
dated after today warn, the workload report stays a monthly
approximation (documented).

Round 38 (2026-12-13, money over time, reports, time and planning,
contacts, the API and `wb`) fixed its verified bugs: accepted deals of
zero labelled their project's offers "without deal", renaming and
archiving an organization through the API named only the duplicate
name, the organization duplicates route queried per organization, and
the docs still described the old deal links (planning, open offers
total, ready to close). Decided and done: the deal page counts the
offers beyond the deals like the report (negative offers count nothing),
deactivating renews the timer token, reopening a deal of a closed
project warns (`project-closed`), archiving the contact of open projects
or deals warns (`archive-open`), merging archived people unarchives the
person kept when the duplicate is in use.

Round 39 (2026-12-13, invoices, lifecycle, reports, time and people,
contacts, the API and `wb`) fixed its verified bugs: anonymizing
archived people still in use, closing accepted offers again without the
dates accepted offers need, sending invoices suggested the addresses of
the organization the contact moved to (also for recurring invoices),
squeeze prorated partial months twice for periods which don't cover
whole months, and the docs said Wrapped wasn't on the dashboard yet.
Decided and done: projects of deals can't become internal, archiving an
organization warns about its people in use with other customers, the
budget chart's docs follow the code (until the last entry dated later),
saving a team removes members who left (documented), new invoices
without offer are liable to VAT like the accepted offers if they agree.

The untested risks of rounds 36 to 39 have been tested (2026-12-13):
fixed were the changes mail listing entries deleted since without saying
so (now marked "deleted since"), recurring invoices ending before they
start, the recurring invoices' notification mails and the anonymization
notice stopping at a failing recipient, assigning a payment again
repeating its details, accepted deals not counting as activity for the
closing task, provisional planned work of people who all left missing
from their clean-up, the planning API's `#17` for anonymized users, the
monthly working time warning for people who left, the timer's future
weeks, `organization_update_warning()` counting sites without hosting,
`person_in_use()` ignoring active users, the squeeze XLSX labels, and
accepted offers without `closed_on` (one from 2010 on the data copy: a
data migration dates them, a check constraint keeps them dated,
`Offer.save()` applies the rule of `clean()`). Decided and done:
cancelling an invoice with an assigned payment warns (`has-payment`),
the dunning letter lists invoice numbers, the API's default postal
address skips the contact's private addresses, projects with deals
can't be deleted, changing a project's customer warns about its deals,
the deal history lists project and owner, deals filter by project,
dragging planned work offers "Ignore warnings" (not checked in a
browser), and documented: "Due" includes credits (pinned), "Maintenance
not invoiced" counts work until the month's end, reports use the
project's current type. Pinned by tests: copies of offers take today's
tax rate, project codes take the year in UTC, the planned work list's
user filter, servers named only with digits, `wb people context` and
`wb planning context`. Fine: `forget_old_projects()` in dry runs (only
an invalidation), `site_contact_remove` (nothing to check), open-ended
employments of deactivated users.

The items still open afterwards (2026-12-13): fixed were the deal
history without the customer and `service_delete` repeating
`allow_delete()` (which now names logged hours in the web too);
reassigning planned work with past weeks warns (`past-weeks`); docs say
cancelling releases entries on locked logbooks. Can't happen: offers in
preparation on closed projects (closing settles them, creating is
refused), sent invoices without due date (validation; none on the data
copy), cash data for a later day (future dates are refused), changing
the periodicity of started recurring invoices (locked in the form and
the API, pinned by a test). Decided, left alone: offers of deals decided
more than four weeks ahead in the clean-up, the tax rate warning of down
payments and credits, site contacts in `person_in_use()`.

Round 40 (2026-12-13, money over time, reports, time and planning,
contacts, the API and `wb`) fixed its verified bugs: `wb reports`'
CSV check ran only for the last report, the logbook links of hours per
customer left out the period, the external work list ignored "provided
by", user and team planning dropped milestones later in the range's last
week, `wb` failed on server and site names with `#` or `?` (and crashed
on unexpected redirects). Decided and done: merging organizations keeps
a differing billing address in the notes, the hours reports accept
`?hours=worked` in the web, the API and `wb` say which hours they show,
the docs say that planning vs logbook with the hours for invoicing
compares time with value. Decided, left alone: offers whose dates were
cleared in preparation, employments cutting off others (below).

The untested risks of round 40 have been tested (2026-12-13): fixed were
reassigning single planned work with past weeks (now `past-weeks` in the
dialog, the API and the import, like the batch) and owners and primary
contacts who left, which the API refused when sent back unchanged
(projects, offers, invoices, recurring invoices, campaigns, deals,
people, organizations, sites; `active_user_or()`). Pinned by tests: the
absolute and relative vacation days overrides, the PDF's holiday page.
Left alone: moving work with past weeks by weeks doesn't warn (shifting
a project's schedule), deleting offers accepted before falls under the
decision about such offers.

Round 41 (2026-12-14, money over time, reports and lifecycle, time
and planning, contacts and the audit log, the API and `wb`) fixed its
verified bugs: archiving unused contacts counted data migrations and
tasks as use (`contacts/0026`–`0038` rewrote nearly all details; only
changes by people count now, creating counts always), `prune_audit()`
kept the rows of dropped tables forever, a failing mail stopped the
planning changes mail (also other languages), the annual working time
warnings and the closing task's mails, the API refused unchanged values
sent back (`are_expenses` without EXPENSES, services of sent or accepted
offers, anonymized users' `#17` in filters and logbook entries) and
promised null for text. Decided and done: closing by hand declines sent
offers nobody answered like the task (warning `offers-declined`),
linking a deal to a project whose accepted offers or maintenance count
on their own warns again (`counted-on-own`), the clean-up's "Old
projects" stay on the page only (docs corrected).

The untested risks of round 41 have been tested (2026-12-14): fixed were
breaks not accepting their times as output (datetimes on the break's
day now), hidden sickness descriptions emptied when sent back as read
(`""`), the Gantt chart ignoring milestone colors, and the
`deals-declined` warning claiming no offer is pursued. Pinned by tests:
cancelling a down payment deducted by a sent invoice, `paid-in-past`,
`invoiced-in-past` and due dates when sending, the tax rate warnings by
service period, negative subtotals and discounts of invoices without
project. Fine: moving a person while archiving them archives the new
organization by the usual rule, `create_services(skip_empty=True)` is a
test helper.

Round 42 (2026-12-14, money over time, reports and lifecycle, time
and planning, contacts and the audit log, the API and `wb`) fixed its
verified bugs: the working time API returned anonymized users' annual
working time (refused now, like the web), the report, planning and deal
filters refused `#17`, closing through the API left the declined sent
offers out of `settled_offers`, the Gantt chart's start and end held the
range twice (dates now, with their year), creating a person from an
organization's page didn't unarchive it and choosing another one
archived it, a failing mail stopped the unsent projected invoices
reminders and the coffee invitations. Decided and done: reopening or
accepting a declined deal and moving an open deal off a project warn
`counted-on-own`, offers of closed projects can't be put back into
preparation or offered again, credits accept their subtotal as output
(negative) in the API.

The untested risks of round 42 have been tested (2026-12-14): fixed
were absences changed into working time corrections and deleted
afterwards missing in the planning changes mail, anonymized users
accepted as primary contact of new people in the API, and sent recurring
invoices created more than three months ahead without the
`invoiced-in-future` warning; documented: green hours of past months
change when closing declines sent offers. Fine: the `offers-declined`
wording for offers sent again (nobody answered them), the planning
capacity's absences (days are entered at full time, `docs/absences.md`),
the API's default invoice address (the contact belongs to the customer,
others are refused), merging people dropping a duplicate's private copy
of the kept work address (offered to colleagues before already), the
audit admin's "<no value>" filter (the trigger stores `""`, never NULL),
the recurring invoices mail language (the tasks activate
`PDF_LANGUAGE`).

Round 43 (2026-12-14, money over time, reports and lifecycle, time
and planning, contacts and the audit log, the API and `wb`) fixed its
verified bugs: the audit trigger stored the excluded columns of updates
(users' password hashes and timer tokens, removed from the stored rows
too), services invoices linked entries changed, deleted or moved since
loading the form (warning `logbook-changed`), the timer's START of hours
logged after midnight for the evening before started the next morning's
slice, the expenses error was a tuple, offers created through the API
rounded hours and amounts, `/api/projects/stats/` queried per project,
`docs/metrics.md` named `third_party_costs` and the clean-up's features
wrongly. Decided and done: declining an open deal by hand or by closing
the project by hand warns `counted-on-own`, offers of closed projects
can't become service groups, work moved to a project without planning
mails is reported on the old project, merging people of another
organization warns about their work addresses (`work-addresses`), PATCH
of projects, offers and deals, replacing offers, a deal's status and
postponing reminders accept codes, creating credits accepts the negative
subtotal.

The untested risks of round 43 have been tested (2026-12-14): fixed were
unarchiving sites on archived servers without warning (`archived-server`),
the send dialog's text keeping the total of when it was opened (now
`changed-since-loaded`; `loaded_form_data()` handles dialog prefixes),
moving an employment's start later in the admin without warning about the
gap, break warnings at exactly 5.5, 7 and 9 hours (more than, like the law),
fields the API accepted but didn't output (invoices' contact, postal
address, payment notice, tax rate, VAT and service details; offers' postal
address, retainer and service details; milestone colors; expenses in
foreign currencies), deleting planned work without `allow_delete()`.
Decided and done: setting an organization's central email address or
phone number removes its people's copies, removing the last outage
contact of an active site warns (`last-outage-contact`, web, API and `wb`;
`MINIMUM` raised). Fine: archiving an organization archives people of
active users (it only hides them from contact selections), the `wb`
commands listed were tested already under other names.

Round 44 (2026-12-16, money over time, reports and lifecycle, time and
planning, contacts, hosting and the audit log, the API and `wb`) fixed
its verified bugs: changing the role of the last outage contact didn't
warn (`last-outage-contact`, web, API and `wb`), removing an
organization's central copies from its people didn't refresh their
search text, moving an employment's start later in the user's admin page
didn't warn about the gap, the planning import moved milestones before
work it doesn't list without `work-after-milestone`, `wb` refused codes
on commands using an object's own route (projects and offers update,
offers replace, postpone reminders, deals, milestones), deleting an open
deal didn't warn `counted-on-own`, the key data forecast left out third
party costs logged after the last invoice (since bd38597f3; now counted
with the next projection, the projected gross margin report unchanged),
and the docs (clean-up's paid leave, closing declines the project's open
deals, paid leave confirmation reset by changing the person). Decided and
done: creating a deal is activity for closing old projects, closing a
deal again keeps its notice unless given, people without own email or
phone fall back to their organization's central ones (outage contacts,
site API, vCard, XLSX, "missing email"), the break warning only for one's
own hours, moving an accepted deal off a project warns `counted-on-own`,
the API and `wb` list the copies of central details removed from people
(`removed_from_people`). Decided, documented: the date rule of
`planned=True` (below).

The open decisions of round 44 are done (2026-12-16): hours and costs
entered after their date are activity for closing old projects (forgotten
work), reopening a project through the API and `wb` lists the deals
closing declined (`deals_staying_declined`), the site API accepts the
server's ID as a number. Left alone: removing central copies counts as a
change by people for `archive_unused_contacts()` (consistent, a one-off
per organization).

The untested risks of round 44 have been tested (2026-12-16): fixed were
merging people keeping copies of the central phone number stored before
the normalization (`central_detail_error()` normalizes both now),
employments added at once in the user's admin page overlapping when the
later one came first (saved by their start now), and the budget
statistics' "thereof planned" leaving out third party costs logged after
the last invoice (decided: they count as planned, the next invoice passes
them on; `planned=True` only where projections are compared by month);
documented: anonymizing keeps the contacts in use. Pinned by a test:
archived people added as site contacts are unarchived. Fine: the planning
changes mail lists the recipient's own changes once others' are there
(like the project changes), the project page's projected invoices
warnings use the invoiced gross margin only as a bound until the next
invoice, no other route overwrites stored values with defaults (postponing
reminders requires `until`, the postal address keeps fields not given),
`ready_to_close()` computes the blockers in a fixed number of queries.

Round 45 (2026-12-16, money over time and lifecycle, time and planning,
contacts, hosting and the newsletter outreach, the API and `wb`) fixed
its verified bugs: null for an offer's status, an invoice's tax rate and
`rendered_by` of hours and costs crashed the API, the planning import
refused the context's milestones (`color`), the key data forecast left
out third party costs logged before a project's first invoice and capped
those beyond the invoiced gross margin (and added internal projects'
costs, which are never deducted), declining an accepted deal didn't warn
`counted-on-own`, merging people with outreaches for the same address
crashed, addresses sent the outreach mail already were offered again,
anonymizing left the user's name, email and portrait on outreaches, the
workload report missed January holidays in its last week and had a German
sheet name too long for Excel ("Mitarbeitende" too), the outreach and the
portrait URL weren't translated, and the spec of closing old projects
counted cancelled invoices. Decided and done: the outreach webhook
refuses everything without a configured secret, nothing is created or
sent in the name of a primary contact who left, the outreach's setup
moved from the help to `specs/newsletter-outreach.md`, servers, sites and
groups created with `dry_run` have no ID and URL. Integrated besides:
planned work with hours per week (PR 164), storing either the total or
the hours per week, the total computed on the fly.

The untested risks of round 45 have been tested (2026-12-16): fixed were
approved outreach mails still sent to people archived since or to
addresses removed since, the sender's name and email of outreaches as of
creating the to-do (now as of approving and sending, like the portrait),
the Make import importing addresses again which had been sent the mail,
and changes outputting decimals as entered ("5" instead of "5.00",
`patch_with_form()`). Decided and done: third party costs pending for a
project whose projections have all been invoiced are forecast for the
current month at the earliest, not a past one; the user's admin page
moves the end of an employment and the start of the next one in one save.
Fine: an empty `BREVO_*_ID` setting fails the outreach task loudly (the
other fairy tasks still run, the outreaches are retried); `wb hours move`,
`costs move` and `people remove-phone` were tested already.

Round 46 (2026-12-16, money over time and lifecycle, reports, time and
planning, contacts, the outreach, the API and `wb`) fixed its verified
bugs: the history left out fields with their own column name (the total
of planned work since PR 164), the user's admin page refused moving only
the next employment's start earlier (since 17225b6c9), the planning API
kept the hours per week when the old computed total was sent with other
weeks, merging people dropped the duplicate's sent outreach (the address
was mailed again), outreach addresses differing in case got a second
to-do, creating recurring invoices output decimals as typed, and the API
warned `logbook-changed` when the database's clock was ahead (it loads no
form, `loaded_at` is a `LoadedStateField` now). Decided and done: the key
data's projected column leaves out projections invoiced in any month of
the window, internal projects' logged third party costs don't keep
projections open (`planned=True`), closing before hours, costs or invoices
are dated warns (`activity-after-closing`), one outreach mail per address
also across people, and the person's current primary contact sends when
the one of the to-do left. Discarded as decided: budget transferred in
counting against accepted offers (cash data, clean-up).

The untested risks of round 46 have been tested (2026-12-16): fixed were
creating planned work with hours per week only (the import and the route
refused the missing total as null), the outreach webhook crashing when
Basecamp fails (502 now, Basecamp delivers again), the Make import
stopping on a to-do imported already and picking a random person for
shared addresses, null for the primary contact when creating
organizations and people (taken as the current user), and the key data
computing today's accruals for past windows. Decided and done: the
planning export's `hours_per_week` follows the null convention, the
average is `average_hours_per_week` (`MINIMUM` raised); planning refuses
hours with more than one decimal place; the outreach sends the
recipient's names and organization as of sending. Pinned by tests: the
planned work admin refuses both or neither hours, paid frozen invoices
keep their status, dates, notice and amounts (archived ones are frozen
whatever their date), pending third party costs go with an overdue
projection. Fine: saving deduplicates planned work's weeks, all create
routes output decimals as stored. Left alone: the forecast assumes the
next invoice passes on pending costs (an invoice dated later this month
which doesn't is an approximation), a to-do left in Basecamp when saving
the outreach fails (needs a duplicate to-do ID), an empty salutation of
old contacts can't be sent back unchanged (the web form requires one).

Round 47 (2026-12-17, money over time and lifecycle, reports, time and
planning, contacts, the API and `wb`) fixed its verified bugs: moving
several details of a person at once in the API gave duplicate positions
and the wrong order, null for a single detail's position was ignored,
merging people kept two outreaches for addresses differing only in case.
Decided and done: null for the hours per week without a total is refused
(it fixed the total of the new weeks when weeks were sent too), correcting
a closing date to an earlier one warns `activity-after-closing`, accepting
the first offer of a maintenance project without deal warns
`counted-on-own`, copying an offer with invoiced services into its project
warns `offer-invoiced`, the API creates organizations with primary
contacts who left like people. Left alone: down payments in phases (below),
invoices on closed projects dated after closing (invoicing remaining work
after closing is normal).

The untested risks of round 47 have been tested (2026-12-17): fixed were
planning an offer or a service without hours prefilling 0.0 (refused by
the form), phone numbers stored before the normalization not being
duplicates when merging people or changing a number, the organization's
postal address route answering 404 for an unknown address (an error of
the field now), replacing the last outage contact with an archived person
warning `last-outage-contact` (saving unarchives them), one failing
recurring invoice stopping the others of the day and their owners'
notifications, and `invoiced-in-future` warning on every edit (only when
the date changes now). Decided and done: creating a person with a primary
contact who left warns `primary-contact-left` (they get no newsletter
outreach). Fine: copying planned work with hours per week was tested
already, the planning's week totals round each week's share (the capacity
is exact), the projected gross margin includes internal projects as
documented (only closed ones have projections), Wrapped's favourite
customers by name (duplicates get merged), the planning changes mail
shows the stored total or hours per week when they change (new weeks
alone change neither). Left alone: moving a sent invoice's date later on
a project with budget transferred away doesn't warn (rare, it corrects
itself on the date).

Round 48 (2026-12-18, money over time and lifecycle, reports, time and
planning, contacts, the outreach, the API and `wb`) fixed its verified
bugs: adding a phone number through the API which the person had stored
before the normalization, addresses in the send dialog's Cc differing
only in case (recipient, owner and bookkeeping got the mail twice), year
0000 in the key data details and periods far away in the reports
(crashed; dates between 1900 and 2999 like in the API), people created
with a primary contact who left getting an outreach when reassigned
before the nightly task, the changes by others mail listing the move of
a single-day absence twice (and whether it's vacation next to the
reason), and owners not hearing about the invoices created before a
later period of a recurring invoice failed. Decided and done: deleting
hours or absences of past years warns like changing them
(`past-years-hours`, `past-years-absences`), invoices in preparation of
people who left without open project are on "People who left" and go to
bookkeeping, changing a recurring invoice's owner offers changing the
owner of its invoices in preparation too (else `recurring-invoice-owner`).
Fine: email addresses added to old contacts create an outreach (addresses
are sometimes added late and should be picked up).

Untested risks of round 48, probably fine: merging people leaves the
duplicate's Basecamp to-dos of unsent outreaches; null refused by the
schema has `type` instead of `code`; changing the amount of a past year's
cost doesn't warn (costs aren't working time); a failing project stops
the Monday closing task (no trigger found); web date ranges were
unbounded (bounded now); the organization page's gross margin per hour
subtracts third party costs of invoices without project unfloored;
squeeze's internal type percentages over 100 aren't clamped (a
misconfiguration); recurring invoices sending automatically have no Cc.

Round 49 (2026-12-20, money over time and lifecycle, reports, time and
planning, contacts and the outreach, the API and `wb`) fixed its verified
bugs: reminders reached the sender twice (owner in Cc and sender or
bookkeeping in Bcc), invoices sent to their owner listed them in To and
Cc, deleting external work didn't list the milestone it emptied (API,
`wb`, also with `--dry-run`), deleting the last active person didn't
archive the organization, milestones had no limit ahead. Decided and done:
invoices of people who left on open projects of people who left nobody
active works on go to bookkeeping, the newsletter outreach proposes added,
corrected and merged addresses (the to-do says why and lists earlier
mails) and completing the to-do without a greeting or trashing it rejects
it, the planning changes mail lists external work, changing a recurring
invoice's owner asks a yes/no question about the invoices in preparation
(instead of warning `recurring-invoice-owner`), squeeze says "without
rate" for empty rates and 0.00 (valued at 150/h).

Untested risks of round 49, tested (2026-12-21): fixed the planning
capacity subtracting absences after the employment's end a second time,
squeeze querying the specialist field per user, and the hours per type
distribution dividing by zero without employments (its labels were
German, now translated). Pinned as fine: squeeze's targets with internal
types and a specialist field's rate, the hours per type targets, the
budget chart per month, maintenance without deal credited in full, a
stale payment assignment form, the cash data's project sets (current
figures only for the current week), the absence changes mail
(`return` is right: the changes don't depend on the recipient).

Decided and done: a stale payment assignment form warns (a message, no
form error) that entries were assigned in the meantime and their chosen
invoices ignored; week labels are "CW" in English, "KW" in German.
The timer's `/create-timestamp/` stays `csrf_exempt` for the token: the
timestamps controller works without signing in (a phone's home screen),
so it can't send a CSRF token. Posts without token (session only) need
CSRF now.

Round 50 (2026-12-21, money over time, reports, time and planning,
contacts, the API and `wb`) fixed its verified bugs: moving a service to
its own project, changing a deal's customer didn't warn
`other-customer` when its project stayed, deleting a person deleted its
decided newsletter outreaches (now kept without person, undecided ones
go), planning listed absences after the employment's end (left over from
round 49), `wb me` and the other commands had no or doubled blank lines
between sections, `wb teams` printed `[bold]`. Decided and done: ready to
close keeps projects with hours on services without rate open while
nothing has been invoiced, the deal stats' users filter selects the deals
they contribute to and counts their share (like the web), the forms of
people, organizations, sites and servers warn `changed-since-loaded`,
open invoices keep an organization from being archived with its last
person, people and teams show their planning two years ahead, changing
your own absences in a completed month warns `past-months-absences`.

Round 51 (2026-12-21, money over time, reports, time and planning,
contacts, the API and `wb`, mails and nightly tasks) fixed its verified
bugs: deleting the last contact for outages didn't warn
`last-outage-contact`, the annual working time warnings of January 1st
linked to the new year, absences after the employment's end showed with
0h in the planning (round 50), services holding invoiced entries
reassigned from another service could change their rate, the logging
report's API output a localized string instead of a key, recurring
invoices nested in sites had no `periodicity`, internal mails reached
addresses in To and Cc twice (now deduplicated in `render_mail()`), null
in create bodies had no code `null`, and the rate test posted prefixed
fields. Decided and done: people without any employment see their
absences in the planning with their hours, the invoice form's "Invoiced
so far" subtracts credits, the clean-up lists overdue projections of
internal projects, open invoices keep their contact active and archiving
their contact or customer warns, the planning import and the forms of
planned and external work reach two years ahead.

Round 52 (2026-12-22, the changes since round 51, money over time,
reports, time and planning, contacts and nightly tasks, the API and `wb`)
fixed its verified bugs: outreaches waiting for something (e.g. the
portrait) of a deleted person stopped the older ones every night, people
created through the API with a primary contact who left belonged to the
user creating them for a moment, the send dialog changed other equal dates
in the mail text and didn't warn about long terms it proposed itself, the
year of calendar weeks in the open items, "None%", truncated percentages
and links ignoring the filter in reports, the planning import crashed when
deleting the milestone of work it changed, a deleted user stopped the
Monday changes mail for everyone, replacing absences of completed months
didn't warn, a recurring invoice starting in 9999 looped forever, the ID 0
as a filter returned everything, and in `wb`: `reports logging` crashed
without the reminder about breaks, `-` was stored instead of reading
stdin, `deals stats` showed offers beyond the deals in full, dry runs of
site contacts didn't say so. Decided and done: see below.

Random scenarios through the API (seven runs of 120 steps) and random data
in the reports (five seeds) kept all totals consistent, which covers round
51's risk about key data summed over all months.

The untested risks of rounds 50 to 52 have been tested in round 53, each
one: fixed or fine, see below.

Round 53 (2026-12-22, the changes of round 52, the interface in a browser,
recurring invoices and payments over time, the untested risks, concurrency,
exports and the admin, working time and costs) fixed its verified bugs:
the mail of recurring invoices handed over
was still signed by the previous owner, unreadable answers of Brevo sent
mails again every night. In the browser: the order of sorted contact
details, autocompletes showing something else than what's stored, the timer
without CSRF cookie, Escape closing rejected dialogs, removed offer rows
blocking the form, the offer form on phones. Also: control characters and
formulas in the Gantt chart, long texts in PDFs, breaks without their day,
filters by deleted offers, totals of days across pages, invoices without
project skipping checks, the CSV of invoices, quotes in vCards, the admin's
rules for projected invoices, nonsense input to the API (now a 422),
anonymizing with a failing user, leftovers of round 52.

Random runs of nine seeds (120 to 170 steps, one and a half to two and a
half years across the VAT change) kept all totals, open items, accruals,
reminders and mails consistent.

Open (low): mails of recurring invoices with a total of 0 ask for payment;
running balances from -1000h overlap in the annual working time PDF;
"Theme" and "Close" labels aren't translated; black lines at page breaks
in the new documents.

Untested risks of round 53: a recurring invoice's stored total keeps the
old tax rate at the next change of the VAT until it's saved; two services
invoices of a project created at the same moment, one fails with a 500;
the audit log can be deleted in the admin with `READ_WRITE_ADMIN`;
sorting services and pinning read the CSRF cookie like the timer did.
Not covered: Firefox and Safari, touch, dragging services between offers.

Decided since: a missed Monday loses that week's digest of late due dates
(`?s=late-due-date` still lists them), a newer `wb` against an older server
may fail (it says so before).

Round 54 (2026-12-23, money over time, time and planning around New Year,
contacts and nightly tasks, the API and `wb`, the interface in Chromium,
Firefox and WebKit, the installations' own feature settings) fixed its
verified bugs: lines of services invoices with a lowered cost kept all of
their third party costs, which were deducted twice; hours and breaks logged
through the API left their timestamp open (`--timestamp`); replacing offers
through the API lost external references and closed services; vacation days
were off by 0.01 or showed corrections of 0.00; links to the working time
of others silently showed one's own; buttons leading to refusals without
bookkeeping or planning, and mails about planning updates without planning;
nightly tasks after a lost database connection, budget alerts repeated every
night, a 404 of Brevo counting as sent. In the browser: swiping the weeks
calendar selected weeks, going back showed filters which weren't applied,
Chrome copied the year 0002 to the end of absences, tooltips below dialogs,
the timer's selection on touch and positions when zoomed. Also: the ID 0 as
a filter of notes and recurring invoices, IDs in dry runs of contact
details, outdated skills, the total of expense reports. sentry-sdk 3 sends
neither form contents nor cookies nor tokens.

Invoices saved before keep the third party costs which are too high:
workbench-fhag has two lines written off like this, without effect on the
totals (more third party costs have been logged on both projects), the
other installations none.

Untested risks of round 54: rounding of half cents differs between the
report API and `currency()`; offers sent again after a change of the VAT keep
their rate without warning, and sending services invoices doesn't check the
rate either (matters at the next change, together with the fixed dates of
`warn_about_tax_rate()`); `create_holidays` brings back holidays deleted on
purpose; `--rendered-by ""` in `wb` drops the filter; the form for costs
fails without any exchange rates when the rates service is down; mails Brevo
accepted without answering in time are sent again; Android's back gesture
may close changed dialogs. The reload of outdated timers when going back in
Chrome hasn't been seen working (the bfcache is off in the tests).
Not covered: swiping in Firefox and Safari, the order of pinned projects.

Round 55 (2026-12-23, the changes of round 54, less used money features, all
forms and changing routes, documents, exports and search, the interface,
documentation against behaviour) fixed its verified bugs. For customers: the
last document's watermark on all pages of combined PDFs, "Seite 0" on
enclosed invoices, later pages of long invoices, empty pages. In forms: the
service type of added services in the offer form (since 2026-12-10, their
hours could be saved without rate), entries on services closed for logging,
`closed-before-offered` in the status dialog, dates far away, invalid
closing dates, second clicks on slow dialogs, Enter while an autocomplete is
searching. Also: vacation days of absences spanning months, the third party
costs of invoice lines lowered later, queries per month in the accepted
deals, the period of labor costs, quotes in account statements, sheet names,
long notes in the annual working time PDF, printing in dark mode, IDs of help
texts and errors for screen readers, the planning import (it deletes too and
lists what), and about twenty texts of the help, `wb` and the translation.

Random runs of nine histories (120 to 250 steps) kept projects, campaigns,
deals, labor costs, green hours, key data, cash data and squeeze consistent.

Open (low): forms whose row (a service, an email address) has been deleted in
the meantime can't be saved, with an unclear message; saving planned work of
a declined offer warns every time in the web interface; the debtors export lists invoices as they were before the
freeze it does; contrast of muted figures and of the planning; filters and
autocompletes for screen readers; `import_holidays` raises months again in a
second run when they are short by more than their holidays; the signature
block of the offers PDF (reportlab) gets a page of its own.

Two independent reviews of round 55 (2026-12-23) found and fixed: a second
click in the timer while a dialog was loading reset the wrong activity, the
tab for signing in was blocked after a few seconds (now a link), Ctrl-Enter
and clicking save dropped the text of a searching autocomplete, the services
named when replacing offers, sheet names of similar ledgers, the archive date
of the debtors export, leftovers in texts. Labels and help texts of
autocompletes belong to the visible field.

Untested risks of round 55: to-dos Basecamp creates but answers too late are
created again; account statements not in UTF-8 lose their umlauts; two value
types with the same title in the deal statistics of the API.
Not covered: nonsense values through the API's routes of the logbook, offers,
planning, projects and services; scanning QR codes; real screen readers.

Round 56 (2026-12-25, the changes of round 55, working time, money over time,
planning and forms from the server's side, contacts, users and nightly tasks,
nonsense values through the API's routes of the logbook, offers, planning,
projects and services, `wb`) fixed its verified bugs: the expected balance
counted a share of public holidays within absences as target time left (since
2026-12-23); ignored warnings came back when another server process answered
(the checkbox had the name of the process' start); lists with equal dates
repeated entries on the next pages and left out others; the planning mail
named deleted milestones and offers by ID and work deleted before the mail
"None"; new deals and campaigns weren't found by their code; payments kept the
initials of anonymized people in their search text; signing in compared email
addresses case-sensitively; half cents were rounded down in the web interface
and up in the API; "Cost by month" left out budgeted services which count in
their group. In the API and `wb`: numbers as dates, blank titles, characters
which can't be stored in dry runs, the ID 0, planning dates far away, null for
fields which can't be changed, very long numbers (500), emojis in printed text.

Random histories (13 of 150 steps with money, 25 of up to 150 steps with
contacts, the nightly tasks daily from 2026-12-08 to 2027-03-02 with failing
mails, a year of working time) stayed consistent.

Untested risks of round 56: invoice lines accept third party costs above their
cost without warning when they're given explicitly (logged costs warn);
merging people may drop the duplicate's approved but unsent outreach when the
person kept has an open one for the same address; the admin saves people
before their details, the search text may be outdated; nonsense IDs in the web
interface's API tokens page and when sorting services; `?customer=0` gives the
Gantt chart for customers.
Not covered: a browser, squeeze per person, the web tables and exports against
the API, nonsense bodies outside of the areas above.

Round 57 (2026-12-27, money over time, working time and planning on other
dates, contacts, users, hosted sites and nightly tasks, the API and `wb`, the
changes since round 55) fixed its verified bugs. Sites: an invalid host name
stopped the daily mail, the warning about blocked renewals disappeared with
the host name or its site, interruptions of the resolver were reported as
missing addresses. Half cents were rounded to even in the closing mails.
Superscript digits in query parameters and impossible detected timestamps were
server errors. In the API and `wb`: `since` was ignored when reassigning
people to someone (everyone was reassigned), the ID 0 was dropped in four
places, yes and no were numbers (`true` was one hour), titles, short names and
keys of files listed twice (the last one won) and closing fields of reopened
deals were dropped. Tests about past days would have failed in January.
The docs contradicted each other about the green hours of projects with only
declined offers (profitable, see "Reports and key figures").

awt, logbook, timer and planning (440 tests) passed on dates around the turn
of the year, daylight saving changes and February 29th, as did reports,
accounts, projects and nightly tasks (670 tests). Random data sets with money
(76), planning (60) and timestamps (300) stayed consistent.

Untested risks of round 57: "Check now" waits up to 15 seconds for connecting
and again for the answer, longer than a proxy may allow; Cloudflare's 520 to
526 count as an answer of the site; host names with ß are looked up with ss;
signing in prefers the exact spelling of an email address, also of an inactive
user; the output of services hides `effort_rate` without CONTROLLING as null;
`wb recurring-invoices update --change-invoices-owner` alone seems to change
nothing; phases which began
more than two weeks ago without work may look cut off in the Gantt chart.
Not covered: a browser, payment import parsers, recurring invoices and
reminders over time, web tables against their exports, whether the skills name
existing commands (true now, no test).

Round 58 (2026-12-29, payments, recurring invoices and reminders over time, the
change of the VAT, the same figures in pages, exports, the API and `wb`, squeeze
per person, contacts, sites, access and nightly tasks, the interface in
Chromium, Firefox and WebKit, the skills, nonsense values on the remaining API
routes, New Year) fixed its verified bugs. Money: running recurring invoices
showed totals with 7.7% VAT until they were saved again (their invoices were
right), changing whether they're liable to VAT didn't warn about invoices
created already, the send dialog didn't warn about the tax rate, totals shown in
forms were 5 cents lower than saved for some amounts. Interface: a double click
in the timer logged the hours twice, a slow session check dropped the text of an
autocomplete and saved the previous object, "Close" and "Theme" are translated.
Reports: value types and internal types with the same title (the last one won
in the API and the CSV of `wb`), periods ending before they start, the empty
budget statistics export. Also: budget transfers on the project page without
CONTROLLING, search texts of people changed in the admin, sign-in with an
inactive user of the same address, unusable account statements, nonsense IDs.
In the API and `wb`: `services` of other invoices and `change_invoices_owner`
without a new owner were ignored, unknown options of `wb timestamps` became
notes (`--dry-run` saved one), dry runs showed IDs which didn't exist.

No wrong amounts in the reports: seven random data sets over 18 months agreed
between pages, exports and API, squeeze, budget statistics and labor costs with
an independent computation too. 1641 invoices of 48 recurring invoices over 28
months had no gaps or overlaps. About 14'000 nonsense requests led to no server
error. Every command and option named in the skills exists. Working time around
New Year (12 kinds of employment on seven dates) is right.

Open (low): negative credit entries can be imported but not edited (none so far);
forms whose row has been deleted meanwhile say "hidden field id" instead of
"remove the row"; saving planned work of a declined offer warns every time; very
long words make the project page scroll sideways on phones; types of contact
details consisting of spaces are saved empty.

Untested risks of round 58: the next change of the VAT needs code
(`default_tax_rate()`, the choices, `warn_about_tax_rate()`); two bookings with
the same bank reference but different amounts collapse into one, a booking
exported first without and later with reference is imported twice; the timeout of
the site check applies per address and not to the resolver; host names with ß are
looked up with ss; merging into a person without organization doesn't warn that
their work address becomes the organization's; `wb` rounds percentages twice.
Not covered: contents of the PDFs, touch gestures, dragging in the planning, the
absence calendar, concurrent changes of planned work and absences.

Locally, the clock of the Podman VM may run ahead of the host's: tests
comparing it with the audit log fail now and then (e.g.
`test_unchanged_amounts_follow_the_source`, `logbook-changed`).

## Decided

### Round 60 (2026-12-30)

- The reports have been compared with an independent calculation from
  `docs/metrics.md` (21 random sets of data over 14 months, before and after
  random changes, about 122,000 figures): no difference.
- Copies of recurring invoices for another customer warn like changing the
  customer. They keep whether projects are created.
- Texts which only differ in their line endings keep the stored ones when
  saving, so that the history doesn't show them.
- The planning import updates milestones with only the given fields; the web
  page can ignore warnings, errors not.
- The dashboard shows the own hours of today and the last day before with hours
  (up to seven days ago). Hours logged ahead appear on their day.
- Merging organizations warns about running recurring invoices with the
  previous name in their postal address (`recurring-invoice-address`), not when
  the name stays the same; it doesn't change the address.
- Addresses with many lines are made smaller in PDFs.
- `wb deals search --period` keeps showing only open deals unless `--status` is
  given.
- Not covered: PDFs of expense reports and the annual working time, Safari,
  access to all pages without features (only read), real changes by others in
  between, deal funnel and squeeze targets in the comparison of the figures.

### Round 59 (2026-12-29)

- Services in projects and offers warn about third party costs higher than
  their cost, also at a cost of 0. The offers API lists it in `warnings` like
  its other hints, without refusing the offer.
- Copies of recurring invoices keep their site, how new invoices are sent and a
  mail which has been changed; a proposed mail is proposed again. Copies of
  projects keep the campaign, the cost center, the budget alert and suppressed
  planning mails.
- Sending offers compares the tax rate with today's, not with the date of the
  offer.
- The export of the invoice list stays a CSV on purpose, it's much quicker than
  XLSX. Texts starting with "=" or "-" may be read as formulas by spreadsheets;
  may be revisited.
- The planning export for a period lists milestones due in the period only, not
  those whose phase covers it.
- Texts which only differ in their line endings aren't changes (browsers send
  CRLF, the API stores LF).
- Checked for the turn of the year 2026/27 (week 53): the nightly tasks, mails,
  annual working time and planning from 2026-12-28 to 2027-02-01.

### Round 58 (2026-12-29)

- The feature CONTROLLING is gone, it was on for everyone in all installations.
  Whatever required it (offers, invoices, amounts, reports) is for everyone who
  signs in; earlier decisions mentioning it are superseded. The static
  `ReportingToken` still only gets key data and cash data.
- Invoices keep one VAT rate (`specs/mixed-vat.md`). Invoices of recurring
  invoices get the rate of their service period, also when the freeze date moves
  them; the higher one if it changes in between. Sending offers with another
  rate than the current one warns.
- Third party costs higher than the cost (lines) or the subtotal (fixed amounts,
  recurring invoices) warn, like logged costs.
- The dunning mail shows what the reminder asks for (all overdue invoices of the
  contact) and the number of payments which haven't been assigned.
- The dialog of a site check opens at once and loads the results.
- `analyze_deals` is removed. Its monthly cron job in workbench-fhag's
  `values.yaml` (ArgoCD repository) has to go with the next deployment.

### Round 57 (2026-12-27)

- Merging someone into a person without organization: the person kept gets
  the duplicate's organization.
- Removing people from groups they aren't in isn't an error (API and `wb`).
- Host names are taken out of pasted URLs and lists when saving and checking
  sites; what isn't a host name can still be saved, the daily mail reports it.

### Round 56 (2026-12-25)

- The name of the "Ignore warnings" checkbox changes every three hours on
  purpose: ignoring warnings should stay intentional, requests always sending
  the codes stop working. The name follows the clock (the same for all server
  processes), the previous one still counts.
- New work in the planning of a person is for this person, not for oneself.
- "Cost by month" lists all budgeted services.
- The payment notice of invoices is only advisory: details of a payment which
  has been moved to another invoice stay in it.
- Part-time people working on fixed days: the expected balance may be a few
  hours too high after an absence which isn't working time (documented), the
  report doesn't know on which days someone works.

### Round 55 (2026-12-23)

- Deal values are gross margin (without third party costs) everywhere, also
  in squeeze. In German gross margin is "Umsatz bereinigt" on all pages.
- Forms open for more than ten minutes check the session before saving and
  ask to sign in in another tab, what has been entered stays.
- PostgreSQL's JIT is off for the planning capacity (measured in
  workbench-fhag: 0.3s instead of 1.3 to 2.8s for a person), which replaces
  round 45's decision.
- Offers are found by their project's title, deals aren't.
- Suppressing planning update mails doesn't hide provisional work from the
  clean-up of the project's owner.

### Round 54 (2026-12-23)

- "Hours per type" shows the internal percentages of people to everyone with
  CONTROLLING, only the history needs PRODUCTIVITY.
- Menu entries of reports which can't show anything without a feature
  (INTERNAL_TYPES, PLANNING, PROJECTED_GROSS_MARGIN) are hidden, the pages
  stay reachable.
- Without PLANNING nobody gets the mail about planning updates, also not
  for the absences in it.
- Budget alerts count as sent once one of the recipients got them.
- Error reports to Sentry contain the user's ID and the names of the
  submitted fields, but only numbers, dates and checkboxes as values
  (`workbench/tools/sentry.py`); local variables stay in.
- workbench-bfag has no public holidays on purpose: they're entered as
  absences, creating them would count them twice unless the annual working
  time is adjusted too.
- workbench-dbag has PERSONNEL_ADMINISTRATION on for everyone: only two
  people use it, mostly without logging hours or absences.

### Round 53 (2026-12-22)

- Saving the same object at the same moment isn't guarded against: forms
  and the API write all fields, the last one wins (parallel PATCHes lose
  changes, an invoice changed while it's being mailed goes back to in
  preparation). Locking rows was tried and reverted: it needs a lock order
  everywhere (deadlocks), and parallel editing practically never happens:
  invoices are edited by the person who manages the project.
  Don't propose it again. Only sending an invoice twice is guarded.
- "Old projects" counts costs as activity too, like the closing (instead
  of hours only, round 41).
- Dialogs for hours, costs, services and absences are shown in their own
  tab like all others, the redirects to lists are gone.
- "Down payments not applied" leaves out those of recurring invoices with
  their own project.
- The history shows expected hourly rates and the internal percentages of
  people only with PRODUCTIVITY.
- Reactivating a recurring invoice also warns for a single period whose
  invoice would be overdue when it's sent automatically
  (`recurring-invoice-overdue`).
- Paid invoices in frozen months can be set back to sent when no payment is
  assigned to them anymore; amounts, dates and tax stay locked.

### Round 52 (2026-12-22)

- Invoices of recurring invoices whose due date has been removed say
  "zahlbar bis ." in the send dialog's text: left alone.
- The send dialog finds the due date in the mail text by the words before
  it; if those have been rewritten it doesn't follow anymore.
- The accounts payable address may be the address of one of the
  organization's people.
- Only people with CONTROLLING get invoices in the closed projects digest.
- In the first days of January, hours of the past year in the same week
  are refused with their own message, their timestamps aren't counted as
  unlogged without LATE_LOGGING.
- Documents: Inter (close to Graphik) without colour, tables with hours
  and rates in columns; optional services in the same columns, grey and
  italic.

### Round 51 (2026-12-21)

- Hours have no `past-months-hours` warning: they're locked by week, only
  late logging changes completed months (unlike absences).
- API validation errors keep pydantic's `type` and English messages for
  type errors; only null gets the code `null`.
- People without any employment see their absences in the planning with
  all their days (freelancers); with employments only days within them
  count.
- Credits lower what has been invoiced everywhere, also in the invoice
  form's helper.
- Overdue projections of internal projects count in the reminder and the
  clean-up.

### Round 50 (2026-12-21)

- Search filters for projects, offers etc. (`--project`, `project=`)
  take IDs only, not codes: the code format may change.
- The `last-outage-contact` warning names the sites to everyone, also
  without the hosting feature: the outage contact matters and site titles
  aren't secret.
- Ready to close: hours on services without rate keep a project open
  while nothing has been invoiced (they may still need a rate).
- Deal stats for users (web, API and `wb`) count the deals they
  contribute to and their share of the value.
- Your own absences in a month of the current year before the logbook
  lock's month warn (`past-months-absences`), they aren't locked; those of
  others are reported to personnel administration instead.

### Round 49 (2026-12-20)

- Newsletter outreach: one mail per person in principle, but in doubt one
  too many. Instead of rules suppressing outreaches, the nightly task
  proposes more (addresses added, corrected or merged in), the to-do says
  why and lists the person's earlier mails, and the primary contact
  rejects what shouldn't be sent (completing without a greeting or
  trashing the to-do). Merging keeps one outreach per address.
- Invoices of people who left on open projects of people who left nobody
  active worked on during the last 30 days go to "People who left" and
  bookkeeping (changing a recurring invoice's owner doesn't move its
  projects).
- Questions which the web asks only sometimes are required yes/no
  questions, not warnings: `false` answers them in the API and `wb`.
- Squeeze values hours on services with an empty rate or 0.00 at
  `BASE_HOURLY_RATE` (an assumption, not a default rate) and labels them
  "without rate"; "undefined rate" elsewhere means empty rates only.
- Deleting costs of past years doesn't warn (round 48: costs aren't
  working time); the deal API filling `customer: null` from the contact's
  organization and `/api/projects/internal-types/` without the feature are
  fine.

### Round 48 (2026-12-18)

- Email addresses added to existing contacts create an outreach, also
  years later: addresses are sometimes added late and should be picked
  up. People created with a primary contact who left get none when
  reassigned before the nightly task.
- Invoices in preparation of people who left without open project (e.g.
  of their recurring invoices) are actionable like overdue ones (People
  who left, bookkeeping).
- Phone numbers saved before they were normalized (July 2019) are
  normalized by a migration (`0042_normalize_phone_numbers`), invalid ones
  and a person's second copy of a number (mostly an old import's
  "organization Work/Fax" copies) are deleted: stored numbers are compared
  as they are now, numbers typed in the API are still normalized.

### Round 47 (2026-12-17)

- Invoiced third party costs stay the larger of the down payments' and
  the other invoices' also for down payments in phases (a down payment no
  final invoice has applied yet deducts too little): it occurred once
  with 9.00 on the data copy, while final invoices repeating down
  payments' costs without applying them occur on 9 old projects, which
  adding unapplied down payments would count twice.
- Third party costs logged after the last invoice count with the next
  invoice (`planned=True`) also when they may never be invoiced: since
  2023 costs after the last invoice were left uninvoiced on 1 to 4
  projects a year with small amounts, and the budget statistics show
  projects with large third party costs.
- The planning API refuses null for the hours per week unless
  `planned_hours` is given: be explicit, the total before or after new
  weeks would be guesswork.
- Invoices on closed projects dated after the closing date don't warn.
- The API creates organizations (like people) with primary contacts who
  left; the web forms and the update routes offer active users only.
  Creating a person with one warns `primary-contact-left`: they get no
  newsletter outreach, also not once reassigned (bulk reassignments of
  old contacts must not send anything).

### Round 46 (2026-12-16)

- The key data's projected column counts invoices up to the end of the
  window (or this month, whichever is later) against projections.
- Internal projects' logged third party costs are overhead also when
  comparing with projections (`planned=True`).
- Closing a project before hours, costs or invoices are dated warns
  (`activity-after-closing`), backdating stays possible.
- Newsletter outreach: one mail per address across people; the person's
  current primary contact sends when the stored one left.
- The planning API's "computed total sent back keeps the hours per week"
  only applies with the same weeks.

### Round 45 (2026-12-16)

- Codes in request bodies: projects and offers are taken by ID where
  they are created (invoices, notes, services: `InvoiceIn.project` and
  `offer`, `NoteIn.project`, `ServiceCreate.project`, `wb invoices/notes
  create --project`), groups by title in lists (`add_groups`, `groups`);
  codes only in lookups, deletions, `wb` arguments and on an object's own
  routes (narrowing the decision of round 43 below).
- Breaks: overlapping breaks count twice and the break warning only
  checks new hours (not raising an existing entry): left alone.


### Round 44 (2026-12-16)

- Projected invoices (`planned=True`): third party costs dated
  (`rendered_on`) up to the project's last invoice of any type count
  against past projections, also when logged later or when the last
  invoice (a down payment, a credit) doesn't pass them on; documented.
- Left alone: changing an employment's user in the admin warns about the
  planned work of the new user only.

### Untested risks of round 43 (2026-12-14)

- Codes are accepted where people and agents type an identifier (lookups,
  deletions, `wb` arguments, project fields of changes) and on the
  routes of an object's own URL; routes nested under a project take IDs
  (`wb` passes IDs there): once looked up, everything works with the ID.

- Site domains aren't compared with other sites' titles and domains,
  only titles warn (`duplicate-site`): left alone.
- Project planning shows the weeks of the project's work only: projects
  whose work lies in the past show no current weeks (new work is added
  with the form), else old projects would show every week since (pinned
  by `test_this_week_index`).
- Two invoices deducting the same down payment at the same moment: each
  form checks again when saving, only a true race gets through, left
  alone.

### Round 43 (2026-12-14)

- Invoices not liable to VAT round the total to 5 cents without a
  rounding line; reports count the subtotal (left alone).

### Round 42 (2026-12-14)

- Merging a recent duplicate which brings nothing (no details, notes,
  groups or people) doesn't count as use of the contact kept: it may
  still be archived as unused (left alone).

### Untested risks of round 41 (2026-12-14)

- Turning off `applies_to_organizations` drops the memberships of
  organizations without people: left alone, such organizations are
  archived when unused anyway.
- The accepted deals report credits the current owners: changing data
  changes past months, attribution isn't what matters most (left alone).
- The API's `service`/`offer` keys are titles or codes in the output but
  IDs in the input (deals' `values`/`contributions`, services' rate and
  hours names differ too): inconsistent, left alone for now; sending
  them back fails loudly, renaming breaks clients.
- Milestones of closed projects can move into the future (planned work
  can't): harmless, left alone.
- Creating and replacing offers with services through the API uses its
  own rules (`_apply_service()`), not `ServiceForm`: the warnings about
  unspecific titles and descriptions which are only a URL aren't checked
  there. Left alone: forms are preferred where it makes sense, but
  educating machines about titles matters less than a simple call.

### Round 41 (2026-12-14)

- Archiving unused contacts counts changes by people (`user-<id>-…`,
  also through the API) and creations by anyone, not changes of data
  migrations or tasks.
- Rows of audited tables which were dropped are pruned after the longest
  period (five years).
- Closing projects by hand declines sent offers nobody answered, like
  the closing task, after a warning (`offers-declined`).
- Open deals without decision date, or with one in the past, don't keep
  a project open: the closing announcement lists the deals it will
  decline, that's enough (pinned by `test_announcement_lists_deals`).
- Linking a deal to a project whose accepted offers or invoiced
  maintenance count on their own warns (`counted-on-own`), not for
  declined deals nor while another open deal makes the offers wait.
- The clean-up's "Old projects" (60 days without activity) stay on the page,
  out of the Monday mail; the closing task mails those it closes.

### Round 40 (2026-12-13)

- Offers accepted or declined before, put back into preparation with
  their dates cleared, are treated as never sent (the clean-up may offer
  "Discarded"): they aren't accepted anymore, and accepted offers are a
  projection too, only paid invoices are hard money (left alone).
- An employment added inside an open-ended one cuts the open-ended one
  off for good, without warning: edits by personnel administration are
  intentional (left alone).
- Deleting offers accepted before and put back into preparation doesn't
  warn, like discarding them (same decision).
- Moving planned work by weeks doesn't warn about its past weeks (it's
  how a project's schedule shifts).
- Merging organizations keeps the duplicate's differing billing address
  in the notes, like the other central details.

### Untested risks of rounds 36 to 39 (2026-12-13)

- Offers of projects whose open deal is decided more than four weeks
  ahead stay in the clean-up (left alone).
- Down payments and credits don't get the tax rate warning: the
  service period decides the VAT rate, not the invoice date, and they
  have none (left alone).
- Cancelling an invoice releases its entries also on closed projects
  with a locked logbook (documented).
- Reassigning planned work with weeks before this week warns
  (`past-weeks`).
- The deal history lists customer changes too.
- Cancelling an invoice with an assigned payment warns (`has-payment`),
  in the settle dialog and the invoice form, not only when leaving
  "paid".
- The dunning letter lists the invoices with their numbers.
- The API's default postal address of invoices skips the contact's
  private addresses unless the customer is a private person.
- Declining offers with invoiced services doesn't warn (left alone).
- The invoice list's "Due" filter and the key data include credits
  (kept, pinned by a test); the open items chart leaving out overdue
  credits isn't documented further; projections on internal projects
  aren't refused.
- Projects with deals can't be deleted; changing a project's customer
  warns (`customer-update-but-deals`), its deals keep their customer.
- The deal history lists project and owner changes; deals filter by
  project in the API and `wb deals search`.
- Reports use the project's current type (documented).
- Dragging planned work offers "Ignore warnings" when the answer has
  only warnings.
- A failing anonymization notice doesn't stop the others; the users
  count as announced once someone got it.
- The monthly working time warning only covers people employed during
  the month.
- The changes mail marks entries deleted since instead of leaving them
  out.
- `person_in_use()` counts a link to an active user (not site
  contacts).
- Accepted offers without `closed_on`: counted on the data copy first
  (one), then dated by a migration and kept dated by a constraint.


- Projects of deals can't become internal (refused, like deals can't be
  linked to internal projects).
- Archiving an organization warns about its people who are the contact
  of other customers' open projects and deals (`archive-open`) or
  running recurring invoices (`archive-running`).
- Squeeze averages the employment percentage over the period's days
  (fixed, not documented as an approximation).
- The project budget chart runs until the last entry dated after today;
  the docs follow the code.
- Saving a team removes members who left, also from the team planning
  (documented, not changed).
- New invoices without offer are liable to VAT like the project's
  accepted offers when they all agree.

### Round 38 (2026-12-13)

- The deal page counts the offers beyond the deals with the report's
  rule (`offers_beyond()`): offers with a negative gross margin count
  nothing, they don't take back what earlier offers counted.
- Deactivating a user renews their timer token, like deleting their API
  tokens.
- Reopening a deal of a closed project warns (`project-closed`).
- Archiving a person who's the contact of open projects or deals warns
  (`archive-open`); merging archived people unarchives the person kept
  when the duplicate is in use (open projects or deals, running
  recurring invoices), like merging organizations.

### Round 37 (2026-12-13)

- Deals: one rule for all time instead of the switch date. Per project,
  accepted offers count beyond the project's accepted deals (all of them,
  also those accepted before or later), open deals make them wait. The
  old links became the deal's project, deals linked to several projects
  were split (`specs/deals-projects.md`, "Simplified"; past years change
  by −3% to +4.5% on the data copy). Rejected: offers replacing deals
  once accepted (most deal value would lose its value type), dating
  deals by their project's first offer (more complex, gains little
  besides the known offers of November 2024 with deals of 2025-01-01).
- Budget transfers backed by invoices dated after today warn
  (`invoices-dated-later`), they aren't refused.
- The workload report stays a monthly approximation (holidays and
  capacity by the month's average employment percentage), the docs say
  so.
- Correcting only a payment's total leaves the old amount in the payment
  notice: it never happens.
- Renaming people and organizations to the name of an archived one warns
  (`duplicate-name`) like active ones, the message says to unarchive.

### Round 35 (2026-12-13)

- Services of service groups always default to "as offered" when
  invoicing, like services without offer: a fixed rule, not whatever
  gives the higher invoice per case (in the data, the budget is higher
  for most services of service groups).
- Private addresses (types like Home, Privat) aren't the organization's:
  not offered to colleagues, not listed on the organization page or in
  the API's `postal_addresses`, not changed for all people.
- Payments and cancellations can't be dated after today (refused, not
  warned about).
- Private postal addresses stay defined by their type (no field):
  `PostalAddress.is_private` decides, the person page shows a badge.
- The API refuses unknown query parameters (`unknown_parameter`), also
  the web interface's (`?copy=`, `?replaces=`, `?status=`); it found a
  test filtering absences by `year`, which doesn't exist.
- Deactivating a user deletes their API tokens.
- Invoices of recurring invoices keep the dates of their period when sent
  by hand.
- Reopening a project doesn't restore the deals closing declined, it
  names them; reopening them stays a decision.
- Closing a project before its settled offers were sent or its declined
  deals were created warns (`closed-before-offered`), like deals.
- The absence calendar of a year lists everyone employed that year, also
  people who left since.
- Wrapped's buddy leaves out internal projects, everyone shares them.
- The organization page's "Sold" is the accepted offers, without budget
  transfers.
- Organization notes are searchable; sites are searched in full text like
  contacts (domains, notes, customer, server), archived ones found and
  marked.
- Merging organizations appends the duplicate's differing central
  details (email addresses, phone number) to the notes.
- `docs/metrics.md` follows the code for maintenance without deal (the
  floor).
- Old invoices in preparation keep their contacts from being archived.
- The amount help also counts sent invoices which aren't frozen (spec
  fixed).
- The clean-up offers "Accepted" with the last acceptance date for offers
  accepted before and put back into preparation.

### Round 36 (2026-12-13)

- Changing a recurring invoice's customer warns while recipient or
  postal address are the previous customer's (not reset), and about
  invoices of later periods created already.
- The profitability (squeeze, project profitability, project stats API)
  counts invoices dated after today; the docs say so (not changed to stop
  at today).
- The hours prefill counts the latest activity within 12 hours, also
  yesterday evening's (help fixed, the code stays).
- Logging hours and costs in frozen months doesn't warn.
- Accepting an offer of an open deal warns (`open-deal`); offers of deals
  decided later stay in the clean-up.
- Archived sites are marked in their name (`Site.__str__`), reactivating
  a site unarchives its contacts for outages, moving a site contact to
  another organization warns (`organization-update`).
- Hours can't be logged for people who left.
- The weekly balance chart has no vacation correction, the help says so.
- Deals will be linked to at most one project (not to offers), a project
  can have several deals; accepted offers beyond a deal's value count
  without value type in the month of the offer that went over, open deals
  keep their value entered by hand. Spec to follow, checked against the
  data copy before switching.

### Users

- The Django admin shows descriptions of sickness absences and their
  history to admins without `PERSONNEL_ADMINISTRATION`: unclean, left as
  it is, more people have access to the database server anyway (decided
  2026-12-10).

- The Django admin's log is pruned after five years (decided 2026-12-10):
  its descriptions name people, also of rows deleted since, and can't be
  matched to a user reliably. Squeeze and hours per type refuse periods
  before `complete_since()`: ten years back, or the end of an employment
  of someone anonymized who was deactivated before it ended. Hours per
  type reads today's internal types for any period.
- Users and employments stay in the Django admin (decided 2026-12-04, the
  spec was deleted again): web pages would mostly rebuild the admin, the
  only real improvement was extending the previous employment after a
  gap. Personnel administration creates users, there's no
  self-registration.
- Users are anonymized ten years after they were deactivated
  (`specs/anonymize-users.md`); anonymized users stay as placeholders and
  can't be reactivated. Squeeze refuses periods more than ten years back
  (their absences and internal types are gone); the API outputs `#17`,
  which no filter accepts; links of the web interface filter the logbook
  by them. Their contacts can't be reassigned by short name (suggestions
  work), anonymizing archives those still having them as their primary
  contact. Inactive users can't have an employment without end.
- All users have initials and a full name (no fallbacks to the email
  address), active or not: the initials identify them in the API, the
  planning import and `wb`. Only anonymized users have blank names, their
  getters return placeholders.
- Anonymizing empties the hourly labor costs and green hours targets of
  employments too (decided 2026-12-09): after ten years the rest of the
  data for reports of that time is gone anyway.
- Ending an employment or deactivating someone warns about their planned
  work after the last day and deletes nothing (decided 2026-12-09):
  someone may take it over.

### Invoices and payments

- The end date of a recurring invoice cancels the auto-renewal: the
  period running on it is invoiced in full (decided 2026-12-11; the
  status and the warning about invoices created already say so).
- Payments assigned to invoices marked as paid by hand set the payment
  date to their value date and add their details (decided 2026-12-11).
- Invoicing an offer selects optional services with logged work as
  offered, like the others (maybe the customer ordered the option); a
  hint below "as offered" says that the option may not have been ordered
  and isn't in the offer's total (decided 2026-12-11).
- Projects created by recurring invoices (`create_project`) take the
  recurring invoice's owner and contact as they are, also an owner who
  left: there's no better way to decide.
- Recurring invoices with `create_project` aren't closed automatically,
  their projects stay accruals while they're open. Closing old projects
  closes them once the service period of their down payment has ended
  without activity since.
- The tax amount is the total minus the total excl. tax, so it absorbs the
  rounding to 5 cents (no rounding line). The total in the browser is
  informative and may differ from the server's by 5 cents.
- Recurring invoices get the tax rate of their invoice date. They may mark
  their invoices as sent directly (`mark_as_sent`, off by default). Sending
  on day 15 or later warns that they'd be overdue at once; the 15 days are
  hard-coded.
- One payment per invoice; payments differing from the total warn.
  Unassigning a payment leaves the invoice paid (bookkeeping notices), the
  form warns; leaving "paid" with an assigned payment warns too. Payments
  aren't assigned to credits.
- No warning for payment dates before the invoice date, for invoices going
  from preparation straight to paid, or for final invoices deducting a down
  payment dated after them. Closing a project whose only invoices are down
  payments doesn't warn about unapplied down payments.
- Cancelling accepts a `closed_on` in a frozen month (changing that
  month's `canceled_invoices_total_excl_tax` in the key data API): it's
  the only way to remove an invoice then, and it leaves a trace.
- The amount and discount helps of invoices count sent and paid invoices
  and list those in preparation separately. Overdue receivables of the
  cash data leave out credits (never paid), the open totals net them.
- Credits aren't applied to services: the services form's "invoiced"
  leaves them out (the customer doesn't pay that amount; the fixed amount
  form's "invoiced so far" subtracts them, round 51), and they raise "work not invoiced" and
  "accepted offers not invoiced" (documented).
- Dunning letters don't net credits (rare, bookkeeping handles it) and have
  no total row.
- Offers aren't invoiced in instalments: partial payments are down payments
  (without service lines), the final invoice still defaults to the offer
  and deducts them; additional work is offered as new services.
- Invoicing an offer doesn't preselect optional services (from the logbook
  they are, work has been logged on them) and starts with its discount.
  Selected services are invoiced also with 0 (their entries are written
  off); only unselected ones are skipped. The logbook cutoff date applies to
  lines invoiced as offered too.
- Cancelling the invoice of an offer whose service also has a later invoice
  from the logbook makes the next invoice default to the logbook: unlikely,
  obvious and easy to correct (lines invoiced from the offer can't be told
  apart).
- Deleting or cancelling a services invoice doesn't undo `disable_logging`.
- Entries with `hours_for_invoicing=0` stay unarchived if their service has
  nothing else to invoice.
- Third party costs stay editable in frozen invoices and projections
  (incorrect costs make the reporting incorrect). Projected invoices on or
  before the freeze date stay changeable and deletable, only dates are
  frozen.
- Credits after fully invoiced projections make the newest projection
  overdue again: whoever credits lowers the projections.
- Changing a project's customer changes the customer of its invoices, also
  sent ones (a warning); their documents (postal address) stay as they are.
- PDFs of cancelled invoices show their down payment deduction as sent; the
  debtors export keeps listing all cancelled invoices.
- The expense report PDF has totals per currency (foreign expenses may be
  reimbursed in that currency) and is in the PDF language.
- The debtors export's archive date may lie before the freeze date (the
  freeze stays at the latest date) and archives sent, unpaid invoices too,
  which the freeze date freezes anyway. ZKB exports have no thousands
  separators, rows with malformed amounts are skipped.
- QR bills use structured debtor addresses (SIX, since November 2025).
- ZKB collective credits stay one entry (none in the data so far, the
  details have no reference); bookkeeping marks the invoices paid by hand.
- The reminders overview stays available without `CONTROLLING` (only
  overdue invoices are marked as reminded); credit entries and the invoice
  autocomplete require it. The offer autocomplete stays open without
  `CONTROLLING`: linking offers to deals needs it (the project page shows
  offer codes and titles to everyone anyway).
- Web requests are atomic (`ATOMIC_REQUESTS`); mails sent before a later
  error aren't taken back. "Create invoices" of recurring invoices runs
  outside the request transaction, each period committed before its mail.
- Recurring invoices aren't deals: without `create_project` they never
  count in the accepted deals report (mostly hosting with little margin;
  exceptional cases create maintenance projects, which count).
- Cancelling a paid invoice keeps the payment date as `closed_on` (the key
  data API would count the cancellation in the payment month): it never
  happened on production (checked 2026-12-02, audit log and payments), left
  alone.
- Invoices in preparation may have a negative total (work in progress,
  e.g. lines below the down payments), they can't be sent (credits
  excepted).
- Invoice lines have no negative hours, rates or costs (web and API);
  there are none in the data, discounts cover reductions.
- Sent invoices can't become negative either (e.g. applying down
  payments), credits excepted.
- Final invoices deduct down payments excl. tax, also those invoiced at
  another tax rate (around a rate change): it has never come up, VAT is
  handled by the trustees.
- The recurring invoice warning about invoices for "later periods" also
  names the invoice of the current period when ending it: fine as it is.
- Credits are rare, so their risks (e.g. using up projected invoices or
  budgets) aren't handled beyond their sign: the API takes positive
  amounts like the web form, lines only exist on services invoices,
  invoices without project can't have discounts above their subtotal.
- Creating an invoice warns, also in the API and `wb`, about another
  invoice in preparation (`already-one-in-preparation`), switching between
  fixed amount and services invoices (`type-change`) and hours logged on
  services without rate which are invoiced as logged
  (`hours-without-rate`, they're written off).
- Sent invoices always have a due date (`Invoice.clean()`); the open items
  chart doesn't guard against a missing one and there's no constraint: a
  crash reports such data (decided 2026-12-07).
- Sent and paid final invoices keep deducting the same down payments
  (form and API); they change only when the invoice is back in
  preparation, like the down payment's side (decided 2026-12-08).
- Invoices set back into preparation without date (possible until their
  date is frozen, by ignoring four warnings) keep their payment; the
  debtors export lists the payment without the invoice's PDF.
- QR bill debtor addresses: post office boxes stay whole in the street
  field, the lines after the town are remarks also when the payer fills
  in the debtor (decided 2026-12-08).

- PostFinance statements can't be uploaded anymore (the last import was
  in January 2022, the parser was removed 2026-12-08); the parser choice
  stays for the existing ledger and its entries.

- Fixed amount and services invoices warn (`down-payments-not-applied`)
  when the project's invoiced down payments stay unapplied: when created,
  when the ticked down payments change and when sent, not on every edit
  of a draft (a partial invoice may leave them for the final one).
  Invoices with nothing due ask for no payment (decided 2026-12-08).
- Final invoices whose down payments cover everything stay sent: their
  owner marks them paid or doesn't create them, nothing reminds of them
  (decided 2026-12-09).
- Correcting a payment's value date moves the paid date of its invoice
  also when the invoice is frozen: freezing is about invoiced amounts
  (decided 2026-12-09).
- Switching `create_project` on for a running recurring invoice doesn't
  warn, although later periods then become down payments on a new
  project each (decided 2026-12-09).

### Offers, deals, projects and services

- Sent offers may become service groups (in the offer form, not the
  status dialog), with a warning; closed ones with the warning about
  their closing date (decided 2026-12-11). Accepting or declining more
  than three months ahead warns, like deals.
- Sent offers with "work completed" stay out of the clean-up and keep
  their project off "ready to close"; closing old projects declines them
  (decided 2026-12-11, completed work hides offers on purpose).
- "Offered" in the status dialog pre-fills the offer's earlier dates when
  re-sending a revised offer, they're changed by hand (decided
  2026-12-11).
- Open deals whose decision is long overdue are listed in the clean-up
  whatever their probability, they count in the funnel until closed
  (decided 2026-12-11; the clean-up's overdue projections count invoices
  up to the end of the month, like the key data).
- Pinning and sorting read the `csrftoken` cookie: they're only on the
  project page, which sets it (2026-12-11). New places need a page with a
  form or `{% csrf_token %}`.
- The start page lists open deals only once their decision is expected
  within four weeks, whatever their probability (decided 2026-12-10);
  deals without expected decision stay listed.
- Deals belong to one project (`specs/deals-projects.md`): accepted
  offers count beyond the project's accepted deals, open deals make them
  wait.
- Closing a project by hand warns about projected invoices not invoiced
  yet (`projected-invoices`).

- Deleting offers stays as it is: invoiced services lose their offer
  (`SET_NULL`), the services of a deleted declined offer become budgeted,
  and all planned work of the offer is deleted, past weeks too.
- Creating an invoice doesn't close the project (it did with "This is the
  final invoice, close the project": the project's figures disappeared
  until the invoice was sent). Revisit with a task closing old projects.
- Reopening a project doesn't restore its discarded offers. Closing a
  project restores accepted offers which were put back into preparation
  instead of declining them.
- Accepting offers of closed projects (through deals or the offer form) is
  fine. Offers switched between declined and accepted keep their closing
  date.
- Closing a deal only preselects offers in preparation or offered; settled
  offers (also of reopened deals) only when selected. Changing an accepted
  deal's closing preselects offers put back into preparation (the form
  notes it). Re-accepting a reopened deal shows its last closing date as a
  hint; `Deal.last_closed()` / `Offer.last_closed()` lose it after audit
  pruning (3/5 years), negligible.
- Copied offers allow logging and stay budget retainers; copies in the same
  project take over the original's open deal links.
- Changing a deal's owner adds the new one to the contributions;
  `POST /api/deals/` adds only the owner as contributor.
- Invoiced services may move between the offers of their project (moving
  their logbook entries already moved the work). Services with logged work
  don't move out of closed projects, empty ones do.
- Bulk moves (reassigning the logbook, merging services) stay possible for
  clean ups, with warnings (`logbook-locked`, `different-rate`).
- Projects may join campaigns of other customers (a warning).
- The creation date of projects doesn't matter for cutoff dates
  (`Project.objects.open(on=)`): invoices and logbook entries may be dated
  before their project was created.
- A deferred unique constraint can make two offers created at the same time
  on one project fail at commit (500) instead of sharing a code. Codes from
  before Workbench which were duplicates got letters (2008-0001a, -b).
- Service groups stay in the project offers PDFs.
- Services can be created on closed projects, logging stays possible for 14
  days after closing (known gap, see `AGENTS.md`).
- Web forms of projects, offers (with their services and headings),
  invoices, deals, people, organizations, sites and servers (round 50)
  warn once when their object changed since they were
  opened (`changed-since-loaded`); saving again goes through. API PATCHes
  only change the fields they're given and don't warn. Recurring invoices
  and the invoice services form aren't covered.
- Copies in the same project take over the original's open deal links;
  closing a deal warns when offers with the same title in one project are
  accepted together (`offer-and-copy`): copies aren't marked otherwise.
- Closing a project restores an offer which was accepted, revised, sent
  again and put back into preparation with its old acceptance date (before
  its new `offered_on`): not a problem.
- Assigning services to offers needs CONTROLLING everywhere (dragging, the
  service form, the API), like offers.
- Services with logged hours or costs can't be moved into budget retainers
  (dragging, the service form, the offer form, the API), logging on them
  would stop. Retainers in preparation already don't count anywhere.
- Declining a deal warns about accepted offers staying accepted
  (`accepted-offers-stay`). Copies into another customer's project without
  address choices get no postal address (not another customer's); settling
  them with a deal names the field.
- Non-URL external references from before the validator: none in the data
  (checked 2026-12-02).
- Closing old projects: reopening isn't activity, people log some work
  (also 0.1h) to keep a project open; there's no "keep open". Budget
  transfers stay out of "accepted offers not invoiced" (an accepted offer
  is an accepted offer), they only change the delta of logged and
  invoiced (work not invoiced). Only invoiced budget can be
  transferred away, transfers aren't chained (none in the data);
  cancelling, crediting or lowering invoices is refused while their budget
  is transferred away (lower or delete the transfer first). Unapplied down
  payments don't keep projects open (paid in advance). Deals declined by the task need
  another closing type when their closing is changed.
- Closing old projects: open deals with their decision ahead keep projects
  open, also through service groups; projects with sent offers of the same
  open deal whose decision is past keep each other stale until the deal
  is closed (the deal decides, the owners' weekly mail names it); budget transferred in isn't activity. Services have no negative
  hours (the one in the data is a typo from 2019). Flat rates (copying
  offers, setting a project's) can't make discounts larger than
  subtotals.
- Closing projects (by hand or the task) declines open deals whose offers
  aren't pursued anymore, unless the deal links another open project
  directly; by hand with a warning (`deals-declined`) first. Not invoiced
  work on closed projects is reported to productivity: be careful while
  closing, not fearful.
- Closing projects (by hand or the task) also declines open deals linking
  the project directly without offers, unless they link another open
  project (2026-12-07).
- Budget transfers never count against accepted offers, also not for the
  closing task's "accepted offers haven't been invoiced" blocker: a
  project whose offer was paid by budget transferred in is closed by hand.
  Neither does "work completed" settle an offer invoiced below its total
  (cost ceilings) for the blocker (decided 2026-12-07).
- Invoices of an offer take its VAT setting; other invoices start liable
  to VAT (decided 2026-12-07).
- Reserved transfers (no target yet) of projects which are closed stay as
  they are: naming the target after closing is fine, also though the
  reserved budget isn't an accrual of the closed source (decided
  2026-12-10).
- The transfer cap is invoiced revenue; moving more gross margin than a
  project earned (third party costs) is a warning, which is good enough
  (`budget-transfer-too-large`, decided 2026-12-10).
- Budget transfers to internal projects (also maintenance) are intended
  and the typical case: their work counts in squeeze (decided at the start,
  confirmed 2026-12-10).
- Merging services into one which doesn't allow logging warns
  (`logging-not-allowed`), reassigning only offers services allowing
  logging; merging is a clean-up tool, e.g. services of a completed offer.
- Reopening an accepted deal warns (`deal-accepted`) like deleting it:
  past months of the accepted deals report change. So does changing the
  values, contributions or owner of an accepted deal (2026-12-07).
- Closing projects (by hand or the task) declines all offered offers,
  deals don't keep them. Accepted offers set back to
  "offered" (resent) are declined by the task after 120 days like other
  sent offers: invoices count, the accepted offers total in hindsight
  doesn't matter much (decided 2026-12-07).

- Changing the effort rate of a service with logged hours not invoiced yet
  changes their value without a warning: before invoicing the rate
  defines the value, only invoiced services keep theirs (decided
  2026-12-05).
- Dragging services refuses offers whose work is completed (no drop
  target), the service form and the API only warn (`work-completed`):
  dragging can't confirm warnings.
- Closing old projects: cancelled invoices aren't activity (one dated in
  the future kept a project open, 2026-12-07).
- Unlinking a project from an accepted deal warns (`deal-accepted`), the
  web interface asks in a modal (decided 2026-12-08).
- Offered offers linked to an accepted deal stay in "Needs action" until
  they're settled, although key data counts them as won (decided
  2026-12-08). Projects stay stale for an accepted offer put back into
  preparation also when it belongs to an accepted deal: it's being
  revised. Changing an accepted deal's closing date moves it between
  months without warning, that's what the dialog is for.
- Open deals whose projects are all closed aren't settled automatically
  (an accepted offer keeps them pursued): they're listed on their own in
  "Needs action" and in `/api/me/overview/` (decided 2026-12-08).

- Changing a deal directly between accepted and declined dates the new
  status today; declining an accepted deal warns (`deal-accepted`),
  accepting a declined one doesn't (it counts in the current month).
  Linking an offer counting on its own to an accepted deal warns
  (`counted-on-own`), like linking a project (decided 2026-12-08).
- The projected invoices warnings count budget transferred in as covering
  work: without budgeted services the net transfers, with budgeted
  services only transfers in (also for `exceeds_service_cost`, which
  catches projections on top of a transfer); `exceeds_accepted_offer`
  ignores transfers (decided 2026-12-08).

- Sent offers still valid keep projects from being closed automatically
  (decided 2026-12-09).
- Offer codes with a letter from before Workbench (2008-0001a) can't be
  looked up by code in the deals API, only by ID: negligible (2026-12-09).

### Reports and key figures

- Invoiced third party costs are the larger of the down payments' and the
  other invoices' (final invoices repeat the down payments' costs). A
  fixed amount final invoice holding only its own costs would deduct too
  little; it doesn't occur (final invoices with down payment costs are
  services invoices), and where the final invoice carries less the rule
  underestimates.

- The invoiced gross margin is never negative, also when third party costs
  were paid before invoicing. Credits don't carry the third party costs of
  the credited invoice: key data keeps deducting them, which underestimates
  (squeeze floors at 0).
- Accepted deals' maintenance without deal uses the invoiced gross margin of
  `gross_margin_components()`; a month can be negative when logged costs
  grow without an invoice. Maintenance and accepted offers are only kept out
  of "without deal" by open or accepted deals (offers whose deals are all
  declined count as without deal). Recurring invoices with `create_project`:
  the project a deal links counts with the deal, the projects of later
  periods as maintenance without deal.
- The key data API's `accepted_deals` lists deals only, the report also
  counts offers and maintenance without deal (documented). The key data API
  leaves out deals and squeeze without their features.
- Last month's key data are final after the fairy tasks have run in the new
  month. Key data and cash data differ for last month's open invoices
  during the first days of the next month (left alone). Invoices dated later
  in the month in progress count in its gross margin (documented).
- Hochrechnung: only what is dated up to today is extrapolated. "Planned"
  is the gross margin so far plus the projections not invoiced yet, net of
  today's accruals: pessimistic on purpose (documented).
- Budget statistics: the cleanup filters don't combine with the closed
  projects or other cutoff dates; "No invoices" finds projects to invoice
  now (other cutoff dates are rejected, closed projects stay possible).
  Budget transfers count in the delta as invoiced on the target project,
  only those with a target, from the day they were created; squeeze and
  "Invoiced" stay as they are. The XLSX's "contact person" is
  `Project.owned_by`'s label.
- Budget retainers: what's sold counts, releasing the retainer is internal.
  Third party costs of services releasing a retainer stay out of the
  offered gross margin until they're logged. Services releasing a retainer
  default to the logbook.
- Green hours: projects whose budgeted services add up to 0h count all
  hours as overdrawn (taking invoiced hours into account would rebuild
  squeeze); projects with only declined offers are left alone.
- Squeeze deducts absence days as full days from the employment's working
  days, spread over their weekdays like planning (the annual working
  time's months still split by calendar days, documented). Its outreach section shows deal values without `DEALS` (small
  audience, documented).
- Team filters use the current membership, also for past periods.
- Archived value types with a weekly target count in the targets
  (documented: remove the target when archiving).
- Projected invoices aren't frozen: also those dated on or before the
  freeze date can be moved to later dates (changing the frozen months'
  "Projected" column); they try to be as accurate as possible for
  forecasting.
- Capacity and planning distribute absences over their weeks by working
  days (Monday to Friday), not evenly by days.
- Projected invoices are about the invoices of their own project: budget
  transfers and invoices of other projects don't use them up.
- Freezing doesn't freeze the accruals: the nightly task recomputes the
  month ends the key data shows, also frozen ones (cancellations and late
  changes have to show).
- The key data's "invoices due today or earlier" nets sent credits and
  zero or negative final invoices (the net amount due), unlike the cash
  data's overdue figure and the open items chart (decided 2026-12-05).
- Logged costs may be dated in frozen months (only the past-year warning),
  changing that month's third party costs and gross margin.

- Changing a project's type has no warning, although past accruals
  (frozen months too), cash data, accepted deals and maintenance without
  deal follow it: snapshots use current project types (decided
  2026-12-05). The key data's accruals are recomputed for the months it
  shows (this year and the three before); older changes land before them.
- Key data leaves out third party costs logged on internal projects
  (overhead), like accruals and the cash data; invoices of internal
  projects count in the gross profit and with their third party costs
  (2026-12-07).
- The key data's monthly projected gross margin matches projections with
  invoices up to the end of the current month (invoices dated later this
  month are in its gross margin already); the forecast and the projected
  gross margin report match up to today (2026-12-07). The key data API's
  months before the key data window use the accruals as stored
  (documented).
- `GET /api/projects/stats/`: `hours.logged` (up to today) and the
  `logged_hours` list (all dates) differ by hours logged ahead, at most a
  week (decided 2026-12-07).
- Internal projects without internal type would count in the total of
  hours per type and squeeze but in no type column; the form requires a
  type with `INTERNAL_TYPES` and workbench-fhag has none (checked
  2026-12-07, old data was converted to an internal type).
- The key data's open offers total leaves out the offers of projects with
  an open or accepted deal: they're in the funnel with their deal (since
  deals belong to one project, December 2026).
- Left as they are (decided 2026-12-09): the funnel
  counts open deals of closed projects; deals whose decision date is long
  past stay in "next 4 weeks".

### Time: logbook, timer, absences, working time

- Workbench Wrapped reads all of the year's entries of the company per
  view, uncached: fine for December and January (decided 2026-12-11;
  extracting the words with SQL would be the way to make it faster).
- Workbench Wrapped's logging habits take `created_at`: entries created
  in batches (API, `wb`, agents) skew them, fine for a card shown a few
  weeks a year (decided 2026-12-11).
- The balance chart labels weeks with their ISO number, the first week of
  2027 is "KW53" of 2026 (2026-12-11).
- Paid leave changed by the absent person (dates, days, reason) needs a
  confirmation again, like changes by anybody without personnel
  administration (decided 2026-12-11, the help said "by others").
- Hours rendered on another day are listed at the end of the timer's
  timeline, also when their timestamp is from this day, e.g. logged after
  midnight for the evening before (decided 2026-12-10). A bare STOP after
  midnight still starts the next one.
- The timer drops breaks ending in the minute they started instead of
  saving them (decided 2026-12-09): breaks are saved in minutes.
- Moves within a week across the end of a year (31.12. to 2.1.) are in the
  weekly mail to personnel administration, unlike across the end of a
  month: with `LATE_LOGGING` they change a completed year (2026-12-23).

- The monthly annual working time warning to everyone with
  `AWT_WARNING_ALL` stays one mail in the default language (decided
  2026-12-05).
- Employments, planning and the logbook are kept separate (decided
  2026-12-07): logging hours outside employments doesn't warn. (Ending an
  employment warns about planned work after it since 2026-12-09, see
  Users.)
- The vacation planning check's "two weeks in one piece" joins adjacent
  absences and weekends, not public holidays: enter one absence across
  them (decided 2026-12-07).

- `LATE_LOGGING` applies to the hours of the person who has it
  (`rendered_by`): logging them in past weeks and changing or deleting them
  there. It only skips the logbook lock, not the checks against future
  dates. Logged costs have no week lock (until archived or invoiced, or 14
  days after the project was closed).
- Once a project's logbook is locked (closed > 14 days), entries can't be
  changed or deleted and `hours_for_invoicing` isn't editable, regardless of
  `LATE_LOGGING`. Old breaks can't be changed or deleted.
- Breaks are visible to everyone, also their history.
- Timestamps in the future stay possible (`wb timestamps stop +15`). The
  hours prefill is a helper: working through midnight is allowed in
  exceptional cases, the 12 hours maximum handles the standard case. The
  timer refuses breaks across midnight.
- Hours logged on another day than they were rendered on are listed at the
  end of the day, outside the timeline; a timestamp linked to hours moved
  to another day shows on both days.
- Overlapping absences aren't detected: a vacation day on a sickness day
  uses up the vacation day and counts the sickness, which evens out;
  duplicate sickness entries don't, and that week's planning capacity is
  too low.
- Moving the end of an absence spanning a month end within the next
  month isn't reported to personnel administration (monthly sums aren't
  exact anyway).
- Absences can't span the year end (vacations across it are two absences),
  may have up to 999.99 days, and count in their week also on a weekend.
- Past years' absences are locked by the absent person's `LATE_LOGGING`
  (someone else is responsible); personnel administration doesn't matter.
- "School attendance of apprentices" counts as working time without
  confirmation; HR's own paid leave is confirmed automatically; paid leave
  descriptions are public.
- Sickness: the history is only visible with `PERSONNEL_ADMINISTRATION` and
  pruned after three years. Changing the reason while keeping the
  description is an error linking to a new absence without it, which
  replaces the old one.
- A negative override of the vacation balance is taken by the first
  vacation as a correction and has no effect without vacation (overrides
  are only used to add vacation).
- The vacation warning's two consecutive weeks also count adjacent absences
  and weekends within the year.
- The annual working time uses the user's current working time model for
  past years (changing it rewrites them; moving models to the employments
  waits for a real case) and keeps scaling partial months by calendar days
  (short partial months with holidays can have a negative target).
- Working time corrections are only visible to the person and
  `PERSONNEL_ADMINISTRATION`, but the overview includes them in everyone's
  balances (totals only). The history shows others' employments and
  vacation day overrides only with `PERSONNEL_ADMINISTRATION`;
  `/awt/suggested-days/` shows employment percentages to everyone (needed
  to enter absences for others).
- Employments: saving cuts the previous one off, the edited one stays as it
  is; overlapping a later one is a validation error. Deleting one which
  cut the previous one off only warns, the previous one isn't extended.
- Only the owner and `BOOKKEEPING` change or close expense reports.
- More than 20 hours on a day warn (`many-hours`, e.g. 75 instead of 7.5);
  forgotten hours logged at once may add up to a lot, logging them late is
  their problem.
- Absences keep the days entered; saving holidays or employments (admin)
  warns about overlapping absences the target counts differently now
  (sickness doesn't count as a holiday). Costs in past years warn
  (`past-years-costs`, probably an editing error).
- Insufficient breaks in the logging statistics only for users with
  `BREAKS_NAG`.
- Costs of the previous year only warn from February on (December
  receipts).
- Hours and absences of past years warn when what counts for the working
  time changes before or after (date, person, hours or days, reason),
  also moving them out of a past year; descriptions alone don't.
- Timestamps are kept for a year, also where late logging goes back
  further (the day view then has no timeline).
- Holidays created by `create_holidays` (years ahead) or
  `import_holidays` don't warn about absences, the admin does.
- Deleting someone else's hours or absence warns in the API too
  (`hours-of-others`, `absence-of-others`), like entering them (2026-12-07).
- Expense reports and their history are visible to everyone: `EXPENSES` is
  an installation-wide feature and expenses aren't sensitive (decided
  2026-12-07).
- Invoiced logged costs can still be marked as expenses and join an
  expense report: expenses paid out of pocket are passed on to customers,
  ticking it later is a correction. Moving a single entry needs no
  `different-rate` or `logbook-locked` warning: invoiced and archived
  entries and closed projects are refused.
- The hours since the latest entry (hours prefill) count breaks and
  timestamps up to the end of today, not those of later days; a stop set a
  few minutes ahead still counts (decided 2026-12-08).

- Working time corrections aren't in the absence calendar, also not for
  the person and personnel administration (decided 2026-12-09). The
  calendar may end an absence ending on the Sunday the clocks go back a
  column early, and the balance chart draws the week spanning the month
  end as complete: cosmetic, left alone (2026-12-09).
- Knabenschiessen is the Monday after the second Sunday of September;
  the holidays stored in years starting on a Sunday (2024) keep the date
  a week late, the past isn't corrected (decided 2026-12-09). Holidays on
  the same date keep one name (a dict by date); confirming an absence
  which isn't paid leave sets `confirmed_at` without effect: harmless,
  left alone.

### Planning

- Planned work in the current week doesn't keep a project off "ready to
  close": closing keeps it (2026-12-11).
- The Gantt chart for customers leaves out the hours, the people (also
  providers of external work), the statuses (also the project's), the
  capacity, work outside of milestones, provisional work and work of
  offers not accepted; without milestones there's nothing to export
  (decided 2026-12-11, it replaced the external planning views). Its week
  columns still span all planned work of the project (left alone).
- "Planned hours per week" of the project planning includes the absences
  of the people, also those planned on other projects: absences are
  important (decided 2026-12-10).

- Planned work of closed projects can still be changed (not extended
  into new future weeks): people reserve a lot of time in advance, and
  reopening the project to adjust it makes no sense.
- Planned and external work have weeks at most two years ahead
  (`WEEKS_AHEAD`), checked for the forms, batch moves, the API and the
  import; weeks stored further ahead already (from before the limit) stay
  saveable, only added ones are refused. Weeks in the past are caught by
  the employment warning. The import refuses changing and deleting the
  same item and listing it twice.
- Copying planned work (`?copy=`) from another project drops its offer and
  milestone, they belong to the other project.
- `GET /api/projects/stats/` doesn't check `PLANNING`: the feature is per
  installation, without it there's no planned work.
- Declining offers and closing projects delete only the planned work
  after the current week (full-year reservations may have to be redone);
  deals don't change the planning.
- Planning capacity outside an employment is minus the planned work; the
  warning (`weeks-outside-employment`) is only for people who have
  employments.
- Moving milestones earlier through the planning import only warns about
  the work in the import; the `workbench-planning` skill checks the rest.
- The planning API warns about declined offers only when setting them, so
  re-imports aren't blocked; null service types stay fine for legacy work.
- Provisional work of declined offers stays in "needs action" until it's
  gone after the week (some work may still happen), marked with the
  offer's status; closed projects' work drops out at once.
- Changing the milestone of planned work keeps the old milestone, also
  when it's empty: a milestone with a date stands on its own, only
  deleting work and batch moves to other projects clean up (decided
  2026-12-07).
- The planning import's `dry_run` skips the saves instead of rolling them
  back: planned work and milestones have no database constraints and no
  validation while saving, nothing would show.

- Changes of only the notes or the service type of planned work aren't
  mailed (decided 2026-12-09).

### Contacts and hosting

- Stored positions of contact details may have gaps (merging, deleting),
  the API numbers them 1, 2, 3, ... in their order (2026-12-11).
- External work on open projects keeps its provider from being archived;
  the nightly archiving of unused contacts still only looks at when it was
  created (five years).

- Archiving a site with running recurring invoices, changing its customer
  and archiving a server with active sites warn; recurring invoices whose
  site moved to another organization stay editable. Ending recurring
  invoices or changing their amounts warns about invoices of later periods
  created already (the invoice in preparation can be edited by hand).

- Changing a person's organization carries the groups of organizations
  shown in the form over to the new one (web and API); merging people
  doesn't carry over the groups of the duplicate's organization.
- Turning `applies_to_organizations` on also moves the memberships of
  archived people to their organizations.
- Reassigning primary contacts to active users and open invoices (sent, not
  paid) count as use (they keep contacts from being archived). People's
  primary contacts may still be users who left.
- Using an archived organization or person (customer, contact, site
  contact, provider of external work) unarchives it, so do reopening
  projects and deals, reactivating sites and running recurring invoices
  again, and merging an organization in use into an archived one.
- Merging away or moving the last active person of an organization
  archives it, unless it's in use (open projects or deals, active sites,
  running recurring invoices).
- Group memberships aren't audited.
- The people vCard export has no limit.
- Search: archived organizations and people are found by the global search
  (after active ones) and the list filters (`include_archived`), forms
  assigning contacts propose active ones only. Umlauts are stored
  unaccented and transliterated: "Mueller" finds Müller, "Müller" doesn't
  find someone written "Mueller". Words with punctuation inside match as a
  sequence ("info@example"). Letters of other scripts need a UTF-8
  database locale.
- A person has each email address and phone number once, and the central
  ones of their organization can't be added to them (web and API, adding
  and changing). Addresses another person or another organization uses
  are a warning, shared addresses exist.
- Moving a person to another organization doesn't check their unchanged
  details against its central ones, the address book clean-up does.
- Merging leaves the organization's central details off its people. The
  accounts payable address doesn't count as central (since round 52):
  people don't show it, and it may be a person's only address. Merging organizations also
  drops the kept organization's central details from the people moved in
  (its own people are only checked against details taken over).
- Changing an organization through the API goes through
  `OrganizationForm`; changing a person stays hand-written
  (`person_update`): the API's operations on details (remove, retype,
  reorder by value) and groups (add, remove) don't map onto the person
  form's formsets (decided 2026-12-08).

- Archiving an organization warns about the outage contacts its people
  are the last for (`last-outage-contact`) and about its open projects,
  open deals and external work on open projects (`archive-open`, decided
  2026-12-08).

- Deleting a site with running recurring invoices warns
  (`site-has-recurring-invoices`), like archiving it. Anonymizing a user
  keeps their contacts still in use, like archiving by hand (decided
  2026-12-09).
- The history now shows `hours_for_invoicing`; migration 0024 renamed
  `invoiced_hours` without updating the audit keys, which only matters if
  0022 or 0023 ran in production without 0024 (nothing suggests it). The
  project history links projected invoices with `PROJECTED_GROSS_MARGIN`,
  their own history needs `CONTROLLING` too: a 404, cosmetic
  (2026-12-09).

### API and CLI

- `wb tokens delete` has no `--dry-run`, it wouldn't be useful (decided
  2026-12-10).

- Yes/no fields of request bodies refuse null, which isn't yes or no
  (decided 2026-12-09); unanswered questions (`delete_planned_work`) may
  be null. Other fields: null empties fields which can be null (dates,
  numbers, related objects) and is refused for text, which `""` empties
  (decided 2026-12-11: the contacts routes ignored it silently, other
  routes turned it into `""`).
- Creating timestamps (`wb timestamps start/stop`) has no `dry_run`
  (decided 2026-12-09): there's nothing to validate, deleting and undoing
  have one.
- Warnings are reported all at once, also those the API checks itself
  (person updates, decided 2026-12-09).
- Skills tell agents to ignore `counted-on-own` when linking what the
  user confirmed, and to say which months change (decided 2026-12-09).
- `dry_run` only rolls back the database; the rule for side effects while
  saving is in `AGENTS.md`, fixed when a form needs it.
  `allow_delete()` refusing without a message is a `RuntimeError` in the
  API (`check_allow_delete()`).
- Changes accept the unchanged values of fields which can't be changed
  (disabled, left out by the form, logbook entries which can't be changed
  anymore); other values are errors, also for services of projects with a
  flat rate.
- CLI versions are plain numbers (`0.29.0`), no pre-releases.
- The timer token endpoints stay, the controller uses them.
- The notes API's object filters are combined with OR (documented): a note
  is on one object.
- The groups form has no warnings, so its API skips nothing; API routes
  without `ignore_warnings` use forms without warnings.
- `wb people create` reports archived people with the same name and
  organization (or both without).
- Retried requests with an `Idempotency-Key` (sent by `wb`, which retries
  by itself) are done once for 24 hours; a new `wb` command gets a new key,
  so skills check what was saved before running a failed change again.
  Keys belong to the user, not the token.
- Reports with filter forms (`filter_form()`) redirect invalid filters to
  `.`; none of them opens in a dialog, so they don't need `refused()`
  (checked 2026-12-10).
- The planning import stays strict: only milestones and planned work (and
  the IDs to delete), the skill says so.
- Creating services invoices overrides lines like the web form (`lines`
  by service ID, `wb invoices create --lines FILE`); hours and costs left
  out come from the source. Closing projects through invoice creation
  isn't needed (the checkbox is gone).
- Repeating `DELETE /api/tokens/current/` with the same idempotency key
  answers 401 (the token is gone, the middleware can't identify the
  user). Harmless: `wb logout` sends no key, doesn't retry and counts 401
  as revoked.

### Nightly tasks and mails

- Clean-up "Ready to close" (decided 2026-12-11): accepted offers not
  invoiced and invoiced down payments not applied and not worked off
  keep orders off the list (also before any hours); offers invoiced below
  their amount stay off until they're old projects. Internal projects
  come after six weeks without hours (they're old projects after 60 days).
  The same project may appear in several sections (down payment missing,
  orders without budget, old projects). Only accepted offers are compared
  with invoiced: budget transferred in counts as invoiced in the delta
  (decided 2026-12-11).
- A failing clean-up mail doesn't stop the others; the task fails
  afterwards, like the budget alerts (decided 2026-12-11).

- The mail announcing old projects says until when projects paid in
  advance were paid instead of 120 days without activity (decided
  2026-12-10). `_blockers()` computes projected invoices with the real
  date, not the `today` passed in: invoices after `today` are activity,
  so the project isn't old anyway.
- Mails about things of owners who left go to the active project owner,
  else to the people with `BOOKKEEPING`, else to the admins (with a note
  why). Invoices in preparation of people who left go there too when
  nobody active takes care of their project (decided 2026-12-20).
- The notes digest only covers yesterday and leaves out notes on objects of
  owners who left (needs action covers those).
- Brevo only receives new people and email addresses; the upload window
  stays. To-dos Basecamp refused are retried for a week (2026-12-23).
- Work anniversaries are announced once, in the mail two to three months
  ahead (decided 2026-12-08).
- The work anniversaries mail goes to personnel administration, in the
  PDF language; without anyone with `PERSONNEL_ADMINISTRATION` it isn't
  sent. Teams and servers named only with digits can't be looked up by
  name (IDs win), unlike groups.
- Mails to colleagues are in their language (except the recurring
  invoices mail, the coffee invitation and the autodunning mail, one mail
  to several people in the PDF language, decided 2026-12-09); mails and
  documents to customers in the PDF language.
- Closing old projects keeps sent offers being revised (in preparation
  with `offered_on`) open while they're valid, like sent ones (decided
  2026-12-09).
- Closing old projects: when the owners' mail fails after closing, the
  projects stay closed and announced; productivity hears about closed
  projects with work not invoiced, careful but not fearful. Credited
  down payments' service periods still keep projects open (credits are
  rare). The API and `wb` show the stored `close_announced_on`.
- Closing old projects: deleting or moving logged hours and moving
  services don't clear the cached old projects (logging all the time
  would); the project page and the filter catch up within the hour, the
  Monday task always computes fresh.
- Fairy tasks don't overlap (advisory lock); a second run exits without
  doing anything (exit code 0). Internal mails of a task run twice on
  different days aren't prevented (no record of runs).
