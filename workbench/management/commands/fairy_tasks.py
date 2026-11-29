import logging

from django.conf import settings
from django.core.management import BaseCommand, CommandError
from django.utils.translation import activate

from workbench.accounts.middleware import set_user_name
from workbench.accounts.tasks import (
    coffee_invites,
    nobody_with_bookkeeping_notice,
    prune_api_tokens,
    work_anniversaries_notice,
)
from workbench.audit.tasks import prune_audit
from workbench.awt.changes import changes_by_others_mails
from workbench.awt.tasks import (
    annual_working_time_warnings_mails,
    clear_sickness_descriptions,
)
from workbench.contacts.tasks import archive_unused_contacts
from workbench.invoices.tasks import (
    create_recurring_invoices_and_notify,
    send_unsent_projected_invoices_reminders,
    tuesday_autodunning,
)
from workbench.notes.tasks import send_notes_digest
from workbench.planning.updates import changes_mails
from workbench.projects.tasks import send_budget_alerts
from workbench.reporting.tasks import create_accruals_for_last_month


logger = logging.getLogger(__name__)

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
    clear_sickness_descriptions,
    archive_unused_contacts,
    work_anniversaries_notice,
    nobody_with_bookkeeping_notice,
    send_notes_digest,
    changes_by_others_mails,
]


class Command(BaseCommand):
    help = "Fairy tasks"

    def handle(self, **options):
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
        if failed:
            raise CommandError(f"Failed fairy tasks: {', '.join(failed)}")
