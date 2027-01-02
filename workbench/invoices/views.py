from collections import defaultdict

from django.contrib import messages
from django.db import transaction
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.utils.translation import gettext, gettext_lazy, ngettext
from django.views.decorators.http import require_POST, require_safe

from workbench import generic
from workbench.contacts.models import Organization, Person
from workbench.invoices import sending
from workbench.invoices.forms import (
    CreateInAdvanceForm,
    RecurringMailProposalForm,
    SendReminderForm,
    recurring_mail_proposal,
)
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.logbook.models import HOURS_FOR_INVOICING, LoggedCost, LoggedHours
from workbench.tools.documents import (
    document_response,
    render_dunning_letter,
    render_invoice,
    use_weasyprint,
)
from workbench.tools.modals import modal_redirect, modal_saved
from workbench.tools.pdf import invoice_filename, pdf_response
from workbench.tools.xlsx import WorkbenchXLSXDocument


class InvoicePDFView(generic.DetailView):
    model = Invoice

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()

        if use_weasyprint(request):
            return document_response(
                render_invoice(self.object),
                invoice_filename(self.object),
                as_attachment=request.GET.get("disposition") == "attachment",
            )

        try:
            with pdf_response(
                invoice_filename(self.object),
                as_attachment=request.GET.get("disposition") == "attachment",
            ) as (pdf, response):
                pdf.init_invoice_letter()
                pdf.process_invoice(self.object)
                pdf.generate()
        except Exception as exc:  # noqa: BLE001
            messages.error(
                request, gettext("Unable to generate the PDF: {}").format(exc)
            )
            return redirect(self.object)

        return response


class InvoiceXLSXView(generic.DetailView):
    model = Invoice

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()

        data = [
            [
                gettext("service"),
                gettext("description"),
                gettext("rendered on"),
                gettext("effort type"),
                gettext("hourly rate"),
                gettext("hours"),
                gettext("cost"),
            ],
            [],
        ]

        hours = defaultdict(list)
        cost = defaultdict(list)

        for entry in (
            LoggedHours.objects
            .filter(invoice_service__invoice=self.object)
            .annotate(hours_to_invoice=HOURS_FOR_INVOICING)
            .reverse()
        ):
            hours[entry.invoice_service_id].append(entry)
        for entry in LoggedCost.objects.filter(
            invoice_service__invoice=self.object
        ).reverse():
            cost[entry.invoice_service_id].append(entry)

        for service in self.object.services.all():
            data.append([
                service.title,
                service.description,
                "",
                service.effort_type,
                service.effort_rate,
                "",
                "",
            ])
            data.extend(
                [
                    "",
                    entry.description,
                    entry.rendered_on,
                    "",
                    "",
                    entry.hours_to_invoice,
                    entry.hours_to_invoice * service.effort_rate
                    if service.effort_rate
                    else "",
                ]
                for entry in hours[service.id]
            )
            data.extend(
                [
                    "",
                    entry.description,
                    entry.rendered_on,
                    "",
                    "",
                    "",
                    entry.cost,
                ]
                for entry in cost[service.id]
            )
            data.append([])

        xlsx = WorkbenchXLSXDocument()
        xlsx.add_sheet(gettext("logbook"))
        xlsx.table(None, data)
        return xlsx.to_response("%s.xlsx" % self.object.code)


# Each period is committed on its own before its invoice is mailed, see
# RecurringInvoice.create_invoices()
@transaction.non_atomic_requests
@require_POST
def create_recurring_invoices(request, pk):
    recurring_invoice = get_object_or_404(RecurringInvoice, pk=pk)
    invoices = recurring_invoice.create_invoices()
    _created_messages(request, invoices)
    return redirect("invoices_invoice_list" if len(invoices) else recurring_invoice)


@transaction.non_atomic_requests
def create_recurring_invoices_in_advance(request, pk):
    recurring_invoice = get_object_or_404(RecurringInvoice, pk=pk)
    args = (request.POST,) if request.method == "POST" else ()
    form = CreateInAdvanceForm(
        *args, recurring_invoice=recurring_invoice, request=request
    )
    if form.is_valid():
        _created_messages(request, form.process(), only_unsent=True)
        return modal_redirect(recurring_invoice.get_absolute_url())

    return render(
        request,
        "invoices/create_in_advance.html",
        {"form": form, "title": gettext("Create invoices in advance")},
    )


def _created_messages(request, invoices, *, only_unsent=False):
    """How many and what happened with their mails; ``only_unsent`` for many
    invoices whose status is listed on the page anyway"""
    messages.info(
        request,
        ngettext("Created %s invoice.", "Created %s invoices.", len(invoices))
        % len(invoices),
    )
    for invoice in invoices:
        if only_unsent and invoice.status == Invoice.SENT:
            continue
        if outcome := getattr(invoice, "sending", None):
            messages.info(request, f"{invoice}: {outcome}")


class RecurringInvoiceDetailView(generic.DetailView):
    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        context = self.get_context_data()
        if self.object.new_invoices == self.object.SEND:
            context["automatic_mail"] = sending.automatic_mail(self.object)
        return self.render_to_response(context)


@require_safe
def reminders(request):
    invoices = (
        Invoice.objects
        .overdue()
        .select_related("customer", "contact__organization", "owned_by", "project")
        # .order_by("customer", "contact")
        .order_by(F("last_reminded_on").asc(nulls_first=True), "invoiced_on")
    )

    nested = {}
    for invoice in invoices:
        nested.setdefault(invoice.customer, {}).setdefault(invoice.contact, []).append(
            invoice
        )

    return render(
        request,
        "invoices/reminders.html",
        {
            "nested": nested,
        },
    )


def dunning_letter(request, customer_id, contact_id):
    if invoices := list(
        Invoice.objects
        .overdue()
        .filter(customer=customer_id, contact=contact_id)
        .select_related("customer", "contact__organization", "owned_by", "project")
    ):
        if use_weasyprint(request):
            return document_response(
                render_dunning_letter(invoices),
                f"reminders-{slugify(invoices[0].contact.name_with_organization)}",
                as_attachment=True,
            )
        with pdf_response(
            f"reminders-{slugify(invoices[0].contact.name_with_organization)}",
            as_attachment=True,
        ) as (pdf, response):
            pdf.dunning_letter(invoices=invoices)
            pdf.generate()
        return response
    messages.error(request, gettext("No overdue invoices for this contact."))
    return redirect("invoices_reminders")


def send_reminder(request, customer_id, contact_id):
    customer = get_object_or_404(Organization, pk=customer_id)
    contact = get_object_or_404(Person, pk=contact_id)
    args = (request.POST,) if request.method == "POST" else ()
    form = SendReminderForm(*args, customer=customer, contact=contact, request=request)

    if form.is_valid():
        form.process()
        return modal_saved()

    return render(
        request,
        "invoices/send_reminder.html",
        {"form": form, "title": gettext("Send reminder")},
    )


class SendInvoiceView(generic.UpdateView):
    """Releases and sends an invoice, see SendInvoiceForm (passed to as_view()
    because add_prefix() turns it into a function)"""

    model = Invoice
    template_name = "invoices/send_invoice.html"
    title = gettext_lazy("Release and send %(object)s")

    def post(self, request, *args, **kwargs):
        # Locked and re-read (the request is atomic): an invoice sent from
        # two tabs at the same moment waits for the first request and is then
        # rejected by SendInvoiceForm.clean() instead of being mailed twice
        self.object = Invoice.objects.select_for_update().get(pk=self.object.pk)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        try:
            self.object = form.save()
        except Exception as exc:  # noqa: BLE001
            # The transaction has been rolled back
            form.instance.status = Invoice.IN_PREPARATION
            form.add_error(None, gettext("Unable to send the invoice: {}").format(exc))
            return self.form_invalid(form)
        messages.success(
            self.request,
            gettext("The invoice has been sent to {}.").format(
                ", ".join([form.cleaned_data["email"], *form.cleaned_data["cc"]])
            ),
        )
        return modal_saved()


def recurring_invoice_mail_proposal(request):
    """The proposed mail of RecurringInvoiceForm for the values in the form,
    e.g. after the contact's salutation or mode of address changed"""
    form = RecurringMailProposalForm(request.GET, request=request)
    if not form.is_valid():
        return JsonResponse({"errors": form.errors}, status=400)
    proposal = recurring_mail_proposal(form.cleaned_data, user=request.user)
    if not proposal:
        return JsonResponse(
            {"errors": {"send_to": [gettext("No email address.")]}}, status=400
        )
    send_to, subject, body = proposal
    return JsonResponse({"send_to": send_to, "subject": subject, "body": body})
