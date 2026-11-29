import csv
import datetime as dt
import hashlib
import io
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from django.utils.dateparse import parse_date
from django.utils.encoding import force_str
from django.utils.text import slugify


def parse_zkb_csv(data):
    f = io.StringIO()
    f.write(force_str(data, encoding="utf-8", errors="ignore"))
    f.seek(0)
    dialect = csv.Sniffer().sniff(f.read(4096))
    f.seek(0)
    reader = csv.reader(f, dialect)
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
                # a stable reference from the row like for PostFinance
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
                "payment_notice": payment_notice,
            })
    return entries


def postfinance_preprocess_notice(payment_notice):
    """Remove spaces from potential invoice numbers"""
    return re.sub(
        r"\b([0-9]{4}\s*-\s*[0-9]{4}\s*-\s*[0-9]{4})\b",
        lambda match: re.sub(r"\s+", "", match.group(0)),
        payment_notice,
    )


def postfinance_reference_number(payment_notice, day):
    """Either pull out the bank reference or create a hash from the notice"""
    match = re.search(r"\b([0-9]{6}[A-Z]{2}[0-9A-Z]{6,10})$", payment_notice)
    return "pf-{}".format(
        match.group(1)
        if match
        else hashlib.md5(
            slugify(payment_notice + day.isoformat()).encode("utf-8")
        ).hexdigest()
    )


def parse_postfinance_csv(data):
    f = io.StringIO()
    f.write(force_str(data, encoding="latin-1", errors="ignore"))
    f.seek(0)
    dialect = csv.Sniffer().sniff(f.read(4096))
    f.seek(0)
    reader = csv.reader(f, dialect)
    next(reader)  # Skip first line
    entries = []
    seen = Counter()
    for row in reader:
        if not row:
            continue
        try:
            day = parse_date(row[4])
            total = Decimal(row[2]) if row[2] else None
        except IndexError, ValueError, InvalidOperation:
            continue
        if day is None or not total:  # Only credit
            continue

        payment_notice = postfinance_preprocess_notice(row[1])
        reference_number = postfinance_reference_number(payment_notice, day)
        # Payments with the same notice on the same day; the first keeps the
        # reference of earlier imports of the same statement
        seen[reference_number] += 1
        if seen[reference_number] > 1:
            reference_number = f"{reference_number}-{seen[reference_number]}"
        entries.append({
            "reference_number": reference_number,
            "value_date": day,
            "total": total,
            "payment_notice": payment_notice,
        })
    return entries
