"""Do the hosted sites respond, and are their certificates renewed? Not
whether they work: errors of the sites themselves are reported elsewhere."""

import datetime as dt
import http.client
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import certifi
from django.utils.translation import gettext as _


TIMEOUT = 15  # Seconds, for connecting and for each read
RETRY_AFTER = 20  # Seconds, short interruptions aren't worth a mail
WORKERS = 10
# Certificates are renewed weeks ahead, fewer days mean that it failed
CERTIFICATE_DAYS = 14
# Answers of the server in front of a site which doesn't respond. Everything
# else, also 500, comes from the site.
NOT_RESPONDING = {502, 503, 504}
# Answers of the resolver that there's no address, others are interruptions
NO_ADDRESS = {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)}


@dataclass
class Check:
    host: str
    status: int | None = None
    error: Exception | None = None
    expires_on: dt.date | None = None
    names: frozenset[str] = frozenset()  # All host names of the certificate

    @property
    def ascii_host(self):
        """The host name as in certificates"""
        try:
            return self.host.encode("idna").decode("ascii")
        except UnicodeError:
            return self.host

    def read_certificate(self, certificate):
        self.expires_on = dt.datetime.fromtimestamp(
            ssl.cert_time_to_seconds(certificate["notAfter"]), dt.UTC
        ).date()
        self.names = frozenset(
            name.lower()
            for kind, name in certificate.get("subjectAltName", ())
            if kind == "DNS"
        )

    @property
    def days_left(self):
        return self.expires_on and (self.expires_on - dt.date.today()).days

    @property
    def expires_soon(self):
        return self.expires_on is not None and self.days_left < CERTIFICATE_DAYS

    @property
    def problem(self):
        """What's wrong in the active language, or an empty string"""
        if self.error:
            return _describe(self.error)
        if self.status in NOT_RESPONDING:
            return f"{self.status} {http.client.responses[self.status]}"
        if self.expires_soon:
            return _("The certificate expires in %(days)s days, on %(date)s.") % {
                "days": self.days_left,
                "date": self.expires_on.strftime("%d.%m.%Y"),
            }
        return ""


def _no_address(exc):
    return isinstance(exc, socket.gaierror) and exc.errno in NO_ADDRESS


def _describe(exc):
    """Not called by the threads, which don't know the active language"""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return _("Invalid certificate: %s") % exc.verify_message
    if _no_address(exc):
        return _("The host name has no address.")
    if isinstance(exc, http.client.InvalidURL):
        return _("Invalid host name.")
    if isinstance(exc, TimeoutError):
        return _("No answer within %s seconds.") % TIMEOUT
    return _("No connection: %s") % (exc or type(exc).__name__)


def check_host(host):
    """One request to the host's front page, redirects aren't followed: they
    are an answer too"""
    check = Check(host)
    # The container has no root certificates of its own
    context = ssl.create_default_context(cafile=certifi.where())
    try:
        connection = http.client.HTTPSConnection(host, timeout=TIMEOUT, context=context)
    except http.client.InvalidURL as exc:  # E.g. entered with https://
        check.error = exc
        return check
    try:
        connection.connect()
        check.read_certificate(connection.sock.getpeercert())
        connection.request("GET", "/", headers={"User-Agent": "Workbench site check"})
        check.status = connection.getresponse().status
    except (OSError, http.client.HTTPException, UnicodeError) as exc:
        check.error = exc
    finally:
        connection.close()
    return check


def check_hosts(hosts, *, retry=True):
    """Checks by host name; hosts not responding get a second chance"""

    def run(names):
        with ThreadPoolExecutor(WORKERS) as executor:
            return {check.host: check for check in executor.map(check_host, names)}

    checks = run(dict.fromkeys(hosts))
    failed = [host for host, check in checks.items() if check.problem]
    if retry and failed:
        time.sleep(RETRY_AFTER)
        checks |= run(failed)
    return checks


def has_no_address(host):
    try:
        socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return _no_address(exc)
    except UnicodeError:
        pass
    return False


def names_without_address(checks):
    """Host names without address, as in certificates: those checked, and the
    other names in their certificates. Nobody may have entered those in
    Workbench, or not anymore."""
    checked = {check.ascii_host: check for check in checks.values()}
    others = sorted(
        name
        for name in frozenset().union(*(check.names for check in checks.values()))
        if name not in checked and not name.startswith("*.")
    )
    with ThreadPoolExecutor(WORKERS) as executor:
        missing = list(executor.map(has_no_address, others))
    return {host for host, check in checked.items() if _no_address(check.error)} | {
        name for name, is_missing in zip(others, missing, strict=True) if is_missing
    }


def blocked_renewals(checks, hosts, missing):
    """Warnings about certificates of these hosts which can't be renewed:
    they cover host names without address (``names_without_address()``) too.
    Certificates are only renewed as a whole, after all of their names have
    been checked; until they expire, everything seems fine."""
    certificates = {
        (check.expires_on, check.names)
        for host in hosts
        if (check := checks[host]).names & missing
    }
    return [
        _(
            "The certificate expires on %(date)s and can't be renewed: it covers"
            " %(count)s host names, these have no address: %(missing)s."
        )
        % {
            "date": expires_on.strftime("%d.%m.%Y"),
            "count": len(names),
            "missing": ", ".join(sorted(names & missing)),
        }
        for expires_on, names in sorted(
            certificates, key=lambda row: (row[0], sorted(row[1]))
        )
    ]


def site_problems(site, checks, missing):
    """The failed checks of the site's host names and the warnings about their
    certificates"""
    hosts = list(dict.fromkeys(site.host_names()))
    failed = [checks[host] for host in hosts if checks[host].problem]
    return failed, blocked_renewals(checks, hosts, missing)


def next_to_expire(checks):
    """The check with the certificate expiring first, or None"""
    return min(
        (check for check in checks.values() if check.expires_on),
        key=lambda check: check.expires_on,
        default=None,
    )
