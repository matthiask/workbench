from admin_ordering.admin import OrderableAdmin
from django.contrib import messages
from django.db.models.functions import Coalesce
from django.utils.translation import gettext_lazy as _

from workbench.awt import models
from workbench.awt.reporting import absences_with_other_days_message
from workbench.tools import admin


def warn_about_absences(request, absences):
    if message := absences_with_other_days_message(absences):
        messages.warning(request, message)


def overlapping_absences(starts_on, ends_on, **kwargs):
    return models.Absence.objects.alias(
        last_day=Coalesce("ends_on", "starts_on")
    ).filter(starts_on__lte=ends_on, last_day__gte=starts_on, **kwargs)


def employment_absences(employment):
    return overlapping_absences(
        employment.date_from, employment.date_until, user=employment.user
    )


@admin.register(models.WorkingTimeModel)
class WorkingTimeModelAdmin(OrderableAdmin, admin.ReadWriteModelAdmin):
    list_display = ["name", "position"]
    list_editable = ["position"]
    ordering_field = "position"


@admin.register(models.Year)
class YearAdmin(admin.ReadWriteModelAdmin):
    list_display = [
        "year",
        "working_time_model",
        "working_time_per_day",
        *models.Year.MONTHS,
        "days",
    ]

    def days(self, instance):
        return sum(instance.months)

    days.short_description = _("days")

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        note = _(
            "When public or company holidays are configured for this year,"
            " the corresponding month values must be increased by the number"
            " of holiday days (the import_holidays management command does"
            " this automatically)."
        )
        for field in models.Year.MONTHS:
            if field in form.base_fields:
                form.base_fields[field].help_text = note
                break
        return form


@admin.register(models.Employment)
class EmploymentAdmin(admin.ReadWriteModelAdmin):
    list_display = [
        "user",
        "date_from",
        "date_until",
        "percentage",
        "vacation_weeks",
        "notes",
    ]
    list_filter = ["user", "date_from"]

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        warn_about_absences(request, employment_absences(obj))


@admin.register(models.Absence)
class AbsenceAdmin(admin.ModelAdmin):
    list_display = ["user", "starts_on", "days", "description", "is_vacation"]
    radio_fields = {"reason": admin.HORIZONTAL}
    readonly_fields = ["is_vacation"]


@admin.register(models.VacationDaysOverride)
class VacationDaysOverrideAdmin(admin.ReadWriteModelAdmin):
    list_display = ["year", "user", "days", "notes"]
    list_filter = ["year", "user"]
    ordering = ["-year", "user"]


@admin.register(models.Holiday)
class HolidayAdmin(admin.ReadWriteModelAdmin):
    date_hierarchy = "date"
    list_display = ["date", "name", "working_time_model", "kind", "fraction"]
    list_filter = ["working_time_model", "kind"]
    radio_fields = {"kind": admin.HORIZONTAL}

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        warn_about_absences(
            request,
            overlapping_absences(
                obj.date,
                obj.date,
                user__working_time_model=obj.working_time_model,
            ),
        )
