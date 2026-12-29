import datetime as dt
from collections import defaultdict
from decimal import Decimal
from itertools import islice, starmap, takewhile
from urllib.parse import urlencode

from django.db import connections
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.translation import gettext as _

from workbench.accounts.models import User
from workbench.awt.models import Absence, Employment
from workbench.contacts.models import Organization
from workbench.deals.models import Deal
from workbench.invoices.utils import recurring
from workbench.logbook.models import LoggedHours
from workbench.planning.models import ExternalWork, Milestone, PlannedWork
from workbench.projects.models import Project
from workbench.services.models import ServiceType
from workbench.tools.formats import Z0, Z1, Z2, hours, local_date_format
from workbench.tools.reporting import query
from workbench.tools.validation import in_days, monday


def _sorted_work(work_list):
    return sorted(
        work_list,
        key=lambda row: (row["work"]["date_from"], row["work"]["date_until"]),
    )


def absence_week_shares(starts_on, ends_on, *, employed=None):
    """The shares of an absence per week (Monday) as ``(weekdays, total)``:
    by the weekdays it covers in each week; absences on a weekend only count
    in their week (the capacity's SQL uses the same rule). With
    ``employed(day)``, only the weekdays within an employment count, like in
    the capacity (the others have no working days already)."""
    ends_on = ends_on or starts_on
    employed = employed or (lambda day: True)
    weekdays = defaultdict(int)
    total = 0
    day = starts_on
    while day <= ends_on:
        if day.weekday() < 5:
            total += 1
            weekdays[monday(day)] += employed(day)
        day += dt.timedelta(days=1)
    if not total:
        return {monday(starts_on): (1, 1)} if employed(starts_on) else {}
    # Weeks without employed weekdays have no share at all
    return {week: (count, total) for week, count in weekdays.items() if count}


class Planning:
    def __init__(self, *, weeks, users=None, projects=None, create_for=None):
        self.weeks = weeks
        # New work is for this person instead of oneself
        self.create_for = create_for
        self.users = users

        self._by_week = defaultdict(lambda: Z1)
        self._by_week_provisional = defaultdict(lambda: Z1)
        self._by_project_and_week = defaultdict(lambda: defaultdict(lambda: Z1))
        self._projects_offers = defaultdict(lambda: defaultdict(list))

        self._projects_external_work = defaultdict(list)

        self._project_ids = {project.id for project in projects} if projects else set()
        self._user_ids = {user.id for user in users} if users else set()

        self._worked_hours = defaultdict(lambda: defaultdict(lambda: Z1))

        self._absences = defaultdict(lambda: [[] for i in weeks])
        self._milestones = defaultdict(lambda: defaultdict(defaultdict))

        self._work_ids_users = defaultdict(set)
        self._planned_users_by_week = defaultdict(lambda: [set() for i in weeks])

    def add_planned_work_and_milestones(
        self,
        planned_work_qs,
        milestones_qs,
        external_work_qs=None,
    ):
        """Build the planning rows and sum planned hours by week and project."""
        for pw in planned_work_qs.filter(weeks__overlap=self.weeks).select_related(
            "user",
            "project__owned_by",
            "offer__project",
            "offer__owned_by",
            "milestone",
        ):
            per_week = (pw.planned_hours / len(pw.weeks)).quantize(Z2)
            for week in pw.weeks:
                self._by_week[week] += per_week
                self._by_project_and_week[pw.project][week] += per_week
                if pw.is_provisional:
                    self._by_week_provisional[week] += per_week

            hours_per_week = []
            for week in self.weeks:
                if week in pw.weeks:
                    hours_per_week.append(per_week)
                else:
                    hours_per_week.append(Z1)

            date_from = min(pw.weeks)
            date_until = max(pw.weeks) + dt.timedelta(days=6)

            self._projects_offers[pw.project][pw.offer].append({
                "work": {
                    "id": pw.id,
                    "title": pw.title,
                    "text": pw.user.get_short_name(),
                    "user": pw.user.get_short_name(),
                    "planned_hours": pw.planned_hours,
                    "hours_per_week": pw.hours_per_week,
                    "url": pw.get_absolute_url(),
                    "date_from": date_from,
                    "date_until": date_until,
                    "weeks": sorted(pw.weeks),
                    "range": "{} – {}".format(
                        local_date_format(date_from, fmt="d.m."),
                        local_date_format(date_until, fmt="d.m."),
                    ),
                    "service_type_id": pw.service_type_id,
                    "color": pw.milestone.color if pw.milestone else "",
                    "milestone_id": pw.milestone_id,
                    "offer": {
                        "title": pw.offer.title,
                        "is_accepted": pw.offer.is_accepted,
                        "is_declined": pw.offer.is_declined,
                    }
                    if pw.offer
                    else None,
                    "is_provisional": pw.is_provisional,
                    "tooltip": ", ".join(
                        filter(
                            None,
                            (
                                str(pw.service_type) if pw.service_type else None,
                                _("%.1fh per week") % per_week,
                                _("CW {from}-{until}").format(**{
                                    "from": local_date_format(date_from, fmt="W"),
                                    "until": local_date_format(date_until, fmt="W"),
                                }),
                            ),
                        )
                    ),
                },
                "hours_per_week": hours_per_week,
            })

            self._work_ids_users[pw.id].add(pw.user)

            self.add_project_milestone(pw.project, pw.milestone)
            self._project_ids.add(pw.project.pk)
            self._user_ids.add(pw.user.id)

        if external_work_qs:
            for ew in external_work_qs.filter(weeks__overlap=self.weeks).select_related(
                "milestone", "provided_by"
            ):
                date_from = min(ew.weeks)
                date_until = max(ew.weeks) + dt.timedelta(days=6)

                self._projects_external_work[ew.project].append({
                    "id": ew.id,
                    "title": ew.title,
                    "provided_by": ew.provided_by.name,
                    "url": ew.get_absolute_url(),
                    "date_from": date_from,
                    "date_until": date_until,
                    "range": "{} – {}".format(
                        local_date_format(date_from, fmt="d.m."),
                        local_date_format(date_until, fmt="d.m."),
                    ),
                    "service_type_id": ew.service_type_id,
                    "color": ew.milestone.color if ew.milestone else "",
                    "milestone_id": ew.milestone_id,
                    "tooltip": str(ew.service_type) if ew.service_type else None,
                    "by_week": [1 if w in ew.weeks else 0 for w in self.weeks],
                })

                self.add_project_milestone(ew.project, ew.milestone)
                self._project_ids.add(ew.project.pk)

        # Projects are shown with their milestones even without any work
        if milestones_qs:
            for ms in milestones_qs.filter(
                Q(date__lte=max(self.weeks) + dt.timedelta(days=6))
                & Q(date__gte=min(self.weeks))
            ).select_related("project"):
                self.add_project_milestone(ms.project, ms)
                self._project_ids.add(ms.project.pk)

    def _creatework_url(self, project, **params):
        if self.create_for:
            params["user"] = self.create_for.pk
        url = project.urls["creatework"]
        return f"{url}?{urlencode(params)}" if params else url

    def add_project_milestone(self, project, milestone):
        if milestone and (not self._milestones[project][milestone]):
            start = milestone.phase_starts_on or milestone.date
            weeks = [
                1 if monday(start) <= w <= monday(milestone.date) else 0
                for w in self.weeks
            ]
            graphical_weeks = [
                1 if monday(milestone.date) == w else 0 for w in self.weeks
            ]

            self._milestones[project][milestone].update({
                "id": milestone.id,
                "title": milestone.title,
                "color": milestone.color,
                "dow": local_date_format(milestone.date, fmt="l, j.n.Y"),
                "date": local_date_format(milestone.date, fmt="j.n."),
                "range": f"{local_date_format(start)} – {local_date_format(milestone.date)}"
                if milestone.phase_starts_on
                else None,
                "hours": milestone.estimated_total_hours,
                "phase_starts_on": start if milestone.phase_starts_on else None,
                "date_value": milestone.date,
                "weekday": milestone.date.isocalendar()[2],
                "url": milestone.urls["detail"],
                "creatework": self._creatework_url(project, milestone=milestone.pk),
                "weeks": weeks,
                "graphical_weeks": graphical_weeks,
            })

    def add_worked_hours(self, queryset):
        for row in (
            queryset
            .filter(service__project__in=self._project_ids)
            .values("service__project", "service__offer", "rendered_on")
            .annotate(Sum("hours"))
        ):
            self._worked_hours[row["service__project"]][monday(row["rendered_on"])] += (
                row["hours__sum"]
            )

    def add_absences(self, queryset):
        employments = defaultdict(list)
        for employment in Employment.objects.filter(user__in=self._user_ids):
            employments[employment.user_id].append(employment)

        # Corrections of the working time aren't absences
        for absence in (
            queryset
            .exclude(reason=Absence.CORRECTION)
            .filter(
                Q(user__in=self._user_ids),
                Q(starts_on__lte=max(self.weeks) + dt.timedelta(days=6)),
                Q(ends_on__isnull=False, ends_on__gte=min(self.weeks))
                | Q(ends_on__isnull=True, starts_on__gte=min(self.weeks)),
            )
            .select_related("user")
        ):
            # Spread over all weeks of the absence by their weekdays, also
            # those not shown
            hours = absence.days * absence.user.planning_hours_per_day
            # People without any employment (e.g. freelancers) see their
            # absences with all their days
            shares = absence_week_shares(
                absence.starts_on,
                absence.ends_on,
                employed=(
                    lambda day, user_id=absence.user_id: any(
                        e.date_from <= day <= e.date_until for e in employments[user_id]
                    )
                )
                if employments[absence.user_id]
                else None,
            )
            weeks = [
                (idx, week, hours * shares[week][0] / shares[week][1])
                for idx, week in enumerate(self.weeks)
                if week in shares
            ]

            text, reason = absence.public_text(), absence.reason
            for idx, week, hours in weeks:
                self._absences[absence.user][idx].append((
                    hours,
                    text,
                    absence.urls["detail"],
                    reason,
                ))
                self._by_week[week] += hours

    def add_public_holidays(self):
        ud = {user.id: user for user in User.objects.filter(id__in=self._user_ids)}
        free = defaultdict(int)

        for (
            id,
            date,
            name,
            user_id,
            planning_hours_per_day,
            holiday_fraction,
            percentage,
        ) in query(
            """
select
    ph.id,
    ph.date,
    ph.name,
    user_id,
    planning_hours_per_day,
    fraction,
    percentage

from awt_holiday ph
left outer join lateral (
    select
        user_id,
        date_from,
        date_until,
        percentage,
        planning_hours_per_day,
        accounts_user.working_time_model_id
    from awt_employment
    left join accounts_user on awt_employment.user_id=accounts_user.id
    where user_id = any (%s)
) as employment
on employment.date_from <= ph.date and employment.date_until >= ph.date
    and employment.working_time_model_id = ph.working_time_model_id

where ph.date between %s and %s and user_id is not null
order by ph.date
            """,
            [list(ud.keys()), min(self.weeks), max(self.weeks) + dt.timedelta(days=6)],
        ):
            # Skip weekends
            if date.weekday() >= 5:
                continue

            # A public and a company holiday on the same day free it only
            # once, like in the annual working time
            fraction = min(holiday_fraction or 0, 1 - free[user_id, date])
            if fraction <= 0:
                continue
            free[user_id, date] += fraction

            week = monday(date)
            idx = self.weeks.index(week)

            user = ud[user_id]
            ph_hours = (
                (planning_hours_per_day or 0) * fraction * (percentage or 0) / 100
            )
            detail = " × ".join((
                f"{hours(planning_hours_per_day)}/d",
                f"{percentage}%",
                f"{fraction}d",
            ))
            self._absences[user][idx].append((
                ph_hours,
                f"{name} ({detail} = {hours(ph_hours)})",
                reverse("awt_holiday_detail", kwargs={"pk": id}),
                "holiday",
            ))
            self._by_week[week] += ph_hours

    def add_milestones(self, queryset):
        for milestone in queryset.filter(
            Q(project__in=self._project_ids)
            & Q(date__lte=max(self.weeks) + dt.timedelta(days=6))
            & Q(date__gte=min(self.weeks))
        ).select_related("project"):
            if not self._milestones[milestone.project][milestone]:
                self.add_project_milestone(milestone.project, milestone)

    @cached_property
    def _decisions(self):
        """When the open deals of projects are expected to be decided, so that
        provisional work can be weighed against it"""
        decisions = {}
        for pk, date in Deal.objects.filter(
            status=Deal.OPEN,
            project__isnull=False,
            decision_expected_on__isnull=False,
        ).values_list("project", "decision_expected_on"):
            decisions[pk] = min(date, decisions.get(pk, date))
        return decisions

    def _decision(self, offer):
        date = self._decisions.get(offer.project_id)
        if offer.is_accepted or offer.is_declined or not date:
            return {}
        return {
            "decision_expected_on": local_date_format(date, fmt="d.m."),
            "decision_overdue": date < dt.date.today(),
        }

    def _add_work_absences(self, work_list):
        for wl in work_list:
            wl.update({
                "absences": [  # noqa: B035
                    [a for a in self._absences[user][idx] if h > 0]
                    for idx, h in enumerate(wl["hours_per_week"])
                ]
                for user in self._work_ids_users[wl["work"]["id"]]
            })

    def _offer_record(self, offer, work_list):
        if not work_list:
            return None

        date_from = min(pw["work"]["date_from"] for pw in work_list)
        date_until = max(pw["work"]["date_until"] for pw in work_list)
        hours = sum(pw["work"]["planned_hours"] for pw in work_list)

        self._add_work_absences(work_list)

        return {
            "offer": {
                "date_from": date_from,
                "date_until": date_until,
                "range": "{} – {}".format(
                    local_date_format(date_from, fmt="d.m."),
                    local_date_format(date_until, fmt="d.m."),
                ),
                "planned_hours": hours,
                "worked_hours": Z1,
                **(
                    {
                        "id": offer.id,
                        "title": offer.title,
                        "is_declined": offer.is_declined,
                        "is_accepted": offer.is_accepted,
                        "url": offer.get_absolute_url(),
                        "creatework": self._creatework_url(
                            offer.project, offer=offer.pk
                        ),
                        **self._decision(offer),
                    }
                    if offer
                    else {}
                ),
            },
            "work_list": _sorted_work(work_list),
        }

    def _project_record(self, project, offers):
        all_work = [wl for work_list in offers.values() for wl in work_list]
        date_from = min((wl["work"]["date_from"] for wl in all_work), default=None)
        date_until = max((wl["work"]["date_until"] for wl in all_work), default=None)
        hours = sum(wl["work"]["planned_hours"] for wl in all_work)

        # Work belonging to a milestone is shown below the milestone, the
        # rest is grouped by offer
        milestones = {m["id"]: m for m in self._milestones[project].values() if m}
        by_milestone = defaultdict(list)
        for wl in all_work:
            if wl["work"]["milestone_id"] in milestones:
                by_milestone[wl["work"]["milestone_id"]].append(wl)
        offers = {
            offer: [
                wl for wl in work_list if wl["work"]["milestone_id"] not in milestones
            ]
            for offer, work_list in offers.items()
        }

        offers = sorted(
            filter(None, starmap(self._offer_record, sorted(offers.items()))),
            key=lambda row: (
                row["offer"]["date_from"],
                row["offer"]["date_until"],
                -row["offer"]["planned_hours"],
            ),
        )

        external_work = sorted(
            self._projects_external_work[project],
            key=lambda v: v["by_week"].index(1) if 1 in v["by_week"] else 0,
        )
        external_by_milestone = defaultdict(list)
        for ew in external_work:
            if ew["milestone_id"] in milestones:
                external_by_milestone[ew["milestone_id"]].append(ew)
        external_work = [
            ew for ew in external_work if ew["milestone_id"] not in milestones
        ]

        for id, milestone in milestones.items():
            self._add_work_absences(by_milestone[id])
            milestone["work_list"] = _sorted_work(by_milestone[id])
            milestone["external_work"] = external_by_milestone[id]

        milestones = sorted(
            milestones.values(),
            key=lambda v: v["weeks"].index(1) if 1 in v["weeks"] else 0,
        )

        if not (all_work or milestones or self._projects_external_work[project]):
            return None

        return {
            "project": {
                "id": project.id,
                "title": project.title,
                "is_closed": bool(project.closed_on),
                "url": project.get_absolute_url(),
                "planning": project.urls["planning"],
                "creatework": self._creatework_url(project),
                "createexternalwork": project.urls["createexternalwork"],
                "date_from": date_from,
                "date_until": date_until,
                "range": "{} – {}".format(
                    local_date_format(date_from, fmt="d.m."),
                    local_date_format(date_until, fmt="d.m."),
                )
                if date_from and date_until
                else None,
                "planned_hours": hours,
                "worked_hours": [
                    self._worked_hours[project.id][week] for week in self.weeks
                ],
                "milestones": milestones or None,
            },
            "by_week": [
                self._by_project_and_week[project][week] for week in self.weeks
            ],
            "external_work": external_work or None,
            "offers": offers or None,
        }

    def capacity(self):
        by_user = defaultdict(dict)
        total = defaultdict(int)

        user_ids = (
            [user.id for user in self.users] if self.users else list(self._user_ids)
        )

        # PostgreSQL overestimates this query a lot, compiling it (JIT) takes
        # longer than running it. Until the end of the transaction.
        with connections["default"].cursor() as cursor:
            cursor.execute("SET LOCAL jit = off")

        for week, user, capacity in query(
            """
select
    week,
    user_id,
    coalesce(working_days, 0) * coalesce(planning_hours_per_day, 0)
        - coalesce(pw_hours, 0)
        - coalesce(abs_hours, 0)
        as capacity

from generate_series(%s::date, %s::date, '7 days') as week
cross join (
    select id as user_id, planning_hours_per_day, working_time_model_id
    from accounts_user
    where id = any (%s)
) as users

--
-- Weeks without employment (e.g. after someone left) have no working
-- days, the work planned in them shows as overbooked.
--
-- The working days of each user and week: the weekdays covered by each
-- employment (date_until is inclusive) less the holidays on those days,
-- weighted with the employment's percentage. Employments starting or ending
-- during the week only count for their days.
--
join lateral (
    select sum(
        percentage / 100.0 * (
            (
                select count(*)
                from generate_series(
                    greatest(week, date_from::timestamp),
                    least(week + interval '4 days', date_until::timestamp),
                    '1 day'
                )
            )
            - coalesce((
                -- A public and a company holiday on the same day free it
                -- only once, like in the annual working time
                select sum(day_fraction) from (
                    select least(sum(fraction), 1) as day_fraction
                    from awt_holiday
                    where working_time_model_id = users.working_time_model_id
                      and date between greatest(week::date, date_from)
                          and least((week + interval '4 days')::date, date_until)
                    group by date
                ) as holiday_days
            ), 0)
        )
    ) as working_days
    from awt_employment
    where awt_employment.user_id = users.user_id
      and date_from <= week + interval '4 days'
      and date_until >= week
) as employment on true

--
-- Aggregate planned hours per week, distributing equally the planned_hours
-- value over all weeks in the planned work record (or its hours_per_week,
-- the column planned_hours is null then)
--
left outer join lateral (
    select
        user_id as pw_user_id,
        sum(coalesce(planned_hours / cardinality(weeks), hours_per_week)) as pw_hours,
        unnest(weeks) as pw_week
    from planning_plannedwork
    where user_id = any (%s)
    group by pw_user_id, pw_week
) as planned
on week=pw_week and user_id=pw_user_id

left outer join lateral(

    --
    -- Distribute the planning hours of each absence over its weeks by the
    -- weekdays it covers in each week; absences on a weekend only count in
    -- their week (absence_week_shares() uses the same rule). Only days
    -- within an employment count: the others have no working days already.
    --
    with absence_days as (
        select
            id,
            days * planning_hours_per_day as hours,
            date_trunc('week', starts_on)::date as first_week,
            date_trunc('week', day)::date as day_week,
            (extract('isodow' from day) < 6)::int as weekday,
            day::date = starts_on as is_first,
            exists (
                select 1 from awt_employment
                where awt_employment.user_id = users.user_id
                  and day::date between date_from and date_until
            )::int as employed
        from awt_absence,
            generate_series(starts_on, coalesce(ends_on, starts_on), '1 day') as day
        where awt_absence.user_id = users.user_id
          -- Corrections of the working time aren't absences
          and reason <> 'correction'
          -- Only those touching the weeks shown, all their days are needed
          -- for the shares: this runs for each user and week
          and starts_on <= %s::date + 6
          and coalesce(ends_on, starts_on) >= %s::date
    ), absence_weeks as (
        select
            id,
            hours,
            first_week,
            day_week,
            sum(weekday * employed) as weekdays,
            sum(sum(weekday)) over (partition by id) as total,
            bool_or(is_first and employed = 1) as first_employed
        from absence_days
        group by id, hours, first_week, day_week
    )
    select
      users.user_id as abs_user_id,
      day_week as abs_week,
      sum(
        case
          when total > 0 then hours * weekdays / total
          when day_week = first_week and first_employed then hours
          else 0
        end
      ) as abs_hours
    from absence_weeks
    group by day_week

) as absences
on week=abs_week and user_id=abs_user_id

            """,
            [
                min(self.weeks),
                max(self.weeks),
                user_ids,
                user_ids,
                max(self.weeks),
                min(self.weeks),
            ],
        ):
            by_user[user][week.date()] = capacity
            total[week.date()] += capacity

        users = self.users or list(User.objects.filter(id__in=by_user))
        return {
            "total": [total.get(week, 0) for week in self.weeks],
            "by_user": [
                {
                    "user": {
                        "name": user.get_full_name(),
                        "url": user.urls["planning"],
                    },
                    "capacity": [by_user[user.id].get(week, 0) for week in self.weeks],
                }
                for user in sorted(users)
            ],
        }

    def report(self):
        try:
            this_week_index = self.weeks.index(monday())
        except ValueError:
            this_week_index = None
        return {
            "this_week_index": this_week_index,
            "weeks": [
                {
                    "monday": week,
                    "month": local_date_format(week, fmt="M"),
                    "week": local_date_format(week, fmt="W"),
                    "period": "{}–{}".format(
                        local_date_format(week, fmt="j."),
                        local_date_format(week + dt.timedelta(days=6), fmt="j."),
                    ),
                }
                for week in self.weeks
            ],
            "projects_offers": sorted(
                filter(
                    None,
                    (
                        self._project_record(project, self._projects_offers[project])
                        for project in self._projects_offers.keys()
                        | self._projects_external_work.keys()
                        | self._milestones.keys()
                    ),
                ),
                key=lambda row: (
                    (
                        row["project"]["date_from"],
                        row["project"]["date_until"],
                        -row["project"]["planned_hours"],
                    )
                    if row["project"]["date_from"] and row["project"]["date_until"]
                    else ()
                ),
            ),
            "by_week": [self._by_week[week] for week in self.weeks],
            "by_week_provisional": [
                self._by_week_provisional[week] for week in self.weeks
            ],
            "absences": [
                (str(user), lst) for user, lst in sorted(self._absences.items())
            ],
            "capacity": self.capacity() if (self.users or self._user_ids) else None,
            "service_types": [
                {"id": type.id, "title": type.title, "color": type.color}
                for type in ServiceType.objects.all()
            ],
        }


def user_planning(user, date_range):
    start, end = date_range
    weeks = list(takewhile(lambda x: x <= end, recurring(monday(start), "weekly")))
    planning = Planning(
        weeks=weeks, users=[user], create_for=user if user.is_active else None
    )
    planning.add_planned_work_and_milestones(
        user.planned_work.select_related("service_type"),
        Milestone.objects.filter(
            Q(project__planned_work__user=user) | Q(project__owned_by=user),
            Q(project__closed_on__isnull=True) | Q(project__closed_on__gte=in_days(-7)),
        ),
    )
    planning.add_worked_hours(user.loggedhours.all())
    planning.add_absences(user.absences.all())
    planning.add_public_holidays()
    planning.add_milestones(Milestone.objects.all())
    return planning.report()


def team_planning(team, date_range):
    start, end = date_range
    weeks = list(takewhile(lambda x: x <= end, recurring(monday(start), "weekly")))
    # Members who left stay while they have planned work in the range: it
    # shows as overbooked and has to be handed over
    users = team.members.filter(
        Q(is_active=True) | Q(planned_work__weeks__overlap=weeks)
    ).distinct()
    planning = Planning(weeks=weeks, users=list(users))
    planning.add_planned_work_and_milestones(
        PlannedWork.objects.filter(user__teams=team).select_related("service_type"),
        Milestone.objects.filter(
            Q(project__planned_work__user__teams=team),
            Q(project__closed_on__isnull=True) | Q(project__closed_on__gte=in_days(-7)),
        ),
    )
    planning.add_worked_hours(LoggedHours.objects.filter(rendered_by__teams=team))
    planning.add_absences(Absence.objects.filter(user__teams=team))
    planning.add_public_holidays()
    planning.add_milestones(Milestone.objects.all())
    return planning.report()


def _project_weeks(project_ids):
    """The weeks of the planned work, milestones and external work of the
    projects, starting two weeks ago at the latest and at most ten years
    in each direction"""
    with connections["default"].cursor() as cursor:
        cursor.execute(
            """\
WITH sq AS (
    SELECT unnest(weeks) AS week
    FROM planning_plannedwork
    WHERE project_id = ANY(%s)

    UNION ALL

    SELECT date_trunc('week', least(phase_starts_on, date))::date
    FROM planning_milestone
    WHERE project_id = ANY(%s)

    UNION ALL

    SELECT date_trunc('week', date)::date
    FROM planning_milestone
    WHERE project_id = ANY(%s)

    UNION ALL

    SELECT unnest(weeks)
    FROM planning_externalwork
    WHERE project_id = ANY(%s)
)
SELECT MIN(week), MAX(week) FROM sq
            """,
            [project_ids] * 4,
        )
        first, last = next(iter(cursor))

    if not first:
        return list(islice(recurring(monday() - dt.timedelta(days=14), "weekly"), 80))

    first = max(
        monday(in_days(-365 * 10)),
        min(first, monday() - dt.timedelta(days=14)),
    )
    last = max(first, min(monday(in_days(365 * 10)), last))
    return list(islice(recurring(first, "weekly"), 2 + (last - first).days // 7))


def project_planning(project):
    weeks = _project_weeks([project.id])

    planning = Planning(weeks=weeks)
    planning.add_planned_work_and_milestones(
        project.planned_work.select_related("service_type"),
        project.milestones,
        project.external_work.select_related("service_type"),
    )
    planning.add_worked_hours(LoggedHours.objects.all())
    planning.add_absences(Absence.objects.all())
    planning.add_public_holidays()
    planning.add_milestones(Milestone.objects.all())
    return planning.report()


def _diff_css_class(p, lo, diff):
    if not p and lo:
        return "text-warning"
    if p and not lo:
        return "text-warning"
    if p or lo:
        abs_diff = abs(diff)
        ratio = float(abs_diff / max(p, lo))
        if abs_diff >= 16 or ratio >= 0.2:
            return "text-danger"
        if abs_diff >= 8 or ratio >= 0.1:
            return "text-warning"
    return ""


def planning_vs_logbook(date_range, *, users, for_invoicing=False):
    """Planned and logged hours per customer; the logged hours are the
    worked hours, or the hours for invoicing with ``for_invoicing``"""
    planned = defaultdict(dict)
    logged = defaultdict(dict)

    user_ids = [user.id for user in users]

    seen_weeks = set()

    for customer_id, week, planned_hours in query(
        """
with
planned_per_week as (
    select
        p.customer_id,
        unnest(weeks) as week,
        coalesce(planned_hours / array_length(weeks, 1), hours_per_week) / 5 as hours
    from planning_plannedwork pw
    left join projects_project p on pw.project_id = p.id
    where user_id = any(%s)
),
weeks as (
    select
        date_trunc('week', day) as week,
        count(*) as days
    from generate_series(%s::date, %s::date, '1 day') as day
    where extract(dow from day) between 1 and 5
    group by week
)

select
    customer_id,
    weeks.week,
    sum(hours * weeks.days)
from
    planned_per_week, weeks
where
    planned_per_week.week = weeks.week
group by customer_id, weeks.week
        """,
        [user_ids, *date_range],
    ):
        seen_weeks.add(week)
        planned[customer_id][week] = planned_hours

    for customer_id, week, worked_hours in query(
        """
select
    p.customer_id,
    date_trunc('week', rendered_on) as week,
    sum({}) as hours
from logbook_loggedhours lh
left join projects_service ps on lh.service_id = ps.id
left join projects_project p on ps.project_id = p.id
where
    rendered_by_id = any(%s)
    and rendered_on between %s::date and %s::date
group by customer_id, week
        """.format(
            # Constant SQL, no user input
            "coalesce(hours_for_invoicing, hours)" if for_invoicing else "hours"
        ),
        [user_ids, *date_range],
    ):
        seen_weeks.add(week)
        logged[customer_id][week] = worked_hours

    customers = {
        customer.id: customer
        for customer in Organization.objects.filter(
            id__in=planned.keys() | logged.keys()
        )
    }
    weeks = sorted(seen_weeks)

    def _customer(planned, logged):
        ret = []
        for customer_id in planned.keys() | logged.keys():
            p = sum(planned[customer_id].values(), Z1)
            lo = sum(logged[customer_id].values(), Z1)
            diff = lo - p
            ret.append({
                "customer": customers[customer_id],
                "per_week": [
                    {
                        "week": week,
                        "planned": planned[customer_id].get(week),
                        "logged": logged[customer_id].get(week),
                    }
                    for week in weeks
                ],
                "planned": p,
                "logged": lo,
                "diff": diff,
                "css_class": _diff_css_class(p, lo, diff),
            })
        return sorted(ret, key=lambda row: -abs(row["diff"]))

    ret = {
        "per_customer": _customer(planned, logged),
        "weeks": weeks,
    }
    ret["planned"] = sum((c["planned"] for c in ret["per_customer"]), Z1)
    ret["logged"] = sum((c["logged"] for c in ret["per_customer"]), Z1)
    ret["diff"] = ret["logged"] - ret["planned"]

    total_planned = ret["planned"]
    total_logged = ret["logged"]
    ret["overall_ratio"] = (
        (total_logged / total_planned * 100).quantize(Z0) if total_planned else None
    )
    for c in ret["per_customer"]:
        _add_allocation(c, total_planned, total_logged)
    return ret


def _add_allocation(c, total_planned, total_logged):
    if total_planned and total_logged and c["planned"]:
        ratio = (c["logged"] / total_logged) / (c["planned"] / total_planned) * 100
        c["allocation"] = ratio.quantize(Z0)
        dev = abs(ratio - 100).quantize(Z0)
    elif c["logged"]:
        # Time logged with no planned allocation — maximally over-served
        c["allocation"] = None
        dev = Decimal(9999)
    else:
        c["allocation"] = Decimal(0).quantize(Z0)
        dev = Decimal(100)
    # Marginal threshold uses a square-root curve so it scales with the
    # dataset without growing too fast: ~1.6h for a single week (40h),
    # ~25h for a team-year (10 000h). Clients below this are visually
    # de-emphasised since their allocation ratio is noise, not signal.
    marginal_threshold = total_planned.sqrt() * Decimal("0.25")
    c["allocation_marginal"] = c["planned"] < marginal_threshold
    if dev >= 20:
        c["allocation_css_class"] = "text-danger"
    elif dev >= 10:
        c["allocation_css_class"] = "text-warning"
    else:
        c["allocation_css_class"] = ""


def campaign_planning(campaign):
    projects = Project.objects.filter(campaign=campaign)
    weeks = _project_weeks([project.id for project in projects])

    planning = Planning(weeks=weeks, projects=projects)

    planning.add_planned_work_and_milestones(
        PlannedWork.objects.filter(project__campaign=campaign).select_related(
            "service_type"
        ),
        Milestone.objects.filter(project__campaign=campaign),
        ExternalWork.objects.filter(project__campaign=campaign).select_related(
            "service_type"
        ),
    )
    planning.add_worked_hours(LoggedHours.objects.all())
    planning.add_absences(Absence.objects.all())
    planning.add_public_holidays()
    planning.add_milestones(Milestone.objects.all())
    return planning.report()
