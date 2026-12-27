import datetime as dt
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.timezone import localtime
from django.utils.translation import deactivate_all
from time_machine import travel

from workbench import factories
from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.logbook.forms import DetectedTimestampForm
from workbench.logbook.models import Break
from workbench.timer.models import Timestamp
from workbench.timer.tasks import prune_timestamps
from workbench.tools.formats import local_date_format
from workbench.tools.forms import WarningsForm
from workbench.tools.testing import MODAL
from workbench.tools.validation import monday


class TimerTest(TestCase):
    def test_timer(self):
        """The timer view does not crash"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get("/timer/")
        self.assertContains(response, "data-current-user")
        # The timer reads the token from the cookie
        self.assertIn("csrftoken", response.cookies)


# Timestamps of a few minutes or hours ago are on the same day only after
# the first hours of the day
@travel("2026-11-27 12:00")
class TimestampsTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_days_far_away(self):
        """Days at the edges of the calendar are refused like elsewhere"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)
        for day in ["0001-01-01", "9999-12-31"]:
            with self.subTest(day=day):
                self.assertRedirects(
                    self.client.get(f"/timestamps/?day={day}"), "/timestamps/"
                )
                response = self.client.get(f"/api/timestamps/?day={day}")
                self.assertEqual(response.status_code, 422)
                # Ignored like other invalid weeks
                response = self.client.get(
                    f"{project.urls['creatework']}?weeks={day}", headers=MODAL
                )
                self.assertEqual(response.status_code, 200)

    @travel("2020-02-20T03:00:00+00:00")
    def test_timestamp(self):
        """Basic smoke test of timestamp creation and deletion"""
        self.client.force_login(factories.UserFactory.create())

        response = self.client.post("/create-timestamp/", {"type": "bla"})
        self.assertEqual(response.status_code, 400)

        response = self.client.post(
            "/create-timestamp/", {"type": "start", "notes": "blub"}
        )
        self.assertEqual(response.status_code, 201)

        t = Timestamp.objects.get()
        self.assertEqual(t.type, "start")
        self.assertEqual(t.notes, "blub")
        self.assertIn("blub", str(t))

        response = self.client.post(reverse("delete_timestamp", args=(t.pk,)))
        self.assertRedirects(response, "/timestamps/")

    def test_timestamp_auth(self):
        """The API supports different authorizations"""
        response = self.client.post("/create-timestamp/", {"type": "bla"})
        self.assertEqual(response.status_code, 400)

        response = self.client.post("/create-timestamp/", {"type": "start"})
        self.assertEqual(response.status_code, 400)

        user = factories.UserFactory.create()

        response = self.client.post(
            "/create-timestamp/", {"type": "start", "user": user.email}
        )
        self.assertEqual(response.status_code, 400)

        response = self.client.post(
            "/create-timestamp/", {"type": "start", "token": user.token}
        )
        self.assertEqual(response.status_code, 201)

        t = Timestamp.objects.get()
        self.assertEqual(t.user, user)

    def test_timestamp_cross_origin(self):
        """Controllers on other origins can read the response"""
        user = factories.UserFactory.create()
        response = self.client.post(
            "/create-timestamp/",
            {"type": "start", "token": user.token},
            headers={"origin": "https://example.com"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers["Access-Control-Allow-Origin"], "*")

        self.client.force_login(user)
        response = self.client.get(
            "/timestamps/", headers={"origin": "https://example.com"}
        )
        self.assertNotIn("Access-Control-Allow-Origin", response.headers)

    def test_create_timestamp_csrf(self):
        """The controller posts with the token and without CSRF token (it runs
        without a session elsewhere too), sessions need a CSRF token"""
        user = factories.UserFactory.create()
        client = Client(enforce_csrf_checks=True)
        response = client.post(
            "/create-timestamp/", {"type": "start", "token": user.token}
        )
        self.assertEqual(response.status_code, 201)

        client.force_login(user)
        response = client.post(
            "/api/timestamps/", {"type": "stop"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 403)
        response = client.post("/create-timestamp/", {"type": "stop"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Timestamp.objects.count(), 1)

        response = client.post(
            "/create-timestamp/", {"type": "stop", "token": user.token}
        )
        self.assertEqual(response.status_code, 201)

    def test_timestamps_of_inactive_users(self):
        """Tokens of users who left don't work anymore"""
        user = factories.UserFactory.create(is_active=False)
        response = self.client.post(
            "/create-timestamp/", {"type": "start", "token": user.token}
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Timestamp.objects.exists())

    def test_timestamp_token_of_another_user(self):
        """Timestamps aren't created for others: a token of someone else than
        the logged in user is rejected"""
        user = factories.UserFactory.create()
        other = factories.UserFactory.create()
        self.client.force_login(user)
        response = self.client.post(
            "/create-timestamp/", {"type": "start", "token": other.token}
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            "/create-timestamp/", {"type": "start", "token": "invalid"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Timestamp.objects.exists())

        # The own token and none at all work
        response = self.client.post(
            "/create-timestamp/", {"type": "start", "token": user.token}
        )
        self.assertEqual(response.status_code, 201)
        response = self.client.post("/create-timestamp/", {"type": "stop"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual({t.user for t in Timestamp.objects.all()}, {user})

    @travel("2026-11-27 12:00")
    def test_hours_of_others_not_linked(self):
        """A slice logged for someone else stays unlogged in the own
        timeline; hours moved to someone else lose their timestamp"""
        user = factories.UserFactory.create()
        other = factories.UserFactory.create()
        service = factories.ServiceFactory.create()
        self.client.force_login(user)
        t = user.timestamp_set.create(
            created_at=timezone.now() - dt.timedelta(minutes=30), type=Timestamp.STOP
        )

        def log(rendered_by):
            return self.client.post(
                service.project.urls["createhours"] + f"?timestamp={t.pk}",
                {
                    "modal-rendered_by": rendered_by.pk,
                    "modal-rendered_on": dt.date.today().isoformat(),
                    "modal-service": service.id,
                    "modal-hours": "0.5",
                    "modal-description": "Work",
                    WarningsForm.ignore_warnings_id: "hours-of-others maybe-duplicate",
                },
                headers=MODAL,
            )

        self.assertEqual(log(other).headers.get("HX-Refresh"), "true")
        t.refresh_from_db()
        self.assertIsNone(t.logged_hours)

        self.assertEqual(log(user).headers.get("HX-Refresh"), "true")
        t.refresh_from_db()
        hours = t.logged_hours
        response = self.client.post(
            hours.urls["update"],
            {
                "modal-rendered_by": other.pk,
                "modal-rendered_on": hours.rendered_on.isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.5",
                "modal-description": "Work",
                WarningsForm.ignore_warnings_id: "hours-of-others maybe-duplicate",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        t.refresh_from_db()
        self.assertIsNone(t.logged_hours)

    @travel("2026-11-27 12:00")
    def test_linked_timestamps_stay_linked(self):
        """Logging a timestamp's slice again (e.g. a stale page) doesn't take
        it away from the entry logged first"""
        user = factories.UserFactory.create()
        service = factories.ServiceFactory.create()
        self.client.force_login(user)
        t = user.timestamp_set.create(
            created_at=timezone.now() - dt.timedelta(minutes=30), type=Timestamp.STOP
        )
        for description in ["First", "Second"]:
            response = self.client.post(
                service.project.urls["createhours"] + f"?timestamp={t.pk}",
                {
                    "modal-rendered_by": user.pk,
                    "modal-rendered_on": dt.date.today().isoformat(),
                    "modal-service": service.id,
                    "modal-hours": "0.5",
                    "modal-description": description,
                    "modal-ignore_warnings": "on",
                },
                headers=MODAL,
            )
            self.assertEqual(response.headers.get("HX-Refresh"), "true")
        t.refresh_from_db()
        self.assertEqual(t.logged_hours.description, "First")

        # Neither as a break
        response = self.client.post(
            Break.urls["create"] + f"?timestamp={t.pk}",
            {
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": "11:00",
                "modal-ends_at": "11:30",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        t.refresh_from_db()
        self.assertIsNone(t.logged_break)

    @travel("2026-11-27 12:00")
    def test_deleting_break_keeps_timestamp(self):
        """Deleting a break keeps its timestamp (and its notes), like deleting
        hours"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        t = user.timestamp_set.create(
            created_at=timezone.now() - dt.timedelta(minutes=30),
            type=Timestamp.STOP,
            notes="Meeting",
        )
        response = self.client.post(
            Break.urls["create"] + f"?timestamp={t.pk}",
            {
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": "11:00",
                "modal-ends_at": "11:30",
                "modal-description": "",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        brk = Break.objects.get()
        response = self.client.post(brk.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        t.refresh_from_db()
        self.assertEqual((t.notes, t.logged_break), ("Meeting", None))

    def test_timestamp_with_time(self):
        """Specifying a time makes the endpoint use it instead of the current time"""
        user = factories.UserFactory.create()

        response = self.client.post(
            "/create-timestamp/",
            {"type": "start", "token": user.token, "time": "09:23"},
        )
        self.assertEqual(response.status_code, 201)

        t = Timestamp.objects.get()
        created_at = timezone.localtime(t.created_at)
        self.assertEqual(created_at.hour, 9)
        self.assertEqual(created_at.minute, 23)

    def test_timestamp_with_project(self):
        """The controller's endpoint matches projects like the API"""
        user = factories.UserFactory.create()
        project = factories.ProjectFactory.create(title="Forum relaunch")
        user.pinned_projects.add(project)

        response = self.client.post(
            "/create-timestamp/",
            {"type": "start", "token": user.token, "project": "forum"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Timestamp.objects.get().project, project)

        response = self.client.post(
            "/create-timestamp/",
            {"type": "start", "token": user.token, "project": "intranet"},
        )
        self.assertContains(response, "intranet", status_code=400)

    def test_timestamp_with_locked_project(self):
        """Projects closed too long ago are rejected, like in the API"""
        project = factories.ProjectFactory.create(closed_on=dt.date(2020, 1, 1))
        self.client.force_login(project.owned_by)

        response = self.client.post(
            "/create-timestamp/", {"type": "start", "project": str(project.pk)}
        )
        self.assertContains(response, "closed too long ago", status_code=400)
        self.assertFalse(Timestamp.objects.exists())

    def test_timestamps_scenario(self):
        """Test a scenario with a break in the middle"""
        today = localtime(timezone.now()).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        user = factories.UserFactory.create()

        # Insert STOPs at the beginning -- they should be skipped
        ts1 = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today - dt.timedelta(minutes=60)
        )
        ts2 = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today - dt.timedelta(minutes=80)
        )

        # t1 =  # unused
        user.timestamp_set.create(
            type=Timestamp.START,
            created_at=today,
            notes="Aaa",
        )
        t2 = user.timestamp_set.create(
            type=Timestamp.STOP,
            created_at=today + dt.timedelta(minutes=40),
            notes="Bbb",
        )
        t3 = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today + dt.timedelta(minutes=60)
        )
        t4 = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today + dt.timedelta(minutes=115)
        )
        t5 = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today + dt.timedelta(minutes=140)
        )
        t6 = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today + dt.timedelta(minutes=160)
        )

        slices = Timestamp.objects.slices(user)

        partial = [
            (
                slice.elapsed_hours,
                local_date_format(slice.get("starts_at"), fmt="H:i"),
                local_date_format(slice.get("ends_at"), fmt="H:i"),
                slice.get("timestamp_id"),
                slice["description"],
                slice.get("comment"),
            )
            for slice in slices
        ]

        self.assertEqual(
            partial,
            [
                (Decimal(0), "", "07:40", ts2.pk, "", None),
                (Decimal("0.4"), "07:40", "08:00", ts1.pk, "", None),
                (Decimal("1.0"), "08:00", "09:00", None, "", "<detected>"),
                (Decimal("0.7"), "09:00", "09:40", t2.pk, "Aaa; Bbb", None),
                (Decimal("0.4"), "09:40", "10:00", t3.pk, "", None),
                (Decimal("1.0"), "10:00", "10:55", t4.pk, "", None),
                (Decimal("0.5"), "10:55", "11:20", t5.pk, "", None),
                (Decimal("0.4"), "11:20", "11:40", t6.pk, "", None),
            ],
        )

    def test_hours_logged_on_another_day(self):
        """Hours logged on another day than the day they were rendered on are
        listed at the end, outside the timeline"""
        user = factories.UserFactory.create()
        today = localtime(timezone.now()).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        yesterday = today - dt.timedelta(days=1)
        stop = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=yesterday.replace(hour=17)
        )
        later = factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=yesterday.date(), hours=1
        )
        later.created_at = today
        later.save()

        slices = Timestamp.objects.slices(user, day=yesterday.date())
        self.assertEqual(
            [
                (
                    slice.get("timestamp_id"),
                    slice.get("logged_hours"),
                    slice.get("starts_at"),
                    slice.get("ends_at") and localtime(slice["ends_at"]).hour,
                )
                for slice in slices
            ],
            [(stop.pk, None, None, 17), (None, later, None, None)],
        )
        self.assertEqual(slices[-1].elapsed_hours, 1)

        # Hours logged in advance for today come last, the timeline keeps
        # running since the last timestamp
        user.timestamp_set.create(type=Timestamp.STOP, created_at=today)
        advance = factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=today.date(), hours=2
        )
        advance.created_at = yesterday
        advance.save()
        self.client.force_login(user)
        with travel(today + dt.timedelta(hours=1)):
            data = self.client.get("/api/timestamps/").json()
        self.assertEqual([slice["hours"] for slice in data["slices"]], ["0", "2.0"])
        self.assertEqual(dt.datetime.fromisoformat(data["running_since"]), today)

    def test_break_moved_to_another_day(self):
        """A timestamp linked to a break moved to another day is listed at
        the end, the break's times don't affect the day's timeline"""
        user = factories.UserFactory.create()
        today = localtime(timezone.now()).replace(
            hour=12, minute=0, second=0, microsecond=0
        )
        yesterday = today - dt.timedelta(days=1)
        first = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today.replace(hour=10)
        )
        brk = factories.BreakFactory.create(
            user=user,
            starts_at=yesterday.replace(hour=12),
            ends_at=yesterday.replace(hour=13),
        )
        linked = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today.replace(hour=13), logged_break=brk
        )
        later = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today.replace(hour=14)
        )

        slices = Timestamp.objects.slices(user, day=today.date())
        self.assertEqual(
            [(s.get("timestamp_id"), s.elapsed_hours) for s in slices],
            [(first.pk, 0), (later.pk, 4), (linked.pk, 1)],
        )
        self.assertIsNone(slices[-1].get("starts_at"))

        # Yesterday shows the break in its timeline
        [slice] = Timestamp.objects.slices(user, day=yesterday.date())
        self.assertEqual(slice["logged_break"], brk)
        self.assertEqual(slice["starts_at"], brk.starts_at)

    def test_hours_of_the_previous_evening_after_midnight(self):
        """Hours logged after midnight for the previous evening are listed
        at the end, the next morning's first STOP doesn't start at their
        timestamp"""
        user = factories.UserFactory.create()
        today = localtime(timezone.now()).replace(
            hour=0, minute=30, second=0, microsecond=0
        )
        hours = factories.LoggedHoursFactory.create(
            rendered_by=user,
            rendered_on=today.date() - dt.timedelta(days=1),
            hours=1,
        )
        night = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today, logged_hours=hours
        )
        morning = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today.replace(hour=9)
        )

        slices = Timestamp.objects.slices(user, day=today.date())
        self.assertEqual(
            [s.get("timestamp_id") for s in slices], [morning.pk, night.pk]
        )
        self.assertIsNone(slices[0].get("starts_at"))
        self.assertEqual(slices[0].elapsed_hours, 0)

    def test_start_of_hours_logged_for_the_evening_before(self):
        """The START of work after midnight logged for the evening before
        belongs to it, it doesn't start the next morning's first slice"""
        user = factories.UserFactory.create()
        today = localtime(timezone.now()).replace(
            hour=0, minute=10, second=0, microsecond=0
        )
        hours = factories.LoggedHoursFactory.create(
            rendered_by=user,
            rendered_on=today.date() - dt.timedelta(days=1),
            hours=1,
        )
        user.timestamp_set.create(type=Timestamp.START, created_at=today)
        night = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today.replace(hour=1), logged_hours=hours
        )
        morning = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today.replace(hour=9)
        )

        slices = Timestamp.objects.slices(user, day=today.date())
        self.assertEqual(
            [s.get("timestamp_id") for s in slices], [morning.pk, night.pk]
        )
        self.assertIsNone(slices[0].get("starts_at"))
        self.assertEqual(slices[0].elapsed_hours, 0)

    def test_day_total_without_hours_moved_to_another_day(self):
        """A timestamp linked to hours moved to another day shows on both
        days, but the hours only count on the day they were rendered on"""
        user = factories.UserFactory.create()
        now = localtime(timezone.now()).replace(
            hour=10, minute=0, second=0, microsecond=0
        )
        yesterday = (now - dt.timedelta(days=1)).date()
        hours = factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=yesterday, hours=3
        )
        user.timestamp_set.create(
            type=Timestamp.STOP, created_at=now, logged_hours=hours
        )
        self.client.force_login(user)
        with travel(now + dt.timedelta(hours=1)):
            today = self.client.get("/api/timestamps/").json()
            before = self.client.get(f"/api/timestamps/?day={yesterday}").json()
            page = self.client.get("/timestamps/")
        self.assertEqual(today["logged_hours"], "0.0")
        self.assertEqual(before["logged_hours"], "3.0")
        self.assertEqual(page.context["hours"], 0)

    def test_split_timestamp(self):
        """Unassigned timestamp slices can be split into decimal hour parts"""
        today = localtime(timezone.now()).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        user = factories.UserFactory.create()
        self.client.force_login(user)

        user.timestamp_set.create(type=Timestamp.START, created_at=today)
        stop = user.timestamp_set.create(
            type=Timestamp.STOP,
            created_at=today + dt.timedelta(minutes=40),
            notes="Work",
        )

        slices = Timestamp.objects.slices(user)
        self.assertEqual(slices[0].elapsed_hours, Decimal("0.7"))
        self.assertEqual(
            slices[0].split_url, reverse("split_timestamp", args=(stop.pk,))
        )

        response = self.client.post(
            reverse("split_timestamp", args=(stop.pk,)),
            {"parts": 3},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        slices = Timestamp.objects.slices(user)
        self.assertEqual(
            [slice.elapsed_hours for slice in slices],
            [
                Decimal("0.2"),
                Decimal("0.2"),
                Decimal("0.3"),
            ],
        )
        self.assertEqual(
            [local_date_format(slice.get("ends_at"), fmt="H:i") for slice in slices],
            ["09:12", "09:24", "09:40"],
        )

    def test_split_start_timestamp(self):
        """The slice of a START followed by another START splits into parts
        with the START's notes"""
        today = localtime(timezone.now()).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        user = factories.UserFactory.create()
        self.client.force_login(user)
        start = user.timestamp_set.create(
            type=Timestamp.START, created_at=today, notes="Mails"
        )
        user.timestamp_set.create(
            type=Timestamp.START, created_at=today + dt.timedelta(hours=1)
        )

        response = self.client.post(
            reverse("split_timestamp", args=(start.pk,)),
            {"parts": 2},
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")
        slices = Timestamp.objects.slices(user)
        self.assertEqual(
            [(str(slice["description"]), slice.elapsed_hours) for slice in slices[:2]],
            [("Mails", Decimal("0.5")), ("Mails", Decimal("0.5"))],
        )

    def test_split_timestamp_with_hours_in_notes(self):
        """Slices whose notes state the hours aren't split"""
        today = localtime(timezone.now()).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        user = factories.UserFactory.create()
        self.client.force_login(user)
        user.timestamp_set.create(type=Timestamp.STOP, created_at=today)
        stop = user.timestamp_set.create(
            type=Timestamp.STOP,
            created_at=today + dt.timedelta(minutes=30),
            notes="2h Workshop",
        )

        self.assertIsNone(Timestamp.objects.slices(user)[1].split_url)
        response = self.client.post(
            reverse("split_timestamp", args=(stop.pk,)),
            {"parts": 2},
            headers=MODAL,
        )
        self.assertContains(response, "This timestamp cannot be split.")
        self.assertEqual(user.timestamp_set.count(), 2)

    def test_split_timestamp_keeps_the_project(self):
        """All parts keep the project and the service"""
        today = localtime(timezone.now()).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        service = factories.ServiceFactory.create()
        user = factories.UserFactory.create()
        self.client.force_login(user)
        user.timestamp_set.create(
            type=Timestamp.START,
            created_at=today,
            project=service.project,
            service=service,
        )
        stop = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=today + dt.timedelta(minutes=60)
        )

        self.client.post(
            reverse("split_timestamp", args=(stop.pk,)),
            {"parts": 3},
            headers=MODAL,
        )
        slices = Timestamp.objects.slices(user)
        self.assertEqual(
            [(slice["project"], slice["service"]) for slice in slices],
            [(service.project, service)] * 3,
        )

    def test_split_timestamp_rejects_associated_log(self):
        """Timestamps which are already linked to hours cannot be split"""
        hours = factories.LoggedHoursFactory.create()
        user = hours.rendered_by
        self.client.force_login(user)
        timestamp = user.timestamp_set.create(
            type=Timestamp.STOP,
            logged_hours=hours,
        )

        response = self.client.post(
            reverse("split_timestamp", args=(timestamp.pk,)),
            {"parts": 2},
            headers=MODAL,
        )
        self.assertEqual(response.status_code, 404)

    @travel("2026-11-27 12:00")  # Timestamps an hour ago are on the same day
    @travel("2026-12-09 12:00")
    def test_hours_logged_later_starting_earlier(self):
        """Hours logged after a START which began before it (e.g. logged
        through the API for the previous task) don't swallow the START"""
        nine = localtime(timezone.now()).replace(hour=9, minute=0)
        user = factories.UserFactory.create()
        user.timestamp_set.create(type=Timestamp.START, created_at=nine, notes="A")
        user.timestamp_set.create(
            type=Timestamp.START, created_at=nine + dt.timedelta(hours=1), notes="B"
        )
        factories.LoggedHoursFactory.create(
            rendered_by=user,
            rendered_on=nine.date(),
            created_at=nine + dt.timedelta(hours=1, minutes=1),
            hours=1,
        )
        stop = user.timestamp_set.create(
            type=Timestamp.STOP, created_at=nine + dt.timedelta(hours=2), notes="done"
        )

        slices = Timestamp.objects.slices(user)
        self.assertEqual(slices[-1]["timestamp_id"], stop.pk)
        self.assertEqual(str(slices[-1]["description"]), "B; done")

    def test_latest_logbook_entry(self):
        """Timestamps are automatically created for logged hours"""
        now = timezone.now()
        user = factories.UserFactory.create()

        self.assertEqual(Timestamp.objects.slices(user), [])

        user.timestamp_set.create(
            type=Timestamp.START, created_at=now - dt.timedelta(minutes=60)
        )
        l1 = factories.LoggedHoursFactory.create(
            rendered_by=user,
            created_at=now - dt.timedelta(minutes=10),
            description="ABC",
            hours=Decimal("0.2"),  # It was only ten minutes
        )
        user.timestamp_set.create(type=Timestamp.STOP, created_at=now)

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 3)
        # 50 minutes - 2 * 0.1h = 38 minutes ==> 0.7h
        self.assertEqual(slices[0].elapsed_hours, Decimal("0.7"))
        self.assertEqual(slices[1].elapsed_hours, Decimal("0.2"))
        self.assertEqual(slices[2].elapsed_hours, Decimal("0.2"))

        self.assertFalse(slices[0].has_associated_log)
        self.assertTrue(slices[1].has_associated_log)
        self.assertFalse(slices[2].has_associated_log)

        self.assertEqual(l1, slices[1]["description"])

    def test_view(self):
        """The timestamps view does not crash"""
        user = factories.UserFactory.create()
        user.timestamp_set.create(
            type=Timestamp.START, created_at=timezone.now() - dt.timedelta(seconds=9)
        )

        factories.LoggedHoursFactory.create(rendered_by=user)
        factories.BreakFactory.create(user=user)

        self.client.force_login(user)
        response = self.client.get("/timestamps/")
        self.assertContains(response, "timestamps")

    def test_create_timestamp_in_list(self):
        """Today's list creates timestamps, at a time or now"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        self.assertContains(self.client.get("/timestamps/"), "data-create-timestamp")

        response = self.client.post(
            "/timestamps/", {"type": "stop", "time": "09:23", "notes": "Mails"}
        )
        self.assertRedirects(response, "/timestamps/")
        t = Timestamp.objects.get()
        self.assertEqual(
            (t.user, t.type, t.notes, localtime(t.created_at).strftime("%H:%M")),
            (user, Timestamp.STOP, "Mails", "09:23"),
        )

        response = self.client.post("/timestamps/", {"type": "start"})
        self.assertRedirects(response, "/timestamps/")
        self.assertEqual(Timestamp.objects.count(), 2)

        response = self.client.post("/timestamps/", {"type": "start", "time": "25:00"})
        self.assertRedirects(response, "/timestamps/")
        self.assertEqual(Timestamp.objects.count(), 2)

        # Past days only list them
        response = self.client.get("/timestamps/", {"day": "2020-02-19"})
        self.assertNotContains(response, "data-create-timestamp")

    @travel("2020-02-20T03:00:00+00:00")
    def test_today_link_on_past_timestamps_view(self):
        user = factories.UserFactory.create()
        self.client.force_login(user)

        response = self.client.get("/timestamps/", {"day": "2020-02-19"})
        self.assertContains(response, "data-today-link")
        self.assertContains(response, "Today")

        response = self.client.get("/timestamps/")
        self.assertNotContains(response, "data-today-link")

    def test_controller(self):
        """The timestamps controller does not crash"""
        response = self.client.get("/timestamps-controller/")
        self.assertContains(response, "Timestamps")

    @travel("2026-12-08 10:00 +0100")
    def test_latest_created_at(self):
        """User.latest_created_at takes logged hours AND timestamps into account,
        also those later today"""
        user = factories.UserFactory.create()
        self.assertEqual(user.latest_created_at, None)

        t = user.timestamp_set.create(
            created_at=timezone.now() - dt.timedelta(seconds=99), type=Timestamp.STOP
        )
        user = User.objects.get(id=user.id)
        self.assertEqual(user.latest_created_at, t.created_at)

        h = factories.LoggedHoursFactory.create(rendered_by=user)
        user = User.objects.get(id=user.id)
        self.assertEqual(user.latest_created_at, h.created_at)

        t = user.timestamp_set.create(
            created_at=timezone.now() + dt.timedelta(seconds=99), type=Timestamp.STOP
        )
        user = User.objects.get(id=user.id)
        self.assertEqual(user.latest_created_at, t.created_at)

        h = factories.LoggedHoursFactory.create(
            rendered_by=user, created_at=timezone.now() + dt.timedelta(seconds=300)
        )
        user = User.objects.get(id=user.id)
        self.assertEqual(user.latest_created_at, h.created_at)

        # After assigning the logged_hours relation latest_created_at should
        # be back to Timestamp.created_at
        t.logged_hours = h
        t.save()

        user = User.objects.get(id=user.id)
        self.assertEqual(user.latest_created_at, t.created_at)

    def test_service_moved_to_another_project(self):
        """Timestamps of a service which moved to another project log the
        hours on its new project"""
        service = factories.ServiceFactory.create()
        user = service.project.owned_by
        user.timestamp_set.create(
            created_at=timezone.now() - dt.timedelta(seconds=99),
            type=Timestamp.STOP,
            project=service.project,
            service=service,
        )
        service.project = factories.ProjectFactory.create()
        service.save()

        [slice] = Timestamp.objects.slices(user)
        self.assertTrue(
            slice.hours_create_url.startswith(service.project.urls["createhours"])
        )
        self.assertIn(f"service={service.pk}", slice.hours_create_url)

    def test_link_timestamps(self):
        """Linking logged hours to timestamps"""
        service = factories.ServiceFactory.create()
        user = service.project.owned_by
        self.client.force_login(user)

        t = user.timestamp_set.create(
            created_at=timezone.now() - dt.timedelta(seconds=99), type=Timestamp.STOP
        )

        slices = Timestamp.objects.slices(user)
        self.assertIn(f"timestamp={t.pk}", slices[0].hours_create_url)
        self.assertIn(f"timestamp={t.pk}", slices[0].break_create_url)

        response = self.client.post(
            service.project.urls["createhours"] + f"?timestamp={t.pk}",
            {
                "modal-rendered_by": user.pk,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.2",
                "modal-description": "Test",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        t.refresh_from_db()
        self.assertEqual(t.logged_hours.description, "Test")

        # Timestamp belongs to someone else; shouldn't crash.
        t = factories.UserFactory.create().timestamp_set.create(type=Timestamp.STOP)
        response = self.client.post(
            service.project.urls["createhours"] + f"?timestamp={t.pk}",
            {
                "modal-rendered_by": user.pk,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-service": service.id,
                "modal-hours": "0.2",
                "modal-description": "Test 2",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        t.refresh_from_db()
        self.assertEqual(t.logged_hours, None)

    def test_post_split(self):
        """Backwards compatibility: Type "split" still works"""
        self.client.force_login(factories.UserFactory.create())

        response = self.client.post("/create-timestamp/", {"type": "split"})
        self.assertEqual(response.status_code, 201)

        t = Timestamp.objects.get()
        self.assertEqual(t.type, "stop")

    def test_gap_between_hours_and_start(self):
        """A slice is automatically generated if there is a gap between a
        log/stop and a start"""
        hours = factories.LoggedHoursFactory.create(
            created_at=timezone.now() - dt.timedelta(minutes=33),
        )
        user = hours.rendered_by
        user.timestamp_set.create(type=Timestamp.START, notes="Mittag")

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 3)
        self.assertEqual(slices[1]["comment"], "<detected>")

    @travel("2026-11-27 12:00")  # Timestamps an hour ago are on the same day
    def test_gap_between_logbook_entries(self):
        """A slice is automatically generated if the gap between subsequent
        logbook entries if there is a gap in-between"""
        user = factories.UserFactory.create()

        # The second entry ends now and spans one hour, which leaves a gap of
        # 1.95 hours, rounded up to 2.0. A gap of exactly two hours would
        # become 2.1 as soon as creating the second entry takes any time.
        factories.LoggedHoursFactory.create(
            rendered_by=user,
            created_at=timezone.now() - dt.timedelta(hours=3, minutes=-3),
        )
        factories.LoggedHoursFactory.create(rendered_by=user)

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 3)
        self.assertEqual(slices[1].elapsed_hours, Decimal(2))

    def test_start_break(self):
        """Start a break, log the break -- further logbook entries should use
        the end of the break as reference time"""
        user = factories.UserFactory.create()

        t = user.timestamp_set.create(
            type=Timestamp.START, created_at=timezone.now() - dt.timedelta(seconds=901)
        )
        t.logged_break = factories.BreakFactory.create(
            user=user, starts_at=t.created_at, ends_at=timezone.now()
        )
        t.save()

        self.assertEqual(len(Timestamp.objects.slices(user)), 1)
        self.assertEqual(user.latest_created_at, t.logged_break.ends_at)

    @travel("2026-11-27 12:00")  # Timestamps an hour ago are on the same day
    def test_hours_autocreate_timestamp_from_detected(self):
        """The buttons for <detected> gaps lead to a form which fills the gap
        instead of appending new slices"""
        user = factories.UserFactory.create()

        factories.LoggedHoursFactory.create(
            rendered_by=user, created_at=timezone.now() - dt.timedelta(seconds=10799)
        )
        hours = factories.LoggedHoursFactory.create(rendered_by=user)

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 3)
        self.assertEqual(slices[1].elapsed_hours, Decimal(2))

        self.assertFalse(slices[1].has_associated_log)
        self.assertIn("detected_ends_at", slices[1].hours_create_url)

        self.client.force_login(user)
        response = self.client.post(
            "{}?{}".format(
                hours.service.project.urls["createhours"],
                slices[1].hours_create_url.split("?")[1],
            ),
            {
                "modal-rendered_by": user.pk,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-service": hours.service_id,
                "modal-hours": "2",
                "modal-description": "Test",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 3)  # Still 3

        t = Timestamp.objects.get()
        self.assertEqual(slices[1]["timestamp_id"], t.id)

    @travel("2021-04-26 18:00")  # Make three hours stay within the same day
    def test_break_autocreate_timestamp_from_detected(self):
        """The buttons for <detected> gaps lead to a form which fills the gap
        instead of appending new slices"""
        user = factories.UserFactory.create()

        # The second entry ends now and spans one hour, which leaves a gap of
        # 1.95 hours, rounded up to 2.0. A gap of exactly two hours would
        # become 2.1 as soon as creating the second entry takes any time.
        factories.LoggedHoursFactory.create(
            rendered_by=user,
            created_at=timezone.now() - dt.timedelta(hours=3, minutes=-3),
        )
        factories.LoggedHoursFactory.create(rendered_by=user)

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 3)
        self.assertEqual(slices[1].elapsed_hours, Decimal(2))

        self.assertFalse(slices[1].has_associated_log)
        self.assertIn("detected_ends_at", slices[1].break_create_url)

        self.client.force_login(user)
        response = self.client.post(
            slices[1].break_create_url,
            {
                "modal-user": user.pk,
                "modal-day": dt.date.today().isoformat(),
                "modal-starts_at": localtime(slices[1]["starts_at"]).time().isoformat(),
                "modal-ends_at": localtime(slices[1]["ends_at"]).time().isoformat(),
                "modal-description": "Test",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 3)  # Still 3

        t = Timestamp.objects.get()
        self.assertEqual(slices[1]["timestamp_id"], t.id)

    def test_detected_timestamp_form(self):
        """Test various inputs to the DetectedTimestampForm"""

        self.assertFalse(DetectedTimestampForm({}).is_valid())
        self.assertFalse(DetectedTimestampForm({"detected_ends_at": ""}).is_valid())
        self.assertFalse(
            DetectedTimestampForm({"detected_ends_at": "2010-21-01"}).is_valid()
        )
        # Well-formed, but there's no such day
        self.assertFalse(
            DetectedTimestampForm({
                "detected_ends_at": "2026-02-30T12:00:00Z"
            }).is_valid()
        )
        self.assertTrue(
            DetectedTimestampForm({
                "detected_ends_at": "2010-01-01 15:30+02:00"
            }).is_valid()
        )

    def test_start_with_log(self):
        """Test the behavior of a START timestamp with logged hours"""
        user = factories.UserFactory.create()

        # Create a START 15 minutes ago and a logged hours entry spanning 12 of
        # those 15 minutes
        user.timestamp_set.create(
            type=Timestamp.START,
            created_at=timezone.now() - dt.timedelta(seconds=900),
            logged_hours=factories.LoggedHoursFactory.create(
                hours=Decimal("0.2"),
                created_at=timezone.now() + dt.timedelta(seconds=3600),  # Not now
            ),
        )

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 1)

        # 12 * 60 = 720
        # 900 - 720 ~= 180
        seconds = (timezone.now() - slices[0]["ends_at"]).total_seconds()
        self.assertTrue(175 < seconds < 185)

        # Those three minutes should also be visible here (despite the
        # timestamp created_at value)
        seconds = (timezone.now() - user.latest_created_at).total_seconds()
        self.assertTrue(seconds < 185)

    def test_start_stop_log(self):
        """A start and a stop with a log and still only one slice"""
        user = factories.UserFactory.create()
        t1 = user.timestamp_set.create(
            type=Timestamp.START,
            created_at=timezone.now() - dt.timedelta(seconds=900),
        )
        t2 = user.timestamp_set.create(type=Timestamp.STOP)

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 1)
        self.assertNotEqual(slices[0]["timestamp_id"], t1.pk)
        self.assertEqual(slices[0]["timestamp_id"], t2.pk)
        self.assertEqual(slices[0].elapsed_hours, Decimal("0.3"))

        t2.logged_hours = factories.LoggedHoursFactory.create(
            hours=Decimal("0.3"), rendered_by=user
        )
        t2.save()

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 1)
        self.assertEqual(slices[0]["timestamp_id"], t2.pk)

    @travel("2020-02-20T12:00:00+01:00")  # A Thursday
    def test_unlogged_timestamps_warning(self):
        """STARTs of slices logged through their STOP aren't unlogged"""
        user = factories.UserFactory.create()
        monday = timezone.make_aware(dt.datetime(2020, 2, 17, 8))
        for hour in range(9):
            user.timestamp_set.create(
                type=Timestamp.START, created_at=monday + dt.timedelta(hours=hour)
            )
            user.timestamp_set.create(
                type=Timestamp.STOP,
                created_at=monday + dt.timedelta(hours=hour, minutes=30),
                logged_hours=factories.LoggedHoursFactory.create(
                    rendered_by=user, rendered_on=monday.date(), hours=Decimal("0.5")
                ),
            )
        with self.assertNumQueries(3):  # Not per day
            self.assertIsNone(user.unlogged_timestamps_warning(request=None))

        # Unlogged slices are still counted
        for hour in range(9):
            user.timestamp_set.create(
                type=Timestamp.STOP,
                created_at=monday + dt.timedelta(days=1, hours=hour),
            )
        self.assertIn("9 unlogged", user.unlogged_timestamps_warning(request=None))

    @travel("2027-01-02T12:00:00+01:00")  # A Saturday
    def test_unlogged_timestamps_warning_past_year(self):
        """Timestamps of the past year only count for people who may still
        log them"""
        user = factories.UserFactory.create()
        for hour in range(20):
            user.timestamp_set.create(
                type=Timestamp.STOP,
                created_at=timezone.make_aware(dt.datetime(2026, 12, 31, hour)),
            )
        self.assertIsNone(user.unlogged_timestamps_warning(request=None))
        user = User.objects.get(pk=user.pk)
        user._features.append(FEATURES.LATE_LOGGING)
        self.assertIn("20 unlogged", user.unlogged_timestamps_warning(request=None))

    def test_elapsed_none_with_only_start(self):
        """A bare START makes one slice with no elapsed time at all"""
        user = factories.UserFactory.create()
        user.timestamp_set.create(
            type=Timestamp.START, created_at=timezone.now() - dt.timedelta(seconds=900)
        )

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 1)
        self.assertEqual(slices[0].elapsed_hours, None)

    def test_edge_cases(self):
        """Edge cases for the elapsed_hours calculation"""
        user = factories.UserFactory.create()
        now = timezone.now()
        user.timestamp_set.create(
            type=Timestamp.STOP, created_at=now - dt.timedelta(seconds=720)
        )
        user.timestamp_set.create(type=Timestamp.STOP, created_at=now)
        user.timestamp_set.create(type=Timestamp.STOP, created_at=now)

        slices = Timestamp.objects.slices(user)
        self.assertEqual(len(slices), 3)
        self.assertEqual(slices[0].elapsed_hours, Decimal("0.0"))
        self.assertEqual(slices[1].elapsed_hours, Decimal("0.2"))  # 720sec = 0.2
        self.assertEqual(slices[2].elapsed_hours, Decimal("0.1"))  # 0sec = 0.1


class PruneTimestampsTest(TestCase):
    def test_prune_timestamps(self):
        """Timestamps are deleted after a year, also those of logged hours"""
        hours = factories.LoggedHoursFactory.create()
        now = timezone.now()
        old = Timestamp.objects.create(
            user=hours.rendered_by,
            type=Timestamp.STOP,
            created_at=now - dt.timedelta(days=367),
            logged_hours=hours,
        )
        recent = Timestamp.objects.create(
            user=hours.rendered_by,
            type=Timestamp.STOP,
            created_at=now - dt.timedelta(days=365),
        )

        prune_timestamps()

        self.assertQuerySetEqual(Timestamp.objects.all(), [recent])
        self.assertFalse(Timestamp.objects.filter(pk=old.pk).exists())
        hours.refresh_from_db()  # The logged hours stay

    def test_future_week(self):
        """Days of later weeks show that week's hours, not this week's"""
        user = factories.UserFactory.create()
        next_week = monday() + dt.timedelta(days=7)
        factories.LoggedHoursFactory.create(
            rendered_by=user, rendered_on=next_week, hours=Decimal("3.5")
        )
        factories.LoggedHoursFactory.create(rendered_by=user, hours=1)
        self.client.force_login(user)
        response = self.client.get(f"/timestamps/?day={next_week.isoformat()}")
        self.assertFalse(response.context["is_this_week"])
        self.assertEqual(response.context["weekly_hours"], Decimal("3.5"))
