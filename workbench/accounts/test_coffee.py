import random
from collections import Counter
from unittest import mock

from django.core import mail
from django.core.mail import EmailMessage
from django.test import TestCase
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES
from workbench.accounts.tasks import (
    OLD_WISHES,
    WISHES,
    coffee_invites,
    random_wish,
)
from workbench.tools.testing import html_mail


class CoffeeTest(TestCase):
    @travel("2021-05-10")
    def test_coffee_invites(self):
        """Coffee invites"""

        # No participants
        factories.UserFactory.create()
        coffee_invites()
        self.assertEqual(len(mail.outbox), 0)

        factories.UserFactory.create()
        coffee_invites()
        self.assertEqual(len(mail.outbox), 0)

        # Only one participant :-(
        factories.UserFactory.create(_features=[FEATURES.COFFEE])
        coffee_invites()
        self.assertEqual(len(mail.outbox), 0)

        # One match!
        factories.UserFactory.create(_features=[FEATURES.COFFEE])
        coffee_invites()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("/accounts/update/", html_mail(mail.outbox[0]))

        # One match! (three participants)
        factories.UserFactory.create(_features=[FEATURES.COFFEE])
        coffee_invites()
        self.assertEqual(len(mail.outbox), 2)

        # Two matches (four active participants)
        factories.UserFactory.create(is_active=False, _features=[FEATURES.COFFEE])
        factories.UserFactory.create(_features=[FEATURES.COFFEE])
        coffee_invites()
        self.assertEqual(len(mail.outbox), 4)

        # No match (wrong week)
        with travel("2021-05-17"):
            coffee_invites()
            self.assertEqual(len(mail.outbox), 4)

    @travel("2021-05-10")
    def test_failing_mail(self):
        """A failing invitation doesn't keep the other groups from theirs,
        the task fails afterwards"""
        users = [
            factories.UserFactory.create(_features=[FEATURES.COFFEE]) for _ in range(4)
        ]
        send = EmailMessage.send
        failed = []

        def fail_first(message, *args, **kwargs):
            if not failed:
                failed.append(message.to)
                raise OSError("Connection refused")
            return send(message, *args, **kwargs)

        with (
            mock.patch.object(EmailMessage, "send", fail_first),
            self.assertRaises(OSError),
        ):
            coffee_invites()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(
            sorted([*failed[0], *mail.outbox[0].to]),
            sorted(user.email for user in users),
        )

    def test_every_other_week_across_years(self):
        """Invites go out every other Monday, also after years with 53 ISO
        weeks, the current schedule continues"""
        factories.UserFactory.create(_features=[FEATURES.COFFEE])
        factories.UserFactory.create(_features=[FEATURES.COFFEE])
        sent = []
        for day in [
            "2026-12-07",
            "2026-12-14",
            "2026-12-21",
            "2026-12-28",
            "2027-01-04",
            "2027-01-11",
        ]:
            with travel(day):
                coffee_invites()
            sent.append(len(mail.outbox))
        self.assertEqual(sent, [0, 1, 1, 2, 2, 3])

    def test_random_wish(self):
        """Wishes everyone has read many times appear less often"""
        random.seed(42)
        drawn = Counter(random_wish() for _ in range(5000))
        self.assertEqual(set(drawn), set(WISHES) | set(OLD_WISHES))
        self.assertLess(
            sum(drawn[wish] for wish in OLD_WISHES) / len(OLD_WISHES),
            sum(drawn[wish] for wish in WISHES) / len(WISHES) / 3,
        )
