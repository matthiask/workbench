from django import forms
from django.contrib import messages
from django.utils.translation import gettext_lazy as _

from workbench.contacts.models import Organization, Person, unarchive_organization
from workbench.hosting.models import (
    Server,
    Site,
    SiteContact,
    parse_host_name,
    parse_host_names,
    removing_last_outage_contact,
)
from workbench.tools.forms import Autocomplete, Form, ModelForm, Textarea, add_prefix


class SiteSearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    s = forms.ChoiceField(
        choices=[
            ("", _("Active")),
            ("problems", _("With problems")),
            ("archived", _("Archived")),
            ("all", _("All")),
        ],
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    server = forms.ModelChoiceField(
        queryset=Server.objects.all(),
        required=False,
        empty_label=_("All servers"),
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )
    org = forms.ModelChoiceField(
        queryset=Organization.objects.all(),
        required=False,
        widget=Autocomplete(model=Organization, include_archived=True),
        label="",
    )

    def filter(self, queryset):
        data = self.cleaned_data
        queryset = queryset.search(data.get("q") or "")
        if data.get("s") == "problems":
            queryset = queryset.with_problems()
        elif data.get("s") == "archived":
            queryset = queryset.filter(is_archived=True)
        elif data.get("s") != "all":
            queryset = queryset.active()
        queryset = self.apply_renamed(queryset, "server", "server")
        queryset = self.apply_renamed(queryset, "org", "customer")
        return (
            queryset
            .with_problem_flags()
            .select_related("server", "customer", "owned_by")
            .prefetch_related("contacts__person")
        )


class ServerSearchForm(Form):
    q = forms.CharField(
        required=False,
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": _("Search")}
        ),
        label="",
    )
    s = forms.ChoiceField(
        choices=[("", _("Active")), ("archived", _("Archived")), ("all", _("All"))],
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="",
    )

    def filter(self, queryset):
        queryset = queryset.search(self.cleaned_data.get("q") or "")
        if self.cleaned_data.get("s") == "archived":
            return queryset.filter(is_archived=True)
        if self.cleaned_data.get("s") != "all":
            return queryset.filter(is_archived=False)
        return queryset


@add_prefix("modal")
class ServerForm(ModelForm):
    warn_if_changed_since_loaded = True

    class Meta:
        model = Server
        fields = ["title", "notes", "is_archived"]
        widgets = {"notes": Textarea}

    def clean_title(self):
        """The APIs find servers by their title"""
        title = self.cleaned_data["title"]
        if Server.objects.filter(title__iexact=title).exclude(pk=self.instance.pk):
            raise forms.ValidationError(_("A server with this title exists already."))
        return title

    def clean(self):
        data = super().clean()
        if (
            self.instance.pk
            and "is_archived" in self.changed_data
            and data.get("is_archived")
            and (sites := list(self.instance.sites.filter(is_archived=False)))
        ):
            self.add_warning(
                _("The server still has active sites: %s.")
                % ", ".join(site.title for site in sites),
                code="server-has-active-sites",
            )
        return data


class SiteForm(ModelForm):
    user_fields = default_to_current_user = ("owned_by",)
    warn_if_changed_since_loaded = True

    class Meta:
        model = Site
        fields = [
            "title",
            "domains",
            "server",
            "customer",
            "owned_by",
            "password_manager_url",
            "no_invoice_reason",
            "notes",
            "is_archived",
        ]
        widgets = {
            "customer": Autocomplete(model=Organization),
            "domains": Textarea({"rows": 2}),
            "notes": Textarea,
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["server"].queryset = Server.objects.filter(
            is_archived=False
        ) | Server.objects.filter(pk=self.instance.server_id)
        if not self.instance.pk:
            self.fields.pop("is_archived")
            for field in ["customer", "server"]:
                if value := self.request.GET.get(field):
                    self.initial.setdefault(field, value)

    def _in_use_again(self):
        """Sites active again use their customer again"""
        return (
            not self.instance.is_archived
            and Site.objects.filter(pk=self.instance.pk, is_archived=True).exists()
        )

    def save(self, commit=True):  # noqa: FBT002
        reactivated = self.instance.pk and self._in_use_again()
        instance = super().save(commit=commit)
        if reactivated:
            # Their contacts for outages are needed again too
            for contact in instance.contacts.filter(
                role=SiteContact.OUTAGE, person__is_archived=True
            ).select_related("person"):
                contact.person.is_archived = False
                contact.person.save()
                unarchived = [contact.person]
                if organization := unarchive_organization(contact.person):
                    unarchived.append(organization)
                for value in unarchived:
                    messages.info(
                        self.request,
                        _("%(organization)s has been unarchived.")
                        % {"organization": value},
                    )
        return instance

    def clean_title(self):
        return parse_host_name(self.cleaned_data["title"])

    def clean(self):
        data = super().clean()
        if "title" in self.changed_data and (title := data.get("title")):
            warnings = [
                (
                    _(
                        "An archived site on %(server)s (ID %(id)s) has this"
                        " title already."
                    )
                    if site.is_archived
                    else _(
                        "Another site on %(server)s (ID %(id)s) has this title already."
                    )
                )
                % {"server": site.server, "id": site.pk}
                for site in Site.objects
                .filter(title__iexact=title)
                .exclude(pk=self.instance.pk)
                .select_related("server")
                .order_by("is_archived", "pk")
            ]
            if warnings:
                self.add_warning(" ".join(warnings), code="duplicate-site")
        # Active sites run on a server
        if (
            not data.get("is_archived")
            and (server := data.get("server"))
            and server.is_archived
            # New or reactivated (the instance isn't updated yet)
            and (not self.instance.pk or self.instance.is_archived)
        ):
            self.add_warning(
                _("The server %(server)s has been archived.") % {"server": server},
                code="archived-server",
            )
        # Archived sites have no problems and the recurring invoices keep
        # billing the customer
        if (
            self.instance.pk
            and (
                ("is_archived" in self.changed_data and data.get("is_archived"))
                or "customer" in self.changed_data
            )
            and (running := self.instance.running_invoices())
        ):
            self.add_warning(
                running_invoices_warning(running), code="site-has-recurring-invoices"
            )
        if (
            self.instance.pk
            and "customer" in self.changed_data
            and (
                people := [
                    contact.person
                    for contact in self.instance.contacts
                    .filter(
                        person__organization=self.instance.customer_id,
                        person__is_archived=False,
                    )
                    .select_related("person__organization")
                    .order_by("person__family_name", "person__given_name", "pk")
                ]
            )
        ):
            self.add_warning(
                _(
                    "The site's contacts work at the old customer: %s. Replace"
                    " them if they aren't responsible anymore."
                )
                % ", ".join(person.full_name for person in people),
                code="site-contacts-old-customer",
            )
        return data

    def clean_domains(self):
        """One host name per line, also those separated by spaces or commas"""
        return "\n".join(parse_host_names(self.cleaned_data["domains"]))


def running_invoices_warning(running):
    return _(
        "The site has running recurring invoices: %s. End them or change them too."
    ) % ", ".join(str(invoice) for invoice in running)


class SiteDeleteForm(ModelForm):
    """Deleting a site with running recurring invoices warns, they only lose
    their site"""

    class Meta:
        model = Site
        fields = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if running := self.instance.running_invoices():
            self.add_warning(
                running_invoices_warning(running), code="site-has-recurring-invoices"
            )

    def delete(self):
        self.instance.delete()


@add_prefix("modal")
class SiteContactForm(ModelForm):
    """Changing the role of the last active contact for outages of an active
    site warns like removing it"""

    used_contacts = ("person",)

    class Meta:
        model = SiteContact
        fields = ["person", "role"]
        widgets = {
            "person": Autocomplete(model=Person),
            "role": forms.RadioSelect,
        }

    def __init__(self, *args, **kwargs):
        self.site = kwargs.pop("site", None) or kwargs["instance"].site
        super().__init__(*args, **kwargs)
        self.instance.site = self.site
        self.fields["role"].choices = SiteContact.ROLE_CHOICES
        if not self.instance.pk:
            self.initial.setdefault("role", SiteContact.OUTAGE)

    def clean(self):
        data = super().clean()
        if (
            data.get("person")
            and data.get("role")
            and SiteContact.objects
            .filter(site=self.site, person=data["person"], role=data["role"])
            .exclude(pk=self.instance.pk)
            .exists()
        ):
            raise forms.ValidationError(
                _("This person is already a contact of the site with this role.")
            )
        # Archived people are unarchived when saving, they stay contacts
        if (
            self.instance.pk
            and data.get("role") != SiteContact.OUTAGE
            and (warning := removing_last_outage_contact(self.site, [self.instance.pk]))
        ):
            self.add_warning(warning, code="last-outage-contact")
        return data


class SiteContactDeleteForm(ModelForm):
    """Removing the last contact for outages of an active site warns"""

    class Meta:
        model = SiteContact
        fields = []

    def clean(self):
        data = super().clean()
        if warning := removing_last_outage_contact(
            self.instance.site, [self.instance.pk]
        ):
            self.add_warning(warning, code="last-outage-contact")
        return data

    def delete(self):
        self.instance.delete()
