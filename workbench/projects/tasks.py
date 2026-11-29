from collections import defaultdict

from authlib.email import render_to_mail
from django.conf import settings
from django.utils import timezone
from django.utils.translation import override

from workbench.accounts.models import ADMIN_FALLBACK_NOTE, User
from workbench.projects.models import Project
from workbench.reporting.project_budget_statistics import project_budget_statistics


def send_budget_alerts():
    """
    Notify project owners when the logged cost of a project reaches the
    threshold they configured on the project (the people with bookkeeping
    if the owner has left, else the admins, who are told why).

    The mail is sent once per threshold; setting a new threshold on the project
    arms the alert again.
    """
    projects = list(
        Project.objects.open().filter(
            budget_alert_at__isnull=False, budget_alert_sent_at__isnull=True
        )
    )
    if not projects:
        return

    statistics = project_budget_statistics(projects)["statistics"]
    reached = [s for s in statistics if s["logbook"] >= s["project"].budget_alert_at]
    if not reached:
        return

    # Alerts of owners who left go to the people with bookkeeping, like
    # their overdue invoices in "needs action"
    by_owner = defaultdict(list)
    via_admins = set()
    for stat in reached:
        owner = stat["project"].owned_by
        for user in User.objects.responsible(owner):
            by_owner[user].append(stat)
            if User.objects.via_admins(owner):
                via_admins.add(user)

    # Projects are marked as soon as all their recipients have been mailed:
    # a failing mail doesn't make the next run mail the others again
    recipients = defaultdict(set)
    for user, stats in by_owner.items():
        for stat in stats:
            recipients[stat["project"].id].add(user)

    error = None
    for user, stats in by_owner.items():
        try:
            # In the recipient's language
            with override(user.language):
                render_to_mail(
                    "projects/budget_alert_mail",
                    {
                        "user": user,
                        "stats": stats,
                        "admin_fallback_note": ADMIN_FALLBACK_NOTE
                        if user in via_admins
                        else "",
                        "WORKBENCH": settings.WORKBENCH,
                    },
                    to=[user.email],
                    reply_to=[user.email],
                ).send()
        except Exception as exc:  # noqa: BLE001
            # Mail the others, fail afterwards
            error = error or exc
            continue
        for stat in stats:
            project_id = stat["project"].id
            recipients[project_id].discard(user)
            if not recipients[project_id]:
                Project.objects.filter(id=project_id).update(
                    budget_alert_sent_at=timezone.now()
                )
    if error:
        raise error
