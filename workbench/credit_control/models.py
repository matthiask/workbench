from django.contrib import messages
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from workbench.credit_control import parsers
from workbench.invoices.models import Invoice
from workbench.tools.formats import currency, local_date_format
from workbench.tools.models import Model, MoneyField, SearchQuerySet
from workbench.tools.urls import model_urls


# @model_urls
class Ledger(Model):
    PARSER_CHOICES = [
        ("zkb-csv", _("ZKB CSV")),
        # No parser anymore (last used in 2022), its ledger keeps its entries
        ("postfinance-csv", _("PostFinance CSV")),
    ]
    #: Parsers of account statements, ledgers without one can't upload
    PARSERS = {"zkb-csv": parsers.parse_zkb_csv}

    name = models.CharField(_("name"), max_length=100)
    parser = models.CharField(_("parser"), max_length=20, choices=PARSER_CHOICES)
    is_active = models.BooleanField(_("is active"), default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _("ledger")
        verbose_name_plural = _("ledgers")

    def __str__(self):
        return self.name

    @property
    def parse_fn(self):
        return self.PARSERS[self.parser]


class CreditEntryQuerySet(SearchQuerySet):
    def pending(self):
        return self.filter(Q(invoice__isnull=True) & Q(notes=""))

    def processed(self):
        return self.filter(~Q(invoice__isnull=True) | ~Q(notes=""))


@model_urls
class CreditEntry(Model):
    ledger = models.ForeignKey(
        Ledger,
        on_delete=models.PROTECT,
        related_name="transactions",
        verbose_name=_("ledger"),
    )
    reference_number = models.CharField(
        _("reference number"), max_length=40, unique=True
    )
    value_date = models.DateField(_("value date"))
    total = MoneyField(_("total"))
    payment_notice = models.CharField(_("payment notice"), max_length=1000, blank=True)

    invoice = models.OneToOneField(
        Invoice,
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("invoice"),
    )
    notes = models.TextField(_("notes"), blank=True)
    _fts = models.TextField(editable=False, blank=True)

    objects = CreditEntryQuerySet.as_manager()

    class Meta:
        ordering = ["-value_date", "-pk"]
        verbose_name = _("credit entry")
        verbose_name_plural = _("credit entries")

    def __str__(self):
        return self.reference_number

    @classmethod
    def allow_delete(cls, instance, request):
        # Deleting is for mistakes (entries created by hand, statements
        # uploaded to the wrong ledger); assigned entries are unassigned
        # first, which warns that the invoice stays paid
        if instance.invoice_id or instance.notes:
            messages.error(
                request,
                _(
                    "Only pending credit entries can be deleted. Remove the"
                    " invoice and the notes first; payments which aren't for"
                    " an invoice get a note instead."
                ),
            )
            return False
        return super().allow_delete(instance, request)

    def mark_invoice_as_paid(self):
        """Marks the invoice as paid on the value date and adds the details
        of the payment to its payment notice, they are useful later; also
        when it has been marked as paid by hand"""
        invoice = self.invoice
        if not invoice:
            return
        details = "\n".join(
            filter(
                None,
                [
                    (
                        # Like the backfill in invoices/0034
                        f"{local_date_format(self.value_date)}, {self.ledger.name},"
                        f" {currency(self.total)}: {self.payment_notice}"
                    ),
                    self.notes,
                ],
            )
        )
        invoice.status = invoice.PAID
        invoice.closed_on = self.value_date
        # Assigned again (e.g. after unassigning it), the details are there
        if details not in invoice.payment_notice:
            invoice.payment_notice = "\n\n".join(
                filter(None, [invoice.payment_notice, details])
            )
        invoice.save()

    def fts_text(self):
        # Without the invoice's owner: people may be anonymized later
        invoice = f"{self.invoice.code} {self.invoice.title}" if self.invoice else ""
        return f"{invoice} {self.total}"

    def save(self, *args, **kwargs):
        self._fts = self.fts_text()
        super().save(*args, **kwargs)

    save.alters_data = True
