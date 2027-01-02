import copy
import datetime as dt
import io
from collections import defaultdict
from decimal import Decimal
from itertools import chain

from authlib.email import render_to_mail
from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db.models import Q
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join, mark_safe
from django.utils.text import capfirst
from django.utils.translation import (
    gettext,
    gettext_lazy as _,
    ngettext,
    override,
    pgettext_lazy,
)
from django_fast_export.csv import StreamingCSVResponse

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.audit.models import LoggedAction
from workbench.contacts.forms import PostalAddressSelectionForm
from workbench.contacts.models import Organization, Person
from workbench.credit_control.models import CreditEntry
from workbench.hosting.models import Site
from workbench.invoices import sending
from workbench.invoices.models import (
    Invoice,
    RecurringInvoice,
    Service,
    line_description,
)
from workbench.logbook.models import HOURS_FOR_INVOICING, LoggedCost, LoggedHours
from workbench.offers.models import Offer
from workbench.projects.models import (
    BUDGET_TRANSFERRED,
    BudgetTransfer,
    budget_available,
)
from workbench.reporting.models import FreezeDate
from workbench.reporting.utils import accepted_offers_by_project, sum_by, sum_of
from workbench.services.models import ServiceType
from workbench.tools.documents import document_response, render_invoices
from workbench.tools.formats import (
    Z1,
    Z2,
    currency,
    hours,
    local_date_format,
    round_5cents,
)
from workbench.tools.forms import (
    Autocomplete,
    DateInput,
    Form,
    LoadedStateField,
    ModelForm,
    MultipleEmailField,
    SuggestionsInput,
    Textarea,
    add_prefix,
    percentage_input,
    warn_about_third_party_costs,
)
from workbench.tools.pdf import PDFDocument, pdf_response
from workbench.tools.validation import in_days


class InvoiceSearchForm(Form):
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
            ("open", _("Open")),
            ("due", _("Due")),
            (_("Exact"), Invoice.STATUS_CHOICES),
            (
                _("Defined search"),
                [
                    ("overdue", _("Overdue (more than two weeks)")),
                    ("reminders-postponed", _("Reminders postponed")),
                    ("late-due-date", _("Due more than 31 days after invoice date")),
                    ("sent-dated-in-future", _("Sent with invoice date in the future")),
                    ("old-drafts", _("In preparation for more than 30 days")),
                    (
                        "down-payments-not-applied",
                        _("Down payments not applied (open projects)"),
                    ),
                ],
            ),
        ),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    org = forms.ModelChoiceField(
        queryset=Organization.objects.all(),
        required=False,
        widget=Autocomplete(model=Organization, include_archived=True),
        label="",
    )
    owned_by = forms.TypedChoiceField(
        coerce=int,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owned_by"].choices = User.objects.choices(
            collapse_inactive=True, myself=True
        )

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.search(data.get("q"))
        if data.get("s") == "open":
            queryset = queryset.open()
        elif data.get("s") == "due":
            queryset = queryset.due()
        elif data.get("s") == "overdue":
            queryset = queryset.overdue()
        elif data.get("s") == "reminders-postponed":
            queryset = queryset.reminders_postponed()
        elif data.get("s") == "late-due-date":
            queryset = queryset.late_due_date()
        elif data.get("s") == "sent-dated-in-future":
            queryset = queryset.sent_dated_in_future()
        elif data.get("s") == "old-drafts":
            queryset = queryset.old_drafts()
        elif data.get("s") == "down-payments-not-applied":
            queryset = queryset.down_payments_not_applied()
        elif data.get("s"):
            queryset = queryset.filter(status=data.get("s"))
        queryset = self.apply_renamed(queryset, "org", "customer")
        queryset = self.apply_owned_by(queryset)
        return queryset.select_related(
            "customer", "contact__organization", "owned_by", "project__owned_by"
        )

    def response(self, request, queryset):
        if request.GET.get("export") == "pdf":
            if not queryset.exists():
                messages.warning(request, _("No invoices found."))
                return HttpResponseRedirect("?error=1")

            count = queryset.count()
            if count > settings.BATCH_MAX_ITEMS:
                messages.error(
                    request, _("%s invoices in selection, that's too many.") % count
                )
                return HttpResponseRedirect("?error=1")

            if request.GET.get("renderer") == "weasyprint":
                return document_response(
                    render_invoices(queryset),
                    "invoices",
                    as_attachment=request.GET.get("disposition") == "attachment",
                )

            with pdf_response(
                "invoices",
                as_attachment=request.GET.get("disposition") == "attachment",
            ) as (pdf, response):
                for invoice in queryset:
                    pdf.init_invoice_letter()
                    pdf.process_invoice(invoice)
                    pdf.restart()
                pdf.generate()
            return response

        if request.GET.get("export") == "xlsx":
            # Without the search index
            fields = [f for f in queryset.model._meta.fields if f.name != "_fts"]

            def value(invoice, field):
                # Not the tax rate, it's a number
                if field.name in {"status", "type"}:
                    return invoice._get_FIELD_display(field)
                value = getattr(invoice, field.name)
                if isinstance(value, dt.datetime):
                    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M:%S")
                return value

            def generate():
                yield [
                    *(capfirst(str(field.verbose_name)) for field in fields),
                    capfirst(gettext("project")),
                    capfirst(gettext("owner")),
                    capfirst(gettext("type")),
                    capfirst(gettext("closed on")),
                ]
                yield from (
                    [
                        *(value(invoice, field) for field in fields),
                        invoice.project.title if invoice.project else None,
                        invoice.project.owned_by if invoice.project else None,
                        invoice.project.get_type_display() if invoice.project else None,
                        invoice.project.closed_on if invoice.project else None,
                    ]
                    for invoice in queryset
                )

            response = StreamingCSVResponse(generate(), filename="invoices.csv")
            # Excel recognizes UTF-8 by the byte order mark
            response.streaming_content = chain(["\ufeff"], response.streaming_content)
            return response
        return None


def warn_about_postponed_reminders(form, postpone):
    if postpone and postpone > in_days(Invoice.UNEXPECTED_POSTPONE_REMINDERS_DAYS):
        form.add_warning(
            _(
                "You are postponing reminders until %(date)s, which is more"
                " than %(days)s days from now. Are you sure?"
            )
            % {
                "date": local_date_format(postpone),
                "days": Invoice.UNEXPECTED_POSTPONE_REMINDERS_DAYS,
            },
            code="postpone-reminders-far-out",
        )


def warn_about_tax_rate(form, data):
    if (
        data.get("liable_to_vat")
        and (tax_rate := data.get("tax_rate"))
        and (service_period_until := data.get("service_period_until"))
    ):
        if service_period_until >= dt.date(2024, 1, 1) and tax_rate == Decimal("7.70"):
            form.add_warning(
                _(
                    "Are you sure the tax rate is correct? The service period extends into 2024 but you have selected the old tax rate."
                ),
                code="tax-rate",
            )
        if service_period_until < dt.date(2024, 1, 1) and tax_rate == Decimal("8.10"):
            form.add_warning(
                _(
                    "Are you sure the tax rate is correct? The service period ends before 2024 but you have selected the new tax rate."
                ),
                code="tax-rate",
            )


def warn_about_future_invoice_date(form, data):
    if (
        (invoiced_on := data.get("invoiced_on"))
        and invoiced_on > in_days(90)
        and (not form.instance.pk or "invoiced_on" in form.changed_data)
    ):
        form.add_warning(
            _("Attention! The invoice date is more than three months in the future!"),
            code="invoiced-in-future",
        )


def warn_about_late_due_date(form, data):
    """Warns about invoices due long after the invoice date when dates change"""
    if (
        not (invoiced_on := data.get("invoiced_on"))
        or not (due_on := data.get("due_on"))
        or (form.instance.pk and not {"invoiced_on", "due_on"} & set(form.changed_data))
    ):
        return

    _warn_about_due_days(form, (due_on - invoiced_on).days)


def _warn_about_due_days(form, days):
    if days > Invoice.UNEXPECTED_DUE_DAYS:
        form.add_warning(
            _("The invoice is due %(days)s days after the invoice date. Are you sure?")
            % {"days": days},
            code="due-long-after-invoice-date",
        )


@add_prefix("modal")
class PostponeRemindersForm(ModelForm):
    """Postpones the reminders of a sent invoice without the validation of
    the whole invoice"""

    class Meta:
        model = Invoice
        fields = ["postpone_reminders_until"]

    def clean(self):
        data = super().clean()
        if self.instance._orig_status != Invoice.SENT:
            raise forms.ValidationError(
                _("Reminders can only be postponed for sent invoices.")
            )
        warn_about_postponed_reminders(self, data.get("postpone_reminders_until"))
        return data


NEGATIVE_TOTAL = _(
    "The total of the invoice is negative, it can't be sent. Change its lines,"
    " its discount or the down payments it deducts, or create a credit."
)


def negative_total(invoice, *, down_payment_total=None):
    """Invoices in preparation may be negative (work in progress), sent
    ones not, except credits; ``down_payment_total`` replaces the stored one
    (down payments selected in the same request)"""
    invoice = copy.copy(invoice)
    if down_payment_total is not None:
        invoice.down_payment_total = down_payment_total
    invoice._calculate_total()
    return invoice.type != Invoice.CREDIT and invoice.total_excl_tax < 0


@add_prefix("modal")
class SendInvoiceForm(ModelForm):
    """Releases an invoice in preparation: mails it with the PDF to the
    customer and marks it as sent, invoiced today and due on the invoice's due
    date (invoices of recurring invoices keep the dates of their period)"""

    # Without due date, like the invoice form (frontend/invoices.js)
    DUE_DAYS = 14
    # The proposed text states the total of when the dialog has been opened
    warn_if_changed_since_loaded = True

    class Meta:
        model = Invoice
        fields = ["invoiced_on", "due_on"]
        widgets = {"invoiced_on": DateInput, "due_on": DateInput}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        emails = sending.suggested_emails(self.instance)
        # Invoices of recurring invoices propose their recipient, subject and
        # text (e.g. after sending them automatically failed)
        mail = (
            sending.automatic_mail(self.instance.recurring_invoice, self.instance)
            if self.instance.recurring_invoice
            else None
        )
        self.fields["email"] = forms.EmailField(
            label=_("recipient"),
            initial=mail["to"] if mail else emails[0] if emails else "",
            widget=SuggestionsInput(emails),
            help_text=_("The owner of the invoice gets a copy and the replies."),
        )
        self.fields["cc"] = MultipleEmailField(
            label=_("Cc"),
            required=False,
            widget=SuggestionsInput(emails, multiple=True),
            help_text=_("Further recipients, separated by commas."),
        )
        self.fields["invoiced_on"].required = True
        self.fields["due_on"].required = True
        # Invoices of recurring invoices keep the dates of their period, like
        # those sent automatically
        if not (self.instance.recurring_invoice and self.instance.invoiced_on):
            self.initial["invoiced_on"] = dt.date.today()
            self.initial["due_on"] = self._proposed_due_date()
        subject, body = (
            (mail["subject"], mail["body"])
            if mail
            else sending.proposal(self.instance, self.fields["email"].initial)
        )
        # Show the values instead of the placeholders; the due date in the
        # text follows the field (restateDate() in frontend/invoices.js finds
        # it by the text before the placeholder)
        proposed = copy.copy(self.instance)
        proposed.due_on = self.initial["due_on"]
        template = sending.fill(body, proposed, keep=["{due_on}"])
        subject, body = (sending.fill(text, proposed) for text in (subject, body))
        self.fields["subject"] = forms.CharField(
            label=_("subject"), initial=subject, max_length=200
        )
        self.fields["body"] = forms.CharField(
            label=_("text"),
            initial=body,
            widget=Textarea({"rows": 12, "data-template": template}),
        )
        self.order_fields(["email", "cc", "invoiced_on", "due_on", "subject", "body"])

    def _proposed_due_date(self):
        """The invoice's due date. Invoices dated earlier are dated today: if
        less than the usual days would remain, their terms start today too"""
        today = dt.date.today()
        due_on = self.instance.due_on
        invoiced_on = self.instance.invoiced_on
        if due_on and (
            (invoiced_on and invoiced_on >= today) or due_on >= in_days(self.DUE_DAYS)
        ):
            return due_on
        days = self.instance.due_days
        return in_days(self.DUE_DAYS if days is None else days)

    def clean(self):
        data = super().clean()
        if "cc" in data:
            to = (data.get("email") or "").lower()
            data["cc"] = [email for email in data["cc"] if email.lower() != to]
        if self.instance._orig_status != Invoice.IN_PREPARATION:
            raise forms.ValidationError(_("Only invoices in preparation can be sent."))
        if negative_total(self.instance):
            raise forms.ValidationError(NEGATIVE_TOTAL)
        if error := budget_transferred_error(self.instance, status=Invoice.SENT):
            raise forms.ValidationError(error)
        # The service period of services invoices is only known after they
        # have been created
        warn_about_tax_rate(
            self,
            {
                field: getattr(self.instance, field)
                for field in ["liable_to_vat", "tax_rate", "service_period_until"]
            },
        )
        if (
            self.instance.type in {Invoice.FIXED, Invoice.SERVICES}
            and self.instance.project_id
            # Without any applied, all of them stay unapplied, like in
            # InvoiceForm.clean()
            and not Invoice.objects.filter(
                down_payment_applied_to=self.instance
            ).exists()
            and (
                not_applied := Invoice.objects
                .invoiced()
                .filter(
                    project=self.instance.project_id,
                    type=Invoice.DOWN_PAYMENT,
                    down_payment_applied_to__isnull=True,
                )
                .order_by("_code")
            )
        ):
            self.add_warning(
                _(
                    "Down payments of this project haven't been applied to any"
                    " invoice: %(invoices)s. Are you sure you don't want to"
                    " deduct them from this invoice?"
                )
                % {"invoices": ", ".join(invoice.code for invoice in not_applied)},
                code="down-payments-not-applied",
            )
        if (
            (invoiced_on := data.get("invoiced_on"))
            and (freeze := FreezeDate.objects.up_to())
            and invoiced_on <= freeze
        ):
            self.add_error(
                "invoiced_on",
                _(
                    "Cannot create an invoice with a date of {} or earlier anymore."
                ).format(local_date_format(freeze)),
            )
        elif invoiced_on and invoiced_on < in_days(-3):
            self.add_warning(
                _("The invoice date is in the past (%s). Are you sure?")
                % local_date_format(invoiced_on),
                code="invoiced-in-past",
            )
        elif invoiced_on and invoiced_on > in_days(90):
            self.add_warning(
                _(
                    "Attention! The invoice date is more than three months in the future!"
                ),
                code="invoiced-in-future",
            )
        if invoiced_on and (due_on := data.get("due_on")):
            days = (due_on - invoiced_on).days
            if days < 0:
                self.add_error("due_on", _("Due date has to be after invoice date."))
            # The dialog proposes dates itself, so unchanged fields don't mean
            # that somebody confirmed them: compare with the invoice's terms
            elif days > (self.instance.due_days or 0):
                _warn_about_due_days(self, days)
        return data

    def save(self):
        data = self.cleaned_data
        sending.send(
            self.instance,
            to=data["email"],
            cc=data["cc"],
            subject=data["subject"],
            body=data["body"],
            save=super().save,
        )
        return self.instance


def budget_transferred_error(invoice, *, status=None, down_payment_total=None):
    """Budget transferred away from the project stays covered by what has
    been invoiced (cancelling, credits, lower amounts); ``status`` and
    ``down_payment_total`` are the values the invoice is going to have"""
    project = invoice.project
    if not (
        project
        and invoice.pk
        and BudgetTransfer.objects.filter(from_project=project).exists()
    ):
        return None
    invoice = copy.copy(invoice)
    if status is not None:
        invoice.status = status
    if down_payment_total is not None:
        invoice.down_payment_total = down_payment_total
    invoice._calculate_total()
    after = budget_available(project, without_invoice=invoice.pk) + (
        invoice.total_excl_tax if invoice.status in Invoice.INVOICED_STATUSES else Z2
    )
    if after < 0 and after < budget_available(project):
        return BUDGET_TRANSFERRED % {"project": project}
    return None


def cancel_with_payment_warning(form, invoice):
    """Warning (``has-payment``) when cancelling an invoice with an assigned
    payment"""
    if CreditEntry.objects.filter(invoice=invoice).exists():
        form.add_warning(
            _(
                "A payment has been assigned to this invoice, it stays assigned"
                " to the cancelled invoice unless it's removed. Are you sure?"
            ),
            code="has-payment",
        )


@add_prefix("modal")
class SettleInvoiceForm(ModelForm):
    """Marks a sent invoice as paid or cancelled with only the fields which
    are needed (the invoice form works too)"""

    class Meta:
        model = Invoice
        fields = ["status", "closed_on", "payment_notice"]
        widgets = {
            "status": forms.RadioSelect,
            "payment_notice": Textarea({"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["status"].choices = [
            row
            for row in Invoice.STATUS_CHOICES
            if row[0] in {Invoice.PAID, Invoice.CANCELED}
        ]
        if (status := self.request.GET.get("status", "")).isdecimal():
            self.initial["status"] = int(status)
        elif self.instance.status not in {Invoice.PAID, Invoice.CANCELED}:
            self.initial["status"] = Invoice.PAID
        self.initial["closed_on"] = self.instance.closed_on or dt.date.today()

    def clean(self):
        data = super().clean()
        if self.instance._orig_status != Invoice.SENT:
            raise forms.ValidationError(_("Only sent invoices can be settled here."))
        if not data.get("closed_on"):
            data["closed_on"] = dt.date.today()
        if data.get("status") == Invoice.CANCELED:
            cancel_with_payment_warning(self, self.instance)
        if (status := data.get("status")) and (
            error := budget_transferred_error(self.instance, status=status)
        ):
            self.add_error("status", error)
        if data.get("status") == Invoice.PAID and data["closed_on"] < in_days(-180):
            self.add_warning(
                _(
                    "You are setting the payment date to a value over 6 months ago. Are you sure?"
                ),
                code="paid-in-past",
            )
        if data.get("status") == Invoice.CANCELED and (
            final := self.instance.down_payment_applied_to
        ):
            # Like the invoice form: the final invoice deducts it
            if final.status > Invoice.IN_PREPARATION:
                self.add_error(
                    "status",
                    format_html(
                        "{} {}",
                        _(
                            "This down payment has been applied to an invoice,"
                            " cancel that invoice first:"
                        ),
                        final,
                    ),
                )
        return data

    def save(self):
        instance = super().save(commit=False)
        save_with_final_invoice(instance)
        return instance


def save_with_final_invoice(instance):
    """Saves the invoice and, for down payments, the final invoice deducting
    it: down payments which aren't sent or paid anymore are released

    Only final invoices in preparation follow, the forms' clean() doesn't
    allow changing down payments applied to invoices which have been sent"""
    if final := instance.down_payment_applied_to:
        if instance.status in {Invoice.IN_PREPARATION, Invoice.CANCELED}:
            instance.down_payment_applied_to = None
        instance.save()
        final.down_payment_total = sum(
            (invoice.total_excl_tax for invoice in final.down_payment_invoices.all()),
            Z2,
        )
        final.save()
    else:
        instance.save()


def amount_help_text(invoice):
    """The accepted offers, what has been invoiced so far and percentages of
    the accepted offers for down payments and fixed amount invoices

    Invoiced so far is the work invoiced (subtotal minus discount) minus
    credits, like in the reports; down payments are listed separately: the
    final invoice deducts the ones it applies from its subtotal, the rest
    mustn't deduct them a second time"""
    project = invoice.project
    accepted = accepted_offers_by_project([project.pk])
    if project.pk not in accepted:
        return None
    accepted = accepted[project.pk]
    total = accepted["total"]
    excl_third_party_costs = total - accepted["third_party_costs"]

    # Invoices in preparation haven't been invoiced yet, they're listed
    # separately
    others = project.invoices.exclude(status=Invoice.CANCELED)
    if invoice.pk:
        others = others.exclude(pk=invoice.pk)

    def amount(invoices):
        return sum(
            (
                row.subtotal - row.discount
                for row in invoices.filter(
                    type__in=[Invoice.FIXED, Invoice.SERVICES, Invoice.CREDIT]
                )
            ),
            Z2,
        ) + sum(
            (row.total_excl_tax for row in invoices.filter(type=Invoice.DOWN_PAYMENT)),
            Z2,
        )

    invoices = others.filter(status__in=Invoice.INVOICED_STATUSES)
    invoiced = amount(invoices.exclude(type=Invoice.DOWN_PAYMENT))
    down_payments = list(invoices.filter(type=Invoice.DOWN_PAYMENT))
    in_preparation = amount(others.filter(status=Invoice.IN_PREPARATION))

    facts = [
        format_html(
            _("Accepted offers: {total} (without third party costs: {excl})."),
            total=currency(total),
            excl=currency(excl_third_party_costs),
        )
        if accepted["third_party_costs"]
        else format_html(_("Accepted offers: {total}."), total=currency(total))
    ]
    if down_payments:
        facts.append(
            format_html(
                _(
                    "Invoiced so far: {invoiced}, down payments: {down_payments}"
                    " (not applied yet: {not_applied})."
                ),
                invoiced=currency(invoiced),
                down_payments=currency(
                    sum((row.total_excl_tax for row in down_payments), Z2)
                ),
                not_applied=currency(
                    sum(
                        (
                            row.total_excl_tax
                            for row in down_payments
                            if not row.down_payment_applied_to_id
                        ),
                        Z2,
                    )
                ),
            )
        )
    else:
        facts.append(
            format_html(_("Invoiced so far: {invoiced}."), invoiced=currency(invoiced))
        )
    if in_preparation:
        facts.append(
            format_html(
                _("Invoices in preparation: {amount}."),
                amount=currency(in_preparation),
            )
        )
    if invoice.type == Invoice.FIXED and (rest := total - invoiced) > 0:
        facts.append(
            format_html(
                '<a href="#" data-field-value="{}">{}</a>.',
                rest,
                format_html(_("Fill in the rest: {rest}"), rest=currency(rest)),
            )
        )

    bases = [(pgettext_lazy("percentage of", "accepted offers"), total)]
    if accepted["third_party_costs"]:
        bases.append((
            pgettext_lazy("percentage of", "accepted offers without third party costs"),
            excl_third_party_costs,
        ))
    facts.append(
        format_html(
            _("Use {percentages} or {percentage}."),
            percentages=format_html_join(
                ", ",
                '<a href="#" data-field-value="{}">{}%</a>',
                (
                    (round_5cents(total / 100 * percentage), percentage)
                    for percentage in (50, 100)
                ),
            ),
            percentage=percentage_input("#id_subtotal", bases),
        )
    )
    return format_html_join(" ", "{}", ((fact,) for fact in facts))


def discount_help(invoice):
    """The discounts of the project's offers, what the invoices gave so far
    and helpers filling in the remaining discount or a percentage of the
    services excl. third party costs of this invoice

    Only facts and helpers: which invoice carries how much of the offers'
    discounts doesn't matter, the total does. Invoices created on the
    project start without discount."""
    offers = list(
        invoice.project.offers
        .filter(status__in=[Offer.IN_PREPARATION, Offer.OFFERED, Offer.ACCEPTED])
        .exclude(discount=0)
        .prefetch_related("services")
    )
    if not offers:
        return None

    percentages = []
    facts = []
    for offer in offers:
        base = offer.service_cost_excl_third_party_costs
        percentage = (
            (offer.discount / base * 100).quantize(Decimal("0.0")) if base else None
        )
        # Offers in preparation are only an information, they haven't
        # promised the customer anything yet
        if (
            percentage
            and percentage not in percentages
            and offer.status != Offer.IN_PREPARATION
        ):
            percentages.append(percentage)
        facts.append(
            format_html(
                _("Offer {offer}{not_accepted}: discount {discount}{percentage}."),
                offer=f"{offer.code} {offer.title}",
                not_accepted={
                    Offer.ACCEPTED: "",
                    Offer.OFFERED: format_html(" ({})", _("not accepted yet")),
                    Offer.IN_PREPARATION: format_html(" ({})", _("in preparation")),
                }[offer.status],
                discount=currency(offer.discount),
                percentage=format_html(
                    " ({})",
                    _("{percentage}% of the services excl. third party costs").format(
                        percentage=percentage
                    ),
                )
                if percentage is not None
                else "",
            )
        )

    granted = sum(
        (offer.discount for offer in offers if offer.status == Offer.ACCEPTED), Z2
    )
    # The final invoice deducts down payments after their discount, the
    # customer doesn't get it
    invoices = invoice.project.invoices.exclude(status=Invoice.CANCELED).exclude(
        type=Invoice.DOWN_PAYMENT
    )
    if invoice.pk:
        invoices = invoices.exclude(pk=invoice.pk)
    # Invoices in preparation haven't been sent yet, they're listed
    # separately
    given = sum_of(
        invoices.filter(status__in=Invoice.INVOICED_STATUSES), field="discount"
    )
    in_preparation = sum_of(
        invoices.filter(status=Invoice.IN_PREPARATION), field="discount"
    )
    facts.append(
        format_html(
            _(
                "The accepted offers granted discounts of {granted}, the"
                " invoices so far gave {given}, invoices in preparation"
                " {in_preparation}."
            ),
            granted=currency(granted),
            given=currency(given),
            in_preparation=currency(in_preparation),
        )
        if in_preparation
        else format_html(
            _(
                "The accepted offers granted discounts of {granted}, the"
                " invoices so far gave {given}."
            ),
            granted=currency(granted),
            given=currency(given),
        )
    )

    links = []
    if (remaining := granted - given) > 0:
        links.append(
            format_html(
                '<a href="#" data-field-value="{}" data-field-target="#id_discount">'
                "{}</a>",
                remaining,
                format_html(
                    _("Remaining discount: {remaining}"), remaining=currency(remaining)
                ),
            )
        )
    links.extend(
        format_html(
            '<a href="#" data-percentage-value="{}" data-percentage-for="#id_discount">'
            "{}%</a>",
            percentage,
            percentage,
        )
        for percentage in percentages
    )
    base = (
        sum(
            (
                line.service_cost_excl_third_party_costs
                for line in invoice.services.all()
            ),
            Z2,
        )
        if invoice.pk
        else Z2
    )
    percentage = percentage_input(
        "#id_discount",
        [(_("the services excl. third party costs of this invoice"), base)],
    )
    facts.append(
        format_html(
            _("Use {links} or {percentage}."),
            links=format_html_join(", ", "{}", ((link,) for link in links)),
            percentage=percentage,
        )
        if links
        else format_html(_("Use {percentage}."), percentage=percentage)
    )
    return format_html_join(mark_safe("<br>"), "{}", ((fact,) for fact in facts))


class InvoiceForm(PostalAddressSelectionForm):
    user_fields = default_to_current_user = ("owned_by",)
    warn_if_changed_since_loaded = True
    # Set when sending reminders
    loaded_state_exclude = PostalAddressSelectionForm.loaded_state_exclude | {
        "last_reminded_on"
    }

    class Meta:
        model = Invoice
        fields = (
            "contact",
            "customer",
            "invoiced_on",
            "due_on",
            "title",
            "description",
            "service_period_from",
            "service_period_until",
            "owned_by",
            "status",
            "closed_on",
            "payment_notice",
            "postal_address",
            "type",
            "subtotal",
            "third_party_costs",
            "discount",
            "liable_to_vat",
            "tax_rate",
            "show_service_details",
        )
        widgets = {
            "customer": Autocomplete(model=Organization),
            "contact": Autocomplete(model=Person, params={"only_employees": "on"}),
            "status": forms.RadioSelect,
            "description": Textarea,
            "payment_notice": Textarea({"rows": 2}),
            "postal_address": Textarea,
            "type": forms.RadioSelect,
            "tax_rate": forms.RadioSelect,
        }

    def __init__(self, *args, **kwargs):  # noqa: C901
        instance = kwargs["instance"]
        if instance.type == instance.CREDIT:
            kwargs.setdefault("initial", {})["subtotal"] = -instance.subtotal

        super().__init__(*args, **kwargs)

        self.fields["type"].choices = Invoice.TYPE_CHOICES
        self.fields["type"].disabled = True

        if self.instance.project:
            self.fields["customer"].disabled = True
            self.fields["customer"].help_text = _("Determined by project.")

        if self.instance.type == self.instance.DOWN_PAYMENT:
            self.fields["subtotal"].label = _("Down payment")
            self.fields.pop("service_period_from")
            self.fields.pop("service_period_until")

        if self.instance.type == self.instance.CREDIT:
            self.fields["subtotal"].label = _("Credit")
            self.fields.pop("service_period_from")
            self.fields.pop("service_period_until")
            self.fields.pop("third_party_costs")
            self.fields.pop("discount")

        if self.instance.type == self.instance.SERVICES:
            self.fields["subtotal"].disabled = True
            self.fields["third_party_costs"].disabled = True
            self.fields["subtotal"].help_text = _("Calculated from invoice services.")
            self.fields["third_party_costs"].help_text = _(
                "Calculated from invoice services."
            )

        else:
            self.fields.pop("show_service_details")

        if (
            self.instance.type not in {Invoice.DOWN_PAYMENT, Invoice.CREDIT}
            and self.instance.project_id
            # Cancelling released the down payments, the invoice keeps
            # deducting them (it can't be reopened)
            and self.instance._orig_status != Invoice.CANCELED
        ):
            eligible_down_payment_invoices = Invoice.objects.invoiced().filter(
                Q(project=self.instance.project),
                Q(type=Invoice.DOWN_PAYMENT),
                Q(down_payment_applied_to__isnull=True)
                | Q(down_payment_applied_to=self.instance.pk),
            )
            if eligible_down_payment_invoices:
                self.fields["apply_down_payment"] = forms.ModelMultipleChoiceField(
                    label=_("Apply down payment invoices"),
                    queryset=eligible_down_payment_invoices,
                    widget=forms.CheckboxSelectMultiple,
                    required=False,
                    initial=Invoice.objects.filter(
                        down_payment_applied_to=self.instance
                    ).values_list("id", flat=True)
                    if self.instance.pk
                    else [],
                )
                self.fields["apply_down_payment"].choices = [
                    (
                        invoice.id,
                        format_html(
                            "{}<br/>{}, {}",
                            invoice.__html__(),
                            invoice.pretty_total_excl,
                            invoice.pretty_status,
                        ),
                    )
                    for invoice in eligible_down_payment_invoices
                ]

        if (
            self.instance.type in {Invoice.DOWN_PAYMENT, Invoice.FIXED}
            and self.instance.project_id
            and not self.instance.is_freezed
            and (help_text := amount_help_text(self.instance))
        ):
            self.fields["subtotal"].help_text = help_text

        self.discount_help = None
        if (
            self.instance.type == Invoice.SERVICES
            and self.instance.project_id
            and not self.instance.is_freezed
            and (help_text := discount_help(self.instance))
        ):
            self.discount_help = self.fields["discount"].help_text = help_text

        self.order_fields(
            field
            for field in list(self.fields)
            if field
            not in {
                "subtotal",
                "discount",
                "apply_down_payment",
                "liable_to_vat",
                "tax_rate",
                "show_service_details",
            }
        )

        self.add_postal_address_selection_if_empty(
            person=self.instance.contact,
            organization=self.instance.customer,
            for_billing=True,
        )

        if self.instance.is_freezed:
            if self.request.method == "GET":
                messages.warning(
                    self.request,
                    _(
                        "This invoice is freezed, only a small subset of fields are editable."
                    ),
                )

            for field in list(self.fields):
                if field not in {
                    "contact",
                    "customer",
                    "title",
                    "description",
                    "owned_by",
                    "postal_address",
                    "type",
                    "third_party_costs",
                    "status",
                    "payment_notice",
                }:
                    self.fields[field].disabled = True

            if self.instance.status == Invoice.SENT:
                self.fields["status"].choices = [
                    row
                    for row in Invoice.STATUS_CHOICES
                    if row[0] in {Invoice.SENT, Invoice.PAID, Invoice.CANCELED}
                ]
                self.fields["closed_on"].disabled = False
            elif (
                self.instance.status == Invoice.PAID
                and not CreditEntry.objects.filter(invoice=self.instance).exists()
            ):
                # E.g. the payment had been assigned to the wrong invoice
                self.fields["status"].choices = [
                    row
                    for row in Invoice.STATUS_CHOICES
                    if row[0] in {Invoice.SENT, Invoice.PAID}
                ]
            else:
                self.fields.pop("status", None)
                self.fields.pop("closed_on", None)
                self.fields.pop("payment_notice", None)

    def _is_status_unexpected(self, to_status):
        from_status = self.instance._orig_status

        if from_status == to_status:
            return False
        return bool(from_status > to_status or from_status >= Invoice.PAID)

    def _post_clean(self):
        super()._post_clean()
        # The form shows credits positive, the checks need their real sign
        # (save() negates them again from the cleaned data)
        if self.instance.type == Invoice.CREDIT and "subtotal" in self.cleaned_data:
            self.instance.subtotal = -self.cleaned_data["subtotal"]
        # Sending needs the instance with the form's values (the total)
        # Down payments are applied when saving, like save() does
        down_payment_total = (
            sum(
                (
                    invoice.total_excl_tax
                    for invoice in self.cleaned_data.get("apply_down_payment") or ()
                ),
                Z2,
            )
            if "apply_down_payment" in self.cleaned_data
            else Z2
        )
        if error := budget_transferred_error(
            self.instance, down_payment_total=down_payment_total
        ):
            self.add_error(None, error)
        if self.instance.status not in {
            Invoice.SENT,
            Invoice.PAID,
        } or not negative_total(self.instance, down_payment_total=down_payment_total):
            return
        if self.instance._orig_status == Invoice.IN_PREPARATION:
            # Sending it
            self.add_error("status", NEGATIVE_TOTAL)
        elif not (
            self.instance.pk
            and Invoice.objects
            .filter(pk=self.instance.pk, total_excl_tax__lt=0)
            .exclude(type=Invoice.CREDIT)
            .exists()
        ):
            # Sent invoices don't become negative either; those which are
            # already stay editable
            self.add_error(None, NEGATIVE_TOTAL)

    def clean(self):  # noqa: C901
        data = super().clean()
        s_dict = dict(Invoice.STATUS_CHOICES)

        if (subtotal := data.get("subtotal")) and subtotal < 0:
            self.add_error(
                "subtotal",
                _(
                    "A negative subtotal is almost certainly an error. Did you want to create a credit?"
                ),
            )
        # Lines of services invoices are created when saving
        subtotal = (
            self.services_subtotal()
            if self.instance.type == Invoice.SERVICES
            else data.get("subtotal")
        )
        if (
            subtotal is not None
            and (discount := data.get("discount"))
            and discount > subtotal
        ):
            self.add_error("discount", _("The discount is larger than the subtotal."))

        if (
            (
                "invoiced_on" in self.changed_data
                or (
                    "status" in self.changed_data
                    and self.instance._orig_status < self.instance.SENT
                )
            )
            and (invoiced_on := data.get("invoiced_on"))
            and (freeze := FreezeDate.objects.up_to())
            and invoiced_on <= freeze
        ):
            self.add_error(
                "invoiced_on",
                _(
                    "Cannot create an invoice with a date of {} or earlier anymore."
                ).format(local_date_format(freeze)),
            )

        # Handing invoices over to someone else (e.g. when people leave) is
        # uncontroversial
        if self.instance.status > self.instance.IN_PREPARATION and (
            changed := [
                field
                for field in self.changed_data
                if field
                not in {
                    "owned_by",
                    "status",
                    "closed_on",
                    "payment_notice",
                    "third_party_costs",
                }
            ]
        ):
            self.add_warning(
                _(
                    "You are attempting to change %(fields)s."
                    " I am trying to prevent unintentional changes."
                    " Are you sure?"
                )
                % {
                    "fields": ", ".join(
                        "'%s'" % self.fields[field].label for field in changed
                    )
                },
                code="maybe-unintentional-invoice-change",
            )

        # Freezed invoices to not have an editable status field.
        has_status = "status" in data

        if has_status and self._is_status_unexpected(data["status"]):
            self.add_warning(
                _("Moving status from '%(from)s' to '%(to)s'. Are you sure?")
                % {
                    "from": s_dict[self.instance._orig_status],
                    "to": s_dict[data["status"]],
                },
                code="status-unexpected",
            )

        if (
            has_status
            and self.instance._orig_status == Invoice.IN_PREPARATION
            and data["status"] > Invoice.IN_PREPARATION
            and data.get("invoiced_on")
            and data["invoiced_on"] < in_days(-3)
        ):
            self.add_warning(
                _(
                    "Moving status from '%(from)s' to '%(to)s' with an"
                    " invoice date in the past (%(date)s)."
                    " This may be correct but maybe it's not what you want."
                )
                % {
                    "from": s_dict[Invoice.IN_PREPARATION],
                    "to": s_dict[data["status"]],
                    "date": local_date_format(data["invoiced_on"]),
                },
                code="invoiced-in-past",
            )

        warn_about_future_invoice_date(self, data)
        warn_about_late_due_date(self, data)

        if (
            has_status
            and self.instance._orig_status < Invoice.PAID
            and data["status"] == Invoice.PAID
            and (closed_on := data.get("closed_on"))
            and closed_on < in_days(-180)
        ):
            self.add_warning(
                _(
                    "You are setting the payment date to a value over 6 months ago. Are you sure?"
                ),
                code="paid-in-past",
            )

        if (
            has_status
            and data["status"] >= Invoice.PAID
            # Invalid dates are missing
            and "closed_on" in data
            and not data["closed_on"]
        ):
            data["closed_on"] = dt.date.today()

        if has_status and self.instance.closed_on and data["status"] < Invoice.PAID:
            if self.should_ignore_warnings("status-change-but-already-closed"):
                data["closed_on"] = None
            else:
                self.add_warning(
                    _(
                        "You are attempting to set status to '%(to)s',"
                        " but the invoice has already been closed on %(closed)s."
                        " Are you sure?"
                    )
                    % {
                        "to": s_dict[data["status"]],
                        "closed": local_date_format(self.instance.closed_on),
                    },
                    code="status-change-but-already-closed",
                )

        if (
            has_status
            and self.instance._orig_status == Invoice.PAID
            and data["status"] != Invoice.PAID
            and CreditEntry.objects.filter(invoice=self.instance).exists()
        ):
            self.add_warning(
                _(
                    "A payment has been assigned to this invoice. Unless the"
                    " payment is removed from the invoice, it will be"
                    " overdue and get reminders although it has been paid."
                    " Are you sure?"
                ),
                code="has-payment",
            )
        elif (
            has_status
            and data["status"] == Invoice.CANCELED
            and self.instance._orig_status != Invoice.CANCELED
        ):
            cancel_with_payment_warning(self, self.instance)

        warn_about_tax_rate(self, data)
        # Those of services invoices are the sum of their lines
        if self.instance.type != Invoice.SERVICES:
            warn_about_third_party_costs(self, data, "subtotal")

        if (
            has_status
            and self.instance._orig_status == Invoice.IN_PREPARATION
            and data["status"] == Invoice.CANCELED
        ):
            # They would count as cancelled in the key data
            self.add_error(
                "status",
                _("Invoices which haven't been sent are deleted, not cancelled."),
            )

        if (
            "apply_down_payment" in self.changed_data
            and self.instance._orig_status in {Invoice.SENT, Invoice.PAID}
            and data.get("status", self.instance._orig_status)
            in {Invoice.SENT, Invoice.PAID, Invoice.CANCELED}
        ):
            # The total the customer has received stays, like the down
            # payments' side refuses changing them. Cancelling releases them
            # (Invoice.save()) but the invoice keeps deducting them
            self.add_error(
                "apply_down_payment",
                _(
                    "The down payments of a sent invoice can only change when"
                    " it is back in preparation."
                ),
            )

        if (
            final := self.instance.down_payment_applied_to
        ) and final.status > Invoice.IN_PREPARATION:
            # The final invoice deducts the down payment, it can neither be
            # cancelled nor change its amount (final invoices in preparation
            # follow, see save())
            fields = {"subtotal", "discount"} & set(self.changed_data)
            if has_status and data["status"] in {
                Invoice.IN_PREPARATION,
                Invoice.CANCELED,
            }:
                fields.add("status")
            for field in sorted(fields):
                self.add_error(
                    field,
                    format_html(
                        "{} {}",
                        _(
                            "This down payment has been applied to an invoice,"
                            " cancel that invoice first:"
                        ),
                        final,
                    ),
                )

        if (
            "status" in data
            and self.instance._orig_status == Invoice.CANCELED
            and data["status"] != Invoice.CANCELED
            and self.instance.down_payment_total
        ):
            self.add_error(
                "status",
                _(
                    "The down payments of this invoice have been released when"
                    " it was cancelled, create a new invoice instead."
                ),
            )

        if (
            "status" in data
            and self.instance._orig_status == Invoice.CANCELED
            and data["status"] != Invoice.CANCELED
            and self.instance.type == Invoice.SERVICES
            and self.instance.services.exists()
        ):
            # Which entries were released can't be told anymore
            self.add_error(
                "status",
                _(
                    "The logged hours and costs of this invoice have been"
                    " released when it was cancelled, create a new invoice"
                    " instead."
                ),
            )

        if down_payments := data.get("apply_down_payment"):
            subtotal = (
                data.get("subtotal")
                if self.instance.type == Invoice.FIXED
                else self.services_subtotal()
            )
            down_payment_total = sum(
                (invoice.total_excl_tax for invoice in down_payments), Z2
            )
            if (
                subtotal is not None
                and subtotal - (data.get("discount") or Z2) < down_payment_total
            ):
                self.add_warning(
                    _(
                        "The down payments (%(down_payments)s) exceed this"
                        " invoice, its total would be negative."
                    )
                    % {"down_payments": currency(down_payment_total)},
                    code="down-payments-exceed-total",
                )

        elif (
            "apply_down_payment" in data
            # Sent invoices keep their down payments (see above)
            and self.instance._orig_status == Invoice.IN_PREPARATION
            # Not on every change of a draft: when creating it, unticking
            # them or sending it
            and (
                not self.instance.pk
                or "apply_down_payment" in self.changed_data
                or data.get("status") in {Invoice.SENT, Invoice.PAID}
            )
            # Without any ticked, all of them stay (or become) unapplied
            and (
                not_applied := self.fields["apply_down_payment"].queryset.order_by(
                    "_code"
                )
            )
        ):
            # Like when closing the project, down payments are easily
            # forgotten
            self.add_warning(
                _(
                    "Down payments of this project haven't been applied to any"
                    " invoice: %(invoices)s. Are you sure you don't want to"
                    " deduct them from this invoice?"
                )
                % {"invoices": ", ".join(invoice.code for invoice in not_applied)},
                code="down-payments-not-applied",
            )

        return data

    def services_subtotal(self):
        """The subtotal of the lines, unknown before they are created"""
        return self.instance.subtotal if self.instance.pk else None

    def save(self):
        instance = super().save(commit=False)

        if instance.type in {instance.FIXED, instance.DOWN_PAYMENT}:
            instance.subtotal = self.cleaned_data["subtotal"]

        elif instance.type == instance.CREDIT:
            instance.subtotal = -self.cleaned_data["subtotal"]

        if self.instance._orig_status == Invoice.CANCELED:
            pass

        elif "apply_down_payment" not in self.cleaned_data:
            # No down payments can be applied (anymore), release those which
            # aren't sent or paid anymore
            if instance.pk:
                instance.down_payment_invoices.update(down_payment_applied_to=None)
            instance.down_payment_total = Z2

        else:
            if not instance.pk:
                instance.save()

            instance.down_payment_invoices.set(
                self.cleaned_data.get("apply_down_payment")
            )
            instance.down_payment_total = sum(
                (
                    invoice.total_excl_tax
                    for invoice in self.cleaned_data.get("apply_down_payment")
                ),
                Z2,
            )

        save_with_final_invoice(instance)
        return instance


def _liable_to_vat_like_accepted_offers(project):
    """Like the project's accepted offers if they all agree, else liable"""
    flags = set(project.offers.accepted().values_list("liable_to_vat", flat=True))
    return flags.pop() if len(flags) == 1 else True


class CreateProjectInvoiceForm(InvoiceForm):
    def __init__(self, *args, **kwargs):
        self.project = kwargs.pop("project")
        type = kwargs["request"].GET.get("type")
        # Invoices for one offer (from the offer's menu) start with its title,
        # description and services
        self.offer = None
        if (
            type == Invoice.SERVICES
            and (offer := kwargs["request"].GET.get("offer", "")).isascii()
            and offer.isdigit()
        ):
            self.offer = self.project.offers.filter(pk=offer).first()
        kwargs["instance"] = Invoice(
            customer=self.project.customer,
            contact=self.project.contact,
            project=self.project,
            # Both titles, people remove what doesn't fit
            title=f"{self.project.title} - {self.offer.title}"
            if self.offer
            else self.project.title,
            description=(self.offer.description if self.offer else "")
            or self.project.description,
            type=type,
            third_party_costs=Z2
            if type in {Invoice.SERVICES, Invoice.CREDIT}
            else None,
            # E.g. foreign customers
            liable_to_vat=self.offer.liable_to_vat
            if self.offer
            else _liable_to_vat_like_accepted_offers(self.project),
            # The offer's discount until an invoice of its services carries
            # a discount, not again when invoicing the surplus; partial
            # invoices without discount don't count
            discount=self.offer.discount
            if self.offer
            and not Invoice.objects
            .filter(services__project_service__offer=self.offer)
            .exclude(status=Invoice.CANCELED)
            .exclude(discount=0)
            .exists()
            else Z2,
        )

        super().__init__(*args, **kwargs)

        # Hide those fields when creating invoices
        self.fields["status"].disabled = True
        self.fields["closed_on"].disabled = True

        invoice_type = self.request.GET.get("type")
        self.fields["type"].initial = self.instance.type = invoice_type

        if invoice_type == "services":
            self.add_services_field()
            self.fields.pop("service_period_from")
            self.fields.pop("service_period_until")

        if self.request.method == "GET" and (
            warnings := self.project.create_invoice_warnings(invoice_type)
        ):
            for _code, warning in warnings:
                messages.warning(self.request, warning)

    # Fields of each service, named "<field>_<service ID>"
    SERVICE_ROW_FIELDS = [
        "source",
        "title",
        "description",
        "effort_type",
        "effort_hours",
        "effort_rate",
        "cost",
        "disable_logging",
    ]

    def add_services_field(self):  # noqa: C901
        # Not sent by the API, which loads nothing
        self.fields["loaded_at"] = LoadedStateField(
            initial=lambda: timezone.now().isoformat()
        )
        # Invoicing as offered links the logged entries too, up to the cutoff
        # date like invoicing the logbook
        self.fields["logbook_cutoff_date"] = forms.DateField(
            widget=DateInput,
            required=False,
            label=_("Logbook cutoff date"),
            help_text=_(
                "Only include logbook entries up to this date, later ones"
                " stay for the next invoice. The amounts shown below may be"
                " too high if using this."
            ),
        )

        def logged(row):
            if row["service"].effort_rate is None and row["not_archived_logged_hours"]:
                return format_html(
                    '{} <small class="bg-warning px-1">{}</small>',
                    currency(row["not_archived"]),
                    _("%s logged but no hourly rate defined.")
                    % hours(row["not_archived_logged_hours"]),
                )
            if row["not_archived_logged_hours"]:
                return format_html(
                    "{} ({})",
                    currency(row["not_archived"]),
                    hours(row["not_archived_logged_hours"]),
                )
            return currency(row["not_archived"])

        # Services which have been invoiced, with the total and the invoices
        invoiced = {}
        invoiced_totals = defaultdict(lambda: Z2)
        invoiced_on = defaultdict(dict)
        for line in (
            Service.objects
            .filter(project_service__project=self.project)
            .exclude(invoice__status=Invoice.CANCELED)
            .select_related("invoice__project")
            .order_by("invoice___code", "position")
        ):
            id = line.project_service_id
            invoiced[id] = True
            invoiced_totals[id] += line.service_cost
            invoiced_on[id][line.invoice.pk] = line.invoice
        # All logged work, valued like the logbook is invoiced
        logged_for_invoicing = sum_by(
            LoggedHours.objects.filter(service__project=self.project),
            key="service",
            field=HOURS_FOR_INVOICING,
            default=Z1,
        )

        # Like create_services_from_logbook(), the third party costs of the
        # logged costs which haven't been invoiced yet
        logged_third_party_costs = sum_by(
            LoggedCost.objects.filter(
                service__project=self.project,
                archived_at__isnull=True,
                third_party_costs__isnull=False,
            ),
            key="service",
            field="third_party_costs",
            default=Z2,
        )

        def has_open_entries(row):
            return bool(row["not_archived"] or row["not_archived_logged_hours"])

        # Offers which haven't been sent haven't been offered; offers put
        # back into preparation for editing keep their offered on date
        in_preparation = set(
            self.project.offers.filter(
                status=Offer.IN_PREPARATION, offered_on__isnull=True
            ).values_list("id", flat=True)
        )

        def not_invoiced_offer(service):
            """Something offered (sent and not declined, or budgeted without
            offer or in a service group) which hasn't been invoiced yet"""
            return bool(
                service.id not in invoiced
                and not service.is_declined
                and service.offer_id not in in_preparation
                and (service.effort_hours or service.cost)
            )

        # Services without offer release accepted budget retainers, the
        # retainer's services invoice that budget as offered
        releases_retainer = self.project.offers.filter(
            is_budget_retainer=True, status=Offer.ACCEPTED
        ).exists()

        def default_source(service):
            """Services which have been invoiced are invoiced as logged (after
            invoicing the offer everything logged afterwards is the surplus),
            others as offered if something has been offered (sent and not
            declined, or budgeted without offer), except for services
            releasing a budget retainer"""
            if not_invoiced_offer(service) and not (
                releases_retainer and not service.offer_id
            ):
                return Invoice.OFFER
            return Invoice.LOGBOOK

        choices = []
        selected = []
        self.service_groups = []
        # Offers for the filter above the form, which preselects their services
        self.offer_filter = []
        # All services are rendered, those without anything to invoice (and
        # those of other offers if invoicing an offer) are hidden until wanted
        self.has_hidden_services = False
        for offer, offer_data in self.project.grouped_services["offers"]:
            rows = offer_data["services"]
            # All offers with services; selecting one without anything to
            # invoice preselects nothing
            if offer and rows:
                self.offer_filter.append((offer, offer == self.offer))
            if not rows:
                continue
            visible = {
                row["service"].id
                for row in rows
                if (not self.offer or offer == self.offer)
                and (has_open_entries(row) or not_invoiced_offer(row["service"]))
            }
            if self.offer and offer == self.offer:
                # Optional services haven't been ordered, unless work has
                # been logged on them
                selected = [
                    row["service"].id
                    for row in rows
                    if has_open_entries(row)
                    or (
                        not_invoiced_offer(row["service"])
                        and not row["service"].is_optional
                    )
                ]

            choices.append((
                str(offer or _("Not offered yet")),
                [(row["service"].id, row["service"].title) for row in rows],
            ))
            group = {
                "offer": offer,
                "rows": [],
                "hidden": not visible,
            }
            self.has_hidden_services |= len(visible) < len(rows)
            self.service_groups.append(group)
            for row in rows:
                service = row["service"]
                # Invoicing what hasn't been offered as offered would archive
                # the logged work without invoicing it
                sources = [
                    *(
                        [
                            (
                                Invoice.OFFER,
                                format_html(
                                    "{}: {}",
                                    _("as offered"),
                                    currency(service.service_cost),
                                ),
                            )
                        ]
                        if service.effort_hours or service.cost
                        else []
                    ),
                    (
                        Invoice.LOGBOOK,
                        format_html("{}: {}", _("as logged"), logged(row)),
                    ),
                ]
                self.fields[f"source_{service.id}"] = forms.ChoiceField(
                    label=_("invoicing"),
                    choices=sources,
                    initial=default_source(service),
                    widget=forms.RadioSelect,
                    required=False,
                )
                self.fields[f"disable_logging_{service.id}"] = forms.BooleanField(
                    label=_("disable logging"),
                    required=False,
                )
                # What the sources would invoice, the form starts with the
                # default source's
                presets = {
                    Invoice.OFFER: {
                        "hours": service.effort_hours or Z1,
                        "cost": service.cost or Z2,
                        "third_party_costs": service.third_party_costs or Z2,
                    },
                    Invoice.LOGBOOK: {
                        "hours": row["not_archived_logged_hours"] or Z1,
                        "cost": row["not_archived_logged_cost"] or Z2,
                        "third_party_costs": logged_third_party_costs[service.id],
                    },
                }
                preset = presets[default_source(service)]
                # The line's texts and amounts, empty fields are taken from
                # the service and the source
                for field, initial in [
                    ("title", service.title),
                    ("description", line_description(service)),
                    ("effort_type", service.effort_type),
                    ("effort_hours", preset["hours"]),
                    ("effort_rate", service.effort_rate),
                    ("cost", preset["cost"]),
                ]:
                    self.fields[f"{field}_{service.id}"] = Service._meta.get_field(
                        field
                    ).formfield(
                        required=False,
                        initial=initial,
                        # Discounts reduce totals, not negative lines
                        **(
                            {"min_value": 0}
                            if field in {"effort_hours", "effort_rate", "cost"}
                            else {}
                        ),
                    )
                # Logged work of another kind than offered isn't invoiced as
                # offered, which may be intentional (e.g. a freelancer
                # instead of own work, or the other way round)
                offer_hints = []
                if service.effort_hours or service.cost:
                    if service.is_optional:
                        offer_hints.append(
                            _(
                                "Optional service: the customer may not have"
                                " ordered it, it isn't in the offer's total."
                            )
                        )
                    if row["not_archived_logged_cost"] and not service.cost:
                        offer_hints.append(
                            _("Logged costs of %s aren't invoiced as offered.")
                            % currency(row["not_archived_logged_cost"])
                        )
                    if row["not_archived_logged_hours"] and not service.effort_hours:
                        offer_hints.append(
                            _("Logged hours (%s) aren't invoiced as offered.")
                            % hours(row["not_archived_logged_hours"])
                        )
                group["rows"].append({
                    "service": service,
                    # A total of 0 writes off what could be invoiced
                    "something_to_invoice": has_open_entries(row)
                    or bool(service.effort_hours or service.cost),
                    "offer_hints": offer_hints,
                    "hidden": service.id not in visible,
                    "logged_hours": row["logged_hours"],
                    "logged": logged_for_invoicing[service.id]
                    * (service.effort_rate or Z2)
                    + row["logged_cost"],
                    "invoiced": invoiced_totals[service.id]
                    if service.id in invoiced
                    else None,
                    "invoices": list(invoiced_on[service.id].values()),
                    "presets": presets,
                    **{
                        field: f"{field}_{service.id}"
                        for field in self.SERVICE_ROW_FIELDS
                    },
                })

        self.fields["selected_services"] = forms.TypedMultipleChoiceField(
            choices=choices,
            coerce=int,
            initial=selected,
            label=_("services"),
            widget=forms.CheckboxSelectMultiple,
        )
        self.service_fields = [
            "selected_services",
            "loaded_at",
            *(
                row[field]
                for group in self.service_groups
                for row in group["rows"]
                for field in self.SERVICE_ROW_FIELDS
            ),
        ]
        # The template renders them as a table with the totals, the
        # computed subtotal and third party costs aren't shown
        self.service_fields_exclude = ",".join([
            *self.service_fields,
            "subtotal",
            "third_party_costs",
            "discount",
            "apply_down_payment",
        ])
        self.down_payments = []
        if "apply_down_payment" in self.fields:
            invoices = {
                invoice.id: invoice
                for invoice in self.fields["apply_down_payment"].queryset
            }
            self.down_payments = [
                (checkbox, invoices[checkbox.data["value"]])
                for checkbox in self["apply_down_payment"]
            ]
        currency_code = {"currency": settings.WORKBENCH.CURRENCY}
        self.total_titles = {
            "total": _("Total %(currency)s") % currency_code,
            "total_incl_tax": _("Total %(currency)s incl. tax") % currency_code,
        }
        checkboxes = {
            widget.data["value"]: widget for widget in self["selected_services"]
        }
        for group in self.service_groups:
            for row in group["rows"]:
                row["selected"] = checkboxes[row["service"].id]
                for field in self.SERVICE_ROW_FIELDS:
                    row[field] = self[row[field]]
                # Selected services and those with errors stay visible, e.g.
                # after validation errors
                if row["selected"].data["selected"] or any(
                    row[field].errors for field in self.SERVICE_ROW_FIELDS
                ):
                    row["hidden"] = group["hidden"] = False
                row["options"] = [
                    (radio, row["presets"][radio.data["value"]])
                    for radio in row["source"]
                ]

    def loaded_at(self):
        """When the form has been loaded: logbook entries logged afterwards
        aren't invoiced (they weren't shown)"""
        try:
            value = dt.datetime.fromisoformat(self.cleaned_data.get("loaded_at") or "")
        except ValueError:
            return None
        return value if timezone.is_aware(value) else None

    # Per service fields given explicitly (the API), they override the
    # source also when they equal its amounts
    explicit_lines = frozenset()

    def shown_amounts(self, service, source, *, logbook_cutoff_date=None):
        """The hours and costs of the source when the form has been loaded
        (up to the logbook cutoff date, if given)"""
        if source == Invoice.OFFER:
            return {"hours": service.effort_hours or Z1, "cost": service.cost or Z2}
        hours = service.loggedhours.filter(archived_at__isnull=True)
        costs = service.loggedcosts.filter(archived_at__isnull=True)
        if loaded_at := self.loaded_at():
            hours = hours.filter(created_at__lte=loaded_at)
            costs = costs.filter(created_at__lte=loaded_at)
        if logbook_cutoff_date:
            hours = hours.filter(rendered_on__lte=logbook_cutoff_date)
            costs = costs.filter(rendered_on__lte=logbook_cutoff_date)
        return {
            "hours": sum_of(hours, field=HOURS_FOR_INVOICING, default=Z1),
            "cost": sum_of(costs, field="cost"),
        }

    def line_overrides(self, service, source):
        """What has been changed in the line of a service: an empty
        description stays empty (e.g. without the external reference), other
        empty fields fall back to the service. Hours and costs are overrides
        if they differ from the source's shown in the form, otherwise the
        source's apply (e.g. the logbook cutoff date)"""
        shown = self.shown_amounts(service, source)
        overrides = {}
        for field in [
            "title",
            "description",
            "effort_type",
            "effort_hours",
            "effort_rate",
            "cost",
        ]:
            value = self.cleaned_data.get(f"{field}_{service.id}")
            if value is None or (
                isinstance(value, str) and not value and field != "description"
            ):
                continue
            if f"{field}_{service.id}" not in self.explicit_lines and (
                (field == "effort_hours" and value == shown["hours"])
                or (field == "cost" and value == shown["cost"])
            ):
                continue
            overrides[field] = value
        return overrides

    def services_subtotal(self):
        """The subtotal of the lines to be created: unchanged hours and costs
        are the source's, up to the logbook cutoff date (``line_overrides()``)"""
        if self.request.GET.get("type") != Invoice.SERVICES:
            return super().services_subtotal()
        sources = self.service_sources()
        cutoff = self.cleaned_data.get("logbook_cutoff_date")
        subtotal = Z2
        for service in self.project.services.filter(id__in=sources):
            source = sources[service.id]
            shown = self.shown_amounts(service, source)
            invoiced = self.shown_amounts(service, source, logbook_cutoff_date=cutoff)
            data = {
                field: self.cleaned_data.get(f"{field}_{service.id}")
                for field in ["effort_hours", "effort_rate", "cost"]
            }
            hours = (
                invoiced["hours"]
                if data["effort_hours"] in {None, shown["hours"]}
                and f"effort_hours_{service.id}" not in self.explicit_lines
                else data["effort_hours"]
            )
            rate = (
                data["effort_rate"]
                if data["effort_rate"] is not None
                else service.effort_rate
            )
            cost = (
                invoiced["cost"]
                if data["cost"] in {None, shown["cost"]}
                and f"cost_{service.id}" not in self.explicit_lines
                else data["cost"]
            )
            subtotal += hours * (rate or Z2) + cost
        return subtotal

    def service_sources(self):
        """The source of each selected service, the default if none was
        given"""
        return {
            id: self.cleaned_data.get(f"source_{id}")
            or self.fields[f"source_{id}"].initial
            for id in self.cleaned_data.get("selected_services") or ()
        }

    def clean(self):
        data = super().clean()
        # Shown as messages when opening the form too
        for code, warning in self.project.create_invoice_warnings(self.instance.type):
            self.add_warning(warning, code=code)
        if "selected_services" in data:
            sources = self.service_sources()
            # Hours logged without rate are written off at 0 (the form shows
            # them next to the service), those this invoice takes
            if without_rate := [
                service
                for service in self.project.services.filter(
                    id__in=[
                        id
                        for id, source in sources.items()
                        if source == Invoice.LOGBOOK
                        and data.get(f"effort_rate_{id}") is None
                    ],
                    effort_rate__isnull=True,
                )
                if self.shown_amounts(
                    service,
                    Invoice.LOGBOOK,
                    logbook_cutoff_date=data.get("logbook_cutoff_date"),
                )["hours"]
                > 0
            ]:
                self.add_warning(
                    _(
                        "Hours have been logged on services without hourly rate:"
                        " %(services)s. Invoicing them writes them off, set a"
                        " rate if they should be invoiced."
                    )
                    % {
                        "services": ", ".join(service.title for service in without_rate)
                    },
                    code="hours-without-rate",
                )
            # Invoicing new work from the logbook again is the normal case
            # (after invoicing the offer it's the surplus), invoicing the
            # offer again isn't
            if invoiced := (
                self.project.services.filter(
                    id__in=[
                        id for id, source in sources.items() if source == Invoice.OFFER
                    ],
                    invoice_services__invoice__status__in=[
                        Invoice.IN_PREPARATION,
                        Invoice.SENT,
                        Invoice.PAID,
                    ],
                ).distinct()
            ):
                self.add_warning(
                    _(
                        "Some services have been invoiced already: %(services)s."
                        " Make sure the same work isn't invoiced twice."
                    )
                    % {"services": ", ".join(service.title for service in invoiced)},
                    code="services-invoiced-already",
                )
            if changed := self.logbook_changed_since_loaded(sources):
                self.add_warning(
                    _(
                        "Logged hours or costs of %(services)s have been changed"
                        " since you opened the form, e.g. by someone else. The"
                        " invoice would show the amounts of then but link the"
                        " entries as they are now. Open the form again."
                    )
                    % {"services": ", ".join(service.title for service in changed)},
                    code="logbook-changed",
                )
        return data

    def logbook_changed_since_loaded(self, sources):
        """Services whose entries have been changed, deleted or moved onto
        them since the form has been loaded (``created_before`` only leaves
        out new entries)"""
        if not sources or not (loaded_at := self.loaded_at()):
            return []
        ids = [str(id) for id in sources]
        actions = LoggedAction.objects.filter(
            Q(action="D")
            | Q(
                action="U",
                changed_fields__has_any_keys=[
                    "hours",
                    "hours_for_invoicing",
                    "cost",
                    "service_id",
                    "rendered_on",
                    "archived_at",
                ],
            ),
            table_name__in=[LoggedHours._meta.db_table, LoggedCost._meta.db_table],
            created_at__gt=loaded_at,
        ).filter(
            Q(row_data__service_id__in=ids) | Q(changed_fields__service_id__in=ids)
        )
        changed = {
            int(service_id)
            for action in actions
            for service_id in (
                action.row_data.get("service_id"),
                (action.changed_fields or {}).get("service_id"),
            )
            if service_id in ids
        }
        return list(self.project.services.filter(id__in=changed))

    def save(self):
        if self.request.GET.get("type") == "services":
            instance = super().save()
            sources = self.service_sources()
            services = self.project.services.filter(id__in=sources).select_related(
                "offer"
            )
            instance.create_services(
                services,
                sources=sources,
                logbook_cutoff_date=self.cleaned_data.get("logbook_cutoff_date"),
                overrides={
                    service.id: self.line_overrides(service, sources[service.id])
                    for service in services
                },
                created_before=self.loaded_at(),
            )
            services.filter(
                id__in=[
                    id
                    for id in sources
                    if self.cleaned_data.get(f"disable_logging_{id}")
                ]
            ).update(allow_logging=False)

        else:
            instance = super().save()

        return instance


class CreatePersonInvoiceForm(PostalAddressSelectionForm):
    user_fields = default_to_current_user = ("owned_by",)
    type = forms.ChoiceField(
        label=_("type"),
        choices=Invoice.TYPE_CHOICES,
        initial=Invoice.FIXED,
        disabled=True,
        widget=forms.RadioSelect,
        help_text=_("Other invoice types must be created directly on a project."),
    )

    class Meta:
        model = Invoice
        fields = (
            "contact",
            "customer",
            "invoiced_on",
            "due_on",
            "title",
            "description",
            "service_period_from",
            "service_period_until",
            "owned_by",
            "postal_address",
            "subtotal",
            "third_party_costs",
            "discount",
            "liable_to_vat",
            "tax_rate",
        )
        widgets = {
            "customer": Autocomplete(model=Organization),
            "contact": Autocomplete(model=Person, params={"only_employees": "on"}),
            "description": Textarea,
            "postal_address": Textarea,
            "tax_rate": forms.RadioSelect,
        }

    def __init__(self, *args, **kwargs):
        request = kwargs["request"]
        initial = kwargs.setdefault("initial", {})
        initial.update(
            {"subtotal": None, "third_party_costs": None}  # Invalid -- force input.
        )

        contact = None
        customer = None
        self.pre_form = False

        if pk := request.GET.get("contact"):
            try:
                contact = Person.objects.get(pk=pk)
            except Person.DoesNotExist, TypeError, ValueError:
                self.pre_form = True
            else:
                initial.update({"customer": contact.organization, "contact": contact})

        elif pk := request.GET.get("customer"):
            try:
                customer = Organization.objects.get(pk=pk)
            except Organization.DoesNotExist, TypeError, ValueError:
                self.pre_form = True
            else:
                initial.update({"customer": customer})

        else:
            self.pre_form = True

        super().__init__(*args, **kwargs)

        self.instance.type = Invoice.FIXED

        if self.pre_form:
            for field in list(self.fields):
                if field not in {"customer", "contact"}:
                    self.fields.pop(field)
        else:
            self.add_postal_address_selection_if_empty(
                person=contact, organization=customer, for_billing=True
            )

    def clean(self):
        data = super().clean()
        # Like InvoiceForm.clean(), these are fixed amount invoices
        if (subtotal := data.get("subtotal")) is not None:
            if subtotal < 0:
                self.add_error(
                    "subtotal",
                    _(
                        "A negative subtotal is almost certainly an error. Did you want to create a credit?"
                    ),
                )
            elif (discount := data.get("discount")) and discount > subtotal:
                self.add_error(
                    "discount", _("The discount is larger than the subtotal.")
                )
        if (
            (invoiced_on := data.get("invoiced_on"))
            and (freeze := FreezeDate.objects.up_to())
            and invoiced_on <= freeze
        ):
            self.add_error(
                "invoiced_on",
                _(
                    "Cannot create an invoice with a date of {} or earlier anymore."
                ).format(local_date_format(freeze)),
            )
        warn_about_tax_rate(self, data)
        warn_about_third_party_costs(self, data, "subtotal")
        warn_about_future_invoice_date(self, data)
        warn_about_late_due_date(self, data)
        return data


class InvoiceDeleteForm(ModelForm):
    class Meta:
        model = Invoice
        fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        assert self.instance.status <= self.instance.IN_PREPARATION, (
            "Trying to delete an invoice not in preparation"
        )
        if (
            LoggedHours.objects.filter(invoice_service__invoice=self.instance).exists()
            or LoggedCost.objects.filter(
                invoice_service__invoice=self.instance
            ).exists()
        ):
            self.add_warning(
                _(
                    "Logged services are linked with this invoice."
                    " They will be released when deleting this invoice."
                ),
                code="release-logged-services",
            )

        if self.instance.down_payment_invoices.exists():
            self.add_warning(
                _(
                    "Down payment invoices are subtracted from this invoice."
                    " Those down payments will be released when deleting this"
                    " invoice."
                ),
                code="release-down-payments",
            )

        sent = [
            str(status) for status in (Invoice.SENT, Invoice.PAID, Invoice.CANCELED)
        ]
        if (
            LoggedAction.objects
            .for_model(Invoice)
            .filter(row_data__id=str(self.instance.pk))
            .filter(Q(row_data__status__in=sent) | Q(changed_fields__status__in=sent))
            .exists()
        ):
            self.add_warning(
                _(
                    "This invoice has been sent before. Delete it only if the"
                    " customer hasn't received it, else cancel it."
                ),
                code="invoice-was-sent",
            )

        if self.instance.recurring_invoice:
            self.add_warning(
                _(
                    "This invoice has been created by the recurring invoice"
                    " %(recurring_invoice)s, its period won't be created again."
                )
                % {"recurring_invoice": self.instance.recurring_invoice},
                code="recurring-invoice-period",
            )
            project = self.instance.project
            if (
                self.instance.recurring_invoice.create_project
                and project
                and not project.closed_on
                and not project.invoices.exclude(pk=self.instance.pk).exists()
            ):
                self.add_warning(
                    _(
                        "The project %(project)s has been created for this"
                        " invoice and stays open without invoices. Close or"
                        " delete it afterwards."
                    )
                    % {"project": project},
                    code="recurring-invoice-project",
                )

        if self.instance.project and self.instance.project.closed_on:
            self.add_warning(
                _(
                    "The project has been closed, also if this invoice closed"
                    " it. Deleting the invoice doesn't reopen the project nor"
                    " its discarded offers."
                ),
                code="project-closed",
            )

    def delete(self):
        self.instance._unlink_logbook()
        self.instance._unlink_down_payments()
        self.instance.delete()


class ServiceForm(ModelForm):
    service_type = forms.ModelChoiceField(
        ServiceType.objects.all(),
        label=ServiceType._meta.verbose_name,
        required=False,
        help_text=_("Optional, but useful for quickly filling the fields below."),
    )

    class Meta:
        model = Service
        fields = [
            "title",
            "description",
            "effort_type",
            "effort_hours",
            "effort_rate",
            "cost",
            "third_party_costs",
        ]
        widgets = {"description": Textarea}

    def __init__(self, *args, **kwargs):
        self.invoice = kwargs.pop("invoice", None) or kwargs["instance"].invoice
        super().__init__(*args, **kwargs)
        self.instance.invoice = self.invoice
        # Discounts reduce totals, not negative lines
        for field in ["effort_hours", "effort_rate", "cost", "third_party_costs"]:
            self.fields[field].validators.append(MinValueValidator(0))
            self.fields[field].widget.attrs["min"] = 0

    def clean(self):
        data = super().clean()
        if self.invoice.type != Invoice.SERVICES:
            raise forms.ValidationError(_("Only services invoices have services."))
        # Updating and deleting is refused by Service.allow_update
        if self.invoice.status > Invoice.IN_PREPARATION:
            raise forms.ValidationError(
                _(
                    "Cannot modify a service bound to an invoice"
                    " which is not in preparation anymore."
                )
            )
        cost = data.get("cost") or Z2
        # Like when creating the invoice: a lowered cost contains at most
        # itself as third party costs, unless they are changed too
        if (
            "cost" in self.changed_data
            and "third_party_costs" not in self.changed_data
            and data.get("third_party_costs")
            and cost < (self.initial.get("cost") or Z2)
        ):
            data["third_party_costs"] = min(data["third_party_costs"], cost)
        # The cost may be empty
        warn_about_third_party_costs(self, data | {"cost": cost}, "cost")
        if data.get("effort_hours") and data.get("effort_rate"):
            cost += data["effort_hours"] * data["effort_rate"]
        subtotal = (
            self.invoice.subtotal
            - (self.instance.service_cost if self.instance.pk else Z2)
            + cost
        )
        if self.invoice.discount > subtotal:
            raise forms.ValidationError(
                _(
                    "The discount would be larger than the subtotal."
                    " Lower the discount first."
                )
            )
        return data


class RecurringInvoiceSearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    s = forms.ChoiceField(
        choices=(("all", _("All states")), ("", _("Open")), ("closed", _("Closed"))),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    org = forms.ModelChoiceField(
        queryset=Organization.objects.all(),
        required=False,
        widget=Autocomplete(model=Organization, include_archived=True),
        label="",
    )
    owned_by = forms.TypedChoiceField(
        coerce=int,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    new_invoices = forms.ChoiceField(
        choices=[
            ("", _("All ways of sending")),
            *RecurringInvoice.NEW_INVOICES_CHOICES,
        ],
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owned_by"].choices = User.objects.choices(
            collapse_inactive=True, myself=True
        )

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.search(data.get("q"))
        if not data.get("s"):
            queryset = queryset.open()
        elif data.get("s") == "closed":
            queryset = queryset.closed()
        if data.get("new_invoices"):
            queryset = queryset.filter(new_invoices=data["new_invoices"])
        queryset = self.apply_renamed(queryset, "org", "customer")
        queryset = self.apply_owned_by(queryset)
        return queryset.select_related("customer", "contact__organization", "owned_by")


# Fit everyone
NEUTRAL_GREETINGS = {
    "Guten Tag",
    "Grüezi",
    "Hallo",
    "Hallo zusammen",
    "Sehr geehrte Damen und Herren",
}


def normalized_text(value):
    """Browsers send CRLF, texts from the API have LF"""
    return "\n".join((value or "").splitlines()).strip()


def first_line(text):
    return normalized_text(text).partition("\n")[0].strip()


def recurring_mail_proposal(data, *, user):
    """The recipient (the first suggestion if ``data`` has none) and the
    proposed subject and text for a recurring invoice with the customer,
    contact, title and owner in ``data``; ``None`` without any address"""
    recurring_invoice = RecurringInvoice(
        customer=data["customer"],
        contact=data.get("contact"),
        title=data.get("title") or "",
        owned_by=data.get("owned_by") or user,
    )
    if not (send_to := data.get("send_to")):
        emails = sending.suggested_emails(recurring_invoice)
        if not emails:
            return None
        send_to = emails[0]
    return send_to, *sending.recurring_proposal(recurring_invoice, send_to)


def mail_to_copy(recurring_invoice):
    """The mail of a recurring invoice for its copy; what has only been
    proposed stays empty and is proposed again, the owner or the contact may
    be others"""
    fields = ["send_to", "mail_subject", "mail_body"]
    old = recurring_invoice
    old_email = next(iter(sending.suggested_emails(old)), "")
    proposed = [
        old_email,
        *sending.recurring_proposal(old, old.send_to or old_email),
    ]
    return {
        field: ""
        if normalized_text(getattr(old, field)) == normalized_text(value)
        else getattr(old, field)
        for field, value in zip(fields, proposed, strict=True)
    }


class RecurringMailProposalForm(Form):
    """The values of RecurringInvoiceForm its "Propose again" link sends"""

    customer = forms.ModelChoiceField(Organization.objects.all())
    contact = forms.ModelChoiceField(Person.objects.all(), required=False)
    owned_by = forms.ModelChoiceField(User.objects.all(), required=False)
    title = forms.CharField(required=False)
    send_to = forms.EmailField(required=False)


class RecurringInvoiceForm(PostalAddressSelectionForm):
    user_fields = default_to_current_user = ("owned_by",)

    class Meta:
        model = RecurringInvoice
        fields = (
            "contact",
            "customer",
            "title",
            "site",
            "description",
            "owned_by",
            "postal_address",
            "starts_on",
            "ends_on",
            "periodicity",
            "create_invoice_on_day",
            "next_period_starts_on",
            "subtotal",
            "third_party_costs",
            "discount",
            "liable_to_vat",
            "create_project",
            "new_invoices",
            "send_to",
            "mail_subject",
            "mail_body",
        )
        widgets = {
            "customer": Autocomplete(model=Organization),
            "contact": Autocomplete(model=Person, params={"only_employees": "on"}),
            "description": Textarea,
            "postal_address": Textarea,
            "periodicity": forms.RadioSelect,
            "new_invoices": forms.RadioSelect,
            "mail_body": Textarea({"rows": 12}),
        }

    def _in_use_again(self):
        """Recurring invoices running again use their customer and contact
        again"""
        ends_on = self.instance.ends_on
        return (
            not ends_on or ends_on >= dt.date.today()
        ) and RecurringInvoice.objects.closed().filter(pk=self.instance.pk).exists()

    def __init__(self, *args, given_fields=(), **kwargs):  # noqa: C901
        # Fields the API request names, unlike those which only keep the
        # values proposed by the form
        self.given_fields = frozenset(given_fields)
        instance = kwargs.get("instance")
        contact = None
        customer = None
        self.pre_form = False
        self.copied = None
        request = kwargs["request"]
        initial = kwargs.setdefault("initial", {})

        if pk := request.GET.get("copy"):
            try:
                invoice = RecurringInvoice.objects.get(pk=pk)
            except RecurringInvoice.DoesNotExist, TypeError, ValueError:
                pass
            else:
                initial.update({
                    "customer": invoice.customer_id,
                    "contact": invoice.contact_id,
                    "title": invoice.title,
                    "description": invoice.description,
                    # The owner may have left
                    "owned_by": invoice.owned_by_id
                    if invoice.owned_by.is_active
                    else request.user.pk,
                    "site": invoice.site_id,
                    "postal_address": invoice.postal_address,
                    "periodicity": invoice.periodicity,
                    "create_invoice_on_day": invoice.create_invoice_on_day,
                    "subtotal": invoice.subtotal,
                    "discount": invoice.discount,
                    "third_party_costs": invoice.third_party_costs,
                    "liable_to_vat": invoice.liable_to_vat,
                    "create_project": invoice.create_project,
                    "new_invoices": invoice.new_invoices,
                    **mail_to_copy(invoice),
                })
                self.copied = invoice

        elif pk := request.GET.get("site"):
            customer = self.initial_from_site(pk, initial)
            self.pre_form = customer is None

        elif pk := request.GET.get("contact"):
            try:
                contact = Person.objects.get(pk=pk)
            except Person.DoesNotExist, TypeError, ValueError:
                self.pre_form = True
            else:
                initial.update({"customer": contact.organization, "contact": contact})

        elif pk := request.GET.get("customer"):
            try:
                customer = Organization.objects.get(pk=pk)
            except Organization.DoesNotExist, TypeError, ValueError:
                self.pre_form = True
            else:
                initial.update({"customer": customer})

        elif not instance:
            self.pre_form = True

        if not self.pre_form and not instance:
            kwargs["instance"] = RecurringInvoice(subtotal=None, third_party_costs=None)

        super().__init__(*args, **kwargs)

        if self.pre_form:
            for field in list(self.fields):
                if field not in {"customer", "contact"}:
                    self.fields.pop(field)

        else:
            self.fields["periodicity"].choices = RecurringInvoice.PERIODICITY_CHOICES
            self.fields["create_invoice_on_day"].validators.extend([
                MinValueValidator(-1000),
                MaxValueValidator(1000),
            ])
            self.fields["next_period_starts_on"].disabled = True
            # The periods recur from the start date with the periodicity,
            # changing them would put the next periods out of step with the
            # invoiced ones
            if self.instance.next_period_starts_on:
                for field in ("starts_on", "periodicity"):
                    self.fields[field].disabled = True
                    self.fields[field].help_text = _(
                        "Cannot be changed anymore once invoices have been"
                        " created. End this recurring invoice and create a new"
                        " one instead."
                    )

            self.add_postal_address_selection_if_empty(
                person=self.instance.contact or contact,
                organization=customer,
                for_billing=True,
            )
            self.propose_mail()
            self.add_change_invoices_owner_field()

        self.limit_sites()

    def add_change_invoices_owner_field(self):
        """Invoices in preparation keep their owner when the recurring invoice
        is handed over, unless they're changed too"""
        self.invoices_in_preparation = (
            list(
                self.instance.invoices.filter(
                    status=Invoice.IN_PREPARATION, owned_by=self.instance.owned_by
                ).order_by("service_period_from")
            )
            if self.instance.pk
            else []
        )
        if self.invoices_in_preparation:
            # Required when changing the owner (see clean())
            self.fields["change_invoices_owner"] = forms.TypedChoiceField(
                label=_(
                    "Change the owner of the invoices in preparation too when"
                    " changing the owner?"
                ),
                choices=[
                    (1, _("Yes, change their owner")),
                    (0, _("No, they keep theirs")),
                ],
                coerce=int,
                empty_value=None,
                widget=forms.RadioSelect,
                required=False,
                help_text=", ".join(str(i) for i in self.invoices_in_preparation),
            )

    def _changes_owner(self):
        return "owned_by" in self.changed_data and bool(
            getattr(self, "invoices_in_preparation", None)
        )

    def save(self):
        instance = super().save()
        if self._changes_owner() and self.cleaned_data.get("change_invoices_owner"):
            for invoice in self.invoices_in_preparation:
                invoice.owned_by = instance.owned_by
                invoice.save(update_fields=["owned_by"])
        return instance

    def initial_from_site(self, pk, initial):
        """Customer, site and title for a new recurring invoice of a site,
        returns the customer"""
        try:
            site = Site.objects.select_related("customer").get(pk=pk)
        except Site.DoesNotExist, TypeError, ValueError:
            return None
        initial.update({"customer": site.customer, "site": site, "title": site.title})
        return site.customer

    def limit_sites(self):
        """Only the active sites of the customer (and the current site), and
        only with the hosting feature (not in the pre-form). The customer
        posted counts, it may change in the same post (clean() checks)"""
        if "site" not in self.fields:
            return
        if not self.request.user.features[FEATURES.HOSTING]:
            self.fields.pop("site")
            return
        customer_id = self.instance.customer_id or self.initial.get("customer")
        if (
            self.is_bound
            and (posted := str(self.data.get(self.add_prefix("customer")) or ""))
            and posted.isdecimal()
        ):
            customer_id = int(posted)
        self.fields["site"].queryset = Site.objects.filter(
            Q(is_archived=False, customer=customer_id) | Q(pk=self.instance.site_id)
        ).select_related("server")

    def propose_mail(self):
        """Suggests recipients and proposes the mail for sending by email
        once the recurring invoice has a customer"""
        if not self.instance.customer_id:
            return
        emails = sending.suggested_emails(self.instance)
        self.fields["send_to"].widget = SuggestionsInput(emails)
        # The saved mail stays when the contact's salutation or mode of
        # address changes, see recurring_invoice_mail_proposal()
        self.fields["mail_body"].help_text = format_html(
            '{} <a href="#" data-mail-proposal="{}">{}</a>',
            self.fields["mail_body"].help_text,
            reverse("invoices_recurringinvoice_mail_proposal"),
            _("Propose again"),
        )
        if emails and not self.instance.send_to:
            self.initial["send_to"] = emails[0]
        if not (self.instance.mail_subject and self.instance.mail_body):
            subject, body = sending.recurring_proposal(
                self.instance, self.initial.get("send_to") or self.instance.send_to
            )
            self.initial["mail_subject"] = self.instance.mail_subject or subject
            self.initial["mail_body"] = self.instance.mail_body or body

    def update_mail(self, data):
        """The mail follows the owner, the contact, the customer and the title
        as long as it's the proposal: it would be signed by the previous owner
        or go to the previous contact otherwise. Changed texts stay, with a
        warning if they name or greet the previous ones."""
        if not (self.instance.pk and data.get("customer")):
            return

        old = self.instance
        fields = ["send_to", "mail_subject", "mail_body"]
        old_email = next(iter(sending.suggested_emails(old)), "")
        old_to = old.send_to or old_email
        proposed = [old_email, *sending.recurring_proposal(old, old_to)]
        # These aren't replaced, also if they equal the proposal
        given = self.given_fields | {
            field
            for field in fields
            if normalized_text(data.get(field))
            != normalized_text(self.initial.get(field))
        }
        is_proposal = {
            field: field not in given
            and normalized_text(data.get(field)) == normalized_text(value)
            for field, value in zip(fields, proposed, strict=True)
        }
        moved = {"owned_by", "contact", "customer", "title"} & set(self.changed_data)
        new = None
        if moved:
            new = recurring_mail_proposal(
                data | ({"send_to": ""} if is_proposal["send_to"] else {}),
                user=self.request.user,
            )
            for field, value in zip(fields, new or ["", "", ""], strict=True):
                if is_proposal[field]:
                    data[field] = value
        if data.get("new_invoices") != RecurringInvoice.SEND:
            # Nobody configured a mail: sending proposes it again when it's
            # needed. The dialog for sending by hand shows the others.
            for field in fields:
                if is_proposal[field] and not getattr(old, field):
                    data[field] = ""
            return

        # Texts changed in the same step too, the signature is easily missed
        kept = {
            field: data.get(field) or "" for field in fields if not is_proposal[field]
        }
        if "send_to" in given:
            kept.pop("send_to", None)
        if outdated := self._outdated_in_mail(
            data, kept=kept, moved=moved, proposal=new[2] if new else ""
        ):
            self.add_mail_outdated_warning(outdated)

    def _outdated_in_mail(self, data, *, kept, moved, proposal):
        """What the texts and the recipient which stay (``kept``) contain of
        the values which changed (``moved``); ``proposal`` is the text for the
        new ones"""
        old = self.copied or self.instance
        text = "\n".join([kept.get("mail_subject", ""), kept.get("mail_body", "")])
        outdated = []
        for field, value in [
            ("owned_by", lambda obj: obj.get_full_name()),
            ("title", str),
        ]:
            before = value(getattr(old, field))
            after = value(data[field]) if data.get(field) else ""
            # Extended titles contain the previous one
            rest = text.replace(after, "") if after and after not in before else text
            if field in moved and before and before in rest:
                outdated.append(before)
        if moved & {"contact", "customer"}:
            # Greetings are written by hand too, the first line shows them
            greeting = first_line(kept.get("mail_body"))
            if (
                greeting
                and greeting == first_line(self.initial.get("mail_body"))
                and greeting != first_line(proposal)
                and greeting.rstrip(",.!") not in NEUTRAL_GREETINGS
            ):
                outdated.append(greeting)
            send_to = kept.get("send_to")
            if send_to and send_to in sending.suggested_emails(old):
                suggested = sending.suggested_emails(
                    RecurringInvoice(
                        customer=data["customer"], contact=data.get("contact")
                    )
                )
                if send_to not in suggested:
                    outdated.append(send_to)
        return outdated

    def clean_mail(self, data):
        """Fills in the recipient and the proposal for sending by email,
        e.g. for new recurring invoices"""
        if data.get("new_invoices") != RecurringInvoice.SEND or not (
            data.get("customer")
        ):
            return
        if not (proposal := recurring_mail_proposal(data, user=self.request.user)):
            self.add_error("send_to", _("No email address."))
            return
        kept = {
            field: value
            for field in ["send_to", "mail_subject", "mail_body"]
            if (value := data.get(field))
        }
        data["send_to"], subject, body = proposal
        data["mail_subject"] = data.get("mail_subject") or subject
        data["mail_body"] = data.get("mail_body") or body
        # Copies keep changed mails, which may be for another customer
        if self.copied and (
            outdated := self._outdated_in_mail(
                data,
                kept=kept,
                moved={
                    field
                    for field in ["owned_by", "contact", "customer", "title"]
                    if data.get(field) != getattr(self.copied, field)
                },
                proposal=body,
            )
        ):
            self.add_mail_outdated_warning(outdated)

    def add_mail_outdated_warning(self, outdated):
        self.add_warning(
            _(
                "The mail to the customer still contains previous values: %s."
                " Change it or propose it again."
            )
            % ", ".join(outdated),
            code="recurring-invoice-mail-outdated",
        )

    def clean(self):
        data = super().clean()
        self.update_mail(data)
        self.clean_mail(data)
        warn_about_third_party_costs(self, data, "subtotal")
        if (
            (starts_on := data.get("starts_on"))
            and (ends_on := data.get("ends_on"))
            and ends_on < starts_on
        ):
            self.add_error(
                "ends_on", _("Recurring invoices can't end before they start.")
            )
        if (
            (subtotal := data.get("subtotal")) is not None
            and (discount := data.get("discount"))
            and discount > subtotal
        ):
            self.add_error("discount", _("The discount is larger than the subtotal."))
        # Like contacts: existing recurring invoices stay editable when their
        # site moved to another organization
        if (
            (site := data.get("site"))
            and site.customer != data.get("customer")
            and (not self.instance.pk or {"site", "customer"} & set(self.changed_data))
        ):
            self.add_error("site", _("The site belongs to a different organization."))
        if (
            "starts_on" in self.changed_data
            and (starts_on := data.get("starts_on"))
            and (freeze := FreezeDate.objects.up_to())
            and starts_on <= freeze
        ):
            self.add_error(
                "starts_on",
                _(
                    "Cannot create a recurring invoice with a start date of {} or earlier anymore."
                ).format(local_date_format(freeze)),
            )

        # Reactivating a recurring invoice or creating invoices earlier
        # creates the invoices of several periods at once, so do those which
        # haven't created any invoice yet starting in the past (periods which
        # are over already)
        started = bool(self.instance.pk and self.instance.next_period_starts_on)
        if (
            {"ends_on", "create_invoice_on_day"}
            | (set() if started else {"starts_on", "periodicity"})
        ) & set(self.changed_data) and not self.errors:
            before = len(self.instance.pending_periods()) if self.instance.pk else 0
            if not started:
                self.instance.starts_on = data.get("starts_on")
            self.instance.ends_on = data.get("ends_on")
            self.instance.periodicity = data.get("periodicity")
            self.instance.create_invoice_on_day = data.get("create_invoice_on_day")
            periods = self.instance.pending_periods()
            if (
                len(periods) > max(before, 1)
                if started
                else len(periods) > before and periods[0][1] < dt.date.today()
            ):
                message = (
                    _(
                        "This creates %(count)s invoices for the periods since"
                        " %(date)s. If the time in between shouldn't be invoiced,"
                        " leave this recurring invoice ended and create a new one."
                    )
                    if "ends_on" in self.changed_data
                    else _(
                        "This creates %(count)s invoices for the periods since"
                        " %(date)s at once. Are you sure?"
                    )
                )
                message %= {
                    "count": len(periods),
                    "date": local_date_format(periods[0][0]),
                }
                # Dated on the day their period starts, due 15 days later
                if data.get("new_invoices") in {
                    RecurringInvoice.SEND,
                    RecurringInvoice.MARK_AS_SENT,
                } and periods[0][0] < in_days(-15):
                    message = "{} {}".format(
                        message,
                        _("Sent invoices of past periods are overdue at once."),
                    )
                self.add_warning(message, code="recurring-invoice-backlog")
            elif (
                len(periods) > before
                and periods[0][0] < in_days(-15)
                and data.get("new_invoices")
                in {RecurringInvoice.SEND, RecurringInvoice.MARK_AS_SENT}
            ):
                # A single period which started long ago
                self.add_warning(
                    _(
                        "The invoice for the period since %(date)s is dated on that"
                        " day, sent it's overdue at once."
                    )
                    % {"date": local_date_format(periods[0][0])},
                    code="recurring-invoice-overdue",
                )

        self._warn_about_invoices_created_already(data)
        if self._changes_owner() and data.get("change_invoices_owner") is None:
            self.add_error(
                "change_invoices_owner",
                forms.ValidationError(
                    _(
                        "Please decide whether the invoices in preparation"
                        " should change their owner too."
                    ),
                    code="required",
                ),
            )

        # Invoices would go to the previous customer's address
        old = self.copied or self.instance
        if (
            old.pk
            and "customer" in self.changed_data
            and (
                kept := [
                    value
                    for field in ["send_to", "postal_address"]
                    if normalized_text(data.get(field))
                    == normalized_text(self.initial.get(field))
                    and (value := data.get(field))
                    # The recipient may have been proposed again
                    and normalized_text(value)
                    in {
                        normalized_text(getattr(old, field)),
                        *sending.suggested_emails(old)[:1],
                    }
                ]
            )
        ):
            self.add_warning(
                _(
                    "The customer has changed, but the recipient or the postal"
                    " address are still the previous customer's: %s. Update"
                    " them too."
                )
                % "; ".join(
                    normalized_text(value).replace("\n", ", ") for value in kept
                ),
                code="recurring-invoice-customer-changed",
            )

        # Invoices are dated on the day their period starts and due 15 days
        # later, sent ones created on or after that day are overdue at once
        if (
            {"new_invoices", "create_invoice_on_day"} & set(self.changed_data)
            and data.get("new_invoices")
            in {RecurringInvoice.SEND, RecurringInvoice.MARK_AS_SENT}
            and (day := data.get("create_invoice_on_day")) is not None
            and day >= 15
        ):
            self.add_warning(
                _(
                    "Invoices are due 15 days after their period starts. Sent"
                    " invoices created on day %(day)s are overdue at once."
                )
                % {"day": day},
                code="recurring-invoice-overdue",
            )
        # Like invoices, sent ones dated more than three months ahead
        if (
            {"new_invoices", "create_invoice_on_day"} & set(self.changed_data)
            and data.get("new_invoices")
            in {RecurringInvoice.SEND, RecurringInvoice.MARK_AS_SENT}
            and (day := data.get("create_invoice_on_day")) is not None
            and day < -90
        ):
            self.add_warning(
                _(
                    "Invoices are dated on the day their period starts. Sent"
                    " invoices created %(days)s days earlier are dated more"
                    " than three months in the future."
                )
                % {"days": -day},
                code="invoiced-in-future",
            )

        return data

    def _warn_about_invoices_created_already(self, data):
        """Invoices are created in advance: ending the recurring invoice or
        changing its amounts, customer or contact doesn't change the invoices
        of later periods created already"""
        if not self.instance.pk:
            return
        invoices = self.instance.invoices.exclude(status=Invoice.CANCELED)
        later = Q()
        if "ends_on" in self.changed_data and (ends_on := data.get("ends_on")):
            # The period running on the end date is invoiced in full
            later |= Q(service_period_from__gt=ends_on)
        if {
            "subtotal",
            "discount",
            "liable_to_vat",
            "third_party_costs",
            "customer",
            "contact",
        } & set(self.changed_data):
            later |= Q(service_period_from__gt=dt.date.today())
        if not later:
            return
        if invoices := list(invoices.filter(later).order_by("service_period_from")):
            self.add_warning(
                _(
                    "Invoices for later periods have been created already: %s."
                    " Change, cancel or delete them too."
                )
                % ", ".join(str(invoice) for invoice in invoices),
                code="recurring-invoice-created-already",
            )


class SendReminderForm(Form):
    def __init__(self, *args, **kwargs):
        self.customer = kwargs.pop("customer")
        self.contact = kwargs.pop("contact")
        super().__init__(*args, **kwargs)

        # Per customer, the contact may have moved to another organization
        self.invoices = (
            Invoice.objects
            .overdue()
            .filter(customer=self.customer, contact=self.contact)
            .select_related("customer", "contact__organization", "owned_by", "project")
        )
        organization = self.customer
        self.emails = list(
            dict.fromkeys(
                filter(
                    None,
                    [
                        organization and organization.accounts_payable_email,
                        *self.contact.emailaddresses.values_list("email", flat=True),
                        organization and organization.email,
                    ],
                )
            )
        )

        self.fields["email"] = forms.EmailField(label=_("email"))

    def clean(self):
        data = super().clean()
        # E.g. paid or postponed since the form has been loaded
        if not self.invoices.exists():
            raise forms.ValidationError(_("No overdue invoices for this contact."))
        return data

    def recipients(self, to):
        """The recipient, the owners of the invoices and the sender in copy,
        replies go to the sender and the owners"""
        owners = sorted({
            invoice.owned_by.email
            for invoice in self.invoices
            if invoice.owned_by.is_active
        })
        sender = settings.WORKBENCH.BOOKKEEPING_EMAIL
        # Everyone once, regardless of the case
        known = {to.lower()}
        cc = []
        for email in owners:
            if email.lower() not in known:
                known.add(email.lower())
                cc.append(email)
        bcc = []
        for email in [self.request.user.email, sender]:
            if email and email.lower() not in known:
                known.add(email.lower())
                bcc.append(email)
        return {
            "to": [to],
            "cc": cc,
            "reply_to": [
                *([sender] if sender and sender not in owners else []),
                *owners,
            ],
            "bcc": bcc,
        }

    def process(self):
        mail = render_to_mail(
            "invoices/reminder_mail",
            {"WORKBENCH": settings.WORKBENCH},
            from_email=settings.WORKBENCH.BOOKKEEPING_EMAIL,
            **self.recipients(self.cleaned_data["email"]),
        )
        # Like the download, not in the sender's language
        with io.BytesIO() as buf, override(settings.WORKBENCH.PDF_LANGUAGE):
            pdf = PDFDocument(buf)
            pdf.dunning_letter(invoices=self.invoices)
            pdf.generate()
            mail.attach("Zahlungserinnerung.pdf", buf.getvalue(), "application/pdf")
        mail.send()

        self.invoices.update(last_reminded_on=dt.date.today())


@add_prefix("modal")
class CreateInvoicesForm(Form):
    """Creates the invoices of the next periods of a recurring invoice now:
    those which are due, or more of them, e.g. of a full year"""

    MAX_COUNT = 150
    PER_YEAR = {"yearly": 1, "quarterly": 4, "monthly": 12, "weekly": 52}

    count = forms.IntegerField(
        label=_("Number of invoices"), min_value=1, max_value=MAX_COUNT
    )
    # Submitting the dialog twice would create twice as many
    next_period = forms.DateField(widget=forms.HiddenInput)

    def __init__(self, *args, recurring_invoice, **kwargs):
        self.recurring_invoice = ri = recurring_invoice
        self.next_period_starts_on = ri.next_period_starts_on or ri.starts_on
        self.due = len(ri.pending_periods())
        kwargs["initial"] = {
            # None may be due yet
            "count": min(max(self.due, 1), self.MAX_COUNT),
            "next_period": self.next_period_starts_on.isoformat(),
        }
        super().__init__(*args, **kwargs)
        self.fields["count"].help_text = format_html(
            '{}<br>{}: {}<br>{} <a href="#" data-field-value="{}">{}</a>',
            self._due_text(),
            capfirst(ri._meta.get_field("new_invoices").verbose_name),
            ri.get_new_invoices_display(),
            _("Set predefined value:"),
            self.PER_YEAR[ri.periodicity],
            _("one year"),
        )

    def _due_text(self):
        return (
            ngettext(
                "%(count)s invoice is due to be created.",
                "%(count)s invoices are due to be created.",
                self.due,
            )
            % {"count": self.due}
            if self.due
            else self.recurring_invoice.pretty_next_period
        )

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        ri = self.recurring_invoice
        if data["next_period"] != self.next_period_starts_on:
            self.add_error(
                None,
                _(
                    "Invoices of this recurring invoice have been created in the"
                    " meantime. Please open this dialog again."
                ),
            )
        elif periods := ri.pending_periods(count=data["count"]):
            self.periods = periods
            self._confirm()
        else:
            self.add_error(
                None,
                _("The auto-renewal has been cancelled on %s, no periods are left.")
                % local_date_format(ri.ends_on),
            )
        return data

    def _confirm(self):
        """What is going to be created and sent, unless it's what is due"""
        ri = self.recurring_invoice
        count = len(self.periods)
        parts = [
            ngettext(
                "This creates %(count)s invoice of %(total)s (incl. tax) for the"
                " period from %(from)s to %(until)s.",
                "This creates %(count)s invoices of %(total)s (incl. tax) each for"
                " the periods from %(from)s to %(until)s.",
                count,
            )
            % {
                "count": count,
                "total": currency(ri.total),
                "from": local_date_format(self.periods[0][0]),
                "until": local_date_format(self.periods[-1][1]),
            }
        ]
        if count < self.due:
            parts.append(
                ngettext(
                    "%(count)s more is due, the daily run creates it.",
                    "%(count)s more are due, the daily run creates them.",
                    self.due - count,
                )
                % {"count": self.due - count}
            )
        if ri.create_project:
            parts.append(gettext("Each invoice gets its own project."))
        if ri.new_invoices == RecurringInvoice.MARK_AS_SENT:
            parts.append(gettext("They are marked as sent."))
        elif ri.new_invoices == RecurringInvoice.SEND:
            if not (mail := sending.automatic_mail(ri)):
                self.add_error(None, _("No email address."))
                return
            parts.append(
                ngettext(
                    "%(count)s email is sent to %(to)s right away.",
                    "%(count)s emails are sent to %(to)s right away.",
                    count,
                )
                % {"count": count, "to": mail["to"]}
            )
        if ri.new_invoices != RecurringInvoice.PREPARE and self.periods[0][0] < in_days(
            -15
        ):
            parts.append(gettext("Sent invoices of past periods are overdue at once."))
        if count != self.due:
            self.add_warning(" ".join(parts), code="not-the-invoices-due")

    def process(self):
        # The date, not the count: concurrent requests create each period once
        return self.recurring_invoice.create_invoices(until=self.periods[-1][0])
