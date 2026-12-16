"""Import open Make Data Store rows into NewsletterOutreach.

Expects a JSON array of records, each either the Make export shape
``{"key": "...", "data": {...}}`` or a flat object with the data fields.

Only rows with ``e-mail_sent`` not true are imported. Person is matched by
email (case-insensitive). Optional ``basecamp_todo_id`` on the row is stored.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from workbench.contacts.models import NewsletterOutreach, Person


class Command(BaseCommand):
    help = "Import open Make newsletter Zwischenstation records"

    def add_arguments(self, parser):
        parser.add_argument(
            "path", type=str, help="JSON file with Make data store rows"
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Only report what would be imported",
        )

    def handle(self, path, *, dry_run=False, **options):
        file_path = Path(path)
        if not file_path.is_file():
            raise CommandError(f"File not found: {path}")
        rows = json.loads(file_path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise CommandError("JSON root must be a list of records")

        created = skipped = missing = 0
        for raw in rows:
            data = raw.get("data", raw) if isinstance(raw, dict) else None
            if not isinstance(data, dict):
                skipped += 1
                continue
            if data.get("e-mail_sent") is True or data.get("email_sent") is True:
                skipped += 1
                continue
            email = (data.get("email") or "").strip()
            if not email:
                skipped += 1
                continue

            # Addresses shared by several people go to the oldest one
            person = (
                Person.objects
                .active()
                .filter(emailaddresses__email__iexact=email)
                .select_related("primary_contact", "organization")
                .order_by("pk")
                .first()
            )
            if not person:
                missing += 1
                self.stderr.write(f"No person for {email}")
                continue

            # One outreach per address, also once sent
            if NewsletterOutreach.objects.filter(email__iexact=email).exists():
                skipped += 1
                continue

            user = person.primary_contact
            todo_id = data.get("basecamp_todo_id") or raw.get("basecamp_todo_id")
            if (
                todo_id
                and NewsletterOutreach.objects.filter(
                    basecamp_todo_id=int(todo_id)
                ).exists()
            ):
                skipped += 1
                self.stderr.write(f"To-do {todo_id} has an outreach already ({email})")
                continue
            approved = bool(data.get("sendefreigabe") or data.get("send_approved"))
            greeting = data.get("greeting_message") or ""
            portrait = data.get("params_image") or data.get("portrait_url") or ""
            if not portrait:
                portrait = user.portrait_url or ""

            created_at = data.get("created_at")
            if isinstance(created_at, str):
                created_at = parse_datetime(created_at) or timezone.now()
            else:
                created_at = timezone.now()

            if dry_run:
                self.stdout.write(f"Would import {email} person={person.pk}")
                created += 1
                continue

            NewsletterOutreach.objects.create(
                person=person,
                email=email,
                given_name=data.get("given_name") or person.given_name,
                family_name=data.get("family_name") or person.family_name,
                address=data.get("salutation") or person.address,
                salutation=data.get("full_salutation") or person.salutation,
                organization_name=data.get("organisation")
                or data.get("organization")
                or (person.organization.name if person.organization else ""),
                primary_contact=user,
                primary_contact_name=data.get("primary_contact")
                or user.get_full_name(),
                primary_contact_email=data.get("email_primary_contact") or user.email,
                portrait_url=portrait,
                greeting_message=greeting,
                basecamp_todo_id=int(todo_id) if todo_id else None,
                send_approved=approved and bool(greeting),
                approved_at=timezone.now() if approved and greeting else None,
                email_sent=False,
                created_at=created_at,
            )
            created += 1

        self.stdout.write(
            f"created={created} skipped={skipped} missing_person={missing}"
            + (" (dry-run)" if dry_run else "")
        )
