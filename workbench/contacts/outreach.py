"""Newsletter onboarding outreach: Basecamp approval + Brevo send."""

from __future__ import annotations

import datetime as dt
import logging
import re
from html import escape, unescape

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Case, When
from django.utils import timezone

from workbench.contacts import basecamp, brevo
from workbench.contacts.models import EmailAddress, NewsletterOutreach, Person


logger = logging.getLogger(__name__)

# Static example greetings (DU-form); no LLM. ss instead of ß.
EXAMPLE_GREETINGS_HTML = """\
<ul>
<li><strong>Offertenanfrage:</strong> Danke für dein Vertrauen! Bleib auf dem
Laufenden und hol dir spannende Insights in unseren Newsletter.</li>
<li><strong>Projektstart:</strong> Schön, dass wir gemeinsam loslegen! Mit
unserem Newsletter bleibst du immer einen Schritt voraus.</li>
<li><strong>Absage:</strong> Lass uns in Kontakt bleiben! Unser Newsletter
bringt dir Inspiration und aktuelle Trends direkt ins Postfach.</li>
<li><strong>Projektabschluss:</strong> Nach dem Projekt ist vor dem naechsten
Schritt! Bleib inspiriert mit wertvollen News – jetzt Newsletter abonnieren.</li>
</ul>
"""

SKIP_ALREADY_SUBSCRIBED = "already_on_newsletter_list"
SKIP_ALREADY_SENT = "address_sent_already"
SKIP_MISSING_PORTRAIT = "missing_portrait"
SKIP_MISSING_GREETING = "missing_greeting"
SKIP_MISSING_SENDER = "missing_sender_email"
SKIP_PRIMARY_CONTACT_LEFT = "primary_contact_left"
SKIP_EMAIL_REMOVED = "email_removed"
SKIP_PERSON_ARCHIVED = "person_archived"
SKIP_REJECTED = NewsletterOutreach.SKIP_REJECTED


def outreach_enabled() -> bool:
    return bool(getattr(settings, "NEWSLETTER_OUTREACH_ENABLED", False))


def preferred_email(person: Person) -> EmailAddress | None:
    return EmailAddress.objects.filter(person=person).order_by("position", "id").first()


def strip_html(value: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", value or "")
    text = re.sub(r"(?s)<br\s*/?>", "\n", text)
    text = re.sub(r"(?s)</p>", "\n", text)
    text = re.sub(r"(?s)<.*?>", " ", text)
    text = unescape(text)
    return re.sub(r"[ \t]+\n", "\n", re.sub(r"[ \t]{2,}", " ", text)).strip()


# Why an address is proposed
NEW_PERSON = "new_person"
NEW_ADDRESS = "new_address"
CORRECTED_ADDRESS = "corrected_address"
MERGED_ADDRESS = "merged_address"


def todo_content(outreach: NewsletterOutreach, reason: str = NEW_PERSON) -> str:
    pronoun = "sie" if outreach.address == "Frau" else "er"
    name = f"{outreach.given_name} {outreach.family_name}"
    why = {
        NEW_ADDRESS: f"{name} hat in Workbench eine neue E-Mail-Adresse:"
        f" {outreach.email}.",
        CORRECTED_ADDRESS: f"Die E-Mail-Adresse von {name} wurde in Workbench"
        f" korrigiert: {outreach.email}.",
        MERGED_ADDRESS: f"{name} wurde in Workbench mit einem Duplikat"
        f" zusammengeführt und hat neu die E-Mail-Adresse {outreach.email}.",
    }.get(reason, f"{name} ist neu ein Kontakt in Workbench.")
    return (
        f"{why} Wann und mit welcher Grussbotschaft soll {pronoun} auf"
        f" unseren NL aufmerksam gemacht werden?"
    )


def todo_history(outreach: NewsletterOutreach) -> str:
    """The person's other outreaches, so that the primary contact can decide
    whether to send another mail"""
    items = []
    for other in outreach.person.newsletter_outreaches.exclude(pk=outreach.pk).order_by(
        "created_at", "pk"
    ):
        if other.email_sent and other.sent_at:
            items.append(
                f"Am {timezone.localtime(other.sent_at):%d.%m.%Y} an {other.email}"
                " versendet."
            )
        elif other.email_sent:
            items.append(f"An {other.email} versendet.")
        elif other.skipped_reason == SKIP_REJECTED:
            items.append(f"Für {other.email} abgelehnt.")
        else:
            items.append(f"Für {other.email} offen.")
    if not items:
        return ""
    return (
        "Bisherige Transaktions-E-Mails:\n<ul>\n"
        + "".join(f"<li>{escape(item)}</li>\n" for item in items)
        + "</ul>\n\n"
    )


def todo_description(outreach: NewsletterOutreach) -> str:
    pronoun = "sie" if outreach.address == "Frau" else "er"
    return (
        todo_history(outreach)
        + f"""\
Via diesem To-Do kann der Zeitpunkt und die persönliche Anrede einer
Transaktions-E-Mail gesteuert werden, in der {outreach.given_name}
{outreach.family_name} von {outreach.organization_name or "—"} auf unseren
Newsletter aufmerksam gemacht wird. Bedeutet:
<ol>
<li>Schreibe im <b>ersten Kommentar</b> die persönliche Grussbotschaft, welche
am Anfang der Transaktions-E-Mail eingefügt werden soll.</li>
<li>Schliesse anschliessend das To-Do, wenn die Transaktions-E-Mail versendet
werden soll. Das Schliessen des To-Dos löst den Versand der
Transaktions-E-Mail aus.</li>
<li>Soll keine Transaktions-E-Mail versendet werden, schliesse das To-Do ohne
Kommentar oder lösche es.</li>
</ol>

Informationen zur Grussbotschaft:
<ul>
<li>Die Anrede brauchst du im Kommentar nicht zu formulieren. Folgende Anrede
wird automatisch vor deine Grussbotschaft gesetzt:
<b>Hallo {outreach.given_name} {outreach.family_name}</b></li>
<li>Auch den Gruss am Ende brauchst du nicht in den Kommentar zu schreiben.
Folgendes wird nach deiner Grussbotschaft eingefügt:
<b>Liebe Grüsse, {outreach.primary_contact_name}</b></li>
<li>Die Betreffzeile dieser E-Mail lautet wie folgt:
<b>{outreach.given_name}, eine Nachricht in eigener Sache.</b></li>
</ul>

Beispieltexte für verschiedene Kontexte:
{EXAMPLE_GREETINGS_HTML}

Hinweise:
<ul>
<li>Du kannst das Due-Date für dich neu setzen. Das ist kein Problem.</li>
<li>Das Due-Date steuert nicht den Versand. Nur das Schliessen des To-Dos kann
dies auslösen.</li>
<li>Ein erneutes Schliessen sendet keine zweite E-Mail (Workbench ist
idempotent).</li>
<li>Die Absender:in bleibt {outreach.primary_contact_name}
({outreach.primary_contact_email}).</li>
<li>Die Transaktions-E-Mail wird via Brevo versendet.</li>
<li>Es wird nur eine Transaktions-E-Mail versendet. Wenn sich
{outreach.given_name} nicht über Double-opt-In anmeldet, erhält {pronoun}
den Newsletter nicht.</li>
</ul>
"""
    )


# Prefix of the skipped reason, followed by why the address is proposed
TODO_FAILED = "basecamp_failed:"
RETRY_TODOS = dt.timedelta(days=7)


def retry_failed_todos():
    """Create the to-dos Basecamp refused in the last nights: the new people
    and addresses of a day are only looked at once"""
    for outreach in NewsletterOutreach.objects.filter(
        skipped_reason__startswith=TODO_FAILED, basecamp_todo_id=None, email_sent=False
    ).select_related("person__primary_contact"):
        person = outreach.person
        if (
            outreach.created_at < timezone.now() - RETRY_TODOS
            or not person
            or person.is_archived
            or not person.primary_contact.is_active
            or not person.emailaddresses.filter(email__iexact=outreach.email).exists()
        ):
            logger.error("Newsletter outreach %s given up", outreach.pk)
            outreach.delete()
            continue
        outreach.primary_contact = person.primary_contact
        outreach.refresh_sender_from_user()
        outreach.refresh_recipient_from_person()
        reason = outreach.skipped_reason.removeprefix(TODO_FAILED)
        try:
            _create_todo(outreach, person.primary_contact, reason=reason)
        except basecamp.BasecampError:
            logger.exception("Newsletter to-do failed again for person %s", person.pk)
            continue
        outreach.skipped_reason = ""
        outreach.save()


def create_outreach_for_person(
    person: Person,
    email_obj: EmailAddress | None = None,
    *,
    reason: str = NEW_PERSON,
) -> NewsletterOutreach | None:
    """Create outreach + Basecamp to-do for a person's address (the
    preferred one by default), the to-do says why (``reason``).

    Idempotent: skips if an outreach already exists for the address, also
    a sent or rejected one or one of another person (only one mail is sent
    per address).
    """
    if not outreach_enabled():
        return None

    email_obj = email_obj or preferred_email(person)
    if not email_obj:
        return None

    existing = (
        NewsletterOutreach.objects
        .filter(email__iexact=email_obj.email)
        .order_by(Case(When(person=person, then=0), default=1), "pk")
        .first()
    )
    if existing:
        return existing

    user = person.primary_contact
    if not user.is_active:
        # Nothing is sent in the name of a user who left
        return None
    outreach = NewsletterOutreach(
        person=person,
        email=email_obj.email,
        given_name=person.given_name,
        family_name=person.family_name,
        address=person.address,
        salutation=person.salutation,
        organization_name=person.organization.name if person.organization else "",
        primary_contact=user,
        primary_contact_name=user.get_full_name(),
        primary_contact_email=user.email,
        portrait_url=user.portrait_url or "",
        # Until the to-do exists, see retry_failed_todos()
        skipped_reason=f"{TODO_FAILED}{reason}",
    )

    try:
        with transaction.atomic():
            outreach.save()
    except IntegrityError:
        logger.exception("Newsletter outreach create failed for person %s", person.pk)
        return None
    try:
        _create_todo(outreach, user, reason=reason)
    except basecamp.BasecampError:
        logger.exception("Newsletter to-do failed for person %s", person.pk)
        return None
    outreach.skipped_reason = ""
    outreach.save(update_fields=["skipped_reason"])
    return outreach


def _create_todo(outreach, user, *, reason=NEW_PERSON):
    """The Basecamp to-do collecting the greeting, assigned to the user"""
    assignee_id = basecamp.find_person_id(
        email=user.email, full_name=user.get_full_name()
    )
    todo = basecamp.create_todo(
        content=todo_content(outreach, reason),
        description=todo_description(outreach),
        assignee_ids=[assignee_id] if assignee_id else [],
        due_on=(dt.date.today() + dt.timedelta(days=14)).isoformat(),
    )
    if not (todo_id := (todo or {}).get("id")):
        raise basecamp.BasecampError("Basecamp to-do response without id")
    outreach.basecamp_todo_id = int(todo_id)
    outreach.save(update_fields=["basecamp_todo_id"])


def reject_outreach(outreach: NewsletterOutreach) -> NewsletterOutreach:
    """Nothing is sent, the address isn't proposed again (one outreach per
    address); completing the to-do with a greeting later approves it"""
    if not outreach.email_sent:
        outreach.send_approved = False
        outreach.skipped_reason = SKIP_REJECTED
        outreach.save(update_fields=["send_approved", "skipped_reason"])
    return outreach


def reject_from_basecamp_todo(todo_id: int) -> NewsletterOutreach | None:
    """Trashing the to-do rejects the outreach"""
    outreach = NewsletterOutreach.objects.filter(basecamp_todo_id=todo_id).first()
    return reject_outreach(outreach) if outreach else None


def approve_from_basecamp_todo(todo_id: int) -> NewsletterOutreach | None:
    """Mark outreach approved using the first Basecamp comment as greeting."""
    try:
        outreach = NewsletterOutreach.objects.get(basecamp_todo_id=todo_id)
    except NewsletterOutreach.DoesNotExist:
        logger.info("No newsletter outreach for Basecamp todo %s", todo_id)
        return None

    # Without the person (deleted since) nobody is left to send to
    if outreach.email_sent or not outreach.person:
        return outreach

    if outreach.send_approved and outreach.greeting_message:
        return outreach

    # BasecampError: the webhook answers with an error, Basecamp delivers
    # again
    comments = basecamp.list_todo_comments(todo_id)
    greeting = ""
    for comment in comments:
        greeting = strip_html(comment.get("content") or "")
        if greeting:
            break

    if not greeting:
        # Completing the to-do without a greeting rejects the outreach
        return reject_outreach(outreach)

    outreach.greeting_message = greeting
    outreach.send_approved = True
    outreach.approved_at = timezone.now()
    outreach.skipped_reason = ""
    outreach.refresh_sender_from_user()
    outreach.save(
        update_fields=[
            "greeting_message",
            "send_approved",
            "approved_at",
            "skipped_reason",
            *outreach.SENDER_FIELDS,
        ]
    )
    return outreach


def _anrede_code(address: str) -> int:
    # Brevo attribute: Frau=1, Herr=2 (as in Make)
    return 2 if address == "Herr" else 1


def send_outreach(outreach: NewsletterOutreach) -> bool:
    """Send one approved outreach via Brevo. Returns True if handled (sent or skipped)."""
    if outreach.email_sent:
        return True
    if not outreach.send_approved:
        return False

    if (
        not outreach.primary_contact.is_active
        and outreach.person.primary_contact.is_active
    ):
        # Reassigned since, e.g. because the user left
        outreach.primary_contact = outreach.person.primary_contact
        outreach.save(update_fields=["primary_contact"])
    if reason := (
        SKIP_PRIMARY_CONTACT_LEFT
        if not outreach.primary_contact.is_active
        else SKIP_ALREADY_SENT
        if NewsletterOutreach.objects
        .filter(email__iexact=outreach.email, email_sent=True)
        .exclude(pk=outreach.pk)
        .exists()
        # Archived since, or the address removed (e.g. because it was wrong)
        else SKIP_PERSON_ARCHIVED
        if outreach.person.is_archived
        else SKIP_EMAIL_REMOVED
        if not outreach.person.emailaddresses.filter(
            email__iexact=outreach.email
        ).exists()
        else ""
    ):
        outreach.skipped_reason = reason
        outreach.save(update_fields=["skipped_reason"])
        return False
    outreach.refresh_sender_from_user()
    if not outreach.portrait_url:
        outreach.skipped_reason = SKIP_MISSING_PORTRAIT
        outreach.save(update_fields=[*outreach.SENDER_FIELDS, "skipped_reason"])
        return False
    if not outreach.greeting_message.strip():
        outreach.skipped_reason = SKIP_MISSING_GREETING
        outreach.save(update_fields=["skipped_reason"])
        return False
    if not outreach.primary_contact_email:
        outreach.skipped_reason = SKIP_MISSING_SENDER
        outreach.save(update_fields=["skipped_reason"])
        return False

    outreach.refresh_recipient_from_person()
    try:
        subscribed = _subscribe(outreach)
        if not subscribed:
            _send_mail(outreach)
    except brevo.BrevoError:
        logger.exception("Brevo send failed for outreach %s", outreach.pk)
        return False

    outreach.email_sent = True
    outreach.sent_at = timezone.now()
    outreach.skipped_reason = SKIP_ALREADY_SUBSCRIBED if subscribed else ""
    outreach.save(
        update_fields=[
            "email_sent",
            "sent_at",
            "skipped_reason",
            *outreach.SENDER_FIELDS,
            *outreach.RECIPIENT_FIELDS,
        ]
    )
    return True


def _subscribe(outreach):
    """Adds the address to the contacts list, whether it's on the newsletter
    list already"""
    brevo.upsert_contact(
        email=outreach.email,
        attributes={
            "FIRMA": outreach.organization_name,
            "ANREDE": _anrede_code(outreach.address),
            "OPT_IN": True,
            "VORNAME": outreach.given_name,
            "NACHNAME": outreach.family_name,
            "DOUBLE_OPT-IN": 2,
        },
        list_ids=[int(settings.BREVO_CONTACT_LIST_ID)],
    )
    contact = brevo.get_contact(outreach.email) or {}
    return int(settings.BREVO_NEWSLETTER_LIST_ID) in set(contact.get("listIds") or [])


def _send_mail(outreach):
    suffix = getattr(settings, "NEWSLETTER_OUTREACH_SENDER_SUFFIX", "") or ""
    sender_name = (
        f"{outreach.primary_contact_name} | {suffix}"
        if suffix
        else outreach.primary_contact_name
    )
    brevo.send_transactional_email(
        to_email=outreach.email,
        to_name=f"{outreach.given_name} {outreach.family_name}".strip(),
        template_id=int(settings.BREVO_TEMPLATE_ID),
        params={
            "given_name": outreach.given_name,
            "family_name": outreach.family_name,
            "greeting_message": outreach.greeting_message,
            "primary_contact": outreach.primary_contact_name,
            "profile": outreach.portrait_url,
            "email": outreach.email,
            "anrede": _anrede_code(outreach.address),
        },
        sender_name=sender_name,
        sender_email=outreach.primary_contact_email,
        subject=f"{outreach.given_name}, eine Nachricht in eigener Sache.",
        bcc_email=getattr(settings, "NEWSLETTER_OUTREACH_BCC", "") or "",
    )


def send_approved_outreaches() -> int:
    """Send all approved, unsent outreaches that are ready. Returns count handled."""
    if not outreach_enabled():
        return 0
    qs = NewsletterOutreach.objects.filter(
        send_approved=True, email_sent=False, person__isnull=False
    ).select_related("primary_contact", "person")
    handled = 0
    for outreach in qs:
        if send_outreach(outreach):
            handled += 1
    return handled


def todolist_matches_recording(parent_app_url: str) -> bool:
    """Whether a Basecamp webhook recording belongs to our todolist."""
    todolist = str(settings.BASECAMP_TODOLIST_ID)
    account = str(settings.BASECAMP_ACCOUNT_ID)
    project = str(settings.BASECAMP_PROJECT_ID)
    # https://app.basecamp.com/{account}/buckets/{project}/todolists/{todolist}
    needle = f"/{account}/buckets/{project}/todolists/{todolist}"
    return needle in (parent_app_url or "")
