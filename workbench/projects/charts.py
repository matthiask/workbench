import datetime as dt
import math
from collections import defaultdict
from decimal import Decimal
from itertools import accumulate

from django.utils import timezone
from django.utils.translation import gettext

from workbench.invoices.models import Invoice
from workbench.logbook.models import LoggedCost
from workbench.reporting.squeeze import gross_margin_components
from workbench.tools.charts import nice_step
from workbench.tools.formats import Z2, currency, local_date_format


WIDTH, HEIGHT = 720, 260
LEFT, RIGHT, TOP, BOTTOM = 72, 96, 16, 28


def _months_between(first, last):
    month = first.replace(day=1)
    while month <= last:
        yield month
        month = (month + dt.timedelta(days=32)).replace(day=1)


def _invoiced_gross_margin(project, *, today):
    """Changes of the invoiced gross margin per invoice date and per day with
    logged third party costs, as computed by the reports: third party costs
    are deducted once (the larger of invoiced and logged), also when final
    invoices repeat those of down payments; nothing after today, it hasn't
    been invoiced yet (like in the projected gross margin)"""
    days = defaultdict(list)
    for invoice in (
        Invoice.objects
        .invoiced()
        .filter(project=project, invoiced_on__lte=today)
        .order_by("invoiced_on", "pk")
    ):
        days[invoice.invoiced_on].append(invoice.title)
    for day in (
        LoggedCost.objects
        .filter(
            service__project=project,
            third_party_costs__isnull=False,
            rendered_on__lte=today,
        )
        .values_list("rendered_on", flat=True)
        .distinct()
    ):
        days.setdefault(day, [])
    entries, previous = [], Z2
    for day, titles in sorted(days.items()):
        total = gross_margin_components([project.pk], invoiced_until=day)[project.pk][
            "invoiced"
        ]
        # Logged costs only matter when they exceed the invoiced ones
        if titles or total != previous:
            entries.append((
                day,
                total - previous,
                "\n".join(titles) or gettext("third party costs"),
            ))
        previous = total
    return entries


def projected_vs_invoiced_chart(project, *, today=None):
    """Geometry of a step line chart of the cumulative projected and the
    cumulative invoiced gross margin (see ``_invoiced_gross_margin()``), or
    ``None`` if there is nothing to draw"""
    today = today or dt.date.today()
    series = {
        "projected": [
            (pi.invoiced_on, pi.gross_margin, pi.description)
            for pi in sorted(
                project.projected_invoices.all(), key=lambda pi: pi.invoiced_on
            )
        ],
        "invoiced": _invoiced_gross_margin(project, today=today),
    }
    days = [day for entries in series.values() for day, _amount, _text in entries]
    if not days:
        return None

    first, last = min(days), max([*days, today])
    first = first.replace(day=1)
    span = max((last - first).days, 1)
    totals = {
        key: list(accumulate(amount for _day, amount, _text in entries))
        for key, entries in series.items()
    }
    all_totals = [total for values in totals.values() for total in values]
    # Zero is always on the scale, negative totals (e.g. credits) below it
    maximum, minimum = max(*all_totals, Z2), min(*all_totals, Z2)
    step = nice_step(max(maximum - minimum, Decimal(1)))
    top = step * (int(maximum / step) + 1)
    bottom = Z2 - step * math.ceil(-minimum / step)

    def x(day):
        return LEFT + (WIDTH - LEFT - RIGHT) * (day - first).days / span

    def y(value):
        return TOP + (HEIGHT - TOP - BOTTOM) * float(top - value) / float(top - bottom)

    def build(key, *, until):
        entries, values = series[key], totals[key]
        points = []
        path = [f"M{x(first):.1f},{y(0):.1f}"]
        for (day, amount, text), total in zip(entries, values, strict=True):
            path.append(f"H{x(day):.1f}V{y(total):.1f}")
            points.append({
                "x": f"{x(day):.1f}",
                "y": f"{y(total):.1f}",
                "total": total,
                "title": f"{local_date_format(day)}:"
                f" {'+' if amount >= 0 else ''}{currency(amount)}"
                f" = {currency(total)}" + (f"\n{text}" if text else ""),
            })
        path.append(f"H{x(until):.1f}")
        end = values[-1] if values else Z2
        return {
            "path": "".join(path),
            "points": points,
            "end": currency(end),
            "end_y": y(end),
        }

    projected = build("projected", until=last)
    # Nothing has been invoiced in the future yet
    invoiced = build("invoiced", until=min(today, last))
    # Keep the end labels apart
    upper, lower = sorted([projected, invoiced], key=lambda line: line["end_y"])
    if (gap := lower["end_y"] - upper["end_y"]) < 14:
        upper["end_y"] -= (14 - gap) / 2
        lower["end_y"] += (14 - gap) / 2
    for line in (projected, invoiced):
        line["end_y"] = f"{line['end_y']:.1f}"

    months = list(_months_between(first, last))
    every = max(1, len(months) // 6)
    return {
        "width": WIDTH,
        "height": HEIGHT,
        "left": LEFT,
        "right": WIDTH - RIGHT,
        "bottom": HEIGHT - BOTTOM,
        "label_x": WIDTH - RIGHT + 8,
        "projected": projected,
        "invoiced": invoiced,
        "y_ticks": [
            {"y": f"{y(value):.1f}", "label": currency(value)}
            for value in [
                bottom + step * i for i in range(int((top - bottom) / step) + 1)
            ]
        ],
        "x_ticks": [
            {"x": f"{x(month):.1f}", "label": month.strftime("%m.%Y")}
            for month in months[::every]
        ],
        "today_x": f"{x(today):.1f}" if first <= today <= last else None,
    }


def budget_chart(project, *, today=None):
    """Cumulative logbook value (logged costs and invoiced hours times the
    effort rate) and invoiced total compared to the accepted offers, per
    week, or per month for projects longer than half a year

    ``None`` if nothing has been logged yet."""
    # Avoid circular imports
    from django.db.models import Sum
    from django.utils.translation import gettext as _

    from workbench.logbook.models import HOURS_FOR_INVOICING, LoggedCost, LoggedHours
    from workbench.tools.charts import bar_chart
    from workbench.tools.validation import monday

    today = today or dt.date.today()
    logged = [
        (day, rate * hours)
        for day, rate, hours in LoggedHours.objects
        .filter(service__project=project, service__effort_rate__isnull=False)
        .order_by()
        .values("rendered_on", "service__effort_rate")
        .annotate(invoiced=Sum(HOURS_FOR_INVOICING))
        .values_list("rendered_on", "service__effort_rate", "invoiced")
    ] + list(
        LoggedCost.objects
        .filter(service__project=project)
        .order_by()
        .values("rendered_on")
        .annotate(Sum("cost"))
        .values_list("rendered_on", "cost__sum")
    )
    if not any(amount for _day, amount in logged):
        return None
    invoiced = [
        (invoice.invoiced_on, invoice.total_excl_tax)
        for invoice in Invoice.objects.invoiced().filter(project=project)
    ]
    offers = [
        (
            offer.closed_on
            or offer.offered_on
            or timezone.localdate(project.created_at),
            offer.total_excl_tax,
        )
        for offer in project.offers.all()
        if offer.is_accepted
    ]

    days = [day for day, _amount in (*logged, *invoiced, *offers)]
    first = min(days)
    last = max(min(project.closed_on or today, today), *days)
    if (last - first).days <= 26 * 7:
        periods, period = [], monday(first)
        while period <= last:
            periods.append(period)
            period += dt.timedelta(days=7)
        labels = [f"KW{period:%V}" for period in periods]

        def key(day):
            return monday(day)

    else:
        periods = list(_months_between(first, last))
        labels = [local_date_format(period, fmt="M y") for period in periods]

        def key(day):
            return day.replace(day=1)

    def cumulative(entries):
        per_period = {}
        for day, amount in entries:
            per_period[key(day)] = per_period.get(key(day), Z2) + (amount or Z2)
        return list(accumulate(per_period.get(period, Z2) for period in periods))

    lines = [
        {
            "label": _("logbook"),
            "values": cumulative(logged),
            "color": "wb-series-1",
        },
        {
            "label": _("invoiced"),
            "values": cumulative(invoiced),
            "color": "wb-series-3",
        },
    ]
    if offers:
        lines.append({
            "label": _("accepted offers"),
            "values": cumulative(offers),
            "color": "wb-series-muted",
            "dashed": True,
        })
    return bar_chart(
        labels,
        lines=lines,
        fmt=currency,
        axis_fmt=lambda value: f"{value:,.0f}".replace(",", "’"),
        height=220,
    )
