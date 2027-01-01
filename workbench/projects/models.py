import datetime as dt
from collections import defaultdict
from decimal import Decimal
from functools import total_ordering
from zoneinfo import ZoneInfo

from admin_ordering.models import OrderableModel
from django.contrib import messages
from django.core.cache import cache
from django.db import models
from django.db.models import Count, Exists, F, Max, OuterRef, Q, Sum
from django.db.models.expressions import RawSQL
from django.db.models.functions import ExtractYear
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import format_html
from django.utils.translation import gettext, gettext_lazy as _

from workbench.accounts.models import User
from workbench.contacts.models import Organization, Person
from workbench.reporting.utils import sum_of
from workbench.services.models import ServiceBase
from workbench.tools.formats import Z1, Z2, currency, local_date_format
from workbench.tools.models import Model, MoneyField, SearchQuerySet
from workbench.tools.search import refresh_fts
from workbench.tools.urls import model_urls
from workbench.tools.validation import in_days, raise_if_errors


class InternalType(OrderableModel):
    name = models.CharField(_("name"), max_length=100)
    description = models.CharField(_("description"), max_length=100, blank=True)
    percentage = models.DecimalField(_("percentage"), max_digits=5, decimal_places=2)
    is_outreach = models.BooleanField(
        _("is outreach"),
        default=False,
        help_text=_(
            "Hours on outreach are compared with accepted deals in the squeeze report."
        ),
    )

    class Meta(OrderableModel.Meta):
        verbose_name = _("internal type")
        verbose_name_plural = _("internal types")

    def __str__(self):
        return f"{self.name} ({self.description}, {self.percentage:.1f}%)"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        cache.delete(OUTREACH_IDS_CACHE_KEY)

    save.alters_data = True

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        cache.delete(OUTREACH_IDS_CACHE_KEY)
        return result

    delete.alters_data = True

    @classmethod
    def outreach_ids(cls):
        """IDs of the outreach types; project badges need them in lists, where
        loading the internal type of every project would be one query each.
        Cached per process, other processes see changes within a minute."""
        return cache.get_or_set(
            OUTREACH_IDS_CACHE_KEY,
            lambda: set(
                cls.objects.filter(is_outreach=True).values_list("id", flat=True)
            ),
            timeout=60,
        )


OUTREACH_IDS_CACHE_KEY = "projects-outreach-internal-type-ids"


class InternalTypeUser(models.Model):
    internal_type = models.ForeignKey(
        InternalType, on_delete=models.CASCADE, verbose_name=_("internal type")
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE, verbose_name=_("user"))
    _percentage = models.DecimalField(
        _("percentage"),
        max_digits=5,
        decimal_places=2,
        blank=True,
        null=True,
        help_text=_("Inherit the default internal type percentage if left empty."),
    )

    class Meta:
        verbose_name = _("internal type user")
        verbose_name_plural = _("internal type users")

    def __str__(self):
        return ""

    @property
    def percentage(self):
        return (
            self.internal_type.percentage
            if self._percentage is None
            else self._percentage
        )


class CampaignQuerySet(SearchQuerySet):
    def open(self):
        return self.filter(
            Q(
                id__in=Project.objects
                .open()
                .filter(campaign__isnull=False)
                .values("campaign")
            )
        )

    def closed(self):
        return self.filter(
            ~Q(
                id__in=Project.objects
                .open()
                .filter(campaign__isnull=False)
                .values("campaign")
            )
        )


@model_urls
class Campaign(Model):
    customer = models.ForeignKey(
        Organization, on_delete=models.PROTECT, verbose_name=_("customer")
    )
    title = models.CharField(_("title"), max_length=200)
    description = models.TextField(_("description"), blank=True)
    owned_by = models.ForeignKey(
        User, on_delete=models.PROTECT, verbose_name=_("owner")
    )
    _fts = models.TextField(editable=False, blank=True)

    objects = CampaignQuerySet.as_manager()

    class Meta:
        ordering = ["-id"]
        verbose_name = _("campaign")
        verbose_name_plural = _("campaigns")

    def __str__(self):
        return f"{self.code} {self.title} - {self.owned_by.get_short_name()}"

    def __html__(self):
        return format_html(
            "<small>{}</small> {} - {}",
            self.code,
            self.title,
            self.owned_by.get_short_name(),
        )

    def fts_text(self):
        return " ".join(str(part) for part in [self.code, self.customer.name])

    def save(self, *args, **kwargs):
        new = not self.pk
        self._fts = self.fts_text()
        super().save(*args, **kwargs)
        if new:  # The code contains the ID
            self._fts = self.fts_text()
            super().save(update_fields=["_fts"])

    save.alters_data = True

    @classmethod
    def allow_delete(cls, instance, request):
        return None

    @cached_property
    def statistics(self):
        from workbench.reporting.project_budget_statistics import (
            project_budget_statistics,
        )
        from workbench.reporting.squeeze import gross_margin_components

        pbs = project_budget_statistics(self.projects.all())
        overall = pbs["overall"]
        # As of today like the hours and the budget statistics
        gross_margin = sum(
            (
                row["invoiced"]
                for row in gross_margin_components(
                    self.projects.all(), invoiced_until=dt.date.today()
                ).values()
            ),
            Z2,
        )
        overall["gross_margin_per_hour"] = (
            gross_margin / overall["hours"] if overall["hours"] else None
        )
        pbs["statistics"] = sorted(pbs["statistics"], key=lambda s: s["project"])
        return pbs

    @cached_property
    def logged_hours_per_effort(self):
        """(effort type, hourly rate, hours), highest rates first"""
        from workbench.logbook.models import LoggedHours

        return (
            LoggedHours.objects
            .filter(service__project__campaign=self)
            .values("service__effort_type", "service__effort_rate")
            .annotate(Sum("hours"))
            .values_list("service__effort_type", "service__effort_rate", "hours__sum")
            .order_by("-service__effort_rate", "service__effort_type")
        )


class ProjectQuerySet(SearchQuerySet):
    def open(self, *, on=None):
        return (
            self.filter(closed_on__isnull=True)
            if on is None
            # The creation date doesn't matter: Invoices and logbook entries
            # may be dated before the project was created
            else self.filter(Q(closed_on__isnull=True) | Q(closed_on__gt=on))
        )

    def external(self):
        return self.exclude(type=Project.INTERNAL)

    def closed(self):
        return self.filter(closed_on__isnull=False)

    def orders(self):
        return self.filter(type=Project.ORDER)

    def without_invoices(self):
        from workbench.invoices.models import Invoice

        return self.exclude(
            id__in=Invoice.objects
            .invoiced()
            .filter(project__isnull=False)
            .values("project")
        )

    def with_accepted_offers(self):
        from workbench.offers.models import Offer

        return self.filter(id__in=Offer.objects.accepted().values("project"))

    def solely_declined_offers(self):
        from workbench.offers.models import Offer

        return self.filter(
            Q(id__in=Offer.objects.values("project"))
            & ~Q(
                id__in=Offer.objects.filter(
                    status__in=(
                        Offer.IN_PREPARATION,
                        Offer.SERVICE_GROUP,
                        Offer.OFFERED,
                        Offer.ACCEPTED,
                    )
                ).values("project")
            )
        )

    def old_projects(self):
        """Without activity (hours and costs) for 60 days, with hours which
        haven't been invoiced"""
        from workbench.logbook.models import LoggedCost, LoggedHours

        # Checked per open project (EXISTS), the index on service and
        # rendered_on answers both without reading the whole logbook
        hours = LoggedHours.objects.filter(service__project=OuterRef("pk"))
        return (
            self
            .open()
            .filter(Exists(hours.filter(archived_at__isnull=True)))
            .exclude(Exists(hours.filter(rendered_on__gte=in_days(-60))))
            .exclude(
                Exists(
                    LoggedCost.objects.filter(
                        service__project=OuterRef("pk"), rendered_on__gte=in_days(-60)
                    )
                )
            )
        )

    def invalid_customer_contact_combination(self):
        return self.exclude(customer=F("contact__organization"))

    def no_projected_gross_margin(self):
        from workbench.invoices.models import ProjectedInvoice

        return self.filter(
            ~Q(pk__in=ProjectedInvoice.objects.values_list("project")),
            ~Q(type=Project.INTERNAL),
            Q(closed_on__isnull=True),
        )

    def empty_logbook(self):
        from workbench.logbook.models import LoggedCost, LoggedHours

        return self.open().exclude(
            Q(
                id__in=LoggedHours.objects.filter(
                    service__project__closed_on__isnull=True
                ).values("service__project")
            )
            | Q(
                id__in=LoggedCost.objects.filter(
                    service__project__closed_on__isnull=True
                ).values("service__project")
            )
        )


def latest_rendered_on(*querysets):
    """The latest date of these logged hours and costs, or None"""
    return max(
        filter(
            None,
            (
                queryset.aggregate(day=Max("rendered_on"))["day"]
                for queryset in querysets
            ),
        ),
        default=None,
    )


@model_urls
@total_ordering
class Project(Model):
    ORDER = "order"
    MAINTENANCE = "maintenance"
    INTERNAL = "internal"

    TYPE_CHOICES = [
        (ORDER, _("Order")),
        (MAINTENANCE, _("Maintenance")),
        (INTERNAL, _("Internal")),
    ]

    customer = models.ForeignKey(
        Organization, on_delete=models.PROTECT, verbose_name=_("customer")
    )
    contact = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("contact"),
    )

    title = models.CharField(_("title"), max_length=200)
    description = models.TextField(
        _("project description"),
        blank=True,
        help_text=_(
            "Do not use this for the offer description."
            " You can add the offer description later."
        ),
    )
    owned_by = models.ForeignKey(
        User, on_delete=models.PROTECT, verbose_name=_("owner")
    )

    type = models.CharField(
        _("type"), choices=TYPE_CHOICES, max_length=20, default=ORDER
    )
    internal_type = models.ForeignKey(
        InternalType,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        related_name="+",
        verbose_name=_("internal type"),
    )
    flat_rate = MoneyField(
        _("flat rate"),
        blank=True,
        null=True,
        help_text=_("Set this if you want all services to have the same hourly rate."),
    )
    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    closed_on = models.DateField(_("closed on"), blank=True, null=True)
    logging_until = models.DateField(
        _("logging until"),
        blank=True,
        null=True,
        help_text=_(
            "Hours and costs dated later can't be logged, e.g. because they belong"
            " to the next year's project. The project itself stays open."
        ),
    )

    _code = models.IntegerField(_("code"))
    # Duplicates from before Workbench got letters (2008-0001a, 2008-0001b)
    _code_suffix = models.CharField(
        _("code suffix"), max_length=1, blank=True, default="", editable=False
    )
    _fts = models.TextField(editable=False, blank=True)

    cost_center = models.ForeignKey(
        "reporting.CostCenter",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("cost center"),
        related_name="projects",
    )
    campaign = models.ForeignKey(
        Campaign,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("campaign"),
        related_name="projects",
    )
    suppress_planning_update_mails = models.BooleanField(
        _("suppress planning update mails for this project for everyone"),
        default=False,
    )
    budget_alert_at = MoneyField(
        _("send a mail when the logged cost reaches"),
        blank=True,
        null=True,
        help_text=_(
            "The owner receives a mail once. Useful when you agreed"
            " with the customer to get in touch before the cost cap is used up."
        ),
    )
    budget_alert_sent_at = models.DateTimeField(
        _("budget alert sent at"), blank=True, null=True, editable=False
    )
    # Closing old projects (workbench/projects/closing.py)
    close_announced_on = models.DateField(
        _("closing announced on"), blank=True, null=True, editable=False
    )

    objects = ProjectQuerySet.as_manager()

    class Meta:
        ordering = ("-id",)
        verbose_name = _("project")
        verbose_name_plural = _("projects")
        constraints = [
            # The code's year is the year of created_at in UTC
            models.UniqueConstraint(
                ExtractYear("created_at", tzinfo=ZoneInfo("UTC")),
                "_code",
                "_code_suffix",
                name="projects_project_unique_code",
            )
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._orig_budget_alert_at = self.budget_alert_at

    def __str__(self):
        return f"{self.code} {self.title} - {self.owned_by.get_short_name()}"

    def __html__(self):
        return format_html(
            "<small>{}</small> {} - {}",
            self.code,
            self.title,
            self.owned_by.get_short_name(),
        )

    def __lt__(self, other):
        return self.id < other.id if isinstance(other, Project) else 1

    @property
    def code(self):
        return "%s-%04d%s" % (self.created_at.year, self._code, self._code_suffix)

    @cached_property
    def announced_closing(self):
        """The day the project will be closed if it stays old, else None
        (``workbench.projects.closing``)"""
        from workbench.projects.closing import (
            WAIT_DAYS,
            is_announced,
            last_activity,
            old_project_ids,
        )

        if self.closed_on or not self.close_announced_on:
            return None
        # Still to be closed (cached), without activity since (live)
        if self.id not in old_project_ids()["to_close"] or not is_announced({
            "project": self,
            "last_activity": last_activity([self])[self.id],
        }):
            return None
        return self.close_announced_on + dt.timedelta(days=WAIT_DAYS)

    def fts_text(self):
        return " ".join(
            str(part)
            for part in [
                self.code,
                self.customer.name,
                self.contact.full_name if self.contact else "",
            ]
        )

    def save(self, *args, **kwargs):
        new = not self.pk
        if new:
            self._code = RawSQL(
                "SELECT COALESCE(MAX(_code), 0) + 1 FROM projects_project"
                " WHERE EXTRACT(year FROM created_at) = %s",
                (timezone.now().year,),
            )
            super().save(*args, **kwargs)
            self.refresh_from_db()

        search_text_changed = (
            not new
            and Project.objects
            .filter(pk=self.pk)
            .exclude(
                customer=self.customer_id,
                contact=self.contact_id,
                title=self.title,
            )
            .exists()
        )
        self._fts = self.fts_text()
        if self.budget_alert_at != self._orig_budget_alert_at:
            # A new threshold deserves a new alert.
            self.budget_alert_sent_at = None

        if new:
            super().save()
        else:
            super().save(*args, **kwargs)

        self._orig_budget_alert_at = self.budget_alert_at
        if search_text_changed:
            self.refresh_related_fts()

    save.alters_data = True

    def refresh_related_fts(self):
        """The search texts of invoices contain the customer (whose
        invoices follow the project's, see ``ProjectForm``) and the title,
        offers the title and the project's search text"""
        from workbench.invoices.models import Invoice
        from workbench.offers.models import Offer

        refresh_fts(
            Invoice.objects.filter(project=self).select_related(
                "customer", "contact", "project"
            )
        )
        refresh_fts(Offer.objects.filter(project=self).select_related("project"))

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        errors = {}
        if self.closed_on and self.closed_on > dt.date.today():
            errors["closed_on"] = _(
                "Leave this empty if you do not want to close the project yet."
            )
        raise_if_errors(errors, exclude)

    @classmethod
    def allow_delete(cls, instance, request):
        # Deleting the source would also delete its transfers and silently
        # take the budget away from their target projects
        if (
            instance.budget_transfers_out.exists()
            or instance.budget_transfers_in.exists()
        ):
            messages.error(
                request,
                _("This project has budget transfers, it cannot be deleted."),
            )
            return False
        # Deals would lose their project silently, relink them first
        if instance.deals.exists():
            messages.error(request, _("This project has deals, it cannot be deleted."))
            return False
        return super().allow_delete(instance, request)

    @property
    def is_outreach(self):
        return (
            self.type == self.INTERNAL
            and self.internal_type_id in InternalType.outreach_ids()
        )

    @property
    def status_badge(self):
        # Colors in main.scss ($project-type-colors), closed projects outlined
        kind = "outreach" if self.is_outreach else self.type
        css = f"wb-project-type wb-project-type--{kind}"
        if self.closed_on:
            css += " wb-project-type--closed"
        return format_html('<span class="badge {}">{}</span>', css, self.pretty_status)

    @property
    def pretty_status(self):
        parts = [str(self.get_type_display())]
        if self.is_outreach:
            parts = [f"{parts[0]} · {gettext('Outreach')}"]
        if self.closed_on:
            parts.append(gettext("closed on %s") % local_date_format(self.closed_on))
        return ", ".join(parts)

    @cached_property
    def grouped_services(self):
        # Avoid circular imports
        from workbench.logbook.models import (
            HOURS_FOR_INVOICING,
            LoggedCost,
            LoggedHours,
        )
        from workbench.reporting.utils import sum_by

        # Logged vs. service hours
        service_hours = defaultdict(lambda: Z1)
        logged_hours = defaultdict(lambda: Z1)
        # Hours for invoicing above the hours use up the budget too
        surcharge = defaultdict(lambda: Z1)
        # Logged vs. service cost
        service_cost = defaultdict(lambda: Z2)
        logged_cost = defaultdict(lambda: Z2)
        # Hours for invoicing and costs not invoiced yet, keyed (field, offer or project)
        not_archived = defaultdict(lambda: Z2)
        # Project logbook vs. project service cost (hours and cost)
        total_service_cost = Z2
        released_service_cost = Z2
        total_service_third_party_costs = Z2
        accepted_offers_service_cost = Z2
        total_logged_cost = Z2
        total_service_hours_rate_undefined = Z1
        total_logged_hours_rate_undefined = Z1

        offers = self.offers.select_related("owned_by").prefetch_related("headings")
        offers_map = {offer.id: offer for offer in offers}
        services_by_offer = defaultdict(
            lambda: {"services": []}, ((offer, {"services": []}) for offer in offers)
        )

        logged_hours_per_service_and_user = defaultdict(dict)
        hours_for_invoicing_per_service = defaultdict(lambda: Z1)
        surcharge_per_service = defaultdict(lambda: Z1)
        logged_hours_per_user = defaultdict(lambda: Z1)
        logged_hours_per_effort = defaultdict(lambda: Z1)
        # Entries with invoiced hours, for sanity checks
        hours_for_invoicing_entries = 0
        hours_for_invoicing_more = hours_for_invoicing_less = Z1
        difference = F("hours_for_invoicing") - F("hours")

        for row in (
            LoggedHours.objects
            .order_by()
            .filter(service__project=self)
            .values("service", "rendered_by")
            .annotate(
                Sum("hours"),
                hours_for_invoicing_sum=Sum(HOURS_FOR_INVOICING),
                hours_for_invoicing_entries=Count(
                    "id", filter=Q(hours_for_invoicing__isnull=False)
                ),
                # Separately, entries worth less don't cancel out others
                hours_for_invoicing_more=Sum(
                    difference, filter=Q(hours_for_invoicing__gt=F("hours"))
                ),
                hours_for_invoicing_less=Sum(
                    difference, filter=Q(hours_for_invoicing__lt=F("hours"))
                ),
            )
        ):
            logged_hours_per_user[row["rendered_by"]] += row["hours__sum"]
            hours_for_invoicing_entries += row["hours_for_invoicing_entries"]
            hours_for_invoicing_more += row["hours_for_invoicing_more"] or Z1
            surcharge_per_service[row["service"]] += (
                row["hours_for_invoicing_more"] or Z1
            )
            hours_for_invoicing_less += row["hours_for_invoicing_less"] or Z1
            hours_for_invoicing_per_service[row["service"]] += row[
                "hours_for_invoicing_sum"
            ]
            logged_hours_per_service_and_user[row["service"]][row["rendered_by"]] = row[
                "hours__sum"
            ]

        logged_cost_per_service = sum_by(
            LoggedCost.objects.filter(service__project=self),
            key="service",
            field="cost",
        )
        not_archived_logged_hours_per_service = sum_by(
            LoggedHours.objects.filter(
                service__project=self,
                archived_at__isnull=True,
            ),
            key="service",
            field=HOURS_FOR_INVOICING,
            default=Z1,
        )
        not_archived_logged_cost_per_service = sum_by(
            LoggedCost.objects.filter(service__project=self, archived_at__isnull=True),
            key="service",
            field="cost",
        )

        users = {
            user.id: user
            for user in User.objects.filter(id__in=logged_hours_per_user.keys())
        }

        for service in self.services.all():
            service.offer = offers_map.get(service.offer_id)  # Reuse
            logged = logged_hours_per_service_and_user.get(service.id, {})
            row = {
                "service": service,
                "logged_hours": sum(logged.values(), Z1),
                "logged_hours_per_user": sorted(
                    ((users[user], hours) for user, hours in logged.items()),
                    key=lambda row: row[1],
                    reverse=True,
                ),
                "surcharge": surcharge_per_service[service.id],
                "logged_cost": logged_cost_per_service[service.id],
                "not_archived_logged_hours": not_archived_logged_hours_per_service[
                    service.id
                ],
                "not_archived_logged_cost": not_archived_logged_cost_per_service[
                    service.id
                ],
            }
            row["not_archived"] = (service.effort_rate or Z2) * row[
                "not_archived_logged_hours"
            ] + row["not_archived_logged_cost"]

            logged_hours[service.offer] += row["logged_hours"]
            logged_cost[service.offer] += row["logged_cost"]
            for key in ["not_archived_logged_hours", "not_archived_logged_cost"]:
                not_archived[key, service.offer] += row[key]
                not_archived[key, service.project] += row[key]
            logged_hours[service.project] += row["logged_hours"]
            surcharge[service.offer] += row["surcharge"]
            surcharge[service.project] += row["surcharge"]
            logged_cost[service.project] += row["logged_cost"]
            total_logged_cost += row["logged_cost"]
            logged_hours_per_effort[service.effort_type, service.effort_rate] += row[
                "logged_hours"
            ]

            if service.is_budgeted:
                service_hours[service.offer] += service.service_hours
                service_cost[service.offer] += service.cost or Z2
                service_hours[service.project] += service.service_hours
                service_cost[service.project] += service.cost or Z2
                total_service_cost += service.service_cost
                if service.offer is None:
                    released_service_cost += service.service_cost
                total_service_third_party_costs += service.third_party_costs or Z2
                if service.offer and service.offer.is_accepted:
                    accepted_offers_service_cost += service.service_cost

            if service.effort_rate is not None:
                total_logged_cost += (
                    service.effort_rate * hours_for_invoicing_per_service[service.id]
                )
            else:
                total_logged_hours_rate_undefined += row["logged_hours"]
                if service.is_budgeted:
                    total_service_hours_rate_undefined += service.service_hours

            services_by_offer[offers_map.get(service.offer_id)]["services"].append(row)

        for offer, offer_data in services_by_offer.items():
            # Services and the offer's headings in the order they're shown
            offer_data["items"] = sorted(
                [
                    *offer_data["services"],
                    *(
                        {"heading": heading}
                        for heading in (offer.headings.all() if offer else ())
                    ),
                ],
                key=lambda item: (
                    (item.get("heading") or item.get("service")).position,
                    "heading" not in item,
                ),
            )
            offer_data["service_hours"] = service_hours[offer]
            offer_data["logged_hours"] = logged_hours[offer]
            offer_data["surcharge"] = surcharge[offer]
            offer_data["service_cost"] = service_cost[offer]
            offer_data["logged_cost"] = logged_cost[offer]
            offer_data["not_archived_logged_hours"] = not_archived[
                "not_archived_logged_hours", offer
            ]
            offer_data["not_archived_logged_cost"] = not_archived[
                "not_archived_logged_cost", offer
            ]

        stats = {
            "offers": sorted(
                item
                for item in services_by_offer.items()
                if item[1]["services"] or item[0] is not None
            ),
            "logged_hours": logged_hours[self],
            "surcharge": surcharge[self],
            "hours_for_invoicing_entries": hours_for_invoicing_entries,
            "hours_for_invoicing_more": hours_for_invoicing_more,
            "hours_for_invoicing_less": hours_for_invoicing_less,
            "logged_hours_per_user": sorted(
                ((users[user], hours) for user, hours in logged_hours_per_user.items()),
                key=lambda row: row[1],
                reverse=True,
            ),
            # (effort type, hourly rate, hours): undefined rates first (they
            # are warnings), then the highest rates
            "logged_hours_per_effort": sorted(
                (
                    (effort_type, rate, hours)
                    for (effort_type, rate), hours in logged_hours_per_effort.items()
                    if hours
                ),
                key=lambda row: (row[1] is not None, -(row[1] or 0), row[0]),
            ),
            "logged_cost": logged_cost[self],
            "not_archived_logged_hours": not_archived[
                "not_archived_logged_hours", self
            ],
            "not_archived_logged_cost": not_archived["not_archived_logged_cost", self],
            "service_hours": service_hours[self],
            "service_cost": service_cost[self],
            "total_service_cost": total_service_cost,
            "total_service_third_party_costs": total_service_third_party_costs,
            "accepted_offers_service_cost": accepted_offers_service_cost,
            "not_accepted_service_cost": total_service_cost
            - accepted_offers_service_cost,
            "total_logged_cost": total_logged_cost,
            "total_service_hours_rate_undefined": total_service_hours_rate_undefined,
            "total_logged_hours_rate_undefined": total_logged_hours_rate_undefined,
            # Discounts of the offers whose services total_service_cost counts
            "total_discount": sum(
                (
                    offer.discount
                    for offer in offers
                    if not offer.is_declined and not offer.is_budget_retainer
                ),
                Z2,
            ),
            "accepted_offers_discount": sum(
                (offer.discount for offer in offers if offer.is_accepted), Z2
            ),
            "accepted_offers_total_excl_tax": sum(
                (offer.total_excl_tax for offer in offers if offer.is_accepted), Z2
            ),
            # Budget retainment
            "has_budget_retainer_offers": any(
                offer.is_budget_retainer for offer in offers
            ),
            "budget_retainer_total": sum(
                (
                    offer.total_excl_tax
                    for offer in offers
                    if offer.is_budget_retainer and offer.is_accepted
                ),
                Z2,
            ),
            "budget_retainer_discount": sum(
                (
                    offer.discount
                    for offer in offers
                    if offer.is_budget_retainer and offer.is_accepted
                ),
                Z2,
            ),
            "warnings": [],
        }

        # Budget retainers are released with services without offer
        stats["released_service_cost"] = released_service_cost
        stats["budget_retainment"] = (
            stats["budget_retainer_total"] - released_service_cost
        )

        if stats["budget_retainment"] > 0 and stats["total_logged_cost"] > stats[
            "total_service_cost"
        ] * Decimal("1.1"):
            stats["warnings"].append(
                _(
                    "This project uses budget retaining offers. The logged cost is significantly larger than the allocated cost."
                )
            )

        return stats

    @cached_property
    def project_invoices(self):
        return self.invoices.select_related(
            "contact__organization", "owned_by"
        ).reverse()

    @cached_property
    def project_invoices_total_excl_tax(self):
        return sum(
            (
                invoice.total_excl_tax
                for invoice in self.project_invoices
                if invoice.is_invoiced
            ),
            Z2,
        )

    @cached_property
    def not_archived_total(self):
        # Avoid circular imports
        from workbench.logbook.models import LoggedCost, LoggedHours
        from workbench.reporting.utils import effort_cost_by_project

        effort = effort_cost_by_project(
            LoggedHours.objects.filter(service__project=self, archived_at__isnull=True)
        )[self.id]
        costs = sum_of(
            LoggedCost.objects.filter(service__project=self, archived_at__isnull=True),
            field="cost",
        )
        return {
            "total": effort["cost"] + costs,
            "hours_rate_undefined": effort["hours_rate_undefined"],
        }

    def solely_declined_offers_warning(self, *, request):
        from workbench.offers.models import Offer

        if self.closed_on:
            return

        status = set(self.offers.order_by().values_list("status", flat=True))
        if status and status <= set(Offer.NOT_PURSUED):
            messages.warning(
                request,
                _(
                    "All offers of project %(project)s are declined."
                    " You might want to close the project now?"
                )
                % {"project": self},
            )

    @property
    def is_logbook_locked(self):
        return self.closed_on and self.closed_on < in_days(-14)

    def logging_until_error(self, day):
        """The error if hours and costs dated ``day`` are too late for this
        project, or None"""
        if not self.logging_until or not day or day <= self.logging_until:
            return None
        return gettext(
            "Hours and costs of the project %(project)s can only be logged until"
            " %(date)s."
        ) % {"project": self, "date": local_date_format(self.logging_until)}

    def latest_logged_on(self):
        """The latest date of the logged hours and costs, or None"""
        from workbench.logbook.models import LoggedCost, LoggedHours

        return latest_rendered_on(
            LoggedHours.objects.filter(service__project=self),
            LoggedCost.objects.filter(service__project=self),
        )

    def create_invoice_warnings(self, invoice_type):
        invoice_class = self.invoices.model
        warnings = []
        if self.invoices.filter(status=invoice_class.IN_PREPARATION).exists():
            warnings.append((
                "already-one-in-preparation",
                _("This project already has an invoice in preparation."),
            ))

        types = list(self.invoices.invoiced().order_by().values_list("type", flat=True))
        if invoice_type == invoice_class.FIXED and invoice_class.SERVICES in types:
            warnings.append((
                "type-change",
                _(
                    "This project already used service invoices but you are now creating a fixed amount invoice. Take care to not send invoices for the same services twice!"
                ),
            ))
        if invoice_type == invoice_class.SERVICES and invoice_class.FIXED in types:
            warnings.append((
                "type-change",
                _(
                    "This project already used fixed amount invoices but you are now creating a services invoice. Take care to not send invoices for the same services twice!"
                ),
            ))
        return warnings


class ServiceQuerySet(SearchQuerySet):
    def invoiced(self):
        """Services invoiced from the logbook or from the offer, or holding
        invoiced logbook entries (reassigned from another service); cancelled
        invoices don't count"""
        from workbench.invoices.models import Invoice, Service as InvoiceService
        from workbench.logbook.models import LoggedCost, LoggedHours

        return self.filter(
            Exists(
                InvoiceService.objects.filter(project_service=OuterRef("pk")).exclude(
                    invoice__status=Invoice.CANCELED
                )
            )
            | Exists(
                LoggedHours.objects.filter(
                    service=OuterRef("pk"), invoice_service__isnull=False
                ).exclude(invoice_service__invoice__status=Invoice.CANCELED)
            )
            | Exists(
                LoggedCost.objects.filter(
                    service=OuterRef("pk"), invoice_service__isnull=False
                ).exclude(invoice_service__invoice__status=Invoice.CANCELED)
            )
        )

    def choices_with_pins(self, *, project, user):
        choices = self.choices()
        if pinned := self.filter(id__in=user.pinned_services.filter(project=project)):
            choices.insert(
                1,
                (
                    _("Pinned"),
                    [(service.id, str(service)) for service in pinned],
                ),
            )
        return choices

    def choices(self):
        offers = defaultdict(list)
        for service in self.select_related("offer__project", "offer__owned_by"):
            offers[service.offer].append((service.id, str(service)))
        return [("", "----------")] + [
            (offer or _("Not offered yet"), services)
            for offer, services in sorted(offers.items())
        ]

    def budgeted(self):
        from workbench.offers.models import Offer

        return self.filter(
            (
                Q(offer__isnull=True)
                | ~(
                    Q(offer__status__in=Offer.NOT_PURSUED)
                    | Q(offer__is_budget_retainer=True)
                )
            )
            & Q(is_optional=False)
        )

    def logging(self):
        from workbench.offers.models import Offer

        return self.filter(
            Q(allow_logging=True),
            Q(offer__isnull=True)
            | ~(
                Q(offer__status__in=Offer.NOT_PURSUED)
                | Q(offer__work_completed_on__isnull=False)
                | Q(offer__is_budget_retainer=True)
            ),
        )

    def editable(self):
        from workbench.offers.models import Offer

        return self.filter(
            Q(offer__isnull=True)
            | Q(offer__status__in=[Offer.IN_PREPARATION, Offer.SERVICE_GROUP])
        )


@model_urls
class Service(ServiceBase):
    RELATED_MODEL_FIELD = "offer"

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="services",
        verbose_name=_("project"),
    )
    offer = models.ForeignKey(
        "offers.Offer",
        on_delete=models.SET_NULL,
        related_name="services",
        verbose_name=_("offer"),
        blank=True,
        null=True,
    )
    external_reference = models.URLField(
        _("external reference"),
        max_length=500,
        blank=True,
    )
    allow_logging = models.BooleanField(
        _("allow logging"),
        default=True,
        help_text=_(
            "Deactivate this for service entries which are only used for budgeting."
        ),
    )
    is_optional = models.BooleanField(
        _("is optional"),
        default=False,
        help_text=_("Optional services do not count towards the offer total."),
    )

    objects = ServiceQuerySet.as_manager()

    def get_absolute_url(self):
        return f"{self.project.get_absolute_url()}#service{self.pk}"

    @classmethod
    def allow_update(cls, instance, request):
        return True

    @classmethod
    def allow_delete(cls, instance, request):
        # Service groups haven't been sent
        if instance.offer and not instance.offer.services_changeable:
            messages.error(
                request,
                _(
                    "Cannot delete a service bound to an offer"
                    " which is not in preparation anymore."
                ),
            )
            return False
        if instance.loggedhours.exists() or instance.loggedcosts.exists():
            messages.error(
                request,
                _(
                    "Hours or costs have been logged on this service, it cannot"
                    " be deleted."
                ),
            )
            return False
        if instance.is_invoiced:
            messages.error(
                request,
                _("This service has been invoiced already, it cannot be deleted."),
            )
            return False
        if error := instance.discount_error():
            messages.error(request, error)
            return False
        return super().allow_delete(instance, request)

    @property
    def is_invoiced(self):
        """Invoiced from the logbook or from the offer: the invoice's lines
        point to the service, so it stays where it is (unless the invoices
        have been cancelled)"""
        return (
            self.pk is not None
            and type(self).objects.filter(pk=self.pk).invoiced().exists()
        )

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        errors = {}
        if self.offer and self.offer.project_id != self.project_id:
            errors["offer"] = _(
                "The offer must belong to the same project as the service."
            )
        raise_if_errors(errors, exclude)

    @property
    def is_declined(self):
        return self.offer.is_declined if self.offer else False

    @property
    def is_work_completed(self):
        return bool(self.offer.work_completed_on) if self.offer else False

    @property
    def is_budget_retainer(self):
        return self.offer.is_budget_retainer if self.offer else False

    @property
    def is_budgeted(self):
        """Whether the service's hours and cost count in the budget, see
        ``ServiceQuerySet.budgeted()``"""
        return not (self.is_declined or self.is_optional or self.is_budget_retainer)

    def discount_error(self, *, remaining=Z2):
        """Error when the offer's discount would be larger than its subtotal
        if the service's cost left the offer, ``remaining`` (the new cost)
        staying in it, else None"""
        offer = self.offer
        if not (self.pk and offer and offer.discount):
            return None
        subtotal = offer.subtotal - (Z2 if self.is_optional else self.service_cost)
        if offer.discount > subtotal + remaining:
            return _(
                "The discount of the offer %(offer)s would be larger than its subtotal."
            ) % {"offer": offer}
        return None

    def retainer_error(self, offer):
        """Error when moving this service into the budget retainer ``offer``
        would stop logging on it although work has been logged, else None"""
        if not (offer and offer.is_budget_retainer and self.pk):
            return None
        if not (self.loggedhours.exists() or self.loggedcosts.exists()):
            return None
        return _(
            "Hours or costs have been logged on %(service)s. Logging on the"
            " service would stop in the budget retainer %(offer)s: retainers"
            " hold budget, the work is logged on services without offer."
        ) % {"service": self, "offer": offer}

    def is_logging_allowed(self):
        return (
            self.allow_logging
            and not self.is_declined
            and not self.is_work_completed
            and not self.is_budget_retainer
        )


def budget_available(
    project, *, without_invoice=None, without_transfer=None, until=None
):
    """What has been invoiced on the project (and transferred to it) less its
    transfers away; transfers aren't chained, only invoiced budget moves.
    ``until`` leaves out invoices dated later"""
    from workbench.invoices.models import Invoice

    invoices = Invoice.objects.invoiced().filter(project=project)
    if until:
        invoices = invoices.filter(invoiced_on__lte=until)
    invoiced = sum_of(invoices.exclude(pk=without_invoice))
    transfers = BudgetTransfer.objects.exclude(pk=without_transfer)
    return invoiced + transfers.adjustments(projects=[project])[project.pk]


BUDGET_TRANSFERRED = _(
    "Budget of %(project)s has been transferred to other projects, this would"
    " leave less than has been transferred. Lower or delete the transfers"
    " first."
)


class BudgetTransferQuerySet(models.QuerySet):
    def reserved(self):
        return self.filter(to_project__isnull=True)

    def adjustments(self, *, projects=None):
        """
        Net budget adjustment per project as ``{project_id: amount}``.

        Only money moves. The hours are already in the right place: they were
        logged on whichever project the work actually happened on.

        Budget leaves the project it was reserved on immediately -- whether or
        not a target project exists yet -- and arrives on the target project as
        soon as one is named.
        """
        adjustments = defaultdict(lambda: Z2)
        queryset = self
        if projects is not None:
            queryset = queryset.filter(
                Q(from_project__in=projects) | Q(to_project__in=projects)
            )
        for from_project, to_project, amount in queryset.values_list(
            "from_project", "to_project", "amount"
        ):
            adjustments[from_project] -= amount
            if to_project:
                adjustments[to_project] += amount
        return adjustments


@model_urls
class BudgetTransfer(Model):
    """
    Budget which has been invoiced on one project but is worked off on another,
    for example a share of a campaign website's budget reserved for a later
    re-conception.

    Closed projects cannot be reopened, so without this the hours end up on a
    project which never saw any revenue: the people on the original project get
    credited with an implausibly high hourly rate, the people on the later one
    with none at all. Moving the budget puts the money next to the hours it
    actually paid for.

    ``to_project`` may be empty. The budget then counts as reserved: it has
    already left the source project -- which is what keeps that project's rate
    honest -- but has not arrived anywhere yet. Splitting a reserved amount
    across several projects means narrowing this transfer and adding another.
    """

    open_in_modal = True

    from_project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        verbose_name=_("from project"),
        related_name="budget_transfers_out",
    )
    to_project = models.ForeignKey(
        Project,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("to project"),
        related_name="budget_transfers_in",
        help_text=_(
            "Leave this empty to only reserve the budget for now. Either way it"
            " isn't sold budget of the source project anymore."
        ),
    )
    title = models.CharField(_("title"), max_length=200)
    amount = MoneyField(_("amount"))
    notes = models.TextField(_("notes"), blank=True)
    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    created_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        verbose_name=_("created by"),
        related_name="+",
    )

    objects = BudgetTransferQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("budget transfer")
        verbose_name_plural = _("budget transfers")

    def __str__(self):
        return f"{self.title} ({currency(self.amount)})"

    def get_absolute_url(self):
        return f"{self.from_project.get_absolute_url()}#budgettransfer{self.pk}"

    @property
    def is_reserved(self):
        return self.to_project_id is None

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        errors = {}

        if self.to_project_id and self.to_project_id == self.from_project_id:
            errors["to_project"] = _(
                "Moving budget to the same project does not do anything."
            )

        raise_if_errors(errors, exclude)
