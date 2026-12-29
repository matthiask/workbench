import datetime as dt
from collections import defaultdict

from django.conf import settings
from django.utils.translation import override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import ADMIN_FALLBACK_NOTE, User
from workbench.credit_control.models import CreditEntry
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.invoices.utils import next_valid_day
from workbench.reporting.key_data import unsent_projected_invoices
from workbench.reporting.squeeze import third_party_costs_components
from workbench.reporting.utils import sum_by
from workbench.tools.formats import Z2, local_date_format
from workbench.tools.mails import render_mail


def _update_totals():
    """The stored totals of running recurring invoices follow the current tax
    rate, those which ended before a change keep theirs"""
    for ri in RecurringInvoice.objects.open():
        total = ri.total
        ri._calculate_total()
        if ri.total != total:
            RecurringInvoice.objects.filter(pk=ri.pk).update(total=ri.total)


def create_recurring_invoices_and_notify():
    _update_totals()
    by_owner = defaultdict(list)
    via_admins = set()
    error = None
    for ri in RecurringInvoice.objects.renewal_candidates():
        try:
            invoices = ri.create_invoices()
        except Exception as exc:  # noqa: BLE001
            # Create the others, fail afterwards (each period is saved on
            # its own, the next run continues with the pending ones); the
            # periods created before the failure are notified
            error = error or exc
            invoices = getattr(exc, "invoices", [])
        for invoice in invoices:
            # Invoices of owners who left go to the people with bookkeeping
            for user in User.objects.responsible(invoice.owned_by):
                by_owner[user].append((ri, invoice))
                if User.objects.via_admins(invoice.owned_by):
                    via_admins.add(user)

    for owner, invoices in by_owner.items():
        try:
            _notify_owner(owner, invoices, via_admins=via_admins)
        except Exception as exc:  # noqa: BLE001
            # Mail the others, fail afterwards: their invoices exist already
            error = error or exc
    if error:
        raise error


def _notify_owner(owner, invoices, *, via_admins):
    render_mail(
        "invoices/recurring_invoices_mail",
        {
            "rows": [
                {
                    "recurring_invoice": ri,
                    "invoice": invoice,
                    "customer": invoice.contact.name_with_organization
                    if invoice.contact
                    else invoice.customer,
                    # Only set for recurring invoices which send
                    # automatically
                    "sending": getattr(invoice, "sending", ""),
                }
                for (ri, invoice) in invoices
            ],
            "admin_fallback_note": ADMIN_FALLBACK_NOTE if owner in via_admins else "",
        },
        to=[owner.email],
        cc=settings.RECURRING_INVOICES_CC,
        reply_to=[
            owner.email,
            *(
                email
                for email in settings.RECURRING_INVOICES_CC
                if email != owner.email
            ),
        ],
    ).send()


def send_unsent_projected_invoices_reminders():
    today = dt.date.today()
    next_month = next_valid_day(today.year, today.month, 99)
    if (next_month - today).days != 3:  # third-last day of month
        return

    # Invoices dated up to the month end fulfil the month's projections,
    # the figures of the mail use the same cutoff
    end_of_month = next_month - dt.timedelta(days=1)
    upi = list(unsent_projected_invoices(next_month, invoiced_until=end_of_month))
    project_ids = [project["project"].id for project in upi]
    invoiced = sum_by(
        Invoice.objects.invoiced().filter(
            project__in=project_ids, invoiced_on__lte=end_of_month
        ),
        key="project",
    )
    invoiced_costs, logged_costs = third_party_costs_components(
        project_ids, until=end_of_month, planned=True
    )
    eom = local_date_format(end_of_month)
    by_user = defaultdict(list)
    via_admins = set()

    for project in upi:
        # Projects of owners who left go to the people with bookkeeping
        owner = project["project"].owned_by
        for user in User.objects.responsible(owner):
            by_user[user].append(project)
            if User.objects.via_admins(owner):
                via_admins.add(user)

    # Replies go to the people responsible for productivity
    managers = [
        user for user in User.objects.active() if user.features[FEATURES.PRODUCTIVITY]
    ]

    error = None
    for user, projects in by_user.items():
        rows = [
            {
                "project": project["project"],
                "projected_total": project["projected_total"],
                "projected": sum(
                    (
                        pi.gross_margin
                        for pi in project["projected"]
                        if pi.invoiced_on < next_month
                    ),
                    Z2,
                ),
                "invoiced": invoiced[project["project"].id],
                # The larger of both, like the gross margin
                "costs": max(
                    invoiced_costs[project["project"].id],
                    logged_costs[project["project"].id],
                ),
                "invoiced_costs": invoiced_costs[project["project"].id],
                "logged_costs": logged_costs[project["project"].id],
                "gross_margin": project["gross_margin"],
                "unsent": project["unsent"],
            }
            for project in projects
        ]
        try:
            # In the recipient's language
            with override(user.language):
                render_mail(
                    "invoices/unsent_projected_invoices_mail",
                    {
                        "user": user,
                        "rows": rows,
                        "eom": eom,
                        "admin_fallback_note": ADMIN_FALLBACK_NOTE
                        if user in via_admins
                        else "",
                    },
                    to=[user.email],
                    reply_to=[manager.email for manager in managers if manager != user]
                    or [user.email],
                ).send()
        except Exception as exc:  # noqa: BLE001
            # Mail the others, fail afterwards
            error = error or exc
    if error:
        raise error


def autodunning():
    managers = [
        user.email
        for user in User.objects.active()
        if user.features[FEATURES.AUTODUNNING]
    ]
    if not managers:
        return

    today = dt.date.today()
    try:
        # Mistyped dates may be in the future
        latest = (
            CreditEntry.objects
            .filter(value_date__lte=today)
            .latest("value_date")
            .value_date
        )
    except CreditEntry.DoesNotExist:
        latest = dt.date.min

    # Payments of the last three weekdays, weekends have none
    weekdays_since = sum(
        (latest + dt.timedelta(days=i)).weekday() < 5
        for i in range(1, min((today - latest).days, 30) + 1)
    )
    context = {"outdated": weekdays_since > 3, "contacts": [], "managers": managers}
    if not context["outdated"]:
        invoices = (
            Invoice.objects
            .autodunning()
            .select_related("customer", "contact__organization", "owned_by", "project")
            .order_by("customer", "contact")
        )
        # What the reminder asks for: all overdue invoices of the contact, also
        # those reminded recently
        totals = defaultdict(lambda: Z2)
        for customer_id, contact_id, total in Invoice.objects.overdue().values_list(
            "customer", "contact", "total"
        ):
            totals[customer_id, contact_id] += total
        context["contacts"] = [
            {
                # The contact may have moved to another organization since
                "customer": customer,
                "contact": contact,
                "total": totals[customer.pk, contact.pk if contact else None],
            }
            # Invoices lose their contact when the person is deleted
            for customer, contact in dict.fromkeys(
                (invoice.customer, invoice.contact) for invoice in invoices
            )
        ]
        # Some of the invoices may have been paid already
        context["pending_payments"] = CreditEntry.objects.pending().count()
        context["cc"] = list({
            invoice.owned_by.email for invoice in invoices if invoice.owned_by.is_active
        })
    render_mail(
        "invoices/autodunning_mail",
        context,
        to=managers,
        cc=context.get("cc", []),
        reply_to=managers,
    ).send()


def tuesday_autodunning():
    today = dt.date.today()
    if today.weekday() != 1:
        return
    autodunning()
