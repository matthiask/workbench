from django import forms
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.forms.models import BaseInlineFormSet
from django.utils.translation import gettext_lazy as _

from workbench.accounts.features import FEATURES, LABELS, F
from workbench.accounts.models import APIToken, SpecialistField, Team, User
from workbench.awt.models import Employment, VacationDaysOverride
from workbench.projects.models import InternalTypeUser
from workbench.tools.admin import WithoutAnonymizedUsers


class FeaturesWidget(forms.TextInput):
    template_name = "widgets/features.html"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        current = (
            set(value or ())
            if isinstance(value, list)
            else set((value or "").split(","))
        )

        def feature(feature):
            return {
                "value": feature.value,
                "checked": feature.value in current,
                **LABELS[feature],
            }

        # Only features enabled per user can be chosen, the others are listed
        # to explain what is available in this installation
        groups = {F.USER: [], F.ALWAYS: [], F.NEVER: []}
        for f in FEATURES:
            groups[settings.FEATURES.get(f, F.NEVER)].append(feature(f))
        context["widget"]["groups"] = [
            {
                "title": title,
                "setting": setting.name.lower(),
                "features": sorted(groups[setting], key=lambda f: str(f["label"])),
            }
            for setting, title in [
                (F.USER, _("Enabled per user")),
                (F.ALWAYS, _("Enabled for everyone")),
                (F.NEVER, _("Not available")),
            ]
            if groups[setting]
        ]
        return context

    def value_from_datadict(self, data, files, name):
        return sorted(set(data.getlist(name) or ()))

    def value_omitted_from_data(self, data, files, name):
        # HTML checkboxes don't appear in POST data if not checked, so it's
        # never known if the value is actually omitted.
        return False


class UserChangeForm(forms.ModelForm):
    class Meta:
        model = User
        fields = "__all__"  # noqa: DJ007
        widgets = {"_features": FeaturesWidget}


class EmploymentFormSet(BaseInlineFormSet):
    def full_clean(self):
        """The overlap check sees the starts entered in the same save, e.g.
        when the end of an employment and the start of the next one move"""
        starts = {}
        for form in self.forms:
            if not form.instance.pk:
                continue
            if self.can_delete and form.fields["DELETE"].clean(form["DELETE"].data):
                starts[form.instance.pk] = None
                continue
            try:
                starts[form.instance.pk] = form.fields["date_from"].clean(
                    form["date_from"].data
                )
            except ValidationError:
                starts[form.instance.pk] = form.instance.date_from
        for form in self.forms:
            form.instance.posted_starts = starts
        super().full_clean()


class EmploymentInline(admin.TabularInline):
    model = Employment
    formset = EmploymentFormSet
    extra = 0


class VacationDaysOverrideInline(admin.TabularInline):
    model = VacationDaysOverride
    extra = 0
    radio_fields = {"type": admin.HORIZONTAL}


class InternalTypeUserInline(admin.TabularInline):
    model = InternalTypeUser
    extra = 0


class FeatureFilter(admin.SimpleListFilter):
    title = _("feature")
    parameter_name = "feature"

    def lookups(self, request, model_admin):
        return [(choice.value, LABELS[choice]["label"]) for choice in FEATURES]

    def queryset(self, request, queryset):
        if value := self.value():
            queryset = queryset.filter(_features__overlap=[value])
        return queryset


@admin.register(User)
class UserAdmin(UserAdmin):
    form = UserChangeForm
    add_form = UserChangeForm

    list_display = (
        "email",
        "is_active",
        "is_admin",
        "working_time_model",
        "planning_hours_per_day",
        "last_login",
        "person",
        "specialist_field",
        "_features",
    )
    list_filter = (
        "is_active",
        "is_admin",
        "working_time_model",
        "specialist_field",
        FeatureFilter,
    )
    list_select_related = ["person__organization", "working_time_model"]
    fieldsets = add_fieldsets = [
        (
            None,
            {
                "fields": [
                    field.name
                    for field in User._meta.get_fields()
                    if field.editable and field.name not in {"password", "id"}
                ]
            },
        ),
        (
            _("Anonymization"),
            {"fields": ["deactivated_on", "anonymize_on", "anonymized_on"]},
        ),
    ]
    radio_fields = {"language": admin.HORIZONTAL}
    raw_id_fields = ["person", "pinned_projects", "pinned_services"]
    readonly_fields = [
        "last_login",
        "deactivated_on",
        "anonymize_on",
        "anonymized_on",
    ]
    search_fields = ("email", "_short_name", "_full_name")
    ordering = ("-is_active", "email")
    filter_horizontal = ()
    inlines = [EmploymentInline, VacationDaysOverrideInline, InternalTypeUserInline]

    # Anonymized users can't be reactivated or changed otherwise
    def has_change_permission(self, request, obj=None):
        if obj and obj.anonymized_on:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if obj and obj.anonymized_on:
            return False
        return super().has_delete_permission(request, obj)

    # The working time model (holidays) and the employments change the
    # days the target counts for absences: compare before and after saving
    # the user and the inlines
    def save_model(self, request, obj, form, change):
        from workbench.awt.admin import AbsencesCheck
        from workbench.awt.models import Absence

        if obj.pk:
            request._absences_check = AbsencesCheck(
                lambda: Absence.objects.filter(user=obj.pk)
            )
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        from workbench.awt.admin import warn_about_cut_off_employments

        # The employments whose start moved later, as they were
        moved = [
            Employment(user_id=f.instance.user_id, date_from=f.initial["date_from"])
            for f in formset.forms
            if formset.model is Employment
            and f.instance.pk
            and f.has_changed()
            and "date_from" in f.changed_data
            and f.cleaned_data.get("date_from")
            and f.cleaned_data["date_from"] > f.initial["date_from"]
            and f not in formset.deleted_forms
        ]
        if formset.model is Employment:
            # By their start, like entered one after the other: saving an
            # employment cuts off those before it, saving a later one first
            # would leave the earlier one overlapping it (validation only
            # knows the saved employments)
            instances = formset.save(commit=False)
            for obj in formset.deleted_objects:
                obj.delete()
            for obj in sorted(instances, key=lambda employment: employment.date_from):
                obj.save()
            formset.save_m2m()
        else:
            super().save_formset(request, form, formset, change)
        if formset.model is Employment:
            warn_about_cut_off_employments(request, formset.deleted_objects)
            warn_about_cut_off_employments(request, moved, moved=True)

    def save_related(self, request, form, formsets, change):
        from workbench.awt.admin import warn_about_planned_work

        super().save_related(request, form, formsets, change)
        if check := getattr(request, "_absences_check", None):
            check.warn(request)
        warn_about_planned_work(request, form.instance)


admin.site.unregister(Group)  # We are not using stock users or groups.


@admin.register(Team)
class TeamAdmin(WithoutAnonymizedUsers, admin.ModelAdmin):
    filter_horizontal = ["members"]


@admin.register(SpecialistField)
class SpecialistFieldAdmin(admin.ModelAdmin):
    list_display = ["name", "value_type", "expected_hourly_rate"]
    list_editable = ["value_type", "expected_hourly_rate"]


@admin.register(APIToken)
class APITokenAdmin(admin.ModelAdmin):
    """Tokens can be revoked by deleting them, but not created: Users create
    their own and only see the secret once."""

    list_display = [
        "title",
        "user",
        "access",
        "created_at",
        "last_used_at",
        "expires_at",
    ]
    list_filter = ["access", "user__is_active"]
    list_select_related = ["user"]
    search_fields = ["title", "user__email", "user___short_name", "user___full_name"]
    readonly_fields = [
        "user",
        "title",
        "access",
        "created_at",
        "last_used_at",
        "expires_at",
    ]
    fields = readonly_fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
