import datetime as dt
import http.client
import io
import os
import socket
import ssl
from unittest.mock import MagicMock, patch

from django.core import mail
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.utils.translation import deactivate_all, override

from workbench import factories
from workbench.hosting import checks
from workbench.hosting.checks import (
    Check,
    blocked_renewals,
    check_host,
    check_hosts,
    names_without_address,
)
from workbench.tools.testing import MODAL, html_mail
from workbench.tools.validation import in_days


def _connection(*, status=200, days=60, error=None):
    connection = MagicMock()
    connection.connect.side_effect = error
    expires = dt.datetime.combine(in_days(days), dt.time(12))
    connection.sock.getpeercert.return_value = {
        "notAfter": expires.strftime("%b %d %H:%M:%S %Y GMT"),
        "subjectAltName": (("DNS", "example.com"), ("DNS", "www.example.com")),
    }
    connection.getresponse.return_value.status = status
    return patch.object(http.client, "HTTPSConnection", return_value=connection)


class ChecksTest(SimpleTestCase):
    def setUp(self):
        deactivate_all()

    def test_answers(self):
        """The site has to respond, not to work"""
        for status in [200, 301, 401, 404, 500]:
            with self.subTest(status=status), _connection(status=status):
                check = check_host("example.com")
                self.assertEqual(check.problem, "")
                self.assertEqual(check.days_left, 60)
                self.assertEqual(check.names, {"example.com", "www.example.com"})
        for status, problem in [
            (502, "502 Bad Gateway"),
            (503, "503 Service Unavailable"),
            (504, "504 Gateway Timeout"),
        ]:
            with self.subTest(status=status), _connection(status=status):
                self.assertEqual(check_host("example.com").problem, problem)

    def test_certificates(self):
        with _connection(days=14):
            self.assertEqual(check_host("example.com").problem, "")
        with _connection(days=13):
            self.assertIn("expires in 13 days", check_host("example.com").problem)

    def test_no_connection(self):
        invalid = ssl.SSLCertVerificationError(1, "failed")
        invalid.verify_message = "certificate has expired"
        for error, problem in [
            (
                socket.gaierror(socket.EAI_NONAME, "unknown"),
                "The host name has no address.",
            ),
            (TimeoutError(), "No answer within 15 seconds."),
            (invalid, "Invalid certificate: certificate has expired"),
            (
                ConnectionRefusedError(61, "Refused"),
                "No connection: [Errno 61] Refused",
            ),
            (http.client.BadStatusLine(""), "No connection: "),
            # The resolver didn't answer, the host name may have an address
            (
                socket.gaierror(socket.EAI_AGAIN, "Temporary failure"),
                "No connection: ",
            ),
        ]:
            with self.subTest(error=error), _connection(error=error):
                self.assertTrue(check_host("example.com").problem.startswith(problem))

    def test_invalid_host_names(self):
        """Sites entered with a scheme, a space etc. are problems of their
        own, they don't stop the check of the others"""
        for host in ["https://www.example.com", "intranet beispiel", "a.ch:abc"]:
            with self.subTest(host=host):
                self.assertEqual(check_host(host).problem, "Invalid host name.")

    def test_names_without_address(self):
        """Names in certificates which nobody entered in Workbench (or whose
        site has been archived) are looked up, wildcards can't be"""
        errors = {
            "gone.example.com": socket.EAI_NONAME,
            "unknown.example.com": socket.EAI_AGAIN,
        }

        def getaddrinfo(host, *args, **kwargs):
            self.assertNotIn("*", host)
            self.assertNotEqual(host, "a.example.com")
            if host in errors:
                raise socket.gaierror(errors[host], "unknown")
            return []

        names = {"a.example.com", "b.example.com", "*.example.com", *errors}
        result = {"a.example.com": Check("a.example.com", 200, names=frozenset(names))}
        with patch.object(socket, "getaddrinfo", getaddrinfo):
            self.assertEqual(names_without_address(result), {"gone.example.com"})

    def test_blocked_renewals(self):
        """Certificates can't be renewed when one of their names has no
        address anymore, whichever site it belongs to"""
        gone = socket.gaierror(socket.EAI_NONAME, "unknown")
        names = frozenset(["a.example.com", "xn--b-0fa.example.com", "c.example.com"])
        result = {
            check.host: check
            for check in [
                Check("a.example.com", 200, expires_on=in_days(60), names=names),
                Check("c.example.com", 200, expires_on=in_days(60), names=names),
                # Same name as in the certificate, entered differently
                Check("b\xe4.example.com", error=gone),
                # Not in any certificate
                Check("d.example.com", error=gone),
                Check(
                    "e.example.com",
                    200,
                    expires_on=in_days(60),
                    names={"e.example.com"},
                ),
            ]
        }
        missing = names_without_address(result)
        [message] = blocked_renewals(
            result, ["a.example.com", "c.example.com"], missing
        )
        self.assertIn("expires on " + in_days(60).strftime("%d.%m.%Y"), message)
        self.assertIn("3 host names", message)
        self.assertIn("xn--b-0fa.example.com", message)
        self.assertNotIn("d.example.com", message)
        self.assertEqual(blocked_renewals(result, ["e.example.com"], missing), [])
        # Other problems (a short interruption) don't say anything about DNS
        result["b\xe4.example.com"] = Check("b\xe4.example.com", status=502)
        self.assertNotIn("xn--b-0fa.example.com", names_without_address(result))

    def test_root_certificates(self):
        """The container has no root certificates of its own, all
        certificates would be invalid"""
        with (
            patch.dict(os.environ, SSL_CERT_FILE="/nowhere", SSL_CERT_DIR="/nowhere"),
            _connection() as connection,
        ):
            check_host("example.com")
        context = connection.call_args[1]["context"]
        self.assertGreater(len(context.get_ca_certs()), 50)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_second_chance(self):
        """Hosts with problems are checked again, the others aren't"""
        calls = []

        def check(host):
            calls.append(host)
            return Check(host, status=502 if calls.count(host) < 2 else 200)

        def always_fine(host):
            return Check(host, status=200) if host == "a" else check(host)

        with (
            patch.object(checks, "check_host", always_fine),
            patch.object(checks, "RETRY_AFTER", 0),
        ):
            result = check_hosts(["a", "b", "b"])
        self.assertEqual(list(result), ["a", "b"])
        self.assertEqual([check.problem for check in result.values()], ["", ""])
        self.assertEqual(calls, ["b", "b"])


class CheckSitesTest(TestCase):
    def setUp(self):
        deactivate_all()
        self.site = factories.SiteFactory.create(
            title="www.example.com", domains="example.com\nold.example.com"
        )
        factories.SiteFactory.create(title="gone.example.com", is_archived=True)

    def run_command(self, *args, failing=(), **kwargs):
        def check(host):
            if host in failing:
                return Check(host, error=socket.gaierror(socket.EAI_NONAME, "unknown"))
            return Check(
                host,
                status=200,
                expires_on=in_days(40),
                names=frozenset(["www.example.com", "example.com", "old.example.com"]),
            )

        with (
            patch.object(checks, "check_host", check),
            patch.object(checks, "has_no_address", lambda name: name in failing),
            patch.object(checks, "RETRY_AFTER", 0),
            patch("sentry_sdk.crons.decorator.capture_checkin") as checkin,
        ):
            try:
                call_command("check_sites", *args, **kwargs)
            finally:
                self.statuses = [call[1]["status"] for call in checkin.call_args_list]

    def test_mail_always(self):
        """The mail is sent when everything is fine too"""
        self.run_command("--mailto=a@example.com,b@example.com")
        [message] = mail.outbox
        self.assertEqual(message.to, ["a@example.com", "b@example.com"])
        self.assertEqual(message.subject, "Sites: Alles antwortet")
        self.assertIn("3 Hostnamen von 1 aktiven Sites", message.body)
        self.assertNotIn("gone.example.com", message.body)
        self.assertIn(in_days(40).strftime("%d.%m.%Y"), html_mail(message))
        self.assertEqual(self.statuses, ["in_progress", "ok"])

    def test_problems(self):
        self.run_command("--mailto=a@example.com", failing=["old.example.com"])
        [message] = mail.outbox
        self.assertEqual(message.subject, "Sites: 1 mit Problemen")
        text = "old.example.com: Der Hostname hat keine Adresse."
        self.assertIn(f"www.example.com ({self.site.server})\n! ", message.body)
        self.assertIn(f"\n- {text}\n", message.body)
        self.assertIn(self.site.get_absolute_url(), html_mail(message))
        self.assertNotIn("- example.com", message.body)
        warning = "nicht erneuert werden"
        self.assertEqual(message.body.count(warning), 1)
        self.assertEqual(html_mail(message).count(warning), 1)

    def test_counts_sites(self):
        """The subject counts sites, not their host names, also those whose
        certificate can't be renewed because of another site's host name"""
        factories.SiteFactory.create(title="other.example.com")
        self.run_command(
            "--mailto=a@example.com",
            failing=["www.example.com", "example.com", "old.example.com"],
        )
        # other.example.com responds, with a certificate for all host names
        self.assertEqual(mail.outbox[0].subject, "Sites: 2 mit Problemen")

    def test_removed_host_names(self):
        """Removing a host name without address from the site doesn't remove
        it from the certificate, whose renewal stays blocked"""
        self.site.domains = "example.com"
        self.site.save()
        self.run_command("--mailto=a@example.com", failing=["old.example.com"])
        [message] = mail.outbox
        self.assertEqual(message.subject, "Sites: 1 mit Problemen")
        self.assertIn("keine Adresse: old.example.com", message.body)

    def test_failures_reach_sentry(self):
        with (
            patch("workbench.tools.mails.EmailMultiAlternatives.send") as send,
            self.assertRaises(OSError),
        ):
            send.side_effect = OSError
            self.run_command("--mailto=a@example.com")
        self.assertEqual(self.statuses, ["in_progress", "error"])

    def test_without_mail(self):
        """Runs by hand print the mail and don't count for Sentry"""
        with override("en"):
            out = io.StringIO()
            self.run_command(stdout=out)
        self.assertIn("Sites: Alles antwortet", out.getvalue())
        self.assertEqual((mail.outbox, self.statuses), ([], []))


class CheckSiteViewTest(TestCase):
    def setUp(self):
        self.enterContext(override("en"))
        self.site = factories.SiteFactory.create(
            title="www.example.com", domains="example.com"
        )
        self.client.force_login(self.site.owned_by)

    def check(self, *, failing=(), names=("www.example.com", "example.com")):
        self.checked = []

        def check(host):
            self.checked.append(host)
            if host in failing:
                return Check(host, error=socket.gaierror(socket.EAI_NONAME, "unknown"))
            return Check(
                host, status=200, expires_on=in_days(40), names=frozenset(names)
            )

        with (
            patch.object(checks, "check_host", check),
            patch.object(checks, "has_no_address", lambda name: name in failing),
            patch.object(checks, "RETRY_AFTER", 0),
        ):
            # The dialog opens at once and loads the results
            response = self.client.get(self.site.urls["check"], headers=MODAL)
            self.assertContains(response, "Checking")
            self.assertEqual(self.checked, [])
            url = f"{self.site.urls['check']}?results=1"
            self.assertContains(response, f'hx-get="{url}"')
            response = self.client.get(url, headers=MODAL)
            self.assertNotContains(response, "modal-dialog")
        # No second chance, somebody is waiting for the answer
        self.assertEqual(len(self.checked), len(set(self.checked)))
        return response

    def test_check(self):
        """Only the host names of this site are checked, once"""
        factories.SiteFactory.create(title="unrelated.example.com")
        self.assertContains(
            self.client.get(self.site.get_absolute_url()),
            f'href="{self.site.urls["check"]}"',
        )
        response = self.check()
        self.assertContains(response, "Everything responds")
        self.assertContains(response, in_days(40).strftime("%d.%m.%Y"))
        self.assertEqual(sorted(self.checked), ["example.com", "www.example.com"])

        response = self.check(failing=["example.com"])
        self.assertNotContains(response, "Everything responds")
        self.assertContains(response, "The host name has no address.", 1)
        self.assertContains(response, "be renewed", 1)

    def test_other_names(self):
        """Any host name of the certificate blocks its renewal, also when
        it isn't in Workbench (anymore), like in the daily mail"""
        response = self.check(
            failing=["other.example.com"],
            names=["www.example.com", "example.com", "other.example.com"],
        )
        self.assertNotContains(response, "Everything responds")
        self.assertContains(response, "be renewed", 1)
        self.assertNotContains(response, "The host name has no address.")
