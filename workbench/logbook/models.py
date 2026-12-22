import datetime as dt
from decimal import Decimal

from django.contrib import messages
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.projects.models import Service
from workbench.tools.formats import (
    currency,
    hours,
    hours_and_minutes,
    local_date_format,
)
from workbench.tools.modals import is_modal
from workbench.tools.models import HoursField, Model, MoneyField, SearchQuerySet
from workbench.tools.urls import model_urls
from workbench.tools.validation import logbook_lock, monday, raise_if_errors


def breaks_lock():
    """Breaks are logged, changed and deleted in the current and the previous
    week, also across the year end (which only locks hours)"""
    return monday() - dt.timedelta(days=7)


# The hours logged work is valued and invoiced with, the time spent itself is
# always ``hours``
HOURS_FOR_INVOICING = Coalesce("hours_for_invoicing", "hours")


@model_urls
class LoggedHours(Model):
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="loggedhours",
        verbose_name=_("service"),
    )
    created_at = models.DateTimeField(
        _("created at"), default=timezone.now, db_index=True
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        verbose_name=_("created by"),
        related_name="loggedhours_set",
    )
    rendered_on = models.DateField(
        _("rendered on"), default=dt.date.today, db_index=True
    )
    rendered_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="loggedhours",
        verbose_name=_("rendered by"),
    )
    hours = HoursField(_("hours"), validators=[MinValueValidator(Decimal("0.1"))])
    hours_for_invoicing = HoursField(_("hours for invoicing"), blank=True, null=True)
    description = models.TextField(_("description"))

    invoice_service = models.ForeignKey(
        "invoices.Service",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("invoice service"),
    )
    archived_at = models.DateTimeField(_("archived at"), blank=True, null=True)

    class Meta:
        indexes = [
            models.Index(F("rendered_on").desc(), name="logbook_hours_rendered_on"),
            # The latest logged hours per project (closing old projects)
            models.Index(
                fields=["service", "rendered_on"], name="logbook_hours_service_on"
            ),
        ]
        ordering = ("-rendered_on", "-created_at")
        verbose_name = _("logged hours")
        verbose_name_plural = _("logged hours")

    def __str__(self):
        return f"{self.service.title}: {self.description}"

    @classmethod
    def allow_delete(cls, instance, request):
        if instance.invoice_service_id or instance.archived_at:
            messages.error(request, _("Cannot delete archived logged hours."))
            return False
        if instance.service.project.is_logbook_locked:
            messages.error(request, _("This project has been closed too long ago."))
            return False
        # Like changing them: The hours of people with LATE_LOGGING may be
        # corrected late
        if (
            instance.rendered_on < logbook_lock()
            and not instance.rendered_by.features[FEATURES.LATE_LOGGING]
        ):
            messages.error(request, _("Cannot delete logged hours from past weeks."))
            return False
        return super().allow_delete(instance, request)

    @classmethod
    def get_redirect_url(cls, instance, request):
        if not is_modal(request):
            return cls.urls["list"] + "?project={}".format(
                instance.service.project_id if instance else ""
            )
        return None

    def pretty(self):
        return f"{local_date_format(self.rendered_on)} {self.rendered_by.get_short_name()} {hours(self.hours)}: {self}"


class LoggedCostQuerySet(SearchQuerySet):
    def expenses(self, *, user):
        return self.filter(are_expenses=True, rendered_by=user)


@model_urls
class LoggedCost(Model):
    service = models.ForeignKey(
        Service,
        on_delete=models.PROTECT,
        related_name="loggedcosts",
        verbose_name=_("service"),
    )

    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.PROTECT, verbose_name=_("created by")
    )
    rendered_on = models.DateField(
        _("rendered on"), default=dt.date.today, db_index=True
    )
    rendered_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="loggedcosts",
        verbose_name=_("rendered by"),
    )
    cost = MoneyField(_("cost"))
    third_party_costs = MoneyField(
        _("third party costs"),
        blank=True,
        null=True,
        help_text=_("Total incl. tax for third-party services."),
    )
    description = models.TextField(_("description"))

    invoice_service = models.ForeignKey(
        "invoices.Service",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("invoice service"),
    )
    archived_at = models.DateTimeField(_("archived at"), blank=True, null=True)

    are_expenses = models.BooleanField(_("paid from my own pocket"), default=False)
    expense_report = models.ForeignKey(
        "expenses.ExpenseReport",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("expense report"),
        related_name="expenses",
    )

    expense_currency = models.CharField(
        _("original currency"), max_length=3, blank=True
    )
    expense_cost = MoneyField(_("original cost"), blank=True, null=True)

    objects = LoggedCostQuerySet.as_manager()

    class Meta:
        indexes = [
            models.Index(F("rendered_on").desc(), name="logbook_cost_rendered_on")
        ]
        ordering = ("-rendered_on", "-created_at")
        verbose_name = _("logged cost")
        verbose_name_plural = _("logged costs")

    def __str__(self):
        return self.description

    @classmethod
    def allow_delete(cls, instance, request):
        if instance.invoice_service_id or instance.archived_at:
            messages.error(request, _("Cannot delete archived logged cost entries."))
            return False
        if instance.service.project.is_logbook_locked:
            messages.error(request, _("This project has been closed too long ago."))
            return False
        if instance.expense_report:
            messages.error(
                request,
                _("Expenses are part of an expense report, cannot delete entry."),
            )
            return False
        return super().allow_delete(instance, request)

    @classmethod
    def get_redirect_url(cls, instance, request):
        if not is_modal(request):
            return cls.urls["list"] + "?project={}".format(
                instance.service.project_id if instance else ""
            )
        return None

    def clean_fields(self, exclude):
        super().clean_fields(exclude)
        errors = {}
        expense = (self.expense_currency != "", self.expense_cost is not None)  # noqa: PLC1901
        if any(expense) and not all(expense):
            if self.expense_currency == "":  # noqa: PLC1901
                errors["expense_currency"] = _("Either fill in all fields or none.")
            if self.expense_cost is None:
                errors["expense_cost"] = _("Either fill in all fields or none.")
        raise_if_errors(errors, exclude)

    def pretty(self):
        return f"{local_date_format(self.rendered_on)} {self.rendered_by.get_short_name()} {currency(self.cost)}: {self.service}: {self.description}"


@model_urls
class Break(Model):
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, verbose_name=_("user"), related_name="breaks"
    )
    starts_at = models.DateTimeField(_("starts at"))
    ends_at = models.DateTimeField(_("ends at"))

    description = models.TextField(_("description"), blank=True)

    class Meta:
        ordering = ["-starts_at"]
        verbose_name = _("break")
        verbose_name_plural = _("breaks")

    def __str__(self):
        parts = [
            hours_and_minutes(self.timedelta.total_seconds()),
            self.description,
        ]
        return " ".join(filter(None, parts))

    @property
    def day(self):
        return timezone.localtime(self.starts_at).date()

    @property
    def timedelta(self):
        # Aware datetimes of the same zone subtract on the wall clock,
        # which is off by an hour across the switch to or from summer time
        return self.ends_at.astimezone(dt.UTC) - self.starts_at.astimezone(dt.UTC)

    def clean_fields(self, exclude=None):
        super().clean_fields(exclude=exclude)
        errors = {}
        if self.starts_at and self.ends_at:
            # Local days, values loaded from the database are in UTC
            if (
                timezone.localtime(self.starts_at).date()
                != timezone.localtime(self.ends_at).date()
            ):
                errors["ends_at"] = _("Breaks must start and end on the same day.")

            if self.starts_at >= self.ends_at:
                errors["ends_at"] = _("Breaks should end later than they begin.")

        raise_if_errors(errors, exclude)

    @classmethod
    def allow_update(cls, instance, request):
        if instance.user == request.user:
            return True
        messages.error(request, _("Cannot modify breaks of other users."))
        return False

    @classmethod
    def allow_delete(cls, instance, request):
        if not cls.allow_update(instance, request):
            return False
        # The same lock as for logging and changing them (BreakForm.clean())
        day = timezone.localtime(instance.starts_at).date()
        if day < breaks_lock():
            messages.error(request, _("Cannot delete old breaks."))
            return False
        return True
