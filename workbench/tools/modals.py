"""Requests from dialogs and their answers

Dialogs (and the timer) send ``HX-Modal: true``; the answers are 200 with
htmx's ``HX-Refresh`` or ``HX-Redirect``."""

from django.http import HttpResponse
from django.urls import reverse


def is_modal(request):
    return request.headers.get("HX-Modal") == "true"


def modal_saved(content="", **kwargs):
    """The answer to a saved form: the page reloads"""
    response = HttpResponse(content, **kwargs)
    response["HX-Refresh"] = "true"
    return response


def modal_redirect(url):
    """The answer to a form which sends the user elsewhere"""
    response = HttpResponse()
    response["HX-Redirect"] = url
    return response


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
