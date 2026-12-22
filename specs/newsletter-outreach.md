# Newsletter outreach

Transactional newsletter onboarding for new people, replacing the Make
scenario ("Zwischenstation"). Optional per installation; the help
(`docs/contacts.md`) describes what users see, this the setup.

## Setup

- `NEWSLETTER_OUTREACH_ENABLED`: `contacts_to_brevo` creates a
  `NewsletterOutreach` row and a Basecamp to-do for the person's primary
  contact instead of posting to `BREVO_WEBHOOK_URL`.
- Basecamp: `BASECAMP_ACCOUNT_ID`, `BASECAMP_PROJECT_ID`,
  `BASECAMP_TODOLIST_ID`, `BASECAMP_ACCESS_TOKEN`, `BASECAMP_USER_AGENT`.
- Brevo: `BREVO_API_KEY`, `BREVO_TEMPLATE_ID`, `BREVO_CONTACT_LIST_ID`,
  `BREVO_NEWSLETTER_LIST_ID`, optionally `NEWSLETTER_OUTREACH_BCC` and
  `NEWSLETTER_OUTREACH_SENDER_SUFFIX` (appended to the sender's name).
- The Basecamp webhook for to-dos (completed and trashed) posts to
  `/contacts/newsletter-outreach/basecamp/?secret=…`
  (`NEWSLETTER_OUTREACH_WEBHOOK_SECRET`). The view is exempt from login
  and CSRF: without a secret configured it refuses everything.

## Flow

1. The assignee writes the greeting as the first comment of the to-do and
   completes it. The webhook stores the greeting and approves sending.
   Completing it without a greeting or trashing it rejects the outreach
   (`rejected`): nothing is sent, the address isn't proposed again.
2. `send_newsletter_outreaches` (also a fairy task) creates or updates the
   Brevo contact, skips people already on the newsletter list and sends
   the transactional template. The primary contact's `portrait_url` is
   required before sending.
3. Open rows of the Make Zwischenstation (not sent yet) can be imported
   with `import_make_newsletter_outreach`: one outreach per address (the
   oldest person sharing it), rows whose to-do has an outreach already are
   reported and skipped.

## Decided

- One outreach per address (case-insensitive), also once it has been
  sent and also for other people sharing the address (only one mail is
  sent); sending skips addresses sent the mail by another outreach
  (`address_sent_already`, e.g. older or imported data). Merging people
  keeps one outreach per address, the one sent if any. Deleting a person
  keeps its sent and rejected outreaches without the person, so a person
  created again with the address isn't proposed again; open ones, also
  those skipped for now (e.g. `missing_portrait`), are deleted.
- The nightly task proposes the preferred address of new people and
  addresses added to, corrected on or moved to (merging) existing people
  (`_create_outreaches()`); the to-do says why and lists the person's
  earlier outreaches. In doubt one mail too many: the primary contact
  decides and rejects what shouldn't be sent (decided 2026-12-20).
- Nothing is created or sent in the name of a primary contact who left:
  sending takes the person's current primary contact instead, if active
  (else `primary_contact_left`, retried). People created with a primary
  contact who left get no outreach, also not once reassigned (bulk
  reassignments of old contacts must not send anything): creating them in
  the API warns (`primary-contact-left`). Nothing is sent to people archived since
  (`person_archived`) or to addresses removed since (`email_removed`).
- The recipient's names, Herr/Frau, salutation and organization are
  copied as of sending (corrections made since creating the to-do are
  sent), like the sender's name, email and portrait.
- Basecamp failing while the webhook reads the greeting answers 502
  (logged), Basecamp delivers again; nothing is approved until then.
- Anonymizing a user empties the copies of their name, email and portrait
  on outreaches.
