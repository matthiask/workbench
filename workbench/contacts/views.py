import json

from django.conf import settings
from django.contrib import messages
from django.db.models import Prefetch
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils.crypto import constant_time_compare
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from workbench.contacts.forms import OrganizationSearchForm, PersonAutocompleteForm
from workbench.contacts.merge import (
    possible_duplicates,
    possible_organization_duplicates,
)
from workbench.contacts.models import Organization, Person
from workbench.generic import ListView
from workbench.tools.modals import modal_or_redirect, modal_redirect
from workbench.tools.vcard import person_to_vcard, render_vcard_response


class OrganizationListView(ListView):
    model = Organization
    search_form_class = OrganizationSearchForm

    def get_queryset(self):
        return (
            super()
            .get_queryset()
            .prefetch_related(Prefetch("people", queryset=Person.objects.active()))
        )


def select(request):
    form = PersonAutocompleteForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        return modal_redirect(form.cleaned_data["person"].get_absolute_url())
    return render(
        request,
        "generic/select_object.html",
        {"form": form, "title": _("Jump to person")},
    )


def person_vcard(request, pk):
    person = get_object_or_404(Person, pk=pk)
    vcard = person_to_vcard(person).serialize()
    return render_vcard_response(request, vcard, subject=person.full_name)


def merge(request, pk, *, model, form_class):
    """Merge a duplicate into the contact to keep (``?into=`` preselects it)
    and go there (or to ``?next=``)"""
    instance = get_object_or_404(model, pk=pk)
    form = form_class(
        request.POST if request.method == "POST" else None,
        instance=instance,
        request=request,
        initial={"into": request.GET.get("into")},
    )
    if form.is_valid():
        keep = form.save()
        messages.success(
            request,
            _("%(duplicate)s has been merged into %(keep)s.")
            % {"duplicate": instance, "keep": keep},
        )
        url = request.GET.get("next")
        if not url_has_allowed_host_and_scheme(url, allowed_hosts=None):
            url = keep.get_absolute_url()
        return modal_or_redirect(request, url)
    return render(
        request,
        "modalform.html",
        {"form": form, "title": _("Merge %(instance)s") % {"instance": instance}},
    )


def duplicates(request):
    return render(
        request,
        "contacts/duplicates.html",
        {"groups": possible_duplicates()},
    )


def organization_duplicates(request):
    return render(
        request,
        "contacts/organization_duplicates.html",
        {"groups": possible_organization_duplicates()},
    )


@csrf_exempt
@require_POST
def basecamp_newsletter_webhook(request):
    """Basecamp to-do webhook for newsletter outreaches: completing approves
    them (rejects them without greeting), trashing rejects them."""
    from workbench.contacts import basecamp
    from workbench.contacts.outreach import (
        approve_from_basecamp_todo,
        logger,
        outreach_enabled,
        reject_from_basecamp_todo,
        todolist_matches_recording,
    )

    if not outreach_enabled():
        return HttpResponseForbidden("newsletter outreach disabled")

    # Login and CSRF exempt: without a secret nobody may approve
    secret = settings.NEWSLETTER_OUTREACH_WEBHOOK_SECRET
    if not secret or not constant_time_compare(request.GET.get("secret", ""), secret):
        return HttpResponseForbidden("invalid secret")

    try:
        payload = json.loads(request.body.decode() or "{}")
        kind = str(payload.get("kind") or "")
        recording = payload.get("recording") or {}
        parent_url = (recording.get("parent") or {}).get("app_url") or ""
        todo_id = int(recording.get("id") or 0)
    except AttributeError, TypeError, ValueError:
        # Not JSON, or something else than expected in it
        return JsonResponse({"error": "invalid json"}, status=400)

    if kind not in {"todo_completed", "todo_trashed"}:
        return JsonResponse({"ok": True, "ignored": kind})

    if not todolist_matches_recording(parent_url):
        return JsonResponse({"ok": True, "ignored": "todolist"})

    if not todo_id:
        return JsonResponse({"error": "missing todo id"}, status=400)

    if kind == "todo_trashed":
        outreach = reject_from_basecamp_todo(todo_id)
        return JsonResponse({
            "ok": True,
            "outreach_id": outreach.pk if outreach else None,
            "approved": False,
        })

    try:
        outreach = approve_from_basecamp_todo(todo_id)
    except basecamp.BasecampError:
        # Not approved yet, Basecamp delivers again
        logger.exception("Approving newsletter outreach of to-do %s failed", todo_id)
        return JsonResponse({"error": "Basecamp unavailable"}, status=502)
    return JsonResponse({
        "ok": True,
        "outreach_id": outreach.pk if outreach else None,
        "approved": bool(outreach and outreach.send_approved),
    })
