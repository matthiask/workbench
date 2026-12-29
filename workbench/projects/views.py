import datetime as dt
from collections import defaultdict
from decimal import Decimal

from django.contrib import messages
from django.db.models import F
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from xlsxdocument import XLSXDocument

from workbench import generic
from workbench.accounts.features import FEATURES
from workbench.invoices.models import Invoice, Service as InvoiceService
from workbench.logbook.forms import LogbookBatchForm
from workbench.logbook.models import HOURS_FOR_INVOICING, LoggedCost, LoggedHours
from workbench.projects.charts import budget_chart, projected_vs_invoiced_chart
from workbench.projects.forms import ProjectAutocompleteForm
from workbench.projects.models import Project, Service
from workbench.reporting.squeeze import (
    project_gross_margin,
    third_party_costs_components,
)
from workbench.reporting.utils import accepted_offers_by_project
from workbench.services.models import ServiceType
from workbench.templatetags.workbench import h
from workbench.tools.formats import Z1, Z2, local_date_format
from workbench.tools.modals import modal_redirect
from workbench.tools.validation import query_id


PROJECTED_INVOICE_LEEWAY = Decimal(1000)


def _add_months(day, months):
    month = day.month - 1 + months
    return day.replace(year=day.year + month // 12, month=month % 12 + 1, day=1)


def projected_invoices_timeline(projected_invoices, *, today=None):
    """Projected invoices from last month up to two months ahead one by one,
    earlier ones summed up and later ones summed up per quarter"""
    this_month = (today or dt.date.today()).replace(day=1)
    since, until = _add_months(this_month, -1), _add_months(this_month, 3)

    rows = []
    groups = {}

    def add_to_group(key, label, pi):
        if key not in groups:
            groups[key] = {"label": label, "gross_margin": Z2, "count": 0}
            rows.append(groups[key])
        groups[key]["gross_margin"] += pi.gross_margin
        groups[key]["count"] += 1

    for pi in sorted(projected_invoices, key=lambda pi: pi.invoiced_on):
        if pi.invoiced_on < since:
            add_to_group(
                "earlier",
                _("until %s") % local_date_format(since - dt.timedelta(days=1)),
                pi,
            )
        elif pi.invoiced_on < until:
            rows.append({
                "label": local_date_format(pi.invoiced_on),
                "gross_margin": pi.gross_margin,
                "count": 1,
                "description": pi.description,
            })
        else:
            quarter = (pi.invoiced_on.month - 1) // 3 + 1
            year = pi.invoiced_on.year
            add_to_group((year, quarter), f"Q{quarter} {year}", pi)
    return rows


class ProjectDetailView(generic.DetailView):
    model = Project
    queryset = Project.objects.select_related(
        "owned_by", "customer", "contact__organization"
    ).prefetch_related("projected_invoices")

    def _logged_gross_margin(self, grouped_services):
        """The logbook value without third party costs (the larger of those
        logged and invoiced), compared with gross margins"""
        invoiced, logged = third_party_costs_components([self.object.id])
        return grouped_services["total_logged_cost"] - max(
            invoiced[self.object.id], logged[self.object.id]
        )

    def get_context_data(self, **kwargs):
        projected_invoices_total = sum(
            pi.gross_margin for pi in self.object.projected_invoices.all()
        )
        grouped_services = self.object.grouped_services

        squeeze = project_gross_margin(self.object)
        accepted_offers = accepted_offers_by_project([self.object.id])[self.object.id]

        # Projected invoices are entered as gross margin, that is, after
        # discounts and without third party costs. Compare them to the gross
        # margin of services and accepted offers, not to their totals.
        services_gross_margin = (
            grouped_services["total_service_cost"]
            - grouped_services["total_discount"]
            - grouped_services["total_service_third_party_costs"]
        )
        # Budget retainers are sold, releasing them is internal: projections
        # of projects with retainers are compared to what has been sold
        has_retainer = bool(grouped_services["budget_retainer_total"])
        projection_basis_is_sold = (
            has_retainer and squeeze["offered"] >= services_gross_margin
        )
        projection_basis = (
            squeeze["offered"] if projection_basis_is_sold else services_gross_margin
        )
        # Budget transferred in covers work like invoices, projections only
        # concern this project's invoices; transfers out leave less covered
        # (the budget of the services stays, it's invoiced here)
        budget_adjustment = squeeze["budget_adjustment"]
        projection_left = projection_basis - max(budget_adjustment, Z2)
        projected_warning = None
        if not self.object.closed_on and (
            grouped_services["total_service_cost"] or has_retainer
        ):
            if (
                not projected_invoices_total
                and not squeeze["invoiced"]
                and projection_left > 0
            ):
                projected_warning = "no_projected"
            # What has been invoiced beyond the budget may have been projected
            elif projected_invoices_total > max(projection_left, squeeze["invoiced"]):
                projected_warning = "exceeds_service_cost"
            elif (
                projection_left - projected_invoices_total > PROJECTED_INVOICE_LEEWAY
                and projection_left > squeeze["invoiced"]
            ):
                projected_warning = "incomplete"
            elif (
                accepted_offers["total"]
                and projected_invoices_total
                - max(squeeze["offered"], squeeze["invoiced"])
                > PROJECTED_INVOICE_LEEWAY
            ):
                projected_warning = "exceeds_accepted_offer"
        elif (
            not self.object.closed_on
            and not grouped_services["total_service_cost"]
            and self.object.type != Project.INTERNAL
            and self._logged_gross_margin(grouped_services)
            - max(squeeze["invoiced"], projected_invoices_total)
            - budget_adjustment
            > PROJECTED_INVOICE_LEEWAY
        ):
            projected_warning = "no_projected_unbudgeted"

        return super().get_context_data(
            squeeze=squeeze,
            budget_chart=budget_chart(self.object)
            if self.request.user.features[FEATURES.CONTROLLING]
            else None,
            projected_invoices_timeline=projected_invoices_timeline(
                self.object.projected_invoices.all()
            ),
            projected_invoices_total=projected_invoices_total,
            projected_warning=projected_warning,
            services_gross_margin=services_gross_margin,
            projection_basis_is_sold=projection_basis_is_sold,
            accepted_offers_total=accepted_offers["total"],
            accepted_offers_third_party_costs=accepted_offers["total"]
            - squeeze["offered"],
            gs=grouped_services,
            # Offers which services are moved into (see move_services())
            service_targets=[
                offer
                for offer, _data in grouped_services["offers"]
                if offer and offer.services_changeable and not offer.work_completed_on
            ],
            **kwargs,
        )


class ProjectProjectedInvoicesView(generic.DetailView):
    model = Project
    template_name_suffix = "_projected_invoices_list"

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            chart=projected_vs_invoiced_chart(self.object), **kwargs
        )


class ProjectProfitabilityView(generic.DetailView):
    model = Project
    template_name_suffix = "_profitability"

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            squeeze=project_gross_margin(self.object), **kwargs
        )


class ProjectInvoicedHoursView(generic.DetailView):
    """Logged hours whose invoiced hours differ from the time spent, for
    sanity checks by the project's owner"""

    model = Project
    template_name_suffix = "_hours_for_invoicing"

    def get_context_data(self, **kwargs):
        entries = (
            LoggedHours.objects
            .filter(service__project=self.object, hours_for_invoicing__isnull=False)
            .exclude(hours_for_invoicing=F("hours"))
            .annotate(difference=F("hours_for_invoicing") - F("hours"))
            .select_related("rendered_by", "service")
            .order_by("-difference", "-rendered_on", "-pk")
        )
        more = [entry for entry in entries if entry.difference > 0]
        less = [entry for entry in entries if entry.difference < 0][::-1]
        return super().get_context_data(
            groups=[
                (title, group, sum((entry.difference for entry in group), Z1))
                for title, group in [
                    (_("Worth more than the time spent"), more),
                    (_("Worth less than the time spent"), less),
                ]
                if group
            ],
            **kwargs,
        )


def select(request):
    form = ProjectAutocompleteForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        data = form.cleaned_data
        return modal_redirect(
            data["service"].get_absolute_url()
            if data["service"]
            else data["project"].get_absolute_url()
        )
    return render(
        request,
        "generic/select_object.html",
        {
            "form": form,
            "title": _("Jump to project"),
            "links": [
                {
                    "title": h(project),
                    "url": project.get_absolute_url(),
                    "modal": False,
                    "shortcut": (idx + 1) % 10 if idx < 10 else None,
                    "is_pinned": getattr(project, "is_pinned", False),
                }
                for idx, project in enumerate(request.user.active_projects)
            ],
        },
    )


@require_POST
def assign_service_type(request, pk):
    service = get_object_or_404(
        Service.objects.select_related("offer", "project"), pk=pk
    )
    if (
        not (value := request.POST.get("service_type", "")).isascii()
        or not value.isdigit()
    ):
        raise Http404
    service_type = get_object_or_404(ServiceType, pk=value)

    # The rules of the service form
    if error := (
        (
            service.offer
            and service.offer.status > service.offer.SERVICE_GROUP
            and _("Cannot change a service bound to an offer which has been sent.")
        )
        or (
            service.project.flat_rate is not None
            and _("The project has a flat rate, its services use it.")
        )
        or (
            service.is_invoiced
            and _(
                "This service has been invoiced already,"
                " its effort type and rate cannot be changed."
            )
        )
        or service.discount_error(
            remaining=Z2
            if service.is_optional
            else (service.cost or Z2)
            + (service.effort_hours or Z1) * service_type.hourly_rate
        )
    ):
        messages.error(request, error)
        return redirect(service)

    service.effort_type = service_type.title
    service.effort_rate = service_type.hourly_rate
    service.save()
    messages.success(
        request,
        _("%(class)s '%(object)s' has been updated successfully.")
        % {"class": service._meta.verbose_name, "object": service},
    )
    return redirect(service)


def set_order(request):
    """Services and headings (``heading-<id>``) of an offer, or the services
    without offer of a project, in their new order"""
    from workbench.offers.models import Offer, OfferHeading, save_positions

    keys = []  # (model, id)
    for id in request.POST.getlist("ids"):
        model, _sep, pk = id.rpartition("-")
        if pk.isdecimal() and len(pk) <= 10 and model in {"", "heading"}:
            keys.append((OfferHeading if model else Service, int(pk)))
    service_ids = [pk for model, pk in keys if model is Service]
    heading_ids = [pk for model, pk in keys if model is OfferHeading]
    objects = {
        Service: Service.objects.in_bulk(service_ids),
        OfferHeading: OfferHeading.objects.in_bulk(heading_ids),
    }
    # Services of offers which have been sent stay as they were sent
    if (
        Service.objects
        .filter(id__in=service_ids)
        .exclude(id__in=Service.objects.editable())
        .exists()
        or OfferHeading.objects
        .filter(id__in=heading_ids)
        .exclude(offer__status__in=[Offer.IN_PREPARATION, Offer.SERVICE_GROUP])
        .exists()
    ):
        return HttpResponse(
            _("Services of offers which have been sent can't be reordered."),
            status=403,
        )
    items = [item for model, pk in keys if (item := objects[model].get(pk))]
    if "offer" in request.POST:
        error = move_services(request, items, offer=request.POST["offer"])
        if error:
            return HttpResponse(error, status=403)
    save_positions(items)
    return HttpResponse("OK", status=202)  # Accepted


def move_services(request, items, *, offer):
    """Move the services among ``items`` (in the order of the offer or of
    the services without offer, ``offer`` is the offer's ID or empty) which
    don't belong there yet, or return an error"""
    from workbench.offers.models import Offer, OfferHeading

    target = (
        Offer.objects.filter(pk=offer).first()
        if offer.isascii() and offer.isdigit()
        else None
    )
    if offer and not target:
        return _("Services can only be moved to offers of their project.")
    moved = [
        item
        for item in items
        if isinstance(item, Service) and item.offer_id != getattr(target, "pk", None)
    ]
    if not moved:
        return None
    if not request.user.features[FEATURES.CONTROLLING]:
        return _("Moving services to another offer requires controlling.")
    projects = {item.project_id for item in items if isinstance(item, Service)}
    if (
        (target and target.project_id not in projects)
        or len(projects) != 1
        or any(
            isinstance(item, OfferHeading) and item.offer != target for item in items
        )
    ):
        return _("Services can only be moved to offers of their project.")
    if target and not target.services_changeable:
        return _("Services can't be moved to offers which have been sent.")
    if target and target.work_completed_on:
        return _(
            "The work of the offer %(offer)s has been completed on"
            " %(date)s, its services can't be logged on anymore."
        ) % {"offer": target, "date": local_date_format(target.work_completed_on)}
    for service in moved:
        if error := service.retainer_error(target):
            return error
    # Offers' discounts can't be larger than their subtotal
    for source in {service.offer for service in moved if service.offer}:
        remaining = source.subtotal - sum(
            (
                service.service_cost
                for service in moved
                if service.offer == source and not service.is_optional
            ),
            Z2,
        )
        if source.discount > remaining:
            return _(
                "The discount of the offer %(offer)s would be larger than its subtotal."
            ) % {"offer": source}
    for service in moved:
        service.offer = target
        service.save()
    return None


def services(request, pk):
    project = get_object_or_404(Project, pk=pk)
    offers = {None: {"label": _("Not offered yet"), "options": []}}
    for service in project.services.logging().select_related("offer__owned_by"):
        if service.offer not in offers:
            offers[service.offer] = {"label": str(service.offer), "options": []}
        offers[service.offer]["options"].append({
            "label": str(service),
            "value": service.id,
        })

    return JsonResponse({
        "id": project.id,
        "code": project.code,
        "title": project.title,
        "owned_by": project.owned_by.get_short_name(),
        "customer_id": project.customer_id,
        "services": [data for offer, data in sorted(offers.items()) if data["options"]],
    })


def projects(request):
    return JsonResponse({
        "projects": [
            {"label": str(project), "value": project.pk}
            for project in request.user.active_projects
        ],
    })


def cost_by_month_and_service_xlsx(request, pk):
    project = get_object_or_404(Project, pk=pk)
    project_costs = defaultdict(lambda: Z2)
    service_costs = defaultdict(lambda: defaultdict(lambda: Z2))
    offer_costs = defaultdict(lambda: defaultdict(lambda: Z2))

    service_budget = {}
    offer_budget = defaultdict(lambda: Z2)

    service_invoiced = defaultdict(lambda: Z2)
    offer_invoiced = defaultdict(lambda: Z2)

    offers = defaultdict(set)
    months = set()

    # Budgeted work and costs like on the project page (docs/metrics.md):
    # budgeted services before discounts, accepted budget retainers with
    # their total
    for service in Service.objects.filter(project=project).select_related("offer"):
        if service.is_budgeted:
            service_budget[service] = service.service_cost
            offer_budget[service.offer] += service.service_cost
            if not service.offer:
                offers[None].add(service)
        # Declined offers only appear when work was logged or invoiced on
        # them, below
        if service.offer and not service.offer.is_declined:
            offers[service.offer].add(service)
            if service.offer.is_budget_retainer and service.offer.is_accepted:
                offer_budget[service.offer] = service.offer.total_excl_tax

    # Sent and paid invoices, all their lines (also of services without offer)
    for service in InvoiceService.objects.filter(
        invoice__project=project,
        invoice__status__in=Invoice.INVOICED_STATUSES,
        project_service__isnull=False,
    ).select_related("project_service__offer"):
        service_invoiced[service.project_service] += service.service_cost
        offer = service.project_service.offer
        offers[offer].add(service.project_service)
        if offer:
            offer_invoiced[offer] += service.service_cost

    for hours in (
        LoggedHours.objects
        .filter(service__project=project)
        .annotate(hours_to_invoice=HOURS_FOR_INVOICING)
        .select_related("service__offer")
    ):
        month = hours.rendered_on.replace(day=1)
        months.add(month)

        c = (hours.service.effort_rate or 0) * hours.hours_to_invoice
        project_costs[month] += c
        service_costs[hours.service][month] += c
        offer_costs[hours.service.offer][month] += c
        offers[hours.service.offer].add(hours.service)

    for cost in LoggedCost.objects.filter(service__project=project).select_related(
        "service__offer"
    ):
        month = cost.rendered_on.replace(day=1)
        months.add(month)

        project_costs[month] += cost.cost
        service_costs[cost.service][month] += cost.cost
        offer_costs[cost.service.offer][month] += cost.cost
        offers[cost.service.offer].add(cost.service)

    months = sorted(months)
    gs = project.grouped_services

    rows = []
    rows.extend((
        [_("Cost by month and service")],
        ["", _("Logged work and costs"), "", _("Logged work and costs")]
        + [local_date_format(month, fmt="F Y") for month in months]
        + [_("Budgeted work and costs"), _("Invoiced excl. tax")],
        [_("project")],
        [project, sum(project_costs.values()), "", ""]
        + [project_costs.get(month) for month in months]
        + [
            # Services without offer release budget retainers first
            gs["total_service_cost"] + max(gs["budget_retainment"], Z2),
            # All invoices, the rows below only the lines of services
            project.project_invoices_total_excl_tax,
        ],
        [],
        [_("offer or service group"), "", _("service"), ""],
    ))

    for offer, services in sorted(offers.items()):
        rows.append(
            [
                offer,
                sum(offer_costs[offer].values()),
                "",
                "",
            ]
            + [offer_costs[offer].get(month) for month in months]
            + [
                offer_budget[offer],
                offer_invoiced[offer],
            ]
        )
        rows.extend(
            [
                "",
                "",
                service,
                sum(service_costs[service].values()),
            ]
            + [service_costs[service].get(month) for month in months]
            + [
                service_budget.get(service),
                service_invoiced[service],
            ]
            for service in sorted(services)
        )
        rows.append([])

    xlsx = XLSXDocument()
    xlsx.add_sheet(_("Statistics"))
    xlsx.table(None, rows)
    return xlsx.to_response(f"project-{project.id}.xlsx")


def logbook_batch_update(request, pk, *, model):
    project = get_object_or_404(Project, pk=pk)
    if project.closed_on:
        messages.error(request, _("Cannot move logbook entries of closed projects."))
        return redirect(project)
    queryset = model.objects.filter(service__project=project).select_related(
        "rendered_by", "service"
    )

    if service := request.GET.get("service"):
        queryset = queryset.filter(service=query_id(service))

    kw = {
        "data": request.POST if request.method == "POST" else None,
        "request": request,
        "project": project,
        "entries": queryset,
    }
    form = LogbookBatchForm(**kw)
    if form.is_valid():
        form.process()
        return redirect(project)

    return render(
        request,
        "projects/logbook_batch_update.html",
        {"form": form, "project": project, "title": _("Logbook batch update")},
    )
