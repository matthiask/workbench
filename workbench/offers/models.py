import datetime as dt
from functools import total_ordering

from django.conf import settings
from django.contrib import messages
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import models
from django.db.models import Case, F, Q, When
from django.db.models.expressions import RawSQL
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext, gettext_lazy as _, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.contacts.models import postal_address_choices
from workbench.projects.models import Project, Service
from workbench.tools.formats import Z1, Z2, local_date_format
from workbench.tools.models import ModelWithTotal, SearchQuerySet, everyone_q
from workbench.tools.urls import model_urls
from workbench.tools.validation import raise_if_errors


def normalize_external_reference(value):
    """One reference per line; references are separated by whitespace"""
    return "\n".join(value.split())


def validate_external_reference(value):
    """References are URLs separated by whitespace (also newlines)"""
    validator = URLValidator()
    for url in value.split():
        try:
            validator(url)
        except ValidationError:
            raise ValidationError(
                _("%(value)s is not a valid URL."), params={"value": url}
            ) from None


class OfferQuerySet(SearchQuerySet):
    def service_form_choices(self, *, include=None):
        offers = {
            True: [],
            Offer.IN_PREPARATION: [],
            Offer.SERVICE_GROUP: [],
        }
        # Numbered in ascending order, like on the project page
        for offer in self.filter(
            Q(status__lte=Offer.SERVICE_GROUP) | Q(pk=include)
        ).order_by("_code"):
            offers[True if offer.id == include else offer.status].append((
                offer.pk,
                offer,
            ))
        return (
            [("", "----------")]
            + offers[True]
            + (
                [(_("In preparation"), offers[Offer.IN_PREPARATION])]
                if offers[Offer.IN_PREPARATION]
                else []
            )
            + (
                [(_("Service group"), offers[Offer.SERVICE_GROUP])]
                if offers[Offer.SERVICE_GROUP]
                else []
            )
        )

    def not_declined_choices(self, *, include=None):
        offers = {True: [], False: []}
        for offer in self.filter(
            ~Q(status__in=Offer.NOT_PURSUED) | Q(pk=include)
        ).select_related("project", "owned_by"):
            offers[offer.is_declined].append((offer.pk, offer))
        return (
            [("", "----------")]
            + offers[False]
            + ([(_("Declined"), offers[True])] if offers[True] else [])
        )

    def maybe_actionable(self, *, user=None, shared=True, deals=None, everyone=False):
        """Offers sent first, those which aren't valid anymore first, then
        those in preparation, oldest first. Offers on closed projects can't
        lead anywhere anymore, offers of deals listed already (``deals``,
        defaults to the user's feature) needn't be listed again.

        The user's offers and those of people who left on their projects;
        if ``shared`` also those of people who left on projects of people
        who left (``user=None``: only those); ``everyone``: all of them."""
        from workbench.deals.models import Deal

        queryset = self
        if user.features[FEATURES.DEALS] if deals is None else deals:
            # Deals of people who left are listed too, also with shared=False
            # (where they're listed once for everyone)
            listed = Deal.objects.maybe_actionable(user=user, everyone=everyone)
            queryset = queryset.exclude(project__deals__in=listed.values("pk"))
        return (
            queryset
            .filter(
                Q(status__in=[Offer.IN_PREPARATION, Offer.OFFERED]),
                Q(project__closed_on__isnull=True),
                (
                    Q(owned_by=user)
                    | Q(owned_by__is_active=False, project__owned_by=user)
                    if user
                    else Q(pk__in=[])
                )
                | (
                    Q(owned_by__is_active=False, project__owned_by__is_active=False)
                    if shared
                    else Q(pk__in=[])
                )
                | everyone_q(everyone),
                Q(work_completed_on__isnull=True)
                | Q(work_completed_on__gt=dt.date.today()),
            )
            .select_related("project", "owned_by")
            .order_by(
                Case(When(status=Offer.OFFERED, then=0), default=1),
                F("valid_until").asc(nulls_last=True),
                "created_at",
                "pk",
            )
        )

    def offered(self):
        return self.filter(project__closed_on__isnull=True, status=Offer.OFFERED)

    def accepted(self):
        return self.filter(status=Offer.ACCEPTED)

    def not_declined(self):
        return self.exclude(status__in=Offer.NOT_PURSUED)


@model_urls
@total_ordering
class Offer(ModelWithTotal):
    IN_PREPARATION = 10
    SERVICE_GROUP = 15
    OFFERED = 20
    ACCEPTED = 30
    DECLINED = 40
    # Never sent and not pursued anymore, e.g. when the project is closed
    DISCARDED = 50

    STATUS_CHOICES = (
        (IN_PREPARATION, _("In preparation")),
        (SERVICE_GROUP, _("Service group")),
        (OFFERED, _("Offered")),
        (ACCEPTED, _("Accepted")),
        (DECLINED, _("Declined")),
        (DISCARDED, _("Discarded")),
    )
    # Offers which don't count anymore, neither their amounts nor their hours
    NOT_PURSUED = (DECLINED, DISCARDED)
    # Statuses which need the offered on and valid until dates
    NEEDS_OFFERED_ON = (OFFERED, ACCEPTED, DECLINED)

    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    project = models.ForeignKey(
        Project,
        on_delete=models.PROTECT,
        verbose_name=_("project"),
        related_name="offers",
    )

    offered_on = models.DateField(_("offered on"), blank=True, null=True)
    valid_until = models.DateField(_("valid until"), blank=True, null=True)
    closed_on = models.DateField(
        _("closed on"),
        blank=True,
        null=True,
        help_text=_("Accepted or declined on, today if empty."),
    )
    work_completed_on = models.DateField(
        _("work completed on"),
        blank=True,
        null=True,
        help_text=_(
            "Fill in this field if you want to prohibit"
            " further logging on this offers' services."
        ),
    )
    external_reference = models.TextField(
        _("external reference"),
        blank=True,
        help_text=_("One URL per line, e.g. of issues or pull requests."),
        validators=[validate_external_reference],
    )
    # The order of the services and headings ("s<id>", "h<id>"): the audit
    # log doesn't record positions of services, the offer history needs it
    item_order = ArrayField(
        models.CharField(max_length=20),
        verbose_name=_("order of the services and headings"),
        default=list,
        blank=True,
        editable=False,
    )
    is_budget_retainer = models.BooleanField(
        _("is budget retainer"),
        default=False,
        help_text=_(
            "The offer only retains budget, it releases none for work. Services"
            " without offer release it with their budgeted hours or costs."
        ),
    )

    title = models.CharField(_("title"), max_length=200)
    description = models.TextField(_("description"), blank=True)
    owned_by = models.ForeignKey(
        User, on_delete=models.PROTECT, verbose_name=_("owner")
    )

    status = models.PositiveIntegerField(
        _("status"), choices=STATUS_CHOICES, default=IN_PREPARATION
    )

    postal_address = models.TextField(_("postal address"))
    _code = models.IntegerField(_("code"))
    # Duplicates from before Workbench got letters (2008-0001a, 2008-0001b)
    _code_suffix = models.CharField(
        _("code suffix"), max_length=1, blank=True, default="", editable=False
    )
    _fts = models.TextField(editable=False, blank=True)

    objects = OfferQuerySet.as_manager()

    class Meta:
        ordering = ["-pk"]
        verbose_name = _("offer")
        verbose_name_plural = _("offers")
        constraints = [
            models.CheckConstraint(
                condition=Q(status__gte=30, closed_on__isnull=False)
                | Q(status__lt=30, closed_on__isnull=True),
                name="offers_offer_closed_on",
            ),
            # Deferred: renumbering offers may swap codes
            models.UniqueConstraint(
                fields=["project", "_code", "_code_suffix"],
                name="offers_offer_unique_code",
                deferrable=models.Deferrable.DEFERRED,
            ),
        ]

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
        # Sorting:
        # - Declined offers are at the end
        # - None (not offered yet) is between declined and other offers
        # - Else order by _code
        myself = (self.is_declined, True, self._code)
        if other is None:
            return myself < (False, True, 1e100)
        if isinstance(other, Offer):
            return myself < (other.is_declined, True, other._code)
        return 0

    def get_absolute_url(self):
        return f"{self.project.get_absolute_url()}#offer{self.pk}"

    def fts_text(self):
        return " ".join(
            str(part) for part in [self.code, self.project.title, self.project._fts]
        )

    def save(self, *args, **kwargs):
        new = not self.pk
        # Like clean(), also for code which doesn't validate (a check
        # constraint enforces it)
        self.set_closed_on()
        if new:
            self._code = RawSQL(
                "SELECT COALESCE(MAX(_code), 0) + 1 FROM offers_offer"
                " WHERE project_id = %s",
                (self.project_id,),
            )
            super().save(*args, **kwargs)
            self.refresh_from_db()

        self._fts = self.fts_text()
        if not new:
            self.item_order = item_keys(self.items())

        if new:
            super().save()
        else:
            super().save(*args, **kwargs)

    save.alters_data = True

    @property
    def code(self):
        return "%s-o%02d%s" % (self.project.code, self._code, self._code_suffix)

    def _calculate_total(self):
        self.subtotal = (
            sum(
                (
                    service.service_cost
                    for service in self.services.all()
                    if not service.is_optional
                ),
                Z2,
            )
            if self.pk
            else Z2
        )
        super()._calculate_total()

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        errors = {}
        self.external_reference = normalize_external_reference(self.external_reference)

        if self.status in self.NEEDS_OFFERED_ON:
            if not self.offered_on:
                errors.setdefault("offered_on", []).append(
                    _("Offered on date missing for selected state.")
                )
            if not self.valid_until:
                errors.setdefault("valid_until", []).append(
                    _("Valid until date missing for selected state.")
                )

        if self.status == self.DISCARDED and self.offered_on:
            errors["status"] = _(
                "Offers which have been sent are declined, not discarded."
            )

        if self.offered_on and self.valid_until and self.offered_on > self.valid_until:
            errors["valid_until"] = _(
                "Valid until date has to be after offered on date."
            )

        self.set_closed_on()
        raise_if_errors(errors)

    def set_closed_on(self):
        """Accepted, declined and discarded offers are closed (the reports
        count them by the date), others aren't"""
        if self.status >= self.ACCEPTED and not self.closed_on:
            self.closed_on = dt.date.today()
        elif self.status < self.ACCEPTED and self.closed_on:
            self.closed_on = None

    @property
    def pretty_status(self):
        if self.status == self.IN_PREPARATION:
            return _("In preparation since %(created_at)s") % {
                "created_at": local_date_format(timezone.localdate(self.created_at))
            }
        if self.status == self.OFFERED:
            if self.project.closed_on:
                return _(
                    "Offered on %(offered_on)s, but project closed on %(closed_on)s"
                ) % {
                    "offered_on": local_date_format(self.offered_on),
                    "closed_on": local_date_format(self.project.closed_on),
                }

            if self.valid_until < dt.date.today():
                return _("Offered on %(offered_on)s, but not valid anymore") % {
                    "offered_on": local_date_format(self.offered_on),
                }

            return _("Offered on %(offered_on)s") % {
                "offered_on": local_date_format(self.offered_on)
            }
        if self.status in (self.ACCEPTED, self.DECLINED, self.DISCARDED):
            return _("%(status)s on %(closed_on)s") % {
                "status": self.get_status_display(),
                "closed_on": local_date_format(self.closed_on),
            }
        return self.get_status_display()

    def other_statuses(self):
        """The statuses the status dialog offers (service groups are made in
        the offer form)"""
        return [
            (status, label)
            for status, label in self.STATUS_CHOICES
            if status not in {self.status, self.SERVICE_GROUP}
            # Sent offers are declined, not discarded
            and not (status == self.DISCARDED and self.offered_on)
        ]

    @property
    def status_badge(self):
        if self.status == self.OFFERED and (
            self.project.closed_on or self.valid_until < dt.date.today()
        ):
            css = "warning"
        else:
            css = {
                self.IN_PREPARATION: "info",
                self.SERVICE_GROUP: "light",
                self.OFFERED: "success",
                self.ACCEPTED: "light",
                self.DECLINED: "danger",
                self.DISCARDED: "light",
            }[self.status]

        return format_html(
            '<span class="badge text-bg-{}">{}</span>', css, self.pretty_status
        )

    @property
    def total_title(self):
        return (
            _("Total %(currency)s incl. tax")
            if self.liable_to_vat
            else _("Total %(currency)s")
        ) % {"currency": settings.WORKBENCH.CURRENCY}

    @property
    def optional_total_title(self):
        return (
            _("Total %(currency)s excl. tax for optional services")
            if self.liable_to_vat
            else _("Total %(currency)s for optional services")
        ) % {"currency": settings.WORKBENCH.CURRENCY}

    @classmethod
    def allow_create(cls, request):
        if request.path == reverse("offers_offer_create"):
            messages.error(
                request,
                _(
                    "Offers can only be created from projects: go to the project"
                    " and create the offer there."
                ),
            )
            return False
        return True

    @classmethod
    def allow_delete(cls, instance, request):
        if instance.status in {cls.OFFERED, cls.ACCEPTED}:
            messages.error(
                request,
                _("Offers which have been sent or accepted cannot be deleted."),
            )
            return False
        if instance.planned_work.exists():
            return None
        return super().allow_delete(instance, request)

    @property
    def services_changeable(self):
        """Services of offers which have been sent stay as they were sent"""
        return self.status in {self.IN_PREPARATION, self.SERVICE_GROUP}

    @property
    def is_accepted(self):
        return self.status == self.ACCEPTED

    @property
    def is_declined(self):
        """Declined or discarded: doesn't count anymore"""
        return self.status in self.NOT_PURSUED

    @property
    def should_collapse(self):
        return (
            self.is_declined
            or bool(self.work_completed_on)
            or (self.is_budget_retainer and not (self.status <= self.OFFERED))
        )

    def flat_rate_error(self, rate, services=None):
        """Error when the discount would be larger than the subtotal with
        the flat rate for ``services`` (all by default), else None"""
        services = list(self.services.all() if services is None else services)
        subtotal = self.subtotal
        for service in services:
            if service.is_optional:
                continue
            subtotal -= service.service_cost
            subtotal += (service.cost or Z2) + (service.effort_hours or Z1) * rate
        if self.discount > subtotal:
            return gettext(
                "The discount of the offer %(offer)s would be larger than its subtotal."
            ) % {"offer": self}
        return None

    def copy_to(self, *, project, owned_by):
        """Copy the offer with its services and headings, in preparation"""
        if project.customer_id == self.project.customer_id:
            postal_address = self.postal_address
        elif choices := postal_address_choices(
            person=project.contact, organization=project.customer
        ):
            postal_address = choices[0][1]
        else:
            postal_address = ""
        offer = Offer.objects.create(
            project=project,
            postal_address=postal_address,
            title=self.title,
            description=self.description,
            owned_by=owned_by,
            discount=self.discount,
            liable_to_vat=self.liable_to_vat,
            show_service_details=self.show_service_details,
            is_budget_retainer=self.is_budget_retainer,
        )
        for service in self.services.all():
            new = Service(
                project=project,
                offer=offer,
                # Not copied: Invoicing may have disabled logging on the
                # original
                is_optional=service.is_optional,
                title=service.title,
                description=service.description,
                position=service.position,
                effort_type=service.effort_type,
                effort_hours=service.effort_hours,
                effort_rate=service.effort_rate,
                cost=service.cost,
                third_party_costs=service.third_party_costs,
            )
            if project.flat_rate is not None:
                with override(settings.WORKBENCH.PDF_LANGUAGE):
                    new.effort_type = gettext("flat rate")
                new.effort_rate = project.flat_rate
            new.save(skip_related_model=True)
        for heading in self.headings.all():
            OfferHeading.objects.create(
                offer=offer,
                title=heading.title,
                description=heading.description,
                position=heading.position,
            )
        offer.save()
        return offer

    def last_closed(self):
        """The status and the date the offer was last accepted or declined
        on, from the audit log; e.g. for offers reopened for editing"""
        from workbench.audit.models import LoggedAction

        action = (
            LoggedAction.objects
            .for_model(Offer)
            .filter(row_data__id=str(self.pk), row_data__closed_on__isnull=False)
            .order_by("-event_id")
            .first()
        )
        if action is None:
            return None
        return (
            int(action.row_data["status"]),
            dt.date.fromisoformat(action.row_data["closed_on"]),
        )

    @property
    def service_cost_excl_third_party_costs(self):
        """The base of percentage discounts: the non-optional services
        without third party costs. Prefetch ``services`` for many offers"""
        return sum(
            (
                service.service_cost_excl_third_party_costs
                for service in self.services.all()
                if not service.is_optional
            ),
            Z2,
        )

    @property
    def gross_margin(self):
        """The total excl. tax (after the discount) without the third party
        costs of the non-optional services, e.g. what counts as won business;
        projects deduct the larger of offered and logged third party costs
        instead (``gross_margin_components()``). Prefetch ``services`` for
        many offers"""
        return self.total_excl_tax - sum(
            (
                service.third_party_costs or Z2
                for service in self.services.all()
                if not service.is_optional
            ),
            Z2,
        )

    def items(self):
        """The services and headings in the order they are shown"""
        return offer_items(services=self.services.all(), headings=self.headings.all())


class OfferHeading(models.Model):
    """Headings structure the services of an offer. They share the
    positions of the offer's services and have no amounts"""

    offer = models.ForeignKey(
        Offer,
        on_delete=models.CASCADE,
        related_name="headings",
        verbose_name=_("offer"),
    )
    title = models.CharField(_("title"), max_length=200)
    description = models.TextField(_("description"), blank=True)
    position = models.IntegerField(_("position"), default=0)

    class Meta:
        ordering = ["position", "pk"]
        verbose_name = _("heading")
        verbose_name_plural = _("headings")

    def __str__(self):
        return self.title


def offer_items(*, services, headings):
    """Services and headings ordered by their position, headings first when
    positions are equal"""
    return sorted(
        [*services, *headings],
        key=lambda item: (
            item.position,
            not isinstance(item, OfferHeading),
            item.pk or 0,
        ),
    )


def item_keys(items):
    """Keys of services and headings for ``Offer.item_order``"""
    return [
        f"{'h' if isinstance(item, OfferHeading) else 's'}{item.pk}" for item in items
    ]


def save_positions(items):
    """Positions 10, 20, ... for services and headings in this order"""
    for index, item in enumerate(items, 1):
        if item.position != 10 * index:
            item.position = 10 * index
            type(item).objects.filter(pk=item.pk).update(position=item.position)
    for offer in Offer.objects.filter(
        pk__in={item.offer_id for item in items if item.offer_id}
    ):
        Offer.objects.filter(pk=offer.pk).update(item_order=item_keys(offer.items()))


def place_heading(heading, *, before=None):
    """Save the heading in front of the service ``before`` of its offer, or
    at the end, and renumber the offer's services and headings"""
    if heading.pk is None:
        heading.save()
    items = [item for item in heading.offer.items() if item != heading]
    index = items.index(before) if before is not None else len(items)
    items.insert(index, heading)
    save_positions(items)


def reorder_services(services, *, headings):
    """Services in a new order, the headings stay where they are: each keeps
    its place in the list of services and headings"""
    items = offer_items(services=services, headings=headings)
    ordered = iter(services)
    save_positions([
        item if isinstance(item, OfferHeading) else next(ordered) for item in items
    ])
