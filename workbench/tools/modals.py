"""Requests from dialogs and their answers

Dialogs (and the timer) send ``HX-Modal: true``; the answers are 200 with
htmx's ``HX-Refresh`` or ``HX-Redirect``."""

import re
from urllib.parse import urlencode, urlsplit, urlunsplit

from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.html import strip_tags
from django.utils.safestring import mark_safe


def is_modal(request):
    return request.headers.get("HX-Modal") == "true"


def modal_saved():
    """The answer to a saved form: the page reloads"""
    response = HttpResponse()
    response["HX-Refresh"] = "true"
    return response


def modal_saved_object(request, obj):
    """The answer to a saved object: the page reloads, and when the object is
    shown on the page behind the dialog (its URL has a hash) the hash points
    to it, not to what was highlighted before"""
    url = urlsplit(obj.get_absolute_url())
    current = urlsplit(request.headers.get("HX-Current-URL", ""))
    if (
        url.fragment
        and current.netloc == request.get_host()
        and current.path == url.path
    ):
        return modal_redirect(
            urlunsplit(("", "", current.path, current.query, url.fragment))
        )
    return modal_saved()


def modal_redirect(url):
    """The answer to a form which sends the user elsewhere"""
    response = HttpResponse()
    response["HX-Redirect"] = url
    return response


def modal_or_redirect(request, url):
    """Dialogs send the user elsewhere with ``HX-Redirect``, pages redirect"""
    return modal_redirect(url) if is_modal(request) else redirect(url)


def refused(request, url):
    """What's not allowed shows the messages in dialogs, pages redirect"""
    return render(request, "modal.html") if is_modal(request) else redirect(url)


def modal_login_middleware(get_response):
    """Redirects of dialogs to the login page (expired sessions) load the page
    instead of showing it in the dialog (the timer notices the header too);
    other redirects are steps within the dialog (e.g. choosing a project, then
    logging hours)."""

    def middleware(request):
        response = get_response(request)
        if (
            response.status_code in {301, 302, 303}
            and is_modal(request)
            and response["Location"].split("?")[0] == reverse("login")
        ):
            answer = HttpResponse()
            answer["HX-Redirect"] = response["Location"]
            # Back to the page behind the dialog after logging in
            current = urlsplit(request.headers.get("HX-Current-URL", ""))
            if (
                response["Location"] == reverse("login")
                and current.netloc == request.get_host()
                and current.path not in {"", "/"}
            ):
                path = urlunsplit(("", "", current.path, current.query, ""))
                answer["HX-Redirect"] += "?" + urlencode({"next": path})
            return answer
        return response

    return middleware


DIALOG = re.compile(rb'^\s*<div class="modal-dialog[ "]')
DIALOG_TITLE = re.compile(r'id="modal-title">(.*?)</h4>', re.DOTALL)


def modal_page_middleware(get_response):
    """Dialogs opened in their own tab (modifier keys, middle click, links
    from elsewhere) are shown in the page layout, and the answers meant for
    dialogs become redirects: to where they send the user, or back to the
    dialog's page when the dialog would reload the page behind it."""

    def middleware(request):
        response = get_response(request)
        if is_modal(request) or request.headers.get("HX-Request"):
            return response
        if url := response.headers.get("HX-Redirect"):
            return redirect(url)
        if response.headers.get("HX-Refresh"):
            return redirect(request.get_full_path())
        if (
            response.status_code == 200
            and not response.streaming
            and response.get("Content-Type", "").startswith("text/html")
            and DIALOG.match(response.content)
        ):
            dialog = response.content.decode()
            title = DIALOG_TITLE.search(dialog)
            return render(
                request,
                "modal_page.html",
                {
                    "dialog": mark_safe(dialog),
                    # The dialog shows them already
                    "messages": [],
                    # The first line, some headings contain navigation
                    "title": next(
                        filter(None, map(str.strip, strip_tags(title[1]).split("\n"))),
                        "",
                    )
                    if title
                    else "",
                },
            )
        return response

    return middleware
