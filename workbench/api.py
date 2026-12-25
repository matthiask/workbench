import logging
from functools import wraps
from itertools import islice

from django.contrib.auth.decorators import login_required
from django.db import DataError, connection, transaction
from django.db.models import ProtectedError
from django.http import Http404
from django.utils.translation import gettext
from ninja import NinjaAPI
from ninja.errors import HttpError, ValidationError

from workbench.accounts.api import router as accounts_router
from workbench.accounts.api_auth import user_auth
from workbench.api_keys import router as choices_router
from workbench.awt.api import router as awt_router
from workbench.contacts.api import router as contacts_router
from workbench.deals.api import router as deals_router
from workbench.hosting.api import router as hosting_router
from workbench.invoices.api import router as invoices_router
from workbench.logbook.api import router as logbook_router
from workbench.notes.api import router as notes_router
from workbench.offers.api import router as offers_router
from workbench.planning.api import router as planning_router
from workbench.projects.api import router as projects_router
from workbench.reporting.api import router as reporting_router
from workbench.search import router as search_router
from workbench.timer.api import router as timer_router


ERROR_SCHEMA = {
    "type": "object",
    "properties": {
        "detail": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "loc": {
                        "type": "array",
                        "items": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                        "description": "Where the error is, e.g. body, data, title;"
                        " empty for errors of the whole request.",
                    },
                    "msg": {"type": "string"},
                    "code": {
                        "type": "string",
                        "description": "The code of warnings of the web"
                        " interface, which ignore_warnings takes; or of"
                        " errors of the Idempotency-Key header.",
                    },
                },
                "required": ["loc", "msg"],
            },
        }
    },
    "required": ["detail"],
}


IDEMPOTENCY_KEY = {
    "name": "Idempotency-Key",
    "in": "header",
    "required": False,
    "schema": {"type": "string", "maxLength": 255},
    "description": "A fresh unique value (e.g. a UUID) per request, the same"
    " value when sending the request again (e.g. after a timeout): the"
    " request is done once, repetitions within 24 hours get its response"
    " (with the header Idempotent-Replayed: true). The same value for"
    " another request is an error (422, code idempotency-key-reused), a"
    " repetition while the request is still in progress too (409, code"
    " idempotency-key-in-progress, send it again later). Only successful"
    " responses are stored, dry runs aren't.",
}

DESCRIPTION = """Workbench's API, used by the command line interface `wb`.

Requests changing data accept an `Idempotency-Key` header: send a fresh
unique value (e.g. a UUID) with each request and the same value when
sending it again, e.g. after a timeout. The request is then done only
once, repetitions within 24 hours get the stored response.

Changes leave out the fields which aren't given. `""` empties text, null
empties only fields which can be null (dates, numbers, related objects);
null for text and yes/no fields is an error with the code `null`.

Unknown fields in bodies and unknown query parameters are errors (the
latter with the code `unknown_parameter`), data under a wrong key isn't
lost silently and a misspelled `dry_run` doesn't save."""


class WorkbenchAPI(NinjaAPI):
    def get_openapi_schema(self, **kwargs):
        """All errors share the shape of validation errors"""
        schema = super().get_openapi_schema(**kwargs)
        schema.setdefault("components", {}).setdefault("schemas", {})["Error"] = (
            ERROR_SCHEMA
        )
        for operations in schema["paths"].values():
            for method, operation in operations.items():
                if method not in {"get", "head", "options"}:
                    operation.setdefault("parameters", []).append(IDEMPOTENCY_KEY)
                operation.setdefault("responses", {})["4XX"] = {
                    "description": "Not authenticated (401), not allowed (403),"
                    " not found (404), in progress already (409, see"
                    " Idempotency-Key), or invalid (422, warnings carry their"
                    " code)",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/Error"}
                        }
                    },
                }
        return schema


logger = logging.getLogger(__name__)

api = WorkbenchAPI(
    title="Workbench",
    description=DESCRIPTION,
    auth=user_auth(),
    docs_decorator=login_required,
    urls_namespace="api",
)


def _error(request, message, status):
    return api.create_response(
        request, {"detail": [{"loc": [], "msg": message}]}, status=status
    )


def reject_unknown_query_parameters(view_func):
    """Unknown query parameters are refused like unknown fields in bodies
    (``InputSchema``): a misspelled ``dry_run`` would save, a misspelled
    filter return everything"""
    operation = view_func._ninja_operation
    known = {
        name
        for model in operation.models
        if model.__ninja_param_source__ == "query"
        for name in model.__ninja_flatten_map__
    }

    @wraps(view_func)
    def view(request, *args, **kwargs):
        if unknown := sorted(set(request.GET) - known):
            raise ValidationError([
                {
                    "loc": ["query", name],
                    "msg": gettext("Unknown query parameter."),
                    "code": "unknown_parameter",
                }
                for name in unknown
            ])
        return view_func(request, *args, **kwargs)

    return view


api.add_decorator(reject_unknown_query_parameters)


@api.exception_handler(HttpError)
def http_error(request, exc):
    return _error(request, str(exc), exc.status_code)


@api.exception_handler(ValidationError)
def validation_error(request, exc):
    """Null refused by ``InputSchema`` carries the code null, like null
    refused when changing (``null_errors()``)"""
    return api.create_response(
        request,
        {
            "detail": [
                error | {"code": "null"} if error.get("type") == "null" else error
                for error in exc.errors
            ]
        },
        status=422,
    )


@api.exception_handler(ValueError)
def too_many_digits(request, exc):
    """Python refuses to convert very long numbers (e.g. IDs)"""
    if "integer string conversion" not in str(exc):
        raise exc
    return invalid_value(request, exc)


@api.exception_handler(DataError)
@api.exception_handler(OverflowError)
@api.exception_handler(UnicodeEncodeError)
def invalid_value(request, exc):
    """Values the database can't store or compare: NUL characters, lone
    surrogates, numbers out of range; everything else is an error of ours
    (e.g. a division by zero)"""
    if isinstance(exc, DataError) and getattr(exc.__cause__, "sqlstate", None) not in {
        None,  # NUL characters are refused before they're sent
        "22003",  # Numeric value out of range
        "22021",  # Character not in repertoire
        "22P05",  # Untranslatable character
    }:
        raise exc
    logger.warning("Invalid value in %s", request.path, exc_info=exc)
    if connection.in_atomic_block:
        transaction.set_rollback(True)
    return _error(request, gettext("Invalid characters or numbers."), 422)


@api.exception_handler(Http404)
def not_found(request, exc):
    return _error(request, gettext("Not found."), 404)


@api.exception_handler(ProtectedError)
def protected(request, exc):
    """Related objects added after the checks (e.g. hours logged on a
    service while it's being deleted) refuse like the checks, not with a
    server error; routes which expect it raise a more specific error"""
    if connection.in_atomic_block:
        transaction.set_rollback(True)
    return _error(
        request,
        gettext("Cannot delete because of related objects (%s).")
        % ", ".join(str(o) for o in islice(exc.protected_objects, 10)),
        422,
    )


api.add_router("/", accounts_router)
api.add_router("/", awt_router)
api.add_router("/", choices_router)
api.add_router("/", contacts_router)
api.add_router("/", deals_router)
api.add_router("/", hosting_router)
api.add_router("/", invoices_router)
api.add_router("/", logbook_router)
api.add_router("/", notes_router)
api.add_router("/", offers_router)
api.add_router("/", planning_router)
api.add_router("/", projects_router)
api.add_router("/", reporting_router)
api.add_router("/", search_router)
api.add_router("/", timer_router)
