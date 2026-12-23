import datetime as dt
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.logbook.models import Break
from workbench.timer.models import Timestamp
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL, check_code, messages
from workbench.tools.validation import in_days, logbook_lock


def c(day, time):
    return timezone.make_aware(dt.datetime.combine(day, time))


class BreaksTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_days_are_shown(self):
        """The list has a heading per day, the detail dialog shows the day"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        for day in [16, 17]:
            starts_at = timezone.make_aware(dt.datetime(2026, 11, day, 12))
            pause = Break.objects.create(
                user=user,
                starts_at=starts_at,
                ends_at=starts_at + dt.timedelta(minutes=30),
            )
        response = self.client.get("/logbook/breaks/")
        self.assertContains(response, "16.11.2026")
        self.assertContains(response, "17.11.2026")
        response = self.client.get(pause.urls["detail"], headers={"HX-Modal": "true"})
        self.assertContains(response, "17.11.2026")

    def test_list(self):
        """Filter form smoke test"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        brk = Break.objects.create(
            user=factories.UserFactory.create(),
            starts_at=c(dt.date.today(), dt.time(12, 0)),
            ends_at=c(dt.date.today(), dt.time(13, 0)),
        )

        code = check_code(self, "/logbook/breaks/")
        code("")
        code("user=-1")
        code(f"user={user.pk}")
        code("export=xlsx")

        response = self.client.get(brk.urls["detail"])
        self.assertContains(response, str(brk))

    def test_valid_break(self):
        """Model validation of a valid break raises no exceptions"""
        brk = Break(
            user=factories.UserFactory.create(),
            starts_at=c(dt.date.today(), dt.time(12, 0)),
            ends_at=c(dt.date.today(), dt.time(13, 0)),
        )
        brk.full_clean()
        self.assertEqual(brk.timedelta.total_seconds(), 3600)

    def test_break_validation(self):
        """Model validation of an invalid break fails"""
        with self.assertRaises(ValidationError) as cm:
            Break(
                user=factories.UserFactory.create(),
                starts_at=c(dt.date.today(), dt.time(12, 0)),
                ends_at=c(dt.date.today(), dt.time(11, 0)),
            ).full_clean()

        self.assertEqual(
            list(cm.exception),
            [("ends_at", ["Breaks should end later than they begin."])],
        )

        with self.assertRaises(ValidationError) as cm:
            Break(
                user=factories.UserFactory.create(),
                starts_at=c(dt.date(2020, 1, 1), dt.time(12, 0)),
                ends_at=c(dt.date.today(), dt.time(11, 0)),
            ).full_clean()

        self.assertEqual(
            list(cm.exception),
            [("ends_at", ["Breaks must start and end on the same day."])],
        )

    def test_timedelta_across_dst(self):
        """Breaks across the switch to summer time last as long as they
        did, also before they're loaded from the database"""
        day = dt.date(2027, 3, 28)
        instance = Break(
            starts_at=c(day, dt.time(1, 30)), ends_at=c(day, dt.time(3, 30))
        )
        self.assertEqual(instance.timedelta, dt.timedelta(hours=1))

    @travel("2020-01-02 12:00")
    def test_break_form_initial(self):
        """Fields are initialized as expected"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get(Break.urls["create"])
        self.assertContains(response, 'value="2020-01-02"')

        response = self.client.get(Break.urls["create"] + "?day=2020-01-01")
        self.assertContains(response, 'value="2020-01-01"')
        self.assertNotContains(response, 'value="2020-01-02"')

        response = self.client.get(Break.urls["create"] + "?starts_at=09:00:00")
        self.assertContains(response, 'value="09:00:00"')

        user.timestamp_set.create(
            created_at=timezone.now() - dt.timedelta(days=1), type=Timestamp.STOP
        )

        response = self.client.get(Break.urls["create"])
        self.assertContains(response, 'value="2020-01-02"')
        self.assertNotContains(response, 'value="2020-01-01"')

    @travel("2020-01-02 12:34:56", tick=False)
    def test_break_form_initial_end_in_minutes(self):
        """The proposed end is the current time in minutes, like the start"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get(Break.urls["create"])
        self.assertContains(response, 'name="modal-ends_at" value="12:34"')

    @travel("2020-01-02 12:00")
    def test_break_after_midnight(self):
        """Breaks after midnight stay on their day when changed"""
        user = factories.UserFactory.create()
        brk = Break.objects.create(
            user=user,
            starts_at=c(dt.date(2020, 1, 2), dt.time(0, 30)),
            ends_at=c(dt.date(2020, 1, 2), dt.time(0, 45)),
        )
        self.client.force_login(user)

        response = self.client.patch(
            f"/api/logbook/breaks/{brk.pk}/",
            {"description": "Snack"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        brk.refresh_from_db()
        self.assertEqual(brk.starts_at, c(dt.date(2020, 1, 2), dt.time(0, 30)))

    def test_break_from_timestamps(self):
        """The breaks form URL contains expected values when using timestamps"""
        user = factories.UserFactory.create()
        now = timezone.localtime(timezone.now()).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        user.timestamp_set.create(type=Timestamp.STOP, created_at=now)
        user.timestamp_set.create(
            type=Timestamp.STOP, created_at=now - dt.timedelta(seconds=900)
        )

        self.client.force_login(user)

        response = self.client.get("/timestamps/")
        self.assertContains(response, "starts_at=08%3A45%3A00")
        self.assertContains(response, "ends_at=09%3A00%3A00")

    def test_day_validation(self):
        """Some day values are not allowed"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.post(
            Break.urls["create"],
            {
                "modal-day": "",
                "modal-starts_at": "12:00",
                "modal-ends_at": "12:45",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertContains(response, "This field is required.")

        response = self.client.post(
            Break.urls["create"],
            {
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": "12:00",
                "modal-ends_at": "12",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertContains(response, "Enter a valid time.")

        response = self.client.post(
            Break.urls["create"],
            {
                "modal-day": "2010-01-01",
                "modal-starts_at": "12:00",
                "modal-ends_at": "12:45",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertContains(response, "Breaks have to be logged promptly.")

        response = self.client.post(
            Break.urls["create"],
            {
                "modal-day": "2999-01-01",
                "modal-starts_at": "12:00",
                "modal-ends_at": "12:45",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertContains(response, "That&#x27;s too far in the future.")

        response = self.client.post(
            Break.urls["create"],
            {
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": "12:00",
                "modal-ends_at": "12:45",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_ends_before_it_starts(self):
        """Breaks have to end later than they begin, also in the form"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.post(
            Break.urls["create"],
            {
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": "13:00",
                "modal-ends_at": "12:00",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertContains(response, "Breaks should end later than they begin.")
        self.assertFalse(Break.objects.exists())

    def test_break_form_save_assigns_timestamp(self):
        """Creating a break from the timestamps button sets the logged_break attr"""
        user = factories.UserFactory.create()
        t = user.timestamp_set.create(type=Timestamp.STOP)

        self.client.force_login(user)

        response = self.client.post(
            Break.urls["create"] + f"?timestamp={t.pk}",
            {
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": "12:00",
                "modal-ends_at": "12:45",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        brk = user.breaks.get()
        t.refresh_from_db()

        self.assertEqual(t.logged_break, brk)
        self.assertEqual(t.type, Timestamp.STOP)  # Type hasn't changed
        self.assertEqual(Timestamp.objects.count(), 1)

        t2 = user.timestamp_set.create(type=Timestamp.STOP)
        response = self.client.post(
            brk.urls["update"] + f"?timestamp={t2.pk}",
            {
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": "12:00",
                "modal-ends_at": "12:45",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        t2.refresh_from_db()
        self.assertIsNone(t2.logged_break)  # No reassignment

    def test_update_delete_forbidden(self):
        """Updating and deleting of others' breaks is not allowed"""
        brk = Break.objects.create(
            user=factories.UserFactory.create(),
            starts_at=c(dt.date.today(), dt.time(12, 0)),
            ends_at=c(dt.date.today(), dt.time(13, 0)),
        )

        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get(brk.urls["update"], headers=MODAL)
        self.assertContains(response, "Cannot modify breaks of other users.")

        response = self.client.get(brk.urls["delete"], headers=MODAL)
        self.assertContains(response, "Cannot modify breaks of other users.")

    def test_old_break_not_moved_to_today(self):
        """Old breaks can't be changed by moving them to a recent day"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        day = logbook_lock() - dt.timedelta(days=21)
        brk = Break.objects.create(
            user=user,
            starts_at=c(day, dt.time(12, 0)),
            ends_at=c(day, dt.time(13, 0)),
        )
        response = self.client.post(
            brk.urls["update"],
            {
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": "00:10",
                "modal-ends_at": "00:20",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertContains(response, "Cannot change old breaks.")
        brk.refresh_from_db()
        self.assertEqual(timezone.localtime(brk.starts_at).date(), day)

    @travel("2025-01-02 12:00")
    def test_previous_week_across_the_year_end(self):
        """Breaks of the previous week may be logged in early January too,
        the year end only locks hours"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.post(
            Break.urls["create"],
            {
                "modal-day": "2024-12-23",
                "modal-starts_at": "12:00",
                "modal-ends_at": "12:45",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    @travel("2020-01-02 12:00")
    def test_change_break_after_midnight(self):
        """Breaks shortly after midnight (the previous day in UTC) can be
        changed"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        day = dt.date(2020, 1, 2)
        brk = Break.objects.create(
            user=user,
            starts_at=c(day, dt.time(0, 30)),
            ends_at=c(day, dt.time(1, 30)),
        )
        brk.refresh_from_db()  # UTC
        brk.full_clean()

        response = self.client.post(
            brk.urls["update"],
            {
                "modal-day": day.isoformat(),
                "modal-starts_at": "00:30",
                "modal-ends_at": "01:30",
                "modal-description": "Snack",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_delete_old_break(self):
        """Old breaks can't be deleted, like they can't be logged or changed"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        day = logbook_lock() - dt.timedelta(days=8)
        brk = Break.objects.create(
            user=user,
            starts_at=c(day, dt.time(12, 0)),
            ends_at=c(day, dt.time(13, 0)),
        )
        response = self.client.post(brk.urls["delete"], headers=MODAL)
        self.assertEqual(messages(response), ["Cannot delete old breaks."])
        self.assertTrue(Break.objects.filter(pk=brk.pk).exists())

        day = logbook_lock() - dt.timedelta(days=7)
        brk = Break.objects.create(
            user=user,
            starts_at=c(day, dt.time(12, 0)),
            ends_at=c(day, dt.time(13, 0)),
        )
        response = self.client.post(brk.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_duplicate_break(self):
        """Posting the same break twice (e.g. the timer's save and auto-save
        racing) warns"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        data = {
            "modal-day": dt.date.today().isoformat(),
            "modal-starts_at": "12:00",
            "modal-ends_at": "12:30",
        }
        headers = MODAL
        # Others' breaks aren't duplicates
        Break.objects.create(
            user=factories.UserFactory.create(),
            starts_at=c(dt.date.today(), dt.time(12, 0)),
            ends_at=c(dt.date.today(), dt.time(12, 30)),
        )

        response = self.client.post(Break.urls["create"], data, headers=headers)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        response = self.client.post(
            Break.urls["create"],
            {**data, "modal-description": "Lunch"},
            headers=headers,
        )
        self.assertContains(response, "This seems to be a duplicate.")

        response = self.client.post(
            Break.urls["create"],
            {**data, WarningsForm.ignore_warnings_id: "maybe-duplicate"},
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        self.assertEqual(Break.objects.filter(user=user).count(), 2)

        # Changing a break doesn't find itself
        brk = Break.objects.filter(user=user).first()
        response = self.client.post(
            brk.urls["update"],
            {**data, "modal-description": "Lunch", "modal-ends_at": "12:45"},
            headers=headers,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    def test_break_warning(self):
        """Various places show a take-a-break warning if too much work and no break"""
        service = factories.ServiceFactory.create()
        user = service.project.owned_by
        self.client.force_login(user)

        factories.LoggedHoursFactory.create(rendered_by=user, hours=5)
        Break.objects.create(
            user=user,
            starts_at=c(dt.date.today(), dt.time(12, 0)),
            ends_at=c(dt.date.today(), dt.time(12, 5)),
        )

        data = {
            "modal-rendered_by": user.id,
            "modal-rendered_on": dt.date.today().isoformat(),
            "modal-service": service.id,
            "modal-hours": "2.0",
            "modal-description": "Test",
        }

        with override_settings(FEATURES={FEATURES.BREAKS_NAG: F.ALWAYS}):
            response = self.client.post(
                service.project.urls["createhours"],
                data,
                headers=MODAL,
            )
            self.assertContains(response, "You should take")

            self.assertIsNotNone(user.take_a_break_warning(add=10))
            self.assertIsNotNone(user.take_a_break_warning(add=3))
            self.assertIsNotNone(user.take_a_break_warning(add=1))
            self.assertIsNone(user.take_a_break_warning(add=0))
            # More than 5.5 hours, like the law says
            self.assertIsNone(user.take_a_break_warning(add=Decimal("0.5")))

            self.assertIsNone(user.take_a_break_warning(add=1, day=in_days(-1)))

            response = self.client.post(
                service.project.urls["createhours"],
                {**data, WarningsForm.ignore_warnings_id: "take-a-break"},
                headers=MODAL,
            )
            self.assertEqual(response.headers.get("HX-Refresh"), "true")

            # Not when logging hours for someone else, it's their break
            other = factories.UserFactory.create()
            self.client.force_login(other)
            response = self.client.post(
                service.project.urls["createhours"],
                {**data, "modal-hours": "2.5"},
                headers=MODAL,
            )
            self.assertNotContains(response, "You should take")
            self.assertEqual(response.headers.get("HX-Refresh"), "true")
            self.client.force_login(user)

        with override_settings(FEATURES={FEATURES.BREAKS_NAG: F.NEVER}):
            # With BREAKS_NAG=F.NEVER, everything just works
            response = self.client.post(
                service.project.urls["createhours"],
                {**data, "modal-hours": "3.0"},  # No duplicate
                headers=MODAL,
            )
            self.assertEqual(response.headers.get("HX-Refresh"), "true")

        # Now the message also appears by default
        with override_settings(FEATURES={FEATURES.BREAKS_NAG: F.ALWAYS}):
            response = self.client.get("/")
            self.assertContains(response, "You should take")
