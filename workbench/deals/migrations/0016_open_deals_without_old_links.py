from django.db import migrations


# Deal.OPEN
DEAL_OPEN = 10


def forwards(apps, schema_editor):
    """Open deals belong to their project (0015) and drop their old links to
    offers and projects, so that they follow the rule of deals linked to
    projects only once they're accepted (specs/deals-projects.md). On the
    data copy their links only pointed to unaccepted offers of their own
    project and their projects: no month before the switch changes."""
    Deal = apps.get_model("deals", "Deal")
    deals = Deal.objects.filter(status=DEAL_OPEN)
    Deal.related_offers.through.objects.filter(deal__in=deals).delete()
    Deal.related_projects.through.objects.filter(deal__in=deals).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("deals", "0015_open_deals_project"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
