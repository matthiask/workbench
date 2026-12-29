import datetime as dt

from django.contrib.messages import get_messages


def messages(response):
    return [m.message for m in get_messages(response.wsgi_request)]


def check_code(test, base_url):
    def code(param, status_code=200):
        response = test.client.get(f"{base_url}?{param}")
        test.assertEqual(response.status_code, status_code)

    return code


def weekday(day=None):
    """The day (default today) or the following Monday if it's on a weekend;
    absences with more days than weekdays warn"""
    day = day or dt.date.today()
    return day + dt.timedelta(days=7 - day.weekday() if day.weekday() >= 5 else 0)


def loaded_form_data(response, **kwargs):
    """The data of the form in the response like the browser posts it, with
    the state the form has been loaded with (``LoadedStateField``); fields
    of ``kwargs`` are named without the form's prefix"""
    from workbench.tools.api import form_data

    form = response.context["form"]
    # Fields are named with the form's prefix (e.g. of dialogs), their hidden
    # initial values are already
    data = {
        form.add_prefix(key) if key in form.fields else key: value
        for key, value in (form_data(form) | kwargs).items()
    }
    if "loaded_state" in form.fields:
        name = form.add_prefix("loaded_state")
        assert f'name="{name}"' in response.content.decode(), "Not rendered"
        data[name] = form["loaded_state"].value()
    # Browsers submit CRLF, texts from the API have LF
    return {
        key: "\r\n".join(value.replace("\r\n", "\n").split("\n"))
        if isinstance(value, str)
        else value
        for key, value in data.items()
    }


def html_mail(message):
    """The HTML version of a mail, checked for leftovers of the templates
    and for CSS classes (mail clients drop style sheets)"""
    ((html, mimetype),) = message.alternatives
    assert mimetype == "text/html", mimetype
    for leftover in ["{%", "{{", "class="]:
        assert leftover not in html, f"{leftover!r} in the HTML of {message.subject!r}"
    return html


# Marks requests of dialogs (and the timer), pass as ``headers=MODAL``
MODAL = {"HX-Modal": "true"}
