import datetime as dt

from django.conf import settings
from django.db import connections
from django.utils.translation import gettext_lazy as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.tools.formats import Z1, days, hours
from workbench.tools.reporting import query


def classify_logging_delay(delay):
    explanation = _("Average logging time is %s after noon.") % hours(delay)
    if delay < 8:
        return _("Same day"), "success", explanation
    if delay < 30:
        return _("Next day"), "light", explanation

    explanation = _("Average logging delay is %s.") % days(delay / 24)
    return _("Late"), "caveat", explanation


def mean_logging_delay(date_range):
    with connections["default"].cursor() as cursor:
        cursor.execute(
            """
WITH sq as (
    SELECT
        rendered_by_id AS user_id,
        -- Noon in local time, the connection uses UTC
        AVG(created_at - ((rendered_on + time '12:00') AT TIME ZONE %s)) AS delay
    FROM logbook_loggedhours
    WHERE rendered_on BETWEEN %s AND %s
    GROUP BY user_id
)
SELECT user_id, cast(extract(epoch from delay) as numeric) / 3600
FROM sq
            """,
            [settings.TIME_ZONE, *date_range],
        )

        return {
            user_id: {"delay": delay, "classification": classify_logging_delay(delay)}
            for user_id, delay in cursor
        }


def logged_hours_stats(date_range):
    with connections["default"].cursor() as cursor:
        cursor.execute(
            """
SELECT rendered_by_id, COUNT(hours), SUM(hours), AVG(hours)
FROM logbook_loggedhours
WHERE rendered_on BETWEEN %s AND %s
GROUP BY rendered_by_id
            """,
            date_range,
        )

        return {
            user_id: {"count": count, "sum": sum, "avg": avg}
            for user_id, count, sum, avg in cursor
        }


def insufficient_breaks(date_range):
    result = query(
        """
with breaks as (
    select
        user_id,
        -- Local days, the connection uses UTC
        (starts_at at time zone %s)::date as day,
        sum(extract(epoch from (ends_at - starts_at))) as break_seconds
    from logbook_break
    where (starts_at at time zone %s)::date between %s and %s
    group by user_id, day
),
logged_hours as (
    select
        rendered_by_id as user_id,
        rendered_on as day,
        sum(hours) as hours
    from logbook_loggedhours
    where rendered_on between %s and %s
    group by user_id, day
),
combined as (
    select
        logged_hours.user_id,
        logged_hours.day,
        hours,
        coalesce(break_seconds, 0) as break_seconds
    from logged_hours
    left join breaks
    on
        breaks.user_id=logged_hours.user_id
        and breaks.day=logged_hours.day
),
insufficient_breaks as (
    select
        user_id,
        day,
        hours,
        break_seconds
    from combined
    where
        hours >= 9 and break_seconds < 3600
        or hours >= 7 and break_seconds < 1800
        or hours >= 5.5 and break_seconds < 900
)
select
    user_id,
    count(*) as of,
    coalesce(
        (
            select array_agg(day order by day)
            from insufficient_breaks
            where insufficient_breaks.user_id=logged_hours.user_id
        ),
        '{}'::date[]
    ) as days
from logged_hours
group by user_id
        """,
        [settings.TIME_ZONE, settings.TIME_ZONE, *date_range, *date_range],
        as_dict=True,
    )

    return {
        row["user_id"]: row
        | {
            "days_count": len(row["days"]),
            "danger": len(days) / of > 0.2
            if (days := row["days"]) and (of := row["of"])
            else False,
        }
        for row in result
    }


def logbook_stats(date_range):
    mld = mean_logging_delay(date_range)
    lhs = logged_hours_stats(date_range)
    ib = insufficient_breaks(date_range)

    users = [
        {
            "user": user,
            "mean_logging_delay": mld[user.id],
            "logged_hours_stats": lhs[user.id],
            # Only where breaks are nagged about
            "insufficient_breaks": ib[user.id]
            if user.features[FEATURES.BREAKS_NAG]
            else None,
        }
        for user in User.objects.filter(id__in=mld.keys() | lhs.keys())
    ]
    breaks = [
        user["insufficient_breaks"] for user in users if user["insufficient_breaks"]
    ]

    lhs_count = sum((user["logged_hours_stats"]["count"] for user in users), 0)
    lhs_sum = sum((user["logged_hours_stats"]["sum"] for user in users), Z1)

    return {
        "users": users,
        "logged_hours_stats": {
            "count": lhs_count,
            "sum": lhs_sum,
            "avg": lhs_sum / lhs_count if lhs_count else None,
        },
        "insufficient_breaks": {
            "days_count": sum((row["days_count"] for row in breaks), 0),
            "of": sum((row["of"] for row in breaks), 0),
        },
        # Show the column only if anyone listed is nagged about breaks
        "breaks_nag": bool(breaks),
    }


def test():  # pragma: no cover
    from pprint import pprint

    today = dt.date.today()
    date_range = [today - dt.timedelta(days=56), today]

    # pprint(mean_logging_delay(date_range))
    # pprint(logged_hours_stats(date_range))
    # pprint(insufficient_breaks(date_range))
    pprint(logbook_stats(date_range))
