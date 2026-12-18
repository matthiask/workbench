import importlib
import itertools

import phonenumbers
from django.conf import settings
from django.db import migrations
from django.utils.translation import override


# Search texts like Person.fts_text() and Organization.fts_text()
fts = importlib.import_module(
    "workbench.contacts.migrations.0033_refresh_person_fts_phone_numbers"
)


def _normalized(value):
    """Like ``workbench.contacts.models.normalize_phone_number()``, None for
    invalid numbers"""
    try:
        number = phonenumbers.parse(value.strip(), "CH")
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def forwards(apps, schema_editor):
    """Numbers saved before they were normalized (July 2019) are normalized,
    invalid ones are deleted, and so are numbers a person has twice then"""
    Organization = apps.get_model("contacts", "Organization")
    Person = apps.get_model("contacts", "Person")
    PhoneNumber = apps.get_model("contacts", "PhoneNumber")

    for organization in Organization.objects.exclude(phone_number="").order_by("pk"):
        number = _normalized(organization.phone_number) or ""
        if number != organization.phone_number:
            organization.phone_number = number
            organization._fts = " ".join(
                filter(
                    None,
                    [
                        fts._phone_number(number) if number else "",
                        organization.email,
                        organization.accounts_payable_email,
                        organization.notes,
                    ],
                )
            )
            organization.save(update_fields=["phone_number", "_fts"])

    changed = set()
    seen = set()
    for detail in PhoneNumber.objects.order_by("person", "position", "pk"):
        number = _normalized(detail.phone_number)
        if number is None or (detail.person_id, number) in seen:
            detail.delete()
            changed.add(detail.person_id)
            continue
        seen.add((detail.person_id, number))
        if number != detail.phone_number:
            detail.phone_number = number
            detail.save(update_fields=["phone_number"])
            changed.add(detail.person_id)

    people = (
        Person.objects
        .filter(pk__in=changed)
        .select_related("organization")
        .prefetch_related("phonenumbers", "emailaddresses", "postaladdresses")
    )
    # migrate runs without translations, country names would be English
    with override(settings.LANGUAGE_CODE):
        for person in people:
            for index, detail in enumerate(person.phonenumbers.all(), 1):
                if detail.position != index:
                    PhoneNumber.objects.filter(pk=detail.pk).update(position=index)
            person._fts = " ".join(
                itertools.chain(
                    [person.organization.name if person.organization else ""],
                    [person.job_title],
                    (
                        fts._phone_number(detail.phone_number)
                        for detail in person.phonenumbers.all()
                    ),
                    (detail.email for detail in person.emailaddresses.all()),
                    (
                        fts._postal_address(detail, person)
                        for detail in person.postaladdresses.all()
                    ),
                )
            )
            person.save(update_fields=["_fts"])


class Migration(migrations.Migration):
    dependencies = [("contacts", "0041_newsletteroutreach")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
