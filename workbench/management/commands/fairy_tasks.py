import logging

from django.conf import settings
from django.core.management import BaseCommand, CommandError
from django.db import connection
from django.utils.translation import activate

from workbench.accounts.anonymize import announce_anonymization, anonymize_users
from workbench.accounts.middleware import set_user_name
from workbench.accounts.tasks import (
    coffee_invites,
    prune_api_tokens,
    prune_idempotency_keys,
    work_anniversaries_notice,
)
from workbench.audit.tasks import prune_audit
from workbench.awt.changes import changes_by_others_mails
from workbench.awt.tasks import (
    annual_working_time_warnings_mails,
    clear_sickness_descriptions,
)
from workbench.cleanup import send_cleanup_mails
from workbench.contacts.tasks import archive_unused_contacts, send_newsletter_outreaches
from workbench.invoices.tasks import (
    create_recurring_invoices_and_notify,
    send_unsent_projected_invoices_reminders,
    tuesday_autodunning,
)
from workbench.notes.tasks import send_notes_digest
from workbench.planning.updates import changes_mails
from workbench.projects.closing import close_old_projects
from workbench.projects.tasks import send_budget_alerts
from workbench.reporting.tasks import create_accruals_for_last_month
from workbench.timer.tasks import prune_timestamps


logger = logging.getLogger(__name__)

# Key of the PostgreSQL advisory lock held while the fairy tasks run
FAIRY_TASKS_LOCK = 0xFA1A5C5

TASKS = [
    create_accruals_for_last_month,
    create_recurring_invoices_and_notify,
    coffee_invites,
    changes_mails,
    annual_working_time_warnings_mails,
    send_unsent_projected_invoices_reminders,
    send_budget_alerts,
    tuesday_autodunning,
    prune_audit,
    prune_api_tokens,
    prune_idempotency_keys,
    prune_timestamps,
    clear_sickness_descriptions,
    archive_unused_contacts,
    send_newsletter_outreaches,
    anonymize_users,
    announce_anonymization,
    work_anniversaries_notice,
    send_notes_digest,
    changes_by_others_mails,
    close_old_projects,
    send_cleanup_mails,
]


class Command(BaseCommand):
    help = "Fairy tasks"

    def handle(self, **options):
        # Runs mustn't overlap (e.g. started twice by cron, or by hand while
        # cron runs them), else mails are sent twice. The lock belongs to the
        # database session and is released when the process ends, also if it
        # crashes. A second run isn't a failure: nothing has been missed,
        # the running one does the work.
        if not self.lock():
            self.stderr.write("Fairy tasks are already running, nothing to do.")
            return
        try:
            self.run_tasks()
        finally:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [FAIRY_TASKS_LOCK])

    def lock(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", [FAIRY_TASKS_LOCK])
            return cursor.fetchone()[0]

    def reconnect(self):
        """Commands don't get a new database connection by themselves like
        requests do. The lock and the name for the audit log belong to the
        lost session."""
        if connection.is_usable():
            return
        connection.close()
        if not self.lock():
            # Most likely the server hasn't noticed yet that the old session
            # is gone; a second run at this moment is less likely
            logger.warning("Fairy tasks go on without their lock")
        set_user_name("Fairy tasks")

    def run_tasks(self):
        activate(settings.WORKBENCH.PDF_LANGUAGE)
        set_user_name("Fairy tasks")
        # Most tasks don't catch up on days they missed: a failing task (e.g.
        # a mail server error) doesn't keep the others from running
        failed = []
        for task in TASKS:
            # No transaction around tasks: what they did is kept (e.g.
            # invoices which have been mailed already), autocommit leaves no
            # broken transaction behind
            try:
                task()
            except Exception:
                logger.exception("Fairy task %s failed", task.__name__)
                failed.append(task.__name__)
                self.reconnect()
        if failed:
            raise CommandError(f"Failed fairy tasks: {', '.join(failed)}")
