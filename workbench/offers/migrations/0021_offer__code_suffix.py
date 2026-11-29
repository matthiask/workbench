from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("offers", "0020_backfill_item_order"),
    ]

    operations = [
        migrations.AddField(
            model_name="offer",
            name="_code_suffix",
            field=models.CharField(
                blank=True,
                default="",
                editable=False,
                max_length=1,
                verbose_name="code suffix",
            ),
        ),
    ]
