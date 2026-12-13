"""The search across projects, contacts, invoices, offers, deals and
hosting"""

from typing import Literal
from urllib.parse import urlencode

from django.db.models import Case, Q, Value, When
from django.urls import reverse
from django.utils.text import capfirst
from ninja import Field, Query, Router, Schema

from workbench.accounts.features import FEATURES
from workbench.contacts.models import Organization, Person
from workbench.deals.models import Deal
from workbench.hosting.models import Server, Site
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.offers.models import Offer
from workbench.projects.models import Campaign, Project


# The nouns of the wb command line interface
NOUNS = {
    Project: "projects",
    Campaign: "campaigns",
    Organization: "organizations",
    Person: "people",
    Invoice: "invoices",
    RecurringInvoice: "recurring-invoices",
    Offer: "offers",
    Deal: "deals",
    Site: "sites",
    Server: "servers",
}


def open_first(queryset, open_q):
    """Lists open (or active) objects before closed (or archived) ones,
    otherwise keeps the order"""
    ordering = queryset.query.order_by or queryset.model._meta.ordering
    return queryset.alias(
        _closed_last=Case(When(open_q, then=Value(0)), default=Value(1))
    ).order_by("_closed_last", *ordering)


def search_sources(user):
    """The querysets the user may search; open projects, offers, deals and
    invoices first"""
    sources = [
        open_first(
            Project.objects.select_related("owned_by"), Q(closed_on__isnull=True)
        )
    ]
    if user.features[FEATURES.CAMPAIGNS]:
        sources.append(Campaign.objects.select_related("owned_by"))
    # Archived contacts are marked as such (``__str__``), after active ones
    sources.extend([
        open_first(Organization.objects.all(), Q(is_archived=False)),
        open_first(Person.objects.select_related("organization"), Q(is_archived=False)),
    ])
    if user.features[FEATURES.CONTROLLING]:
        sources.extend([
            open_first(
                Invoice.objects.select_related("project", "owned_by"),
                Q(status__in=(Invoice.IN_PREPARATION, Invoice.SENT)),
            ),
            RecurringInvoice.objects.select_related("owned_by"),
            # Like the default of the offers list
            open_first(
                Offer.objects.select_related("project", "owned_by").order_by("-pk"),
                Q(
                    project__closed_on__isnull=True,
                    status__in=(Offer.IN_PREPARATION, Offer.OFFERED),
                ),
            ),
        ])
    if user.features[FEATURES.DEALS]:
        sources.append(
            open_first(
                Deal.objects.select_related("owned_by").order_by("-pk"),
                Q(status=Deal.OPEN),
            )
        )
    if user.features[FEATURES.HOSTING]:
        sources.extend([
            # Archived sites are marked as such (``__str__``), after active ones
            open_first(Site.objects.select_related("customer"), Q(is_archived=False)),
            Server.objects.active(),
        ])
    return sources


# Lists which only show open objects by default
LIST_ALL = {
    Project,
    Campaign,
    Organization,
    Person,
    RecurringInvoice,
    Offer,
    Deal,
    Site,
}


def list_url(model, q):
    """The list of all objects matching the search terms, closed ones
    included like in the search, so that the count is the same"""
    params = {"q": q} | ({"s": "all"} if model in LIST_ALL else {})
    return "{}?{}".format(
        reverse(f"{model._meta.app_label}_{model._meta.model_name}_list"),
        urlencode(params),
    )


router = Router(tags=["search"])


class SearchFilter(Schema):
    q: str = Field(min_length=1, description="Search terms.")
    limit: int = Field(
        10, ge=1, le=100, description="Results per type, not a page of results."
    )


class SearchResult(Schema):
    id: int
    url: str
    title: str


class SearchGroup(Schema):
    type: Literal[tuple(NOUNS.values())]
    label: str
    url: str
    count: int
    items: list[SearchResult]


@router.get("/search/", response=list[SearchGroup])
def search(request, filters: Query[SearchFilter]):
    """Search everything like the search field of the web interface, at most
    ``limit`` results per type, open projects, offers, deals and invoices
    first; ``type`` is the noun of the CLI, ``url`` the list of all matches
    including closed ones"""
    groups = []
    for queryset in search_sources(request.user):
        results = queryset.search(filters.q)
        model = queryset.model
        groups.append({
            "type": NOUNS[model],
            "label": str(capfirst(model._meta.verbose_name_plural)),
            "url": request.build_absolute_uri(list_url(model, filters.q)),
            "count": results.count(),
            "items": [
                {
                    "id": obj.pk,
                    "url": request.build_absolute_uri(obj.get_absolute_url()),
                    "title": str(obj),
                }
                for obj in results[: filters.limit]
            ],
        })
    return groups
