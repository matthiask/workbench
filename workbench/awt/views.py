import datetime as dt
import time
from collections import defaultdict

from django import forms
from django.contrib import messages
from django.db.models.functions import Coalesce
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from workbench import generic
from workbench.accounts.features import FEATURES, feature_required
from workbench.accounts.models import User
from workbench.awt.changes import deletion_warnings
from workbench.awt.charts import (
    BALANCE_LIMIT,
    balance_chart,
    sparkline,
    vacation_meter,
    working_time_chart,
)
from workbench.awt.forms import CalendarFilterForm
from workbench.awt.models import Absence, Year
from workbench.awt.pdf import annual_working_time_pdf
from workbench.awt.reporting import (
    active_users,
    annual_working_time,
    anonymized_users_count,
    expected_balance,
    suggested_absence_days,
    working_time_by_week,
)
from workbench.tools.modals import is_modal, modal_saved
from workbench.tools.validation import filter_form, monday


def annual_working_time_view(request):
    this_year = dt.date.today().year
    try:
        year = int(request.GET.get("year", this_year))
    except Exception:  # noqa: BLE001
        return redirect(".")
    user = request.GET.get("user")
    # The computations look at the years before and after too
    if not dt.MINYEAR < year < dt.MAXYEAR or (
        user and user != "active" and not user.isdecimal()
    ):
        return redirect(".")

    users = None
    overview_requested = False
    # Sickness days and descriptions, monthly figures, the PDF
    details = request.user.features[FEATURES.PERSONNEL_ADMINISTRATION]
    # The summary helps with planning, older years are nobody else's business
    summary_allowed = details or year >= this_year - 1
    if user == "active" and not summary_allowed:
        return redirect(f".?year={year}")
    if user == "active":
        # Everyone sees the summary, it helps with planning
        overview_requested = True
        users = active_users(year)
    elif user and details:
        users = User.objects.filter(id=user, anonymized_on=None)
    elif user and user != str(request.user.pk):
        # E.g. the links of the warnings mail
        messages.warning(
            request,
            _("Only personnel administration sees the working time of others."),
        )
    if not users:
        users = [request.user]
    statistics = annual_working_time(year, users=users)
    for misconfigured in statistics["months"].misconfigured_years:
        messages.error(
            request,
            _(
                "The annual working time %(year)s of the working time model"
                " %(working_time_model)s is not configured correctly:"
                " The working time per day is zero."
            )
            % {
                "year": misconfigured.year,
                "working_time_model": misconfigured.working_time_model,
            },
        )
    for user in statistics["months"].users_without_wtm:
        messages.warning(
            request,
            _(
                "No annual working time defined for user %(user)s"
                " with working time model %(working_time_model)s."
            )
            % {"user": user, "working_time_model": user.working_time_model},
        )

    if request.GET.get("export") == "pdf":
        # The messages above say why there's nothing to export
        if not statistics["statistics"] or (overview_requested and not details):
            return redirect(f".?year={year}")
        return annual_working_time_pdf(statistics)

    return render(
        request,
        "awt/year_detail.html",
        {
            "overall": statistics["overall"],
            "overview": overview(statistics) if overview_requested else None,
            "statistics": []
            if overview_requested
            else [
                person_report(row, year=year, as_of=statistics["as_of"])
                for row in statistics["statistics"]
            ],
            "as_of": statistics["as_of"],
            "wtm_holiday_data": statistics["holidays_by_wtm"],
            "object": year,
            "year": year,
            "years": sorted(
                Year.objects
                .filter(year__lte=this_year + 1)
                .order_by()
                .values_list("year", flat=True)
                .distinct(),
                reverse=True,
            ),
            "view": {"meta": Year._meta},
            "is_last_year": year == this_year - 1,
            "this_year": this_year,
            "has_public_holidays": statistics["has_public_holidays"],
            "has_company_holidays": statistics["has_company_holidays"],
            "details": details,
            "summary_allowed": summary_allowed,
            # Their absences are gone, the sums would only count the others
            "anonymized_count": anonymized_users_count(year)
            if overview_requested
            else 0,
        },
    )


def overview(statistics):
    """One row per person, active people first"""
    as_of = statistics["as_of"]
    rows = [
        {
            "user": row["user"],
            "totals": row["totals"],
            "balance_beyond_limit": row["totals"]["balance_as_of"] is not None
            and abs(row["totals"]["balance_as_of"]) > BALANCE_LIMIT,
            "trend": sparkline(row["running_sums"][: as_of.month]) if as_of else None,
            "vacation_planning": row["vacation_planning"],
            "unconfirmed": any(
                absence.needs_confirmation
                for absences in row["absences"].values()
                for absence in absences
            ),
        }
        for row in statistics["statistics"]
    ]
    return {
        "active": [row for row in rows if row["user"].is_active],
        "inactive": [row for row in rows if not row["user"].is_active],
    }


def person_report(row, *, year, as_of):
    """Key figures, charts and the absences of one person's report"""
    totals = row["totals"]
    balance = totals["balance_as_of"]
    return row | {
        "balance_beyond_limit": balance is not None and abs(balance) > BALANCE_LIMIT,
        "balance_as_of_days": balance / row["months"]["year"].working_time_per_day
        if balance is not None
        else None,
        "expected_balance": expected_balance(row)
        if year == dt.date.today().year
        else None,
        "balance_chart": balance_chart(
            working_time_by_week(year, user=row["user"]), as_of=as_of
        ),
        "working_time_chart": working_time_chart(row),
        "vacation_meter": vacation_meter(totals),
        "all_absences": sorted(
            [
                *(a for absences in row["absences"].values() for a in absences),
                *row["other_absences"],
            ],
            key=lambda absence: (absence.starts_on, absence.pk),
        ),
        "show_employments": len(row["months"]["employments"]) > 1
        or any(e.percentage != 100 for e in row["months"]["employments"]),
    }


@filter_form(CalendarFilterForm)
def absence_calendar(request, form):
    users = form.users()

    absences = defaultdict(list)
    cutoff, until = form.date_range()
    # Working time corrections aren't absences anyone plans around, like in
    # the planning
    queryset = (
        Absence.objects
        .visible_to(request.user)
        .exclude(reason=Absence.CORRECTION)
        .annotate(_ends_on=Coalesce("ends_on", "starts_on"))
        .filter(
            starts_on__lte=until,
            _ends_on__gte=cutoff,
            user__in=users,
        )
    )

    dates = set()
    if not form.cleaned_data.get("year"):
        dates.add(dt.date.today())
    for absence in queryset:
        absences[absence.user_id].append(absence)
        dates.add(max(absence.starts_on, cutoff))
        dates.add(absence._ends_on)

    if not dates:
        messages.warning(request, _("Filter invalid, no absences available."))
        return HttpResponseRedirect(".")

    absences = [
        {
            "name": user.get_full_name(),
            "id": user.id,
            "absences": [
                {
                    "id": absence.id,
                    "reason": absence.reason,
                    "reasonDisplay": absence.get_reason_display(),
                    "startsOn": time.mktime(max(absence.starts_on, cutoff).timetuple())
                    * 1000,
                    "endsOn": time.mktime(
                        (absence.ends_on or absence.starts_on).timetuple()
                    )
                    * 1000,
                    "days": absence.days,
                    "description": absence.description_for(request.user),
                    "isConfirmed": not absence.needs_confirmation,
                }
                for absence in absences[user.id]
            ],
        }
        for user in users
    ]

    return render(
        request,
        "awt/absence_calendar.html",
        {
            "absences_data": {
                "absencesByPerson": absences,
                "reasonList": [
                    choice
                    for choice in Absence.REASON_CHOICES
                    if choice[0] != Absence.CORRECTION
                ],
                "timeBoundaries": {
                    "start": time.mktime(monday(min(dates)).timetuple()) * 1000,
                    "end": time.mktime(max(dates).timetuple()) * 1000,
                },
                "monday": time.mktime(monday().timetuple()),
            },
            "form": form,
        },
    )


class AbsenceDetailView(generic.DetailView):
    model = Absence

    def get_queryset(self):
        return Absence.objects.visible_to(self.request.user)


@feature_required(FEATURES.PERSONNEL_ADMINISTRATION)
@require_POST
def confirm_absence(request, pk):
    absence = get_object_or_404(Absence, pk=pk)
    absence.confirm(request.user)
    absence.save()
    messages.success(request, _("The absence has been confirmed."))
    if is_modal(request):
        return modal_saved()
    return redirect(absence.urls["list"] + "?s=unconfirmed")


class SuggestedDaysForm(forms.Form):
    user = forms.ModelChoiceField(User.objects.all())
    starts_on = forms.DateField()
    ends_on = forms.DateField(required=False)

    def clean(self):
        data = super().clean()
        if data.get("starts_on") and not data.get("ends_on"):
            data["ends_on"] = data["starts_on"]
        if data.get("starts_on") and data["ends_on"] < data["starts_on"]:
            raise forms.ValidationError("Absences cannot end before they began.")
        if data.get("starts_on") and data["ends_on"].year != data["starts_on"].year:
            # Like absences, which also keeps the computation cheap
            raise forms.ValidationError("Absences cannot span the end of a year.")
        return data


def suggested_days(request):
    """Days of an absence for the absence form, see suggested_absence_days()"""
    form = SuggestedDaysForm(request.GET)
    if not form.is_valid():
        return JsonResponse({"days": None})
    data = form.cleaned_data
    year = Year.objects.filter(
        working_time_model=data["user"].working_time_model_id,
        year=data["starts_on"].year,
    ).first()
    return JsonResponse({
        "days": suggested_absence_days(
            data["user"], data["starts_on"], data["ends_on"]
        ),
        # For "Enter hours", the days of the annual working time
        "hours_per_day": year.working_time_per_day if year else None,
    })


class ReportedDeleteView(generic.DeleteView):
    """
    Deleting someone else's logged hours or absences is listed in
    ``changes_by_others_mails()``, deleting those of past years changes the
    annual working time: the confirmation says so (``deletion_warnings()``)
    """

    template_name = "awt/reported_confirm_delete.html"

    def get_context_data(self, **kwargs):
        kwargs["deletion_warnings"] = [
            warning
            for warning, _code in deletion_warnings(self.object, self.request.user)
        ]
        return super().get_context_data(**kwargs)
