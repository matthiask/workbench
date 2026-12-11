import re

from django.contrib.messages.storage.base import BaseStorage
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext_lazy


FALLBACKS = None


def initialize_fallbacks():
    global FALLBACKS  # noqa: PLW0603

    if FALLBACKS:
        return

    from workbench.invoices.models import Invoice, RecurringInvoice
    from workbench.offers.models import Offer
    from workbench.projects.models import Project

    FALLBACKS = [
        (
            r"^{}(?P<id>[0-9]+)/".format(Project.urls["list"]),
            lambda kw: ("projects_project", "id", kw["id"]),
        ),
        (
            r"^{}(?P<id>[0-9]+)/".format(Offer.urls["list"]),
            lambda kw: ("offers_offer", "id", kw["id"]),
        ),
        (
            r"^{}(?P<id>[0-9]+)/".format(Invoice.urls["list"]),
            lambda kw: ("invoices_invoice", "id", kw["id"]),
        ),
        (
            r"^{}(?P<id>[0-9]+)/".format(RecurringInvoice.urls["list"]),
            lambda kw: ("invoices_recurringinvoice", "id", kw["id"]),
        ),
    ]


def history_fallback(get_response):
    initialize_fallbacks()

    def middleware(request):
        response = get_response(request)
        if response.status_code == 404:
            for r, params in FALLBACKS:
                match = re.match(r, request.path_info)
                if match:
                    return render(
                        request,
                        "open-modal.html",
                        {"url": reverse("history", args=params(match.groupdict()))},
                        status=404,
                    )

        return response

    return middleware


class DiscardedMessages(BaseStorage):
    """Messages of forms used by the JSON APIs would show up later in the web
    interface, those requests drop them"""

    def _get(self, *args, **kwargs):
        return [], True

    def _store(self, messages, response, *args, **kwargs):
        return []


def api_errors_middleware(get_response):
    """Unknown paths of the API and wrong methods are errors like all others
    (``{"detail": [{"loc", "msg"}]}``), not Django's HTML pages"""
    # Unknown paths may be endpoints of a newer Workbench than the server's
    messages = {
        404: gettext_lazy("Unknown endpoint, this Workbench may not have it yet."),
        405: gettext_lazy("Method not allowed."),
    }

    def middleware(request):
        response = get_response(request)
        if (
            request.path.startswith("/api/")
            and response.status_code in messages
            and not response.get("Content-Type", "").startswith("application/json")
        ):
            error = JsonResponse(
                {"detail": [{"loc": [], "msg": str(messages[response.status_code])}]},
                status=response.status_code,
            )
            if allow := response.get("Allow"):
                error["Allow"] = allow
            return error
        return response

    return middleware


def api_messages_middleware(get_response):
    def middleware(request):
        if request.path.startswith("/api/"):
            request._messages = DiscardedMessages(request)
        return get_response(request)

    return middleware
