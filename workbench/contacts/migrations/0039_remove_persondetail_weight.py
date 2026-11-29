from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("contacts", "0038_persondetail_position_from_weight"),
    ]

    operations = [
        *(
            migrations.AlterModelOptions(
                name=name,
                options={
                    "ordering": ("position", "id"),
                    "verbose_name": verbose_name,
                    "verbose_name_plural": verbose_name_plural,
                },
            )
            for name, verbose_name, verbose_name_plural in [
                ("emailaddress", "email address", "email addresses"),
                ("phonenumber", "phone number", "phone numbers"),
                ("postaladdress", "postal address", "postal addresses"),
            ]
        ),
        *(
            migrations.RemoveField(model_name=name, name="weight")
            for name in ["emailaddress", "phonenumber", "postaladdress"]
        ),
    ]
