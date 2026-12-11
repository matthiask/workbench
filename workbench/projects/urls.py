from django.db.models import BooleanField, Case, When
from django.shortcuts import get_object_or_404, redirect
from django.urls import include, path
from django.utils.translation import gettext_lazy as _

from workbench import generic
from workbench.accounts.features import FEATURES, controlling_only, feature_required
from workbench.accounts.views import pin
from workbench.invoices.forms import CreateProjectInvoiceForm
from workbench.invoices.models import Invoice
from workbench.logbook.forms import LoggedCostForm, LoggedHoursForm
from workbench.logbook.models import LoggedCost, LoggedHours
from workbench.offers.forms import OfferForm
from workbench.offers.models import Offer
from workbench.offers.views import (
    ProjectOfferPDFView,
    offer_history,
    offer_history_pdf,
)
from workbench.planning.views import (
    campaign_planning,
    campaign_planning_external,
    planning_batch_update,
    project_planning,
    project_planning_external,
    project_planning_gantt_xlsx,
    project_planning_import,
)
from workbench.projects.forms import (
    BudgetTransferForm,
    CampaignDeleteForm,
    CampaignForm,
    CampaignSearchForm,
    OffersRenumberForm,
    ProjectCloseForm,
    ProjectedInvoicesProjectForm,
    ProjectForm,
    ProjectSearchForm,
    ReassignLogbookForm,
    ServiceForm,
    ServiceMergeForm,
    ServiceMoveForm,
)
from workbench.projects.models import BudgetTransfer, Campaign, Project, Service
from workbench.projects.views import (
    ProjectDetailView,
    ProjectInvoicedHoursView,
    ProjectProfitabilityView,
    ProjectProjectedInvoicesView,
    assign_service_type,
    cost_by_month_and_service_xlsx,
    logbook_batch_update,
    projects,
    select,
    services,
    set_order,
)


def autocomplete_filter(*, request, queryset):
    return (
        queryset.filter(closed_on__isnull=True)
        if request.GET.get("only_open")
        else queryset
    )


def service_autocomplete_filter(*, request, queryset):
    if request.GET.get("logging"):
        queryset = queryset.logging()

        # Order by pinned services first, then by the rest
        pinned_service_ids = request.user.pinned_services.values_list("id", flat=True)
        queryset = queryset.annotate(
            is_pinned=Case(
                When(id__in=pinned_service_ids, then=True),
                default=False,
                output_field=BooleanField(),
            )
        ).order_by("-is_pinned", "project__title", "title")

    return queryset


def service_autocomplete_details(service):
    # Services on several offers often share their title
    if service.offer:
        return f"{service.project}, {service.offer.title}"
    return str(service.project)


campaigns_only = feature_required(FEATURES.CAMPAIGNS)


urlpatterns = [
    path("offers/", include("workbench.offers.urls")),
    # Campaigns
    path(
        "campaigns/",
        campaigns_only(
            generic.ListView.as_view(
                model=Campaign, search_form_class=CampaignSearchForm
            )
        ),
        name="projects_campaign_list",
    ),
    path(
        "campaigns/autocomplete/",
        campaigns_only(
            generic.AutocompleteView.as_view(
                model=Campaign,
                queryset=Campaign.objects.select_related("owned_by"),
                filter=autocomplete_filter,
            )
        ),
        name="projects_campaign_autocomplete",
    ),
    path(
        "campaigns/<int:pk>/",
        campaigns_only(
            generic.DetailView.as_view(
                model=Campaign,
                queryset=Campaign.objects.select_related("owned_by", "customer"),
            )
        ),
        name="projects_campaign_detail",
    ),
    path(
        "campaigns/<int:pk>/statistics/",
        campaigns_only(
            generic.DetailView.as_view(
                model=Campaign, template_name_suffix="_statistics"
            )
        ),
        name="projects_campaign_statistics",
    ),
    path(
        "campaigns/create/",
        campaigns_only(
            generic.CreateView.as_view(form_class=CampaignForm, model=Campaign)
        ),
        name="projects_campaign_create",
    ),
    path(
        "campaigns/<int:pk>/update/",
        campaigns_only(
            generic.UpdateView.as_view(form_class=CampaignForm, model=Campaign)
        ),
        name="projects_campaign_update",
    ),
    path(
        "campaigns/<int:pk>/delete/",
        campaigns_only(
            generic.DeleteView.as_view(
                model=Campaign, delete_form_class=CampaignDeleteForm
            )
        ),
        name="projects_campaign_delete",
    ),
    path(
        "campaigns/<int:pk>/planning/",
        campaigns_only(campaign_planning),
        name="projects_campaign_planning",
    ),
    path(
        "campaigns/<int:pk>/external/",
        campaigns_only(campaign_planning_external),
        name="projects_campaign_planning_external",
    ),
    # Projects
    path(
        "",
        generic.ListView.as_view(model=Project, search_form_class=ProjectSearchForm),
        name="projects_project_list",
    ),
    path(
        "autocomplete/",
        generic.AutocompleteView.as_view(
            model=Project,
            queryset=Project.objects.select_related("owned_by"),
            filter=autocomplete_filter,
        ),
        name="projects_project_autocomplete",
    ),
    path("select/", select, name="projects_project_select"),
    path(
        "<int:pk>/",
        ProjectDetailView.as_view(),
        name="projects_project_detail",
    ),
    path(
        "<int:pk>/pin/",
        pin,
        {"model": Project, "attribute": "pinned_projects"},
        name="projects_project_pin",
    ),
    path(
        "<int:pk>/statistics/",
        generic.DetailView.as_view(model=Project, template_name_suffix="_statistics"),
        name="projects_project_statistics",
    ),
    path(
        "<int:pk>/profitability/",
        controlling_only(ProjectProfitabilityView.as_view()),
        name="projects_project_profitability",
    ),
    path(
        "<int:pk>/hours-for-invoicing/",
        ProjectInvoicedHoursView.as_view(),
        name="projects_project_hours_for_invoicing",
    ),
    path(
        "<int:pk>/cost-by-month-and-service-xlsx/",
        controlling_only(cost_by_month_and_service_xlsx),
        name="projects_project_cost_by_month_and_service_xlsx",
    ),
    path(
        "<int:pk>/planning/",
        project_planning,
        name="projects_project_planning",
    ),
    path(
        "<int:pk>/planning/gantt-xlsx/",
        project_planning_gantt_xlsx,
        name="projects_project_planning_gantt_xlsx",
    ),
    path(
        "<int:pk>/planning/import/",
        project_planning_import,
        name="projects_project_planning_import",
    ),
    path(
        "<int:pk>/planning/batch-update/",
        planning_batch_update,
        name="projects_project_planning_batch_update",
    ),
    path(
        "<int:pk>/external/",
        project_planning_external,
        name="projects_project_planning_external",
    ),
    path(
        "<int:pk>/offer-history/",
        controlling_only(offer_history),
        name="projects_project_offer_history",
    ),
    path(
        "<int:pk>/offer-history/<int:event_id>/pdf/",
        controlling_only(offer_history_pdf),
        name="projects_project_offer_history_pdf",
    ),
    path(
        "<int:pk>/offers-pdf/",
        controlling_only(ProjectOfferPDFView.as_view()),
        name="projects_project_offers_pdf",
    ),
    path(
        "<int:pk>/renumber-offers/",
        controlling_only(
            generic.UpdateView.as_view(
                form_class=OffersRenumberForm,
                model=Project,
                template_name_suffix="_renumber_offers",
            )
        ),
        name="projects_project_renumber_offers",
    ),
    path(
        "create/",
        generic.CreateView.as_view(form_class=ProjectForm, model=Project),
        name="projects_project_create",
    ),
    path(
        "<int:pk>/update/",
        generic.UpdateView.as_view(form_class=ProjectForm, model=Project),
        name="projects_project_update",
    ),
    path(
        "<int:pk>/close/",
        generic.UpdateView.as_view(
            form_class=ProjectCloseForm,
            model=Project,
            template_name="modalform.html",
            title=_("Close %(instance)s"),
        ),
        name="projects_project_close",
    ),
    path(
        "<int:pk>/projected-gross-margin/",
        feature_required(FEATURES.PROJECTED_GROSS_MARGIN)(
            generic.UpdateView.as_view(
                form_class=ProjectedInvoicesProjectForm,
                model=Project,
                template_name_suffix="_projected_invoices_form",
            )
        ),
        name="projects_project_projected_invoices",
    ),
    path(
        "<int:pk>/projected-gross-margin/list/",
        feature_required(FEATURES.PROJECTED_GROSS_MARGIN)(
            ProjectProjectedInvoicesView.as_view()
        ),
        name="projects_project_projected_invoices_list",
    ),
    path(
        "<int:pk>/logbook-batch-update-hours/",
        logbook_batch_update,
        {"model": LoggedHours},
        name="projects_project_logbook_batch_update_hours",
    ),
    path(
        "<int:pk>/logbook-batch-update-costs/",
        logbook_batch_update,
        {"model": LoggedCost},
        name="projects_project_logbook_batch_update_costs",
    ),
    path(
        "<int:pk>/delete/",
        generic.DeleteView.as_view(model=Project),
        name="projects_project_delete",
    ),
    path(
        "<int:pk>/createoffer/",
        controlling_only(
            generic.CreateRelatedView.as_view(
                model=Offer, form_class=OfferForm, related_model=Project
            )
        ),
        name="projects_project_createoffer",
    ),
    path(
        "<int:pk>/createinvoice/",
        controlling_only(
            generic.CreateRelatedView.as_view(
                model=Invoice,
                form_class=CreateProjectInvoiceForm,
                related_model=Project,
            )
        ),
        name="projects_project_createinvoice",
    ),
    # HOURS
    path(
        "<int:pk>/createhours/",
        generic.CreateRelatedView.as_view(
            model=LoggedHours, form_class=LoggedHoursForm, related_model=Project
        ),
        name="projects_project_createhours",
    ),
    # COSTS
    path(
        "<int:pk>/createcost/",
        generic.CreateRelatedView.as_view(
            model=LoggedCost, form_class=LoggedCostForm, related_model=Project
        ),
        name="projects_project_createcost",
    ),
    # Services
    path(
        "<int:pk>/createservice/",
        generic.CreateRelatedView.as_view(
            model=Service, form_class=ServiceForm, related_model=Project
        ),
        name="projects_project_createservice",
    ),
    path(
        "service/<int:pk>/",
        lambda request, pk: redirect(get_object_or_404(Service, pk=pk)),
        name="projects_service_detail",
    ),
    path(
        "service/<int:pk>/pin/",
        pin,
        {"model": Service, "attribute": "pinned_services"},
        name="projects_service_pin",
    ),
    path(
        "service/<int:pk>/update/",
        generic.UpdateView.as_view(model=Service, form_class=ServiceForm),
        name="projects_service_update",
    ),
    path(
        "service/<int:pk>/reassign-logbook/",
        generic.UpdateView.as_view(
            model=Service,
            form_class=ReassignLogbookForm,
            template_name="modalform.html",
            title=_("Reassign logbook entries of %(instance)s"),
        ),
        name="projects_service_reassign_logbook",
    ),
    path(
        "service/<int:pk>/merge/",
        generic.UpdateView.as_view(
            model=Service,
            form_class=ServiceMergeForm,
            template_name="modalform.html",
            title=_("Merge %(instance)s"),
        ),
        name="projects_service_merge",
    ),
    path(
        "service/<int:pk>/delete/",
        generic.DeleteView.as_view(
            model=Service, template_name="modal_confirm_delete.html"
        ),
        name="projects_service_delete",
    ),
    path(
        "service/<int:pk>/move/",
        generic.UpdateView.as_view(
            model=Service, form_class=ServiceMoveForm, template_name="modalform.html"
        ),
        name="projects_service_move",
    ),
    path(
        "service/<int:pk>/assign-service-type/",
        assign_service_type,
        name="projects_service_assign_service_type",
    ),
    path("service/set-order/", set_order, name="projects_service_set_order"),
    # Budget transfers
    path(
        "<int:pk>/createbudgettransfer/",
        controlling_only(
            generic.CreateRelatedView.as_view(
                model=BudgetTransfer,
                form_class=BudgetTransferForm,
                related_model=Project,
            )
        ),
        name="projects_project_createbudgettransfer",
    ),
    path(
        "budget-transfer/<int:pk>/",
        lambda request, pk: redirect(get_object_or_404(BudgetTransfer, pk=pk)),
        name="projects_budgettransfer_detail",
    ),
    path(
        "budget-transfer/<int:pk>/update/",
        controlling_only(
            generic.UpdateView.as_view(
                model=BudgetTransfer, form_class=BudgetTransferForm
            )
        ),
        name="projects_budgettransfer_update",
    ),
    path(
        "budget-transfer/<int:pk>/delete/",
        controlling_only(
            generic.DeleteView.as_view(
                model=BudgetTransfer, template_name="modal_confirm_delete.html"
            )
        ),
        name="projects_budgettransfer_delete",
    ),
    path(
        "<int:pk>/services/",
        services,
        name="projects_project_services",
    ),
    path("projects/", projects, name="projects_project_projects"),
    path(
        "service/autocomplete/",
        generic.AutocompleteView.as_view(
            model=Service,
            queryset=Service.objects.filter(
                project__closed_on__isnull=True
            ).select_related("project__owned_by", "offer"),
            filter=service_autocomplete_filter,
            label_from_instance=lambda service: (
                f"{service} ({service_autocomplete_details(service)})"
            ),
            title_from_instance=str,
            details_from_instance=service_autocomplete_details,
        ),
        name="projects_service_autocomplete",
    ),
]
