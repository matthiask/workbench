from django import template


register = template.Library()


@register.tag
def formset(parser, token):
    """
    Implements formsets where subforms can be added using the
    ``towel_add_subform`` javascript method::

        {% formset formset "activities" %}
            ... form code
        {% endformset %}
    """

    tokens = token.split_contents()
    nodelist = parser.parse(("endformset",))
    parser.delete_first_token()

    return DynamicFormsetNode(tokens[1], tokens[2], nodelist)


@register.filter
def management_form(formset):
    """Browsers restore the number of forms after a reload or when going back,
    but not the added forms"""
    form = formset.management_form
    for field in form.fields.values():
        field.widget.attrs["autocomplete"] = "off"
    return form


class DynamicFormsetNode(template.Node):
    def __init__(self, formset, slug, nodelist):
        self.formset = template.Variable(formset)
        self.slug = template.Variable(slug)
        self.nodelist = nodelist

    def sorted_forms(self, formset):
        """Submitted forms which are shown again (errors, warnings) keep the
        order they have been sorted into"""
        forms = list(enumerate(formset.forms))
        if not formset.is_bound:
            return forms

        def position(row):
            _idx, form = row
            try:
                return (0, int(form["position"].value()))
            except KeyError, TypeError, ValueError:
                # New ones without position go at the end
                return (1, 0)

        return sorted(forms, key=position)

    def render(self, context):
        formset = self.formset.resolve(context)
        slug = self.slug.resolve(context)

        result = [str(management_form(formset))]

        with context.push(form_id="%s-empty" % slug, form=formset.empty_form):
            result.extend((
                '<script type="text/template" id="%s-empty">' % slug,
                self.nodelist.render(context),
                "</script>",
            ))

        for idx, form in self.sorted_forms(formset):
            with context.push(form_id=f"{slug}-{idx}", form=form):
                result.append(self.nodelist.render(context))

        return "".join(result)
