"""What error reports say about the request in addition to the settings of
sentry-sdk (``SENTRY_DSN`` in the settings), which leave out everything
submitted: who (only the ID) and which fields, with harmless values only"""

import json
import re

import sentry_sdk


# Numbers (no phone or account numbers), dates, times and checkboxes. Other
# values may be anything, also those of selects: the reason of an absence is
# personal too.
HARMLESS = re.compile(
    r"-?\d{1,8}([.,]\d{1,4})?|\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?"
    r"|\d{1,2}\.\d{1,2}\.\d{4}|\d{1,2}:\d{2}(:\d{2})?|on|true|false",
    re.IGNORECASE,
)
PRIVATE_NAMES = re.compile(
    r"password|token|secret|birth|phone|labor|iban|account", re.IGNORECASE
)
MAX_FIELDS = 300


def describe_value(name, value):
    value = "" if value is None else str(value)
    if not value:
        return value
    if PRIVATE_NAMES.search(name):
        return "[hidden]"
    if HARMLESS.fullmatch(value):
        return value
    return f"[{len(value)} characters]"


def _flatten(data, prefix=""):
    """Names and values of nested JSON, e.g. ``services.0.hours``"""
    if isinstance(data, dict | list):
        items = data.items() if isinstance(data, dict) else enumerate(data)
        for key, value in items:
            yield from _flatten(value, f"{prefix}.{key}" if prefix else str(key))
    else:
        yield prefix, data


def submitted_fields(request):
    """The submitted fields, if the request has read them already: reading
    them now could fail or wait for the client"""
    if post := getattr(request, "_post", None):
        fields = ((name, value) for name in post for value in post.getlist(name))
    elif request.content_type == "application/json" and hasattr(request, "_body"):
        try:
            fields = _flatten(json.loads(request.body))
        except ValueError, RecursionError:
            return {}
    else:
        return {}
    described = {}
    for name, value in fields:
        if name == "csrfmiddlewaretoken":
            continue
        if len(described) >= MAX_FIELDS:
            described["..."] = "more fields"
            break
        text = describe_value(name, value)
        described[name] = f"{described[name]}, {text}" if name in described else text
    return described


def _strip_referer(event):
    """The query of the previous page contains searches (names) and tokens"""
    headers = (event.get("request") or {}).get("headers") or {}
    for name, value in headers.items():
        if name.lower() == "referer" and isinstance(value, str):
            headers[name] = value.split("?")[0]


def describe_request(request):
    """Adds the description to the events reported during this request"""
    if not sentry_sdk.get_client().is_active():
        return

    def processor(event, hint):
        _strip_referer(event)
        # API tokens replace the user later on. The session's user has been
        # loaded by the middleware, this runs no query.
        if user_id := request.user.pk:
            event["user"] = {"id": str(user_id)}
        if fields := submitted_fields(request):
            event.setdefault("contexts", {})["submitted fields"] = fields
        return event

    sentry_sdk.get_isolation_scope().add_event_processor(processor)
