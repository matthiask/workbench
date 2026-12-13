from admin_ordering.admin import OrderableAdmin

from workbench.deals import models
from workbench.tools import admin


class ValueInline(admin.TabularInline):
    model = models.Value
    extra = 0


class ContributionInline(admin.TabularInline):
    model = models.Contribution
    extra = 0
    raw_id_fields = ["user"]


@admin.register(models.Contribution)
class ContributionAdmin(admin.ModelAdmin):
    list_display = ["id", "deal", "user", "weight"]
    ordering = ["-id"]


@admin.register(models.Deal)
class DealAdmin(admin.ModelAdmin):
    inlines = [ValueInline, ContributionInline]
    list_display = ["title", "owned_by", "value", "status", "probability", "created_at"]
    list_filter = ["status"]
    raw_id_fields = [
        "customer",
        "contact",
        "owned_by",
        "project",
        "related_offers",
        "related_projects",
    ]
    search_fields = ["title", "description"]


@admin.register(models.ValueType)
class ValueTypeAdmin(OrderableAdmin, admin.ReadWriteModelAdmin):
    list_display = ["title", "is_archived", "position", "weekly_target"]
    list_editable = ["position", "weekly_target"]
    ordering_field = "position"


class AttributeInline(OrderableAdmin, admin.TabularInline):
    model = models.Attribute
    extra = 0
    fk_name = "group"
    ordering_field = "position"


@admin.register(models.AttributeGroup)
class AttributeGroupAdmin(OrderableAdmin, admin.ReadWriteModelAdmin):
    inlines = [AttributeInline]
    list_display = ["title", "is_archived", "is_required", "position"]
    list_editable = ["position"]
    ordering_field = "position"


@admin.register(models.ClosingType)
class ClosingType(OrderableAdmin, admin.ReadWriteModelAdmin):
    list_display = ["title", "represents_a_win", "key", "position"]
    list_editable = ["position"]
    ordering_field = "position"
    readonly_fields = ["key"]

    def has_delete_permission(self, request, obj=None):
        # Workbench sets those with a key itself
        return not (obj and obj.key) and super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        # Closing types set by Workbench keep their meaning
        if obj and obj.key:
            return ["key", "represents_a_win"]
        return super().get_readonly_fields(request, obj)
