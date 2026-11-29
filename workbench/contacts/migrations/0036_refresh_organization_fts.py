import re

import phonenumbers
from django.db import migrations

from workbench.tools import search


def _phone_number(value):
    """Like ``workbench.contacts.models.phone_number_search_text()``"""
    try:
        number = phonenumbers.parse(value, "CH")
    except phonenumbers.NumberParseException:
        return value
    national = phonenumbers.format_number(
        number, phonenumbers.PhoneNumberFormat.NATIONAL
    )
    return " ".join(
        dict.fromkeys([
            value,
            re.sub(r"\D", "", national),
            phonenumbers.national_significant_number(number),
        ])
    )


def forwards(apps, schema_editor):
    """The central phone number and email addresses of organizations are
    searchable, like ``Organization.fts_text()``. Only ``_fts`` changes,
    which the audit log ignores; the search vector follows through its
    trigger."""
    Organization = apps.get_model("contacts", "Organization")
    changed = []
    for organization in Organization.objects.order_by("pk").iterator(chunk_size=500):
        fts = " ".join(
            filter(
                None,
                [
                    _phone_number(organization.phone_number)
                    if organization.phone_number
                    else "",
                    organization.email,
                    organization.accounts_payable_email,
                ],
            )
        )
        if fts != organization._fts:
            organization._fts = fts
            changed.append(organization)
    Organization.objects.bulk_update(changed, ["_fts"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ("contacts", "0035_organization__fts"),
        # Defined the trigger of organizations without ``_fts``
        ("projects", "0042_search_stop_words"),
    ]

    operations = [
        migrations.RunSQL(
            search.fts("contacts_organization", ["name", "_fts"]),
            search.fts("contacts_organization", ["name"]),
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
