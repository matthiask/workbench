import datetime as dt
from functools import total_ordering

from django.conf import settings
from django.db import models
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext, gettext_lazy as _, override

from workbench.accounts.models import User
from workbench.contacts.models import Organization, Person
from workbench.tools.formats import Z2, currency, local_date_format
from workbench.tools.models import Model, MoneyField, SearchQuerySet
from workbench.tools.urls import model_urls
from workbench.tools.validation import in_days


class NotArchivedQuerySet(models.QuerySet):
    def active(self, include=None):
        return self.filter(Q(is_archived=False) | Q(id=include))


class AttributeGroup(models.Model):
    title = models.CharField(_("title"), max_length=200)
    position = models.PositiveIntegerField(_("position"), default=0)
    is_archived = models.BooleanField(_("is archived"), default=False)
    is_required = models.BooleanField(_("is required"), default=True)
    show_on_overview = models.BooleanField(_("show on overview"), default=False)

    class Meta:
        ordering = ("position", "id")
        verbose_name = _("attribute group")
        verbose_name_plural = _("attribute groups")

    def __str__(self):
        return self.title


class Attribute(models.Model):
    group = models.ForeignKey(
        AttributeGroup,
        on_delete=models.CASCADE,
        related_name="attributes",
        verbose_name=_("attribute group"),
    )
    title = models.CharField(_("title"), max_length=200)
    position = models.PositiveIntegerField(_("position"), default=0)
    is_archived = models.BooleanField(_("is archived"), default=False)

    objects = NotArchivedQuerySet.as_manager()

    class Meta:
        ordering = ("position", "id")
        verbose_name = _("attribute")
        verbose_name_plural = _("attributes")

    def __str__(self):
        return self.title


class ClosingTypeQuerySet(models.QuerySet):
    def selectable(self):
        """Closing types people choose, not those Workbench sets itself"""
        return self.filter(key__isnull=True)

    def project_closed(self):
        """Deals declined with their project's old offers, when Workbench
        closes old projects; created when it's needed the first time"""
        # In the installation's language, whoever needs it first
        with override(settings.WORKBENCH.PDF_LANGUAGE):
            title = gettext("Project closed without answer")
        instance, _created = self.get_or_create(
            key=ClosingType.PROJECT_CLOSED,
            defaults={"title": title, "represents_a_win": False, "position": 1000},
        )
        return instance


class ClosingType(models.Model):
    # Closing types set by Workbench itself, not offered to people
    PROJECT_CLOSED = "project-closed"

    title = models.CharField(_("title"), max_length=200)
    represents_a_win = models.BooleanField(_("represents a win"), default=False)
    position = models.PositiveIntegerField(_("position"), default=0)
    key = models.CharField(
        _("key"), max_length=20, unique=True, null=True, blank=True, editable=False
    )

    objects = ClosingTypeQuerySet.as_manager()

    class Meta:
        ordering = ("position", "id")
        verbose_name = _("closing type")
        verbose_name_plural = _("closing types")

    def __str__(self):
        return self.title


class DealQuerySet(SearchQuerySet):
    def _of(self, *, user=None, shared=True, everyone=False):
        """Deals of the user (or those they contribute to) and, if
        ``shared``, those of people who left (``user=None``: only those);
        ``everyone``: all of them"""
        if everyone:
            return self
        return self.filter(
            (
                Q(owned_by=user, owned_by__is_active=True)
                | Q(
                    id__in=user.contribution_set.values("deal"),
                    owned_by__is_active=True,
                )
                if user
                else Q(pk__in=[])
            )
            | (Q(owned_by__is_active=False) if shared else Q(pk__in=[]))
        )

    def maybe_actionable(self, *, user=None, shared=True, everyone=False):
        """Open deals of the user (or those they contribute to) and, if
        ``shared``, those of people who left (``user=None``: only those);
        deals of closed projects are listed on their own
        (``projects_closed()``), decisions due later than in four weeks
        aren't listed yet; decisions long overdue are, whatever the
        probability: open deals count in the funnel until they're closed"""
        return (
            self
            ._of(user=user, shared=shared, everyone=everyone)
            .filter(
                Q(status=Deal.OPEN),
                Q(decision_expected_on__isnull=True)
                | Q(decision_expected_on__lte=in_days(28)),
            )
            .exclude(pk__in=self.projects_closed().values("pk"))
            .select_related("owned_by")
            .order_by(
                # The decisions which are due first
                F("decision_expected_on").asc(nulls_last=True),
                "created_at",
                "pk",
            )
        )

    def projects_closed(self, *, user=None, shared=None, everyone=False):
        """Open deals whose project is closed, or without project whose old
        links (projects linked directly or through their offers) are all
        closed: nothing settles the deal then. Of the user and people who
        left like ``maybe_actionable()`` if ``user`` or ``shared`` are given"""
        offers = Deal.related_offers.through.objects.filter(deal=OuterRef("pk"))
        projects = Deal.related_projects.through.objects.filter(deal=OuterRef("pk"))
        old_links_closed = (
            Q(project__isnull=True)
            & (Exists(offers) | Exists(projects))
            & ~Exists(offers.filter(offer__project__closed_on__isnull=True))
            & ~Exists(projects.filter(project__closed_on__isnull=True))
        )
        queryset = self.filter(status=Deal.OPEN).filter(
            Q(project__closed_on__isnull=False) | old_links_closed
        )
        if not everyone and (user or shared is not None):
            queryset = queryset._of(user=user, shared=bool(shared))
        return queryset.select_related("owned_by").order_by("created_at", "pk")

    def with_archived_valuestypes(self):
        return self.filter(
            id__in=Value.objects.filter(type__is_archived=True).values("deal")
        )


# Deals belong to one project from here on (specs/deals-projects.md), the
# accepted deals report computes the months before with the old links
SWITCH_TO_PROJECTS = dt.date(2027, 1, 1)


@model_urls
class Deal(Model):
    OPEN = 10
    ACCEPTED = 20
    DECLINED = 30

    STATUS_CHOICES = (
        (OPEN, _("Open")),
        (ACCEPTED, _("Accepted")),
        (DECLINED, _("Declined")),
    )

    UNKNOWN = 10
    LOW = 15
    NORMAL = 20
    HIGH = 30

    PROBABILITY_CHOICES = [
        (UNKNOWN, _("unknown")),
        (LOW, _("low")),
        (NORMAL, _("normal")),
        (HIGH, _("high")),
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
    description = models.TextField(_("description"), blank=True)
    owned_by = models.ForeignKey(
        User, on_delete=models.PROTECT, verbose_name=_("owner")
    )
    value = MoneyField(_("value"))

    status = models.PositiveIntegerField(
        _("status"), choices=STATUS_CHOICES, default=OPEN
    )
    probability = models.IntegerField(
        _("probability"), choices=PROBABILITY_CHOICES, default=NORMAL
    )
    decision_expected_on = models.DateField(
        _("decision expected on"), blank=True, null=True
    )

    created_at = models.DateTimeField(_("created at"), default=timezone.now)

    attributes = models.ManyToManyField(
        Attribute,
        verbose_name=_("attributes"),
        through="DealAttribute",
    )

    closed_on = models.DateField(_("closed on"), blank=True, null=True)
    closing_type = models.ForeignKey(
        ClosingType,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("closing type"),
    )
    closing_notice = models.TextField(_("closing notice"), blank=True)

    _fts = models.TextField(editable=False, blank=True)

    # The project the deal sells (specs/deals-projects.md); set for deals
    # open on the switch to projects and those created since
    project = models.ForeignKey(
        "projects.Project",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="deals",
        verbose_name=_("project"),
    )

    # The links of old deals, read-only: the accepted deals report uses them
    # for the months before SWITCH_TO_PROJECTS
    related_offers = models.ManyToManyField(
        "offers.Offer",
        blank=True,
        related_name="linked_deals",
        verbose_name=_("related offers"),
    )
    # Work sold without offer, e.g. maintenance: the accepted deals report
    # counts invoices of maintenance projects without deal on their own
    related_projects = models.ManyToManyField(
        "projects.Project",
        blank=True,
        related_name="linked_deals",
        verbose_name=_("related projects"),
    )

    contributors = models.ManyToManyField(
        User,
        verbose_name=_("driving force"),
        related_name="+",
        through="Contribution",
        help_text=_("Who is the driving force behind the deal?"),
    )

    objects = DealQuerySet.as_manager()

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("deal")
        verbose_name_plural = _("deals")

    def __str__(self):
        return f"{self.title} - {self.owned_by.get_short_name()}"

    def project_comparison(self):
        """The accepted offers of the project and the deals selling it (the
        accepted ones and this one unless declined): from the switch, the
        accepted deals report counts the offers beyond the accepted deals"""
        if not self.project:
            return None
        offers = list(
            self.project.offers
            .accepted()
            .select_related("owned_by")
            .prefetch_related("services")
            .order_by("closed_on", "pk")
        )
        deals = self.project.deals.filter(
            Q(status=self.ACCEPTED)
            | Q(pk=self.pk, status__in=[self.OPEN, self.ACCEPTED])
        )
        offered = sum((offer.gross_margin for offer in offers), Z2)
        sold = sum((deal.value for deal in deals), Z2)
        return {
            "offers": offers,
            "offered": offered,
            "deals": sold,
            "beyond": max(offered - sold, Z2),
        }

    def get_related_offers(self):
        return self.related_offers.select_related("owned_by", "project")

    def get_related_projects(self):
        return self.related_projects.select_related("owned_by")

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
        skip_value_calculation = kwargs.pop("skip_value_calculation", False)

        if not skip_value_calculation:
            self.value = (
                sum((v.value for v in self.values.all()), Z2) if self.pk else Z2
            )

        self._fts = self.fts_text()
        super().save(*args, **kwargs)

    save.alters_data = True

    def last_closed(self):
        """The status and the date the deal was last accepted or declined on,
        from the audit log; e.g. for deals reopened to change their offers"""
        from workbench.audit.models import LoggedAction

        action = (
            LoggedAction.objects
            .for_model(Deal)
            .filter(row_data__id=str(self.pk), row_data__closed_on__isnull=False)
            .order_by("-event_id")
            .first()
        )
        if action is None or not action.row_data.get("closed_on"):
            return None
        return (
            int(action.row_data["status"]),
            dt.date.fromisoformat(action.row_data["closed_on"]),
        )

    @property
    def pretty_status(self):
        d = {
            "created_at": local_date_format(timezone.localdate(self.created_at)),
            "closed_on": self.closed_on and local_date_format(self.closed_on),
            "decision_expected_on": self.decision_expected_on
            and local_date_format(self.decision_expected_on),
            "status": self.get_status_display(),
        }

        if self.status != self.OPEN:
            return _("%(status)s on %(closed_on)s") % d
        if self.decision_expected_on:
            return _("Decision expected on %(decision_expected_on)s") % d
        return _("Open since %(created_at)s") % d

    @property
    def status_badge(self):
        if self.status != self.OPEN:
            css = {self.ACCEPTED: "success", self.DECLINED: "danger"}[self.status]
        elif self.decision_expected_on:
            css = "warning" if self.decision_expected_on < dt.date.today() else "info"
        else:
            open_since = (dt.date.today() - timezone.localdate(self.created_at)).days
            if (
                open_since
                > {self.UNKNOWN: 90, self.LOW: 90, self.NORMAL: 45, self.HIGH: 20}[
                    self.probability
                ]
            ):
                css = "caveat"
            else:
                css = "info"

        return format_html(
            '<span class="badge text-bg-{}">{}</span>', css, self.pretty_status
        )

    @property
    def pretty_closing_type(self):
        return self.closing_type or _("<closing type missing>")

    @property
    def all_contributions(self):
        contributors = {}
        for contribution in self.contributions.all():
            contributors[contribution.user] = contribution.weight
        total = sum(contributors.values(), 0)
        pretty = {100: "💪💪", 50: "💪"}

        return sorted(
            (
                {
                    "user": user,
                    "value": self.value * weight / total,
                    "pretty": pretty.get(weight),
                }
                for user, weight in contributors.items()
            ),
            key=lambda row: row["value"],
            reverse=True,
        )


# Names of the links in their history (workbench/tools/history.py)
Deal.related_offers.through._meta.verbose_name = _("link of a deal and an offer")
Deal.related_offers.through._meta.verbose_name_plural = _("links of deals and offers")
Deal.related_projects.through._meta.verbose_name = _("link of a deal and a project")
Deal.related_projects.through._meta.verbose_name_plural = _(
    "links of deals and projects"
)


class DealAttribute(models.Model):
    deal = models.ForeignKey(Deal, on_delete=models.CASCADE, verbose_name=_("deal"))
    attribute = models.ForeignKey(
        Attribute, on_delete=models.PROTECT, verbose_name=_("attribute")
    )

    class Meta:
        verbose_name = _("deal attribute")
        verbose_name_plural = _("deal attributes")

    def __str__(self):
        return f"{self.deal} - {self.attribute}"


@total_ordering
class ValueType(models.Model):
    title = models.CharField(_("title"), max_length=200)
    position = models.PositiveIntegerField(_("position"), default=0)
    is_archived = models.BooleanField(_("is archived"), default=False)
    weekly_target = MoneyField(_("weekly target"), blank=True, null=True)

    class Meta:
        ordering = ("position", "id")
        verbose_name = _("value type")
        verbose_name_plural = _("value types")

    def __str__(self):
        if self.is_archived:
            return f"{self.title} ({_('is archived')})"
        return self.title

    def __lt__(self, other):
        return (
            (self.position, -self.pk) < (other.position, -other.pk)
            if isinstance(other, self.__class__)
            else 1
        )


class Value(models.Model):
    deal = models.ForeignKey(
        Deal, on_delete=models.CASCADE, related_name="values", verbose_name=_("deal")
    )
    type = models.ForeignKey(
        ValueType, on_delete=models.PROTECT, verbose_name=_("type")
    )
    value = MoneyField(_("value"))

    class Meta:
        ordering = ["type"]
        unique_together = [("deal", "type")]
        verbose_name = _("value")
        verbose_name_plural = _("values")

    def __str__(self):
        return currency(self.value)


class Contribution(models.Model):
    deal = models.ForeignKey(
        Deal,
        on_delete=models.CASCADE,
        verbose_name=_("deal"),
        related_name="contributions",
    )
    user = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name=_("user"))
    weight = models.SmallIntegerField(_("weight"), default=100)

    class Meta:
        ordering = ["-weight"]
        unique_together = [("deal", "user")]
        verbose_name = _("contribution")
        verbose_name_plural = _("contributions")

    def __str__(self):
        return f"{self.user}: {self.weight}"
