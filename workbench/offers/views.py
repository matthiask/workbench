from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext

from workbench import generic
from workbench.accounts.models import User
from workbench.audit.models import audit_user_id
from workbench.offers.forms import OfferCopyForm, OfferDeleteForm, OfferSetStatusForm
from workbench.offers.history import YEARS, offer_states, state_by_event_id
from workbench.offers.models import Offer
from workbench.projects.models import Project
from workbench.tools.documents import (
    document_response,
    render_offer,
    render_offers,
    use_weasyprint,
)
from workbench.tools.modals import modal_redirect
from workbench.tools.pdf import offer_filename, offers_filename, pdf_response


class OfferPDFView(generic.DetailView):
    model = Offer

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        as_attachment = request.GET.get("disposition") == "attachment"
        signature_line = bool(request.GET.get("signature_line"))

        if use_weasyprint(request):
            return document_response(
                render_offer(self.object, signature_line=signature_line),
                offer_filename(self.object),
                as_attachment=as_attachment,
            )

        try:
            with pdf_response(
                offer_filename(self.object),
                as_attachment=request.GET.get("disposition") == "attachment",
            ) as (pdf, response):
                pdf.offer_pdf(
                    self.object, signature_line=request.GET.get("signature_line")
                )
        except Exception as exc:  # noqa: BLE001
            messages.error(
                request, gettext("Unable to generate the PDF: {}").format(exc)
            )
            return redirect(self.object)

        return response


class ProjectOfferPDFView(generic.DetailView):
    model = Project

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        offers = list(self.object.offers.not_declined().order_by("_code"))

        if not offers:
            messages.error(request, gettext("No offers in project."))
            return redirect(self.object)

        if use_weasyprint(request):
            return document_response(
                render_offers(
                    project=self.object,
                    offers=offers,
                    signature_line=bool(request.GET.get("signature_line")),
                ),
                offers_filename(self.object),
                as_attachment=request.GET.get("disposition") == "attachment",
            )

        with pdf_response(
            offers_filename(self.object),
            as_attachment=request.GET.get("disposition") == "attachment",
        ) as (pdf, response):
            pdf.offers_pdf(
                project=self.object,
                offers=offers,
                signature_line=request.GET.get("signature_line"),
            )

        return response


def offer_history(request, pk):
    """Earlier states of the project's offers, from the audit log"""
    project = get_object_or_404(Project, pk=pk)
    states = offer_states(project)
    users = User.objects.in_bulk({
        id for state in states if (id := audit_user_id(state.user_name))
    })
    return render(
        request,
        "projects/project_offer_history.html",
        {
            "object": project,
            "project": project,
            "years": YEARS,
            "states": [
                {
                    "state": state,
                    "user": users.get(audit_user_id(state.user_name))
                    or state.user_name,
                    "offers": [
                        {
                            "offer": offer,
                            "changed": offer.pk in state.changed_offer_ids,
                        }
                        for offer in state.offers(project)
                    ],
                }
                for state in states
            ],
        },
    )


def offer_history_pdf(request, pk, event_id):
    """The PDF of one or all offers of an earlier state"""
    project = get_object_or_404(Project, pk=pk)
    if not (state := state_by_event_id(project, event_id)):
        raise Http404
    offers = state.offers(project)
    as_attachment = request.GET.get("disposition") == "attachment"
    if offer_id := request.GET.get("offer"):
        offer = next((o for o in offers if str(o.pk) == offer_id), None)
        if offer is None:
            raise Http404
        if use_weasyprint(request):
            return document_response(
                render_offer(
                    offer, items=offer.history_items, version=state.created_at
                ),
                offer_filename(offer),
                as_attachment=as_attachment,
            )
        with pdf_response(offer_filename(offer), as_attachment=as_attachment) as (
            pdf,
            response,
        ):
            pdf.init_letter()
            pdf.process_offer(
                offer, items=offer.history_items, version=state.created_at
            )
            pdf.generate()
        return response

    offers = [offer for offer in offers if offer.status not in Offer.NOT_PURSUED]
    if not offers:
        messages.error(request, gettext("No offers in project."))
        return redirect(project.urls["offer_history"])
    if use_weasyprint(request):
        return document_response(
            render_offers(project=project, offers=offers, version=state.created_at),
            offers_filename(project),
            as_attachment=as_attachment,
        )
    with pdf_response(offers_filename(project), as_attachment=as_attachment) as (
        pdf,
        response,
    ):
        pdf.offers_pdf(project=project, offers=offers, version=state.created_at)
    return response


class OfferDeleteView(generic.DeleteView):
    delete_form_class = OfferDeleteForm

    def get_success_url(self):
        return self.object.project.get_absolute_url()


def copy_offer(request, pk):
    offer = get_object_or_404(Offer, pk=pk)
    form = OfferCopyForm(
        request.POST if request.method == "POST" else None,
        offer=offer,
        request=request,
    )
    if form.is_valid():
        new = offer.copy_to(project=form.cleaned_data["project"], owned_by=request.user)
        return modal_redirect(new.get_absolute_url())
    return render(
        request,
        "generic/select_object.html",
        {"form": form, "title": gettext("Copy %s to project") % offer},
    )


class OfferSetStatusView(generic.UpdateView):
    model = Offer
    form_class = OfferSetStatusForm
    template_name = "modalform.html"

    def get_context_data(self, **kwargs):
        kwargs.setdefault(
            "title",
            gettext("Set status: %(status)s")
            % {"status": dict(Offer.STATUS_CHOICES)[kwargs["form"].target_status]},
        )
        return super().get_context_data(**kwargs)
