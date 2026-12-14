import datetime as dt
import math
import random
from itertools import chain

from django.utils import timezone

from workbench.accounts.features import FEATURES
from workbench.accounts.models import (
    API_TOKEN_LIFETIME,
    IDEMPOTENCY_KEY_LIFETIME,
    APIToken,
    CoffeePairings,
    IdempotencyKey,
    User,
)
from workbench.tools.mails import render_mail


CANDIDATES = 20
WISHES = [
    "I have measured out my life with coffee spoons. – T. S. Eliot",
    (
        "Coffee should be black as hell, strong as death and sweet as love."
        " – Turkish proverb"
    ),
    (
        "Ah! How sweet coffee tastes! Lovelier than a thousand kisses."
        " – Bach, Coffee Cantata"
    ),
    "This is – excuse me – a damn fine cup of coffee. – Agent Cooper, Twin Peaks",
    "Mmm… donuts. – Homer Simpson",
    "The optimist sees the donut, the pessimist sees the hole.",
    "No agenda, no minutes, no action items. Just coffee.",
    "The only meeting nobody has to prepare for.",
    "Today’s sprint goal: one coffee, one donut, one good conversation.",
    "Ask what they’re working on. Then ask what they’d rather be working on.",
    "Decaf is fine too. We don’t judge. Much.",
    "A donut a fortnight keeps the silos away.",
    "Status update: caffeinating.",
    "Find out something about each other that isn’t in Workbench.",
    "Bring questions, leave with crumbs.",
    "Tea. Earl Grey. Hot. – Captain Picard",
    ("…a liquid that was almost, but not quite, entirely unlike tea. – Douglas Adams"),
    "It’s always tea-time. – The Hatter, Alice in Wonderland",
    "And is there honey still for tea? – Rupert Brooke",
    (
        "You can never get a cup of tea large enough or a book long enough to suit"
        " me. – C. S. Lewis"
    ),
    "Time for a little something. – Winnie-the-Pooh",
    "C is for cookie, that’s good enough for me. – Cookie Monster",
    "Tea drinkers welcome. Donuts are neutral ground.",
]
# Everyone has read these many times, they appear less often
OLD_WISHES = [
    "I hope you’ll enjoy it :-)",
    "But even a bad cup of coffee is better than no coffee at all. – David Lynch",
    "You can’t buy happiness but you can buy coffee and that’s pretty close.",
    "What goes best with a cup of coffee? Another cup. – Henry Rollins",
    "Life is too short for bad coffee.",
    "May your coffee be strong and your monday be short.",
    "Time to drink some coffee.",
    "Drink coffee. Do stupid things faster with more energy.",
]
OLD_WISHES_WEIGHT = 0.2


def random_wish():
    return random.choices(
        WISHES + OLD_WISHES,
        weights=[1] * len(WISHES) + [OLD_WISHES_WEIGHT] * len(OLD_WISHES),
    )[0]


def generate_pairings(users):
    randomized = random.sample(users, len(users))

    while randomized:
        if len(randomized) == 3:
            yield (
                randomized,
                [
                    tuple(sorted((randomized[0].id, randomized[1].id))),
                    tuple(sorted((randomized[0].id, randomized[2].id))),
                    tuple(sorted((randomized[1].id, randomized[2].id))),
                ],
            )
            break

        else:
            group, randomized = randomized[:2], randomized[2:]
            yield group, [tuple(sorted((group[0].id, group[1].id)))]


def rating(pairing, previous):
    """The lower the rating value is the better"""
    current = set(chain.from_iterable(pair[1] for pair in pairing))
    overlaps = current & set(previous)
    if overlaps:
        return sum(math.pow(0.97, previous[overlap] / 86400) for overlap in overlaps)
    return 0.0


def prune_api_tokens():
    """Expired tokens are kept for a while (e.g. to see them on the tokens
    page or to refresh them), then deleted"""
    APIToken.objects.filter(
        expires_at__lte=timezone.now() - API_TOKEN_LIFETIME
    ).delete()


def coffee_invites():
    today = dt.date.today()
    # Every other Monday: ISO week numbers would send two weeks in a row
    # after years with 53 weeks, weeks counted since 0001-01-01 (a Monday)
    # don't
    if today.weekday() != 0 or today.toordinal() // 7 % 2 == 0:
        return
    users = [user for user in User.objects.active() if user.features[FEATURES.COFFEE]]

    if len(users) < 2:
        # :-(
        return

    now = timezone.now()
    previous = {
        tuple(sorted(pairing.users)): (now - pairing.created_at).total_seconds()
        for pairing in CoffeePairings.objects.order_by("created_at")
    }

    # Generate $CANDIDATES candidate pairings
    candidates = [list(generate_pairings(users)) for _ in range(CANDIDATES)]

    # Rate the candidates
    rated_candidates = sorted(
        (rating(candidate, previous), candidate) for candidate in candidates
    )

    # Select the pairing with the best (lowest) rating
    best_pairing = rated_candidates[0][1]

    # from pprint import pprint
    # pprint(previous)
    # pprint(rated_candidates)

    error = None
    for group, pairs in best_pairing:
        for pair in pairs:
            CoffeePairings.objects.create(users=pair)
        try:
            render_mail(
                "accounts/coffee_mail",
                {
                    "group": group,
                    "names": ", ".join(user.get_full_name() for user in group),
                    "wish": random_wish(),
                },
                to=[user.email for user in group],
                reply_to=[user.email for user in group],
            ).send()
        except Exception as exc:  # noqa: BLE001
            # Invite the others, fail afterwards
            error = error or exc
    if error:
        raise error


def _first_of_month(day, months):
    month = day.month - 1 + months
    return dt.date(day.year + month // 12, month % 12 + 1, 1)


def _anniversary(date_of_employment, year):
    try:
        return date_of_employment.replace(year=year)
    except ValueError:  # 29th of February
        return dt.date(year, 2, 28)


def work_anniversaries_notice():
    """5/10/15/etc work anniversaries, each announced once: in the mail of
    the 1st of the month whose following three months first contain it,
    that is after the 1st of the month after next until the 1st of the
    month three months ahead (inclusive)"""
    today = dt.date.today()
    if today.day != 1:
        return

    after, until = _first_of_month(today, 2), _first_of_month(today, 3)
    users = [
        (user, years)
        for user in User.objects.active().filter(date_of_employment__isnull=False)
        for year in sorted({after.year, until.year})
        if after < _anniversary(user.date_of_employment, year) <= until
        and (years := year - user.date_of_employment.year) >= 5
        and years % 5 == 0
    ]

    if users:
        render_mail(
            "accounts/work_anniversaries_notice",
            {"users": users},
            to=[
                user.email
                for user in User.objects.with_feature(FEATURES.PERSONNEL_ADMINISTRATION)
            ],
        ).send()


def prune_idempotency_keys():
    """Retries get the stored response for a day, see
    ``workbench.accounts.idempotency``"""
    IdempotencyKey.objects.filter(
        created_at__lt=timezone.now() - IDEMPOTENCY_KEY_LIFETIME
    ).delete()
