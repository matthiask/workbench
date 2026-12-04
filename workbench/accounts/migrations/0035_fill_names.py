from django.db import migrations


def fill_names(apps, schema_editor):
    """Users need both names now (anonymized users excepted, their names are
    placeholders): full names default to what was shown instead (the short
    name or else the email address), short names to the email address
    before the @, unique ignoring case"""
    User = apps.get_model("accounts", "User")
    taken = {
        name.casefold()
        for name in User.objects.exclude(_short_name="").values_list(
            "_short_name", flat=True
        )
    }
    for user in User.objects.filter(anonymized_on__isnull=True).order_by("pk"):
        fields = []
        if not user._full_name.strip():
            user._full_name = user._short_name.strip() or user.email
            fields.append("_full_name")
        if not user._short_name.strip():
            base = user.email.split("@")[0][:27]
            name, suffix = base, 1
            while name.casefold() in taken:
                suffix += 1
                name = f"{base}{suffix}"
            taken.add(name.casefold())
            user._short_name = name
            fields.append("_short_name")
        if fields:
            user.save(update_fields=fields)


class Migration(migrations.Migration):
    dependencies = [("accounts", "0034_backfill_deactivated_on")]

    operations = [migrations.RunPython(fill_names, migrations.RunPython.noop)]
