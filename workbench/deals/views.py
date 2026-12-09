from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _

from workbench.deals.forms import RelatedOfferForm, RelatedProjectForm
from workbench.deals.models import Deal


def add_offer(request, pk):
    deal = get_object_or_404(Deal, pk=pk)
    form = RelatedOfferForm(
        request.POST if request.method == "POST" else None, deal=deal, request=request
    )
    if form.is_valid():
        offer = form.save()
        messages.success(
            request,
            _("Successfully added the offer %(offer)s as a related offer.")
            % {"offer": offer},
        )
        return HttpResponse("OK", status=201)

    return render(
        request,
        "generic/select_object.html",
        {"form": form, "title": _("Link offer to %(deal)s") % {"deal": deal}},
    )


def remove_offer(request, pk):
    """Unlink an offer: at once, in a modal showing the warning for accepted
    offers"""
    deal = get_object_or_404(Deal, pk=pk)
    modal = request.headers.get("x-requested-with") == "XMLHttpRequest"
    if request.method != "POST" and not modal:
        return redirect(deal)
    form = RelatedOfferForm(
        request.POST if request.method == "POST" else request.GET,
        deal=deal,
        remove=True,
        request=request,
    )
    if request.method == "POST" and form.is_valid():
        offer = form.save()
        messages.success(
            request,
            _("Successfully removed the offer %(offer)s as a related offer.")
            % {"offer": offer},
        )
        return HttpResponse("OK", status=201) if modal else redirect(deal)
    if modal:
        if request.method != "POST":
            form.is_valid()
        return render(
            request,
            "generic/select_object.html",
            {"form": form, "title": _("Unlink offer from %(deal)s") % {"deal": deal}},
        )
    for error in form.errors.values():
        messages.error(request, " ".join(error))
    for warning in form.warnings.values():
        messages.warning(request, warning)
    return redirect(deal)


def add_project(request, pk):
    deal = get_object_or_404(Deal, pk=pk)
    form = RelatedProjectForm(
        request.POST if request.method == "POST" else None, deal=deal, request=request
    )
    if form.is_valid():
        project = form.save()
        messages.success(
            request,
            _("Successfully linked the project %(project)s.") % {"project": project},
        )
        return HttpResponse("OK", status=201)

    return render(
        request,
        "generic/select_object.html",
        {"form": form, "title": _("Link project to %(deal)s") % {"deal": deal}},
    )


def remove_project(request, pk):
    """Unlink a project in a modal showing the warnings: from accepted deals,
    and from open deals when its accepted offers then count on their own"""
    deal = get_object_or_404(Deal, pk=pk)
    modal = request.headers.get("x-requested-with") == "XMLHttpRequest"
    if request.method != "POST" and not modal:
        return redirect(deal)
    form = RelatedProjectForm(
        request.POST if request.method == "POST" else request.GET,
        deal=deal,
        remove=True,
        request=request,
    )
    if request.method == "POST" and form.is_valid():
        project = form.save()
        messages.success(
            request,
            _("Successfully unlinked the project %(project)s.") % {"project": project},
        )
        return HttpResponse("OK", status=201) if modal else redirect(deal)
    if modal:
        if request.method != "POST":
            form.is_valid()
        return render(
            request,
            "generic/select_object.html",
            {"form": form, "title": _("Unlink project from %(deal)s") % {"deal": deal}},
        )
    for error in form.errors.values():
        messages.error(request, " ".join(error))
    for warning in form.warnings.values():
        messages.warning(request, warning)
    return redirect(deal)
