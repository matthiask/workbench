from workbench import generic
from workbench.hosting.checks import check_site, next_to_expire, site_problems
from workbench.hosting.forms import SiteContactDeleteForm
from workbench.hosting.models import Site


class SiteContactDeleteView(generic.DeleteView):
    delete_form_class = SiteContactDeleteForm

    def get_success_url(self):
        return self.object.site.get_absolute_url()


class SiteCheckView(generic.DetailView):
    """Checks the host names of one site now, like the daily mail"""

    model = Site
    template_name = "hosting/site_check.html"

    def get_context_data(self, **kwargs):
        checks = check_site(
            self.object,
            other_hosts=[
                host for site in Site.objects.active() for host in site.host_names()
            ],
        )
        failed, renewals = site_problems(self.object, checks)
        hosts = list(dict.fromkeys(self.object.host_names()))
        return super().get_context_data(
            site=self.object,
            hosts=hosts,
            failed=failed,
            renewals=renewals,
            next_to_expire=next_to_expire({host: checks[host] for host in hosts}),
            **kwargs,
        )
