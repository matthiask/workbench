import datetime as dt
import io
import json
import tempfile
from pathlib import Path
from unittest import mock

import requests
from django.core.management import call_command
from django.test import Client, TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.utils import timezone
from time_machine import travel

from workbench import factories
from workbench.audit.models import LoggedAction
from workbench.contacts import basecamp, brevo
from workbench.contacts.merge import merge_people
from workbench.contacts.models import NewsletterOutreach
from workbench.contacts.outreach import (
    SKIP_ALREADY_SENT,
    SKIP_ALREADY_SUBSCRIBED,
    SKIP_EMAIL_REMOVED,
    SKIP_MISSING_PORTRAIT,
    SKIP_PERSON_ARCHIVED,
    SKIP_PRIMARY_CONTACT_LEFT,
    SKIP_REJECTED,
    approve_from_basecamp_todo,
    create_outreach_for_person,
    send_approved_outreaches,
    send_outreach,
    strip_html,
)
from workbench.contacts.tasks import upload_contacts_to_brevo


OUTREACH_SETTINGS = {
    "NEWSLETTER_OUTREACH_ENABLED": True,
    "BASECAMP_ACCOUNT_ID": "100",
    "BASECAMP_PROJECT_ID": "200",
    "BASECAMP_TODOLIST_ID": "300",
    "BASECAMP_ACCESS_TOKEN": "token",
    "BASECAMP_USER_AGENT": "Workbench Test",
    "NEWSLETTER_OUTREACH_WEBHOOK_SECRET": "s3cret",
    "BREVO_API_KEY": "brevo-key",
    "BREVO_TEMPLATE_ID": "59",
    "BREVO_CONTACT_LIST_ID": "19",
    "BREVO_NEWSLETTER_LIST_ID": "7",
    "NEWSLETTER_OUTREACH_BCC": "bcc@example.com",
    "NEWSLETTER_OUTREACH_SENDER_SUFFIX": "Beispiel AG",
}


def _person_with_email(**kwargs):
    person = factories.PersonFactory.create(**kwargs)
    person.emailaddresses.create(email="hans@example.com", type="Work")
    return person


class StripHtmlTest(TestCase):
    def test_strip_html(self):
        self.assertEqual(strip_html("<p>Hallo <b>Welt</b></p>"), "Hallo Welt")


@override_settings(**OUTREACH_SETTINGS)
class CreateOutreachTest(TestCase):
    def test_create_outreach_and_basecamp_todo(self):
        user = factories.UserFactory.create(
            _full_name="Ada Beispiel",
            email="ada@example.com",
            portrait_url="https://cdn.example.com/ada.jpg",
        )
        person = factories.PersonFactory.create(
            given_name="Hans",
            family_name="Muster",
            address="Herr",
            primary_contact=user,
        )
        person.emailaddresses.create(email="hans@example.com", type="Work")

        with (
            mock.patch("workbench.contacts.basecamp.find_person_id", return_value=99),
            mock.patch(
                "workbench.contacts.basecamp.create_todo",
                return_value={"id": 555},
            ) as create_todo,
        ):
            outreach = create_outreach_for_person(person)

        self.assertIsNotNone(outreach)
        self.assertEqual(outreach.basecamp_todo_id, 555)
        self.assertEqual(outreach.email, "hans@example.com")
        self.assertEqual(outreach.portrait_url, "https://cdn.example.com/ada.jpg")
        self.assertFalse(outreach.send_approved)
        create_todo.assert_called_once()
        kwargs = create_todo.call_args.kwargs
        self.assertIn("Hans Muster", kwargs["content"])
        self.assertEqual(kwargs["assignee_ids"], [99])

        # Idempotent: second call returns the same open outreach
        with mock.patch("workbench.contacts.basecamp.create_todo") as create_todo2:
            again = create_outreach_for_person(person)
        self.assertEqual(again.pk, outreach.pk)
        create_todo2.assert_not_called()

    def test_one_outreach_per_address(self):
        """Addresses which have been sent the mail already aren't offered
        again (e.g. when the person gets another address)"""
        user = factories.UserFactory.create(
            portrait_url="https://cdn.example.com/a.jpg"
        )
        person = _person_with_email(primary_contact=user)
        NewsletterOutreach.objects.create(
            person=person,
            email="hans@example.com",
            given_name="Hans",
            family_name="Muster",
            primary_contact=user,
            basecamp_todo_id=1,
            send_approved=True,
            email_sent=True,
        )
        with (
            mock.patch("workbench.contacts.basecamp.find_person_id", return_value=None),
            mock.patch(
                "workbench.contacts.basecamp.create_todo", return_value={"id": 9}
            ) as create_todo,
        ):
            create_outreach_for_person(person)
            # Also when only upper and lower case differ
            person.emailaddresses.update(email="Hans@Example.com")
            create_outreach_for_person(person)
            # Also for another person with the same address (one mail per
            # address)
            create_outreach_for_person(_person_with_email(primary_contact=user))
        create_todo.assert_not_called()
        self.assertEqual(NewsletterOutreach.objects.count(), 1)

    def test_deleting_the_person_keeps_decided_outreaches(self):
        """Deleting a person keeps the sent and rejected outreaches (one mail
        per address, also for a person created again), open ones go"""
        user = factories.UserFactory.create()
        person = _person_with_email(primary_contact=user)
        person.emailaddresses.create(email="other@example.com", type="Work")
        person.emailaddresses.create(email="open@example.com", type="Work")
        for i, (email, sent, reason) in enumerate([
            ("hans@example.com", True, ""),
            ("other@example.com", False, SKIP_REJECTED),
            ("open@example.com", False, ""),
        ]):
            NewsletterOutreach.objects.create(
                person=person,
                email=email,
                given_name="Hans",
                family_name="Muster",
                primary_contact=user,
                basecamp_todo_id=i + 1,
                email_sent=sent,
                skipped_reason=reason,
            )
        person.delete()
        self.assertEqual(
            sorted(NewsletterOutreach.objects.values_list("email", "person")),
            [("hans@example.com", None), ("other@example.com", None)],
        )

        with mock.patch("workbench.contacts.basecamp.create_todo") as create_todo:
            create_outreach_for_person(_person_with_email(primary_contact=user))
        create_todo.assert_not_called()

    def test_deleting_the_person_deletes_outreaches_waiting(self):
        """Outreaches which couldn't be sent yet are retried every night, they
        aren't decided and go with the person"""
        person = _person_with_email()
        NewsletterOutreach.objects.create(
            person=person,
            email="hans@example.com",
            primary_contact=person.primary_contact,
            send_approved=True,
            skipped_reason=SKIP_MISSING_PORTRAIT,
        )
        person.delete()
        self.assertFalse(NewsletterOutreach.objects.exists())

    def test_primary_contact_left(self):
        """Nothing is sent in the name of a user who left"""
        person = _person_with_email(
            primary_contact=factories.UserFactory.create(is_active=False)
        )
        with mock.patch("workbench.contacts.basecamp.create_todo") as create_todo:
            self.assertIsNone(create_outreach_for_person(person))
        create_todo.assert_not_called()

    def test_merging(self):
        """Merging keeps one outreach per address: the duplicate's for
        addresses the person kept has one for go, the others move"""
        user = factories.UserFactory.create()
        keep = _person_with_email(primary_contact=user)
        duplicate = _person_with_email(
            primary_contact=user, organization=keep.organization
        )
        duplicate.emailaddresses.create(email="other@example.com", type="Work")
        for i, (person, email) in enumerate([
            (keep, "hans@example.com"),
            (duplicate, "hans@example.com"),
            (duplicate, "other@example.com"),
        ]):
            NewsletterOutreach.objects.create(
                person=person,
                email=email,
                given_name="Hans",
                family_name="Muster",
                primary_contact=user,
                basecamp_todo_id=i + 1,
            )
        merge_people(duplicate=duplicate, keep=keep)
        self.assertEqual(
            sorted(keep.newsletter_outreaches.values_list("email", "basecamp_todo_id")),
            [("hans@example.com", 1), ("other@example.com", 3)],
        )

    def test_merging_keeps_sent(self):
        """Merging keeps the outreach which has been sent, whichever person
        it belonged to (only one mail is sent)"""
        user = factories.UserFactory.create()
        keep = _person_with_email(primary_contact=user)
        duplicate = _person_with_email(
            primary_contact=user, organization=keep.organization
        )
        for person, todo_id, sent in [(keep, 1, False), (duplicate, 2, True)]:
            NewsletterOutreach.objects.create(
                person=person,
                email="hans@example.com",
                given_name="Hans",
                family_name="Muster",
                primary_contact=user,
                basecamp_todo_id=todo_id,
                send_approved=True,
                email_sent=sent,
            )
        merge_people(duplicate=duplicate, keep=keep)
        self.assertEqual(
            list(keep.newsletter_outreaches.values_list("basecamp_todo_id", flat=True)),
            [2],
        )

    def test_merging_ignores_case(self):
        """Addresses differing only in case are one address when merging"""
        user = factories.UserFactory.create()
        for sent in [False, True]:
            with self.subTest(sent=sent):
                NewsletterOutreach.objects.all().delete()
                keep = _person_with_email(primary_contact=user)
                duplicate = _person_with_email(
                    primary_contact=user, organization=keep.organization
                )
                for person, email, todo_id, email_sent in [
                    (keep, "hans@example.com", 1, False),
                    (duplicate, "Hans@Example.com", 2, sent),
                ]:
                    NewsletterOutreach.objects.create(
                        person=person,
                        email=email,
                        given_name="Hans",
                        family_name="Muster",
                        primary_contact=user,
                        basecamp_todo_id=todo_id,
                        email_sent=email_sent,
                    )
                merge_people(duplicate=duplicate, keep=keep)
                self.assertEqual(
                    list(
                        keep.newsletter_outreaches.values_list(
                            "basecamp_todo_id", flat=True
                        )
                    ),
                    [2 if sent else 1],
                )

    def test_upload_contacts_uses_outreach_when_enabled(self):
        _person_with_email()
        with mock.patch(
            "workbench.contacts.tasks.create_outreach_for_person"
        ) as create:
            upload_contacts_to_brevo()
        create.assert_called()

    def test_failed_todos_are_retried(self):
        """To-dos Basecamp refused are created in one of the next nights,
        with the same reason, for a week"""
        with travel("2026-12-15 10:00"):
            person = _person_with_email()
        LoggedAction.objects.update(created_at=timezone.now().replace(2026, 12, 15))
        todo = "workbench.contacts.basecamp.create_todo"
        find = mock.patch(
            "workbench.contacts.basecamp.find_person_id", return_value=None
        )

        def night(day, **kwargs):
            with (
                travel(f"2026-12-{day} 03:00"),
                find,
                mock.patch(todo, **kwargs) as create,
            ):
                upload_contacts_to_brevo()
            return create

        down = {"side_effect": basecamp.BasecampError("503")}
        for day in [16, 17, 18]:
            with self.assertLogs("workbench.contacts.outreach", "ERROR"):
                night(day, **down).assert_called_once()
        create = night(19, return_value={"id": 42})
        self.assertIn("neu ein Kontakt", create.call_args.kwargs["content"])
        outreach = NewsletterOutreach.objects.get()
        self.assertEqual(outreach.basecamp_todo_id, 42)
        self.assertEqual(outreach.skipped_reason, "")
        night(20, return_value={"id": 43}).assert_not_called()

        # Other errors (e.g. a killed process) don't leave it behind either
        outreach.delete()
        with (
            travel("2026-12-20 03:00"),
            find,
            mock.patch(todo, side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            create_outreach_for_person(person)
        night(20, return_value={"id": 42}).assert_called_once()
        outreach = NewsletterOutreach.objects.get()

        # Given up after a week, or without the address
        for changes in ["old", "removed"]:
            with self.subTest(changes=changes):
                outreach.basecamp_todo_id = None
                outreach.skipped_reason = "basecamp_failed:new_address"
                outreach.save()
                if changes == "removed":
                    person.emailaddresses.all().delete()
                with self.assertLogs("workbench.contacts.outreach", "ERROR"):
                    night(28 if changes == "old" else 20).assert_not_called()
                self.assertFalse(NewsletterOutreach.objects.exists())
                outreach.pk = None

    def test_added_corrected_and_merged_addresses(self):
        """Addresses added to, corrected on or merged into existing people
        are proposed too, the to-do says why and names their earlier
        outreaches; the primary contact decides (and may reject it)"""
        user = factories.UserFactory.create(
            portrait_url="https://cdn.example.com/a.jpg"
        )
        mailed = _person_with_email(primary_contact=user)
        NewsletterOutreach.objects.create(
            person=mailed,
            email="hans@example.com",
            given_name="Hans",
            family_name="Muster",
            primary_contact=user,
            email_sent=True,
            sent_at=timezone.make_aware(dt.datetime(2024, 5, 3, 10)),
        )
        corrected = factories.PersonFactory.create(primary_contact=user)
        wrong = corrected.emailaddresses.create(email="anna@exmaple.com")
        merged = factories.PersonFactory.create(primary_contact=user)
        LoggedAction.objects.update(created_at=timezone.now() - dt.timedelta(days=400))

        mailed.emailaddresses.create(email="h.muster@example.org")
        wrong.email = "anna@example.com"
        wrong.save()
        duplicate = factories.PersonFactory.create(
            given_name=merged.given_name,
            family_name=merged.family_name,
            primary_contact=user,
        )
        duplicate.emailaddresses.create(email="fritz@example.com")
        merge_people(duplicate=duplicate, keep=merged)

        with (
            mock.patch("workbench.contacts.basecamp.find_person_id", return_value=None),
            mock.patch(
                "workbench.contacts.basecamp.create_todo",
                side_effect=[{"id": 1}, {"id": 2}, {"id": 3}],
            ) as create_todo,
        ):
            upload_contacts_to_brevo()
        todos = {
            NewsletterOutreach.objects.get(basecamp_todo_id=i + 1).email: call.kwargs
            for i, call in enumerate(create_todo.call_args_list)
        }
        self.assertEqual(
            sorted(todos),
            ["anna@example.com", "fritz@example.com", "h.muster@example.org"],
        )
        self.assertIn("neue E-Mail-Adresse", todos["h.muster@example.org"]["content"])
        self.assertIn(
            "Am 03.05.2024 an hans@example.com versendet",
            todos["h.muster@example.org"]["description"],
        )
        self.assertIn("korrigiert", todos["anna@example.com"]["content"])
        self.assertIn("zusammengeführt", todos["fritz@example.com"]["content"])

    def test_created_with_primary_contact_who_left_then_reassigned(self):
        """People created with a primary contact who left get no outreach,
        also when reassigned before the task runs"""
        person = _person_with_email(
            primary_contact=factories.UserFactory.create(is_active=False)
        )
        person.primary_contact = factories.UserFactory.create()
        person.save()
        with mock.patch(
            "workbench.contacts.tasks.create_outreach_for_person"
        ) as create:
            upload_contacts_to_brevo()
        create.assert_not_called()


@override_settings(**OUTREACH_SETTINGS)
class ApproveAndSendTest(TestCase):
    def setUp(self):
        self.user = factories.UserFactory.create(
            _full_name="Ada Beispiel",
            email="ada@example.com",
            portrait_url="https://cdn.example.com/ada.jpg",
        )
        self.person = factories.PersonFactory.create(
            given_name="Hans",
            family_name="Muster",
            address="Herr",
            primary_contact=self.user,
        )
        self.person.emailaddresses.create(email="hans@example.com", type="Work")
        self.outreach = NewsletterOutreach.objects.create(
            person=self.person,
            email="hans@example.com",
            given_name="Hans",
            family_name="Muster",
            address="Herr",
            primary_contact=self.user,
            primary_contact_name="Ada Beispiel",
            primary_contact_email="ada@example.com",
            portrait_url="https://cdn.example.com/ada.jpg",
            basecamp_todo_id=777,
        )

    def test_approve_from_basecamp_todo(self):
        with mock.patch(
            "workbench.contacts.basecamp.list_todo_comments",
            return_value=[{"content": "<p>Schön, dass wir starten!</p>"}],
        ):
            result = approve_from_basecamp_todo(777)
        result.refresh_from_db()
        self.assertTrue(result.send_approved)
        self.assertEqual(result.greeting_message, "Schön, dass wir starten!")

        # Second complete is idempotent
        with mock.patch(
            "workbench.contacts.basecamp.list_todo_comments",
            return_value=[{"content": "<p>Andere Grussbotschaft</p>"}],
        ):
            again = approve_from_basecamp_todo(777)
        again.refresh_from_db()
        self.assertEqual(again.greeting_message, "Schön, dass wir starten!")

    def test_send_transactional_email(self):
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hallo und willkommen"
        self.outreach.save()

        with (
            mock.patch("workbench.contacts.brevo.upsert_contact") as upsert,
            mock.patch(
                "workbench.contacts.brevo.get_contact", return_value={"listIds": [19]}
            ),
            mock.patch("workbench.contacts.brevo.send_transactional_email") as send,
        ):
            self.assertTrue(send_outreach(self.outreach))
        upsert.assert_called_once()
        send.assert_called_once()
        params = send.call_args.kwargs
        self.assertEqual(params["template_id"], 59)
        self.assertEqual(params["sender_email"], "ada@example.com")
        self.assertIn("Beispiel AG", params["sender_name"])
        self.assertEqual(params["bcc_email"], "bcc@example.com")
        self.outreach.refresh_from_db()
        self.assertTrue(self.outreach.email_sent)
        self.assertEqual(self.outreach.skipped_reason, "")

        # Second send is no-op
        with mock.patch("workbench.contacts.brevo.send_transactional_email") as send2:
            self.assertTrue(send_outreach(self.outreach))
        send2.assert_not_called()

    def test_sender_as_of_sending(self):
        """A user who changed their name or address sends with the current
        ones, like the portrait"""
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hallo"
        self.outreach.save()
        self.user._full_name = "Ada Muster"
        self.user.email = "ada.muster@example.com"
        self.user.save()
        with (
            mock.patch("workbench.contacts.brevo.upsert_contact"),
            mock.patch(
                "workbench.contacts.brevo.get_contact", return_value={"listIds": []}
            ),
            mock.patch("workbench.contacts.brevo.send_transactional_email") as send,
        ):
            self.assertTrue(send_outreach(self.outreach))
        params = send.call_args.kwargs
        self.assertEqual(params["sender_email"], "ada.muster@example.com")
        self.assertEqual(params["sender_name"], "Ada Muster | Beispiel AG")
        self.outreach.refresh_from_db()
        self.assertEqual(self.outreach.primary_contact_name, "Ada Muster")

    def test_recipient_as_of_sending(self):
        """A name or organization corrected since creating the to-do is sent
        corrected"""
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hallo"
        self.outreach.save()
        self.person.given_name = "Hansjörg"
        self.person.address = "Frau"
        self.person.save()
        with (
            mock.patch("workbench.contacts.brevo.upsert_contact") as upsert,
            mock.patch(
                "workbench.contacts.brevo.get_contact", return_value={"listIds": []}
            ),
            mock.patch("workbench.contacts.brevo.send_transactional_email") as send,
        ):
            self.assertTrue(send_outreach(self.outreach))
        self.assertEqual(upsert.call_args.kwargs["attributes"]["VORNAME"], "Hansjörg")
        self.assertEqual(upsert.call_args.kwargs["attributes"]["ANREDE"], 1)
        self.assertEqual(send.call_args.kwargs["params"]["given_name"], "Hansjörg")
        self.outreach.refresh_from_db()
        self.assertEqual(self.outreach.given_name, "Hansjörg")

    def test_skip_when_already_on_newsletter_list(self):
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hi"
        self.outreach.save()
        with (
            mock.patch("workbench.contacts.brevo.upsert_contact"),
            mock.patch(
                "workbench.contacts.brevo.get_contact",
                return_value={"listIds": [19, 7]},
            ),
            mock.patch("workbench.contacts.brevo.send_transactional_email") as send,
        ):
            self.assertTrue(send_outreach(self.outreach))
        send.assert_not_called()
        self.outreach.refresh_from_db()
        self.assertTrue(self.outreach.email_sent)
        self.assertEqual(self.outreach.skipped_reason, SKIP_ALREADY_SUBSCRIBED)

    def test_archived_person_or_removed_address_blocks_send(self):
        """People archived since or whose address has been removed (e.g.
        because it was wrong) aren't sent the mail"""
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hi"
        self.outreach.save()
        for change, reason in [
            (lambda: self.person.emailaddresses.all().delete(), SKIP_EMAIL_REMOVED),
            (
                lambda: (
                    type(self.person)
                    .objects.filter(pk=self.person.pk)
                    .update(is_archived=True)
                ),
                SKIP_PERSON_ARCHIVED,
            ),
        ]:
            change()
            with mock.patch(
                "workbench.contacts.brevo.send_transactional_email"
            ) as send:
                self.assertFalse(send_outreach(self.outreach))
            send.assert_not_called()
            self.outreach.refresh_from_db()
            self.assertEqual(
                (self.outreach.email_sent, self.outreach.skipped_reason),
                (False, reason),
            )

    def test_primary_contact_left_blocks_send(self):
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hi"
        self.outreach.save()
        self.user.is_active = False
        self.user.save()
        with mock.patch("workbench.contacts.brevo.send_transactional_email") as send:
            self.assertFalse(send_outreach(self.outreach))
        send.assert_not_called()
        self.outreach.refresh_from_db()
        self.assertEqual(
            (self.outreach.email_sent, self.outreach.skipped_reason),
            (False, SKIP_PRIMARY_CONTACT_LEFT),
        )

    def test_primary_contact_reassigned(self):
        """The person's current primary contact sends when the one the to-do
        was created for left"""
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hallo"
        self.outreach.save()
        self.user.is_active = False
        self.user.save()
        self.person.primary_contact = factories.UserFactory.create(
            _full_name="Hans Muster",
            email="hans.muster@example.com",
            portrait_url="https://cdn.example.com/hans.jpg",
        )
        self.person.save()
        with (
            mock.patch("workbench.contacts.brevo.upsert_contact"),
            mock.patch(
                "workbench.contacts.brevo.get_contact", return_value={"listIds": []}
            ),
            mock.patch("workbench.contacts.brevo.send_transactional_email") as send,
        ):
            self.assertTrue(send_outreach(self.outreach))
        self.assertEqual(
            send.call_args.kwargs["sender_email"], "hans.muster@example.com"
        )
        self.outreach.refresh_from_db()
        self.assertEqual(self.outreach.primary_contact, self.person.primary_contact)

    def test_address_sent_already_blocks_send(self):
        """Only one mail per address, also to several people"""
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hallo"
        self.outreach.save()
        NewsletterOutreach.objects.create(
            person=_person_with_email(primary_contact=self.user),
            email="Hans@example.com",
            given_name="Hans",
            family_name="Muster",
            primary_contact=self.user,
            basecamp_todo_id=1,
            send_approved=True,
            email_sent=True,
        )
        with mock.patch("workbench.contacts.brevo.send_transactional_email") as send:
            self.assertFalse(send_outreach(self.outreach))
        send.assert_not_called()
        self.outreach.refresh_from_db()
        self.assertEqual(
            (self.outreach.email_sent, self.outreach.skipped_reason),
            (False, SKIP_ALREADY_SENT),
        )

    def test_missing_portrait_blocks_send(self):
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hi"
        self.outreach.portrait_url = ""
        self.outreach.save()
        self.user.portrait_url = ""
        self.user.save()
        self.assertFalse(send_outreach(self.outreach))
        self.outreach.refresh_from_db()
        self.assertFalse(self.outreach.email_sent)

    def test_send_approved_outreaches_batch(self):
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hi"
        self.outreach.save()
        with (
            mock.patch("workbench.contacts.brevo.upsert_contact"),
            mock.patch(
                "workbench.contacts.brevo.get_contact", return_value={"listIds": []}
            ),
            mock.patch("workbench.contacts.brevo.send_transactional_email"),
        ):
            handled = send_approved_outreaches()
        self.assertEqual(handled, 1)

    def test_invalid_answers(self):
        """Mails Brevo accepted are sent, whatever the answer contains (they
        went out again every night); other invalid answers are errors"""
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hi"
        self.outreach.save()
        sent = []

        def answer(_session, method, url, **kwargs):
            response = requests.Response()
            response.status_code = 200
            response._content = b"{}"
            if url.endswith("/smtp/email"):
                sent.append(kwargs["json"]["to"][0]["email"])
                response._content = b"<html>"
            return response

        with mock.patch("requests.Session.request", answer):
            send_approved_outreaches()
            send_approved_outreaches()
        self.assertEqual(sent, [self.outreach.email])

        response = requests.Response()
        response.status_code = 200
        response._content = b"<html>"
        with mock.patch("requests.Session.request", return_value=response):
            with self.assertRaises(brevo.BrevoError):
                brevo.get_contact("hans@example.com")
            with self.assertRaises(basecamp.BasecampError):
                basecamp.list_todo_comments(1)

    def test_not_found(self):
        """Only contacts may be missing at Brevo, a 404 when sending (e.g.
        without the template) isn't a sent mail"""
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hi"
        self.outreach.save()

        def answer(_session, method, url, **kwargs):
            response = requests.Response()
            found = method == "POST" and url.endswith("/contacts")
            response.status_code = 204 if found else 404
            return response

        with (
            mock.patch("requests.Session.request", answer),
            self.assertLogs("workbench.contacts.outreach", level="ERROR"),
        ):
            self.assertFalse(send_outreach(self.outreach))
        self.outreach.refresh_from_db()
        self.assertFalse(self.outreach.email_sent)

    def test_deleted_person(self):
        """Without the person nobody is left to send to: completing the to-do
        approves nothing, approved outreaches don't stop the others"""
        self.outreach.send_approved = True
        self.outreach.greeting_message = "Hi"
        self.outreach.save()
        deleted = NewsletterOutreach.objects.create(
            email="deleted@example.com",
            primary_contact=self.user,
            basecamp_todo_id=4343,
            skipped_reason=SKIP_REJECTED,
        )
        with mock.patch(
            "workbench.contacts.basecamp.list_todo_comments",
            return_value=[{"content": "<p>Hallo</p>"}],
        ):
            approve_from_basecamp_todo(4343)
        deleted.refresh_from_db()
        self.assertFalse(deleted.send_approved)
        self.assertEqual(deleted.skipped_reason, SKIP_REJECTED)

        NewsletterOutreach.objects.filter(pk=deleted.pk).update(
            send_approved=True, greeting_message="Hallo", skipped_reason=""
        )
        with (
            mock.patch("workbench.contacts.brevo.upsert_contact"),
            mock.patch("workbench.contacts.brevo.get_contact", return_value=None),
            mock.patch("workbench.contacts.brevo.send_transactional_email"),
        ):
            self.assertEqual(send_approved_outreaches(), 1)


@override_settings(**OUTREACH_SETTINGS)
class WebhookTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = factories.UserFactory.create()
        self.person = factories.PersonFactory.create(primary_contact=self.user)
        self.person.emailaddresses.create(email="a@example.com", type="Work")
        self.outreach = NewsletterOutreach.objects.create(
            person=self.person,
            email="a@example.com",
            given_name="A",
            family_name="B",
            primary_contact=self.user,
            primary_contact_name=self.user.get_full_name(),
            primary_contact_email=self.user.email,
            portrait_url="https://cdn.example.com/x.jpg",
            basecamp_todo_id=888,
        )
        self.url = reverse("contacts_newsletter_outreach_basecamp")

    def test_webhook_requires_secret(self):
        response = self.client.post(
            self.url, data=b"{}", content_type="application/json"
        )
        self.assertEqual(response.status_code, 403)

    def test_webhook_refused_without_configured_secret(self):
        """Without a secret configured nobody may approve outreaches"""
        with override_settings(NEWSLETTER_OUTREACH_WEBHOOK_SECRET=""):
            response = self.client.post(
                self.url + "?secret=", data=b"{}", content_type="application/json"
            )
        self.assertEqual(response.status_code, 403)

    def test_webhook_approves_todo(self):
        payload = {
            "kind": "todo_completed",
            "recording": {
                "id": 888,
                "parent": {
                    "app_url": (
                        "https://app.basecamp.com/100/buckets/200/todolists/300"
                    )
                },
            },
        }
        with mock.patch(
            "workbench.contacts.basecamp.list_todo_comments",
            return_value=[{"content": "Gruss"}],
        ):
            response = self.client.post(
                self.url + "?secret=s3cret",
                data=__import__("json").dumps(payload),
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.outreach.refresh_from_db()
        self.assertTrue(self.outreach.send_approved)
        self.assertEqual(self.outreach.greeting_message, "Gruss")

    def test_webhook_rejects_todo(self):
        """Completing the to-do without a greeting or trashing it rejects the
        outreach: nothing is sent and the address isn't proposed again;
        completing it with a greeting later approves it after all"""
        for kind, comments in [
            ("todo_completed", []),
            ("todo_trashed", [{"content": "Gruss"}]),
        ]:
            with self.subTest(kind=kind):
                type(self.outreach).objects.filter(pk=self.outreach.pk).update(
                    skipped_reason=""
                )
                payload = {
                    "kind": kind,
                    "recording": {
                        "id": 888,
                        "parent": {
                            "app_url": (
                                "https://app.basecamp.com/100/buckets/200/todolists/300"
                            )
                        },
                    },
                }
                with mock.patch(
                    "workbench.contacts.basecamp.list_todo_comments",
                    return_value=comments,
                ):
                    response = self.client.post(
                        self.url + "?secret=s3cret",
                        data=json.dumps(payload),
                        content_type="application/json",
                    )
                self.assertEqual(response.status_code, 200)
                self.outreach.refresh_from_db()
                self.assertEqual(
                    (self.outreach.send_approved, self.outreach.skipped_reason),
                    (False, SKIP_REJECTED),
                )
                with mock.patch(
                    "workbench.contacts.basecamp.create_todo"
                ) as create_todo:
                    self.assertEqual(
                        create_outreach_for_person(self.person), self.outreach
                    )
                create_todo.assert_not_called()

        approve = {
            "kind": "todo_completed",
            "recording": {
                "id": 888,
                "parent": {
                    "app_url": "https://app.basecamp.com/100/buckets/200/todolists/300"
                },
            },
        }
        with mock.patch(
            "workbench.contacts.basecamp.list_todo_comments",
            return_value=[{"content": "Gruss"}],
        ):
            self.client.post(
                self.url + "?secret=s3cret",
                data=json.dumps(approve),
                content_type="application/json",
            )
        self.outreach.refresh_from_db()
        self.assertEqual(
            (self.outreach.send_approved, self.outreach.skipped_reason), (True, "")
        )

    def test_webhook_malformed(self):
        """Something else than expected is refused, not a server error"""
        parent = {"app_url": "https://app.basecamp.com/100/buckets/200/todolists/300"}
        url = reverse("contacts_newsletter_outreach_basecamp") + "?secret=s3cret"
        for body in [
            b"[]",
            b"null",
            b"\xff",
            json.dumps({"kind": "todo_completed", "recording": "x"}),
            json.dumps({
                "kind": "todo_completed",
                "recording": {"id": "abc", "parent": parent},
            }),
        ]:
            with self.subTest(body=body):
                response = self.client.post(url, body, content_type="application/json")
                self.assertEqual(response.status_code, 400)

    def test_webhook_basecamp_error(self):
        """Basecamp failing answers with an error so that Basecamp delivers
        again, the outreach isn't approved until then"""
        payload = __import__("json").dumps({
            "kind": "todo_completed",
            "recording": {
                "id": 888,
                "parent": {
                    "app_url": (
                        "https://app.basecamp.com/100/buckets/200/todolists/300"
                    )
                },
            },
        })
        with (
            mock.patch(
                "workbench.contacts.basecamp.list_todo_comments",
                side_effect=basecamp.BasecampError("down"),
            ),
            self.assertLogs("workbench.contacts", "ERROR"),
        ):
            response = self.client.post(
                self.url + "?secret=s3cret",
                data=payload,
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 502)
        self.outreach.refresh_from_db()
        self.assertFalse(self.outreach.send_approved)

        with mock.patch(
            "workbench.contacts.basecamp.list_todo_comments",
            return_value=[{"content": "Gruss"}],
        ):
            response = self.client.post(
                self.url + "?secret=s3cret",
                data=payload,
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        self.outreach.refresh_from_db()
        self.assertTrue(self.outreach.send_approved)


@override_settings(**OUTREACH_SETTINGS)
class ImportMakeTest(TestCase):
    def test_import(self):
        """Open rows of the Make data store are imported once per person and
        address, also not again once the mail has been sent"""
        user = factories.UserFactory.create(
            portrait_url="https://cdn.example.com/a.jpg"
        )
        person = _person_with_email(primary_contact=user)
        rows = [
            {
                "key": "1",
                "data": {
                    "email": "HANS@example.com",
                    "basecamp_todo_id": 11,
                    "sendefreigabe": True,
                    "greeting_message": "Hallo",
                },
            },
            {"key": "2", "data": {"email": "hans@example.com", "e-mail_sent": True}},
            {"key": "3", "data": {"email": "nobody@example.com"}},
        ]
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rows.json"
        path.write_text(json.dumps(rows))

        call_command(
            "import_make_newsletter_outreach",
            str(path),
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        outreach = NewsletterOutreach.objects.get()
        self.assertEqual(
            (outreach.person, outreach.basecamp_todo_id, outreach.send_approved),
            (person, 11, True),
        )

        # Sent since: not imported again
        outreach.email_sent = True
        outreach.save()
        call_command(
            "import_make_newsletter_outreach",
            str(path),
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        self.assertEqual(NewsletterOutreach.objects.count(), 1)

    def test_import_per_address_and_todo(self):
        """Addresses having an outreach of another person and to-dos having
        an outreach already are skipped, the import goes on; shared
        addresses go to the oldest person"""
        user = factories.UserFactory.create(
            portrait_url="https://cdn.example.com/a.jpg"
        )
        first = _person_with_email(primary_contact=user)
        _person_with_email(primary_contact=user)
        other = factories.PersonFactory.create(primary_contact=user)
        other.emailaddresses.create(email="other@example.com", type="Work")
        third = factories.PersonFactory.create(primary_contact=user)
        third.emailaddresses.create(email="third@example.com", type="Work")
        NewsletterOutreach.objects.create(
            person=other,
            email="other@example.com",
            given_name="Hans",
            family_name="Muster",
            primary_contact=user,
            basecamp_todo_id=22,
        )
        rows = [
            {"data": {"email": "hans@example.com", "basecamp_todo_id": 11}},
            {"data": {"email": "hans@example.com", "basecamp_todo_id": 12}},
            {"data": {"email": "third@example.com", "basecamp_todo_id": 22}},
            {"data": {"email": "third@example.com", "basecamp_todo_id": 33}},
        ]
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rows.json"
        path.write_text(json.dumps(rows))
        stderr = io.StringIO()
        call_command(
            "import_make_newsletter_outreach",
            str(path),
            stdout=io.StringIO(),
            stderr=stderr,
        )
        self.assertEqual(
            sorted(
                NewsletterOutreach.objects.values_list(
                    "person", "email", "basecamp_todo_id"
                )
            ),
            sorted([
                (first.pk, "hans@example.com", 11),
                (other.pk, "other@example.com", 22),
                (third.pk, "third@example.com", 33),
            ]),
        )
        self.assertIn("22", stderr.getvalue())
