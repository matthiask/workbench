import datetime as dt

from django.contrib import messages
from django.db import models
from django.db.models import Sum
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.expenses.rates import exchange_rates
from workbench.logbook.models import LoggedCost
from workbench.tools.formats import Z2, currency, local_date_format
from workbench.tools.models import Model, MoneyField
from workbench.tools.urls import model_urls


@model_urls
class ExpenseReport(Model):
    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.PROTECT, verbose_name=_("created by")
    )
    closed_on = models.DateField(_("closed on"), blank=True, null=True)
    owned_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="expensereports",
        verbose_name=_("contact person"),
    )
    total = MoneyField(
        _("total"),
        default=Z2,
        blank=True,
        null=True,
        help_text=_("Total incl. tax for third-party services."),
    )

    class Meta:
        ordering = ("-created_at",)
        verbose_name = _("expense report")
        verbose_name_plural = _("expense reports")

    def __str__(self):
        return f"{self.owned_by.get_full_name()}, {local_date_format(timezone.localdate(self.created_at))}, {currency(self.total)}"

    def save(self, *args, **kwargs):
        if self.pk:
            self.total = self.expenses.aggregate(t=Sum("third_party_costs"))["t"] or Z2
        super().save(*args, **kwargs)

    save.alters_data = True

    def delete(self, *args, **kwargs):
        self.expenses.update(expense_report=None)
        super().delete(*args, **kwargs)

    delete.alters_data = True

    @classmethod
    def owners(cls):
        """Possible owners of new expense reports: active users and people
        who left with expenses which haven't been reported yet"""
        return User.objects.filter(
            models.Q(is_active=True)
            | models.Q(
                loggedcosts__are_expenses=True,
                loggedcosts__expense_report__isnull=True,
            )
        ).distinct()

    @classmethod
    def allow_create(cls, request):
        # Bookkeeping also creates expense reports for others
        expenses = LoggedCost.objects.filter(
            are_expenses=True, expense_report__isnull=True
        )
        if not request.user.features[FEATURES.BOOKKEEPING]:
            expenses = expenses.filter(rendered_by=request.user)
        if expenses.exists():
            return True
        messages.error(request, _("Could not find any expenses to reimburse."))
        return False

    @classmethod
    def _allow_change(cls, instance, request):
        if (
            instance.owned_by == request.user
            or request.user.features[FEATURES.BOOKKEEPING]
        ):
            return True
        messages.error(
            request,
            _("Only its owner and bookkeeping may change this expense report."),
        )
        return False

    @classmethod
    def allow_update(cls, instance, request):
        if not cls._allow_change(instance, request):
            return False
        if instance.closed_on:
            messages.error(request, _("Cannot update a closed expense report."))
        return not instance.closed_on

    @classmethod
    def allow_delete(cls, instance, request):
        if not cls._allow_change(instance, request):
            return False
        if instance.closed_on:
            messages.error(request, _("Cannot delete a closed expense report."))
        return not instance.closed_on

    @property
    def pretty_status(self):
        return (
            (_("closed on %s") % local_date_format(self.closed_on))
            if self.closed_on
            else _("In preparation")
        )

    @property
    def status_badge(self):
        return format_html(
            '<span class="badge text-bg-{}">{}</span>',
            "light" if self.closed_on else "info",
            self.pretty_status,
        )


class ExchangeRatesQuerySet(models.QuerySet):
    def for_day(self, day):
        try:
            return self.get(day=day)
        except self.model.DoesNotExist:
            rates = exchange_rates(day)
            # Not stored, else the day would stay without rates
            if not rates.get("rates"):
                raise ValueError(f"No exchange rates for {day}") from None
            instance, _created = self.update_or_create(
                day=day, defaults={"rates": rates}
            )
            return instance

    def newest(self):
        try:
            return self.latest()
        except self.model.DoesNotExist:
            return self.for_day(dt.date.today())


class ExchangeRates(models.Model):
    day = models.DateField(_("day"), unique=True)
    rates = models.JSONField()

    objects = ExchangeRatesQuerySet.as_manager()

    class Meta:
        get_latest_by = "day"
        ordering = ["-day"]
        verbose_name = _("exchange rate")
        verbose_name_plural = _("exchange rates")

    def __str__(self):
        return str(self.day)
