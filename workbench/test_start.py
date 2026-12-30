import datetime as dt

from django.test import TestCase
from django.utils import timezone
from time_machine import travel

from workbench import factories
from workbench.tools.validation import monday
from workbench.views import OTHERS_HOURS_SHOWN, _birthdays


class StartTest(TestCase):
    def test_no_active_projects(self):
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get("/")
        self.assertContains(response, "No active projects")

    def test_others_hours(self):
        """The others' hours, the user's own are listed separately"""
        user = factories.UserFactory.create()
        other = factories.UserFactory.create()
        own = factories.LoggedHoursFactory.create(
            rendered_by=user, description="My own work"
        )
        for i in range(OTHERS_HOURS_SHOWN + 2):
            factories.LoggedHoursFactory.create(
                rendered_by=other,
                service=own.service,
                description=f"Their work {i}",
            )
        yesterday = factories.LoggedHoursFactory.create(rendered_by=other)
        yesterday.created_at -= dt.timedelta(days=1)
        yesterday.save()
        self.client.force_login(user)

        response = self.client.get("/")
        self.assertContains(response, "My own work", count=1)
        # Older entries show their date instead of the time
        self.assertContains(
            response, timezone.localtime(yesterday.created_at).strftime("%d.%m.")
        )
        self.assertContains(response, "wb-feed-row", count=OTHERS_HOURS_SHOWN + 3)
        self.assertContains(response, "Show 3 more")

    @travel("2026-12-07 08:00")
    def test_own_hours(self):
        """The user's own hours of today and of the last day before with
        hours, on Mondays Friday's"""
        user = factories.UserFactory.create()
        service = factories.ServiceFactory.create()
        for day, description in [
            (dt.date(2026, 12, 3), "Thursday's work"),
            (dt.date(2026, 12, 4), "Friday's work"),
            (dt.date(2026, 12, 7), "Monday's work"),
        ]:
            factories.LoggedHoursFactory.create(
                rendered_by=user,
                rendered_on=day,
                service=service,
                description=description,
            )
        self.client.force_login(user)

        response = self.client.get("/")
        self.assertContains(response, "Monday&#x27;s work")
        self.assertContains(response, "Friday&#x27;s work")
        self.assertNotContains(response, "Thursday&#x27;s work")
        self.assertContains(response, "wb-list-heading", count=2)

        # Nothing logged yet today
        with travel("2026-12-08 08:00"):
            self.client.force_login(user)
            response = self.client.get("/")
            self.assertContains(response, "Monday&#x27;s work")
            self.assertNotContains(response, "Friday&#x27;s work")

        # Not after more than a week
        with travel("2026-12-15 08:00"):
            self.client.force_login(user)
            response = self.client.get("/")
            self.assertContains(response, "No hours in the last seven days")

    @travel("2026-12-07 08:00")
    def test_own_hours_show_more(self):
        """Many hours show the latest ones first, days are complete in totals
        and have one heading each"""
        user = factories.UserFactory.create()
        service = factories.ServiceFactory.create()
        for day, count in [(dt.date(2026, 12, 7), 6), (dt.date(2026, 12, 4), 7)]:
            for _i in range(count):
                factories.LoggedHoursFactory.create(
                    rendered_by=user, rendered_on=day, service=service, hours=1
                )
        self.client.force_login(user)

        response = self.client.get("/")
        self.assertContains(response, "Show 3 more")
        self.assertContains(response, "wb-row wb-more", count=3)
        self.assertContains(response, "wb-list-heading", count=2)
        self.assertNotContains(response, "wb-list-heading wb-more")
        self.assertContains(response, "<span>6.0h</span>", html=True)
        self.assertContains(response, "<span>7.0h</span>", html=True)

        # The previous day's heading is hidden with its hours
        for _i in range(6):
            factories.LoggedHoursFactory.create(
                rendered_by=user,
                rendered_on=dt.date(2026, 12, 7),
                service=service,
                hours=1,
            )
        response = self.client.get("/")
        self.assertContains(response, "Show 9 more")
        self.assertContains(response, "wb-list-heading", count=2)
        self.assertContains(response, "wb-list-heading wb-more", count=1)

    def test_hours_rings_link(self):
        """The rings show today's and this week's hours, their link this week's"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get("/")
        self.assertContains(
            response, f"?rendered_by={user.pk}&amp;date_from={monday().isoformat()}"
        )

    @travel("2026-12-03 08:00")
    def test_birthdays(self):
        """Birthdays of the last six days and of the next two weeks, also
        for old dates of birth; recent ones first, then the next ones"""
        dates = {
            "ago6": dt.date(1940, 11, 27),
            "ago7": dt.date(2000, 11, 26),
            "today": dt.date(2000, 12, 3),
            "in1": dt.date(1990, 12, 4),
            "in15": dt.date(1940, 12, 18),
            "in16": dt.date(2000, 12, 19),
            "leap": dt.date(2000, 2, 29),
        }
        for key, date in dates.items():
            factories.PersonFactory.create(given_name=key, date_of_birth=date)
        self.assertEqual(
            [row["given_name"] for row in _birthdays()],
            ["ago6", "today", "in1", "in15"],
        )
