import hashlib
import json
import re
import time
from decimal import Decimal
from functools import wraps
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.core.validators import validate_email
from django.db.models import Q
from django.forms.utils import flatatt
from django.urls import reverse
from django.utils.encoding import force_str
from django.utils.functional import cached_property, classproperty
from django.utils.html import escape, format_html, format_html_join
from django.utils.safestring import mark_safe
from django.utils.text import capfirst
from django.utils.translation import gettext, gettext_lazy as _

from workbench.accounts.models import User
from workbench.tools.validation import validate_date


class Textarea(forms.Textarea):
    def __init__(self, attrs=None):
        default_attrs = {"cols": 40, "rows": 5}
        if attrs:
            default_attrs.update(attrs)
        super().__init__(default_attrs)


_AUTOCOMPLETE_TEMPLATE = """
<div class="input-group">
  <input type="text" class="form-control" id="%(id)s_pretty"
    value="%(pretty)s" placeholder="%(placeholder)s"
    autocomplete="off"%(described_by)s
    data-autocomplete-url="%(url)s" data-autocomplete-id="%(id)s">
  <button type="button" class="btn btn-primary" %(btn_attrs)s
    data-clear="#%(id)s,#%(id)s_pretty">&times;</button>
  %(plus)s
</div>
%(field)s
"""
_PLUS_TEMPLATE = """
  <a href="%(url)s" target="_blank" class="btn btn-primary">&plus;</a>
"""


class ComboboxSelect(forms.Select):
    """Select with a search field which finds the words anywhere in the
    options and wraps long ones, see initCombobox in main.js"""

    def __init__(self, attrs=None, choices=()):
        super().__init__({"data-combobox": ""} | (attrs or {}), choices)


class SuggestionsInput(forms.TextInput):
    """Text input suggesting predefined values, other values can still be
    typed, see initSuggestions in main.js; with ``multiple`` choosing a
    suggestion adds it to the comma-separated values"""

    def __init__(self, suggestions, attrs=None, *, multiple=False):
        super().__init__(
            {"data-suggestions": json.dumps(list(suggestions))}
            | ({"data-suggestions-multiple": ""} if multiple else {})
            | (attrs or {})
        )


class MultipleEmailField(forms.CharField):
    """Email addresses separated by commas or semicolons, cleaned into a list
    without duplicates (regardless of their case)"""

    def to_python(self, value):
        value = super().to_python(value)
        emails = {}
        for email in filter(None, re.split(r"[\s,;]+", value)):
            emails.setdefault(email.lower(), email)
        return list(emails.values())

    def validate(self, value):
        super().validate(value)
        for email in value:
            try:
                validate_email(email)
            except forms.ValidationError:
                raise forms.ValidationError(
                    _("Enter a valid email address: %s") % email, code="invalid"
                ) from None


class Autocomplete(forms.TextInput):
    def __init__(
        self, model, attrs=None, *, params=None, plus=False, include_archived=False
    ):
        """``include_archived`` for looking things up (list filters): the
        autocomplete then also proposes archived objects, after the active
        ones. Forms assigning objects only propose active ones."""
        super().__init__(attrs)
        self.model = model
        params = {
            **(params or {}),
            **({"include_archived": "on"} if include_archived else {}),
        }
        self.params = ("?" + urlencode(params)) if params else ""
        self.plus = plus

    def id_for_label(self, id_):
        # Labels belong to the visible field
        return f"{id_}_pretty" if id_ else id_

    def render(self, name, value, attrs=None, choices=(), renderer=None):
        if value is None:
            value = ""
        # Without autocomplete browsers going back restore the ID, but not the
        # text next to it
        final_attrs = self.build_attrs(
            attrs, {"type": "hidden", "name": name, "autocomplete": "off"}
        )
        if value:
            # Only add the 'value' attribute if a value is non-empty.
            final_attrs["value"] = force_str(self.format_value(value))

        pretty = ""
        try:
            if value:
                pretty = str(self.model.objects.get(pk=value))
        except self.model.DoesNotExist, TypeError, ValueError:
            pass

        if final_attrs.get("disabled"):
            attrs = {**(attrs or {}), "id": self.id_for_label(final_attrs["id"])}
            return super().render(name, pretty or value, attrs, renderer=renderer)

        described_by = final_attrs.pop("aria-describedby", None)
        opts = self.model._meta
        plus = (
            (_PLUS_TEMPLATE % {"url": self.model.urls["create"]}) if self.plus else ""
        )
        return mark_safe(
            _AUTOCOMPLETE_TEMPLATE
            % {
                "id": final_attrs["id"],
                "url": reverse(f"{opts.app_label}_{opts.model_name}_autocomplete")
                + self.params,
                "field": format_html("<input{} />", flatatt(final_attrs)),
                "pretty": escape(pretty),
                "described_by": format_html(' aria-describedby="{}"', described_by)
                if described_by
                else "",
                "placeholder": capfirst(opts.verbose_name),
                "btn_attrs": "" if value else "disabled",
                "plus": plus,
            }
        )


def _ignore_warnings_ids():
    """The current and the previous name of the checkbox ignoring warnings

    The name changes every three hours, so that ignoring warnings stays
    intentional: requests always sending the codes stop working. It only
    depends on the clock, several server processes have to agree on it."""
    period = int(time.time() // 10800)
    return [f"__ig_{period}", f"__ig_{period - 1}"]


class WarningsForm:
    """
    Form class mixin which allows implementing validation warnings
    In contrast to Django's ``ValidationError``, these warnings may
    be ignored by checking a checkbox.
    The warnings support consists of the following methods and properties:
    * ``WarningsForm.add_warning(<warning>)``: Adds a new warning message
    * ``WarningsForm.warnings``: A list of warnings or an empty list if there
      are none.
    * ``WarningsForm.is_valid()``: Overridden ``Form.is_valid()``
      implementation which returns ``False`` for otherwise valid forms with
      warnings, if those warnings have not been explicitly ignored (by checking
      a checkbox or by passing ``ignore_warnings=True`` to ``is_valid()``.
    * An additional form field named ``ignore_warnings`` is available - this
      field should only be displayed if ``WarningsForm.warnings`` is non-emtpy.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.warnings = {}

    def add_warning(self, warning, *, code):
        """
        Adds a new warning, should be called while cleaning the data
        """
        self.warnings[code] = warning

    def is_valid(self, *, ignore_warnings=False):
        """
        ``is_valid()`` override which returns ``False`` for forms with warnings
        if these warnings haven't been explicitly ignored
        """
        if not super().is_valid():
            return False

        return not (
            self.warnings
            and not (ignore_warnings or set(self.warnings) <= self._ignored_warnings())
        )

    def _ignored_warnings(self):
        # Also the name of the previous hours, the form may just have been shown
        return {
            code
            for name in _ignore_warnings_ids()
            for code in self.data.get(name, "").split()
        }

    def should_ignore_warnings(self, code):
        """Whether the user has seen the warning with this code and ignored
        it: the web interface's checkbox posts the codes of the warnings it
        has shown, the API those listed in ``ignore_warnings``

        ``clean()`` asks this to decide whether an ignored warning should
        have its effect (e.g. resetting the closing date) instead of adding
        the warning again. It's about this code only, not about the warnings
        collected so far: those may be none yet, and then the effect would
        happen without the warning ever being shown."""
        return code in self._ignored_warnings()

    @property
    def ignore_warnings_value(self):
        return " ".join(sorted(self.warnings))

    @classproperty
    def ignore_warnings_id(cls):
        return _ignore_warnings_ids()[0]


def warn_about_third_party_costs(form, data, field):
    """Like logged costs; only when they change, so that confirmed amounts save
    unchanged"""
    if (
        (third_party_costs := data.get("third_party_costs"))
        and (amount := data.get(field)) is not None
        and amount < third_party_costs
        and (
            not form.instance.pk or {field, "third_party_costs"} & {*form.changed_data}
        )
    ):
        form.add_warning(
            _("Third party costs shouldn't be higher than costs."),
            code="third-party-costs-higher",
        )


def delete_planned_work_field(label):
    """Asks whether the planned work of offers which aren't pursued anymore
    should be deleted, there's no default"""
    return forms.TypedChoiceField(
        label=label,
        choices=[
            (1, _("Yes, delete the planning entries")),
            (0, _("No, keep them")),
        ],
        coerce=int,
        widget=forms.RadioSelect,
        required=True,
        error_messages={
            "required": _(
                "Please decide whether the linked planning entries should be deleted."
            )
        },
    )


def percentage_input(target, bases, *, disabled=False):
    """An input filling x% of a base into the field ``target`` (a CSS
    selector), rounded to 5 cents, which also shows the field's amount as a
    percentage of the base (``main.js``). ``bases`` are ``(label, amount)``
    pairs, a choice if there are several"""
    if len(bases) == 1:
        base = format_html(
            '<span data-percentage-base="{}">{}</span>',
            bases[0][1].quantize(Decimal("0.00")),
            bases[0][0],
        )
    else:
        base = format_html(
            '<select class="form-select form-select-sm" data-percentage-base'
            ' aria-label="{}">{}</select>',
            _("base"),
            format_html_join(
                "",
                '<option value="{}">{}</option>',
                ((amount.quantize(Decimal("0.00")), label) for label, amount in bases),
            ),
        )
    return format_html(
        '<span class="wb-percentage"><input type="number" step="any"'
        ' class="form-control form-control-sm" data-percentage="{}"'
        ' aria-label="{}"{}>{}</span>',
        target,
        _("percentage"),
        mark_safe(" disabled") if disabled else "",
        format_html(_("% of {base}"), base=base),
    )


class DateInput(forms.TextInput):
    input_type = "date"


class ClearableDateInput(DateInput):
    """Date input with a button which clears it, emptying date inputs is
    cumbersome in some browsers"""

    template_name = "widgets/clearable_date.html"


class Form(WarningsForm, forms.Form):
    required_css_class = "required"
    error_css_class = "is-invalid"

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop("request")
        super().__init__(*args, **kwargs)

    def apply_simple(self, queryset, *fields):
        data = self.cleaned_data
        for field, value in ((field, data.get(field)) for field in fields):
            if value:
                queryset = queryset.filter(**{field: value})
        return queryset

    def apply_renamed(self, queryset, param, field):
        value = self.cleaned_data.get(param)
        if value:
            return queryset.filter(**{field: value})
        return queryset

    def apply_owned_by(self, queryset, *, attribute="owned_by"):
        value = self.cleaned_data.get(attribute)
        if value == 0:
            return queryset.filter(**{f"{attribute}__is_active": False})
        if value:
            user = self.request.user if value == -1 else value
            return queryset.filter(**{attribute: user})
        return queryset


class LoadedStateField(forms.CharField):
    """The stored state of the instance when the form has been loaded, see
    ``ModelForm.warn_if_changed_since_loaded``; never counts as changed"""

    widget = forms.HiddenInput

    def __init__(self, **kwargs):
        super().__init__(required=False, **kwargs)

    def has_changed(self, initial, data):
        return False


def same_text(a, b):
    """Whether two texts are the same or only differ in their line endings or
    surrounding whitespace: browsers submit CRLF, texts from the API have LF"""
    return (
        isinstance(a, str)
        and isinstance(b, str)
        and a.strip().replace("\r\n", "\n") == b.strip().replace("\r\n", "\n")
    )


def _digest(value):
    return hashlib.sha256(repr(value).encode()).hexdigest()[:12]


def validate_dates(form):
    """Dates far away are typing errors (e.g. the year 26) and crash reports.
    Stored ones don't keep the form from being saved."""

    def validator(stored):
        return lambda day: None if day == stored else validate_date(day)

    for name, field in form.fields.items():
        if isinstance(field, forms.DateField) and validate_date not in field.validators:
            field.validators.append(validator(getattr(form.instance, name, None)))


class ModelForm(WarningsForm, forms.ModelForm):
    user_fields = ()
    default_to_current_user = ()
    # Opt-in: the form posts the stored state of the instance it has been
    # loaded with (``stored_state()``) and warns when saving if it has
    # changed since then, e.g. a project which has been closed by a final
    # invoice or a service changed through the API, which saving the form
    # would put back. The API sends no loaded state and changes only the
    # fields it has been given, it gets no warning.
    warn_if_changed_since_loaded = False
    # Columns which don't count as changes: the search index and totals which
    # follow other values
    loaded_state_exclude = frozenset({"_fts", "total_excl_tax", "total"})
    required_css_class = "required"
    error_css_class = "is-invalid"

    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop("request")

        if self.default_to_current_user:
            instance = kwargs.get("instance")
            if not instance or not instance.pk:
                initial = kwargs.setdefault("initial", {})
                for field in self.default_to_current_user:
                    initial.setdefault(field, self.request.user.pk)

        super().__init__(*args, **kwargs)
        validate_dates(self)

        for name, field in self.fields.items():
            if isinstance(field, forms.DateField):
                field.widget = DateInput() if field.required else ClearableDateInput()

            elif name in self.user_fields:
                include = self.instance and getattr(self.instance, "%s_id" % name, None)
                # The queryset validates, users who left are only kept
                field.queryset = User.objects.filter(Q(is_active=True) | Q(pk=include))
                field.choices = User.objects.active_choices(include=include)

        if self.warn_if_changed_since_loaded and self.instance.pk:
            self.fields["loaded_state"] = LoadedStateField(
                initial=lambda: self._loaded_state_value(self._loaded_state())
            )

        self.customer_and_contact = all(
            f in self.fields for f in ("customer", "contact")
        )
        if self.customer_and_contact:
            self.fields["customer"].required = False
            self.fields["customer"].help_text = self.fields["customer"].help_text or _(
                "Is automatically filled using the contact's organization."
            )

    @cached_property
    def changed_data(self):
        """Without texts which only differ in their line endings"""
        return [name for name in super().changed_data if not self._same_lines(name)]

    def _same_lines(self, name):
        return isinstance(self.fields[name], forms.CharField) and same_text(
            self[name].initial, self[name].data
        )

    def stored_state(self):
        """The stored state of the instance, ``{key: (label, value)}``: its
        columns; forms add related data they edit too (e.g. the services of
        offers)"""
        model = type(self.instance)
        fields = [
            field
            for field in model._meta.concrete_fields
            if not field.primary_key and field.attname not in self.loaded_state_exclude
        ]
        row = (
            model._base_manager
            .filter(pk=self.instance.pk)
            .values(*(field.attname for field in fields))
            .first()
        ) or {}
        return {
            field.attname: (field.verbose_name, row.get(field.attname))
            for field in fields
        }

    def _loaded_state(self):
        """Digests of the keys and values of the stored state, with labels"""
        return {
            _digest(key)[:6]: (label, _digest(value))
            for key, (label, value) in self.stored_state().items()
        }

    @staticmethod
    def _loaded_state_value(state):
        return json.dumps(
            {key: value for key, (label, value) in state.items()},
            separators=(",", ":"),
        )

    def changed_since_loaded(self):
        """The labels of what has been changed since the form has been
        loaded (parts which only exist now or then don't count); the form
        shows the current state from now on, saving again after seeing the
        warning works. Nothing to check without a posted loaded state (the
        API)."""
        name = self.add_prefix("loaded_state")
        if "loaded_state" not in self.fields or name not in self.data:
            return []
        try:
            loaded = json.loads(self.data[name])
        except ValueError:
            loaded = None
        current = self._loaded_state()
        self.data = self.data.copy()
        self.data[name] = self._loaded_state_value(current)
        if not isinstance(loaded, dict):
            return []
        return [
            str(label)
            for key, (label, value) in current.items()
            if key in loaded and loaded[key] != value
        ]

    def clean(self):
        data = super().clean()

        # Only other line endings: keep the stored text, the history would
        # show a change
        if self.instance.pk:
            for name in self.fields.keys() & data.keys():
                value, stored = data[name], getattr(self.instance, name, None)
                if same_text(stored, value) and stored == self[name].initial:
                    data[name] = stored

        if changes := self.changed_since_loaded():
            self.add_warning(
                _(
                    "Changed since you opened the form, e.g. by someone else:"
                    " %(changes)s. Saving may undo these changes. Open the form"
                    " again to start from the current values, or save anyway."
                )
                % {"changes": ", ".join(changes)},
                code="changed-since-loaded",
            )

        if self.customer_and_contact:
            if data.get("contact") and not data.get("customer"):
                data["customer"] = data["contact"].organization

            # Existing objects stay editable when their contact moved to
            # another organization (e.g. when merging people)
            if (
                data.get("customer")
                and data.get("contact")
                and (
                    not self.instance.pk
                    or {"customer", "contact"} & set(self.changed_data)
                )
            ):
                if data.get("customer") != data.get("contact").organization:
                    raise forms.ValidationError({
                        "contact": gettext(
                            "The contact %(person)s does not belong to"
                            " %(organization)s."
                        )
                        % {
                            "person": data.get("contact"),
                            "organization": data.get("customer"),
                        }
                    })

            if not data.get("customer") and "customer" in self.fields:
                raise forms.ValidationError(
                    {"customer": self.fields["customer"].error_messages["required"]},
                    code="required",
                )

            if not data.get("contact"):
                self.add_warning(_("No contact selected."), code="no-contact")

        return data

    # Fields whose organizations and people are unarchived when used
    used_contacts = ("contact", "customer")

    def save(self, commit=True):  # noqa: FBT002
        adding = self.instance._state.adding
        in_use_again = not adding and self._in_use_again()
        instance = super().save(commit=commit)
        self._unarchive_used_contacts(adding=adding, in_use_again=in_use_again)
        return instance

    def _in_use_again(self):
        """Whether saving makes the existing instance count as use of its
        contacts again, e.g. reopened projects (``organization_in_use()``);
        compares the instance with its stored state before saving"""
        return False

    def _unarchive_used_contacts(self, *, adding, in_use_again=False):
        """Archived organizations and people are unarchived when they're used
        again as customer or contact, or when the instance is in use again
        (also with ``commit=False``, the form is valid)"""
        from workbench.contacts.models import (
            Organization,
            Person,
            unarchive_organization,
        )

        unarchived = []
        for name in self.used_contacts:
            if in_use_again:
                value = getattr(self.instance, name, None)
            elif name not in self.fields or not (adding or name in self.changed_data):
                continue
            else:
                value = self.cleaned_data.get(name)
            if not isinstance(value, Organization | Person):
                continue
            value.refresh_from_db(fields=["is_archived"])
            if value.is_archived:
                value.is_archived = False
                value.save()
                unarchived.append(value)
            if isinstance(value, Person) and (
                organization := unarchive_organization(value)
            ):
                unarchived.append(organization)
        for value in unarchived:
            messages.info(
                self.request,
                _("%(organization)s has been unarchived.") % {"organization": value},
            )


def add_prefix(prefix):
    def decorator(cls):
        @wraps(cls)
        def fn(*args, **kwargs):
            kwargs.setdefault("prefix", prefix)
            return cls(*args, **kwargs)

        return fn

    return decorator


def querystring(params=None, **kwargs):
    params = params.items() if params else ()
    query = urlencode(
        sorted(
            (key, value)
            for key, value in dict(params, **kwargs).items()
            if key != "error" and value
        )
    )
    return "?%s" % query
