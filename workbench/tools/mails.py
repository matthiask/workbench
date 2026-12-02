from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string


def render_mail(template, context, **kwargs):
    """The mail ``<template>.txt`` (the first non-empty line is the subject,
    the rest the plain text) with ``<template>.html`` as its HTML version,
    which extends ``mails/base.html`` and gets the subject too

    Keyword arguments go to ``EmailMultiAlternatives`` (``to``, ``cc``,
    ``reply_to``). Render in the recipient's language (``override()``)."""
    context = {"WORKBENCH": settings.WORKBENCH} | context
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
