from django.conf import settings
from django.test import TestCase

from workbench.tools.pdf import get_debtor_address


def address(name, street, house_num, pcode, city, country="CH"):
    return {
        "name": name,
        "street": street,
        "house_num": house_num,
        "pcode": pcode,
        "city": city,
        "country": country,
    }


# Structured addresses (SIX, since November 2025); None without a postal
# code and town, the payer fills in the debtor then
DEBTOR_ADDRESSES = [
    ("", None),
    ("Hans Muster", None),
    (
        "Hans Muster\n1234 Musterstadt",
        address("Hans Muster", "", "", "1234", "Musterstadt"),
    ),
    (
        "Hans Muster\nMusterstrasse 42\n1234 Musterstadt",
        address("Hans Muster", "Musterstrasse", "42", "1234", "Musterstadt"),
    ),
    (
        "Musterfirma\nHans Muster\nMusterstrasse 42a\n1234 Musterstadt",
        address(
            "Musterfirma Hans Muster", "Musterstrasse", "42a", "1234", "Musterstadt"
        ),
    ),
    (
        "Musterfirma\nHans Muster\nMusterstrasse 42\nPostfach 686\n1234 Musterstadt",
        address(
            "Musterfirma Hans Muster Musterstrasse 42",
            "Postfach 686",
            "",
            "1234",
            "Musterstadt",
        ),
    ),
    # Post office boxes stay whole, their number isn't a house number
    (
        "Beispiel SA\nCase postale 12\n1200 Genève",
        address("Beispiel SA", "Case postale 12", "", "1200", "Genève"),
    ),
    (
        "Beispiel SA\nCasella postale 3\n6900 Lugano",
        address("Beispiel SA", "Casella postale 3", "", "6900", "Lugano"),
    ),
    (
        "Beispiel AG\nP.O. Box 7\n8000 Zürich",
        address("Beispiel AG", "P.O. Box 7", "", "8000", "Zürich"),
    ),
    (
        (
            "Universität Liechtenstein\nFürst-Franz-Josef-Strasse\n9490 Vaduz\n"
            "Liechtenstein"
        ),
        address(
            "Universität Liechtenstein",
            "Fürst-Franz-Josef-Strasse",
            "",
            "9490",
            "Vaduz",
            "LI",
        ),
    ),
    (
        "Beispiel Anstalt\nStädtle 1\nFL-9490 Vaduz",
        address("Beispiel Anstalt", "Städtle", "1", "9490", "Vaduz", "LI"),
    ),
    (
        "Beispiel GmbH\nMusterweg 1\n10115 Berlin\nDeutschland",
        address("Beispiel GmbH", "Musterweg", "1", "10115", "Berlin", "DE"),
    ),
    (
        "Beispiel SARL\n1 rue de l'Exemple\n75001 Paris\nFrance",
        address("Beispiel SARL", "1 rue de l'Exemple", "", "75001", "Paris", "FR"),
    ),
    (
        "Beispiel GmbH\nMusterweg 1\n1010 Wien\nAustria",
        address("Beispiel GmbH", "Musterweg", "1", "1010", "Wien", "AT"),
    ),
    (
        "Amt für Beispiele\nMusterhof, Mustergasse 47\nPostfach, 3000 Bern 8",
        address("Amt für Beispiele", "Musterhof, Mustergasse", "47", "3000", "Bern 8"),
    ),
    (
        "Amt für Beispiele\nPostfach, 3000 Bern 8",
        address("Amt für Beispiele", "Postfach", "", "3000", "Bern 8"),
    ),
    # Country prefixes: ISO codes and the old international vehicle codes,
    # unknown prefixes leave the debtor to the payer
    (
        "Beispiel GmbH\nMusterweg 1\nDE-10115 Berlin",
        address("Beispiel GmbH", "Musterweg", "1", "10115", "Berlin", "DE"),
    ),
    (
        "Beispiel SA\nRue de l'Exemple 1\nB-1000 Bruxelles",
        address("Beispiel SA", "Rue de l'Exemple", "1", "1000", "Bruxelles", "BE"),
    ),
    (
        "Beispiel AG\nMusterweg 1\nCH-8000 Zürich",
        address("Beispiel AG", "Musterweg", "1", "8000", "Zürich"),
    ),
    ("Beispiel AG\nMusterweg 1\nQQ-1234 Musterstadt", None),
    # Without prefix and country line the address is Swiss, five digits
    # can't be a Swiss postal code
    ("Beispiel GmbH\nMusterweg 1\n80331 München", None),
    # The whole address on one line
    (
        "Hans Muster, Musterweg 1, 8000 Zürich",
        address("Hans Muster", "Musterweg", "1", "8000", "Zürich"),
    ),
    # Without space after the postal code
    (
        "Beispiel AG\nMusterweg 1\n8000Zürich",
        address("Beispiel AG", "Musterweg", "1", "8000", "Zürich"),
    ),
]

# Lines after the postal code and town (references, who requested the
# invoice) aren't part of the address, they go to the bill's additional
# information
REMARKS = [
    (
        "Beispiel AG\nMusterweg 1\n3000 Bern 16\nReferenz: Ombudsstelle 42",
        address("Beispiel AG", "Musterweg", "1", "3000", "Bern 16"),
        ["Referenz: Ombudsstelle 42"],
    ),
    (
        "Beispiel AG\nMusterweg 1\n1010 Wien\nÖsterreich\n\nBestellt von: Hans Muster",
        address("Beispiel AG", "Musterweg", "1", "1010", "Wien", "AT"),
        ["Bestellt von: Hans Muster"],
    ),
    (
        "Referenz: 42\nBeispiel AG\nMusterweg 1\n3000 Bern",
        address("Beispiel AG", "Musterweg", "1", "3000", "Bern"),
        ["Referenz: 42"],
    ),
    # Also when the payer fills in the debtor
    (
        "Beispiel AG\nMusterweg 1\nQQ-1234 Musterstadt\nBestellnummer 42",
        None,
        ["Bestellnummer 42"],
    ),
    # Labelled lines are remarks also without postal code and town
    (
        "Beispiel AG\nMusterweg 1\nReferenz: 42",
        None,
        ["Referenz: 42"],
    ),
]


class QRTest(TestCase):
    def test_debtor_address(self):
        """Debtor addresses are structured from the invoice's postal address"""
        for have, want in DEBTOR_ADDRESSES:
            with self.subTest(have=have):
                self.assertEqual(get_debtor_address(have), (want, []))
        for have, want, remarks in REMARKS:
            with self.subTest(have=have):
                self.assertEqual(get_debtor_address(have), (want, remarks))

    def test_invoice_pdf(self):
        """Invoices with foreign addresses and with addresses without postal
        code and town get their QR bill"""
        from workbench import factories
        from workbench.invoices.models import Invoice

        for postal_address in [
            "Beispiel GmbH\nMusterweg 1\n10115 Berlin\nDeutschland",
            "Beispiel AG\nMusterweg 1",
        ]:
            with self.subTest(postal_address=postal_address):
                invoice = factories.InvoiceFactory.create(
                    subtotal=100,
                    status=Invoice.SENT,
                    postal_address=postal_address,
                )
                self.client.force_login(invoice.owned_by)
                response = self.client.get(invoice.urls["pdf"])
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["content-type"], "application/pdf")

    def test_remarks_on_the_bill(self):
        """References below the address go to the bill's additional
        information, they come along with the payment"""
        from unittest import mock

        import qrbill.bill

        from workbench import factories
        from workbench.invoices.models import Invoice

        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            status=Invoice.SENT,
            postal_address="Beispiel AG\nMusterweg 1\n3000 Bern\nReferenz: PO 4711",
        )
        self.client.force_login(invoice.owned_by)
        original = qrbill.bill.QRBill
        creditor = {
            "account": "CH9300762011623852957",
            "creditor": {
                "name": "Beispiel Agentur AG",
                "street": "Musterweg",
                "house_num": "1",
                "pcode": "8000",
                "city": "Zürich",
                "country": "CH",
            },
        }
        with (
            mock.patch.object(settings.WORKBENCH, "QRBILL", creditor, create=True),
            mock.patch.object(qrbill.bill, "QRBill", wraps=original) as bill,
        ):
            response = self.client.get(invoice.urls["pdf"])
        self.assertEqual(response.status_code, 200)
        info = bill.call_args.kwargs["additional_information"]
        self.assertIn(invoice.code, info)
        self.assertIn("Referenz: PO 4711", info)

    def test_no_bill_on_cancelled_invoices(self):
        """Cancelled invoices aren't to be paid, they get no QR bill"""
        from unittest import mock

        from workbench import factories
        from workbench.invoices.models import Invoice
        from workbench.tools.pdf import PDFDocument

        invoice = factories.InvoiceFactory.create(
            subtotal=100,
            status=Invoice.CANCELED,
            postal_address="Beispiel AG\nMusterweg 1\n3000 Bern",
        )
        self.client.force_login(invoice.owned_by)
        with (
            mock.patch.object(
                settings.WORKBENCH, "QRBILL", {"account": "-"}, create=True
            ),
            mock.patch.object(PDFDocument, "append_qr_bill") as append_qr_bill,
        ):
            response = self.client.get(invoice.urls["pdf"])
        self.assertEqual(response.status_code, 200)
        append_qr_bill.assert_not_called()
