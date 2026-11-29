import zoneinfo

import django.db.models.functions.datetime
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("projects", "0039_project_code_suffixes"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="project",
            constraint=models.UniqueConstraint(
                django.db.models.functions.datetime.ExtractYear(
                    "created_at", tzinfo=zoneinfo.ZoneInfo(key="UTC")
                ),
                models.F("_code"),
                models.F("_code_suffix"),
                name="projects_project_unique_code",
            ),
        ),
    ]
