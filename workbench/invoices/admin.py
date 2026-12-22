from django import forms
from django.utils.translation import gettext as _

from workbench.invoices import models
from workbench.reporting.models import FreezeDate
from workbench.tools import admin
from workbench.tools.formats import local_date_format


@admin.register(models.Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = (
        "invoice",
        "project_service",
        "title",
        "description",
        "position",
        "service_hours",
        "service_cost",
    )
    raw_id_fields = ["invoice", "project_service"]


@admin.register(models.Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    date_hierarchy = "invoiced_on"
    list_display = (
        "title",
        "customer",
        "invoiced_on",
        "owned_by",
        "type",
        "status",
        "total_excl_tax",
    )
    list_filter = ("type", "status")
    radio_fields = {"status": admin.HORIZONTAL, "type": admin.HORIZONTAL}
    raw_id_fields = (
        "customer",
        "contact",
        "project",
        "down_payment_applied_to",
    )


@admin.register(models.RecurringInvoice)
class RecurringInvoiceAdmin(admin.ModelAdmin):
    list_display = [
        "title",
        "customer",
        "owned_by",
        "starts_on",
        "ends_on",
        "periodicity",
        "next_period_starts_on",
        "total_excl_tax",
    ]
    list_filter = ["periodicity"]
    radio_fields = {"periodicity": admin.HORIZONTAL}
    raw_id_fields = ["customer", "contact"]


class ProjectedInvoiceForm(forms.ModelForm):
    def clean(self):
        """The rules of the projects' projected invoices"""
        data = super().clean()
        if (
            "project" in self.changed_data
            and (project := data.get("project"))
            and project.closed_on
        ):
            self.add_error("project", _("This project is already closed."))
        if (
            "invoiced_on" in self.changed_data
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
        return data


@admin.register(models.ProjectedInvoice)
class ProjectedInvoiceAdmin(admin.ReadWriteModelAdmin):
    form = ProjectedInvoiceForm
    date_hierarchy = "invoiced_on"
    list_display = ["project", "invoiced_on", "gross_margin", "description"]
    ordering = ["-invoiced_on", "project"]
    raw_id_fields = ["project"]
