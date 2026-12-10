"""Requests from dialogs and their answers

Dialogs (and the timer) send ``HX-Modal: true``; the answers are 200 with
htmx's ``HX-Refresh`` or ``HX-Redirect``."""

from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse


def is_modal(request):
    return request.headers.get("HX-Modal") == "true"


def modal_saved():
    """The answer to a saved form: the page reloads"""
    response = HttpResponse()
    response["HX-Refresh"] = "true"
    return response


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
            return answer
        return response

    return middleware
