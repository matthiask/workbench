import datetime as dt
from decimal import Decimal

from django.conf import settings
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.logbook.models import Break, LoggedHours
from workbench.logbook.reporting import (
    classify_logging_delay,
    insufficient_breaks,
    logbook_stats,
    mean_logging_delay,
)
from workbench.tools.formats import Z1


class ReportingTest(TestCase):
    def test_report(self):
        """Smoke test the logging stats report"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        factories.LoggedHoursFactory.create()

        response = self.client.get("/report/logging/")
        self.assertContains(response, "Logging statistics")

    def test_stats(self):
        """_Very_ basic testing of logged hours statistics"""
        stats = logbook_stats([dt.date.today(), dt.date.today()])

        self.assertEqual(len(stats["users"]), 0)
        self.assertEqual(
            stats["logged_hours_stats"], {"count": 0, "sum": Z1, "avg": None}
        )

        factories.LoggedHoursFactory.create()
        factories.LoggedHoursFactory.create()

        stats = logbook_stats([dt.date.today(), dt.date.today()])

        self.assertEqual(len(stats["users"]), 2)
        self.assertEqual(
            stats["users"][0]["logged_hours_stats"],
            {"avg": Decimal(1), "count": 1, "sum": Decimal("1.0")},
        )

    def test_breaks_only_with_breaks_nag(self):
        """Insufficient breaks are only shown where breaks are nagged about"""
        factories.LoggedHoursFactory.create(hours=10)
        user = factories.UserFactory.create()
        self.client.force_login(user)
        date_range = [dt.date.today(), dt.date.today()]

        stats = logbook_stats(date_range)
        self.assertEqual(stats["insufficient_breaks"], {"days_count": 1, "of": 1})
        self.assertContains(
            self.client.get("/report/logging/"), "Days with insufficient breaks"
        )

        with override_settings(
            FEATURES=settings.FEATURES | {FEATURES.BREAKS_NAG: F.NEVER}
        ):
            stats = logbook_stats(date_range)
            self.assertIsNone(stats["users"][0]["insufficient_breaks"])
            self.assertEqual(stats["insufficient_breaks"], {"days_count": 0, "of": 0})
            self.assertNotContains(
                self.client.get("/report/logging/"), "Days with insufficient breaks"
            )

    def test_classify_logging_delay(self):
        """Logging delay classification"""
        self.assertEqual(classify_logging_delay(Decimal(4))[1], "success")
        self.assertEqual(classify_logging_delay(Decimal(10))[1], "light")
        self.assertEqual(classify_logging_delay(Decimal(40))[1], "caveat")

    @travel("2026-07-15 20:00+02:00")
    def test_local_days(self):
        """Breaks count on their local day, the logging delay is measured from
        noon in local time"""
        day = dt.date(2026, 7, 15)
        user = factories.UserFactory.create()
        hours = factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=day, hours=6
        )
        # Created at 20:00 local, eight hours after noon
        LoggedHours.objects.filter(pk=hours.pk).update(
            created_at=timezone.make_aware(dt.datetime(2026, 7, 15, 20, 0))
        )
        Break.objects.create(
            user=user,
            starts_at=timezone.make_aware(dt.datetime(2026, 7, 15, 0, 30)),
            ends_at=timezone.make_aware(dt.datetime(2026, 7, 15, 1, 30)),
        )

        self.assertEqual(insufficient_breaks([day, day])[user.id]["days_count"], 0)
        # More than 5.5 hours without break, like the law says
        other = factories.LoggedHoursFactory.create(rendered_on=day, hours=5.5)
        self.assertEqual(
            insufficient_breaks([day, day])[other.rendered_by_id]["days_count"], 0
        )
        self.assertAlmostEqual(mean_logging_delay([day, day])[user.id]["delay"], 8)
