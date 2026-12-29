import csv
import datetime as dt
import hashlib
import io
from collections import Counter
from decimal import Decimal, InvalidOperation

from django.utils.encoding import force_str
from django.utils.text import Truncator


def parse_zkb_csv(data):
    text = force_str(data, encoding="utf-8", errors="ignore")
    if "\0" in text:
        raise ValueError("The file contains NUL characters.")
    f = io.StringIO()
    f.write(text)
    f.seek(0)
    # Not sniffed: doubled quotes were only recognized near the beginning
    reader = csv.reader(f, delimiter=";", doublequote=True)
    first_line = next(reader)

    day_column = first_line.index("Valuta")
    amount_column = first_line.index("Gutschrift CHF")
    reference_column = first_line.index("ZKB-Referenz")
    detail_columns = [
        first_line.index("Buchungstext"),
        first_line.index("Zahlungszweck"),
        first_line.index("Details"),
        first_line.index("ZKB-Referenz"),
    ]

    entries = []
    seen = Counter()
    while True:
        try:
            row = next(reader)
        except StopIteration:
            break
        if not row:
            continue
        try:
            day = dt.datetime.strptime(row[day_column], "%d.%m.%Y").date()
            amount = row[amount_column] and Decimal(row[amount_column])
            reference = row[reference_column]
        except AttributeError, IndexError, ValueError, InvalidOperation:
            continue
        if day and amount:
            payment_notice = "; ".join(filter(None, (row[c] for c in detail_columns)))
            if not reference:
                # Rows without reference would collapse into one entry, derive
                # a stable reference from the row
                reference = "zkb-{}".format(
                    hashlib.md5(
                        f"{day.isoformat()};{amount};{payment_notice}".encode()
                    ).hexdigest()
                )
                # Identical rows on the same day; the first keeps the
                # reference of earlier imports of the same statement
                seen[reference] += 1
                if seen[reference] > 1:
                    reference = f"{reference}-{seen[reference]}"
            entries.append({
                "reference_number": reference,
                "value_date": day,
                "total": amount,
                # The reference above uses the whole text
                "payment_notice": Truncator(payment_notice).chars(1000),
            })
    return entries
