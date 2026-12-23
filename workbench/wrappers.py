from django import forms
from django.template.loader import render_to_string
from django.utils.text import capfirst
from django.utils.translation import gettext
from fineforms.wrappers import FieldWrapper, html_safe


@html_safe
class BootstrapFieldWrapper(FieldWrapper):
    template_name = "fineforms/field.html"
    label_suffix = ""
    error_css_class = "is-invalid"
    required_css_class = "required"

    def __init__(self, field):
        self.field = field

    def _accessible_name(self):
        """For fields without a visible label: rows of tables, filters"""
        if model := getattr(getattr(self.field.form, "_meta", None), "model", None):
            for field in model._meta.fields:
                if field.name == self.field.name:
                    return capfirst(field.verbose_name)
        field = self.field.field
        if placeholder := field.widget.attrs.get("placeholder"):
            return placeholder
        # The first choice says what the filter is about, e.g. "All states"
        if choice := next(iter(getattr(field, "choices", ())), None):
            return str(choice[1]).strip("-")
        return capfirst(gettext(self.field.name.replace("_", " ")))

    def __str__(self):
        extra_classes = []
        if not hasattr(self.field.form, "error_css_class") and self.field.errors:
            extra_classes.append(self.error_css_class)
        if (
            not hasattr(self.field.form, "required_css_class")
            and self.field.field.required
        ):
            extra_classes.append(self.required_css_class)

        widget = self.field.field.widget
        # Subclasses of checkbox lists are styled like checkbox lists
        widget_name = (
            "checkboxselectmultiple"
            if isinstance(widget, forms.CheckboxSelectMultiple)
            else widget.__class__.__name__.lower()
        )
        extra_label_classes = []
        if isinstance(widget, forms.CheckboxInput):
            widget.attrs["class"] = widget.attrs.get("class", "") + " form-check-input"
            extra_label_classes.append("form-check-label")
        elif isinstance(widget, forms.RadioSelect | forms.CheckboxSelectMultiple):
            widget.attrs["class"] = " ".join(
                filter(None, (widget.attrs.get("class", ""), "my-2"))
            )
        else:
            cls = "form-control"
            if isinstance(widget, forms.Select):
                cls = "form-select"
            elif isinstance(widget, forms.FileInput):
                cls = "form-control-file"
            widget.attrs["class"] = " ".join(
                filter(
                    None,
                    (
                        widget.attrs.get("class", ""),
                        cls,
                        " is-invalid" if self.field.errors else "",
                    ),
                )
            )

        if not self.field.label and (name := self._accessible_name()):
            widget.attrs.setdefault("aria-label", name)

        html = render_to_string(
            self.template_name,
            {
                "field": self.field,
                "widget_then_label": isinstance(
                    self.field.field.widget, forms.CheckboxInput
                ),
                "label_tag": self.field.label_tag(
                    label_suffix=self.label_suffix,
                    attrs={
                        "class": " ".join(
                            extra_classes + extra_label_classes + ["form-label"]
                        )
                    },
                ),
                "css_classes": self.field.css_classes(
                    extra_classes=[
                        *extra_classes,
                        f"widget--{widget_name}",
                    ]
                ),
            },
        )

        if isinstance(widget, forms.RadioSelect):
            html = html.replace('type="radio"', 'class="form-check-input" type="radio"')
        elif isinstance(widget, forms.CheckboxSelectMultiple):
            html = html.replace(
                'type="checkbox"', 'class="form-check-input" type="checkbox"'
            )
        return html
