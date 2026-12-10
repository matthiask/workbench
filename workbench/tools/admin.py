from django.conf import settings
from django.contrib.admin import (  # noqa: F401
    HORIZONTAL,
    VERTICAL,
    ModelAdmin as ReadWriteModelAdmin,
    RelatedOnlyFieldListFilter,
    SimpleListFilter,
    StackedInline,
    TabularInline,
    register,
)


class ModelAdmin(ReadWriteModelAdmin):
    def get_actions(self, request):
        return []

    def has_add_permission(self, request, obj=None):
        return settings.WORKBENCH.READ_WRITE_ADMIN

    def has_change_permission(self, request, obj=None):
        return settings.WORKBENCH.READ_WRITE_ADMIN

    def has_delete_permission(self, request, obj=None):
        return settings.WORKBENCH.READ_WRITE_ADMIN


class WithoutAnonymizedUsers:
    """Doesn't offer anonymized users (in any field pointing to users) and
    shows the rows of anonymized users read only, like the user admin does"""

    def _without_anonymized(self, db_field, kwargs):
        if db_field.related_model._meta.label == settings.AUTH_USER_MODEL:
            kwargs["queryset"] = db_field.related_model._default_manager.filter(
                anonymized_on=None
            )
        return kwargs

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        return super().formfield_for_foreignkey(
            db_field, request, **self._without_anonymized(db_field, kwargs)
        )

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        return super().formfield_for_manytomany(
            db_field, request, **self._without_anonymized(db_field, kwargs)
        )

    def _of_anonymized_user(self, obj):
        user = getattr(obj, "user", None)
        return bool(user and user.anonymized_on)

    def has_change_permission(self, request, obj=None):
        if self._of_anonymized_user(obj):
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if self._of_anonymized_user(obj):
            return False
        return super().has_delete_permission(request, obj)
