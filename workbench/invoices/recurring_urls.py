from django.urls import path

from workbench import generic
from workbench.invoices.forms import RecurringInvoiceForm, RecurringInvoiceSearchForm
from workbench.invoices.models import RecurringInvoice
from workbench.invoices.views import (
    RecurringInvoiceDetailView,
    create_recurring_invoices,
    create_recurring_invoices_in_advance,
    recurring_invoice_mail_proposal,
)


urlpatterns = [
    path(
        "",
        generic.ListView.as_view(
            model=RecurringInvoice, search_form_class=RecurringInvoiceSearchForm
        ),
        name="invoices_recurringinvoice_list",
    ),
    path(
        "<int:pk>/",
        RecurringInvoiceDetailView.as_view(model=RecurringInvoice),
        name="invoices_recurringinvoice_detail",
    ),
    path(
        "<int:pk>/create-invoices/",
        create_recurring_invoices,
        name="invoices_recurringinvoice_create_invoices",
    ),
    path(
        "<int:pk>/create-in-advance/",
        create_recurring_invoices_in_advance,
        name="invoices_recurringinvoice_create_in_advance",
    ),
    path(
        "mail-proposal/",
        recurring_invoice_mail_proposal,
        name="invoices_recurringinvoice_mail_proposal",
    ),
    path(
        "create/",
        generic.CreateView.as_view(
            model=RecurringInvoice, form_class=RecurringInvoiceForm
        ),
        name="invoices_recurringinvoice_create",
    ),
    path(
        "<int:pk>/update/",
        generic.UpdateView.as_view(
            model=RecurringInvoice, form_class=RecurringInvoiceForm
        ),
        name="invoices_recurringinvoice_update",
    ),
    path(
        "<int:pk>/delete/",
        generic.DeleteView.as_view(model=RecurringInvoice),
        name="invoices_recurringinvoice_delete",
    ),
]
