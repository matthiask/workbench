import datetime as dt

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist
from django.db import connections, models, transaction
from django.db.models import Case, F, Q, Sum, When
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.html import format_html
from django.utils.timesince import timesince
from django.utils.translation import gettext, gettext_lazy as _

from workbench.accounts.models import User
from workbench.audit.models import LoggedAction
from workbench.contacts.models import Organization, Person
from workbench.invoices.utils import recurring
from workbench.logbook.models import HOURS_FOR_INVOICING, LoggedCost, LoggedHours
from workbench.projects.models import Project
from workbench.reporting.models import FreezeDate
from workbench.reporting.utils import sum_of
from workbench.services.models import ServiceBase
from workbench.tools.formats import Z1, Z2, currency, local_date_format
from workbench.tools.models import (
    ModelWithTotal,
    MoneyField,
    SearchQuerySet,
    default_tax_rate,
    everyone_q,
)
from workbench.tools.search import refresh_fts
from workbench.tools.urls import model_urls
from workbench.tools.validation import in_days, raise_if_errors


def overdue_q():
    """Sent invoices overdue for more than two weeks whose reminders haven't
    been postponed; credits and invoices whose down payments cover the total
    aren't paid by the customer"""
    return Q(
        Q(postpone_reminders_until__isnull=True)
        | Q(postpone_reminders_until__lte=dt.date.today()),
        status=Invoice.SENT,
        due_on__isnull=False,
        due_on__lte=in_days(-15),
        total__gt=0,
    ) & ~Q(type=Invoice.CREDIT)


def drafts_q(*, days=0):
    """Invoices in preparation; those of recurring invoices created in advance
    only count from the day they would have been created otherwise (``days``
    after it)"""
    day = in_days(-days)
    return Q(
        Q(recurring_invoice__isnull=True)
        | Q(service_period_from__isnull=True)
        | Q(
            service_period_from__lte=day - F("recurring_invoice__create_invoice_on_day")
        ),
        status=Invoice.IN_PREPARATION,
    )


class InvoiceQuerySet(SearchQuerySet):
    def open(self):
        return self.filter(status__in=(Invoice.IN_PREPARATION, Invoice.SENT))

    def invoiced(self):
        return self.filter(status__in=Invoice.INVOICED_STATUSES)

    def outstanding(self, *, on):
        """Invoices which have been sent but not paid yet on the given date"""
        return self.invoiced().filter(
            Q(invoiced_on__lte=on), Q(closed_on__gt=on) | Q(closed_on__isnull=True)
        )

    def due(self):
        return self.filter(
            status=Invoice.SENT, due_on__isnull=False, due_on__lte=dt.date.today()
        )

    def overdue(self):
        return self.filter(overdue_q())

    def late_due_date(self):
        """Due unusually long after the invoice date"""
        return self.exclude(status=Invoice.CANCELED).filter(
            due_on__gt=F("invoiced_on") + dt.timedelta(days=Invoice.UNEXPECTED_DUE_DAYS)
        )

    def reminders_postponed(self):
        return self.filter(
            status=Invoice.SENT, postpone_reminders_until__gt=dt.date.today()
        )

    def sent_dated_in_future(self):
        return self.filter(status=Invoice.SENT, invoiced_on__gt=dt.date.today())

    def old_drafts(self):
        """In preparation for more than 30 days"""
        return self.filter(
            drafts_q(days=30),
            created_at__lt=timezone.now() - dt.timedelta(days=30),
        )

    def down_payments_not_applied(self):
        """Down payments of open projects no invoice deducts yet; those of
        recurring invoices with their own project pay for its work, usually
        no invoice ever deducts them"""
        return (
            self
            .invoiced()
            .filter(
                type=Invoice.DOWN_PAYMENT,
                down_payment_applied_to__isnull=True,
                project__closed_on__isnull=True,
            )
            .exclude(recurring_invoice__create_project=True)
        )

    def autodunning(self):
        return self.overdue().filter(
            Q(last_reminded_on__isnull=True) | Q(last_reminded_on__lte=in_days(-30))
        )

    def maybe_actionable(self, *, user=None, shared=True, everyone=False):
        """Invoices in preparation and overdue invoices of the user and of
        people who left on their projects; if ``shared`` also those of people
        who left nobody else takes care of (e.g. of their recurring
        invoices and their projects), for bookkeeping (``user=None``: only those); ``everyone``:
        all of them"""
        actionable = drafts_q() | overdue_q()
        return (
            self
            .filter(
                actionable,
                (
                    # Invoices of people who left go to the owner of the open
                    # project and to those who worked on it recently
                    Q(owned_by=user)
                    | Q(
                        Q(project__owned_by=user)
                        | Q(
                            project__in=LoggedHours.objects.filter(
                                rendered_by=user, rendered_on__gte=in_days(-30)
                            ).values("service__project")
                        ),
                        owned_by__is_active=False,
                        project__closed_on__isnull=True,
                    )
                    # Without open project, they go to the active owner of the
                    # closed project, else to bookkeeping (or the admins if
                    # nobody has bookkeeping)
                    | Q(
                        actionable,
                        owned_by__is_active=False,
                        project__closed_on__isnull=False,
                        project__owned_by=user,
                    )
                    if user
                    else Q(pk__in=[])
                )
                | (
                    Q(
                        Q(project__isnull=True)
                        | Q(
                            project__closed_on__isnull=False,
                            project__owned_by__is_active=False,
                        )
                        # Open projects of people who left nobody active
                        # worked on recently (e.g. the projects of their
                        # recurring invoices)
                        | Q(
                            Q(project__closed_on__isnull=True),
                            Q(project__owned_by__is_active=False),
                            ~Q(
                                project__in=LoggedHours.objects.filter(
                                    rendered_by__is_active=True,
                                    rendered_on__gte=in_days(-30),
                                ).values("service__project")
                            ),
                        ),
                        actionable,
                        owned_by__is_active=False,
                    )
                    if shared
                    and (
                        user is None
                        or (
                            user.is_active
                            and user in User.objects.bookkeeping_or_admins()
                        )
                    )
                    else Q(pk__in=[])
                )
                | everyone_q(everyone),
            )
            .select_related("project", "owned_by")
            .order_by(
                # Overdue invoices first, longest overdue first, then those in
                # preparation (which have a due date too), oldest first
                Case(When(status=Invoice.SENT, then=0), default=1),
                F("due_on").asc(nulls_last=True),
                "created_at",
                "pk",
            )
        )


@model_urls
class Invoice(ModelWithTotal):
    # Reminders may be postponed at most this far into the future. Anything
    # beyond this isn't a clarification anymore, it's forgetting about the
    # invoice.
    MAX_POSTPONE_REMINDERS_DAYS = 60
    # Postponements longer than this are possible but have to be confirmed.
    UNEXPECTED_POSTPONE_REMINDERS_DAYS = 30
    # Invoices due more than this many days after the invoice date are possible
    # but have to be confirmed. A month, e.g. from November 30 to December 31.
    UNEXPECTED_DUE_DAYS = 31

    IN_PREPARATION = 10
    SENT = 20
    PAID = 40
    CANCELED = 50

    STATUS_CHOICES = (
        (IN_PREPARATION, _("In preparation")),
        (SENT, _("Sent")),
        (PAID, _("Paid")),
        (CANCELED, _("Canceled")),
    )
    INVOICED_STATUSES = {SENT, PAID}

    FIXED = "fixed"
    DOWN_PAYMENT = "down-payment"
    SERVICES = "services"
    CREDIT = "credit"

    TYPE_CHOICES = (
        (FIXED, _("Fixed amount")),
        (DOWN_PAYMENT, _("Down payment")),
        (SERVICES, _("Services")),
        (CREDIT, _("Credit")),
    )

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
    project = models.ForeignKey(
        Project,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("project"),
        related_name="invoices",
    )
    recurring_invoice = models.ForeignKey(
        "RecurringInvoice",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("recurring invoice"),
        related_name="invoices",
    )

    invoiced_on = models.DateField(_("invoiced on"), blank=True, null=True)
    due_on = models.DateField(_("due on"), blank=True, null=True)
    closed_on = models.DateField(
        _("closed on"),
        blank=True,
        null=True,
        help_text=_(
            "Payment date for paid invoices, date of"
            " replacement or cancellation otherwise."
        ),
    )
    last_reminded_on = models.DateField(_("last reminded on"), blank=True, null=True)
    postpone_reminders_until = models.DateField(
        _("postpone reminders until"),
        blank=True,
        null=True,
        help_text=_(
            "The invoice is left out of the reminders list until this date,"
            " for example while a question of the customer is being clarified."
        ),
    )

    title = models.CharField(_("title"), max_length=200)
    description = models.TextField(_("description"), blank=True)
    service_period_from = models.DateField(
        _("service period from"), blank=True, null=True
    )
    service_period_until = models.DateField(
        _("service period until"), blank=True, null=True
    )
    owned_by = models.ForeignKey(
        User, on_delete=models.PROTECT, verbose_name=_("owner")
    )

    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    status = models.PositiveIntegerField(
        _("status"), choices=STATUS_CHOICES, default=IN_PREPARATION
    )
    type = models.CharField(_("type"), max_length=20, choices=TYPE_CHOICES)
    down_payment_applied_to = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("down payment applied to"),
        related_name="down_payment_invoices",
    )
    down_payment_total = MoneyField(_("down payment total"), default=Z2)
    third_party_costs = MoneyField(
        _("third party costs"),
        default=Z2,
        help_text=_("Only used for statistical purposes."),
    )

    postal_address = models.TextField(_("postal address"))

    _code = models.IntegerField(_("code"))
    _fts = models.TextField(editable=False, blank=True)

    payment_notice = models.TextField(
        _("payment notice"),
        blank=True,
        help_text=_("Assigning a credit entry adds its details."),
    )

    archived_at = models.DateTimeField(_("freezed at"), blank=True, null=True)

    objects = InvoiceQuerySet.as_manager()

    class Meta:
        ordering = ("-id",)
        verbose_name = _("invoice")
        verbose_name_plural = _("invoices")
        # Invoice numbers are on documents, two invoices created at the same
        # time mustn't get the same one
        constraints = [
            models.UniqueConstraint(
                fields=["project", "_code"],
                condition=Q(project__isnull=False),
                name="invoices_invoice_unique_code_per_project",
            ),
            models.UniqueConstraint(
                fields=["_code"],
                condition=Q(project__isnull=True),
                name="invoices_invoice_unique_code_without_project",
            ),
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._orig_status = self.status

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
        return " ".join(
            str(part)
            for part in [
                self.code,
                self.customer.name,
                self.contact.full_name if self.contact else "",
                self.project.title if self.project else "",
            ]
        )

    def save(self, *args, **kwargs):
        new = not self.pk
        if new:
            if self.project_id:
                self._code = RawSQL(
                    "SELECT COALESCE(MAX(_code), 0) + 1 FROM invoices_invoice"
                    " WHERE project_id = %s",
                    (self.project_id,),
                )
            else:
                self._code = RawSQL(
                    "SELECT COALESCE(MAX(_code), 0) + 1 FROM invoices_invoice"
                    " WHERE project_id IS NULL",
                    (),
                )
            super().save(*args, **kwargs)
            self.refresh_from_db()

        self._fts = self.fts_text()
        if (
            self.invoiced_on
            and self.last_reminded_on
            and self.last_reminded_on < self.invoiced_on
        ):
            # Reset last_reminded_on if it is before invoiced_on
            self.last_reminded_on = None

        if new:
            super().save()
        else:
            super().save(*args, **kwargs)

        if not new:
            self._refresh_payment_fts()

        if self.status == self.CANCELED:
            self._unlink_logbook()
            self._unlink_down_payments()

    save.alters_data = True

    def delete(self, *args, **kwargs):
        assert self.status <= self.IN_PREPARATION, (
            "Trying to delete an invoice not in preparation"
        )
        super().delete(*args, **kwargs)

    delete.alters_data = True

    def _refresh_payment_fts(self):
        """Payments are found by the title etc. of their invoice"""
        from workbench.credit_control.models import CreditEntry

        payments = CreditEntry.objects.filter(invoice=self)
        if any(payment._fts != payment.fts_text() for payment in payments):
            refresh_fts(payments)

    def _calculate_total(self):
        if self.type == self.SERVICES:
            services = self.services.all() if self.pk else []
            self.subtotal = sum((service.service_cost for service in services), Z2)
            self.third_party_costs = sum(
                (
                    service.third_party_costs
                    for service in services
                    if service.third_party_costs
                ),
                Z2,
            )
        super()._calculate_total()

    @property
    def gross_margin(self):
        """The total excl. tax (after the discount) without the invoice's
        third party costs, like ``ProjectedInvoice.gross_margin``; projects
        deduct the larger of invoiced and logged third party costs instead
        (``gross_margin_components()``)"""
        return self.total_excl_tax - (self.third_party_costs or Z2)

    @property
    def code(self):
        return (
            "%s-%04d" % (self.project.code, self._code)
            if self.project
            else "%05d" % self._code
        )

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        errors = {}

        if self.status >= self.SENT and (not self.invoiced_on or not self.due_on):
            errors["status"] = _("Invoice and/or due date missing for selected state.")

        if self.status <= self.SENT and self.closed_on:
            errors["status"] = _("Invalid status when closed on is already set.")

        # Paid or cancelled invoices would stay open until then
        if self.closed_on and self.closed_on > dt.date.today():
            errors["closed_on"] = _("The closing date can't be after today.")

        if self.invoiced_on and self.due_on and self.invoiced_on > self.due_on:
            errors["due_on"] = _("Due date has to be after invoice date.")

        if self.postpone_reminders_until and self.postpone_reminders_until > in_days(
            self.MAX_POSTPONE_REMINDERS_DAYS
        ):
            errors["postpone_reminders_until"] = _(
                "Reminders cannot be postponed by more than %(days)s days"
                " (that would be later than %(date)s)."
            ) % {
                "days": self.MAX_POSTPONE_REMINDERS_DAYS,
                "date": local_date_format(in_days(self.MAX_POSTPONE_REMINDERS_DAYS)),
            }

        if (
            self.type in {self.SERVICES, self.DOWN_PAYMENT, self.CREDIT}
            and not self.project
        ):
            errors["__all__"] = _("Invoices of type %(type)s require a project.") % {
                "type": self.get_type_display()
            }

        if self.status == Invoice.CANCELED and not self.payment_notice:
            errors["payment_notice"] = _(
                "Please provide a short reason for the invoice cancellation."
            )
        if self.status == Invoice.PAID and not self.payment_notice:
            # Assigning credit entries writes their details
            errors["payment_notice"] = _(
                "Please provide a short payment notice, e.g. when and how the"
                " invoice has been paid."
            )

        if bool(self.service_period_from) != bool(self.service_period_until):
            errors["service_period_from"] = errors["service_period_until"] = _(
                "Either fill in both fields or none."
            )
        if (
            self.service_period_from
            and self.service_period_until
            and self.service_period_from > self.service_period_until
        ):
            errors["service_period_until"] = _("Until date has to be after from date.")

        raise_if_errors(errors, exclude)

    @property
    def is_invoiced(self):
        return self.status in self.INVOICED_STATUSES

    @property
    def is_freezed(self):
        if self.archived_at:
            return True

        if (
            self.status >= self.SENT
            and self.invoiced_on
            and (freeze := FreezeDate.objects.up_to())
        ):
            return self.invoiced_on <= freeze

        return False

    @property
    def pretty_status(self):
        d = {
            "invoiced_on": (
                local_date_format(self.invoiced_on) if self.invoiced_on else None
            ),
            "due_on": (local_date_format(self.due_on) if self.due_on else None),
            "reminded_on": (
                local_date_format(self.last_reminded_on)
                if self.last_reminded_on
                else None
            ),
            "created_at": local_date_format(timezone.localdate(self.created_at)),
            "closed_on": (
                local_date_format(self.closed_on) if self.closed_on else None
            ),
            "postponed_until": (
                local_date_format(self.postpone_reminders_until)
                if self.postpone_reminders_until
                else None
            ),
        }

        if self.status == self.IN_PREPARATION:
            return _("In preparation since %(created_at)s") % d
        if self.status == self.SENT:
            if self.reminders_are_postponed:
                return (
                    _(
                        "Sent on %(invoiced_on)s,"
                        " reminders postponed until %(postponed_until)s"
                    )
                    % d
                )

            if self.last_reminded_on:
                return _("Sent on %(invoiced_on)s, reminded on %(reminded_on)s") % d

            if self.due_on:
                return _("Sent on %(invoiced_on)s, due on %(due_on)s") % d

            return _("Sent on %(invoiced_on)s") % d
        if self.status == self.PAID:
            return _("Paid on %(closed_on)s") % d
        return self.get_status_display()

    @property
    def pretty_last_reminded_on(self):
        if self.last_reminded_on:
            if self.last_reminded_on == dt.date.today():
                relative = gettext("today")
            else:
                relative = timesince(self.last_reminded_on, depth=1)
            return f"{local_date_format(self.last_reminded_on)} ({relative})"
        return gettext("Not reminded yet")

    @property
    def due_days(self):
        """Days between the invoice date and the due date"""
        if self.invoiced_on and self.due_on:
            return (self.due_on - self.invoiced_on).days
        return None

    @property
    def reminders_are_postponed(self):
        return bool(
            self.postpone_reminders_until
            and self.postpone_reminders_until > dt.date.today()
        )

    def payment_reminders_sent_at(self):
        from workbench.tools.history import (
            changes,  # Avoid a circular import
        )

        actions = LoggedAction.objects.for_model(self).with_data(id=self.id)
        return [
            day
            for day in [
                change.values["last_reminded_on"]
                for change in changes(self, {"last_reminded_on"}, actions)
            ]
            if day
        ]

    @property
    def status_badge(self):
        css = {
            self.IN_PREPARATION: "info",
            self.SENT: "success",
            self.PAID: "light",
            self.CANCELED: "danger",
        }[self.status]

        if self.status == self.SENT and (
            self.last_reminded_on or (self.due_on and dt.date.today() > self.due_on)
        ):
            css = "warning"

        return format_html(
            '<span class="badge text-bg-{}" data-bs-toggle="tooltip" title="{}">'
            "{}</span>",
            css,
            self.status_details,
            self.pretty_status,
        )

    @property
    def status_details(self):
        """All dates of the invoice and its service period, one per line"""

        def line(text, day):
            return text % {"day": local_date_format(day)} if day else None

        lines = [
            line(_("Created on %(day)s"), timezone.localdate(self.created_at)),
            line(_("Invoiced on %(day)s"), self.invoiced_on),
            line(_("Due on %(day)s"), self.due_on),
            line(_("Last reminded on %(day)s"), self.last_reminded_on),
        ]
        if self.reminders_are_postponed:
            lines.append(
                line(
                    _("Reminders postponed until %(day)s"),
                    self.postpone_reminders_until,
                )
            )
        if self.status == self.PAID:
            lines.append(line(_("Paid on %(day)s"), self.closed_on))
        elif self.status == self.CANCELED:
            lines.append(line(_("Canceled on %(day)s"), self.closed_on))
        if self.service_period:
            lines.append(_("Service period %s") % self.service_period)
        return "\n".join(str(line) for line in lines if line)

    def invoiced_hours(self):
        """The hours of the invoice's services (hours for invoicing)"""
        return self.services.aggregate(hours=Sum("effort_hours", default=Z1))["hours"]

    @property
    def subtotal_title(self):
        if self.type == self.DOWN_PAYMENT:
            return _("Total excl. tax")
        return _("Subtotal")

    @property
    def total_label(self):
        """total_title for the detail page, which marks the amount instead"""
        if self.type == self.DOWN_PAYMENT:
            return _("Down payment total")
        if self.type == self.CREDIT:
            return _("Credit total")
        return _("Total")

    @property
    def total_title(self):
        if self.type == self.DOWN_PAYMENT:
            return (
                _("Down payment total %(currency)s incl. tax")
                if self.liable_to_vat
                else _("Down payment total %(currency)s")
            ) % {"currency": settings.WORKBENCH.CURRENCY}
        if self.type == self.CREDIT:
            return (
                _("Credit total %(currency)s incl. tax")
                if self.liable_to_vat
                else _("Credit total %(currency)s")
            ) % {"currency": settings.WORKBENCH.CURRENCY}
        return (
            _("Total %(currency)s incl. tax")
            if self.liable_to_vat
            else _("Total %(currency)s")
        ) % {"currency": settings.WORKBENCH.CURRENCY}

    def _ordered_services(self, project_services):
        return [
            service
            for _offer, service in sorted(
                (service.offer, service) for service in project_services
            )
        ]

    # Where the lines of services invoices come from
    OFFER = "offer"
    # The entries which haven't been invoiced yet; after invoicing the offer
    # that's the surplus (everything logged afterwards)
    LOGBOOK = "logbook"

    def create_services_from_logbook(
        self, project_services, *, logbook_cutoff_date=None
    ):
        self.create_services(
            project_services,
            sources=dict.fromkeys((ps.id for ps in project_services), self.LOGBOOK),
            logbook_cutoff_date=logbook_cutoff_date,
            skip_empty=True,
        )

    def create_services_from_offer(self, project_services):
        self.create_services(
            project_services,
            sources=dict.fromkeys((ps.id for ps in project_services), self.OFFER),
        )

    def create_services(
        self,
        project_services,
        *,
        sources,
        logbook_cutoff_date=None,
        overrides=None,
        skip_empty=False,
        created_before=None,
    ):
        """Invoice lines for the services as offered or as logged (the entries
        not invoiced yet), by ``sources`` (service ID to source); lines take
        the entries up to the logbook cutoff date

        ``overrides`` (service ID to a dict of line fields) replaces the
        title, description, hours, rate or cost of lines, the source still
        decides which logbook entries the line takes."""
        assert self.project, "cannot call create_services without project"

        for position, ps in enumerate(self._ordered_services(project_services)):
            source = sources[ps.id]
            not_archived_effort = ps.loggedhours.filter(
                archived_at__isnull=True
            ).order_by()
            not_archived_costs = ps.loggedcosts.filter(
                archived_at__isnull=True
            ).order_by()
            # Entries logged after loading the form weren't shown, they stay
            # for the next invoice
            if created_before:
                not_archived_effort = not_archived_effort.filter(
                    created_at__lte=created_before
                )
                not_archived_costs = not_archived_costs.filter(
                    created_at__lte=created_before
                )
            # Also for lines invoiced as offered, later entries stay open
            if logbook_cutoff_date:
                not_archived_effort = not_archived_effort.filter(
                    rendered_on__lte=logbook_cutoff_date
                )
                not_archived_costs = not_archived_costs.filter(
                    rendered_on__lte=logbook_cutoff_date
                )
            service = Service(
                invoice=self,
                project_service=ps,
                title=ps.title,
                description=line_description(ps),
                position=position + 1,
                effort_rate=ps.effort_rate,
                effort_type=ps.effort_type,
            )

            if source == self.OFFER:
                service.effort_hours = ps.effort_hours
                service.cost = ps.cost
                service.third_party_costs = ps.third_party_costs
            else:
                service.effort_hours = sum_of(
                    not_archived_effort, field=HOURS_FOR_INVOICING, default=Z1
                )
                service.cost = sum_of(not_archived_costs, field="cost")
                service.third_party_costs = sum_of(
                    not_archived_costs.filter(third_party_costs__isnull=False),
                    field="third_party_costs",
                    default=None,
                )

            source_cost = service.cost or Z2
            for field, value in (overrides or {}).get(ps.id, {}).items():
                setattr(service, field, value)
            # A lowered cost contains at most itself as third party costs, the
            # rest would be deducted again with the invoice or the logbook
            # entry containing it
            if service.third_party_costs and (service.cost or Z2) < source_cost:
                service.third_party_costs = min(
                    service.third_party_costs, service.cost or Z2
                )
            # Selected services are invoiced, also with 0 (e.g. to write off
            # the logged work)
            if skip_empty and not (service.effort_hours or service.cost):
                continue

            service.save(skip_related_model=True)
            not_archived_effort.update(
                invoice_service=service, archived_at=timezone.now()
            )
            not_archived_costs.update(
                invoice_service=service, archived_at=timezone.now()
            )

        (
            self.service_period_from,
            self.service_period_until,
        ) = self.service_period_from_logbook()
        self.save()

    def _unlink_logbook(self):
        LoggedHours.objects.filter(invoice_service__invoice=self).update(
            invoice_service=None, archived_at=None
        )
        LoggedCost.objects.filter(invoice_service__invoice=self).update(
            invoice_service=None, archived_at=None
        )

    def _unlink_down_payments(self):
        self.down_payment_invoices.update(down_payment_applied_to=None)

    @classmethod
    def allow_delete(cls, instance, request):
        if instance.is_freezed:
            messages.error(request, _("Archived invoices cannot be deleted."))
            return False
        if instance.status > instance.IN_PREPARATION:
            messages.error(
                request, _("Invoices in preparation may be deleted, others not.")
            )
            return False
        # Also invoices put back into preparation, the payment happened
        try:
            instance.creditentry  # noqa: B018
        except ObjectDoesNotExist:
            return None
        messages.error(
            request,
            _(
                "A payment has been assigned to this invoice, it cannot be"
                " deleted. Cancel it or unassign the payment first."
            ),
        )
        return False

    def service_period_from_logbook(self):
        with connections["default"].cursor() as cursor:
            cursor.execute(
                """
with sq as (
    select min(rendered_on) as min_date, max(rendered_on) as max_date
    from logbook_loggedhours log
    left join invoices_service i_s on log.invoice_service_id=i_s.id
    where i_s.invoice_id=%s

    union all

    select min(rendered_on) as min_date, max(rendered_on) as max_date
    from logbook_loggedcost log
    left join invoices_service i_s on log.invoice_service_id=i_s.id
    where i_s.invoice_id=%s
)
select min(min_date), max(max_date) from sq
                """,
                [self.id, self.id],
            )
            return next(iter(cursor))

    @property
    def service_period(self):
        period = [self.service_period_from, self.service_period_until]
        return (
            "{} - {}".format(*tuple(local_date_format(day) for day in period))
            if all(period)
            else None
        )


@model_urls
class Service(ServiceBase):
    RELATED_MODEL_FIELD = "invoice"

    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.CASCADE,
        related_name="services",
        verbose_name=_("invoice"),
    )
    project_service = models.ForeignKey(
        "projects.Service",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="invoice_services",
        verbose_name=_("project service"),
    )

    def get_absolute_url(self):
        return self.invoice.get_absolute_url()

    @classmethod
    def allow_update(cls, instance, request):
        if instance.invoice.status > instance.invoice.IN_PREPARATION:
            messages.error(
                request,
                _(
                    "Cannot modify a service bound to an invoice"
                    " which is not in preparation anymore."
                ),
            )
            return False
        return True

    @classmethod
    def allow_delete(cls, instance, request):
        if not cls.allow_update(instance, request):
            return False
        if instance.invoice.discount > instance.invoice.subtotal - (
            instance.service_cost or Z2
        ):
            messages.error(
                request,
                _(
                    "The discount would be larger than the subtotal."
                    " Lower the discount first."
                ),
            )
            return False
        return True

    def delete(self, *args, **kwargs):
        invoice = self.invoice
        period = invoice.service_period_from_logbook()

        self.loggedhours_set.update(invoice_service=None, archived_at=None)
        self.loggedcost_set.update(invoice_service=None, archived_at=None)

        super().delete(*args, **kwargs)

        invoice.save()  # Recalculate total

        # The service period may have been changed by hand, don't change it
        # silently (shown by the generic delete view)
        if (new_period := invoice.service_period_from_logbook()) != period and all(
            new_period
        ):
            self.delete_warnings = [
                _(
                    "The logged hours and costs of this invoice now cover the"
                    " service period %(period)s. Update the invoice's service"
                    " period if necessary."
                )
                % {"period": " - ".join(local_date_format(day) for day in new_period)}
            ]

    delete.alters_data = True


def line_description(project_service):
    """The description of invoice lines: the service's description and its
    external reference (e.g. an issue), copied so that invoices don't change
    afterwards"""
    return "\n".join(
        filter(
            None,
            [
                project_service.description.rstrip(),
                project_service.external_reference.strip(),
            ],
        )
    )


class RecurringInvoiceQuerySet(SearchQuerySet):
    def renewal_candidates(self):
        today = dt.date.today()
        return (
            self
            .annotate(_start=Coalesce("next_period_starts_on", "starts_on"))
            .filter(
                Q(_start__lte=today - F("create_invoice_on_day")),
                Q(ends_on__isnull=True) | Q(ends_on__gte=F("_start")),
            )
            .select_related("customer", "contact", "owned_by")
        )

    def open(self):
        return self.filter(Q(ends_on__isnull=True) | Q(ends_on__gte=dt.date.today()))

    def closed(self):
        return self.filter(Q(ends_on__isnull=False) & Q(ends_on__lt=dt.date.today()))

    def maybe_actionable(self):
        return self.open().filter(owned_by__is_active=False)


@model_urls
class RecurringInvoice(ModelWithTotal):
    PERIODICITY_CHOICES = [
        ("yearly", _("yearly")),
        ("quarterly", _("quarterly")),
        ("monthly", _("monthly")),
        ("weekly", _("weekly")),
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
    site = models.ForeignKey(
        "hosting.Site",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("site"),
        related_name="recurringinvoices",
    )

    title = models.CharField(_("title"), max_length=200)
    description = models.TextField(_("description"), blank=True)
    owned_by = models.ForeignKey(
        User, on_delete=models.PROTECT, verbose_name=_("owner")
    )

    created_at = models.DateTimeField(_("created at"), default=timezone.now)

    third_party_costs = MoneyField(
        _("third party costs"),
        default=Z2,
        help_text=_("Only used for statistical purposes."),
    )
    postal_address = models.TextField(_("postal address"))

    @property
    def tax_rate(self):
        """Recurring invoices have no tax rate of their own (the attribute
        removes the field of ``ModelWithTotal``), they and their invoices use
        the current one"""
        return default_tax_rate()

    starts_on = models.DateField(_("starts on"), default=dt.date.today)
    ends_on = models.DateField(_("cancel the auto-renewal on"), blank=True, null=True)
    periodicity = models.CharField(
        _("periodicity"), max_length=20, choices=PERIODICITY_CHOICES
    )
    create_invoice_on_day = models.IntegerField(
        _("create invoice on day"),
        default=-20,
        help_text=_(
            "Invoices are created 20 days before their period begins by default."
        ),
    )
    next_period_starts_on = models.DateField(
        _("next period starts on"), blank=True, null=True
    )

    create_project = models.BooleanField(
        _("Create project?"),
        help_text=_("Invoices are created without projects by default."),
        default=False,
    )
    PREPARE = "prepare"
    MARK_AS_SENT = "mark_as_sent"
    SEND = "send"
    NEW_INVOICES_CHOICES = [
        (PREPARE, _("Create them in preparation")),
        (
            MARK_AS_SENT,
            _("Create them and mark them as sent (if they are sent another way)"),
        ),
        (SEND, _("Send them by email automatically")),
    ]
    new_invoices = models.CharField(
        _("new invoices"),
        max_length=20,
        choices=NEW_INVOICES_CHOICES,
        default=PREPARE,
        help_text=_(
            "New invoices which would be dated on or before the freeze date"
            " are dated the day after it."
        ),
    )
    send_to = models.EmailField(
        _("recipient"),
        blank=True,
        help_text=_(
            "Proposed: the accounts payable address of the organization, the"
            " contact or the central address. The owner gets a copy and the"
            " replies."
        ),
    )
    mail_subject = models.CharField(_("subject"), max_length=200, blank=True)
    mail_body = models.TextField(
        _("text"),
        blank=True,
        help_text=_(
            "{code}, {total}, {due_on} and {service_period} are replaced with"
            " the values of each invoice."
        ),
    )

    _fts = models.TextField(editable=False, blank=True)

    objects = RecurringInvoiceQuerySet.as_manager()

    class Meta:
        ordering = ["customer__name", "title", "pk"]
        verbose_name = _("recurring invoice")
        verbose_name_plural = _("recurring invoices")

    def __str__(self):
        return f"{self.title} - {self.owned_by.get_short_name()}"

    def __html__(self):
        return format_html("{} - {}", self.title, self.owned_by.get_short_name())

    def fts_text(self):
        parts = [self.customer.name, self.contact.full_name if self.contact else ""]
        return " ".join(filter(None, parts))

    def save(self, *args, **kwargs):
        self._fts = self.fts_text()
        super().save(*args, **kwargs)

    save.alters_data = True

    @property
    def pretty_status(self):
        # The end date cancels the auto-renewal, the period running on it is
        # invoiced in full
        if self.ends_on:
            return _(
                "%(periodicity)s from %(from)s, auto-renewal cancelled on %(until)s"
            ) % {
                "periodicity": self.get_periodicity_display(),
                "from": local_date_format(self.starts_on),
                "until": local_date_format(self.ends_on),
            }
        return _("%(periodicity)s from %(from)s") % {
            "periodicity": self.get_periodicity_display(),
            "from": local_date_format(self.starts_on),
        }

    @property
    def pretty_next_period(self):
        start = self.next_period_starts_on or self.starts_on
        if self.ends_on and self.ends_on < start:
            return ""
        create = start + dt.timedelta(days=self.create_invoice_on_day)

        return _(
            "Next period starts on %(start)s, invoice will be created on %(create)s"
        ) % {"start": local_date_format(start), "create": local_date_format(create)}

    @property
    def status_badge(self):
        return format_html(
            '<span class="badge text-bg-{}">{}</span>',
            "light" if self.ends_on else "secondary",
            self.pretty_status,
        )

    def create_single_invoice(self, *, period_starts_on, period_ends_on):
        project = None
        if self.create_project:
            project = Project.objects.create(
                customer=self.customer,
                contact=self.contact,
                title=self.title,
                description=self.description,
                owned_by=self.owned_by,
                type=Project.MAINTENANCE,
                # The next period gets its own project
                logging_until=period_ends_on,
            )

        # Not in the frozen period, invoices couldn't be sent anymore
        invoiced_on = max(
            period_starts_on, FreezeDate.objects.up_to() + dt.timedelta(days=1)
        )

        return Invoice.objects.create(
            customer=self.customer,
            contact=self.contact,
            project=project,
            recurring_invoice=self,
            invoiced_on=invoiced_on,
            due_on=invoiced_on + dt.timedelta(days=15),
            title=self.title,
            description=self.description,
            service_period_from=period_starts_on,
            service_period_until=period_ends_on,
            owned_by=self.owned_by,
            # Invoices which are sent by email stay in preparation until the
            # mail has been sent, see create_invoices()
            status=Invoice.SENT
            if self.new_invoices == self.MARK_AS_SENT
            else Invoice.IN_PREPARATION,
            type=Invoice.DOWN_PAYMENT if self.create_project else Invoice.FIXED,
            postal_address=self.postal_address,
            subtotal=self.subtotal,
            discount=self.discount,
            liable_to_vat=self.liable_to_vat,
            # The rate of the service period, not of the invoice date; the
            # higher one if the rate changes in between (specs/mixed-vat.md)
            tax_rate=max(
                default_tax_rate(period_starts_on), default_tax_rate(period_ends_on)
            ),
            third_party_costs=self.third_party_costs,
        )

    def pending_periods(self, *, until=None, count=None):
        """The periods ``(starts_on, ends_on)`` whose invoices are due to be
        created now; in advance, those starting ``until`` a date or the next
        ``count`` ones"""
        periods = []
        # The periods start on the days recurring from ``starts_on``;
        # recurring from ``next_period_starts_on`` would move them to the
        # 1st after a shorter month (January 31st, March 1st, April 1st)
        days = recurring(self.starts_on, self.periodicity)
        this_period = max(filter(None, (self.next_period_starts_on, self.starts_on)))
        next_period = next(days)
        while next_period <= this_period:
            next_period = next(days)
        if until is None:
            until = dt.date.max if count else in_days(-self.create_invoice_on_day)
        generate_until = min(filter(None, (until, self.ends_on)))
        while this_period <= generate_until and len(periods) != count:
            periods.append((this_period, next_period - dt.timedelta(days=1)))
            this_period, next_period = next_period, next(days)
        return periods

    def create_invoices(self, *, until=None):
        """Creates the invoices of the pending periods (in advance: of those
        starting ``until`` a date), one period at a time:
        each period's invoice and the advanced ``next_period_starts_on`` are
        saved together while the recurring invoice is locked, so concurrent
        runs (the button clicked twice, the button and the fairy task) don't
        create a period twice, and a failure midway doesn't create the periods
        done again. Invoices are mailed after their period has been saved
        (committed outside a transaction); if the mail fails, the invoice
        stays in preparation (``invoice.sending`` says why). Exceptions carry
        the invoices created before them (``exc.invoices``)."""
        invoices = []
        try:
            while invoice := self._create_next_invoice(until=until):
                invoices.append(invoice)
        except Exception as exc:
            exc.invoices = invoices
            raise
        return invoices

    def _create_next_invoice(self, *, until):
        """The invoice of the next pending period, ``None`` if there's none"""
        from workbench.invoices.sending import send_automatically

        with transaction.atomic():
            locked = RecurringInvoice.objects.select_for_update().get(pk=self.pk)
            self.next_period_starts_on = locked.next_period_starts_on
            if not (periods := locked.pending_periods(until=until)):
                return None
            starts_on, ends_on = periods[0]
            invoice = locked.create_single_invoice(
                period_starts_on=starts_on, period_ends_on=ends_on
            )
            locked.next_period_starts_on = ends_on + dt.timedelta(days=1)
            locked.save(update_fields=["next_period_starts_on"])
        self.next_period_starts_on = locked.next_period_starts_on
        if locked.new_invoices == locked.SEND:
            send_automatically(invoice, locked)
        return invoice


class ProjectedInvoice(models.Model):
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="projected_invoices",
        verbose_name=_("project"),
    )
    invoiced_on = models.DateField(_("invoiced on"))
    gross_margin = MoneyField(
        _("gross margin"),
        help_text=_("Invoice total excl. tax minus third party costs incl. tax."),
    )
    description = models.CharField(_("description"), max_length=200, blank=True)

    class Meta:
        ordering = ["invoiced_on"]
        verbose_name = _("projected gross margin")
        verbose_name_plural = _("projected gross margin")

    def __str__(self):
        return f"{local_date_format(self.invoiced_on)}: {currency(self.gross_margin)}"
