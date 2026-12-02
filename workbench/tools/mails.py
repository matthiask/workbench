import io

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.translation import get_language


def render_mail(template, context, **kwargs):
    """The mail ``<template>.txt`` (the first non-empty line is the subject,
    the rest the plain text) with ``<template>.html`` as its HTML version,
    which extends ``mails/base.html`` and gets the subject too

    Keyword arguments go to ``EmailMultiAlternatives`` (``to``, ``cc``,
    ``reply_to``). Render in the recipient's language (``override()``)."""
    # Rendered without request, context processors don't run
    context = {
        "WORKBENCH": settings.WORKBENCH,
        "LANGUAGE_CODE": get_language(),
    } | context
    lines = iter(
        line.rstrip()
        for line in render_to_string(f"{template}.txt", context).splitlines()
    )
    subject = next((line for line in lines if line), "")
    message = EmailMultiAlternatives(
        subject=subject, body="\n".join(lines).strip("\n"), **kwargs
    )
    message.attach_alternative(
        render_to_string(f"{template}.html", context | {"subject": subject}),
        "text/html",
    )
    return message


def attachment_mail(subject, *, filename, content, mimetype, text="", **kwargs):
    """A mail carrying a file, e.g. the spreadsheet of a report command"""
    message = render_mail(
        "mails/attachment",
        {"title": subject, "text": text, "filename": filename},
        **kwargs,
    )
    message.attach(filename, content, mimetype)
    return message


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def xlsx_mail(subject, *, xlsx, filename, text="", to):
    """The spreadsheet of a report command to ``to`` (replies to all of
    them)"""
    with io.BytesIO() as f:
        xlsx.workbook.save(f)
        content = f.getvalue()
    return attachment_mail(
        subject,
        filename=filename,
        content=content,
        mimetype=XLSX,
        text=text,
        to=to,
        reply_to=to,
    )
