import datetime as dt

from django.contrib import messages
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.text import capfirst
from django.utils.translation import gettext, gettext_lazy as _

from workbench.accounts.features import FEATURES
from workbench.accounts.models import User
from workbench.audit.models import LoggedAction, audit_user_id
from workbench.tools.formats import days, hours, local_date_format
from workbench.tools.modals import is_modal
from workbench.tools.models import HoursField, Model, MoneyField
from workbench.tools.urls import model_urls
from workbench.tools.validation import raise_if_errors


class WorkingTimeModel(models.Model):
    name = models.CharField(_("name"), max_length=100)
    position = models.IntegerField(_("position"), default=0)

    class Meta:
        ordering = ["position", "id"]
        verbose_name = _("working time model")
        verbose_name_plural = _("working time models")

    def __str__(self):
        return self.name


class Year(Model):
    MONTHS = [
        "january",
        "february",
        "march",
        "april",
        "may",
        "june",
        "july",
        "august",
        "september",
        "october",
        "november",
        "december",
    ]

    working_time_model = models.ForeignKey(
        WorkingTimeModel,
        on_delete=models.CASCADE,
        verbose_name=_("working time model"),
    )
    year = models.IntegerField(_("year"))
    january = models.DecimalField(_("january"), max_digits=4, decimal_places=2)
    february = models.DecimalField(_("february"), max_digits=4, decimal_places=2)
    march = models.DecimalField(_("march"), max_digits=4, decimal_places=2)
    april = models.DecimalField(_("april"), max_digits=4, decimal_places=2)
    may = models.DecimalField(_("may"), max_digits=4, decimal_places=2)
    june = models.DecimalField(_("june"), max_digits=4, decimal_places=2)
    july = models.DecimalField(_("july"), max_digits=4, decimal_places=2)
    august = models.DecimalField(_("august"), max_digits=4, decimal_places=2)
    september = models.DecimalField(_("september"), max_digits=4, decimal_places=2)
    october = models.DecimalField(_("october"), max_digits=4, decimal_places=2)
    november = models.DecimalField(_("november"), max_digits=4, decimal_places=2)
    december = models.DecimalField(_("december"), max_digits=4, decimal_places=2)
    working_time_per_day = HoursField(_("working time per day"))

    class Meta:
        ordering = ["-year"]
        unique_together = (("working_time_model", "year"),)
        verbose_name = _("year")
        verbose_name_plural = _("years")

    def __str__(self):
        return f"{self.year} {self.working_time_model}"

    @property
    def months(self):
        return [getattr(self, field) for field in self.MONTHS]

    @property
    def pretty_working_time_per_day(self):
        return "{}/{}".format(hours(self.working_time_per_day), _("day"))


class Employment(Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        verbose_name=_("user"),
        related_name="employments",
    )
    date_from = models.DateField(_("date from"), default=dt.date.today)
    date_until = models.DateField(_("date until"), default=dt.date.max)
    percentage = models.IntegerField(_("percentage"))
    vacation_weeks = models.DecimalField(
        _("vacation weeks"),
        max_digits=4,
        decimal_places=2,
        help_text=_("Vacation weeks for a full year."),
    )
    notes = models.CharField(_("notes"), blank=True, max_length=500)
    hourly_labor_costs = MoneyField(_("hourly labor costs"), blank=True, null=True)
    green_hours_target = models.SmallIntegerField(
        _("green hours target"),
        blank=True,
        null=True,
        validators=[MinValueValidator(1)],
    )

    class Meta:
        ordering = ["date_from"]
        unique_together = ["user", "date_from"]
        verbose_name = _("employment")
        verbose_name_plural = _("employments")

    def __str__(self):
        if self.date_until.year > 3000:
            return _("since %s") % local_date_format(self.date_from)
        return f"{local_date_format(self.date_from)} - {local_date_format(self.date_until)}"

    @property
    def pretty_vacation_weeks(self):
        """Without trailing zeros, e.g. 5.4 for 27 days"""
        return f"{self.vacation_weeks.normalize():f}"

    def save(self, *args, **kwargs):
        """Cuts the previous employments off the day before this one starts;
        this one stays as it is (``clean_fields()`` rejects overlapping later
        employments)"""
        super().save(*args, **kwargs)
        self.user.employments.filter(
            date_from__lt=self.date_from, date_until__gte=self.date_from
        ).update(date_until=self.date_from - dt.timedelta(days=1))

    save.alters_data = True

    # Starts of the user's employments entered in the same save, by their
    # ID (None: deleted), set by the user admin's formset
    posted_starts = None

    def _later_start_overlapping(self):
        """The start of a later employment before this one ends, with the
        starts entered in the same save where they move later (or the
        employment is deleted); a start moving earlier cuts this one off when
        it's saved, the edited one wins"""
        posted = self.posted_starts or {}
        starts = [
            max(start, posted[pk]) if posted.get(pk) else start
            for pk, start in Employment.objects
            .filter(user=self.user_id)
            .exclude(pk=self.pk)
            .values_list("pk", "date_from")
            if pk not in posted or posted[pk]
        ]
        return min(
            (start for start in starts if self.date_from < start <= self.date_until),
            default=None,
        )

    def clean_fields(self, exclude):
        super().clean_fields(exclude)
        errors = {}
        if (self.hourly_labor_costs is None) != (self.green_hours_target is None):
            errors["__all__"] = _(
                "Either provide both hourly labor costs and green hours target or none."
            )
        if self.date_from and self.date_until and self.date_from > self.date_until:
            errors["date_until"] = _("Employments cannot end before they began.")
        elif (
            self.user_id and not self.user.is_active and self.date_until == dt.date.max
        ):
            # The user admin's inlines get the user with the posted values
            errors["date_until"] = _(
                "Inactive users can't have an employment without end."
            )
        elif (
            self.user_id
            and self.date_from
            and self.date_until
            and (later := self._later_start_overlapping())
        ):
            errors["date_until"] = _(
                "This employment overlaps the one starting on %(date)s, change"
                " that one first."
            ) % {"date": local_date_format(later)}
        raise_if_errors(errors, exclude)


class AbsenceQuerySet(models.QuerySet):
    def unconfirmed(self):
        return self.filter(reason=Absence.PAID, confirmed_at__isnull=True)

    def visible_to(self, user):
        """Working time corrections are only visible to the absent person and
        people administrating personnel (``Absence.details_visible_to()``
        hides the descriptions of sickness only)"""
        if user.features[FEATURES.PERSONNEL_ADMINISTRATION]:
            return self
        return self.exclude(Q(reason=Absence.CORRECTION) & ~Q(user=user))


@model_urls
class Absence(Model):
    open_in_modal = True

    VACATION = "vacation"
    SICKNESS = "sickness"
    PAID = "paid"
    SCHOOL = "school"
    OTHER = "other"
    CORRECTION = "correction"

    REASON_CHOICES = [
        (VACATION, _("vacation")),
        (SICKNESS, _("sickness")),
        (PAID, _("paid leave (e.g. civilian service, maternity etc.)")),
        (SCHOOL, _("School attendance of apprentices")),
        (OTHER, _("other reasons (no working time)")),
        (CORRECTION, _("Working time correction")),
    ]

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, verbose_name=_("user"), related_name="absences"
    )
    starts_on = models.DateField(_("starts on"))
    ends_on = models.DateField(_("ends on"), blank=True, null=True)
    days = models.DecimalField(_("days"), max_digits=5, decimal_places=2)
    description = models.TextField(_("description"), blank=True)
    reason = models.CharField(_("reason"), max_length=10, choices=REASON_CHOICES)
    is_vacation = models.BooleanField(_("is vacation"), default=True)
    is_working_time = models.BooleanField(_("is working time"), default=True)
    confirmed_at = models.DateTimeField(_("confirmed at"), blank=True, null=True)
    confirmed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("confirmed by"),
        related_name="+",
    )

    objects = AbsenceQuerySet.as_manager()

    class Meta:
        ordering = ["-starts_on", "-pk"]
        verbose_name = _("absence")
        verbose_name_plural = _("absences")

    def __str__(self):
        # Neither the reason nor the description, both may be health data
        return (
            f"{capfirst(gettext('absence'))} {self.pretty_period}"
            f" ({self.user.get_short_name()})"
        )

    @property
    def needs_confirmation(self):
        """Paid leave counts right away, but is checked by people correcting
        working time"""
        return self.reason == self.PAID and not self.confirmed_at

    def confirm(self, user):
        self.confirmed_at = timezone.now()
        self.confirmed_by = user

    confirm.alters_data = True

    def update_confirmation(self, user, *, changed_fields):
        """Paid leave entered or changed by others needs a confirmation"""
        if self.reason != self.PAID:
            self.confirmed_at = self.confirmed_by = None
        elif user.features[FEATURES.PERSONNEL_ADMINISTRATION]:
            # Paid leave entered by them is confirmed, editing (e.g. fixing a
            # typo) isn't a confirmation
            if not self.confirmed_at and (not self.pk or "reason" in changed_fields):
                self.confirm(user)
        elif not self.pk or set(changed_fields) & {
            "user",
            "starts_on",
            "ends_on",
            "days",
            "reason",
        }:
            self.confirmed_at = self.confirmed_by = None

    update_confirmation.alters_data = True

    def details_visible_to(self, user):
        """The description of sickness may be health data: only the absent
        person and people administrating personnel see it and may edit the
        absence. Everyone sees that someone is sick."""
        return (
            self.reason != self.SICKNESS
            or self.user_id == user.id
            or user.features[FEATURES.PERSONNEL_ADMINISTRATION]
        )

    def description_for(self, user):
        return self.description if self.details_visible_to(user) else ""

    def public_text(self):
        """What everyone may see, e.g. in the planning"""
        if self.reason == self.SICKNESS:
            return self.get_reason_display()
        return " - ".join(filter(None, [self.get_reason_display(), self.description]))

    def save(self, *args, **kwargs):
        self.is_vacation = self.reason == self.VACATION
        self.is_working_time = self.reason != self.OTHER
        super().save(*args, **kwargs)

    save.alters_data = True

    def only_changed_today_by(self, user):
        """Has the absence been created today and changed by ``user`` only?"""
        actions = list(
            LoggedAction.objects
            .for_model(Absence)
            .with_data(id=self.pk)
            .values_list("action", "user_name", "created_at")
        )
        return (
            bool(actions)
            and actions[0][0] == "I"
            and timezone.localdate(actions[0][2]) == dt.date.today()
            and all(
                audit_user_id(user_name or "") == user.id
                for _a, user_name, _c in actions
            )
        )

    @classmethod
    def allow_update(cls, instance, request):
        # Absences may be entered for others (paid leave then needs a
        # confirmation), but only the person and people administrating
        # personnel change them; whoever entered them may still undo their
        # mistakes on the same day
        if (
            instance.user_id != request.user.id
            and not request.user.features[FEATURES.PERSONNEL_ADMINISTRATION]
            and not instance.only_changed_today_by(request.user)
        ):
            messages.error(
                request, _("You are not permitted to edit the absences of others.")
            )
            return False
        if (
            not instance.user.features[FEATURES.LATE_LOGGING]
            and instance.starts_on.year < dt.date.today().year
        ):
            messages.error(request, _("Absences of past years are locked."))
            return False
        if (
            instance.reason == instance.CORRECTION
            and not request.user.features[FEATURES.PERSONNEL_ADMINISTRATION]
        ):
            messages.error(
                request,
                _(
                    "You are not permitted to edit absences"
                    " of type «Working time correction»."
                ),
            )
            return False
        return True

    allow_delete = allow_update

    @classmethod
    def get_redirect_url(cls, instance, request):
        if not is_modal(request):
            return cls.urls["list"] + "?u={}".format(
                instance.user_id if instance else ""
            )
        return None

    def clean_fields(self, exclude):
        super().clean_fields(exclude)
        errors = {}
        if self.starts_on and self.ends_on:
            if self.ends_on < self.starts_on:
                errors["ends_on"] = _("Absences cannot end before they began.")
            if self.starts_on.year != self.ends_on.year:
                errors["ends_on"] = _("Start and end must be in the same year.")
        raise_if_errors(errors, exclude)

    @property
    def pretty_status(self):
        return "{}, {}".format(gettext("%s days") % self.days, self.pretty_period)

    @property
    def pretty_period(self):
        return f"{local_date_format(self.starts_on)} - {local_date_format(self.ends_on or self.starts_on)}"


@model_urls
class Holiday(Model):
    class Kind(models.TextChoices):
        PUBLIC = "public", _("public holiday")
        COMPANY = "company", _("company holiday")

    working_time_model = models.ForeignKey(
        WorkingTimeModel,
        on_delete=models.CASCADE,
        verbose_name=_("working time model"),
        related_name="holidays",
    )
    date = models.DateField(_("date"))
    name = models.CharField(_("name"), blank=True, max_length=200)
    fraction = models.DecimalField(
        _("fraction of day which is free"),
        default=1,
        max_digits=5,
        decimal_places=2,
    )
    kind = models.CharField(
        _("kind"),
        max_length=10,
        choices=Kind.choices,
        default=Kind.PUBLIC,
    )

    class Meta:
        ordering = ["-date"]
        unique_together = [("working_time_model", "date", "kind")]
        verbose_name = _("holiday")
        verbose_name_plural = _("holidays")

    @property
    def display_name(self):
        return self.name or self.get_kind_display()

    def __str__(self):
        return f"{self.display_name} ({local_date_format(self.date, fmt='l, j.n.')})"


class VacationDaysOverride(models.Model):
    class Type(models.TextChoices):
        ABSOLUTE = "absolute", _("absolute")
        RELATIVE = "relative", _("relative")

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        verbose_name=_("user"),
        related_name="vacation_days_overrides",
    )
    year = models.IntegerField(_("year"))
    days = models.DecimalField(_("days"), max_digits=4, decimal_places=2)
    type = models.CharField(_("type"), max_length=10, choices=Type.choices)
    notes = models.CharField(_("notes"), max_length=500)

    class Meta:
        ordering = ["year"]
        unique_together = [("user", "year")]
        verbose_name = _("vacation days override")
        verbose_name_plural = _("vacation days overrides")

    def __str__(self):
        return f"{self.notes}: {self.pretty_days}"

    @property
    def pretty_days(self):
        return days(self.days, plus_sign=self.type == self.Type.RELATIVE)
