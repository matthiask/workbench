# HTML mails

Mails to the people using Workbench have an HTML version next to the
plain text one, like Governance and Biwak: inline styles, a small base
template and partials. The plain text stays (clients without HTML,
quoting, tests, spam scoring of HTML-only mails).

Mails to customers stay plain text (decided 2026-12-02): invoices,
reminders (dunning letters) and the automatic mails of recurring invoices
are written by people in a form and read like a personal mail; the PDF
carries the layout and the branding. An HTML version would make them look
like notifications, and a logo alone reads like a newsletter footer.

## Mails

To people using Workbench (fairy tasks and commands), all with HTML:

- budget alerts (`projects/budget_alert_mail`),
- unsent projected invoices (`invoices/unsent_projected_invoices_mail`),
- planning changes (`planning/changes_mail`),
- the notes digest (`notes/notes_digest`),
- annual working time warnings (`awt/awt_warning_mail`,
  `awt/individual_awt_warning_mail`),
- changes by others (`awt/changes_by_others_mail`),
- coffee invites, work anniversaries (`accounts/…`),
- the recurring invoices notice and autodunning
  (`invoices/recurring_invoices_mail`, `invoices/autodunning_mail`),
- the report commands' spreadsheets and the vCard mail
  (`mails/attachment`, `xlsx_mail()`, `attachment_mail()`),
- closing old projects (`projects/old_projects_mail`,
  `projects/closed_projects_digest`, `specs/close-old-projects.md`).

## Layout

- `mails/base.html`: the installation's name, a white card with the
  subject as heading, the greeting as in the plain text ("Hello {{ user
  }}", unchanged: mails don't only go to the team), the note for mails
  sent instead of someone else (owners who left), the content, and a
  muted footer linking to Workbench. No "why you get this mail": mails
  aren't configurable, and people know why Workbench mails them. Max
  width 600px, system font stack, colors from `main.scss`, light only.
- Partials and tags (`mails/`, `{% load mails %}`):
  - `_title.html`: a linked heading with a muted line (e.g. a project and
    its customer),
  - `{% mail_amounts label value … %}` (`_amounts.html`): label/value rows,
    values right-aligned with tabular figures,
  - `_button.html`: one primary link per mail at most,
  - `_note.html`: a highlighted note (e.g. "CHF 2,164 not invoiced"),
  - `_change.html`: a changed object of the planning changes,
  - `plain_list`: objects as plain text separated by commas (offers have
    an HTML representation).
- Tables only where rows need aligned values; no images, no web fonts, no
  CSS classes (inlined styles only).

## Mechanics

- `render_mail()` (`workbench/tools/mails.py`): `<name>.txt` gives the
  subject (first line) and the plain text, `<name>.html` extends
  `mails/base.html` and gets the subject. Callers render in the
  recipient's language (`override()`) and pass `to`, `cc`, `reply_to`.
- Mails formerly built in Python are templates now.
- Typed text in internal mails (notes) is escaped, line breaks kept.

## Tests

`html_mail(message)` (`workbench/tools/testing.py`) returns the HTML
version and fails on template leftovers and CSS classes; each mail's
tests use it.
