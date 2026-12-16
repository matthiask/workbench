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
- The Basecamp webhook for completed to-dos posts to
  `/contacts/newsletter-outreach/basecamp/?secret=…`
  (`NEWSLETTER_OUTREACH_WEBHOOK_SECRET`). The view is exempt from login
  and CSRF: without a secret configured it refuses everything.

## Flow

1. The assignee writes the greeting as the first comment of the to-do and
   completes it. The webhook stores the greeting and approves sending.
2. `send_newsletter_outreaches` (also a fairy task) creates or updates the
   Brevo contact, skips people already on the newsletter list and sends
   the transactional template. The primary contact's `portrait_url` is
   required before sending.
3. Open rows of the Make Zwischenstation (not sent yet) can be imported
   with `import_make_newsletter_outreach`.

## Decided

- One outreach per person and address, also once it has been sent (only
  one mail is sent); merging people drops the duplicate's outreaches for
  addresses the person kept has one for.
- Nothing is created or sent in the name of a primary contact who left
  (`primary_contact_left`), nor sent to people archived since
  (`person_archived`) or to addresses removed since (`email_removed`).
- Anonymizing a user empties the copies of their name, email and portrait
  on outreaches.
