from django.db import migrations


class Migration(migrations.Migration):
    """The history of the old links of deals to offers and projects goes with
    their tables (0018), also the deletions 0017 logged"""

    dependencies = [
        ("deals", "0018_remove_old_links"),
        ("audit", "__first__"),
    ]

    operations = [
        migrations.RunSQL(
            "DELETE FROM audit_logged_actions WHERE table_name IN"
            " ('deals_deal_related_offers', 'deals_deal_related_projects')",
            migrations.RunSQL.noop,
        )
    ]
