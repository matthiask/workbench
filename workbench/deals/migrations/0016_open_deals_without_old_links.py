from django.db import migrations


class Migration(migrations.Migration):
    """Deleted the old links of open deals; 0017_old_links_to_projects
    handles open deals like all others now (specs/deals-projects.md,
    "Simplified")"""

    dependencies = [
        ("deals", "0015_open_deals_project"),
    ]

    operations = []
