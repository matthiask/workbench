from workbench import generic
from workbench.hosting.forms import SiteContactDeleteForm


class SiteContactDeleteView(generic.DeleteView):
    delete_form_class = SiteContactDeleteForm

    def get_success_url(self):
        return self.object.site.get_absolute_url()
