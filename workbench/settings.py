import os
import sys
import types
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from django.utils.translation import gettext_lazy as _
from speckenv import env
from speckenv_django import django_cache_url, django_database_url, django_email_url

from workbench.accounts.features import FEATURES, F


BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = env("SECRET_KEY", required=True)
DEBUG = env("DEBUG", default=bool({"runserver", "shell"}.intersection(sys.argv)))
TESTING = env("TESTING", default="test" in sys.argv)
LIVE = env("LIVE", default=False)
ALLOWED_HOSTS = env("ALLOWED_HOSTS", default=[])
# Redirects to the canonical domain (and to HTTPS), see django-canonical-domain
SECURE_SSL_HOST = env("SECURE_SSL_HOST", default=None)
ADMINS = MANAGERS = [("Matthias Kestenholz", "mk@feinheit.ch")]
DEFAULT_FROM_EMAIL = SERVER_EMAIL = "workbench@feinheit.ch"
# A shared address (e.g. hosting@) rather than a feature on purpose: the
# notice and replies to it shouldn't expose who is responsible.
RECURRING_INVOICES_CC = env("RECURRING_INVOICES_CC", default=[])
KEY_DATA_API_TOKEN = env("KEY_DATA_API_TOKEN", default="")
# Work not invoiced from which closing old projects warns the owner
# explicitly (specs/close-old-projects.md)
CLOSING_HEADS_UP = Decimal(env("CLOSING_HEADS_UP", default="500"))

DEBUG_TOOLBAR = DEBUG and not TESTING

INSTALLED_APPS = [
    a
    for a in [
        "workbench",
        "django.contrib.admin",
        "django.contrib.auth",
        "django.contrib.contenttypes",
        "django.contrib.sessions",
        "django.contrib.messages",
        "django.contrib.staticfiles",
        "django.contrib.postgres",
        "admin_ordering",
        "django_bootstrap5",
        "colorfield",
        "django_countries",
        "authlib",
        "corsheaders",
        "fineforms",
        "ninja",
        "django.forms",
        "canonical_domain",
        "workbench.accounts",
        "workbench.audit",
        "workbench.awt",
        "workbench.circles",
        "workbench.contacts",
        "workbench.credit_control",
        "workbench.deals",
        "workbench.expenses",
        "workbench.hosting",
        "workbench.invoices",
        "workbench.logbook",
        "workbench.notes",
        "workbench.offers",
        "workbench.planning",
        "workbench.projects",
        "workbench.reporting",
        "workbench.services",
        "workbench.timer",
        "debug_toolbar" if DEBUG_TOOLBAR else "",
    ]
    if a
]

AUTH_USER_MODEL = "accounts.User"
LOGIN_REDIRECT_URL = "/"
LOGIN_REQUIRED_EXEMPT = (
    "/accounts",
    "/favicon",
    "/robots",
    "/sitemap",
    "/create-timestamp",
    "/timestamps-controller",
    "/api/",
    "/contacts/newsletter-outreach/basecamp",
)

MIDDLEWARE = [
    m
    for m in [
        "canonical_domain.middleware.canonical_domain",
        "django.middleware.security.SecurityMiddleware" if LIVE else "",
        "debug_toolbar.middleware.DebugToolbarMiddleware" if DEBUG_TOOLBAR else "",
        "django.contrib.sessions.middleware.SessionMiddleware",
        "corsheaders.middleware.CorsMiddleware",
        "django.middleware.common.CommonMiddleware",
        "django.middleware.locale.LocaleMiddleware",
        "django.middleware.csrf.CsrfViewMiddleware",
        "django.contrib.auth.middleware.AuthenticationMiddleware",
        "django.contrib.messages.middleware.MessageMiddleware",
        "workbench.middleware.api_messages_middleware",
        "workbench.middleware.api_errors_middleware",
        "django.middleware.clickjacking.XFrameOptionsMiddleware",
        "workbench.tools.modals.modal_login_middleware",
        "workbench.tools.modals.modal_page_middleware",
        "workbench.accounts.middleware.user_middleware",
        "workbench.middleware.history_fallback",
        "workbench.cli_version.cli_version_middleware",
        "workbench.accounts.idempotency.idempotency_middleware",
    ]
    if m
]

ROOT_URLCONF = "workbench.urls"
WSGI_APPLICATION = "wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "workbench" / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.i18n",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "workbench.context_processors.workbench",
            ],
        },
    }
]

LOCALE_PATHS = [BASE_DIR / "conf" / "locale"]

AUTHENTICATION_BACKENDS = ["authlib.backends.EmailBackend"]

DATABASES = {"default": django_database_url(env("DATABASE_URL", required=True))}
# The shared Redis of CACHE_URL (e.g. hiredis://localhost:6379/1/), in memory
# without it (development, tests); computations shared between processes
# like the old projects of closing them (workbench/projects/closing.py);
# installations may share a Redis database, keys are prefixed with their
# namespace
CACHES = {
    "default": django_cache_url(
        "locmem://" if TESTING else env("CACHE_URL", default="locmem://")
    )
    | {"KEY_PREFIX": env("NAMESPACE", required=True)}
}
DATABASES["default"] |= {
    # Requests write everything or nothing
    "ATOMIC_REQUESTS": True,
    "CONN_HEALTH_CHECKS": True,
    "CONN_MAX_AGE": 300,
    "DISABLE_SERVER_SIDE_CURSORS": True,
}
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

# Search APIs return pages of 100 results, at most 10000 (limit and offset)
NINJA_PAGINATION_PER_PAGE = 100
NINJA_PAGINATION_MAX_LIMIT = 10000

LANGUAGE_CODE = "de"
LANGUAGES = [("en", _("english")), ("de", _("german"))]
TIME_ZONE = "Europe/Zurich"
USE_I18N = True
USE_L10N = False
USE_TZ = True

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

if LIVE:  # pragma: no cover
    STORAGES["staticfiles"]["BACKEND"] = (
        "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
    )

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "static"

GOOGLE_CLIENT_ID = env("OAUTH2_CLIENT_ID", default="")
GOOGLE_CLIENT_SECRET = env("OAUTH2_CLIENT_SECRET", default=None)

SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Large forms (e.g. offers or invoices with many services) exceed Django's
# default of 1000 fields.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 10000

SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_HTTPONLY = True
# SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = 3 * 86400
SESSION_SAVE_EVERY_REQUEST = True

MESSAGE_STORAGE = "django.contrib.messages.storage.cookie.CookieStorage"

FINEFORMS_WRAPPERS = {"field": "workbench.wrappers.BootstrapFieldWrapper"}
FORM_RENDERER = "django.forms.renderers.TemplatesSetting"


def font(name):
    return BASE_DIR / "conf" / "fonts" / name


NAMESPACE = env("NAMESPACE", required=True)
WORKBENCH = {
    "feinheit": types.SimpleNamespace(
        TITLE="Feinheit",
        CURRENCY="CHF",
        PDF_LANGUAGE="de",
        PDF_COMPANY="Feinheit AG",
        PDF_ADDRESS="Feinheit AG · Fabrikstrasse 54, 8005 Zürich · Effingerstrasse 2, 3011 Bern · www.feinheit.ch",
        PDF_VAT_NO="CHE-113.948.417 MWST",
        PDF_OFFER_TERMS=(
            "Die Abrechnung erfolgt auf Basis des tatsächlich geleisteten Aufwandes bzw. der effektiv erbrachten Leistungen. Der in der Offerte genannte Kostenansatz versteht sich als unverbindlich auf Grundlage der uns bekannten Informationen. Abweichungen vom Kostenansatz im Umfang von ±10 % gelten als vom Auftraggeber mit Annahme der Offerte als genehmigt und bedürfen keiner gesonderten Bestätigung. Im Übrigen gelten unsere Allgemeinen Geschäftsbedingungen, die Bestandteil dieser Offerte sind. Die jeweils aktuelle Version finden Sie auf feinheit.ch/agb/"
        ),
        PDF_OFFER_AGREEMENT=[
            "Die Kundschaft - %s",
            (
                "Wir bestätigen die Offerte zu den genannten Konditionen und"
                " erteilen der Feinheit AG den oben beschriebenen Auftrag."
            ),
            ["Ort, Datum", "Name, Vorname", "Funktion", "Unterschriften"],
        ],
        PDF_LOGO_SETTINGS=(
            "feinheit-logo-b-rgb-cropped.png",
            {
                "width": 17.4,
                "height": 4,
            },
        ),
        PDF_INVOICE_PAYMENT=(
            "Wir bedanken uns für die Überweisung des Betrags mit Angabe"
            " der Rechnungsnummer %(code)s als Zahlungszweck bis zum %(due)s"
            " auf ZKB Konto IBAN CH52 0070 0114 8022 0855 1."
        ),
        PDF_CREDIT=(
            "Die Gutschrift wird bis zum %(due)s in Auftrag gegeben."
            " Herzlichen Dank für Ihre Geduld."
        ),
        QRBILL={
            "account": "CH5200700114802208551",
            "creditor": {
                "name": "Feinheit AG",
                "street": "Fabrikstrasse",
                "house_num": "54",
                "pcode": "8005",
                "city": "Zürich",
                "country": "CH",
            },
        },
        FONTS={
            "regular": font("ZuricBTLig.ttf"),
            "bold": font("ZuricBTBol.ttf"),
            "italic": font("ZuricBTLigIta.ttf"),
            "bolditalic": font("ZuricBTBolIta.ttf"),
        },
        URL="https://workbench.feinheit.app",
        BOOKKEEPING_EMAIL="buchhaltung@feinheit.ch",
        FEATURES={
            FEATURES.AUTODUNNING: F.USER,
            FEATURES.AWT_WARNING_INDIVIDUAL: F.USER,
            FEATURES.AWT_WARNING_ALL: F.USER,
            FEATURES.BOOKKEEPING: F.USER,
            FEATURES.BREAKS_NAG: F.ALWAYS,
            FEATURES.CAMPAIGNS: F.ALWAYS,
            FEATURES.COFFEE: F.USER,
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.DEALS: F.ALWAYS,
            FEATURES.DISABLE_AWT_MONITORING: F.USER,
            FEATURES.EXPENSES: F.NEVER,
            FEATURES.FOREIGN_CURRENCIES: F.NEVER,
            FEATURES.HOSTING: F.ALWAYS,
            FEATURES.INTERNAL_TYPES: F.ALWAYS,
            FEATURES.LABOR_COSTS: F.NEVER,
            FEATURES.LATE_LOGGING: F.USER,
            FEATURES.LATE_LOGGING_NAG: F.NEVER,
            FEATURES.PLANNING: F.ALWAYS,
            FEATURES.PRIDE: F.ALWAYS,
            FEATURES.PRODUCTIVITY: F.USER,
            FEATURES.PROJECTED_GROSS_MARGIN: F.ALWAYS,
            FEATURES.PERSONNEL_ADMINISTRATION: F.USER,
        },
        READ_WRITE_ADMIN=False,
    ),
    "dbpag": types.SimpleNamespace(
        TITLE="DBAG",
        CURRENCY="CHF",
        PDF_LANGUAGE="de",
        PDF_COMPANY="Die Bruchpiloten AG",
        PDF_ADDRESS=(
            "Die Bruchpiloten AG · Fabrikstrasse 54 · 8005 Zürich · diebruchpiloten.com"
        ),
        PDF_VAT_NO="CHE-239.647.366 MWST",
        PDF_OFFER_TERMS=(
            "Bestandteil dieser Offerte sind die zum Zeitpunkt"
            " des Vertragsabschlusses aktuellen Allgemeinen"
            " Geschäftsbedingungen der Die Bruchpiloten AG."
        ),
        PDF_OFFER_AGREEMENT=None,
        PDF_LOGO_SETTINGS=None,
        PDF_INVOICE_PAYMENT=(
            "Wir bedanken uns für die Überweisung des Betrags mit Angabe"
            " der Rechnungsnummer %(code)s als Zahlungszweck bis zum %(due)s"
            " auf ZKB Konto IBAN CH78 0070 0110 0070 4877 9."
        ),
        PDF_CREDIT=(
            "Die Gutschrift wird bis zum %(due)s in Auftrag gegeben."
            " Herzlichen Dank für Ihre Geduld."
        ),
        QRBILL={
            "account": "CH7800700110007048779",
            "creditor": {
                "name": "Die Bruchpiloten AG",
                "street": "Fabrikstrasse",
                "house_num": "54",
                "pcode": "8005",
                "city": "Zürich",
                "country": "CH",
            },
        },
        FONTS={
            "regular": font("HelveticaNeueLight.ttf"),
            "bold": font("HelveticaNeueBold.ttf"),
            "italic": font("HelveticaNeueLightItalic.ttf"),
            "bolditalic": font("HelveticaNeueBoldItalic.ttf"),
        },
        URL="https://workbench.diebruchpiloten.com",
        BOOKKEEPING_EMAIL=None,
        FEATURES={
            FEATURES.AUTODUNNING: F.USER,
            FEATURES.AWT_WARNING_INDIVIDUAL: F.USER,
            FEATURES.AWT_WARNING_ALL: F.USER,
            FEATURES.BOOKKEEPING: F.ALWAYS,
            FEATURES.BREAKS_NAG: F.ALWAYS,
            FEATURES.CAMPAIGNS: F.NEVER,
            FEATURES.COFFEE: F.NEVER,
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.DEALS: F.NEVER,
            FEATURES.DISABLE_AWT_MONITORING: F.NEVER,
            FEATURES.EXPENSES: F.ALWAYS,
            FEATURES.FOREIGN_CURRENCIES: F.NEVER,
            FEATURES.HOSTING: F.NEVER,
            FEATURES.INTERNAL_TYPES: F.NEVER,
            FEATURES.LABOR_COSTS: F.NEVER,
            FEATURES.LATE_LOGGING: F.ALWAYS,
            FEATURES.LATE_LOGGING_NAG: F.NEVER,
            FEATURES.PLANNING: F.NEVER,
            FEATURES.PRIDE: F.ALWAYS,
            FEATURES.PRODUCTIVITY: F.ALWAYS,
            FEATURES.PROJECTED_GROSS_MARGIN: F.NEVER,
            FEATURES.PERSONNEL_ADMINISTRATION: F.ALWAYS,
        },
        READ_WRITE_ADMIN=False,
    ),
    "bf": types.SimpleNamespace(
        TITLE="Blindflug",
        CURRENCY="CHF",
        PDF_LANGUAGE="de",
        PDF_COMPANY="Blindflug Studios AG",
        PDF_ADDRESS=(
            "Blindflug Studios AG · Fabrikstrasse 54 · 8005 Zürich"
            " · blindflugstudios.com"
        ),
        PDF_VAT_NO="CHE-155.657.233 MWST",
        PDF_OFFER_TERMS=(
            "Bestandteil dieser Offerte sind die zum Zeitpunkt"
            " des Vertragsabschlusses aktuellen Allgemeinen"
            " Geschäftsbedingungen der Blindflug Studios AG."
        ),
        PDF_OFFER_AGREEMENT=None,
        PDF_LOGO_SETTINGS=None,
        PDF_INVOICE_PAYMENT=(
            "Wir bedanken uns für die Überweisung des Betrags mit Angabe"
            " der Rechnungsnummer %(code)s als Zahlungszweck bis zum %(due)s"
            " auf Konto IBAN CH31 0687 7705 0560 9509 7 bei der"
            " Zürcher Landbank AG."
        ),
        PDF_CREDIT=(
            "Die Gutschrift wird bis zum %(due)s in Auftrag gegeben."
            " Herzlichen Dank für Ihre Geduld."
        ),
        QRBILL={
            "account": "CH3106877705056095097",
            "creditor": {
                "name": "Blindflug Studios AG",
                "street": "Fabrikstrasse",
                "house_num": "54",
                "pcode": "8005",
                "city": "Zürich",
                "country": "CH",
            },
        },
        FONTS={
            "regular": font("HelveticaNeueLight.ttf"),
            "bold": font("HelveticaNeueBold.ttf"),
            "italic": font("HelveticaNeueLightItalic.ttf"),
            "bolditalic": font("HelveticaNeueBoldItalic.ttf"),
        },
        URL="https://workbench.blindflugstudios.com",
        BOOKKEEPING_EMAIL=None,
        FEATURES={
            FEATURES.AUTODUNNING: F.USER,
            FEATURES.AWT_WARNING_INDIVIDUAL: F.USER,
            FEATURES.AWT_WARNING_ALL: F.USER,
            FEATURES.BOOKKEEPING: F.USER,
            FEATURES.BREAKS_NAG: F.NEVER,
            FEATURES.CAMPAIGNS: F.NEVER,
            FEATURES.COFFEE: F.USER,
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.DEALS: F.ALWAYS,
            FEATURES.DISABLE_AWT_MONITORING: F.NEVER,
            FEATURES.EXPENSES: F.ALWAYS,
            FEATURES.FOREIGN_CURRENCIES: F.ALWAYS,
            FEATURES.HOSTING: F.NEVER,
            FEATURES.INTERNAL_TYPES: F.NEVER,
            FEATURES.LABOR_COSTS: F.USER,
            FEATURES.LATE_LOGGING: F.USER,
            FEATURES.LATE_LOGGING_NAG: F.NEVER,
            FEATURES.PLANNING: F.ALWAYS,
            FEATURES.PRIDE: F.NEVER,
            FEATURES.PRODUCTIVITY: F.USER,
            FEATURES.PROJECTED_GROSS_MARGIN: F.ALWAYS,
            FEATURES.PERSONNEL_ADMINISTRATION: F.USER,
        },
        READ_WRITE_ADMIN=True,
    ),
    "test": types.SimpleNamespace(
        TITLE="Test",
        CURRENCY="CHF",
        PDF_LANGUAGE="de",
        PDF_COMPANY="Feinheit AG",
        PDF_ADDRESS="Feinheit AG · Fabrikstrasse 54 · 8005 Zürich · www.feinheit.ch",
        PDF_VAT_NO="CHE-113.948.417 MWST",
        PDF_OFFER_TERMS=(
            "Bestandteil dieser Offerte sind die zum Zeitpunkt"
            " des Vertragsabschlusses aktuellen Allgemeinen"
            " Geschäftsbedingungen der Feinheit AG."
            " Die jeweils aktuelle Version finden Sie auf www.feinheit.ch/agb/."
        ),
        PDF_OFFER_AGREEMENT=None,
        PDF_LOGO_SETTINGS=None,
        PDF_INVOICE_PAYMENT=(
            "Wir bedanken uns für die Überweisung des Betrags mit Angabe"
            " der Rechnungsnummer %(code)s als Zahlungszweck bis zum %(due)s"
            " auf ZKB Konto IBAN CH52 0070 0114 8022 0855 1."
        ),
        PDF_CREDIT=(
            "Die Gutschrift wird bis zum %(due)s in Auftrag gegeben."
            " Herzlichen Dank für Ihre Geduld."
        ),
        FONTS={
            "regular": font("ZuricBTLig.ttf"),
            "bold": font("ZuricBTBol.ttf"),
            "italic": font("ZuricBTLigIta.ttf"),
            "bolditalic": font("ZuricBTBolIta.ttf"),
        },
        URL="https://workbench-test.feinheit.ch",
        BOOKKEEPING_EMAIL=None,
        FEATURES={
            FEATURES.AUTODUNNING: F.USER,
            FEATURES.AWT_WARNING_INDIVIDUAL: F.USER,
            FEATURES.AWT_WARNING_ALL: F.USER,
            FEATURES.BOOKKEEPING: F.ALWAYS,
            FEATURES.BREAKS_NAG: F.ALWAYS,
            FEATURES.CAMPAIGNS: F.NEVER,
            FEATURES.COFFEE: F.USER,
            FEATURES.CONTROLLING: F.ALWAYS,
            FEATURES.DEALS: F.ALWAYS,
            FEATURES.DISABLE_AWT_MONITORING: F.NEVER,
            FEATURES.EXPENSES: F.ALWAYS,
            FEATURES.FOREIGN_CURRENCIES: F.ALWAYS,
            FEATURES.HOSTING: F.ALWAYS,
            FEATURES.INTERNAL_TYPES: F.NEVER,
            FEATURES.LABOR_COSTS: F.ALWAYS,
            FEATURES.LATE_LOGGING: F.USER,
            FEATURES.LATE_LOGGING_NAG: F.NEVER,
            FEATURES.PLANNING: F.ALWAYS,
            FEATURES.PRIDE: F.ALWAYS,
            FEATURES.PRODUCTIVITY: F.ALWAYS,
            FEATURES.PROJECTED_GROSS_MARGIN: F.NEVER,
            FEATURES.PERSONNEL_ADMINISTRATION: F.ALWAYS,
        },
        READ_WRITE_ADMIN=False,
    ),
}[env("NAMESPACE", required=True)]

INTERNAL_IPS = ["127.0.0.1"]

if LIVE:  # pragma: no cover
    CSRF_COOKIE_SECURE = True
    X_FRAME_OPTIONS = "DENY"
    SESSION_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 604800  # One week
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_REDIRECT_EXEMPT = [
        r"^create-timestamp/",
        r"^contacts/newsletter-outreach/basecamp/",
    ]
else:
    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"

# The timestamps controller may run on other origins, it authenticates with tokens
CORS_ALLOW_ALL_ORIGINS = True
CORS_URLS_REGEX = r"^/create-timestamp/$"

if DEBUG:  # pragma: no cover
    globals().update(django_email_url(env("EMAIL_URL", default="console:")))
else:  # pragma: no cover
    globals().update(django_email_url(env("EMAIL_URL", default="smtp:")))

if env("SQL", default=False):  # pragma: no cover
    from django.utils.log import DEFAULT_LOGGING as LOGGING

    LOGGING["handlers"]["console"]["level"] = "DEBUG"
    LOGGING["loggers"]["django.db.backends"] = {
        "level": "DEBUG",
        "handlers": ["console"],
        "propagate": False,
    }

FEATURES = WORKBENCH.FEATURES
BATCH_MAX_ITEMS = 250

if SENTRY_DSN := env("SENTRY_DSN"):
    import logging

    import sentry_sdk
    from django.http import HttpRequest
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration

    # No personal data. These terms also filter IP addresses and users from
    # headers and query parameters.
    PII = ["forwarded", "-ip", "remote-", "via", "-user"]
    # sentry-sdk's hint on stderr about its setup checklist
    os.environ.setdefault("SENTRY_AGENT_HINTS", "0")
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[
            DjangoIntegration(),
            # Without it logger.error() and logger.exception() (e.g. failed
            # fairy tasks) aren't reported
            LoggingIntegration(level=None, event_level=logging.ERROR),
        ],
        # The repr of requests in local variables contains the unfiltered query
        # string (tokens, the secret of the Basecamp webhook)
        custom_repr=lambda value: (
            f"<{type(value).__name__}: {value.method} {value.path!r}>"
            if isinstance(value, HttpRequest)
            else None
        ),
        # Specify everything: the defaults of missing keys collect data
        data_collection={
            "user_info": False,
            # Messages are stored in a cookie and name customers and people
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "denylist", "terms": PII}},
            # Searches (q) contain names, code is Google's when logging in
            "url_query_params": {"mode": "denylist", "terms": [*PII, "q", "code"]},
            "http_bodies": [],
            "stack_frame_variables": {"mode": "denylist"},
            "database_query_data": False,
            "queues": False,
            "graphql": {"document": False, "variables": False},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
        },
    )

if TESTING:  # pragma: no cover
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    DATABASES["default"]["TEST"] = {"SERIALIZE": False}
    FEATURES = defaultdict(lambda: F.ALWAYS, {"COFFEE": F.USER, "LATE_LOGGING": F.USER})

BREVO_WEBHOOK_URL = env("BREVO_WEBHOOK_URL")

# Optional newsletter onboarding (Basecamp approval + Brevo transactional).
# When NEWSLETTER_OUTREACH_ENABLED is true, contacts_to_brevo creates
# NewsletterOutreach rows instead of posting to BREVO_WEBHOOK_URL.
NEWSLETTER_OUTREACH_ENABLED = env("NEWSLETTER_OUTREACH_ENABLED", default=False)
BASECAMP_ACCOUNT_ID = env("BASECAMP_ACCOUNT_ID", default="")
BASECAMP_PROJECT_ID = env("BASECAMP_PROJECT_ID", default="")
BASECAMP_TODOLIST_ID = env("BASECAMP_TODOLIST_ID", default="")
BASECAMP_ACCESS_TOKEN = env("BASECAMP_ACCESS_TOKEN", default="")
BASECAMP_USER_AGENT = env(
    "BASECAMP_USER_AGENT", default="Workbench (newsletter-outreach)"
)
NEWSLETTER_OUTREACH_WEBHOOK_SECRET = env(
    "NEWSLETTER_OUTREACH_WEBHOOK_SECRET", default=""
)
BREVO_API_KEY = env("BREVO_API_KEY", default="")
BREVO_TEMPLATE_ID = env("BREVO_TEMPLATE_ID", default="")
BREVO_CONTACT_LIST_ID = env("BREVO_CONTACT_LIST_ID", default="")
BREVO_NEWSLETTER_LIST_ID = env("BREVO_NEWSLETTER_LIST_ID", default="")
NEWSLETTER_OUTREACH_BCC = env("NEWSLETTER_OUTREACH_BCC", default="")
NEWSLETTER_OUTREACH_SENDER_SUFFIX = env("NEWSLETTER_OUTREACH_SENDER_SUFFIX", default="")
