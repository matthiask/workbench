from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0037_external_reference_urls"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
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
