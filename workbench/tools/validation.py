import datetime as dt
import re
from functools import wraps

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect
from django.utils.translation import gettext as _


# Dates far away crash computations (and are mistakes anyway)
DATES = (dt.date(1900, 1, 1), dt.date(2999, 12, 31))


def validate_date(day):
    """Validator of form fields for dates outside of ``DATES``"""
    if day and not DATES[0] <= day <= DATES[1]:
        raise ValidationError(
            _("Dates have to be between %(min)s and %(max)s.")
            % {"min": DATES[0], "max": DATES[1]},
            code="date_range",
        )


def monday(day=None):
    day = day or dt.date.today()
    return day - dt.timedelta(days=day.weekday())


def logbook_lock():
    day = dt.date.today()
    return max(day.replace(month=1, day=1), day - dt.timedelta(days=day.weekday()))


def query_id(value):
    """An ID from a query parameter, 404 unless it's one (ASCII digits within
    the range of the database's integers)"""
    if value.isascii() and value.isdigit() and int(value) < 2**31:
        return int(value)
    raise Http404


def raise_if_errors(errors, exclude=None):
    if errors:
        if set(exclude or ()) & errors.keys():
            raise ValidationError(", ".join(str(e) for e in errors.values()))
        raise ValidationError(errors)


def filter_form(form_class):
    def decorator(view):
        @wraps(view)
        def inner(request, *args, **kwargs):
            form = form_class(request.GET, request=request)
            if not form.is_valid():
                messages.warning(request, _("Form was invalid."))
                for error in form.non_field_errors() + [
                    error
                    for name, errors in form.errors.items()
                    if name != "__all__"
                    for error in errors
                ]:
                    messages.warning(request, error)
                return redirect(".")
            return view(request, form, *args, **kwargs)

        return inner

    return decorator


def in_days(days):
    return dt.date.today() + dt.timedelta(days=days)


def month_range(day=None):
    """First and last day of the month of ``day`` (default: today)"""
    first = (day or dt.date.today()).replace(day=1)
    last = (first + dt.timedelta(days=31)).replace(day=1) - dt.timedelta(days=1)
    return [first, last]


def last_month_range():
    """First and last day of the previous month"""
    return month_range(dt.date.today().replace(day=1) - dt.timedelta(days=1))


UNSPECIFIC_TITLE = re.compile(r"(general|allg|unspec)", re.IGNORECASE)
WHITESPACE = re.compile(r"\s+")
URL_ONLY = re.compile(r"^\s*https?://\S+\s*$", re.IGNORECASE)


def is_title_specific(title):
    return not UNSPECIFIC_TITLE.search(title) or len(WHITESPACE.split(title)) >= 5


def is_only_url(text):
    return bool(URL_ONLY.match(text))
