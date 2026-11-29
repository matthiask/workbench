from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("contacts", "0036_refresh_organization_fts"),
    ]

    operations = [
        migrations.AddField(
            model_name=model,
            name="position",
            field=models.PositiveIntegerField(default=0, verbose_name="position"),
        )
        for model in ["emailaddress", "phonenumber", "postaladdress"]
    ]
