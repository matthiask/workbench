import datetime as dt
import re

from django import forms
from django.contrib import messages
from django.utils.html import format_html, mark_safe
from django.utils.translation import gettext, gettext_lazy as _, ngettext

from workbench.credit_control.models import CreditEntry, Ledger
from workbench.invoices.models import Invoice
from workbench.tools.formats import currency, local_date_format, total_incl_tax
from workbench.tools.forms import Autocomplete, DateInput, Form, ModelForm, Textarea
from workbench.tools.validation import validate_date


class CreditEntrySearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    s = forms.ChoiceField(
        choices=(
            ("", _("All states")),
            ("pending", _("Pending")),
            ("processed", _("Processed")),
        ),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    ledger = forms.ModelChoiceField(
        Ledger.objects.all(),
        required=False,
        empty_label=_("All ledgers"),
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.search(data.get("q"))
        if data.get("s") == "pending":
            queryset = queryset.pending()
        elif data.get("s") == "processed":
            queryset = queryset.processed()
        queryset = self.apply_simple(queryset, "ledger")
        return queryset.select_related(
            "invoice__project", "invoice__owned_by", "ledger"
        )


class CreditEntryDeleteForm(ModelForm):
    class Meta:
        model = CreditEntry
        fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Uploads create the entries they don't know yet
        self.add_warning(
            _(
                "Credit entries of an account statement come back with the"
                " next upload containing them."
            ),
            code="comes-back-on-upload",
        )

    def delete(self):
        self.instance.delete()


def payable_invoices():
    """Sent invoices. Cancelled invoices have released their logged entries
    and down payments, invoices in preparation aren't sent yet (recurring
    invoices may create sent invoices directly), credits are paid by us."""
    return Invoice.objects.filter(status=Invoice.SENT).exclude(type=Invoice.CREDIT)


FUTURE_PAYMENT = _("Payments can't be dated after today.")


class CreditEntryForm(ModelForm):
    class Meta:
        model = CreditEntry
        fields = [
            "ledger",
            "reference_number",
            "value_date",
            "total",
            "payment_notice",
            "invoice",
            "notes",
        ]
        widgets = {"invoice": Autocomplete(model=Invoice), "notes": Textarea}

    def clean(self):
        data = super().clean()
        invoice = data.get("invoice")
        # Invoices paid later would stay open until then (Invoice.clean_fields())
        if (
            invoice
            and (value_date := data.get("value_date"))
            and value_date > dt.date.today()
        ):
            self.add_error("value_date", FUTURE_PAYMENT)
        if (
            "invoice" in self.changed_data
            and (previous := self.instance.invoice)
            and previous.status == Invoice.PAID
        ):
            self.add_warning(
                _(
                    "The invoice %(invoice)s stays paid. Change its status"
                    " if it hasn't been paid."
                )
                % {"invoice": previous},
                code="invoice-stays-paid",
            )
        if (
            invoice
            and "invoice" in self.changed_data
            # Paid invoices may be assigned, paid credits not: we pay credits
            and (invoice.status != Invoice.PAID or invoice.type == Invoice.CREDIT)
            and not payable_invoices().filter(pk=invoice.pk).exists()
        ):
            self.add_error(
                "invoice",
                _("Payments can only be assigned to sent invoices."),
            )
        # One payment per invoice, partial payments are handled by hand
        if (
            invoice
            and {"invoice", "total"} & set(self.changed_data)
            and (total := data.get("total")) is not None
            and total != invoice.total
        ):
            self.add_warning(
                _(
                    "The payment (%(payment)s) differs from the total of the"
                    " invoice (%(total)s), the invoice is marked as paid anyway."
                )
                % {"payment": currency(total), "total": currency(invoice.total)},
                code="total-differs",
            )
        return data

    def save(self):
        instance = super().save()
        # Only when assigning the invoice: it may have been cancelled or set
        # back to sent since
        if "invoice" in self.changed_data:
            instance.mark_invoice_as_paid()
        # Corrected value dates move the payment date of the invoice, unless
        # it has been changed since
        elif (
            "value_date" in self.changed_data
            and (invoice := instance.invoice)
            and invoice.status == Invoice.PAID
            and invoice.closed_on == self.initial.get("value_date")
        ):
            invoice.closed_on = instance.value_date
            # The details mark_invoice_as_paid() added, also when the ledger
            # has been corrected too
            ledger = Ledger.objects.get(pk=self.initial["ledger"])
            invoice.payment_notice = invoice.payment_notice.replace(
                f"{local_date_format(self.initial['value_date'])}, {ledger.name},",
                f"{local_date_format(instance.value_date)}, {instance.ledger.name},",
            )
            invoice.save()
        return instance


class AccountStatementUploadForm(Form):
    ledger = CreditEntry._meta.get_field("ledger").formfield(widget=forms.RadioSelect)
    statement = forms.FileField(label=_("Account statement"))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ledger"].queryset = queryset = Ledger.objects.filter(
            is_active=True, parser__in=Ledger.PARSERS
        )
        if len(ledgers := list(queryset)) == 1:
            self.fields["ledger"].initial = ledgers[0].pk

    def clean(self):
        data = super().clean()
        if data.get("statement") and data.get("ledger"):
            try:
                self.statement_list = data["ledger"].parse_fn(data["statement"].read())
                # Values which can't be stored; negative amounts can
                for entry in self.statement_list:
                    CreditEntry(**entry | {"total": abs(entry["total"])}).clean_fields(
                        exclude=["ledger", "invoice"]
                    )
                messages.info(
                    self.request,
                    _("Found {count} credit entries.").format(
                        count=len(self.statement_list)
                    ),
                )

            except Exception as exc:
                raise forms.ValidationError(
                    _(
                        "Error while parsing the statement."
                        " Did you upload a valid CSV file? (Technical error: %s)"
                    )
                    % exc
                ) from exc

            reference_numbers = [
                entry["reference_number"] for entry in self.statement_list
            ]

            # Reference numbers are unique across ledgers
            elsewhere = (
                CreditEntry.objects
                .filter(reference_number__in=reference_numbers)
                .exclude(ledger=data["ledger"])
                .select_related("ledger")
            )
            if elsewhere:
                raise forms.ValidationError(
                    ngettext(
                        "%(count)s credit entry of this statement already"
                        " exists in %(ledgers)s. Delete it there first if it"
                        " was uploaded to the wrong ledger.",
                        "%(count)s credit entries of this statement already"
                        " exist in %(ledgers)s. Delete them there first if they"
                        " were uploaded to the wrong ledger.",
                        len(elsewhere),
                    )
                    % {
                        "count": len(elsewhere),
                        "ledgers": ", ".join(
                            sorted({str(entry.ledger) for entry in elsewhere})
                        ),
                    }
                )

            if (
                reference_numbers
                and not CreditEntry.objects.filter(
                    ledger=data["ledger"], reference_number__in=reference_numbers
                ).exists()
            ):
                self.add_warning(
                    _(
                        "The uploaded list only contains new payments."
                        " This is somewhat surprising if you exported"
                        " the list from the correct bank account.",
                    ),
                    code="no-known-payments",
                )

        return data

    def save(self):
        created_entries = []
        ledger = self.cleaned_data["ledger"]

        for data in reversed(self.statement_list):  # From past to present
            reference_number = data.pop("reference_number")

            c, created = ledger.transactions.get_or_create(
                reference_number=reference_number, defaults=data
            )
            if created:
                created_entries.append(c)
        return created_entries


class AssignCreditEntriesForm(forms.Form):
    def __init__(self, *args, **kwargs):
        self.request = kwargs.pop("request")

        super().__init__(*args, **kwargs)

        self.entries = []
        for entry in CreditEntry.objects.reverse().filter(
            invoice__isnull=True, notes=""
        )[:20]:
            self.fields[f"entry_{entry.pk}_invoice"] = forms.TypedChoiceField(
                label=format_html(
                    '<a href="{}" target="_blank"'
                    ' rel="noopener noreferrer">{}, {}: {}</a>',
                    entry.get_absolute_url(),
                    entry.total,
                    local_date_format(entry.value_date),
                    entry.payment_notice,
                ),
                choices=[(None, "----------")]
                + [
                    (
                        invoice.id,
                        mark_safe(
                            " ".join((
                                format_html('<span title="{}">', invoice.description),
                                format_html(
                                    "<strong>{}</strong>"
                                    if re.search(
                                        r"\b" + invoice.code + r"\b",
                                        entry.payment_notice,
                                    )
                                    else "{}",
                                    invoice,
                                ),
                                invoice.status_badge,
                                "<br>",
                                format_html(
                                    "{}",
                                    invoice.contact.name_with_organization
                                    if invoice.contact
                                    else invoice.customer,
                                ),
                                "<br>",
                                format_html(
                                    "{} {}",
                                    _("invoiced on"),
                                    local_date_format(invoice.invoiced_on),
                                )
                                if invoice.invoiced_on
                                else gettext("NO DATE YET"),
                                "<br>",
                                total_incl_tax(invoice),
                                format_html(
                                    "<br><span style='color:darkred'>{}: {}</span>",
                                    _("third party costs"),
                                    currency(invoice.third_party_costs),
                                )
                                if invoice.third_party_costs
                                else "",
                                "</span>",
                            ))
                        ),
                    )
                    for invoice in payable_invoices()
                    # Invoices have at most one credit entry
                    .filter(total=entry.total, creditentry__isnull=True)
                    .select_related(
                        "contact__organization", "customer", "owned_by", "project"
                    )[:100]
                ],
                coerce=int,
                required=False,
                widget=forms.RadioSelect,
            )

            self.fields[f"entry_{entry.pk}_notes"] = forms.CharField(
                widget=Textarea({"rows": 1}), label=_("notes"), required=False
            )

            self.entries.append((
                entry,
                f"entry_{entry.pk}_invoice",
                f"entry_{entry.pk}_notes",
            ))

    def clean(self):
        data = super().clean()
        seen_ids = set()
        for entry, invoice_field, _notes_field in self.entries:
            if invoice_id := data.get(invoice_field):
                if entry.value_date > dt.date.today():
                    self.add_error(invoice_field, FUTURE_PAYMENT)
                if invoice_id in seen_ids:
                    self.add_error(
                        invoice_field,
                        _(
                            "This invoice has already been assigned to a previous credit entry in this form."
                        ),
                    )
                seen_ids.add(invoice_id)
        return data

    def assigned_meanwhile(self):
        """Whether an invoice was chosen for an entry which isn't unassigned
        anymore (someone else assigned it since the form was loaded); the
        choice is dropped, the other assignment stays"""
        return any(
            re.fullmatch(r"entry_\d+_invoice", key) and value and key not in self.fields
            for key, value in self.data.items()
        )

    def save(self):
        for entry, invoice_field, notes_field in self.entries:
            entry.invoice_id = self.cleaned_data.get(invoice_field) or None
            entry.notes = self.cleaned_data.get(notes_field, "")
            entry.save()
            entry.mark_invoice_as_paid()


class ExportDebtorsForm(Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["year"] = forms.IntegerField(
            label=_("year"),
            initial=dt.date.today().year,
            min_value=1900,
            max_value=2999,
        )
        self.fields["archive"] = forms.DateField(
            label=_("Archive invoices up to"),
            widget=DateInput,
            required=False,
            validators=[validate_date],
        )

    def clean_archive(self):
        # Freezes the periods which have been exported, not the future
        if (archive := self.cleaned_data.get("archive")) and archive > dt.date.today():
            raise forms.ValidationError(_("The archive date can't be after today."))
        return archive
