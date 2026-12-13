from django.db import migrations


class Migration(migrations.Migration):
    """Gave open deals a project; 0017_old_links_to_projects does it for all
    deals now (specs/deals-projects.md, "Simplified")"""

    dependencies = [
        ("deals", "0014_deal_project"),
    ]

    operations = []
