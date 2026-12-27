import datetime as dt
import hashlib
import re
import secrets
from decimal import ROUND_UP, Decimal
from functools import total_ordering

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.db import connections, models
from django.db.models import Count, Q, Sum
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.crypto import get_random_string
from django.utils.functional import cached_property
from django.utils.translation import gettext, gettext_lazy as _

from workbench.accounts.features import FEATURES, F
from workbench.reporting.utils import sum_of
from workbench.tools.formats import Z1
from workbench.tools.models import Model, MoneyField
from workbench.tools.urls import model_urls
from workbench.tools.validation import in_days, logbook_lock, monday


KNOWN_FEATURES = {getattr(FEATURES, attr) for attr in dir(FEATURES) if attr.isupper()}


class UnknownFeature(Exception):
    pass


class UserFeatures:
    def __init__(self, *, features):
        self.features = set(features)

    def __getattr__(self, key):
        # Templates use the names, the values may differ (see FEATURES)
        if key in FEATURES.__members__:
            key = FEATURES[key].value
        try:
            setting = settings.FEATURES[key]
        except KeyError:
            if key not in KNOWN_FEATURES:
                raise UnknownFeature("Unknown feature: %r" % key) from None

            return False
        if setting is F.ALWAYS:
            return True
        if setting is F.NEVER:
            return False
        if setting is F.USER:
            return key in self.features

        raise ValueError(f"Unknown setting value {setting} for {key}")

    __getitem__ = __getattr__


# Added to the mails which reach admins in place of bookkeeping
# (``bookkeeping_or_admins()``)
ADMIN_FALLBACK_NOTE = _(
    "You receive this mail as an admin because nobody has the feature"
    " bookkeeping. Give it to someone or reassign the projects and invoices of"
    " the people who left."
)


class UserManager(BaseUserManager):
    def create_user(self, email, password):
        """
        Creates and saves a User with the given email, date of birth.
        """
        if not email:
            raise ValueError("Users must have an email address")

        from workbench.awt.models import WorkingTimeModel

        user = self.model(
            email=self.normalize_email(email),
            working_time_model=WorkingTimeModel.objects.first(),
        )
        user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password):
        """
        Creates and saves a superuser with the given email, date of birth.
        """
        from workbench.awt.models import WorkingTimeModel

        user = self.model(
            email=self.normalize_email(email),
            working_time_model=WorkingTimeModel.objects.first(),
            is_admin=True,
        )
        user.set_unusable_password()
        user.save(using=self._db)
        return user

    def choices(self, *, collapse_inactive, myself=False, include=None):
        """Choices for filters; anonymized users aren't listed, nobody knows
        who they were (the collapsed inactive users include them), except
        ``include`` (the ID in the query string, links filter by them)"""
        users = {True: [], False: []}
        include = int(include) if str(include or "").isdecimal() else None
        for user in self.filter(Q(anonymized_on=None) | Q(pk=include)):
            users[user.is_active].append((user.id, user.get_full_name()))
        choices = [("", _("All users"))]
        if myself:
            choices.append((-1, _("Show mine only")))
        if collapse_inactive:
            choices.append((0, _("Inactive users")))
        choices.append((_("Active"), users[True]))
        if users[False] and not collapse_inactive:
            choices.append((_("Inactive"), users[False]))
        return choices

    def active_choices(self, *, include=None):
        users = {True: [], False: []}
        for user in self.filter(Q(is_active=True) | Q(pk=include)):
            users[user.is_active].append((user.id, user.get_full_name()))
        return users[False] + [(_("Active"), users[True])]

    def active(self):
        return self.filter(is_active=True)

    def with_feature(self, feature):
        """Active users who have the feature"""
        return [user for user in self.active() if user.features[feature]]

    def bookkeeping_or_admins(self):
        """The people with bookkeeping, or the admins if nobody has
        bookkeeping (mails reaching them this way say so,
        ``ADMIN_FALLBACK_NOTE``)"""
        return self.with_feature(FEATURES.BOOKKEEPING) or list(
            self.active().filter(is_admin=True)
        )

    def responsible(self, user):
        """The user, or the people with bookkeeping (else the admins) if the
        user has left (mails about their projects and invoices which should
        have been reassigned)"""
        if user.is_active:
            return [user]
        return self.bookkeeping_or_admins()

    def via_admins(self, user):
        """Whether mails about the user's projects and invoices go to the
        admins: the user has left and nobody has bookkeeping"""
        return not user.is_active and not self.with_feature(FEATURES.BOOKKEEPING)

    def by_short_name(self, short_name):
        """Users with this short name (case-insensitive, unique); a blank
        short name identifies nobody, anonymized users are ``#17`` (as
        output by ``get_short_name()``)"""
        if match := re.fullmatch(r"#([0-9]+)", short_name):
            return self.filter(pk=match[1], anonymized_on__isnull=False)
        return self.exclude(_short_name="").filter(_short_name__iexact=short_name)


@model_urls
@total_ordering
class User(Model, AbstractBaseUser):
    USERNAME_FIELD = "email"

    email = models.EmailField(_("email"), max_length=254, unique=True)
    is_active = models.BooleanField(_("is active"), default=True)
    is_admin = models.BooleanField(_("is admin"), default=False)

    # Blank only for anonymized users, their names are placeholders
    _short_name = models.CharField(_("initials"), max_length=30)
    _full_name = models.CharField(_("full name"), max_length=200)

    language = models.CharField(
        _("language"), max_length=10, choices=settings.LANGUAGES
    )
    working_time_model = models.ForeignKey(
        "awt.WorkingTimeModel",
        on_delete=models.PROTECT,
        verbose_name=_("working time model"),
    )
    planning_hours_per_day = models.DecimalField(
        _("planning hours per day"),
        default=8,
        max_digits=5,
        decimal_places=2,
        help_text=_("How many hours are available for freely planning projects?"),
    )
    person = models.OneToOneField(
        "contacts.Person",
        on_delete=models.PROTECT,
        blank=True,
        null=True,
        verbose_name=_("person"),
    )
    _features = ArrayField(
        models.CharField(max_length=50),
        verbose_name=_("features"),
        blank=True,
        null=True,
        default=list,
    )
    date_of_employment = models.DateField(
        _("date of employment"), blank=True, null=True
    )
    token = models.CharField(_("token"), max_length=100, editable=False)
    specialist_field = models.ForeignKey(
        "SpecialistField",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("specialist field"),
    )
    portrait_url = models.URLField(
        _("portrait URL"),
        blank=True,
        help_text=_(
            "Public image URL used in transactional mails (e.g. newsletter"
            " onboarding) when this user is the primary contact."
        ),
    )

    # Anonymizing users who left, see ``workbench.accounts.anonymize``
    deactivated_on = models.DateField(
        _("deactivated on"), blank=True, null=True, editable=False
    )
    anonymize_on = models.DateField(
        _("anonymize on"), blank=True, null=True, editable=False
    )
    anonymized_on = models.DateField(
        _("anonymized on"), blank=True, null=True, editable=False
    )

    pinned_projects = models.ManyToManyField(
        "projects.Project", blank=True, verbose_name=_("pinned projects")
    )
    pinned_services = models.ManyToManyField(
        "projects.Service", blank=True, verbose_name=_("pinned services")
    )

    objects = UserManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower("_short_name"),
                condition=~Q(_short_name=""),
                name="accounts_user_unique_short_name_ci",
                violation_error_message=_("This short name is already taken."),
            ),
        ]
        ordering = ("_full_name",)
        verbose_name = _("user")
        verbose_name_plural = _("users")

    def clean(self):
        super().clean()
        if self.is_active and self.anonymized_on:
            raise ValidationError({
                "is_active": _("Anonymized users cannot be reactivated.")
            })

    def save(self, *args, **kwargs):
        if not self.token:
            self.cycle_token(save=False)
        update_fields = kwargs.get("update_fields")
        changed = []
        if update_fields is None or "is_active" in update_fields:
            if changed := self._track_deactivation():
                if not self.is_active and "deactivated_on" in changed:
                    # Reactivated users don't get their old timer token back
                    self.cycle_token(save=False)
                    changed = [*changed, "token"]
                if update_fields is not None:
                    kwargs["update_fields"] = {*update_fields, *changed}
        result = super().save(*args, **kwargs)
        if not self.is_active and "deactivated_on" in changed:
            # Reactivated users don't get their old tokens back
            self.api_tokens.all().delete()
        return result

    save.alters_data = True

    def _track_deactivation(self):
        """Deactivating starts the ten years until the anonymization,
        reactivating stops it; anonymized users stay inactive"""
        before = (
            User.objects.filter(pk=self.pk).values("is_active", "anonymized_on").first()
            if self.pk
            else None
        )
        if self.is_active:
            if self.anonymized_on or (before and before["anonymized_on"]):
                raise ValidationError(_("Anonymized users cannot be reactivated."))
            if self.deactivated_on or self.anonymize_on:
                self.deactivated_on = self.anonymize_on = None
                return ["deactivated_on", "anonymize_on"]
        elif before is None or before["is_active"]:
            self.deactivated_on = dt.date.today()
            return ["deactivated_on"]
        return []

    def cycle_token(self, *, save=True):
        self.token = f"{get_random_string(60)}-{self.pk}"
        if save:
            self.save()

    def get_full_name(self):
        if self.anonymized_on:
            return gettext("Anonymized user %s") % self.pk
        return self._full_name

    def get_short_name(self):
        if self.anonymized_on:
            return f"#{self.pk}"
        return self._short_name

    def __str__(self):
        return self.get_full_name()

    def __lt__(self, other):
        return (
            self.get_full_name() < other.get_full_name()
            if isinstance(other, User)
            else 1
        )

    def get_absolute_url(self):
        return self.urls["detail"] if self.pk else "/"

    def has_perm(self, perm, obj=None):
        """Does the user have a specific permission?"""
        # Simplest possible answer: Yes, always
        return True

    def has_module_perms(self, app_label):
        """Does the user have permissions to view the app `app_label`?"""
        # Simplest possible answer: Yes, always
        return True

    @property
    def is_staff(self):
        """Is the user a member of staff?"""
        # Simplest possible answer: All admins are staff
        return self.is_admin

    @cached_property
    def hours(self):
        week_from = monday()
        per_day = {
            row["rendered_on"]: row["hours__sum"]
            for row in self.loggedhours
            # Hours may be logged ahead, next week's don't count
            .filter(
                rendered_on__gte=week_from,
                rendered_on__lt=week_from + dt.timedelta(days=7),
            )
            .order_by()
            .values("rendered_on")
            .annotate(Sum("hours"))
        }

        target = self.hours_targets
        return {
            "today": per_day.get(dt.date.today(), Decimal("0.0")),
            "week": sum(per_day.values(), Decimal("0.0")),
            "week_from": week_from,
            "today_target": target and target[0],
            "week_target": target and target[1],
        }

    @cached_property
    def hours_targets(self):
        """Hours per day and per week according to the working time model and
        the current employment. Part-time work means fewer days, a day still
        has the full hours. Absences and holidays are ignored."""
        from workbench.awt.models import Year

        today = dt.date.today()
        employment = self.employments.filter(
            date_from__lte=today, date_until__gte=today
        ).first()
        year = Year.objects.filter(
            working_time_model=self.working_time_model_id, year=today.year
        ).first()
        if not employment or not year or year.working_time_per_day <= 0:
            return None
        return (
            year.working_time_per_day.quantize(Decimal("0.0")),
            (5 * year.working_time_per_day * employment.percentage / 100).quantize(
                Decimal("0.0")
            ),
        )

    @cached_property
    def active_projects(self):
        from workbench.projects.models import Project

        pinned = [
            obj.project
            for obj in self.pinned_projects.through.objects
            .filter(user=self)
            .select_related(
                "project__customer",
                "project__contact__organization",
                "project__owned_by",
            )
            .order_by("pk")
        ]
        for project in pinned:
            project.is_pinned = True

        return [
            *pinned,
            *Project.objects
            .filter(
                Q(
                    closed_on__isnull=True,
                    id__in=self.loggedhours
                    .filter(rendered_on__gte=in_days(-3))
                    .values("service__project")
                    .annotate(Count("id"))
                    .filter(id__count__gte=3)
                    .values("service__project"),
                )
                | Q(
                    id__in=self.loggedhours.filter(
                        rendered_on__gte=dt.date.today()
                    ).values("service__project")
                )
            )
            .exclude(id__in=[project.pk for project in pinned])
            .select_related("customer", "contact__organization", "owned_by"),
        ]

    @cached_property
    def features(self):
        return UserFeatures(features=self._features)

    @cached_property
    def latest_created_at(self):
        # Entries logged ahead count until the end of today (e.g. a stop
        # set a few minutes ahead), not those of later days
        until = timezone.make_aware(
            dt.datetime.combine(dt.date.today() + dt.timedelta(days=1), dt.time.min)
        )
        with connections["default"].cursor() as cursor:
            cursor.execute(
                """
with sq as (
    -- created_at of logged hours with no linked timestamp
    select max(created_at) as created_at
    from logbook_loggedhours
    where rendered_on=%s and rendered_by_id=%s and id not in (
        select logged_hours_id from timer_timestamp
        where logged_hours_id is not NULL
    )

    union all

    -- the end of the latest break (not of those of later days)
    select max(ends_at) as created_at
    from logbook_break
    where user_id=%s and ends_at < %s

    union all

    -- the latest timestamp (not of those of later days)
    select max(created_at) as created_at
    from timer_timestamp
    where user_id=%s and created_at < %s

    union all

    -- the latest START timestamp's creation time + logged hours duration
    select max(ts.created_at + make_interval(secs => 3600 * lh.hours))
    from timer_timestamp ts
    left join logbook_loggedhours lh on ts.logged_hours_id=lh.id
    where ts.user_id=%s and ts.type='start' and ts.created_at < %s
)
select max(created_at) from sq
                """,
                [
                    dt.date.today(),
                    self.id,
                    self.id,
                    until,
                    self.id,
                    until,
                    self.id,
                    until,
                ],
            )
            return next(iter(cursor))[0]

    @cached_property
    def hours_since_latest(self):
        if not self.latest_created_at:
            return Z1
        elapsed = timezone.now() - self.latest_created_at
        seconds = max(0, int(elapsed.total_seconds()))
        return (Decimal(seconds) / 3600).quantize(Z1, rounding=ROUND_UP)

    def take_a_break_warning(self, *, add=0, day=None, request=None):
        if not self.features[FEATURES.BREAKS_NAG]:
            return None

        day = day or dt.date.today()
        hours = sum_of(
            self.loggedhours.filter(rendered_on=day), field="hours", default=Z1
        )
        break_seconds = sum(
            (
                int(brk.timedelta.total_seconds())
                for brk in self.breaks.filter(starts_at__date=day)
            ),
            Z1,
        )
        msg = _(
            "You should take (and log!) a break of at least %(minutes)s minutes"
            " when working more than %(hours)s hours."
        )

        if hours + add > 9 and break_seconds < 3600:
            msg = msg % {"minutes": 60, "hours": 9}
        elif hours + add > 7 and break_seconds < 1800:
            msg = msg % {"minutes": 30, "hours": 7}
        elif hours + add > 5.5 and break_seconds < 900:
            msg = msg % {"minutes": 15, "hours": 5.5}
        else:
            msg = None

        if msg and request:
            messages.warning(request, msg)
        return msg

    def unlogged_timestamps_warning(self, *, request):
        # Timestamps before the lock can't be logged anymore (in the week of
        # New Year)
        m = monday() if self.features[FEATURES.LATE_LOGGING] else logbook_lock()
        t = dt.date.today()
        if m == t:
            return None

        from workbench.timer.models import Timestamp

        # A START is merged into the slice of the following STOP, which gets
        # the logged hours: count the slices the timer shows unlogged
        unlogged = sum(
            1
            for slices in Timestamp.objects.slices_by_day(
                self, start=m, end=t - dt.timedelta(days=1)
            ).values()
            for slice in slices
            if slice.get("timestamp_id") and not slice.has_associated_log
        )
        if unlogged > 2 * (1 + (t - m).days):  # about two per day
            msg = _(
                "You have {} unlogged timestamps from this week only. You should probably go and check them."
            ).format(unlogged)
            if request:
                messages.warning(request, msg)
            return msg
        return None


@model_urls
class Team(Model):
    name = models.CharField(_("name"), max_length=100)
    members = models.ManyToManyField(
        User, related_name="teams", verbose_name=_("members")
    )

    class Meta:
        ordering = ["name"]
        verbose_name = _("team")
        verbose_name_plural = _("teams")

    def __str__(self):
        return self.name


class CoffeePairings(models.Model):
    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    users = ArrayField(models.IntegerField(), verbose_name=_("users"))

    class Meta:
        verbose_name = _("coffee pairings")
        verbose_name_plural = _("coffee pairings")

    def __str__(self):
        return f"Coffee pairings {self.created_at}"


@total_ordering
class SpecialistField(models.Model):
    name = models.CharField(_("name"), max_length=100)
    value_type = models.ForeignKey(
        "deals.ValueType",
        blank=True,
        null=True,
        on_delete=models.PROTECT,
        verbose_name=_("value type"),
    )
    expected_hourly_rate = MoneyField(
        _("expected hourly rate"),
        blank=True,
        null=True,
    )

    class Meta:
        ordering = ["name"]
        verbose_name = _("specialist field")
        verbose_name_plural = _("specialist fields")

    def __str__(self):
        return self.name

    def __lt__(self, other):
        return self.name < other.name if isinstance(other, SpecialistField) else 1


# Each use extends a token: one in use (e.g. of a daily script) stays valid, one
# nobody uses expires. The CLI logs in again through the browser when its token
# expired.
API_TOKEN_LIFETIME = dt.timedelta(days=30)


def _api_token_expiry():
    return timezone.now() + API_TOKEN_LIFETIME


def _hash_api_token(secret):
    return hashlib.sha256(secret.encode()).hexdigest()


class APITokenQuerySet(models.QuerySet):
    def for_secret(self, secret, *, extend=True):
        """The valid token of an active user, or None; using it extends it
        unless ``extend`` is false (see ``extend()``)"""
        token = (
            self
            .filter(
                key_hash=_hash_api_token(secret),
                expires_at__gt=timezone.now(),
                user__is_active=True,
            )
            .select_related("user")
            .first()
        )
        if token and extend:
            self.extend(token)
        return token

    def extend(self, token):
        """Each use extends the token"""
        now = timezone.now()
        self.filter(pk=token.pk).update(
            last_used_at=now, expires_at=now + API_TOKEN_LIFETIME
        )


class APIToken(models.Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="api_tokens",
        verbose_name=_("user"),
    )

    class Access(models.TextChoices):
        READ = "read", _("read only")
        WRITE = "write", _("read and write")

    title = models.CharField(_("title"), max_length=100)
    # No default: People decide which access their tools get
    access = models.CharField(_("access"), max_length=10, choices=Access.choices)
    key_hash = models.CharField(
        _("key hash"), max_length=64, unique=True, editable=False
    )
    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    last_used_at = models.DateTimeField(_("last used at"), blank=True, null=True)
    expires_at = models.DateTimeField(_("expires at"), default=_api_token_expiry)

    objects = APITokenQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("API token")
        verbose_name_plural = _("API tokens")

    def __str__(self):
        return self.title

    @classmethod
    def create_for(cls, *, user, title, access):
        """Create a token and return it with its secret

        Only the hash of the secret is stored, it cannot be shown again. Expired
        tokens of the user are removed."""
        cls.objects.filter(user=user, expires_at__lte=timezone.now()).delete()
        secret = f"wb_{secrets.token_urlsafe(32)}"
        token = cls.objects.create(
            user=user,
            title=title,
            access=cls.Access(access),
            key_hash=_hash_api_token(secret),
        )
        return token, secret


# How long retries with the same Idempotency-Key get the stored response
IDEMPOTENCY_KEY_LIFETIME = dt.timedelta(hours=24)


class IdempotencyKey(models.Model):
    """An API request changing data, sent with an ``Idempotency-Key``
    header, and its response once it succeeded (``status_code`` is null
    while it's in progress), see ``workbench.accounts.idempotency``

    Not audited, pruned after ``IDEMPOTENCY_KEY_LIFETIME``."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="+",
        verbose_name=_("user"),
    )
    key = models.CharField(_("key"), max_length=255)
    method = models.CharField(_("method"), max_length=10)
    path = models.TextField(_("path"))
    request_hash = models.CharField(_("request hash"), max_length=64)
    created_at = models.DateTimeField(_("created at"), default=timezone.now)
    status_code = models.PositiveSmallIntegerField(
        _("status code"), blank=True, null=True
    )
    content_type = models.CharField(_("content type"), max_length=200, blank=True)
    content = models.BinaryField(_("content"), blank=True, default=b"")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "key"], name="accounts_idempotencykey_unique"
            )
        ]
        verbose_name = _("idempotency key")
        verbose_name_plural = _("idempotency keys")

    def __str__(self):
        return self.key
