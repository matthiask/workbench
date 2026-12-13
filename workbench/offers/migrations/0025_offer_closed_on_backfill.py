from django.db import migrations
from django.db.models import F
from django.db.models.functions import Coalesce, TruncDate


def backfill(apps, schema_editor):
    """Offers closed before the form set the closing date get the date they
    were offered (or created): reports count them by it"""
    Offer = apps.get_model("offers", "Offer")
    Offer.objects.filter(status__gte=30, closed_on__isnull=True).update(
        closed_on=Coalesce(F("offered_on"), TruncDate("created_at"))
    )
    Offer.objects.filter(status__lt=30, closed_on__isnull=False).update(closed_on=None)


class Migration(migrations.Migration):
    dependencies = [
        ("offers", "0024_refresh_fts"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
