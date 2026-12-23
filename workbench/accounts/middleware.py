from django.conf import settings
from django.contrib import messages
from django.db import connections
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import activate, gettext as _

from workbench.tools.modals import is_modal
from workbench.tools.sentry import describe_request


def set_user_name(user, *, token=None):
    """The user the audit log records for changes, a user or a name

    Changes made with an API token add the token, ``audit_user_id()`` only
    reads the prefix."""
    if not isinstance(user, str):
        user = "user-%d-%s" % (user.id, user.get_short_name())
    if token:
        user = f"{user}-token-{token.id}"
    connections["default"].cursor().execute(
        "SET SESSION application_name TO %s", [user]
    )


# The JavaScript catalog has no data, and the login page loads it too
LOGIN_REQUIRED_EXEMPT = (
    *settings.LOGIN_REQUIRED_EXEMPT,
    *(f"/{code}/jsi18n/" for code, _name in settings.LANGUAGES),
)


def is_navigation(request):
    """Whether the browser shows the response as a page; signing in
    shouldn't return to scripts, fetches of a page which is open already
    (e.g. modals) or form posts"""
    return (
        request.method == "GET"
        and request.headers.get("sec-fetch-mode", "navigate") == "navigate"
        and not is_modal(request)
    )


def user_middleware(get_response):
    def middleware(request):
        describe_request(request)
        if request.user.is_authenticated:
            set_user_name(request.user)
            activate(request.user.language)
            return get_response(request)

        set_user_name("user-0-anonymous")

        if request.path.startswith(LOGIN_REQUIRED_EXEMPT):
            return get_response(request)

        url = reverse("login")
        if is_navigation(request):
            # Messages of scripts' requests would add up on the login page
            messages.info(request, _("Please authenticate."))
            if (path := request.get_full_path()) != "/":
                # In the URL, not in a cookie: each tab returns to its own page
                url += "?" + urlencode({"next": path})
        return HttpResponseRedirect(url)

    return middleware
