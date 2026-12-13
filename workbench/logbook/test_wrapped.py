import datetime as dt
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from time_machine import travel

from workbench import factories
from workbench.logbook import wrapped
from workbench.projects.models import InternalType, Project
from workbench.services.models import ServiceType


class WrappedTest(TestCase):
    @patch.object(wrapped, "ON_DASHBOARD", new=True)
    def test_years(self):
        """The current year from November on, offered from December 10 to
        January 10"""
        self.assertEqual(wrapped.default_year(dt.date(2026, 10, 31)), 2025)
        self.assertEqual(wrapped.default_year(dt.date(2026, 11, 1)), 2026)
        self.assertEqual(wrapped.offered_year(dt.date(2026, 12, 9)), None)
        self.assertEqual(wrapped.offered_year(dt.date(2026, 12, 10)), 2026)
        self.assertEqual(wrapped.offered_year(dt.date(2027, 1, 10)), 2026)
        self.assertEqual(wrapped.offered_year(dt.date(2027, 1, 11)), None)

    def test_words(self):
        """Short words, numbers and stop words don't count"""
        self.assertEqual(
            wrapped.words("Review mit Hans, 2 Mails und das Go-live (Seite 12)"),
            ["review", "hans", "mails", "go-live", "seite"],
        )

    def test_longest_streak(self):
        """Weekends don't break streaks, gaps on weekdays do"""
        days = [
            dt.date(2026, 3, 5),  # Thursday
            dt.date(2026, 3, 6),
            dt.date(2026, 3, 9),  # Monday
            dt.date(2026, 3, 10),
            dt.date(2026, 3, 12),  # Wednesday missing
            dt.date(2026, 3, 14),  # Saturday
        ]
        self.assertEqual(wrapped.longest_streak(days), 4)
        self.assertEqual(wrapped.longest_streak([]), 0)

    def test_personal(self):
        """Internal projects aren't the customers, the loyal project or what
        makes a buddy"""
        user = factories.UserFactory.create()
        buddy = factories.UserFactory.create()
        project = factories.ProjectFactory.create()
        internal = factories.ProjectFactory.create(
            type=Project.INTERNAL,
            internal_type=InternalType.objects.create(name="Outreach", percentage=10),
        )
        ServiceType.objects.create(title="Programmierung & IT", hourly_rate=150)
        service = factories.ServiceFactory.create(
            project=project, effort_type="Programmierung", effort_rate=150
        )
        internal_service = factories.ServiceFactory.create(project=internal)

        for day in [dt.date(2026, 3, 2), dt.date(2026, 3, 9)]:
            factories.LoggedHoursFactory.create(
                rendered_by=user,
                rendered_on=day,
                service=service,
                hours=2,
                description="Konzept und Review",
            )
        for day in [dt.date(2026, 3, 3), dt.date(2026, 3, 10), dt.date(2026, 3, 17)]:
            factories.LoggedHoursFactory.create(
                rendered_by=user,
                rendered_on=day,
                service=internal_service,
                hours=Decimal("0.5"),
                description="Review",
            )
        factories.LoggedHoursFactory.create(
            rendered_by=buddy, rendered_on=dt.date(2026, 5, 1), service=service
        )
        # Logging more on the internal project doesn't make a buddy
        colleague = factories.UserFactory.create()
        for _i in range(3):
            factories.LoggedHoursFactory.create(
                rendered_by=colleague,
                rendered_on=dt.date(2026, 5, 1),
                service=internal_service,
                hours=Decimal("0.0"),
            )
        # Another year
        factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=dt.date(2025, 12, 31), service=service
        )
        factories.AbsenceFactory.create(
            user=user, starts_on=dt.date(2026, 7, 6), days=5
        )
        factories.AbsenceFactory.create(
            user=user, starts_on=dt.date(2026, 2, 2), days=2, reason="sickness"
        )

        stats = wrapped.personal(user, 2026)
        self.assertEqual(stats["count"], 5)
        self.assertEqual(stats["hours"], Decimal("5.5"))
        self.assertEqual(stats["customers"], [project.customer.name])
        self.assertEqual(stats["words"][0], "review")
        self.assertEqual(stats["loyal_project"], {"project": project, "weeks": 2})
        self.assertEqual(stats["longest_day"], dt.date(2026, 3, 9))
        self.assertEqual(stats["streak"], 2)
        self.assertEqual(stats["repeated"], ("Review", 3))
        self.assertEqual(stats["vacation_days"], 5)
        self.assertEqual(stats["buddy"], buddy)
        self.assertEqual(stats["first"]["rendered_on"], dt.date(2026, 3, 2))
        # Older effort types match the service type they begin
        self.assertEqual(stats["roles"], ["Programmierung & IT"])
        # The only internal type is the catch-all
        self.assertIsNone(stats["internal"])
        # Too few days for a calm day
        self.assertIsNone(stats["calm_weekday"])

        self.assertIsNone(wrapped.personal(user, 2024))

        team = wrapped.team(2026)
        self.assertEqual(team["hours"], Decimal("6.5"))
        self.assertEqual(team["people"], 3)

        sayings = wrapped.sayings(stats, 2026, seed="x")
        self.assertEqual(sayings, wrapped.sayings(stats, 2026, seed="x"))
        first_name = buddy.get_full_name().split()[0]
        self.assertTrue(any(first_name in s for s in sayings), sayings)

        # Buddies without name are left out of the sayings
        stats["buddy"]._full_name = ""
        self.assertTrue(wrapped.sayings(stats, 2026, seed="x"))

    def test_internal(self):
        """The internal type where someone went furthest beyond the average,
        without the catch-all with the most hours company-wide"""
        user, other = factories.UserFactory.create_batch(2)
        services = {
            name: factories.ServiceFactory.create(
                project__type=Project.INTERNAL,
                project__internal_type=InternalType.objects.create(
                    name=name, percentage=5
                ),
            )
            for name in ["Diverses", "Outreach", "Controlling"]
        }

        def log(by, name, hours):
            factories.LoggedHoursFactory.create(
                rendered_by=by,
                rendered_on=dt.date(2026, 5, 4),
                service=services[name],
                hours=hours,
            )

        log(other, "Diverses", 100)
        log(other, "Outreach", 50)
        log(user, "Diverses", 20)
        log(user, "Outreach", 10)
        # Less than 8 hours don't count
        log(user, "Controlling", 7)
        self.assertIsNone(wrapped.personal(user, 2026)["internal"])

        log(user, "Controlling", 3)
        internal = wrapped.personal(user, 2026)["internal"]
        self.assertEqual(internal["name"], "Controlling")
        self.assertEqual(internal["emoji"], "📊")
        # 10 of 40 hours, and 10 of 190 hours of everyone
        self.assertAlmostEqual(float(internal["factor"]), 4.75)

        # Internal types of projects which aren't internal don't count
        factories.LoggedHoursFactory.create(
            rendered_by=user,
            rendered_on=dt.date(2026, 5, 4),
            service=factories.ServiceFactory.create(
                project__type=Project.ORDER,
                project__internal_type=InternalType.objects.create(
                    name="Weiterbildung", percentage=5
                ),
            ),
            hours=20,
        )
        self.assertEqual(
            wrapped.personal(user, 2026)["internal"]["name"], "Controlling"
        )

    def test_service_type(self):
        """Effort types without service type (flat rates) are left out"""
        titles = {
            "beratung": "Beratung",
            "design, illustration": "Design, Illustration",
        }
        self.assertEqual(wrapped.service_type("Beratung", titles), "Beratung")
        self.assertEqual(wrapped.service_type("Design", titles), "Design, Illustration")
        self.assertIsNone(wrapped.service_type("Pauschalsatz", titles))
        self.assertIsNone(wrapped.service_type("", titles))

    def test_weekdays(self):
        """The day with the most entries per day is the most chopped-up, the
        one with the fewest the calmest"""
        user = factories.UserFactory.create()
        for week in range(5):
            monday = dt.date(2026, 3, 2) + dt.timedelta(days=7 * week)
            for weekday, count in [(0, 3), (1, 1), (2, 2)]:
                factories.LoggedHoursFactory.create_batch(
                    count,
                    rendered_by=user,
                    rendered_on=monday + dt.timedelta(days=weekday),
                )
        stats = wrapped.personal(user, 2026)
        self.assertEqual(stats["chopped_weekday"], "Monday")
        self.assertEqual(stats["calm_weekday"], "Tuesday")
        self.assertEqual(stats["weekend"], 0)

    def test_words_without_customers(self):
        """Customer names aren't favorite words, the sayings would repeat
        them"""
        user = factories.UserFactory.create()
        service = factories.ServiceFactory.create(
            project=factories.ProjectFactory.create(
                customer=factories.OrganizationFactory.create(name="Beispiel AG")
            )
        )
        for description in ["Beispiel Konzept", "Beispiel Konzept", "Beispiel"]:
            factories.LoggedHoursFactory.create(
                rendered_by=user,
                rendered_on=dt.date(2026, 4, 1),
                service=service,
                description=description,
            )
        self.assertEqual(wrapped.personal(user, 2026)["words"], ["konzept"])
        self.assertEqual(wrapped.team(2026)["words"], ["konzept"])

    def test_animal(self):
        """People logging late in the evening are owls"""
        user = factories.UserFactory.create()
        evening = timezone.make_aware(dt.datetime(2026, 4, 1, 21, 30))
        factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=dt.date(2026, 4, 1), created_at=evening
        )
        self.assertEqual(wrapped.personal(user, 2026)["animal"]["key"], "owl")

    def test_view(self):
        """Everyone sees their own year, the dashboard links it in December"""
        hours = factories.LoggedHoursFactory.create(rendered_on=dt.date(2026, 6, 1))
        self.client.force_login(hours.rendered_by)

        response = self.client.get("/logbook/wrapped/2026/")
        self.assertContains(response, "data-wrapped")
        self.assertContains(response, "Workbench Wrapped")

        response = self.client.get("/logbook/wrapped/2025/")
        self.assertNotContains(response, "data-wrapped")
        self.assertContains(response, "logged anything in 2025")
        self.assertEqual(self.client.get("/logbook/wrapped/10000/").status_code, 404)

        with travel("2026-12-11 12:00"):
            self.assertContains(self.client.get("/"), "/logbook/wrapped/2026/")
            with patch.object(wrapped, "ON_DASHBOARD", new=False):
                self.assertNotContains(self.client.get("/"), "/logbook/wrapped/")
            self.assertContains(self.client.get("/logbook/wrapped/"), "data-wrapped")
        with travel("2026-11-11 12:00"):
            self.assertNotContains(self.client.get("/"), "/logbook/wrapped/")
