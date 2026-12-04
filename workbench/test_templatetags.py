import datetime as dt
from decimal import Decimal

from django.template import Context, Template, TemplateSyntaxError
from django.test import TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.templatetags.workbench import (
    analyze_projects,
    clamped,
    field_value_pairs,
    link_or_none,
    total_incl_tax,
)


class TemplateTagsTest(TestCase):
    def test_clamped(self):
        """Long descriptions hide the rest until clicked or found by the
        browser's search, URLs aren't cut"""
        self.assertEqual(
            clamped("Short <b>", "https://example.com/1"),
            '<div class="wb-clamp" data-clamp><span class="wb-clamp-excerpt">'
            'Short &lt;b&gt;<br><em><a href="https://example.com/1"'
            ' rel="nofollow">https://example.com/1</a></em></span></div>',
        )
        self.assertEqual(clamped("", ""), "")

        html = clamped("One\nTwo\nThree", "https://example.com/1")
        self.assertIn(">One<br>Two</span>", html)
        self.assertIn(
            '<div class="wb-clamp-rest" hidden="until-found" data-foldable>'
            "<br>Three<br><em>",
            html,
        )

        url = "https://example.com/" + "x" * 200
        html = clamped("word " * 20 + url, "")
        self.assertIn(">" + "word " * 19 + "word</span>", html)
        self.assertIn(f'href="{url}"', html)

    def test_total_incl_tax(self):
        """Totals incl. tax are marked, amounts are excl. tax by default"""
        deactivate_all()
        invoice = factories.InvoiceFactory.create(subtotal=100, liable_to_vat=True)
        self.assertHTMLEqual(
            total_incl_tax(invoice),
            '107.70 <span class="badge text-bg-light wb-tax-badge">incl. tax</span>',
        )
        invoice.liable_to_vat = False
        invoice.save()
        self.assertEqual(total_incl_tax(invoice), "100.00")

    def test_mark_current(self):
        """{% mark_current %}"""
        t = Template("""
            {% load mark_current %}
            {% mark_current path %}
            <a href="/a/">a</a>
            <a href="/b/">b</a>
            <a class="c" href="/c/">c</a>
            <a class="d" href="/d/">d</a>
            <ul>
            <li><a href="/e/">e</a></li>
            <li class="f"><a href="/f/">f</a></li>
            <li class="g"><a class="g" href="/g/">g</a></li>
            </ul>
            {% endmark_current %}
            """)

        for path, exists, notexists in [
            (
                "/a/bla/",
                '<a class="active" href="/a/">a</a>',
                '<a class="active" href="/b/">',
            ),
            (
                "/c/bla/",
                '<a class="c active" href="/c/">c</a>',
                '<a class="d active" href="/d/">',
            ),
            ("/e/bla/", '<li class="active"><a class="active" href="/e/">', ""),
            # Small inconsistency: there is a class so only classes are changed,
            # but the anchor has no class and so gets no .active class either.
            ("/f/bla/", '<li class="f active"><a href="/f/">', ""),
            ("/g/bla/", '<li class="g active"><a class="g active" href="/g/">', ""),
        ]:
            with self.subTest(path=path, exists=exists, notexists=notexists):
                html = t.render(Context({"path": path}))
                self.assertIn(exists, html)
                if notexists:
                    self.assertNotIn(notexists, html)

    def test_mark_current_multiline(self):
        """Tags spanning several lines (as formatted by djangofmt) are marked
        too"""
        t = Template("""
            {% load mark_current %}
            {% mark_current path %}
            <a
              class="nav-link"
              href="/contacts/"
              data-search-path="/contacts/people/"
            >Contacts</a>
            {% endmark_current %}
            """)
        html = t.render(Context({"path": "/contacts/organizations/"}))
        self.assertIn('class="nav-link active"', html)

    def test_invalid(self):
        """Invalid mark_current usage (no argument)"""
        with self.assertRaises(TemplateSyntaxError):
            Template("{% load mark_current %}{% mark_current %}")

    def test_bar(self):
        """{% bar %} template tag"""
        t = Template("{% load workbench %}{% bar value one %}")
        self.assertEqual(
            t.render(Context({"value": 10, "one": 100})),
            '<div class="wb-bar" data-bs-toggle="tooltip" data-bs-placement="bottom" title="10%"><div class="progress progress-line">'
            '<div class="progress-bar bg-success" role="progressbar"'
            ' style="width:10%"></div></div></div>',
        )
        self.assertEqual(
            t.render(Context({"value": 80, "one": 100})),
            '<div class="wb-bar" data-bs-toggle="tooltip" data-bs-placement="bottom" title="80%"><div class="progress progress-line"><div class="progress-bar bg-success" role="progressbar" style="width:75%"></div><div class="progress-bar bg-caveat" role="progressbar" style="width:5%"></div></div></div>',
        )
        self.assertEqual(
            t.render(Context({"value": 150, "one": 100})),
            '<div class="wb-bar" data-bs-toggle="tooltip" data-bs-placement="bottom" title="150%"><div class="progress progress-line"><div class="progress-bar bg-success" role="progressbar" style="width:50.0%"></div><div class="progress-bar bg-caveat" role="progressbar" style="width:16.67%"></div><div class="progress-bar bg-danger" role="progressbar" style="width:33.33%"></div></div></div>',
        )

    def test_bar_unit(self):
        """The tooltip shows the values when the unit is known"""
        deactivate_all()
        t = Template(
            "{% load workbench %}{% bar value one surcharge=surcharge unit='hours' %}"
        )
        html = t.render(Context({"value": 6, "one": 10, "surcharge": 3}))
        self.assertIn('title="6.0h + 3.0h surcharges of 10.0h (90%)"', html)
        html = t.render(Context({"value": 6, "one": 10, "surcharge": 0}))
        self.assertIn('title="6.0h of 10.0h (60%)"', html)

    def test_bar_surcharge(self):
        """Surcharges (hours for invoicing above the hours) use up the budget too"""
        deactivate_all()
        t = Template("{% load workbench %}{% bar value one surcharge=surcharge %}")
        self.assertEqual(
            t.render(Context({"value": 60, "one": 100, "surcharge": 30})),
            '<div class="wb-bar" data-bs-toggle="tooltip" data-bs-placement="bottom" title="90% (30% surcharges)"><div class="progress progress-line">'
            '<div class="progress-bar bg-success" role="progressbar" style="width:60%"></div>'
            '<div class="progress-bar bg-success wb-surcharge" role="progressbar" style="width:15%"></div>'
            '<div class="progress-bar bg-caveat wb-surcharge" role="progressbar" style="width:15%"></div>'
            "</div></div>",
        )
        self.assertEqual(
            t.render(Context({"value": 100, "one": 100, "surcharge": 100})),
            '<div class="wb-bar" data-bs-toggle="tooltip" data-bs-placement="bottom" title="200% (100% surcharges)"><div class="progress progress-line">'
            '<div class="progress-bar bg-success" role="progressbar" style="width:37.5%"></div>'
            '<div class="progress-bar bg-caveat" role="progressbar" style="width:12.5%"></div>'
            '<div class="progress-bar bg-danger wb-surcharge" role="progressbar" style="width:50.0%"></div>'
            "</div></div>",
        )
        # Nothing changes without (positive) surcharges
        self.assertEqual(
            t.render(Context({"value": 10, "one": 100, "surcharge": -5})),
            '<div class="wb-bar" data-bs-toggle="tooltip" data-bs-placement="bottom" title="10%"><div class="progress progress-line">'
            '<div class="progress-bar bg-success" role="progressbar"'
            ' style="width:10%"></div></div></div>',
        )

    def test_pie(self):
        """{% pie %} template tag"""
        t = Template("{% load workbench %}{% pie 1 3 %}")
        self.assertEqual(
            t.render(Context()),
            """<svg width="22" height="22" class="pie bad" style="display: inline-block">
  <circle r="10" cx="10" cy="10" class="pie-circle" />
  <path d="M 10 0 A 10 10 0 0 1 18.66025403784439 14.999999999999998 L 10 10 z" class="pie-arc" />
</svg>""",
        )

        t = Template("{% load workbench %}{% pie 1 0 %}")
        self.assertEqual(
            t.render(Context()),
            """<svg width="22" height="22" class="pie bad" style="display: inline-block">
  <circle r="10" cx="10" cy="10" class="pie-circle" />
  <path d="M 10 0 A 10 10 0 0 1 10.0 0.0 L 10 10 z" class="pie-arc" />
</svg>""",
        )

    def test_link_or_none(self):
        """{% link_or_none %} with special values"""
        self.assertEqual(link_or_none(0), 0)
        self.assertEqual(str(link_or_none(None)), "&ndash;")

    def test_field_value_pairs(self):
        """The |field_value_pairs filter does what it should"""
        deactivate_all()
        absence = factories.AbsenceFactory.create(starts_on=dt.date(2020, 1, 1))
        pairs = dict(field_value_pairs(absence))

        self.assertEqual(pairs["Starts on"], "01.01.2020")
        self.assertEqual(pairs["Ends on"], None)
        self.assertEqual(pairs["Reason"], "vacation")
        self.assertEqual(pairs["Is vacation"], "yes")

    def test_analyze_projects(self):
        """The project list's bars: budgeted hours, logged hours and the
        surcharge (hours for invoicing above the hours) per project"""
        project = factories.ProjectFactory.create()
        service = factories.ServiceFactory.create(project=project, effort_hours=10)
        other = factories.ServiceFactory.create(project=project)
        factories.LoggedHoursFactory.create(service=service, hours=2)
        factories.LoggedHoursFactory.create(
            service=other, hours=3, hours_for_invoicing=5
        )
        empty = factories.ProjectFactory.create()

        project, empty = analyze_projects([project, empty])
        self.assertEqual(
            project.analyzed,
            {
                "service_hours": Decimal("10.0"),
                "logged_hours": Decimal("5.0"),
                "surcharge": Decimal("2.0"),
            },
        )
        self.assertEqual(
            empty.analyzed,
            {"service_hours": 0, "logged_hours": 0, "surcharge": 0},
        )
