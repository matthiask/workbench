from django.contrib.postgres.operations import AddIndexConcurrently
from django.db import migrations, models


class Migration(migrations.Migration):
    # Built concurrently: logging stays possible meanwhile
    atomic = False

    dependencies = [
        ("logbook", "0024_rename_hours_for_invoicing"),
    ]

    operations = [
        AddIndexConcurrently(
            model_name="loggedhours",
            index=models.Index(
                fields=["service", "rendered_on"], name="logbook_hours_service_on"
            ),
        ),
    ]
