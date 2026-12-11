import datetime as dt

from django.http import Http404
from django.shortcuts import redirect, render

from workbench.logbook import wrapped as w
from workbench.projects.forms import ProjectAutocompleteForm
from workbench.templatetags.workbench import h
from workbench.tools.modals import is_modal


def create(request, *, viewname, title):
    if not is_modal(request):
        return redirect("/")
    form = ProjectAutocompleteForm(
        request.POST if request.method == "POST" else None, logging=True
    )
    params = request.GET.urlencode()
    if form.is_valid():
        if form.cleaned_data["service"]:
            params += "&service={}".format(form.cleaned_data["service"].pk)
        return redirect(
            "{}?{}".format(form.cleaned_data["project"].urls[viewname], params)
        )
    return render(
        request,
        "generic/select_object.html",
        {
            "form": form,
            "title": title,
            "links": [
                {
                    "title": h(project),
                    "url": f"{project.urls[viewname]}?{params}",
                    "modal": True,
                    "shortcut": (idx + 1) % 10 if idx < 10 else None,
                    "is_pinned": getattr(project, "is_pinned", False),
                }
                for idx, project in enumerate(request.user.active_projects)
            ],
        },
    )


def wrapped(request, year=None):
    year = year or w.default_year()
    if not dt.MINYEAR <= year <= dt.MAXYEAR:
        raise Http404
    stats = w.personal(request.user, year)
    return render(
        request,
        "logbook/wrapped.html",
        {
            "year": year,
            "stats": stats,
            "team": w.team(year) if stats else None,
            "sayings": w.sayings(stats, year, seed=f"{request.user.pk}-{year}")
            if stats
            else [],
        },
    )
