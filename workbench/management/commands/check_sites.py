import sentry_sdk
from django.conf import settings
from django.core.management import BaseCommand
from django.utils.translation import override

from workbench.hosting.checks import blocked_renewals, check_hosts
from workbench.hosting.models import Site
from workbench.tools.mails import render_mail


# Sentry alerts when the job fails or doesn't run. The interval counts from
# the last run, the schedule itself stays in the cronjob.
MONITOR = {
    "schedule": {"type": "interval", "value": 1, "unit": "day"},
    "checkin_margin": 60,  # Minutes
    "max_runtime": 60,
}


def sites_mail(*, to):
    sites = list(Site.objects.active().select_related("server"))
    checks = check_hosts(host for site in sites for host in site.host_names())
    problems = []
    for site in sites:
        hosts = list(dict.fromkeys(site.host_names()))
        failed = [checks[host] for host in hosts if checks[host].problem]
        renewals = blocked_renewals(checks, hosts)
        if failed or renewals:
            problems.append((site, failed, renewals))
    return render_mail(
        "hosting/check_sites",
        {
            "sites": sites,
            "hosts": len(checks),
            "failed": sum(1 for check in checks.values() if check.problem),
            "problems": problems,
            "next_to_expire": min(
                (check for check in checks.values() if check.expires_on),
                key=lambda check: check.expires_on,
                default=None,
            ),
        },
        to=to,
    )


class Command(BaseCommand):
    help = "Mails whether the hosted sites respond and their certificates are valid"

    def add_arguments(self, parser):
        parser.add_argument(
            "--mailto", help="Addresses separated by commas, prints the mail if missing"
        )

    def handle(self, **options):
        with override(settings.WORKBENCH.PDF_LANGUAGE):
            if not options["mailto"]:
                mail = sites_mail(to=[])
                self.stdout.write(f"{mail.subject}\n\n{mail.body}")
                return
            with sentry_sdk.monitor(monitor_slug="check-sites", monitor_config=MONITOR):
                sites_mail(to=options["mailto"].split(",")).send()
