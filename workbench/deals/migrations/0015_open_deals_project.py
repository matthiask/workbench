from collections import defaultdict
from decimal import Decimal

from django.db import migrations


# Deal.OPEN and Offer.ACCEPTED
DEAL_OPEN = 10
OFFER_ACCEPTED = 30


def forwards(apps, schema_editor):
    """Open deals belong to one project (specs/deals-projects.md): the
    directly linked project, else the project of the largest accepted
    offers, else of the largest offers. Closed deals keep their old links
    only, the accepted deals report uses them for the months before the
    switch."""
    Deal = apps.get_model("deals", "Deal")
    for deal in Deal.objects.filter(status=DEAL_OPEN, project__isnull=True).order_by(
        "pk"
    ):
        if direct := sorted(deal.related_projects.values_list("pk", flat=True)):
            deal.project_id = direct[0]
        else:
            accepted, offered = defaultdict(Decimal), defaultdict(Decimal)
            for project, status, total in deal.related_offers.values_list(
                "project", "status", "total_excl_tax"
            ):
                offered[project] += total
                if status == OFFER_ACCEPTED:
                    accepted[project] += total
            totals = accepted if any(accepted.values()) else offered
            if not totals:
                continue
            deal.project_id = max(totals, key=lambda pk: (totals[pk], -pk))
        deal.save(update_fields=["project"])


class Migration(migrations.Migration):
    dependencies = [
        ("deals", "0014_deal_project"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
