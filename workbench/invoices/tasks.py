import datetime as dt
from collections import defaultdict

from authlib.email import render_to_mail
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils.translation import gettext as _, override

from workbench.accounts.features import FEATURES
from workbench.accounts.models import ADMIN_FALLBACK_NOTE, User
from workbench.credit_control.models import CreditEntry
from workbench.invoices.models import Invoice, RecurringInvoice
from workbench.invoices.utils import next_valid_day
from workbench.reporting.key_data import unsent_projected_invoices
from workbench.reporting.squeeze import third_party_costs_components
from workbench.reporting.utils import sum_by
from workbench.tools.formats import Z2, currency, local_date_format


TEMPLATE = """\
{base_url}{recurring_url} ==>
{customer}
{invoiced_on}
{invoice}
{total}
{base_url}{invoice_url}
{sending}
"""


def create_recurring_invoices_and_notify():
    by_owner = defaultdict(list)
    via_admins = set()
    for ri in RecurringInvoice.objects.renewal_candidates():
        for invoice in ri.create_invoices():
            # Invoices of owners who left go to the people with bookkeeping
            for user in User.objects.responsible(invoice.owned_by):
                by_owner[user].append((ri, invoice))
                if User.objects.via_admins(invoice.owned_by):
                    via_admins.add(user)

    for owner, invoices in by_owner.items():
        body = "\n".join(
            TEMPLATE.format(
                invoice=invoice,
                customer=invoice.contact.name_with_organization
                if invoice.contact
                else invoice.customer,
                total=currency(invoice.total),
                invoiced_on=local_date_format(invoice.invoiced_on),
                base_url=settings.WORKBENCH.URL,
                invoice_url=invoice.get_absolute_url(),
                recurring_url=ri.get_absolute_url(),
                # Only set for recurring invoices which send automatically
                sending=getattr(invoice, "sending", ""),
            )
            for (ri, invoice) in invoices
        )
        if owner in via_admins:
            body = f"{ADMIN_FALLBACK_NOTE}\n\n{body}"
        mail = EmailMultiAlternatives(
            _("recurring invoices"),
            body,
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
        )
        mail.send()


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
        project_ids, until=end_of_month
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
        # In the recipient's language
        with override(user.language):
            render_to_mail(
                "invoices/unsent_projected_invoices_mail",
                {
                    "user": user,
                    "rows": rows,
                    "eom": eom,
                    "admin_fallback_note": ADMIN_FALLBACK_NOTE
                    if user in via_admins
                    else "",
                    "WORKBENCH": settings.WORKBENCH,
                },
                to=[user.email],
                reply_to=[manager.email for manager in managers if manager != user]
                or [user.email],
            ).send()


def autodunning():
    managers = [
        user.email
        for user in User.objects.active()
        if user.features[FEATURES.AUTODUNNING]
    ]
    if not managers:
        return

    try:
        latest = CreditEntry.objects.latest("value_date").value_date
    except CreditEntry.DoesNotExist:
        latest = dt.date.min

    # Payments of the last three weekdays, weekends have none
    today = dt.date.today()
    weekdays_since = sum(
        (latest + dt.timedelta(days=i)).weekday() < 5
        for i in range(1, min((today - latest).days, 30) + 1)
    )
    if weekdays_since > 3:
        EmailMultiAlternatives(
            _("Auto dunning"),
            _(
                "Please update the list of credit entries. Generating dunning letters doesn't make sense without up-to-date payment information."
            ),
            to=managers,
            reply_to=managers,
        ).send()
        return

    invoices = (
        Invoice.objects
        .autodunning()
        .select_related("customer", "contact__organization", "owned_by", "project")
        .order_by("customer", "contact")
    )

    if not invoices:
        EmailMultiAlternatives(
            _("Auto dunning"),
            _("No overdue invoices with missing recent reminders."),
            to=managers,
            reply_to=managers,
        ).send()
        return

    contacts = {}
    for invoice in invoices:
        # Invoices lose their contact when the person is deleted
        contacts.setdefault((invoice.customer, invoice.contact), []).append(invoice)
    contact_details = "\n\n".join(
        "\n".join(
            str(line)
            for line in [
                # The contact may have moved to another organization since
                customer,
                contact,
                # The amounts the customers owe, like the reminders
                currency(sum(invoice.total for invoice in contact_invoices)),
            ]
            if line
        )
        for (customer, contact), contact_invoices in contacts.items()
    )
    cc = list({
        invoice.owned_by.email for invoice in invoices if invoice.owned_by.is_active
    })

    mail = EmailMultiAlternatives(
        _("Auto dunning"),
        "\n".join((
            "{}: {}".format(
                _("Responsible"),
                ", ".join(managers),
            ),
            "{}: {}".format(
                _("For your information"),
                ", ".join(cc),
            ),
            "",
            contact_details,
        )),
        to=managers,
        cc=cc,
        reply_to=managers,
    )
    mail.send()


def tuesday_autodunning():
    today = dt.date.today()
    if today.weekday() != 1:
        return
    autodunning()
