import datetime as dt

from admin_ordering.admin import OrderableAdmin
from django.contrib import messages
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils.translation import gettext_lazy as _

from workbench.awt import models
from workbench.awt.reporting import absence_suggestions, changed_absences_message
from workbench.tools import admin
from workbench.tools.formats import local_date_format


class AbsencesCheck:
    """Warns about absences (a callable returning them, called before and
    after the change) whose suggested days the change altered"""

    def __init__(self, absences):
        self.absences = absences
        self.before = absence_suggestions(absences())

    def warn(self, request):
        after = absence_suggestions(self.absences())
        if message := changed_absences_message(self.before, after):
            messages.warning(request, message)


def warn_about_cut_off_employments(request, deleted, *, moved=False):
    """Saving an employment cut the previous one off the day before it
    started; deleting it or moving its start later (``moved``, the
    employments as they were) doesn't extend the previous one again"""
    for employment in deleted:
        previous = models.Employment.objects.filter(
            user=employment.user_id,
            date_until=employment.date_from - dt.timedelta(days=1),
        ).first()
        if previous and not models.Employment.objects.filter(
            user=employment.user_id,
            date_from__lte=employment.date_from,
            date_until__gte=employment.date_from,
        ):
            messages.warning(
                request,
                (
                    _(
                        "The employment %(employment)s of %(user)s ended the"
                        " day before the changed one started and isn't"
                        " extended: %(user)s isn't employed from %(date)s"
                        " anymore."
                    )
                    if moved
                    else _(
                        "The employment %(employment)s of %(user)s ended the"
                        " day before the deleted one started and isn't"
                        " extended: %(user)s isn't employed from %(date)s"
                        " anymore."
                    )
                )
                % {
                    "employment": previous,
                    "user": previous.user,
                    "date": local_date_format(employment.date_from),
                },
            )


def planned_work_after_last_day(user):
    """The last day of someone leaving (the end of the last employment, today
    for inactive users) and their planned work in weeks starting after it, as
    ``(last_day, [work, ...])``; ``(None, [])`` while they stay"""
    from workbench.planning.models import PlannedWork

    ends = [employment.date_until for employment in user.employments.all()]
    last_day = max(ends) if ends and max(ends) < dt.date.max else None
    if not user.is_active:
        last_day = min(last_day or dt.date.today(), dt.date.today())
    if last_day is None:
        return None, []
    return last_day, [
        work
        for work in PlannedWork.objects
        .filter(user=user)
        .select_related("project__owned_by")
        .order_by("pk")
        if max(work.weeks) > last_day
    ]


def warn_about_planned_work(request, user):
    """Planned work after the last day stays (someone may take it over), but
    shouldn't go unnoticed"""
    last_day, work = planned_work_after_last_day(user)
    if work:
        messages.warning(
            request,
            _(
                "%(user)s has planned work after their last day %(date)s:"
                " %(projects)s. Move or delete it in the planning."
            )
            % {
                "user": user,
                "date": local_date_format(last_day),
                "projects": ", ".join(
                    sorted({str(planned.project) for planned in work})
                ),
            },
        )


def holiday_absences(*holidays):
    query = Q()
    for holiday in holidays:
        query |= Q(
            user__working_time_model=holiday.working_time_model_id,
            starts_on__lte=holiday.date,
            last_day__gte=holiday.date,
        )
    return models.Absence.objects.alias(
        last_day=Coalesce("ends_on", "starts_on")
    ).filter(query)


def employment_absences(*employments):
    """Absences of the users of the employments (old and new state)"""
    return models.Absence.objects.filter(
        user__in={employment.user_id for employment in employments}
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
class EmploymentAdmin(admin.WithoutAnonymizedUsers, admin.ReadWriteModelAdmin):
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
        old = models.Employment.objects.filter(pk=obj.pk).first()
        check = AbsencesCheck(lambda: employment_absences(*filter(None, [old, obj])))
        super().save_model(request, obj, form, change)
        check.warn(request)
        warn_about_planned_work(request, obj.user)
        if old and obj.date_from > old.date_from:
            warn_about_cut_off_employments(request, [old], moved=True)

    def delete_model(self, request, obj):
        check = AbsencesCheck(lambda: employment_absences(obj))
        super().delete_model(request, obj)
        check.warn(request)
        warn_about_planned_work(request, obj.user)
        warn_about_cut_off_employments(request, [obj])

    def delete_queryset(self, request, queryset):
        employments = list(queryset)
        check = AbsencesCheck(lambda: employment_absences(*employments))
        super().delete_queryset(request, queryset)
        check.warn(request)
        for user in dict.fromkeys(employment.user for employment in employments):
            warn_about_planned_work(request, user)
        warn_about_cut_off_employments(request, employments)


@admin.register(models.Absence)
class AbsenceAdmin(admin.WithoutAnonymizedUsers, admin.ModelAdmin):
    list_display = ["user", "starts_on", "days", "description", "is_vacation"]
    radio_fields = {"reason": admin.HORIZONTAL}
    readonly_fields = ["is_vacation"]


@admin.register(models.VacationDaysOverride)
class VacationDaysOverrideAdmin(
    admin.WithoutAnonymizedUsers, admin.ReadWriteModelAdmin
):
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
        old = models.Holiday.objects.filter(pk=obj.pk).first()
        check = AbsencesCheck(lambda: holiday_absences(*filter(None, [old, obj])))
        super().save_model(request, obj, form, change)
        check.warn(request)

    def delete_model(self, request, obj):
        check = AbsencesCheck(lambda: holiday_absences(obj))
        super().delete_model(request, obj)
        check.warn(request)

    def delete_queryset(self, request, queryset):
        holidays = list(queryset)
        check = AbsencesCheck(lambda: holiday_absences(*holidays))
        super().delete_queryset(request, queryset)
        check.warn(request)
