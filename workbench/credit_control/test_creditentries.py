import datetime as dt
import importlib
import io
import os
import zipfile
from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.db import connection
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.credit_control.models import CreditEntry
from workbench.credit_control.parsers import parse_zkb_csv
from workbench.invoices.models import Invoice
from workbench.reporting.models import FreezeDate
from workbench.tools.formats import local_date_format
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import check_code, messages
from workbench.tools.validation import in_days


class CreditEntriesTest(TestCase):
    @override_settings(
        FEATURES={FEATURES.BOOKKEEPING: F.ALWAYS, FEATURES.CONTROLLING: F.ALWAYS}
    )
    def test_export_debtors_payment_of_invoice_in_preparation(self):
        """A payment of an invoice which went back into preparation (not
        frozen yet) is listed, the invoice has no PDF without its date"""
        from workbench.invoices.test_invoices import invoice_to_dict

        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            liable_to_vat=False,
            status=Invoice.PAID,
            invoiced_on=in_days(-20),
            due_on=in_days(10),
            closed_on=in_days(-1),
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        factories.CreditEntryFactory.create(
            total=100, invoice=invoice, value_date=in_days(-1)
        )
        self.client.force_login(invoice.owned_by)
        response = self.client.post(
            invoice.urls["update"],
            invoice_to_dict(
                invoice,
                status=Invoice.IN_PREPARATION,
                invoiced_on="",
                due_on="",
                closed_on="",
                **{
                    WarningsForm.ignore_warnings_id: (
                        "maybe-unintentional-invoice-change status-unexpected"
                        " status-change-but-already-closed has-payment"
                    )
                },
            ),
        )
        self.assertRedirects(response, invoice.urls["detail"])
        invoice.refresh_from_db()
        self.assertIsNone(invoice.invoiced_on)

        response = self.client.post("/credit-control/export-debtors/", {"year": 0})
        self.assertContains(response, "greater than or equal to 1900")

        response = self.client.post(
            "/credit-control/export-debtors/", {"year": in_days(-1).year}
        )
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            pdfs = [name for name in zf.namelist() if name.endswith(".pdf")]
        self.assertEqual(pdfs, [])

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.ALWAYS})
    def test_assign_payment_again(self):
        """Assigning a payment again to the invoice it was assigned to
        doesn't repeat its details in the payment notice"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            liable_to_vat=False,
            status=Invoice.SENT,
            invoiced_on=in_days(-10),
            due_on=in_days(20),
        )
        entry = factories.CreditEntryFactory.create(total=100)
        self.client.force_login(factories.UserFactory.create())
        data = {
            "ledger": entry.ledger_id,
            "reference_number": entry.reference_number,
            "value_date": entry.value_date,
            "total": entry.total,
            "payment_notice": entry.payment_notice,
            "invoice": invoice.pk,
            "notes": "",
        }
        self.client.post(entry.urls["update"], data)
        self.client.post(
            entry.urls["update"],
            data
            | {"invoice": "", WarningsForm.ignore_warnings_id: "invoice-stays-paid"},
        )
        self.client.post(entry.urls["update"], data)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.PAID)
        self.assertEqual(invoice.payment_notice.count(entry.payment_notice), 1)

    def test_export_debtors_archive_not_after_today(self):
        """Archiving freezes exported periods, not the future"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/credit-control/export-debtors/",
            {"year": in_days(1).year, "archive": in_days(1).isoformat()},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "can&#x27;t be after today")
        self.assertFalse(FreezeDate.objects.exists())

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.ALWAYS})
    def test_export_debtors(self):
        """The export has the PDFs and a list of the year's invoices except
        those in preparation; archiving archives invoices up to the date and
        freezes"""
        common = {"subtotal": 100, "liable_to_vat": False}
        sent = factories.InvoiceFactory.create(
            **common,
            status=Invoice.SENT,
            invoiced_on=dt.date(2025, 3, 10),
            due_on=dt.date(2025, 4, 10),
        )
        paid = factories.InvoiceFactory.create(
            **common,
            status=Invoice.PAID,
            invoiced_on=dt.date(2025, 11, 10),
            due_on=dt.date(2025, 12, 10),
            closed_on=dt.date(2025, 12, 1),
        )
        factories.CreditEntryFactory.create(total=100, invoice=paid)
        later = factories.InvoiceFactory.create(
            **common,
            status=Invoice.SENT,
            invoiced_on=dt.date(2026, 1, 10),
            due_on=dt.date(2026, 2, 10),
        )
        in_preparation = factories.InvoiceFactory.create(
            **common, invoiced_on=dt.date(2025, 6, 10)
        )
        self.client.force_login(factories.UserFactory.create())

        response = self.client.post(
            "/credit-control/export-debtors/",
            {"year": 2025, "archive": "2025-12-31"},
        )
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
            pdfs = sorted(name for name in zf.namelist() if name.endswith(".pdf"))
        self.assertEqual(pdfs, [f"2025.03/{sent.code}.pdf", f"2025.11/{paid.code}.pdf"])

        archived = Invoice.objects.filter(archived_at__isnull=False)
        self.assertEqual(set(archived), {sent, paid})
        self.assertEqual(FreezeDate.objects.up_to(), dt.date(2025, 12, 31))
        for invoice in [later, in_preparation]:
            invoice.refresh_from_db()
            self.assertIsNone(invoice.archived_at)

    def test_search_without_people(self):
        """Payments aren't found by the initials of their invoice's owner,
        they would stay when the owner is anonymized"""
        invoice = factories.InvoiceFactory.create(
            title="Website - relaunch",
            owned_by=factories.UserFactory.create(_short_name="hmu"),
        )
        payment = factories.CreditEntryFactory.create(invoice=invoice, total=200)
        self.assertEqual(CreditEntry.objects.search("hmu").count(), 0)
        self.assertEqual(CreditEntry.objects.search("relaunch").count(), 1)
        self.assertEqual(CreditEntry.objects.search(invoice.code).count(), 1)

        # The migration does the same for existing payments
        text = payment._fts
        self.assertEqual(text, f"{invoice.code} Website - relaunch 200")
        CreditEntry.objects.update(_fts=f"{invoice} 200")
        migration = importlib.import_module(
            "workbench.credit_control.migrations.0010_search_without_people"
        )
        with connection.cursor() as cursor:
            cursor.execute(migration.SQL)
        payment.refresh_from_db()
        self.assertEqual(payment._fts, text)

    def test_payments_not_after_today(self):
        """Payments dated after today don't mark invoices as paid, the
        invoice would stay open until then"""
        invoice = factories.InvoiceFactory.create(
            subtotal=10,
            liable_to_vat=False,
            status=Invoice.SENT,
            invoiced_on=in_days(-40),
            due_on=in_days(-20),
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/credit-control/create/",
            {
                "ledger": factories.LedgerFactory.create().pk,
                "reference_number": "unique",
                "value_date": in_days(20).isoformat(),
                "total": "10.00",
                "payment_notice": "nothing",
                "invoice": invoice.pk,
            },
        )
        self.assertContains(response, "Payments can&#x27;t be dated after today.")

        entry = factories.CreditEntryFactory.create(total=10, value_date=in_days(20))
        response = self.client.post(
            "/credit-control/assign/", {f"entry_{entry.pk}_invoice": invoice.pk}
        )
        self.assertContains(response, "Payments can&#x27;t be dated after today.")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)

    def test_assignment(self):
        """Batch assignment of credit entries to invoices"""
        for i in range(10):
            invoice = factories.InvoiceFactory.create(
                subtotal=10 + i,
                liable_to_vat=False,
                archived_at=timezone.now(),
                status=Invoice.SENT,
                due_on=in_days(30),
            )

        entry_0 = factories.CreditEntryFactory.create(total=12)
        entry_1 = factories.CreditEntryFactory.create(total=14)
        entry_2 = factories.CreditEntryFactory.create(total=19)

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/credit-control/assign/")
        # print(response, response.content.decode("utf-8"))

        self.assertContains(response, "widget--radioselect", 3)
        response = self.client.post(
            "/credit-control/assign/",
            {
                f"entry_{entry_2.pk}_invoice": invoice.pk,
                f"entry_{entry_1.pk}_notes": "Stuff",
            },
        )
        self.assertRedirects(response, "/credit-control/assign/")

        response = self.client.get("/credit-control/assign/")
        self.assertContains(response, "widget--radioselect", 1)

        response = self.client.post(
            "/credit-control/assign/",
            {f"entry_{entry_0.pk}_notes": "Stuff"},
            follow=True,
        )
        self.assertRedirects(response, "/credit-control/")
        self.assertEqual(
            messages(response),
            [
                "credit entries have been updated successfully.",
                "All credit entries have already been assigned.",
            ],
        )

    def test_account_statement_upload(self):
        """Uploading account statements with and without duplicates"""
        self.client.force_login(factories.UserFactory.create())
        ledger = factories.LedgerFactory.create()

        def send(data=None):
            with open(
                os.path.join(
                    settings.BASE_DIR, "workbench", "test", "account-statement.csv"
                ),
                encoding="utf-8",
            ) as f:
                return self.client.post(
                    "/credit-control/upload/",
                    {"statement": f, "ledger": ledger.pk, **(data or {})},
                )

        response = send({"ledger": -1})
        self.assertContains(response, "Select a valid choice.")

        response = send()
        self.assertContains(response, "no-known-payments")

        response = send({WarningsForm.ignore_warnings_id: "no-known-payments"})

        # print(response, response.content.decode("utf-8"))
        self.assertRedirects(response, "/credit-control/")
        self.assertEqual(
            messages(response), ["Found 2 credit entries.", "Created 2 credit entries."]
        )

        response = send()

        self.assertRedirects(response, "/credit-control/")
        self.assertEqual(
            messages(response), ["Found 2 credit entries.", "Created 0 credit entries."]
        )

        # Deleted entries come back with the next upload containing them
        CreditEntry.objects.get(reference_number="BA22061438393").delete()
        response = send()
        self.assertEqual(
            messages(response), ["Found 2 credit entries.", "Created 1 credit entry."]
        )

        invoice = factories.InvoiceFactory.create(
            subtotal=Decimal(4000),
            _code="00001",
            status=Invoice.SENT,
            due_on=in_days(30),
        )
        self.assertAlmostEqual(invoice.total, Decimal("4308.00"))
        response = self.client.get("/credit-control/assign/")
        self.assertContains(response, "<strong><small>00001</small>")

        entry = CreditEntry.objects.get(reference_number="BA22061438393")
        response = self.client.post(
            entry.urls["update"],
            {
                "ledger": entry.ledger_id,
                "reference_number": entry.reference_number,
                "value_date": entry.value_date,
                "total": entry.total,
                "payment_notice": entry.payment_notice,
                "invoice": invoice.id,
                "notes": "",
            },
        )
        self.assertRedirects(response, entry.urls["detail"])

        invoice.refresh_from_db()
        self.assertEqual(invoice.status, invoice.PAID)
        self.assertEqual(invoice.closed_on, entry.value_date)

    def test_upload_without_parser(self):
        """Ledgers whose parser was removed (PostFinance) keep their entries
        but aren't offered for uploads anymore"""
        self.client.force_login(factories.UserFactory.create())
        ledger = factories.LedgerFactory.create(parser="postfinance-csv")
        response = self.client.get("/credit-control/upload/")
        self.assertNotContains(response, ledger.name)

        response = self.client.post(
            "/credit-control/upload/",
            {"statement": io.BytesIO(b"a;b\n"), "ledger": ledger.pk},
        )
        self.assertContains(response, "Select a valid choice.")

    def test_upload_to_another_ledger(self):
        """Statements whose entries exist in another ledger are rejected
        instead of crashing (reference numbers are unique across ledgers)"""
        self.client.force_login(factories.UserFactory.create())
        first = factories.LedgerFactory.create()
        second = factories.LedgerFactory.create()

        def send(ledger):
            with open(
                os.path.join(
                    settings.BASE_DIR, "workbench", "test", "account-statement.csv"
                ),
                encoding="utf-8",
            ) as f:
                return self.client.post(
                    "/credit-control/upload/",
                    {
                        "statement": f,
                        "ledger": ledger.pk,
                        WarningsForm.ignore_warnings_id: "no-known-payments",
                    },
                )

        send(first)
        response = send(second)
        self.assertContains(
            response,
            f"2 credit entries of this statement already exist in {first}."
            " Delete them there first if they were uploaded to the wrong ledger.",
        )
        self.assertFalse(second.transactions.exists())

    def test_list(self):
        """Filter form validation"""
        self.client.force_login(factories.UserFactory.create())
        ledger = factories.LedgerFactory.create()

        code = check_code(self, "/credit-control/")
        code("")
        code("q=test")
        code("s=pending")
        code("s=processed")
        code(f"ledger={ledger.pk}")

    def test_create_entry(self):
        """Creating credit entries "by hand" works"""
        self.client.force_login(factories.UserFactory.create())

        response = self.client.post(
            "/credit-control/create/",
            {
                "ledger": factories.LedgerFactory.create().pk,
                "reference_number": "unique",
                "value_date": dt.date.today().isoformat(),
                "total": "20.55",
                "payment_notice": "nothing",
                "notes": "bla",
            },
        )
        self.assertEqual(response.status_code, 302)
        entry = CreditEntry.objects.get()
        self.assertRedirects(response, entry.urls["list"])

    def test_assignment_of_invoice_with_credit_entry(self):
        """Invoices which have a credit entry already aren't offered again,
        e.g. after setting a paid invoice back to sent"""
        invoice = factories.InvoiceFactory.create(
            subtotal=10,
            liable_to_vat=False,
            status=Invoice.SENT,
            due_on=in_days(30),
        )
        factories.CreditEntryFactory.create(total=10, invoice=invoice)
        entry = factories.CreditEntryFactory.create(total=10)

        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/credit-control/assign/", {f"entry_{entry.pk}_invoice": invoice.pk}
        )
        self.assertEqual(response.status_code, 200)
        entry.refresh_from_db()
        self.assertIsNone(entry.invoice)

    def test_payment_notice(self):
        """Assigning a credit entry adds its date, ledger, amount, payment
        notice and notes to the invoice's payment notice"""
        invoice = factories.InvoiceFactory.create(
            subtotal=10,
            liable_to_vat=False,
            status=Invoice.SENT,
            due_on=in_days(30),
            payment_notice="Paid in two parts",
        )
        entry = factories.CreditEntryFactory.create(
            total=10,
            value_date=dt.date(2026, 11, 3),
            payment_notice="ACME AG 2026-0001",
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/credit-control/assign/",
            {
                f"entry_{entry.pk}_invoice": invoice.pk,
                f"entry_{entry.pk}_notes": "Second part",
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.PAID)
        self.assertEqual(
            invoice.payment_notice,
            "Paid in two parts\n\n"
            "03.11.2026, bank account, 10.00: ACME AG 2026-0001\nSecond part",
        )

    def test_payment_of_invoice_paid_by_hand(self):
        """Payments assigned to invoices marked as paid by hand add their
        details and set the payment date to their value date"""
        invoice = factories.InvoiceFactory.create(
            subtotal=10,
            liable_to_vat=False,
            status=Invoice.PAID,
            due_on=in_days(30),
            closed_on=dt.date(2026, 11, 5),
            payment_notice="Paid by hand",
        )
        entry = factories.CreditEntryFactory.create(
            total=10,
            value_date=dt.date(2026, 11, 3),
            payment_notice="ACME AG 2026-0001",
        )
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            entry.urls["update"],
            {
                "ledger": entry.ledger_id,
                "reference_number": entry.reference_number,
                "value_date": entry.value_date,
                "total": entry.total,
                "payment_notice": entry.payment_notice,
                "invoice": invoice.pk,
                "notes": "",
            },
        )
        self.assertRedirects(response, entry.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.PAID)
        self.assertEqual(invoice.closed_on, dt.date(2026, 11, 3))
        self.assertEqual(
            invoice.payment_notice,
            "Paid by hand\n\n03.11.2026, bank account, 10.00: ACME AG 2026-0001",
        )

    def test_backfill_payment_notice(self):
        """Paid invoices without a payment notice get the details of their
        credit entry or the date of the payment"""
        backfill = importlib.import_module(
            "workbench.invoices.migrations.0034_backfill_payment_notice"
        ).backfill
        with_entry, without_entry = factories.InvoiceFactory.create_batch(
            2,
            subtotal=10,
            liable_to_vat=False,
            status=Invoice.PAID,
            closed_on=dt.date(2026, 11, 3),
        )
        factories.CreditEntryFactory.create(
            invoice=with_entry,
            total=10,
            value_date=dt.date(2026, 11, 2),
            payment_notice="ACME AG",
        )
        backfill(apps, None)
        with_entry.refresh_from_db()
        without_entry.refresh_from_db()
        self.assertEqual(
            with_entry.payment_notice, "02.11.2026, bank account, 10.00: ACME AG"
        )
        self.assertEqual(without_entry.payment_notice, "Bezahlt 03.11.2026")

    def test_payable_invoices(self):
        """Payments are only assigned to sent invoices, not to cancelled ones,
        to invoices in preparation (recurring invoices may create sent
        invoices directly) or to credits"""
        FreezeDate.objects.create(up_to=in_days(-30))
        canceled = factories.InvoiceFactory.create(
            subtotal=100, liable_to_vat=False, status=Invoice.CANCELED
        )
        without_date = factories.InvoiceFactory.create(
            subtotal=100, liable_to_vat=False, invoiced_on=None
        )
        frozen = factories.InvoiceFactory.create(
            subtotal=100, liable_to_vat=False, invoiced_on=in_days(-40)
        )
        in_preparation = factories.InvoiceFactory.create(
            subtotal=100, liable_to_vat=False
        )
        # We pay credits, they aren't paid to us
        credit = factories.InvoiceFactory.create(
            subtotal=-100,
            liable_to_vat=False,
            type=Invoice.CREDIT,
            status=Invoice.SENT,
            invoiced_on=in_days(0),
            due_on=in_days(15),
        )
        # Also when marked as paid
        paid_credit = factories.InvoiceFactory.create(
            subtotal=-100,
            liable_to_vat=False,
            type=Invoice.CREDIT,
            status=Invoice.PAID,
            invoiced_on=in_days(0),
            due_on=in_days(15),
            closed_on=in_days(0),
        )
        entry = factories.CreditEntryFactory.create(total=100)
        self.client.force_login(factories.UserFactory.create())

        for invoice in [
            canceled,
            without_date,
            frozen,
            in_preparation,
            credit,
            paid_credit,
        ]:
            response = self.client.post(
                "/credit-control/assign/",
                {f"entry_{entry.pk}_invoice": invoice.pk},
            )
            self.assertContains(response, "Select a valid choice.")

            response = self.client.post(
                "/credit-control/create/",
                {
                    "ledger": entry.ledger_id,
                    "reference_number": f"unique-{invoice.pk}",
                    "value_date": dt.date.today().isoformat(),
                    "total": "100.00",
                    "payment_notice": "paid",
                    "invoice": invoice.pk,
                },
            )
            self.assertContains(
                response, "Payments can only be assigned to sent invoices"
            )
            status = invoice.status
            invoice.refresh_from_db()
            self.assertEqual(invoice.status, status)

    def test_unassign_warning(self):
        """Removing the invoice of a credit entry warns that the invoice stays
        paid"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            liable_to_vat=False,
            status=Invoice.PAID,
            due_on=in_days(30),
            closed_on=in_days(0),
        )
        entry = factories.CreditEntryFactory.create(total=100, invoice=invoice)
        self.client.force_login(factories.UserFactory.create())
        data = {
            "ledger": entry.ledger_id,
            "reference_number": entry.reference_number,
            "value_date": entry.value_date,
            "total": entry.total,
            "payment_notice": entry.payment_notice,
            "invoice": "",
            "notes": "",
        }
        response = self.client.post(entry.urls["update"], data)
        self.assertContains(response, "invoice-stays-paid")

        response = self.client.post(
            entry.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "invoice-stays-paid"},
        )
        self.assertRedirects(response, entry.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.PAID)

    def test_resaving_keeps_invoice_status(self):
        """Changing a payment doesn't mark its invoice as paid again when it
        has been cancelled since"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            liable_to_vat=False,
            status=Invoice.CANCELED,
            due_on=in_days(30),
            closed_on=in_days(0),
            payment_notice="Wrong customer",
        )
        entry = factories.CreditEntryFactory.create(total=100, invoice=invoice)
        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            entry.urls["update"],
            {
                "ledger": entry.ledger_id,
                "reference_number": entry.reference_number,
                "value_date": entry.value_date,
                "total": entry.total,
                "payment_notice": entry.payment_notice,
                "invoice": invoice.pk,
                "notes": "Refunded",
            },
        )
        self.assertRedirects(response, entry.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.CANCELED)

    def test_correct_value_date(self):
        """Correcting the value date of a payment moves its invoice's payment
        date (also of frozen invoices) and the date in its payment notice,
        unless that has been changed since"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            liable_to_vat=False,
            status=Invoice.PAID,
            due_on=in_days(30),
            closed_on=in_days(-2),
        )
        entry = factories.CreditEntryFactory.create(
            total=100, invoice=invoice, value_date=in_days(-2)
        )
        self.client.force_login(factories.UserFactory.create())

        def post(value_date):
            return self.client.post(
                entry.urls["update"],
                {
                    "ledger": entry.ledger_id,
                    "reference_number": entry.reference_number,
                    "value_date": value_date,
                    "total": entry.total,
                    "payment_notice": entry.payment_notice,
                    "invoice": invoice.pk,
                    "notes": "",
                },
            )

        # Also of frozen invoices, and in the details of the payment notice
        invoice.archived_at = timezone.now()
        invoice.payment_notice = (
            f"{local_date_format(in_days(-2))}, {entry.ledger.name}, 100.00: Rechnung"
        )
        invoice.save()
        self.assertRedirects(post(in_days(-3)), entry.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.closed_on, in_days(-3))
        self.assertEqual(
            invoice.payment_notice,
            f"{local_date_format(in_days(-3))}, {entry.ledger.name}, 100.00: Rechnung",
        )

        invoice.closed_on = in_days(-1)
        invoice.save()
        self.assertRedirects(post(in_days(-4)), entry.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.closed_on, in_days(-1))

    def test_correct_value_date_and_ledger(self):
        """Correcting the value date and the ledger at once updates both in
        the invoice's payment notice"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            liable_to_vat=False,
            status=Invoice.PAID,
            due_on=in_days(30),
            closed_on=in_days(-2),
        )
        entry = factories.CreditEntryFactory.create(
            total=100, invoice=invoice, value_date=in_days(-2)
        )
        invoice.payment_notice = (
            f"{local_date_format(in_days(-2))}, bank account, 100.00: Rechnung"
        )
        invoice.save()
        other = factories.LedgerFactory.create(name="other account")
        self.client.force_login(factories.UserFactory.create())

        response = self.client.post(
            entry.urls["update"],
            {
                "ledger": other.pk,
                "reference_number": entry.reference_number,
                "value_date": in_days(-3),
                "total": entry.total,
                "payment_notice": entry.payment_notice,
                "invoice": invoice.pk,
                "notes": "",
            },
        )
        self.assertRedirects(response, entry.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.closed_on, in_days(-3))
        self.assertEqual(
            invoice.payment_notice,
            f"{local_date_format(in_days(-3))}, other account, 100.00: Rechnung",
        )

    def test_delete(self):
        """Only pending credit entries can be deleted; they warn that entries
        of account statements come back with the next upload containing them"""
        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            liable_to_vat=False,
            status=Invoice.PAID,
            due_on=in_days(30),
            closed_on=in_days(0),
        )
        assigned = factories.CreditEntryFactory.create(total=100, invoice=invoice)
        noted = factories.CreditEntryFactory.create(total=100, notes="Interest")
        pending = factories.CreditEntryFactory.create(total=100)
        self.client.force_login(factories.UserFactory.create())

        for entry in [assigned, noted]:
            response = self.client.post(entry.urls["delete"])
            self.assertRedirects(response, entry.urls["detail"])
            self.assertEqual(
                messages(response),
                [
                    (
                        "Only pending credit entries can be deleted. Remove the"
                        " invoice and the notes first; payments which aren't for"
                        " an invoice get a note instead."
                    )
                ],
            )
            self.assertTrue(CreditEntry.objects.filter(pk=entry.pk).exists())

        response = self.client.post(pending.urls["delete"])
        self.assertContains(response, "comes-back-on-upload")
        self.assertTrue(CreditEntry.objects.filter(pk=pending.pk).exists())

        response = self.client.post(
            pending.urls["delete"],
            {WarningsForm.ignore_warnings_id: "comes-back-on-upload"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(CreditEntry.objects.filter(pk=pending.pk).exists())

    def test_total_differs_warning(self):
        """Payments which differ from the invoice's total warn, they mark the
        invoice as paid anyway"""
        invoice = factories.InvoiceFactory.create(
            subtotal=1000,
            liable_to_vat=False,
            status=Invoice.SENT,
            invoiced_on=in_days(-10),
            due_on=in_days(20),
        )
        entry = factories.CreditEntryFactory.create(total=500)
        self.client.force_login(factories.UserFactory.create())
        data = {
            "ledger": entry.ledger_id,
            "reference_number": entry.reference_number,
            "value_date": entry.value_date,
            "total": entry.total,
            "payment_notice": entry.payment_notice,
            "invoice": invoice.pk,
            "notes": "",
        }
        response = self.client.post(entry.urls["update"], data)
        self.assertContains(response, "total-differs")

        response = self.client.post(
            entry.urls["update"],
            data | {WarningsForm.ignore_warnings_id: "total-differs"},
        )
        self.assertRedirects(response, entry.urls["detail"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.PAID)

    def test_zkb_malformed_amount(self):
        """Malformed amounts skip their row instead of failing the upload"""
        data = (
            b"Datum;Buchungstext;Zahlungszweck;Details;ZKB-Referenz;Referenznummer;"
            b"Belastung CHF;Gutschrift CHF;Valuta;Saldo CHF\n"
            b"02.11.2026;Gutschrift;Rechnung 1;Beispiel AG;Z1;;;100.00;02.11.2026;\n"
            b"02.11.2026;Gutschrift;Rechnung 2;Muster GmbH;Z2;;;1'0;02.11.2026;\n"
        )
        entries = parse_zkb_csv(data)
        self.assertEqual([entry["reference_number"] for entry in entries], ["Z1"])

    def test_zkb_long_payment_notice(self):
        """Payment notices are cut to their field's length, e.g. of
        collective credits listing many payers"""
        details = ", ".join(f"Muster {i} AG Rechnung {i}" for i in range(60))
        data = (
            b"Datum;Buchungstext;Zahlungszweck;Details;ZKB-Referenz;Referenznummer;"
            b"Belastung CHF;Gutschrift CHF;Valuta;Saldo CHF\n"
            b"02.11.2026;Sammelgutschrift;;"
            + details.encode()
            + b";Z1;;;100.00;02.11.2026;\n"
        )
        [entry] = parse_zkb_csv(data)
        self.assertEqual(len(entry["payment_notice"]), 1000)
        self.assertTrue(entry["payment_notice"].startswith("Sammelgutschrift; Muster"))

    def test_zkb_late_quotes(self):
        """The derived references of rows don't depend on where doubled quotes
        first appear in the file"""
        header = (
            "Datum;Buchungstext;Zahlungszweck;Details;ZKB-Referenz;Referenznummer;"
            "Belastung CHF;Gutschrift CHF;Valuta;Saldo CHF\n"
        )
        plain = (
            '"02.11.2026";"Gutschrift Muster";"";"";"Z1";"";"";"5.00";"02.11.2026";""\n'
        )
        quoted = (
            '"03.11.2026";"Gutschrift: Firma ""Muster"" AG";"";"";"";"";"";'
            '"100.00";"03.11.2026";""\n'
        )
        early = parse_zkb_csv((header + quoted + plain * 100).encode())
        late = parse_zkb_csv((header + plain * 100 + quoted).encode())
        self.assertEqual(early[0]["payment_notice"], 'Gutschrift: Firma "Muster" AG')
        self.assertEqual(early[0], late[-1])

    def test_zkb_empty_reference(self):
        """Rows without ZKB reference get a stable reference derived from
        the row, identical rows on the same day are kept apart"""
        data = (
            b"Datum;Buchungstext;Zahlungszweck;Details;ZKB-Referenz;Referenznummer;"
            b"Belastung CHF;Gutschrift CHF;Valuta;Saldo CHF\n"
            b"02.11.2026;Gutschrift;Rechnung 1;Beispiel AG;;;;100.00;02.11.2026;\n"
            b"02.11.2026;Gutschrift;Rechnung 1;Beispiel AG;;;;100.00;02.11.2026;\n"
            b"02.11.2026;Gutschrift;Rechnung 2;Muster GmbH;;;;100.00;02.11.2026;\n"
        )
        first, second, third = (
            entry["reference_number"] for entry in parse_zkb_csv(data)
        )
        self.assertTrue(first)
        self.assertEqual(second, f"{first}-2")
        self.assertNotIn(third, {first, second})
        self.assertEqual(
            [entry["reference_number"] for entry in parse_zkb_csv(data)],
            [first, second, third],
        )

    def test_invalid_account_statement(self):
        """Completely invalid account statements do not crash the backend"""
        self.client.force_login(factories.UserFactory.create())
        ledger = factories.LedgerFactory.create()

        with open(
            os.path.join(settings.BASE_DIR, "workbench", "test", "stopwatch.png"), "rb"
        ) as f:
            response = self.client.post(
                "/credit-control/upload/", {"statement": f, "ledger": ledger.pk}
            )

        self.assertContains(response, "Error while parsing the statement.")

    def test_unusable_values_in_account_statement(self):
        """Values which can't be stored are reported instead of crashing"""
        ledger = factories.LedgerFactory.create()
        self.client.force_login(factories.UserFactory.create())
        for amount, reference in [
            ("NaN", "Z1"),
            ("Infinity", "Z1"),
            ("100000000", "Z1"),
            ("100", "Z" * 41),
            ("100", "Z\x001"),
        ]:
            with self.subTest(amount=amount, reference=reference):
                f = io.BytesIO(
                    "Valuta;Gutschrift CHF;ZKB-Referenz;Buchungstext;Zahlungszweck;Details\n"
                    f"01.12.2026;{amount};{reference};A;B;C\n".encode()
                )
                f.name = "statement.csv"
                response = self.client.post(
                    "/credit-control/upload/",
                    {
                        "statement": f,
                        "ledger": ledger.pk,
                        WarningsForm.ignore_warnings_id: "no-known-payments",
                    },
                )
                self.assertContains(response, "Error while parsing the statement.")

    def test_collision(self):
        """Selecting the same invoice in two credit entries doesn't crash"""

        invoice = factories.InvoiceFactory.create(
            subtotal=10,
            liable_to_vat=False,
            status=Invoice.SENT,
            due_on=in_days(30),
        )

        entry_0 = factories.CreditEntryFactory.create(total=10)
        entry_1 = factories.CreditEntryFactory.create(total=10)

        self.client.force_login(factories.UserFactory.create())
        response = self.client.post(
            "/credit-control/assign/",
            {
                f"entry_{entry_0.pk}_invoice": invoice.pk,
                f"entry_{entry_1.pk}_invoice": invoice.pk,
            },
        )
        # print(response, response.content.decode("utf-8"))
        self.assertContains(
            response,
            "This invoice has already been assigned to a previous credit entry in this form.",
        )

    def test_concurrent_assignment(self):
        """Submitting a stale assignment form doesn't undo or overwrite what
        somebody else assigned since loading it, and says so when it would"""
        invoices = [
            factories.InvoiceFactory.create(
                subtotal=10, liable_to_vat=False, status=Invoice.SENT
            )
            for _i in range(2)
        ]
        entry = factories.CreditEntryFactory.create(total=10)

        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/credit-control/assign/")
        self.assertContains(response, f"entry_{entry.pk}_invoice")

        # Assigned by somebody else in the meantime
        entry.invoice = invoices[0]
        entry.save()

        # Left blank in the stale form
        response = self.client.post(
            "/credit-control/assign/", {f"entry_{entry.pk}_notes": ""}
        )
        self.assertRedirects(
            response, "/credit-control/assign/", fetch_redirect_response=False
        )
        entry.refresh_from_db()
        self.assertEqual(entry.invoice, invoices[0])

        # Another invoice selected in the stale form: shown, not dropped silently
        response = self.client.post(
            "/credit-control/assign/", {f"entry_{entry.pk}_invoice": invoices[1].pk}
        )
        self.assertRedirects(
            response, "/credit-control/assign/", fetch_redirect_response=False
        )
        self.assertEqual(
            messages(response)[-1],
            "Credit entries have been assigned in the meantime, their"
            " invoices chosen here have been ignored.",
        )
        entry.refresh_from_db()
        self.assertEqual(entry.invoice, invoices[0])
