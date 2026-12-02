from itertools import batched

from django import template


register = template.Library()


@register.inclusion_tag("mails/_amounts.html")
def mail_amounts(*labels_and_values):
    """Label/value rows of an HTML mail, e.g. ``{% mail_amounts _("Sold")
    stat.sold|currency _("Logbook") stat.logbook|currency %}``"""
    return {"rows": list(batched(labels_and_values, 2, strict=True))}
