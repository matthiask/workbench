from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0036_names_required"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="portrait_url",
            field=models.URLField(
                blank=True,
                help_text=(
                    "Public image URL used in transactional mails (e.g. newsletter"
                    " onboarding) when this user is the primary contact."
                ),
                verbose_name="portrait URL",
            ),
        ),
    ]
