from workbench import generic
from workbench.hosting.checks import (
    check_hosts,
    names_without_address,
    next_to_expire,
    site_problems,
)
from workbench.hosting.forms import SiteContactDeleteForm
from workbench.hosting.models import Site


class SiteContactDeleteView(generic.DeleteView):
    delete_form_class = SiteContactDeleteForm

    def get_success_url(self):
        return self.object.site.get_absolute_url()


class SiteCheckView(generic.DetailView):
    """Checks the host names of one site now, like the daily mail"""

    model = Site

    def get_template_names(self):
        return [
            "hosting/_site_check_results.html"
            if self.request.GET.get("results")
            else "hosting/site_check.html"
        ]

    def get_context_data(self, **kwargs):
        if not self.request.GET.get("results"):
            return super().get_context_data(site=self.object, **kwargs)
        hosts = self.object.host_names()
        # No second chance, somebody is waiting
        checks = check_hosts(hosts, retry=False)
        failed, renewals = site_problems(
            self.object, checks, names_without_address(checks)
        )
        return super().get_context_data(
            site=self.object,
            hosts=hosts,
            failed=failed,
            renewals=renewals,
            next_to_expire=next_to_expire(checks),
            **kwargs,
        )
