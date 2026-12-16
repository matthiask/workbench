from decimal import Decimal

import django.core.validators
from django.db import migrations, models

import workbench.tools.models


class Migration(migrations.Migration):
    dependencies = [
        ("planning", "0021_audit_externalwork"),
    ]

    operations = [
        # The column keeps its name, the audit log is keyed by column
        migrations.RenameField(
            model_name="plannedwork",
            old_name="planned_hours",
            new_name="total_hours",
        ),
        migrations.AlterField(
            model_name="plannedwork",
            name="total_hours",
            field=workbench.tools.models.HoursField(
                blank=True,
                db_column="planned_hours",
                decimal_places=1,
                max_digits=10,
                null=True,
                validators=[django.core.validators.MinValueValidator(Decimal("0.1"))],
                verbose_name="total hours",
            ),
        ),
        migrations.AddField(
            model_name="plannedwork",
            name="hours_per_week",
            field=workbench.tools.models.HoursField(
                blank=True,
                decimal_places=1,
                max_digits=10,
                null=True,
                validators=[django.core.validators.MinValueValidator(Decimal("0.1"))],
                verbose_name="hours per week",
            ),
        ),
        migrations.AddConstraint(
            model_name="plannedwork",
            constraint=models.CheckConstraint(
                condition=models.Q(total_hours__isnull=True)
                ^ models.Q(hours_per_week__isnull=True),
                name="planning_plannedwork_total_or_per_week",
            ),
        ),
    ]
