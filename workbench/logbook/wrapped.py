"""
Workbench Wrapped: a playful look back at a year of logged hours

Entries, hours, words, projects, customers and habits, without money.
Personal figures are only shown to the person themselves, the team card has
company-wide totals.
"""

import datetime as dt
import random
import re
from collections import Counter, defaultdict

from django.db.models import Count, Sum
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from workbench.accounts.models import User
from workbench.awt.models import Absence
from workbench.logbook.celebrations import FALLBACK_EMOJI, INTERNAL_TYPE_EMOJIS
from workbench.logbook.models import LoggedHours
from workbench.projects.models import Project
from workbench.services.models import ServiceType
from workbench.tools.formats import Z1


# The dashboard links it from December 10 to January 10 (``offered_year()``),
# the page works without
ON_DASHBOARD = True

# Walking from Zurich to Bern takes about 30 hours
HIKE_HOURS = 30


WORD_RE = re.compile(r"[^\W\d_][\w'’-]*[^\W_]", re.UNICODE)

# Words which tell nothing about the work (German and English)
STOPWORDS = {
    "aber",
    "alle",
    "allem",
    "allen",
    "aller",
    "alles",
    "also",
    "auch",
    "auf",
    "aus",
    "bei",
    "beim",
    "bin",
    "bis",
    "bist",
    "da",
    "dabei",
    "damit",
    "dann",
    "dar",
    "darauf",
    "das",
    "dass",
    "dem",
    "den",
    "denn",
    "der",
    "des",
    "dessen",
    "die",
    "dies",
    "diese",
    "diesem",
    "diesen",
    "dieser",
    "dieses",
    "doch",
    "dort",
    "durch",
    "ein",
    "eine",
    "einem",
    "einen",
    "einer",
    "eines",
    "etc",
    "etwas",
    "für",
    "gem",
    "gemäss",
    "gegen",
    "hat",
    "hatte",
    "hier",
    "ihr",
    "ihre",
    "im",
    "in",
    "ins",
    "ist",
    "jetzt",
    "kein",
    "keine",
    "mal",
    "man",
    "mehr",
    "mit",
    "nach",
    "neu",
    "neue",
    "neuen",
    "neuer",
    "noch",
    "nur",
    "ob",
    "oder",
    "ohne",
    "per",
    "pro",
    "sich",
    "sie",
    "sind",
    "so",
    "sowie",
    "und",
    "uns",
    "unter",
    "vom",
    "von",
    "vor",
    "war",
    "was",
    "weg",
    "wegen",
    "weil",
    "wenn",
    "wer",
    "wie",
    "wieder",
    "wir",
    "wird",
    "zu",
    "zum",
    "zur",
    "zwischen",
    "about",
    "after",
    "and",
    "are",
    "but",
    "for",
    "from",
    "into",
    "not",
    "now",
    "off",
    "one",
    "out",
    "the",
    "their",
    "them",
    "then",
    "this",
    "that",
    "via",
    "were",
    "what",
    "when",
    "which",
    "will",
    "with",
    "without",
    "your",
}

# How people log: the first rule which applies wins
ANIMALS = [
    ("squirrel", "🐿️", lambda f: f["late"] >= 0.3),
    ("owl", "🦉", lambda f: f["evening"] >= 0.15),
    ("rooster", "🐓", lambda f: f["morning"] >= 0.1),
    ("beaver", "🦫", lambda f: f["top_share"] >= 0.35),
    ("hummingbird", "🐦", lambda f: f["projects_per_day"] >= 6.5),
    ("ant", "🐜", lambda f: f["streak"] >= 30),
    ("dolphin", "🐬", lambda f: True),
]


def animal_texts():
    return {
        "owl": (
            _("Owl"),
            _("You log when others are asleep. The logbook never closes for you."),
        ),
        "rooster": (
            _("Rooster"),
            _("The day has barely started and your entries are in already."),
        ),
        "squirrel": (
            _("Squirrel"),
            _(
                "You gather your work first and log it later, all at once."
                " Hopefully you find all the nuts again."
            ),
        ),
        "beaver": (
            _("Beaver"),
            _("One project, one dam, built with devotion all year long."),
        ),
        "hummingbird": (
            _("Hummingbird"),
            _("Several projects a day, from flower to flower, never tired."),
        ),
        "ant": (
            _("Ant"),
            _("Day after day, entry after entry, never a gap in the trail."),
        ),
        "dolphin": (
            _("Dolphin"),
            _("Playful, social and always where the team is."),
        ),
    }


def default_year(today=None):
    """The current year from November on, the year before until then"""
    today = today or dt.date.today()
    return today.year if today.month >= 11 else today.year - 1


def offered_year(today=None):
    """The dashboard offers Workbench Wrapped from December 10 to January 10"""
    if not ON_DASHBOARD:
        return None
    today = today or dt.date.today()
    if (today.month, today.day) >= (12, 10) or (today.month, today.day) <= (1, 10):
        return default_year(today)
    return None


def words(description):
    return [
        word
        for word in (w.lower().strip("'’-") for w in WORD_RE.findall(description))
        if len(word) >= 4 and word not in STOPWORDS
    ]


def longest_streak(days):
    """The longest run of weekdays with entries; weekends don't break it"""
    longest = current = 0
    previous = None
    for day in sorted(d for d in days if d.weekday() < 5):
        if previous and (day - previous).days == (3 if day.weekday() == 0 else 1):
            current += 1
        else:
            current = 1
        longest = max(longest, current)
        previous = day
    return longest


def personal(user, year):
    entries = list(
        LoggedHours.objects
        .filter(rendered_by=user, rendered_on__year=year)
        .order_by("rendered_on", "created_at")
        .values(
            "rendered_on",
            "created_at",
            "description",
            "hours",
            "service__effort_type",
            "service__project",
            "service__project__type",
            "service__project__internal_type__name",
            "service__project__customer__name",
        )
    )
    if not entries:
        return None

    tz = timezone.get_current_timezone()
    count = len(entries)
    days = Counter(e["rendered_on"] for e in entries)
    # Entries per day with entries, by weekday: the most chopped-up day
    weekday_days = Counter(day.weekday() for day in days)
    chopped = {
        weekday: sum(n for day, n in days.items() if day.weekday() == weekday)
        / weekday_days[weekday]
        for weekday in weekday_days
    }
    projects = Counter(e["service__project"] for e in entries)
    hours = sum((e["hours"] for e in entries), Z1)
    hours_by_day = Counter()
    # Internal projects and our own organization are no fun to be loyal to
    customers = Counter()
    project_weeks = defaultdict(set)
    projects_by_day = defaultdict(set)
    hours_of_day = Counter()
    delays = []
    word_counter = Counter()
    descriptions = Counter()
    for e in entries:
        hours_by_day[e["rendered_on"]] += e["hours"]
        projects_by_day[e["rendered_on"]].add(e["service__project"])
        if e["service__project__type"] != Project.INTERNAL:
            customers[e["service__project__customer__name"]] += 1
            project_weeks[e["service__project"]].add(e["rendered_on"].isocalendar()[:2])
        created = e["created_at"].astimezone(tz)
        hours_of_day[created.hour] += 1
        delays.append((created.date() - e["rendered_on"]).days)
        word_counter.update(words(e["description"]))
        descriptions[e["description"].strip()] += 1

    # Customer names aren't favorite words, the sayings name customers too
    for name in {e["service__project__customer__name"] for e in entries}:
        for word in words(name):
            del word_counter[word]

    project_info = Project.objects.select_related("customer").in_bulk(projects)
    top_count = projects.most_common(1)[0][1]
    longest_day, longest_hours = max(
        hours_by_day.items(), key=lambda item: (item[1], item[0])
    )

    evening = sum(n for h, n in hours_of_day.items() if h >= 19 or h < 5) / count
    morning = sum(n for h, n in hours_of_day.items() if 5 <= h < 8) / count
    late = sum(1 for d in delays if d >= 3) / count
    streak = longest_streak(days)
    features = {
        "evening": evening,
        "morning": morning,
        "late": late,
        "top_share": top_count / count,
        "projects_per_day": sum(len(p) for p in projects_by_day.values())
        / len(projects_by_day),
        "streak": streak,
    }
    key, emoji = next((key, emoji) for key, emoji, test in ANIMALS if test(features))
    name, text = animal_texts()[key]

    favorite_hour = hours_of_day.most_common(1)[0][0]
    max_delay = max(delays)
    weekday_names = [date_format(dt.date(2024, 1, 1 + i), "l") for i in range(7)]

    repeated = [(d, n) for d, n in descriptions.most_common(1) if n > 1 and d]

    return {
        "count": count,
        "hours": hours,
        "hikes": hours / HIKE_HOURS,
        "longest_day": longest_day,
        "longest_hours": longest_hours,
        "first": entries[0],
        "words": [word for word, n in word_counter.most_common(4)],
        "customers": [name for name, n in customers.most_common(3)],
        "loyal_project": loyal_project(project_weeks, projects, project_info),
        "roles": roles(entries),
        "internal": internal(entries, year),
        "animal": {"key": key, "emoji": emoji, "name": name},
        "animal_text": text,
        "weekdays": [
            {
                "name": weekday_names[i],
                "percent": round(100 * chopped.get(i, 0) / max(chopped.values())),
            }
            for i in range(7)
            if i < 5 or i in chopped
        ],
        "chopped_weekday": weekday_names[max(chopped, key=chopped.get)],
        "calm_weekday": calm_weekday(chopped, weekday_days, weekday_names),
        "weekend": weekday_days[5] + weekday_days[6],
        "favorite_hour": favorite_hour,
        "max_delay": max_delay,
        "streak": streak,
        "repeated": repeated[0] if repeated else None,
        "vacation_days": Absence.objects.filter(
            user=user, reason=Absence.VACATION, starts_on__year=year
        ).aggregate(days=Sum("days"))["days"],
        "buddy": buddy(user, year, list(projects)),
    }


def calm_weekday(chopped, weekday_days, weekday_names):
    """The weekday with the fewest entries per day (most room for project
    work), of the weekdays worked at least five times"""
    candidates = [d for d in chopped if d < 5 and weekday_days[d] >= 5]
    if len(candidates) < 2:
        return None
    return weekday_names[min(candidates, key=chopped.get)]


def service_type(effort_type, titles):
    """The service type of an effort type (free text, maybe of an older
    title), or None for flat rates and services without effort type"""
    effort_type = effort_type.strip().lower()
    if not effort_type:
        return None
    if effort_type in titles:
        return titles[effort_type]
    return next(
        (
            title
            for lower, title in titles.items()
            if lower.startswith(effort_type) or effort_type.startswith(lower)
        ),
        None,
    )


def roles(entries):
    """The main and the side role: service types with the most hours, if
    they cover at least a tenth of the hours"""
    titles = {
        title.lower(): title
        for title in ServiceType.objects.values_list("title", flat=True)
    }
    hours = Counter()
    for e in entries:
        if title := service_type(e["service__effort_type"], titles):
            hours[title] += e["hours"]
    total = sum(hours.values(), Z1)
    if not total or total < sum((e["hours"] for e in entries), Z1) / 10:
        return None
    return [title for title, value in hours.most_common(2)]


def internal(entries, year):
    """The internal type where the person went furthest beyond the average:
    its share of the person's internal hours compared with its share of
    everyone's, at least 8 hours. The internal type with the most hours
    company-wide (the catch-all everybody has) is left out"""
    mine = Counter()
    for e in entries:
        # Only internal projects, like everyone's below
        if e["service__project__type"] == Project.INTERNAL and (
            name := e["service__project__internal_type__name"]
        ):
            mine[name] += e["hours"]
    company = dict(
        LoggedHours.objects
        .filter(
            rendered_on__year=year,
            service__project__type=Project.INTERNAL,
            service__project__internal_type__isnull=False,
        )
        .values("service__project__internal_type__name")
        .annotate(hours=Sum("hours"))
        .values_list("service__project__internal_type__name", "hours")
    )
    if not mine or not company:
        return None
    catch_all = max(company, key=company.get)
    mine_total = sum(mine.values(), Z1)
    company_total = sum(company.values(), Z1)
    factors = {
        name: (hours / mine_total) / (company[name] / company_total)
        for name, hours in mine.items()
        if name != catch_all and hours >= 8
    }
    if not factors or factors[name := max(factors, key=factors.get)] < 1:
        return None
    return {
        "name": name,
        "emoji": INTERNAL_TYPE_EMOJIS.get(name, FALLBACK_EMOJI),
        "factor": factors[name],
    }


def loyal_project(project_weeks, projects, project_info):
    """The project with entries in the most weeks"""
    if not project_weeks:
        return None
    pk = max(project_weeks, key=lambda p: (len(project_weeks[p]), projects[p]))
    return {"project": project_info[pk], "weeks": len(project_weeks[pk])}


def buddy(user, year, projects):
    """The colleague sharing the most projects, weighted by their entries;
    internal projects are shared by everyone, they don't count"""
    others = (
        LoggedHours.objects
        .filter(rendered_on__year=year, service__project__in=projects)
        .exclude(service__project__type=Project.INTERNAL)
        .exclude(rendered_by=user)
        .filter(rendered_by__is_active=True)
        .values("rendered_by")
        .annotate(
            projects=Count("service__project", distinct=True), entries=Count("id")
        )
        .order_by("-projects", "-entries")
    )
    if not (best := others.first()):
        return None
    return User.objects.get(pk=best["rendered_by"])


def team(year):
    entries = LoggedHours.objects.filter(rendered_on__year=year)
    word_counter = Counter()
    customers = set()
    for description, customer in entries.values_list(
        "description", "service__project__customer__name"
    ).iterator():
        word_counter.update(words(description))
        customers.add(customer)
    # Customer names aren't favorite words, like in personal()
    for name in customers:
        for word in words(name):
            del word_counter[word]
    return {
        "hours": entries.aggregate(hours=Sum("hours"))["hours"] or Z1,
        "people": entries.values("rendered_by").distinct().count(),
        "words": [word for word, n in word_counter.most_common(3)],
    }


def sayings(stats, year, seed):
    """Silly advice for the year to come, built from the person's year"""
    facts = {
        "year": year + 1,
        "word": "«{}»".format(stats["words"][0] if stats["words"] else _("coffee")),
        "animal": stats["animal"]["name"],
        "weekday": stats["chopped_weekday"],
        "customer": stats["customers"][0] if stats["customers"] else "",
        # The first name, if there is one
        "buddy": next(iter(stats["buddy"].get_full_name().split()), "")
        if stats["buddy"]
        else "",
        "streak": stats["streak"],
    }
    templates = [
        _("%(year)s: less %(word)s, more ice cream."),
        _(
            "Prophecy for %(year)s: %(word)s will appear to you in a dream."
            " Log it as internal."
        ),
        _("Your horoscope for %(year)s: Mercury is retrograde, %(word)s is not."),
        _("As %(animal)s always says: whoever logs early has the evening off."),
        _(
            "In %(year)s, %(word)s finally writes back. Probably with a"
            " follow-up question."
        ),
        _(
            "When %(weekday)s gets too chopped up, simply pretend it's"
            " Saturday. Then log it anyway."
        ),
        _(
            "Your lucky number for %(year)s: 0.1h. Your lucky word: %(word)s."
            " Your lucky animal, obviously: %(animal)s."
        ),
        _(
            "The stars say: in %(year)s you'll finally find the service you"
            " should have logged that on."
        ),
        _(
            "New year's resolution: %(streak)s days off in a row. The"
            " logbook can take it."
        ),
        _("In %(year)s, %(weekday)s will be renamed %(word)sday. Nobody will notice."),
    ]
    if facts["customer"]:
        templates.append(
            _("%(customer)s calls. It's about %(word)s. Of course it's about %(word)s.")
        )
    if facts["buddy"]:
        templates.append(
            _(
                "%(buddy)s owes you a coffee. Or you owe %(buddy)s one. The"
                " logbook won't say."
            )
        )
    texts = [t % facts for t in templates]
    random.Random(seed).shuffle(texts)
    return texts
