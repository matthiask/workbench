import django.db.models.constraints
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("offers", "0022_offer_code_suffixes"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="offer",
            constraint=models.UniqueConstraint(
                deferrable=django.db.models.constraints.Deferrable["DEFERRED"],
                fields=("project", "_code", "_code_suffix"),
                name="offers_offer_unique_code",
            ),
        ),
    ]
