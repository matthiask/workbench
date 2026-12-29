import re

from authlib.google import GoogleOAuth2Client
from django.conf import settings
from django.contrib import auth, messages
from django.contrib.auth.decorators import login_required
from django.db.models import Case, When
from django.http import (
    Http404,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.translation import gettext as _, gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from workbench import cli_version
from workbench.accounts.forms import UserForm
from workbench.accounts.models import API_TOKEN_LIFETIME, APIToken, User
from workbench.generic import UpdateView
from workbench.tools.validation import query_id


def accounts(request):
    return redirect("accounts_update" if request.user.is_authenticated else "login")


class UserUpdateView(UpdateView):
    model = User
    form_class = UserForm
    success_url = "/"
    title = gettext_lazy("Settings")

    def get_object(self):
        # Personnel administration creates users, there's no self-registration
        if self.request.user.is_authenticated:
            return self.request.user
        raise Http404


NEXT_SESSION_KEY = "login-next"


def safe_next(request, url):
    """The page to return to after signing in, only on this site"""
    if url and url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return url
    return None


def login_url(request, **params):
    """The login page, still returning to the page after signing in"""
    if next := request.session.pop(NEXT_SESSION_KEY, None):
        params["next"] = next
    return reverse("login") + (f"?{urlencode(params)}" if params else "")


@never_cache
def login(request):
    if (
        settings.DEBUG
        and not settings.LIVE
        and (email := request.GET.get("force_login"))
    ):
        user = auth.authenticate(request, email=email)
        if user:
            auth.login(request, user)
            return redirect("/")
    next = safe_next(request, request.GET.get("next"))
    if request.user.is_authenticated:
        return redirect(next or "/")
    params = (
        {"login_hint": "", "prompt": "consent select_account"}
        if request.GET.get("error")
        else {}
    )
    if next:
        params["next"] = next
    return render(
        request,
        "accounts/login.html",
        {
            "auth_url": reverse("accounts_oauth2")
            + (f"?{urlencode(params)}" if params else ""),
            "auth_button": _("Select Google account")
            if request.GET.get("error")
            else None,
        },
    )


@never_cache
def oauth2(request):
    auth_params = request.GET.dict()
    next = safe_next(request, auth_params.pop("next", None))
    if request.user.is_authenticated and not request.GET.get("code"):
        # Another tab has signed in meanwhile
        return redirect(next or "/")
    auth_params.setdefault("login_hint", request.COOKIES.get("login_hint", ""))
    client = GoogleOAuth2Client(request, authorization_params=auth_params)

    if not request.GET.get("code"):
        # The OAuth2 state is in the session too: signing in is one tab at a
        # time, and each attempt replaces the page of an abandoned one
        request.session[NEXT_SESSION_KEY] = next
        return redirect(client.get_authentication_url())

    try:
        user_data = client.get_user_data()
    except Exception:  # noqa: BLE001
        messages.error(request, _("Error while fetching user data. Please try again."))
        return redirect(login_url(request))

    email = user_data.get("email")
    if email:
        # The spelling may differ; active users first, then the exact spelling
        stored = User.objects.filter(email__iexact=email).order_by(
            "-is_active", Case(When(email=email, then=0), default=1), "pk"
        )
        email = stored.values_list("email", flat=True).first() or email
    user = auth.authenticate(request, email=email)
    if user and user.is_active:
        next = request.session.pop(NEXT_SESSION_KEY, None)
        auth.login(request, user)
        response = redirect(next or "/")
        response.set_cookie("login_hint", user.email, expires=180 * 86400)
        return response

    if User.objects.filter(email=email).exists():
        messages.error(
            request, _("The user with email address %s is inactive.") % email
        )
        response = HttpResponseRedirect(login_url(request, error=1))
        response.delete_cookie("login_hint")
        return response

    messages.error(request, _("No user with email address %s found.") % email)
    response = HttpResponseRedirect(login_url(request, error=1))
    response.delete_cookie("login_hint")
    return response


def logout(request):
    auth.logout(request)
    messages.success(request, _("You have been signed out."))
    response = redirect("login")
    response.delete_cookie("login_hint")
    return response


@require_POST
def pin(request, pk, *, model, attribute):
    instance = get_object_or_404(model, pk=pk)
    manager = getattr(request.user, attribute)
    if request.POST.get("pinned"):
        manager.add(instance)
        return JsonResponse({"pinned": True})
    manager.remove(instance)
    return JsonResponse({"pinned": False})


@never_cache
@login_required
def api_tokens(request):
    secret = None
    if request.method == "POST":
        if pk := request.POST.get("delete"):
            request.user.api_tokens.filter(pk=query_id(pk)).delete()
            messages.success(request, _("The API token has been deleted."))
            return redirect("accounts_api_tokens")
        title = request.POST.get("title", "").replace("\0", "").strip()
        access = request.POST.get("access")
        if title and access in APIToken.Access.values:
            _token, secret = APIToken.create_for(
                user=request.user, title=title[:100], access=access
            )

    return render(
        request,
        "accounts/api_tokens.html",
        {
            "tokens": request.user.api_tokens.all(),
            "secret": secret,
            "days": API_TOKEN_LIFETIME.days,
            "access_choices": APIToken.Access.choices,
            "cli_install": cli_version.INSTALL,
            "cli_upgrade": cli_version.UPGRADE,
            "cli_readme_url": cli_version.README_URL,
            "base_url": request.build_absolute_uri("/"),
        },
    )


@never_cache
def cli_login(request):
    """Authorize the wb CLI on this computer

    The CLI waits on a local port for the token. The login middleware makes
    sure that the user is authenticated."""
    try:
        port = int(request.GET["port"])
    except KeyError, ValueError:
        port = 0
    state = request.GET.get("state", "")
    if not 1024 <= port <= 65535 or not re.fullmatch(r"[\w-]{16,100}", state):
        return HttpResponseBadRequest("Invalid port or state.")
    # wb has to ask for the access explicitly
    if (access := request.GET.get("access")) not in APIToken.Access.values:
        return HttpResponseBadRequest(
            "Invalid access. Upgrade wb and run wb login --read or --write."
        )
    name = request.GET.get("name", "")[:50]

    if request.method == "POST":
        _token, secret = APIToken.create_for(
            user=request.user,
            title=f"wb ({name})" if name else "wb",
            access=access,
        )
        return render(
            request,
            "accounts/cli_login_redirect.html",
            {"action": f"http://127.0.0.1:{port}/", "token": secret, "state": state},
        )

    return render(
        request,
        "accounts/cli_login.html",
        {
            "name": name,
            "days": API_TOKEN_LIFETIME.days,
            "access": APIToken.Access(access),
        },
    )
