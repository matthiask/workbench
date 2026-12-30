import copy
import datetime as dt
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, get_args, get_origin

from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import models, transaction
from django.http import Http404, QueryDict
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from ninja import P, Query, Schema
from ninja.errors import ValidationError as NinjaValidationError
from ninja.pagination import LimitOffsetPagination
from pydantic import (
    AfterValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    WrapValidator,
    field_validator,
)
from pydantic_core import PydanticCustomError

from workbench.accounts.models import Team, User
from workbench.api_codes import by_id_or_code
from workbench.api_keys import KEYS
from workbench.tools.forms import LoadedStateField, same_text
from workbench.tools.validation import DATES, monday, validate_date  # noqa: F401


# Numbers of request bodies: JSON allows Infinity and NaN, and the decimal
# fields of the database have ten digits at most
Number = Annotated[float, Field(allow_inf_nan=False, gt=-1e10, lt=1e10)]


def full_clean(instance, loc, errors, *, exclude=()):
    """Validate the model instance, add errors located at ``loc`` to
    ``errors``"""
    try:
        instance.full_clean(exclude=exclude)
    except ValidationError as exc:
        errors.extend(
            {"loc": [*loc, field], "msg": message}
            for field, messages in exc.message_dict.items()
            for message in messages
        )


def _form_loc(fields):
    fields = fields or {}

    def loc(field):
        if field == "__all__":
            return ["body", "data"]
        loc = fields.get(field, [field])
        return loc if loc[0] == "query" else ["body", "data", *loc]

    return loc


def form_errors(form, *, fields=None, ignore_warnings=()):
    """Errors of the invalid form; warnings of the web interface are errors
    too unless their code is in ``ignore_warnings``, they carry their code

    ``fields`` maps form fields to their location in the request body, or
    to query parameters (locations starting with ``"query"``, e.g. the
    questions of delete forms)."""
    loc = _form_loc(fields)
    return [
        {"loc": loc(field), "msg": message}
        for field, messages in form.errors.items()
        for message in messages
    ] + [
        {"loc": ["body", "data"], "msg": str(warning), "code": code}
        for code, warning in form.warnings.items()
        if code not in ignore_warnings
    ]


def validate_form(form, *, fields=None, ignore_warnings=()):
    """Raise the errors of the form and its warnings which haven't been
    ignored explicitly, like the web interface does; null in the form's data
    is refused where it isn't valid (``null_errors()``)"""
    loc = _form_loc(fields)
    if errors := [
        error | {"loc": loc(error["loc"][-1])}
        for error in null_errors(form, dict(_unprefixed(form)))
    ]:
        raise NinjaValidationError(errors)
    if not form.is_valid(ignore_warnings=True) or (
        set(form.warnings) - set(ignore_warnings)
    ):
        raise_form_errors(form, fields=fields, ignore_warnings=ignore_warnings)


IGNORE_WARNINGS = Query(
    [],
    description="Codes of warnings of the web interface to ignore, warnings"
    " are errors with their code otherwise.",
)


def form_data(form):
    """The data of an unbound form with the instance's current values, to
    change some of them and validate the result with the same form like the
    web interface does

    Fields with callable defaults compare with a hidden initial value like in
    the web interface, else they would always count as changed."""
    data = {}
    for name, field in form.fields.items():
        # The API changes only the fields it has been given
        if isinstance(field, LoadedStateField):
            continue
        value = "" if (value := form[name].value()) is None else value
        data[name] = value
        if field.show_hidden_initial:
            data[form[name].html_initial_name] = value
    return data


def check_allow_delete(instance, request, loc, *, update=False):
    """Raise the reasons why ``allow_delete()`` (``allow_update()`` with
    ``update``) refuses deleting the instance like in the web interface,
    where they're messages

    Returns ``True``, or ``None`` if the view's delete form decides."""
    storage = request._messages
    before = len(storage._queued_messages)
    check = instance.allow_update if update else instance.allow_delete
    allow = check(instance, request)
    if allow is False:
        if not (messages := storage._queued_messages[before:]):
            # The API couldn't say why, allow_delete() has to add a message
            raise RuntimeError(
                f"{type(instance).__name__}.{check.__name__}() refused"
                " without a message."
            )
        raise NinjaValidationError([
            {"loc": loc, "msg": str(message)} for message in messages
        ])
    del storage._queued_messages[before:]
    return allow


def check_warning(warning, code, ignore_warnings, loc):
    """Raise the warning (a web interface's confirmation page shows it)
    with its code unless it's ignored"""
    if code not in ignore_warnings:
        raise NinjaValidationError([{"loc": loc, "msg": str(warning), "code": code}])


def delete_with_form(
    instance,
    request,
    *,
    loc,
    delete_form_class=None,
    data=None,
    fields=None,
    ignore_warnings=(),
    dry_run,
):
    """Delete the instance like ``generic.DeleteView`` does: refused if
    ``allow_delete()`` refuses, through the view's delete form if it has one

    ``data`` are the values of the delete form's fields (its questions,
    e.g. whether to delete the planned work too), ``fields`` maps them to
    their location in the request like in ``form_errors()``. ``loc`` locates
    the refusals of ``allow_delete()``, e.g. ``["path", "offer_id"]``.
    Serialize the instance before, it's gone afterwards; consequences to
    check by hand are in its ``delete_warnings`` (if any) like in the web
    interface. Rolled back with ``dry_run``."""
    allow = check_allow_delete(instance, request, loc)
    assert allow or delete_form_class, (
        "delete_form_class must be set if allow_delete returns None"
    )
    with transaction.atomic():
        if delete_form_class:
            form = delete_form_class(data or {}, instance=instance, request=request)
            validate_form(form, fields=fields, ignore_warnings=ignore_warnings)
            form.delete()
        else:
            instance.delete()
        if dry_run:
            transaction.set_rollback(True)


def null_allowed(field):
    """Whether null is a valid value of the form field: of fields whose empty
    value is ``None`` (dates, numbers, related objects), not of text, choices
    or yes/no fields, which are emptied with ``""`` or answered with
    ``false``"""
    if hasattr(field, "empty_value"):
        return field.empty_value is None
    try:
        return field.to_python("") is None
    except ValidationError:
        return False


def null_error(loc):
    """Null given for text, which is emptied with ``""``"""
    return {
        "loc": loc,
        "msg": _('This field cannot be null, "" empties it.'),
        "code": "null",
    }


def _unprefixed(form):
    """The form's data by field name (without prefix)"""
    for name in form.fields:
        if (key := form.add_prefix(name)) in form.data:
            yield name, form.data[key]


def null_errors(form, values, *, names=None, loc=("body", "data")):
    """Errors for null values of optional form fields which can't be null:
    null doesn't mean empty everywhere, refuse it instead of guessing
    (required fields are refused by the form, fields which the form doesn't
    have by ``unchangeable_errors()``)

    ``values`` are the API's values by API field, ``names`` maps API fields
    to form fields (if they differ)."""
    names = names or {}
    return [
        null_error([*loc, api_field])
        for api_field, value in values.items()
        if value is None
        and api_field not in SOMETIMES_ASKED
        and (field := form.fields.get(names.get(api_field, api_field)))
        and not field.required
        and not null_allowed(field)
    ]


def _converted(patch, convert):
    """The patched values for the form, converted with
    ``convert[name](value)``; converters raise Django's ``ValidationError``
    for invalid values, null empties the field (``null_errors()`` refuses
    it where it isn't valid)"""
    values, errors = {}, []
    for name, value in patch.items():
        if value is None:
            values[name] = ""
        elif name not in convert:
            values[name] = value
        else:
            try:
                values[name] = convert[name](value)
            except ValidationError as exc:
                errors.extend(
                    {"loc": ["body", "data", name], "msg": message}
                    for message in exc.messages
                )
    return values, errors


# Questions which forms only ask sometimes (e.g. only when there's planned
# work after this week); answers to questions which aren't asked are ignored
SOMETIMES_ASKED = {"change_invoices_owner", "delete_planned_work"}


def patch_with_form(
    form_class,
    instance,
    patch,
    request,
    *,
    out,
    ignore_warnings=(),
    dry_run=False,
    field_map=None,
    form_kwargs=None,
):
    """Change the instance through the web interface's form: the patched
    fields on top of the instance's current values (``form_data()``),
    validated with ``validate_form()``, saved in a transaction; rolled back
    with ``dry_run``. Returns ``out(saved_instance)`` (computed before the
    rollback).

    ``patch`` is the request body (fields which haven't been set are left
    alone) or a dict of the fields to change. ``null`` empties fields which
    can be null (``null_errors()``), the form decides whether that's
    allowed. ``field_map`` maps API fields to
    form fields: a name (the field is called differently in the form), a
    converter (``active_user``, ``api_key("offer_status")``,
    ``object_pk(queryset)``, raising Django's ``ValidationError`` for
    invalid values) or both as ``(name, converter)``. Errors are located at
    the API field, ``["body", "data", <api field>]``. Fields which the form
    disables or leaves out are refused unless their value is empty, except
    for answers to questions which the form doesn't ask
    (``SOMETIMES_ASKED``)."""
    if isinstance(patch, Schema):
        patch = patch.model_dump(exclude_unset=True)
    names, convert = {}, {}
    for api_field, mapping in (field_map or {}).items():
        if isinstance(mapping, tuple):
            names[api_field], convert[api_field] = mapping
        elif isinstance(mapping, str):
            names[api_field] = mapping
        else:
            convert[api_field] = mapping
    converted, errors = _converted(patch, convert)
    if errors:
        raise NinjaValidationError(errors)

    form_kwargs = {"instance": instance, "request": request} | (form_kwargs or {})
    values = form_data(form_class(**form_kwargs))
    current = dict(values)
    for api_field, value in converted.items():
        values[names.get(api_field, api_field)] = value
    # Forms may act on ignored warnings, like when the checkbox has been
    # checked in the web interface
    values[form_class.ignore_warnings_id] = " ".join(ignore_warnings)
    form = form_class(values, **form_kwargs)
    converted = {
        api_field: value
        for api_field, value in converted.items()
        if api_field not in SOMETIMES_ASKED
        or names.get(api_field, api_field) in form.fields
    }
    if errors := null_errors(form, patch, names=names) + unchangeable_errors(
        form, converted, names=names, current=current, instance=instance
    ):
        raise NinjaValidationError(errors)
    validate_form(
        form,
        fields={form_field: [api_field] for api_field, form_field in names.items()},
        ignore_warnings=ignore_warnings,
    )
    with transaction.atomic():
        result = out(as_stored(form.save()))
        if dry_run:
            transaction.set_rollback(True)
    return result


def as_stored(instance):
    """Decimals with the places the database stores, like reading them (the
    instance keeps them as entered, e.g. "5" for "5.00")"""
    for field in instance._meta.concrete_fields:
        if (
            isinstance(field, models.DecimalField)
            and (value := getattr(instance, field.attname)) is not None
        ):
            setattr(
                instance,
                field.attname,
                Decimal(value).quantize(Decimal(1).scaleb(-field.decimal_places)),
            )
    return instance


def unchangeable_errors(form, values, *, names, current, instance=None):
    """The web interface doesn't offer fields which the form disables or
    leaves out, don't ignore them silently (unchanged values are fine, also
    empty ones)

    ``values`` are the API's values by API field, ``names`` maps API fields
    to form fields (if they differ), ``current`` are the form fields'
    current values (``form_data()``), the ``instance``'s attributes those
    of fields which the form leaves out."""
    return [
        {"loc": ["body", "data", api_field], "msg": _("This field cannot be changed.")}
        for api_field, value in values.items()
        if (
            (field := form.fields.get(name := names.get(api_field, api_field)))
            and field.disabled
            and not unchanged_value(field, current.get(name), value)
        )
        or (
            not field
            and not unchanged_attribute(instance, name, value)
            # Empty values are fine unless there's something to empty
            and (value not in ("", [], ()) or _has_value(instance, name))
        )
    ]


def _has_value(instance, name):
    """Whether the model field which the form leaves out has a value"""
    try:
        field = instance._meta.get_field(name)
    except AttributeError, FieldDoesNotExist:
        return False
    return (
        field.concrete
        and not field.many_to_many
        and getattr(instance, field.attname) not in {None, ""}
    )


def unchanged_attribute(instance, name, value):
    """Whether the value given for a model field which the form leaves out
    is the instance's current value"""
    try:
        field = instance._meta.get_field(name)
    except AttributeError, FieldDoesNotExist:
        return False
    if not field.concrete or field.many_to_many:
        return False
    try:
        return field.to_python(value) == getattr(instance, field.attname)
    except ValidationError:
        return False


def unchanged_value(field, current, value):
    """Whether the value given for a disabled field is its current value"""
    try:
        value, current = field.to_python(value), field.to_python(current)
        return value == current or same_text(value, current)
    except ValidationError:
        return False


def active_user(short_name):
    """Converter for ``patch_with_form()``: the PK of the active user with
    this short name, like the forms' choices of users"""
    if user := User.objects.by_short_name(short_name).filter(is_active=True).first():
        return user.pk
    raise ValidationError(_("Unknown or inactive user %r.") % short_name)


def active_user_or(current):
    """Converter for ``patch_with_form()`` like ``active_user``, which also
    accepts the stored user unchanged (as output, also when they left), like
    the forms' choices of users"""

    def convert(short_name):
        if is_user(current, short_name):
            return current.pk
        return active_user(short_name)

    return convert


def is_user(user, short_name):
    """Whether the short name names this user, as stored or as output (also
    anonymized users, ``#17``)"""
    return bool(user) and short_name.casefold() in {
        user._short_name.casefold(),
        user.get_short_name().casefold(),
    }


def any_user(short_name):
    """Converter for ``patch_with_form()``: the PK of the user with this
    short name, also of people who left, like the choices of forms with
    ``collapse_inactive=False``"""
    if user := User.objects.by_short_name(short_name).first():
        return user.pk
    raise ValidationError(_("Unknown user %r.") % short_name)


def api_key(name):
    """Converter for ``patch_with_form()``: the stored value of a key of
    ``workbench.api_keys.KEYS[name]``, e.g. ``api_key("offer_status")``"""

    def convert(key):
        try:
            return KEYS[name][key]
        except KeyError:
            raise ValidationError(
                _("Expected one of %s.") % ", ".join(KEYS[name])
            ) from None

    return convert


def object_pk(queryset):
    """Converter for ``patch_with_form()``: the PK of the object with this ID
    or code (``by_id_or_code()``) in the queryset"""

    def convert(value):
        try:
            return by_id_or_code(queryset, str(value)).pk
        except Http404:
            raise ValidationError(
                _("%(model)s %(value)r doesn't exist.")
                % {"model": capfirst(queryset.model._meta.verbose_name), "value": value}
            ) from None

    return convert


def without_query(request):
    """The request without query parameters, for forms which read
    parameters of the web interface from ``request.GET``"""
    request = copy.copy(request)
    request.GET = QueryDict()
    return request


def raise_form_errors(form, *, fields=None, ignore_warnings=()):
    raise NinjaValidationError(
        form_errors(form, fields=fields, ignore_warnings=ignore_warnings)
    )


PERIOD = re.compile(
    r"^(?P<year>\d{4})(?:-(?:(?P<month>\d{1,2})|[qQ](?P<quarter>[1-4])))?$"
)
RELATIVE_PERIOD = re.compile(
    r"^(?P<offset>last|this|next)-(?P<unit>week|month|quarter|year)$"
)
OFFSETS = {"last": -1, "this": 0, "next": 1}


def dates_error(loc):
    """The validation error for dates outside of ``DATES``"""
    return NinjaValidationError([
        {
            "loc": loc,
            "msg": _("Dates have to be between %(min)s and %(max)s.")
            % {"min": DATES[0], "max": DATES[1]},
        }
    ])


def _naive_time(value):
    if value.tzinfo is not None:
        raise ValueError(_("A local time of the day without a UTC offset, e.g. 13:30."))
    return value


# Times of the day are combined with a day in the local time zone
LocalTime = Annotated[dt.time, AfterValidator(_naive_time)]


def _time_or_moment(value, handler):
    if isinstance(value, str) and "T" in value:
        try:
            return dt.datetime.fromisoformat(value)
        except ValueError:
            raise PydanticCustomError(
                "datetime_parsing", _("Enter a valid date and time.")
            ) from None
    return handler(value)


# A time of the day, or a date and time as output (a ``datetime``, the
# endpoint checks its date)
LocalTimeOrMoment = Annotated[LocalTime, WrapValidator(_time_or_moment)]


# Common filters, with descriptions for the OpenAPI document
SearchQuery = Annotated[
    str, Field(description="Full text search like the web interface's lists.")
]
ShortName = Annotated[
    str | None,
    Field(description="Short name of a user, case-insensitive (see /api/users/)."),
]
OrganizationID = Annotated[int | None, Field(description="ID of the organization.")]
# Parameters of endpoints (not of filter schemas)
DryRun = Query[
    bool,
    P(description="Validate only, nothing is saved; the response shows the result."),
]
ProjectID = Annotated[int | None, Field(description="ID of the project.")]


def _mentions(annotation, type_):
    return annotation is type_ or any(
        _mentions(arg, type_) for arg in get_args(annotation)
    )


def _mentions_dict(annotation):
    return get_origin(annotation) is dict or any(
        _mentions_dict(arg) for arg in get_args(annotation)
    )


def _refuse_nonsense(value, field):
    """Values which would be stored as something else or not at all"""
    if isinstance(value, list):
        for item in value:
            _refuse_nonsense(item, field)
        return
    if isinstance(value, dict) and _mentions_dict(field.annotation):
        # Objects have their own schema
        for item in value.values():
            if not isinstance(item, list | dict):
                _refuse_nonsense(item, field)
        return
    # Pydantic reads numbers as timestamps, 0 is 1970-01-01
    if (
        _mentions(field.annotation, dt.date)
        and isinstance(value, int | float | str)
        and not (isinstance(value, str) and re.match(r"\d{4}-\d\d-\d\d", value))
    ):
        raise PydanticCustomError(
            "date_parsing", _("Dates are written like 2026-12-31.")
        )
    # Pydantic reads true as 1
    if (
        isinstance(value, bool)
        and not _mentions(field.annotation, bool)
        and not _mentions(field.annotation, Any)
    ):
        raise PydanticCustomError("bool", _("Yes or no isn't valid here."))
    if isinstance(value, str):
        # Dry runs which don't save anything wouldn't notice
        if re.search("[\x00\ud800-\udfff]", value):
            raise PydanticCustomError(
                "invalid_characters", _("Invalid characters or numbers.")
            )
        if (
            value
            and not value.strip()
            and any(getattr(m, "min_length", 0) for m in field.metadata)
        ):
            raise PydanticCustomError("blank", _("This field cannot be blank."))


class InputSchema(Schema):
    """Request bodies reject unknown fields: data under a wrong key (often
    from LLMs) would be lost silently. Yes/no fields reject null, which is
    neither (it would empty the field, i.e. mean no), and so do fields not
    accepting null at all (text and choices when creating); null for text
    of changes is refused by ``null_errors()``. Also refused are numbers as
    dates, yes and no as numbers, characters which can't be stored and required text consisting of
    spaces only."""

    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _no_null(cls, value, info):
        if value is not None or info.field_name in SOMETIMES_ASKED:
            # Unanswered questions are null
            return value
        annotation = cls.model_fields[info.field_name].annotation
        args = set(get_args(annotation))
        if args == {bool, type(None)} or not (
            annotation in {Any, type(None)} or type(None) in args
        ):
            raise PydanticCustomError("null", _("This field cannot be null."))
        return value

    @field_validator("*", mode="before")
    @classmethod
    def _no_nonsense(cls, value, info):
        _refuse_nonsense(value, cls.model_fields[info.field_name])
        return value


class DateRangeFilter(Schema):
    """``period`` is a year (2026), a month (2026-09), a quarter (2026-Q3) or
    relative like last-week, this-month, next-quarter or last-year;
    ``since`` and ``until`` override its start and end"""

    period: str | None = Field(
        default=None,
        description="A year (2026), a month (2026-09), a quarter (2026-Q3) or"
        " relative like last-week, this-month, next-quarter or last-year.",
    )
    since: dt.date | None = Field(
        default=None, description="Overrides the start of the period."
    )
    until: dt.date | None = Field(
        default=None, description="Overrides the end of the period."
    )


def _months(first, count):
    """The first and the last day of ``count`` months starting at ``first``"""
    index = first.year * 12 + first.month - 1 + count
    return [first, dt.date(index // 12, index % 12 + 1, 1) - dt.timedelta(days=1)]


def _shift_months(day, months):
    index = day.year * 12 + day.month - 1 + months
    return dt.date(index // 12, index % 12 + 1, 1)


def _relative_period(offset, unit):
    today = dt.date.today()
    if unit == "week":
        first = monday() + dt.timedelta(days=7 * offset)
        return [first, first + dt.timedelta(days=6)]
    if unit == "month":
        return _months(_shift_months(today, offset), 1)
    if unit == "quarter":
        this = dt.date(today.year, today.month - (today.month - 1) % 3, 1)
        return _months(_shift_months(this, 3 * offset), 3)
    return [dt.date(today.year + offset, 1, 1), dt.date(today.year + offset, 12, 31)]


def _period(value):
    def error(msg):
        return NinjaValidationError([
            {"loc": ["query", "filters", "period"], "msg": msg}
        ])

    if match := RELATIVE_PERIOD.match(value):
        return _relative_period(OFFSETS[match["offset"]], match["unit"])
    if not (match := PERIOD.match(value)):
        raise error(
            _(
                "Expected a year, a month or a quarter like 2026-Q3, or a"
                " relative period like last-month."
            )
        )
    year = int(match["year"])
    if not DATES[0].year <= year <= DATES[1].year:
        raise dates_error(["query", "filters", "period"])
    if match["month"]:
        if not 1 <= int(match["month"]) <= 12:
            raise error(_("Invalid month."))
        return _months(dt.date(year, int(match["month"]), 1), 1)
    if match["quarter"]:
        return _months(dt.date(year, 3 * int(match["quarter"]) - 2, 1), 3)
    return [dt.date(year, 1, 1), dt.date(year, 12, 31)]


def date_range(filters, *, default=(None, None)):
    """The date range of a ``DateRangeFilter``, ``default`` without filters;
    the start or the end is ``None`` if open"""
    since, until = _period(filters.period) if filters.period else default
    for field in ["since", "until"]:
        if (day := getattr(filters, field)) and not DATES[0] <= day <= DATES[1]:
            raise dates_error(["query", "filters", field])
    since = filters.since or since
    until = filters.until or until
    if since and until and since > until:
        raise NinjaValidationError([
            {
                "loc": ["query", "filters", "until"],
                "msg": _("The end of the period must not be before its start."),
            }
        ])
    return [since, until]


def filter_date_range(queryset, filters, field):
    """Filter the queryset by the ``DateRangeFilter``'s range of ``field``"""
    since, until = date_range(filters)
    if since:
        queryset = queryset.filter(**{f"{field}__gte": since})
    if until:
        queryset = queryset.filter(**{f"{field}__lte": until})
    return queryset


class UsersFilter(Schema):
    """Short names of users or the name of a team, everyone by default"""

    user: list[str] = Field(
        default=[], description="Short names of users, can be repeated."
    )
    team: str | None = Field(
        default=None, description="Name of a team (see /api/teams/)."
    )


def user_by_short_name(short_name, *, param=None, loc=None):
    """The user with this short name (case-insensitive) for a filter (or the
    field at ``loc``), unknown ones are errors instead of finding nothing"""
    if user := User.objects.by_short_name(short_name).first():
        return user
    raise NinjaValidationError([
        {
            "loc": loc or ["query", "filters", param],
            "msg": _("Unknown user %r.") % short_name,
        }
    ])


def filter_users(filters):
    """The users of a ``UsersFilter``, ``None`` without filters"""
    if not filters.user and not filters.team:
        return None
    users = User.objects.all()
    team = None
    if filters.team:
        try:
            team = Team.objects.get(name__iexact=filters.team)
        except Team.DoesNotExist:
            raise NinjaValidationError([
                {"loc": ["query", "filters", "team"], "msg": _("Unknown team.")}
            ]) from None
        users = users.filter(teams=team)
    if filters.user:
        # Short names, anonymized users by #17 (as output)
        pks = set()
        for short_name in filters.user:
            pks.update(
                User.objects.by_short_name(short_name).values_list("pk", flat=True)
            )
        users = users.filter(pk__in=pks)
        found = {user.get_short_name().casefold() for user in users}
        if missing := [name for name in filters.user if name.casefold() not in found]:
            unknown = [
                name
                for name in missing
                if not User.objects.by_short_name(name).exists()
            ]
            raise NinjaValidationError([
                {
                    "loc": ["query", "filters", "user"],
                    "msg": _("Unknown users: %s") % ", ".join(unknown)
                    if unknown
                    else _("Not in the team %(team)s: %(users)s")
                    % {"team": team, "users": ", ".join(missing)},
                }
            ])
    return users


class Serialized:
    """A queryset for ninja's ``@paginate`` whose objects are serialized when
    the page is sliced, e.g. by functions which need the request"""

    def __init__(self, queryset, out, *, totals=None):
        self.queryset = queryset
        self.out = out
        self.totals = totals or {}

    def all(self):
        return self

    def count(self):
        return self.queryset.count()

    def __getitem__(self, key):
        return [self.out(obj) for obj in self.queryset[key]]


class TotalsPagination(LimitOffsetPagination):
    """Adds the totals of a ``Serialized`` queryset to the page, subclasses
    declare them in their ``Output``"""

    def paginate_queryset(self, queryset, pagination, request, **params):
        return (
            super().paginate_queryset(queryset, pagination, request, **params)
            | queryset.totals
        )


def _rounded(places):
    exponent = Decimal(1).scaleb(-places)
    return Annotated[
        Decimal,
        PlainSerializer(
            lambda value: value.quantize(exponent, rounding=ROUND_HALF_UP),
            return_type=Decimal,
        ),
    ]


# Computed values in reports, rounded like the values in the database
Amount = _rounded(2)
Hours = _rounded(1)
Days = _rounded(2)
Percentage = _rounded(1)
