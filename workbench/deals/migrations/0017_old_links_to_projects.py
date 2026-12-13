from collections import defaultdict
from decimal import Decimal

from django.db import migrations


# Offer.ACCEPTED, Deal.DECLINED
OFFER_ACCEPTED = 30
DEAL_DECLINED = 30
CENT = Decimal("0.01")


def weights_of(deal):
    """The deal's projects with the share of its value each gets: by the
    accepted offers linked, else by the offers, else evenly; projects
    linked directly without offers get no value (but a piece of the deal,
    which covers their maintenance)"""
    accepted, offered = defaultdict(Decimal), defaultdict(Decimal)
    for project, status, total in deal.related_offers.values_list(
        "project", "status", "total_excl_tax"
    ):
        offered[project] += total
        if status == OFFER_ACCEPTED:
            accepted[project] += total
    projects = set(offered) | set(deal.related_projects.values_list("pk", flat=True))
    for totals in [accepted, offered]:
        # Credits may make totals negative
        weights = {project: max(totals[project], 0) for project in projects}
        if any(weights.values()):
            return weights
    return dict.fromkeys(projects, Decimal(1))


def forwards(apps, schema_editor):
    """Deals belong to one project, for all time (specs/deals-projects.md,
    "Simplified"): deals get the project of their old links, deals linking
    several projects are split into one deal per project (declined ones
    aren't, they cover nothing), then the old links are deleted. The pieces
    keep the deal's total."""
    Deal = apps.get_model("deals", "Deal")
    Value = apps.get_model("deals", "Value")
    Contribution = apps.get_model("deals", "Contribution")
    DealAttribute = apps.get_model("deals", "DealAttribute")

    for deal in Deal.objects.filter(project__isnull=True).order_by("pk"):
        weights = weights_of(deal)
        if not weights:
            continue
        main, *others = sorted(weights, key=lambda pk: (-weights[pk], pk))
        deal.project_id = main
        deal.save(update_fields=["project"])
        if not others or deal.status == DEAL_DECLINED:
            continue

        total = sum(weights.values())
        values = list(Value.objects.filter(deal=deal))
        original = {value.pk: value.value for value in values}
        deal_value = deal.value
        contributions = list(Contribution.objects.filter(deal=deal))
        attributes = list(DealAttribute.objects.filter(deal=deal))
        fields = {
            field.attname: getattr(deal, field.attname)
            for field in Deal._meta.concrete_fields
            if field.attname not in {"id", "project_id", "value"}
        }
        for project in others:
            piece = Deal.objects.create(**fields, project_id=project, value=0)
            # The search text starts with the code (Deal.fts_text())
            piece._fts = piece._fts.replace(f"{deal.pk:05d}", f"{piece.pk:05d}", 1)
            for value in values:
                part = (original[value.pk] * weights[project] / total).quantize(CENT)
                if part:
                    Value.objects.create(deal=piece, type_id=value.type_id, value=part)
                    value.value -= part
                    piece.value += part
            if not values:  # Values entered without value types
                piece.value = (deal_value * weights[project] / total).quantize(CENT)
            deal.value -= piece.value
            piece.save(update_fields=["value", "_fts"])
            Contribution.objects.bulk_create(
                Contribution(deal=piece, user_id=row.user_id, weight=row.weight)
                for row in contributions
            )
            DealAttribute.objects.bulk_create(
                DealAttribute(deal=piece, attribute_id=row.attribute_id)
                for row in attributes
            )
        for value in values:
            value.save(update_fields=["value"])
        # deal.value: what the pieces left of the total, also when its values
        # don't add up to it (old data)
        deal.save(update_fields=["value"])

    Deal.related_offers.through.objects.all().delete()
    Deal.related_projects.through.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("deals", "0016_open_deals_without_old_links"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
