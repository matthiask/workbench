"""Sending invoices to customers by mail, from the invoice (SendInvoiceForm)
or automatically from recurring invoices"""

import io

from authlib.email import render_to_mail
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.utils.translation import gettext as _, override

from workbench.invoices.models import Invoice
from workbench.tools.formats import currency, local_date_format
from workbench.tools.pdf import PDFDocument, invoice_filename


def contact_emails(invoice):
    return (
        list(invoice.contact.emailaddresses.values_list("email", flat=True))
        if invoice.contact
        else []
    )


def suggested_emails(invoice):
    """The accounts payable address of the customer, the contact's addresses
    and the central address of the customer, like the payment reminders
    (the contact may have moved to another organization since)"""
    organization = invoice.customer
    return list(
        dict.fromkeys(
            filter(
                None,
                [
                    organization.accounts_payable_email,
                    *contact_emails(invoice),
                    organization.email,
                ],
            )
        )
    )


def address(invoice, email):
    """The contact's salutation and Du or Sie only for their own addresses"""
    contact = invoice.contact
    personal = bool(contact and email in contact_emails(invoice))
    first_name_terms = personal and contact.address_on_first_name_terms
    return {
        # Old contacts may lack a salutation
        "salutation": (personal and contact.salutation)
        or (
            f"Hallo {contact.given_name}"
            if first_name_terms
            else "Sehr geehrte Damen und Herren"
        ),
        "first_name_terms": first_name_terms,
    }


def fill(text, invoice, *, keep=()):
    """Replaces the placeholders with the values of the invoice; the total of
    credits is the amount credited, like in the proposal. ``keep`` lists
    placeholders to leave in the text"""
    is_credit = invoice.type == Invoice.CREDIT
    for placeholder, value in [
        ("{code}", invoice.code),
        ("{total}", currency(-invoice.total if is_credit else invoice.total)),
        ("{due_on}", local_date_format(invoice.due_on)),
        ("{service_period}", invoice.service_period or ""),
    ]:
        if placeholder not in keep:
            text = text.replace(placeholder, value)
    return text


def proposal(obj, email, *, code=None, total=None):
    """The proposed subject and text of the mail to ``email`` for an invoice
    or a recurring invoice (with placeholders for the values of each
    invoice); the text contains the placeholder {due_on} if something is due
    (not for credits)"""
    is_credit = getattr(obj, "type", None) == Invoice.CREDIT
    mail = render_to_mail(
        "invoices/invoice_mail",
        {
            "code": code or obj.code,
            "title": obj.title,
            "total": total or currency(-obj.total if is_credit else obj.total),
            "is_credit": is_credit,
            "is_due": total is not None or (not is_credit and obj.total > 0),
            "owner": obj.owned_by,
            **address(obj, email),
            "WORKBENCH": settings.WORKBENCH,
        },
    )
    return mail.subject, mail.body


def recurring_proposal(recurring_invoice, email):
    return proposal(recurring_invoice, email, code="{code}", total="{total}")


def invoice_mail(invoice, *, to, subject, body, cc=()):
    """The mail with the PDF to ``to``, ``cc`` and the owner in Cc (unless in
    To), the owner and the sender in Reply-To; the sender in Bcc unless in Cc
    already
    (addresses are compared regardless of their case)"""
    owner = [invoice.owned_by.email] if invoice.owned_by.is_active else []
    sender = [
        email
        for email in [settings.WORKBENCH.BOOKKEEPING_EMAIL]
        if email and email.lower() not in {address.lower() for address in owner}
    ]
    known = {to.lower()} | {email.lower() for email in owner}
    cc = [email for email in cc if email.lower() not in known] + [
        email for email in owner if email.lower() != to.lower()
    ]
    mail = EmailMultiAlternatives(
        fill(subject, invoice),
        fill("\n".join(body.splitlines()), invoice),
        from_email=settings.WORKBENCH.BOOKKEEPING_EMAIL,
        to=[to],
        cc=cc,
        reply_to=owner + sender,
        bcc=[email for email in sender if email.lower() not in {c.lower() for c in cc}],
    )
    with io.BytesIO() as buf, override(settings.WORKBENCH.PDF_LANGUAGE):
        pdf = PDFDocument(buf)
        pdf.init_invoice_letter()
        pdf.process_invoice(invoice)
        pdf.generate()
        mail.attach(
            f"{invoice_filename(invoice)}.pdf", buf.getvalue(), "application/pdf"
        )
    return mail


def send(invoice, *, to, subject, body, cc=(), save=None):
    """Marks the invoice as sent and mails it; it stays in preparation if the
    mail can't be sent (exceptions are raised)"""
    invoice.status = Invoice.SENT
    try:
        with transaction.atomic():
            (save or invoice.save)()
            invoice_mail(invoice, to=to, cc=cc, subject=subject, body=body).send()
    except Exception:
        invoice.status = Invoice.IN_PREPARATION
        raise


def automatic_mail(recurring_invoice, invoice=None):
    """The recipient, subject and text of the mail for a new invoice of a
    recurring invoice: those configured or the proposal, with placeholders
    without ``invoice``; ``None`` without an email address"""
    obj = invoice or recurring_invoice
    emails = suggested_emails(obj)
    if not (to := recurring_invoice.send_to or (emails[0] if emails else "")):
        return None
    subject, body = proposal(invoice, to) if invoice else recurring_proposal(obj, to)
    return {
        "to": to,
        "subject": recurring_invoice.mail_subject or subject,
        "body": recurring_invoice.mail_body or body,
    }


def send_automatically(invoice, recurring_invoice):
    """Sends a new invoice of a recurring invoice with its recipient, subject
    and text (or the proposal), see RecurringInvoice.create_single_invoice()
    for the invoice date; ``invoice.sending`` says what happened"""
    if not (mail := automatic_mail(recurring_invoice, invoice)):
        invoice.sending = _("Not sent: %s") % _("No email address.")
        return
    to = mail["to"]
    try:
        send(invoice, **mail)
    except Exception as exc:  # noqa: BLE001
        invoice.sending = _("Not sent: %s") % exc
    else:
        invoice.sending = _("Sent to %s") % to
