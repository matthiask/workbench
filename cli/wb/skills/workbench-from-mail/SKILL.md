---
name: workbench-from-mail
description: File a mail (pasted, forwarded or an .eml file) as a note on a Workbench deal, project or invoice with the `wb` CLI, e.g. a sales conversation, a customer's decision or a payment promise, or start a deal from a mail with a lead. Use when the user wants to put, file, forward, log or keep a mail in Workbench, add a mail to a deal, or record what a customer wrote.
---

# A mail as a note in Workbench

The `wb` CLI talks to Workbench (see `wb --help`). If `wb` isn't installed
or configured, tell the user to run
`uv tool install "git+https://github.com/matthiask/workbench#subdirectory=cli"`
and `wb login URL --write`. If `wb` answers that the token only allows
reading, ask the user to log in with `--write` instead of working around it.

The skill proposes, the user decides: nothing is created before the user
agreed to the proposal. It never sends mail. A note reaches the owner of
its deal, project or invoice in the daily notes digest, nobody else is
told.

If a `wb` command which changes something fails (timeout, connection
error, server error), check with `wb notes search` whether it was saved
before running it again: `wb` has retried it already, a new command could
do it twice.

## 1. Read the mail

From the pasted text, or from an `.eml` file: the sender, the date, the
subject and the text. Leave out quoted earlier mails and signatures unless
they matter, e.g. when the thread explains the decision. To read an `.eml`
file:

```sh
python3 - <mail.eml> <<'EOF'
import email, email.policy, pathlib, sys
message = email.message_from_bytes(pathlib.Path(sys.argv[1]).read_bytes(), policy=email.policy.default)
print("From:", message["from"], "\nDate:", message["date"], "\nSubject:", message["subject"])
body = message.get_body(preferencelist=("plain", "html"))
print(body.get_content() if body else "")
print("Attachments:", [part.get_filename() for part in message.iter_attachments()])
EOF
```

Notes hold text only: attachments can't be attached. Name them in the
note and tell the user to keep them where the project's files are.

## 2. Find where it goes

By the sender, their organization and the subject's words:

    wb contacts search <name or domain>
    wb deals search <words>
    wb deals search --customer <organization_id>
    wb projects search <words>
    wb invoices search <words>
    wb notes search --deal <deal_id>          # What happened so far

- **A deal** for the sales conversation: inquiries, negotiations, a
  customer's decision about an offer.
- **A project** for the work: changes of scope, decisions, agreements
  about budget or dates.
- **An invoice** for what the customer writes about it: payment promises,
  disputes, a changed address for the invoice.

When several fit or none does, ask; don't guess. A lead without deal yet
can become a new deal: propose it (title, customer, contact, owner,
probability) and create it with `wb deals create` as the `workbench-deals`
skill describes, only after the user agreed. An unknown sender is added
with the `workbench-contact` skill first, after asking.

## 3. Propose

Show the user the object (with its title and owner, who will read the note
in the digest), the title (short, what happened: "Customer accepts the
offer", "Payment promised for end of March") and the description:

- who wrote when ("Hans Muster, Beispiel AG, 3.3.2027:"),
- what matters for the deal, project or invoice, summarized; quote where
  the wording matters (prices, dates, commitments, a decision),
- the attachments' names, if any.

The description is Markdown. Write in the user's language (the one they
speak with you); quotes from the mail stay as they are. Leave out what
doesn't belong in Workbench: signatures, phone numbers, people in copy who
don't matter, health or other personal matters, unless the user wants it.

Point out what the mail means beyond the note, but don't change it without
being told: a deal's probability, decision date or outcome (the
`workbench-deals` skill), an offer the customer accepted, a payment date.

## 4. Create, after the user agreed

    wb notes create --deal <deal_id> --title "<title>" --description - --dry-run < <scratchpad>/note.md
    wb notes create --deal <deal_id> --title "<title>" --description - --json < <scratchpad>/note.md

`--project`, `--invoice` or `--recurring-invoice` instead of `--deal`;
exactly one of them. Write the description to a file in the scratchpad and
pass it on standard input (`-`), the shell doesn't mangle it that way.

Show the result with the link of its deal, project or invoice
(`object.url`; the note is shown there) and say that the owner finds it in
tomorrow's notes digest.
