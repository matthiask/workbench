import datetime as dt

from django.contrib.admin.models import CHANGE, LogEntry
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from workbench import factories
from workbench.audit.models import LoggedAction
from workbench.audit.tasks import KEPT, PRUNED, prune_audit
from workbench.notes.models import Note


class AuditTest(TestCase):
    def test_admin(self):
        """The audit trail cannot be changed through the Django admin"""
        # Generate some objects
        factories.ProjectFactory.create()

        user = factories.UserFactory.create(is_admin=True)
        self.client.force_login(user)

        user.planning_hours_per_day = 1
        user.save()

        response = self.client.get("/admin/audit/loggedaction/")
        self.assertNotContains(response, "add/")
        self.assertNotContains(response, "<select")
        self.assertContains(response, "INSERT")
        self.assertContains(response, "UPDATE")  # change

        response = self.client.get(
            f"/admin/audit/loggedaction/{LoggedAction.objects.all()[0].pk}/change/"
        )
        self.assertNotContains(response, 'type="text"')
        self.assertNotContains(response, "<select")
        self.assertNotContains(response, "<textarea")
        # print(response, response.content.decode("utf-8"))

    def test_timestamps(self):
        """Actions are logged with the time of their statement, not with the
        start of their transaction (e.g. a request or a management command)"""
        project = factories.ProjectFactory.create()
        project.title = "Changed"
        project.save()
        created, changed = (
            LoggedAction.objects
            .for_model(project)
            .with_data(id=project.id)
            .order_by("event_id")
        )
        self.assertLess(created.created_at, changed.created_at)

    def test_prune_audit(self):
        """Data like notes is pruned from the audit log after five years,
        users and the configuration stay; the admin's log is pruned after
        five years"""
        project = factories.ProjectFactory.create()
        Note.objects.create(
            content_object=project, created_by=project.owned_by, title="Note"
        )
        LoggedAction.objects.update(
            created_at=timezone.now() - dt.timedelta(days=6 * 366)
        )
        # The admin's log names people in its descriptions too
        old = LogEntry.objects.log_actions(
            user_id=project.owned_by.pk,
            queryset=[project],
            action_flag=CHANGE,
            single_object=True,
        )
        LogEntry.objects.filter(pk=old.pk).update(
            action_time=timezone.now() - dt.timedelta(days=6 * 366)
        )
        recent = LogEntry.objects.log_actions(
            user_id=project.owned_by.pk,
            queryset=[project],
            action_flag=CHANGE,
            single_object=True,
        )
        prune_audit()
        self.assertEqual(
            set(LoggedAction.objects.values_list("table_name", flat=True)),
            {"accounts_user"},
        )
        self.assertEqual(list(LogEntry.objects.all()), [recent])

    def test_all_audited_tables_are_pruned_or_kept(self):
        """New audited tables need an entry in prune_audit() (or KEPT)"""
        with connection.cursor() as cursor:
            cursor.execute(
                """
SELECT DISTINCT c.relname FROM pg_trigger t
JOIN pg_class c ON c.oid = t.tgrelid
WHERE t.tgname LIKE 'audit_trigger%%'
"""
            )
            audited = {row[0] for row in cursor}
        pruned = [table for tables in PRUNED.values() for table in tables]
        self.assertEqual(len(pruned), len(set(pruned)))
        self.assertEqual(audited, set(pruned) | set(KEPT))
