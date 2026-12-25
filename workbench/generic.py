import contextlib
import json
from urllib.parse import urlsplit

import vanilla
from django.contrib import messages
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import NoReverseMatch
from django.utils.decorators import classonlymethod
from django.utils.functional import cached_property
from django.utils.text import capfirst
from django.utils.translation import gettext as _, gettext_lazy

from workbench.services.models import ServiceType
from workbench.tools.modals import (
    is_modal,
    modal_redirect,
    modal_saved,
    modal_saved_object,
    refused,
)


class ToolsMixin:
    title = None

    @classonlymethod
    def as_view(cls, **initkwargs):
        assert cls.model or initkwargs.get("model"), "model is required for view"
        return super().as_view(**initkwargs)

    @cached_property
    def default_service_types(self):
        return ServiceType.objects.all()

    @cached_property
    def default_service_types_json(self):
        return json.dumps({
            str(type.id): {
                "effort_type": type.title,
                "effort_rate": int(type.hourly_rate),
            }
            for type in self.default_service_types
        })

    def get_template_names(self):
        """
        Returns a list of template names to use when rendering the response.
        If `.template_name` is not specified, then defaults to the following
        pattern: "{app_label}/{model_name}{template_name_suffix}.html"
        """
        if self.template_name is not None:
            return [self.template_name]
        return [
            f"{self.model._meta.app_label}/{self.model._meta.object_name.lower()}{self.template_name_suffix}.html",
            "generic/object%s.html" % self.template_name_suffix,
        ]

    @property
    def meta(self):
        return self.model._meta

    def get_form(self, data=None, files=None, **kwargs):
        kwargs["request"] = self.request
        cls = self.get_form_class()
        return cls(data=data, files=files, **kwargs)

    def get_context_data(self, **kwargs):
        if self.title:
            kwargs.setdefault(
                "title",
                capfirst(
                    self.title
                    % {
                        "object": self.model._meta.verbose_name,
                        "instance": getattr(self, "object", None),
                    }
                ),
            )
        return super().get_context_data(**kwargs)


def ordered_unambiguously(queryset):
    """Entries whose other values are equal come in any order, a different
    one for each page: some would be repeated, others missing"""
    query = queryset.query
    ordering = query.order_by or (
        queryset.model._meta.ordering if query.default_ordering else ()
    )
    if {"pk", "-pk", "id", "-id"} & {o for o in ordering if isinstance(o, str)}:
        return queryset
    return queryset.order_by(*ordering, "pk")


class ListView(ToolsMixin, vanilla.ListView):
    paginate_by = 100
    search_form_class = None
    show_create_button = True

    @classonlymethod
    def as_view(cls, **initkwargs):
        assert cls.search_form_class or initkwargs.get("search_form_class"), (
            "search_form_class is required for list view"
        )
        return super().as_view(**initkwargs)

    def get(self, request, *args, **kwargs):
        self.search_form = self.search_form_class(request.GET, request=request)
        if not self.search_form.is_valid():
            messages.warning(request, _("Search form was invalid."))
            return HttpResponseRedirect("?error=1")

        if (
            set(request.GET)
            - set(self.search_form.fields)
            # Also see frontend/shortcuts.js
            # renderer: WeasyPrint for PDFs until it replaces reportlab
            - {"disposition", "error", "export", "page", "renderer"}
        ):
            messages.warning(request, _("Invalid parameters to form."))
            return HttpResponseRedirect("?error=1")

        if hasattr(self.search_form, "response"):
            response = self.search_form.response(request, self.get_queryset())
            if response:
                return response
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        # Search forms may add totals of all matches (not only of the page)
        self.filtered_queryset = ordered_unambiguously(
            self.search_form.filter(super().get_queryset())
        )
        return self.filtered_queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        if totals := getattr(self.search_form, "totals", None):
            context["totals"] = totals(self.filtered_queryset)
        # What depends on the objects of the page
        if page_context := getattr(self.search_form, "page_context", None):
            context |= page_context(self.filtered_queryset, context["object_list"])
        return context


class DetailView(ToolsMixin, vanilla.DetailView):
    def dispatch(self, request, *args, **kwargs):
        self.object = self.get_object()
        url = self.model.get_redirect_url(self.object, request)
        if url:
            return redirect(url)
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        context = self.get_context_data()
        return self.render_to_response(context)


class CreateView(ToolsMixin, vanilla.CreateView):
    title = gettext_lazy("Create %(object)s")

    def dispatch(self, request, *args, **kwargs):
        if not self.model.allow_create(request):
            return refused(request, "../")
        url = self.model.get_redirect_url(None, request)
        if url:
            return redirect(url)
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        self.object = form.save()
        messages.success(
            self.request,
            capfirst(
                _("%(class)s '%(object)s' has been created successfully.")
                % {"class": self.object._meta.verbose_name, "object": self.object}
            ),
        )

        if is_modal(self.request):
            response = modal_saved()
            # E.g. the timer selects the service it created
            response["X-Object-Id"] = self.object.pk
            return response
        return redirect(self.get_success_url())


class CreateAndUpdateView(CreateView):
    def get_success_url(self):
        return self.object.urls["update"]


class CreateRelatedView(CreateView):
    related_model = None

    def get_form(self, *args, **kwargs):
        instance = get_object_or_404(self.related_model, pk=self.kwargs.pop("pk"))
        attribute = self.related_model.__name__.lower()
        setattr(self, attribute, instance)
        kwargs[attribute] = instance
        return super().get_form(*args, **kwargs)


class UpdateView(ToolsMixin, vanilla.UpdateView):
    title = gettext_lazy("Update %(object)s")

    def dispatch(self, request, *args, **kwargs):
        self.object = self.get_object()
        if not self.object.allow_update(self.object, request):
            return refused(request, self.object)
        url = self.model.get_redirect_url(self.object, request)
        if url:
            return redirect(url)
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        form = self.get_form(instance=self.object)
        context = self.get_context_data(form=form)
        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        form = self.get_form(
            data=request.POST, files=request.FILES, instance=self.object
        )
        if form.is_valid():
            return self.form_valid(form)
        return self.form_invalid(form)

    def form_valid(self, form):
        self.object = form.save()
        messages.success(
            self.request,
            capfirst(
                _("%(class)s '%(object)s' has been updated successfully.")
                % {"class": self.object._meta.verbose_name, "object": self.object}
            ),
        )
        if is_modal(self.request):
            return modal_saved_object(self.request, self.object)
        return redirect(self.get_success_url())


class DeleteView(ToolsMixin, vanilla.DeleteView):
    delete_form_class = None
    title = gettext_lazy("Delete %(object)s")

    def dispatch(self, request, *args, **kwargs):
        self.object = self.get_object()
        allow_delete = self.object.allow_delete(self.object, request)
        if allow_delete is True:
            pass  # Fine!
        elif allow_delete is False:
            return refused(request, self.object)
        else:
            assert self.delete_form_class, (
                "delete_form_class must be set if allow_delete returns None"
            )

        url = self.model.get_redirect_url(self.object, request)
        if url:
            return redirect(url)
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        context = self.get_context_data()
        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        # Not available anymore afterwards
        own_urls = self._own_urls()
        success_url = self.get_success_url()
        if self.delete_form_class:
            form = self.delete_form_class(
                request.POST, instance=self.object, request=request
            )
            if form.is_valid():
                form.delete()
            else:
                context = self.get_context_data()
                context["form"] = form
                return self.render_to_response(context)
        else:
            form = None
            self.object.delete()

        # Delete forms may do something else, e.g. merge objects
        messages.success(
            self.request,
            getattr(form, "success_message", None)
            or capfirst(
                _("%(class)s '%(object)s' has been deleted successfully.")
                % {"class": self.model._meta.verbose_name, "object": self.object},
            ),
        )
        # Consequences of deleting which should be checked by hand
        for message in getattr(self.object, "delete_warnings", ()):
            messages.warning(self.request, message)
        success_url = getattr(form, "success_url", None) or success_url
        if is_modal(request):
            # The page of the deleted object can't be loaded again
            current = urlsplit(request.headers.get("HX-Current-URL", "")).path
            return modal_redirect(success_url) if current in own_urls else modal_saved()
        return redirect(success_url)

    def _own_urls(self):
        urls = set()
        for name in ["detail", "update", "delete"]:
            with contextlib.suppress(NoReverseMatch):
                urls.add(self.object.urls[name])
        return urls

    def get_context_data(self, **kwargs):
        if self.delete_form_class and self.request.method == "GET":
            kwargs["form"] = self.delete_form_class(
                instance=self.object, request=self.request
            )
        return super().get_context_data(**kwargs)

    def get_success_url(self):
        try:
            return self.model.urls["list"]
        except NoReverseMatch:
            # E.g. services: the page of their project or invoice
            return self.object.get_absolute_url().split("#")[0]


class AutocompleteView(ToolsMixin, vanilla.ListView):
    filter = None
    label_from_instance = str
    # Optional: the menu shows the title and the details in small on a second
    # line, the label is what the input shows after choosing
    title_from_instance = None
    details_from_instance = None

    def result(self, instance):
        result = {"label": self.label_from_instance(instance), "value": instance.pk}
        if self.title_from_instance:
            result["title"] = self.title_from_instance(instance)
        if self.details_from_instance:
            result["details"] = self.details_from_instance(instance)
        return result

    def get(self, request, *args, **kwargs):
        q = request.GET.get("q")
        queryset = self.get_queryset().search(q)
        queryset = (
            self.filter(queryset=queryset, request=request) if self.filter else queryset
        )
        return JsonResponse({
            "results": [self.result(instance) for instance in queryset[:50]]
            if q
            else []
        })
