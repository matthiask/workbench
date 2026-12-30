# Contacts

"Contacts" holds people, organizations and groups. Customers are always
organizations; for a private person create an organization and tick
"is private person", which leaves its name out of addresses.
<kbd>Ctrl-Shift-C</kbd> jumps to a person.

## Organizations and people

- An organization's **central email address** (e.g. info@) and **phone
  number** (the reception) belong to the organization; its people show
  them too, they can't be added to the people. Setting them on the
  organization removes the people's copies (the API and `wb` list
  them). The accounts payable address isn't shown on the people, it may
  also be the address of one of them. People without email
  address or phone number of their own are reached through the central
  ones: the contacts of sites and servers, the vCard and the XLSX export
  use them, and such people aren't missing an email address.
- A person's phone numbers, email addresses and postal addresses can be
  added once the person has been saved. "Copy from colleague" takes over
  a colleague's address. Addresses of a type like "Home", "Privat" or
  "Zuhause" are private (marked on the person's page): they leave out
  the organization and aren't the organization's addresses (copying,
  changing an address for its people).
  An email address which another person or another organization (as its
  central or accounts payable address) uses already is a warning; a person has each email
  address and phone number only once.
- The **first** phone number, email address and postal address is the
  primary one: it's used for mailings and integrations. Drag the details
  into the order you want (or move them with the arrow keys on the
  handle); new ones go at the end.
- The search finds people by their organization, job title and details
  too, organizations by their central phone number and email addresses
  (also the "accounts payable email address") and their notes. Phone numbers are found
  however they're written (+41 79 555 12 34, 079 555 12 34) and by their
  first digits. Umlauts can also be typed as ae, oe and ue (Mueller
  finds Müller), ß as ss. Short words like "Die" or "An" (of Andreas)
  and names in other scripts (e.g. Cyrillic) are found too.
- The **job title** (e.g. Head of Communications) belongs to the person,
  not into the address: addresses print without it.
- Addresses print in the order of Swiss Post: the **address suffix**
  (c/o, a department, a building) above the street, the **post office
  box** below it. Street and post office box are optional,
  some small organizations only have a postal code and a city. The override replaces the whole address, organization and name
  included; only use it when the fields can't express the address.
- When an organization moves, "Change" on one of its addresses changes
  it for the selected people at once.
- When someone changes jobs and has projects, deals or invoices, archive
  the person and create a new one at the new organization rather than
  changing the organization.

## Groups

Groups collect contacts, e.g. for mailings. Groups which **apply to
organizations** (e.g. industries) belong to the organization: ticking
such a group on a person adds the whole organization. Pinned groups are
listed first. "Missing or incomplete postal address" finds the people
who can't get a letter yet, also those whose address doesn't print well
(line breaks in fields, placeholders like "-" instead of a street, a
whole address in the organization's name, an address suffix repeating
the organization); check the group before a mailing. The people list
filtered by a group exports the people as
XLSX or vCards. The XLSX has the complete postal address in one cell,
as printed on invoices, ready for letters and labels; the address
fields follow for sorting and filtering.

## Duplicates, archiving, deleting

- **Merge** duplicates instead of deleting them: "Merge into another
  person" (or organization) moves projects, deals, invoices, contact
  details and groups to the contact kept. The details of the person kept
  stay first, the moved ones follow; the organization's central details
  aren't moved to its people. Notes are combined, central details of the
  duplicate which differ from those kept (email addresses, phone number,
  billing address) go into the notes. A person kept without organization
  gets the duplicate's. Merging someone of another
  organization warns about their work addresses, which would become
  addresses of the organization kept. Merging an organization warns about
  running recurring invoices with its name in their postal address: they
  keep it. "Possible duplicates" on the
  lists and on people finds candidates.
- **Archive** contacts which aren't needed anymore: they stay with their
  history but aren't offered for new projects, deals and invoices. The
  search (marked as archived, after the active ones) and the filters of
  lists (e.g. the customer of projects) still find them. Using
  them again as customer or contact, site contact or provider of external
  work (also through the API) unarchives them. Reopening a project or
  deal, unarchiving a site or letting a recurring invoice run again
  unarchives its customer and contact too (a site's contacts for
  outages).
  Archiving an organization archives its people too (it warns) and warns about
  its open projects, deals and invoices, its external work on open
  projects, its active sites and running recurring invoices, and about its
  people who are the contact of other customers' open projects, deals and
  invoices or running recurring invoices; archiving its
  last person (or moving it to another organization, merging it into a
  person of another organization or deleting it) archives the organization too, unless it has open projects
  or deals, external work on open projects, active sites, running
  recurring invoices or open invoices (in preparation or sent). Merging an
  organization with any of those or with active people into an archived one
  unarchives it, likewise people who are the contact of open projects,
  deals or invoices or of running recurring invoices. Archiving the last
  contact for outages of an active site warns, also when archiving its
  organization archives it, and so does archiving the contact of open
  projects, deals or invoices or of running recurring invoices.
- Contacts unused for five years are archived automatically, except for
  people in active groups (open
  invoices and those in preparation keep them however old they are;
  changes count when people made them, not those of updates of Workbench
  or of its nightly tasks). So are those whose primary
  contact left ten years ago and is anonymized, except contacts still in
  use like when archiving by hand (open projects, deals or invoices, running
  recurring invoices, active sites, the last contacts for outages of
  active sites, people of active users) and organizations with active
  people of others.
- Organizations with related records (people, projects, invoices and
  so on) can't be deleted: merge or archive them.

## Sites

Installations which host websites list them under "Sites" (only if the
hosting feature is enabled). A site is one website on one server, with
its customer, further domains, the person at our end who knows it best
and a link to its credentials in the password manager (never the
credentials themselves). The search finds sites by their domains, notes,
customer and server, archived ones marked as such after the active
ones.

- **Contacts** of a site: whom to inform about **outages and
  maintenance**, and whom to ask about **IT** matters like DNS records,
  e.g. at the customer's IT provider. Merging people moves their site
  contacts; deleting a person who is a site contact is a warning. Moving
  a site to another customer warns about contacts working at the old
  one.
- **Recurring invoices** name their site; a site may have several (e.g.
  another periodicity). "Recurring invoice" on the site creates one for
  it.
- Active sites without a running recurring invoice (and without a reason
  why there's none, e.g. a maintenance contract), without a contact for
  outages or whose owner has left are listed under "With problems".
- A daily mail (if the installation sends it) tells whether all host names
  of the active sites respond and how long their certificates are valid.
  It lists host names without answer, those whose server says that the site
  doesn't respond (502, 503 or 504) and certificates which are invalid or
  expire in less than two weeks. Other errors of a site count as an
  answer. A certificate covering several host names can only be renewed if
  all of them have a DNS entry: the mail warns when one is missing (also
  for a name which is only in the certificate, not in Workbench), long before
  the certificate expires. **Check now** on the page of a site repeats the
  check for this site only, e.g. after fixing a problem.
- A **server** lists the outage contacts of all its active sites with
  their email addresses, to copy them for a mail about a maintenance
  window. Moving a site to another server only changes its server. Its
  notes say how to list the sites running on it (command, where to run
  it), never credentials.
- Archive sites which don't run anymore instead of deleting them, and end
  their recurring invoices: archiving or deleting a site with running
  recurring invoices warns, so does moving it to another customer (the invoices
  keep billing the old one), archiving a server with active sites,
  unarchiving a site on an archived server and removing the last contact
  for outages of an active site or changing its role.
  A title which another site has already is a
  warning: unarchive the site instead if it runs again.

## Newsletter outreach (optional)

Where your installation has enabled it, new people with an email address
get a Basecamp to-do for their primary contact, also addresses added to,
corrected on or merged into existing people: the to-do says why and lists
the mails the person got before. Write the greeting as the
first comment and complete the to-do: Workbench then sends them one
welcome mail in your name, with your portrait, inviting them to the
newsletter. Complete the to-do without a comment or delete it if nothing
should be sent. Each address gets it once, also when several people share
it; nothing is sent in the name of someone who left, the person's current
primary contact sends it instead. People created with a primary contact who
left get no to-do (the API warns, `primary-contact-left`).
