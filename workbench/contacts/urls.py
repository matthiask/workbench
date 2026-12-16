from django.shortcuts import redirect
from django.urls import path
from django.utils.translation import gettext_lazy as _

from workbench import generic
from workbench.contacts.forms import (
    GroupForm,
    GroupSearchForm,
    OrganizationDeleteForm,
    OrganizationForm,
    OrganizationMergeForm,
    OrganizationPostalAddressForm,
    PersonDeleteForm,
    PersonForm,
    PersonMergeForm,
    PersonSearchForm,
)
from workbench.contacts.models import Group, Organization, Person
from workbench.contacts.views import (
    OrganizationListView,
    basecamp_newsletter_webhook,
    duplicates,
    merge,
    organization_duplicates,
    person_vcard,
    select,
)


def active_unless_looking_up(*, request, queryset):
    """Looking things up (list filters, ``include_archived``) also finds
    archived contacts, after the active ones; forms assigning contacts only
    propose active ones"""
    if request.GET.get("include_archived"):
        return queryset.order_by("is_archived", *queryset.model._meta.ordering)
    return queryset.active()


def autocomplete_filter(*, request, queryset):
    queryset = active_unless_looking_up(request=request, queryset=queryset)
    return (
        queryset.filter(organization__isnull=False)
        if request.GET.get("only_employees")
        else queryset
    )


urlpatterns = [
    path("", lambda request: redirect("contacts_person_list"), name="contacts"),
    path(
        "organizations/",
        OrganizationListView.as_view(),
        name="contacts_organization_list",
    ),
    path(
        "organizations/autocomplete/",
        generic.AutocompleteView.as_view(
            model=Organization,
            queryset=Organization.objects.all(),
            filter=active_unless_looking_up,
        ),
        name="contacts_organization_autocomplete",
    ),
    path(
        "organizations/<int:pk>/",
        generic.DetailView.as_view(model=Organization),
        name="contacts_organization_detail",
    ),
    path(
        "organizations/create/",
        generic.CreateView.as_view(form_class=OrganizationForm, model=Organization),
        name="contacts_organization_create",
    ),
    path(
        "organizations/<int:pk>/update/",
        generic.UpdateView.as_view(form_class=OrganizationForm, model=Organization),
        name="contacts_organization_update",
    ),
    path(
        "organizations/<int:pk>/delete/",
        generic.DeleteView.as_view(
            model=Organization, delete_form_class=OrganizationDeleteForm
        ),
        name="contacts_organization_delete",
    ),
    path(
        "organizations/<int:pk>/postal-address/",
        generic.UpdateView.as_view(
            model=Organization,
            form_class=OrganizationPostalAddressForm,
            title=_("Change a postal address of %(instance)s"),
        ),
        name="contacts_organization_postal_address",
    ),
    path(
        "organizations/duplicates/",
        organization_duplicates,
        name="contacts_organization_duplicates",
    ),
    path(
        "organizations/<int:pk>/merge/",
        merge,
        {"model": Organization, "form_class": OrganizationMergeForm},
        name="contacts_organization_merge",
    ),
    path(
        "people/",
        generic.ListView.as_view(model=Person, search_form_class=PersonSearchForm),
        name="contacts_person_list",
    ),
    path(
        "people/autocomplete/",
        generic.AutocompleteView.as_view(
            model=Person,
            queryset=Person.objects.select_related("organization"),
            filter=autocomplete_filter,
            label_from_instance=lambda person: person.name_with_organization,
        ),
        name="contacts_person_autocomplete",
    ),
    path("people/select/", select, name="contacts_person_select"),
    path("people/duplicates/", duplicates, name="contacts_person_duplicates"),
    path(
        "people/<int:pk>/",
        generic.DetailView.as_view(model=Person),
        name="contacts_person_detail",
    ),
    path(
        "people/create/",
        generic.CreateAndUpdateView.as_view(model=Person, form_class=PersonForm),
        name="contacts_person_create",
    ),
    path(
        "people/<int:pk>/update/",
        generic.UpdateView.as_view(form_class=PersonForm, model=Person),
        name="contacts_person_update",
    ),
    path(
        "people/<int:pk>/delete/",
        generic.DeleteView.as_view(model=Person, delete_form_class=PersonDeleteForm),
        name="contacts_person_delete",
    ),
    path(
        "people/<int:pk>/merge/",
        merge,
        {"model": Person, "form_class": PersonMergeForm},
        name="contacts_person_merge",
    ),
    path("people/<int:pk>/vcard/", person_vcard, name="contacts_person_vcard"),
    path(
        "groups/",
        generic.ListView.as_view(model=Group, search_form_class=GroupSearchForm),
        name="contacts_group_list",
    ),
    path(
        "groups/create/",
        generic.CreateView.as_view(model=Group, form_class=GroupForm),
        name="contacts_group_create",
    ),
    path(
        "groups/<int:pk>/update/",
        generic.UpdateView.as_view(model=Group, form_class=GroupForm),
        name="contacts_group_update",
    ),
    path(
        "groups/<int:pk>/delete/",
        generic.DeleteView.as_view(
            model=Group, template_name="modal_confirm_delete.html"
        ),
        name="contacts_group_delete",
    ),
    path(
        "newsletter-outreach/basecamp/",
        basecamp_newsletter_webhook,
        name="contacts_newsletter_outreach_basecamp",
    ),
]
