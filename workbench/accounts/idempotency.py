"""Requests changing data are done once per ``Idempotency-Key`` header

Clients (above all ``wb``) send a fresh key with each request changing
data and the same key when they send the request again, e.g. after a
timeout. The first request with a key stores its response, repeating the
request returns it without doing anything again. The same key for another
request (method, path, query string or body) is an error, a repetition
while the first request is still running too (409, try again later).

Only successful responses are stored: failed requests change nothing
(``ATOMIC_REQUESTS``) and may be sent again. Dry runs aren't stored either.
Requests without the header, of unauthenticated clients or of the reporting
token behave as without this middleware."""

import datetime as dt
import hashlib

from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.translation import activate, gettext as _

from workbench.accounts.models import IDEMPOTENCY_KEY_LIFETIME, APIToken, IdempotencyKey


HEADER = "Idempotency-Key"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Requests run in a transaction: one still in progress after this long has
# been killed without committing anything, retries run it again
ABANDONED_AFTER = dt.timedelta(minutes=10)
# The values pydantic parses as true, like the API's dry_run parameter
TRUE = {"1", "on", "t", "true", "y", "yes"}


def request_hash(query_string, body):
    """What has to be the same to repeat a request, besides its method and
    path"""
    return hashlib.sha256(query_string.encode() + b"\n" + body).hexdigest()


def _user(request):
    """The user of the API token or the session, if any; doesn't extend the
    token, the API's authentication does that"""
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        token = APIToken.objects.for_secret(authorization[7:].strip(), extend=False)
        return token.user if token else None
    return request.user if request.user.is_authenticated else None


def _error(user, status, code, message):
    activate(user.language)
    return JsonResponse(
        {"detail": [{"loc": [], "msg": str(message), "code": code}]}, status=status
    )


def _reserve(request, user, key):
    """The entry of this key, created as in progress if it's new; or the
    response telling why the request cannot run"""
    method, path = request.method, request.path
    request_digest = request_hash(request.META.get("QUERY_STRING", ""), request.body)
    now = timezone.now()
    IdempotencyKey.objects.filter(user=user, key=key).filter(
        created_at__lt=now - IDEMPOTENCY_KEY_LIFETIME
    ).delete()
    IdempotencyKey.objects.filter(
        user=user, key=key, status_code=None, created_at__lt=now - ABANDONED_AFTER
    ).delete()
    try:
        with transaction.atomic():
            return IdempotencyKey.objects.create(
                user=user,
                key=key,
                method=method,
                path=path,
                request_hash=request_digest,
            ), None
    except IntegrityError:
        entry = IdempotencyKey.objects.filter(user=user, key=key).first()
    if entry and (entry.method, entry.path, entry.request_hash) != (
        method,
        path,
        request_digest,
    ):
        return None, _error(
            user,
            422,
            "idempotency-key-reused",
            _("This %(header)s has been used for another request already.")
            % {"header": HEADER},
        )
    if not entry or entry.status_code is None:
        # Gone means it failed just now, sending it again runs it again
        return None, _error(
            user,
            409,
            "idempotency-key-in-progress",
            _(
                "This request is still in progress, send it again with the"
                " same %(header)s later."
            )
            % {"header": HEADER},
        )
    return entry, None


def _replay(entry):
    response = HttpResponse(
        bytes(entry.content),
        status=entry.status_code,
        content_type=entry.content_type or None,
    )
    response["Idempotent-Replayed"] = "true"
    return response


def idempotency_middleware(get_response):
    def middleware(request):
        key = request.headers.get(HEADER)
        if (
            not key
            or request.method in SAFE_METHODS
            or not request.path.startswith("/api/")
            or request.GET.get("dry_run", "").lower() in TRUE
            or not (user := _user(request))
        ):
            return get_response(request)
        if len(key) > IdempotencyKey._meta.get_field("key").max_length:
            return _error(
                user,
                422,
                "idempotency-key-invalid",
                _("The %(header)s is too long.") % {"header": HEADER},
            )
        entry, error = _reserve(request, user, key)
        if error:
            return error
        if entry.status_code is not None:
            return _replay(entry)
        try:
            response = get_response(request)
        except BaseException:
            entry.delete()
            raise
        if 200 <= response.status_code < 300 and not response.streaming:
            entry.status_code = response.status_code
            entry.content_type = response.get("Content-Type", "")
            entry.content = response.content
            entry.save(update_fields=["status_code", "content_type", "content"])
        else:
            entry.delete()
        return response

    return middleware
