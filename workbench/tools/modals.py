"""Requests from dialogs and their answers

Dialogs send ``HX-Modal: true`` (htmx); the JavaScript of today and the tests
still send ``X-Requested-With`` (``is_modal()`` accepts both for now)."""

from django.http import HttpResponse, JsonResponse
from django.urls import reverse


def is_modal(request):
    return (
        request.headers.get("HX-Modal") == "true"
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    )


def modal_saved(status, content="", **kwargs):
    """The answer to a saved form: the page reloads"""
    response = HttpResponse(content, status=status, **kwargs)
    response["HX-Refresh"] = "true"
    return response


def modal_redirect(url):
    """The answer to a form which sends the user elsewhere"""
    response = JsonResponse({"redirect": url}, status=299)
    response["HX-Redirect"] = url
    return response


def modal_login_middleware(get_response):
    """Redirects of dialogs to the login page (expired sessions) load the page
    instead of showing it in the dialog; other redirects are steps within the
    dialog (e.g. choosing a project, then logging hours). Only htmx knows
    HX-Redirect: requests with X-Requested-With (the timer) notice that fetch()
    followed the redirect."""

    def middleware(request):
        response = get_response(request)
        if (
            response.status_code in {301, 302, 303}
            and request.headers.get("HX-Modal") == "true"
            and response["Location"].split("?")[0] == reverse("login")
        ):
            answer = HttpResponse()
            answer["HX-Redirect"] = response["Location"]
            return answer
        return response

    return middleware
