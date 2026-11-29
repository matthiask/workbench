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
            "Postfach",
            "686",
            "1234",
            "Musterstadt",
        ),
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
]


class QRTest(TestCase):
    def test_debtor_address(self):
        """Debtor addresses are structured from the invoice's postal address"""
        for have, want in DEBTOR_ADDRESSES:
            with self.subTest(have=have):
                self.assertEqual(get_debtor_address(have), want)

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
