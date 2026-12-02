# HTML mails

Workbench only sends plain text mails. Every mail gets an HTML version
next to the plain text one, like Governance and Biwak do: inline styles,
a small base template and partials. The plain text stays (clients without
HTML, quoting, tests, spam scoring of HTML-only mails).

`render_to_mail()` (authlib) already attaches `<name>.html` when it exists
next to `<name>.txt`, so most of the work is templates.

## Mails

Internal (to people using Workbench, from the fairy tasks and commands):

- budget alerts (`projects/budget_alert_mail`),
- unsent projected invoices (`invoices/unsent_projected_invoices_mail`),
- planning changes (`planning/changes_mail`),
- the notes digest,
- annual working time warnings (`awt/awt_warning_mail`,
  `awt/individual_awt_warning_mail`),
- changes by others (`awt/changes_by_others_mail`),
- coffee invites, work anniversaries,
- the recurring invoices notice and autodunning (`invoices/tasks.py`,
  built in Python: move into templates first),
- the management commands' report mails (deals, workload, squeeze,
  employment percentages, internal types; mostly attachments with a short
  text),
- the closing old projects mails (`specs/close-old-projects.md`), HTML from
  the start.

To customers (sent by people, the text typed or edited in a form):

- invoices with their PDF, reminders (dunning letters), the automatic
  mails of recurring invoices (`invoices/sending.py`, `invoices/forms.py`).

## Layout

- `mails/base.html` for internal mails: the subject as heading, the
  greeting ("Hello Hans,"), the content, a footer naming why the recipient
  gets the mail (e.g. "You get this mail as the owner of these projects.")
  and a link to Workbench. Max width 600px, system font stack, colors from
  `main.scss` (links, the muted grey, `.wb-series-*` for good/bad amounts),
  light only (dark mode clients invert it themselves).
- `mails/customer.html` for mails to customers: the typed text and
  nothing added but the installation's logo (`PDF_LOGO_SETTINGS`, as an
  inline image attachment) or its name. No greeting and no footer of
  Workbench's: the person sending writes them.
- Partials:
  - `_title.html`: a linked heading with a muted line (e.g. a project and
    its customer),
  - `_amounts.html`: label/value rows aligned like `dl.wb-fields`, amounts
    right-aligned with tabular figures,
  - `_list.html`: rows like `.wb-row` (title, meta, an amount),
  - `_button.html`: one primary link per mail at most ("Open in
    Workbench"),
  - `_note.html`: a highlighted note (e.g. "CHF 2,164 not invoiced").
- Tables for layout only where clients need them (rows with amounts);
  no images except the customer mails' logo, no web fonts, no CSS
  classes (inlined styles only).

## Text from people

Typed text (invoice mails, notes, closing notices) becomes HTML with
`linebreaks` and `urlize` after escaping; placeholders (`fill()`) are
filled before. Markdown isn't interpreted. The plain text version is the
text as typed, as today.

## Mechanics

- A helper next to `render_to_mail()` for internal mails, like
  Governance's `_send()`: the recipient's language (`override()`), the
  greeting, the context for the base template (`WORKBENCH.URL`, the
  subject), plain text and HTML from `<name>.txt` / `<name>.html`.
  Existing callers keep passing `to`, `cc`, `reply_to`.
- Mails built in Python (`EmailMultiAlternatives(...)` with a string body)
  move to templates.
- Customer mails: `invoice_mail()` attaches the HTML rendered from the
  filled body with `mails/customer.html`; the PDF attachment stays.

## Tests

- Every mail has both alternatives (a test sending each kind and checking
  `mail.alternatives`), the HTML escapes typed text, links are absolute
  (`WORKBENCH.URL`).
- The HTML contains no template syntax leftovers and no CSS classes.
- Customer mails: the typed text and the logo or name, nothing else
  added; the PDF still attached.

## Order

1. Base, partials, helper; convert one internal mail (budget alerts) as
   the reference.
2. The other internal mails, the Python-built ones moved into templates.
3. The closing old projects mails, in HTML from the start.
4. Customer mails.

## Open questions

- The internal footer's link to the help (`/help/`) needs a page about
  mails (`docs/mails.md`, `.de.md`): which mails exist and why people get
  them, like Governance's `docs/mails.md`.
