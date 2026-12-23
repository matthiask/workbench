import datetime as dt
import json
import os
from unittest import mock

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.expenses.models import ExchangeRates, ExpenseReport
from workbench.expenses.rates import exchange_rates
from workbench.logbook.models import LoggedCost
from workbench.tools.formats import local_date_format
from workbench.tools.pdf import PDFDocument
from workbench.tools.testing import MODAL, check_code, messages
from workbench.tools.validation import in_days


class ExpensesTest(TestCase):
    fixtures = ["exchangerates.json"]

    def setUp(self):
        deactivate_all()

    def test_logged_cost_deletion(self):
        """Archived logged costs cannot be deleted, others can"""
        costs = factories.LoggedCostFactory.create(archived_at=timezone.now())
        self.client.force_login(costs.created_by)

        response = self.client.post(costs.urls["delete"], headers=MODAL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            messages(response), ["Cannot delete archived logged cost entries."]
        )

        costs = factories.LoggedCostFactory.create()
        response = self.client.post(costs.urls["delete"], headers=MODAL)
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

    @override_settings(FEATURES={FEATURES.EXPENSES: F.USER})
    def test_expenses_keep_third_party_costs_without_feature(self):
        """Users without the expenses feature can't remove the third party
        costs of expenses, they don't see the expenses field"""
        owner = factories.UserFactory.create(_features=[FEATURES.EXPENSES])
        cost = factories.LoggedCostFactory.create(
            rendered_by=owner,
            third_party_costs=10,
            are_expenses=True,
            description="Taxi",
        )
        self.client.force_login(factories.UserFactory.create())

        response = self.client.patch(
            f"/api/logbook/costs/{cost.pk}/",
            {"third_party_costs": None},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 422, response.content)
        cost.refresh_from_db()
        self.assertEqual(cost.third_party_costs, 10)

    def test_expense_report_pdf_with_long_description(self):
        """Rows which don't fit on a page are split"""
        cost = factories.LoggedCostFactory.create(
            third_party_costs=10,
            are_expenses=True,
            description="\n".join(["Taxi"] * 150),
        )
        report = ExpenseReport.objects.create(
            created_by=cost.rendered_by,
            owned_by=cost.rendered_by,
            closed_on=dt.date.today(),
        )
        cost.expense_report = report
        cost.save()
        self.client.force_login(cost.rendered_by)
        self.assertEqual(self.client.get(report.urls["pdf"]).status_code, 200)

    def test_expense_report_pdf_without_third_party_costs(self):
        """Expenses saved without third party costs (before they were
        required in all cases) don't break the PDF"""
        cost = factories.LoggedCostFactory.create(
            third_party_costs=None, are_expenses=True, description="Taxi"
        )
        report = ExpenseReport.objects.create(
            created_by=cost.rendered_by,
            owned_by=cost.rendered_by,
            closed_on=dt.date.today(),
        )
        cost.expense_report = report
        cost.save()
        self.client.force_login(cost.rendered_by)

        response = self.client.get(report.urls["pdf"])
        self.assertEqual(response.status_code, 200)

    def test_expense_report_pdf_total(self):
        """The total adds up what the rows show, also a foreign cost of 0"""
        user = factories.UserFactory.create()
        report = ExpenseReport.objects.create(
            created_by=user, owned_by=user, closed_on=dt.date.today()
        )
        for expense_cost, third_party_costs in [(10, 11), (0, 9)]:
            factories.LoggedCostFactory.create(
                rendered_by=user,
                are_expenses=True,
                expense_currency="EUR",
                expense_cost=expense_cost,
                third_party_costs=third_party_costs,
                expense_report=report,
            )
        self.client.force_login(user)
        with mock.patch.object(PDFDocument, "table", autospec=True) as table:
            self.client.get(report.urls["pdf"])
        cells = [row for call in table.call_args_list for row in call.args[1]]
        self.assertIn(("Total EUR", "10.00"), cells)

    def test_list(self):
        """Filter form smoke test"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        report = ExpenseReport.objects.create(created_by=user, owned_by=user)
        report.expenses.set([
            factories.LoggedCostFactory.create(
                rendered_by=user, are_expenses=True, third_party_costs=5
            )
        ])

        code = check_code(self, "/expenses/")
        code("")
        code("s=in-preparation")
        code("s=closed")
        code(f"owned_by={user.id}")
        code("owned_by=-1")  # mine
        code("owned_by=0")  # only inactive

    def test_expenses(self):
        """Expense logging and expense report creation"""
        project = factories.ProjectFactory.create()
        self.client.force_login(project.owned_by)

        service = factories.ServiceFactory.create(project=project)

        response = self.client.post(
            project.urls["createcost"],
            {
                "modal-service": service.id,
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": local_date_format(dt.date.today()),
                "modal-cost": "10",
                "modal-description": "Anything",
                "modal-are_expenses": "on",
                # "modal-third_party_costs": "9",
            },
            headers=MODAL,
        )
        self.assertEqual(
            response.context["form"].errors["third_party_costs"],
            ["Providing third party costs is necessary for expenses."],
        )

        response = self.client.post(
            project.urls["createcost"],
            {
                "modal-service": service.id,
                "modal-rendered_by": project.owned_by_id,
                "modal-rendered_on": dt.date.today().isoformat(),
                "modal-cost": "10",
                "modal-description": "Anything",
                "modal-are_expenses": "on",
                "modal-third_party_costs": "9",
            },
            headers=MODAL,
        )
        self.assertEqual(response.headers.get("HX-Refresh"), "true")

        cost1 = LoggedCost.objects.get()
        self.assertEqual(
            list(LoggedCost.objects.expenses(user=project.owned_by)), [cost1]
        )

        # Another users' expenses
        factories.LoggedCostFactory.create(are_expenses=True, third_party_costs=5)

        response = self.client.get("/expenses/create/")
        # Only one expense
        self.assertContains(response, "id_expenses_0")
        self.assertNotContains(response, "id_expenses_1")

        response = self.client.post("/expenses/create/", {"expenses": [cost1.pk]})
        report = ExpenseReport.objects.get()
        self.assertRedirects(response, report.urls["detail"])
        self.assertEqual(report.total, 9)

        # Some fields are now disabled
        response = self.client.get(cost1.urls["update"], headers=MODAL)
        # print(response.content.decode("utf-8"))
        self.assertContains(
            response,
            '<input type="number" name="modal-third_party_costs" value="9.00" step="0.01" class="form-control" disabled aria-describedby="id_modal-third_party_costs_helptext" id="id_modal-third_party_costs">',
            html=True,
        )

        response = self.client.get(cost1.urls["delete"], headers=MODAL)
        self.assertContains(
            response, "Expenses are part of an expense report, cannot delete entry."
        )

        # More expenses of same user
        cost2 = factories.LoggedCostFactory.create(
            rendered_by=project.owned_by, are_expenses=True, third_party_costs=5
        )
        response = self.client.post(report.urls["update"], {"expenses": [cost2.pk]})
        self.assertRedirects(response, report.urls["detail"])
        report.refresh_from_db()
        self.assertEqual(report.total, 5)

        response = self.client.get(report.urls["pdf"])
        self.assertRedirects(response, report.urls["detail"])
        self.assertEqual(
            messages(response),
            [
                (
                    "Please close the expense report first. Generating PDFs"
                    " for open expense reports isn't allowed."
                )
            ],
        )

        response = self.client.post(report.urls["delete"])
        self.assertRedirects(response, "/expenses/")

        self.assertEqual(ExpenseReport.objects.count(), 0)

        response = self.client.post(
            "/expenses/create/", {"expenses": [cost1.pk], "is_closed": "on"}
        )
        report = ExpenseReport.objects.get()
        self.assertRedirects(response, report.urls["detail"])
        self.assertEqual(report.total, 9)

        response = self.client.post(report.urls["update"])
        self.assertRedirects(response, report.urls["detail"])
        self.assertEqual(messages(response), ["Cannot update a closed expense report."])

        response = self.client.post(report.urls["delete"])
        self.assertRedirects(response, report.urls["detail"])
        self.assertEqual(messages(response), ["Cannot delete a closed expense report."])
        # print(response, response.content.decode("utf-8"))

        self.assertEqual(self.client.get(report.urls["pdf"]).status_code, 200)

    def test_expense_report_pdf_markup(self):
        """Descriptions are text, not markup"""
        cost = factories.LoggedCostFactory.create(
            are_expenses=True,
            third_party_costs=9,
            description="R&D <b>\nSecond line",
        )
        self.client.force_login(cost.rendered_by)
        self.client.post(
            "/expenses/create/", {"expenses": [cost.pk], "is_closed": "on"}
        )
        report = ExpenseReport.objects.get()
        response = self.client.get(report.urls["pdf"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["content-type"], "application/pdf")

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_expense_reports_of_others(self):
        """Only the owner and bookkeeping change, close or delete expense
        reports, everyone may view them"""
        owner = factories.UserFactory.create()
        report = ExpenseReport.objects.create(created_by=owner, owned_by=owner)
        other = factories.UserFactory.create()
        self.client.force_login(other)
        self.assertEqual(self.client.get(report.urls["detail"]).status_code, 200)
        for url in [report.urls["update"], report.urls["delete"]]:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertIn(
                    "Only its owner and bookkeeping may change this expense report.",
                    messages(response),
                )

        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        self.client.force_login(bookkeeping)
        self.assertEqual(self.client.get(report.urls["update"]).status_code, 200)

    @override_settings(FEATURES={FEATURES.BOOKKEEPING: F.USER})
    def test_expense_report_for_someone_who_left(self):
        """Bookkeeping creates expense reports for others, also for people
        who left, the expenses follow the chosen owner"""
        left = factories.UserFactory.create(is_active=False)
        cost = factories.LoggedCostFactory.create(
            rendered_by=left, are_expenses=True, third_party_costs=5
        )
        url = f"/expenses/create/?owned_by={left.pk}"

        # Others only create their own expense reports
        other = factories.UserFactory.create()
        self.client.force_login(other)
        response = self.client.get(url)
        self.assertRedirects(response, "/expenses/")

        bookkeeping = factories.UserFactory.create(_features=[FEATURES.BOOKKEEPING])
        self.client.force_login(bookkeeping)
        response = self.client.get(url)
        self.assertContains(response, f'value="{cost.pk}"')
        self.assertContains(response, f'<option value="{left.pk}" selected')

        response = self.client.post(url, {"expenses": [cost.pk]})
        report = ExpenseReport.objects.get()
        self.assertRedirects(response, report.urls["detail"])
        self.assertEqual(report.owned_by, left)
        self.assertEqual(report.created_by, bookkeeping)
        self.assertEqual(report.total, 5)

    def test_expenses_by_currency(self):
        """The home currency is listed once in expense reports, also when it
        has been entered as the original currency"""
        from workbench.expenses.views import expenses_by_currency

        costs = [
            LoggedCost(expense_currency="", third_party_costs=10),
            LoggedCost(expense_currency="CHF", expense_cost=20),
            LoggedCost(expense_currency="EUR", expense_cost=30),
        ]
        self.assertEqual(
            {
                code: len(sublist)
                for code, sublist in expenses_by_currency(costs).items()
            },
            {"CHF": 2, "EUR": 1},
        )

    def test_no_expenses(self):
        """Expense report creation without expenses fails early"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/expenses/create/")
        self.assertRedirects(response, "/expenses/")
        self.assertEqual(
            messages(response), ["Could not find any expenses to reimburse."]
        )

    def test_exchange_rate_str(self):
        """__str__ method of exchange rates..."""
        today = dt.date.today()
        self.assertEqual(str(ExchangeRates(day=today)), str(today))

    def test_exchange_rate_conversion(self):
        """The exchange rate conversion API returns expected values"""
        # From https://api.exchangeratesapi.io/latest?base=CHF, but pruned
        ExchangeRates.objects.create(
            day=dt.date(2019, 12, 11),
            rates={
                "rates": {
                    "CHF": 1.0,
                    "EUR": 0.9160864786,
                    "USD": 1.014565775,
                    "PLN": 3.927171125,
                },
                "base": "CHF",
                "date": "2019-12-11",
            },
        )

        self.client.force_login(factories.UserFactory.create())

        response = self.client.get("/expenses/convert/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"cost": "", "error": "Failure while determining the exchange rate."},
        )

        response = self.client.get(
            "/expenses/convert/?day=2019-12-11&currency=EUR&cost=100"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"cost": "109.16"})

        # Currencies the day's rates don't have are an error, not a crash
        response = self.client.get(
            "/expenses/convert/?day=2019-12-11&currency=XXX&cost=100"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["cost"], "")
        self.assertIn("XXX", response.json()["error"])

    def test_one_or_other(self):
        """Foreign expenses require both the expense amount and the currency"""
        service = factories.ServiceFactory.create()
        kw = {
            "service": service,
            "created_by": service.project.owned_by,
            "rendered_by": service.project.owned_by,
            "cost": 10,
            "description": "Test",
        }
        with self.assertRaises(ValidationError) as cm:
            LoggedCost(**kw, expense_currency="EUR").full_clean()
        self.assertEqual(
            list(cm.exception),
            [("expense_cost", ["Either fill in all fields or none."])],
        )

        with self.assertRaises(ValidationError) as cm:
            LoggedCost(**kw, expense_cost=10).full_clean()
        self.assertEqual(
            list(cm.exception),
            [("expense_currency", ["Either fill in all fields or none."])],
        )


def mocked_json(*args, **kwargs):
    with open(
        os.path.join(settings.BASE_DIR, "workbench", "fixtures", "exchangerates.json"),
        encoding="utf-8",
    ) as f:
        return json.load(f)[0]["fields"]["rates"]


@mock.patch("workbench.expenses.models.exchange_rates", side_effect=mocked_json)
class MockedRemoteDataTest(TestCase):
    def test_with_mocked_remote_data(self, mock_get):
        """Exchange rates determination"""
        self.assertEqual(mock_get.call_count, 0)
        rates = ExchangeRates.objects.newest()
        self.assertEqual(mock_get.call_count, 1)
        self.assertEqual(rates.rates["date"], "2019-12-10")

        rates = ExchangeRates.objects.create(day=in_days(1), rates={})
        self.assertEqual(ExchangeRates.objects.newest(), rates)
        self.assertEqual(mock_get.call_count, 1)


def mocked_get(*args, **kwargs):
    class MockRequest:
        def json(self):
            return {}

    return MockRequest()


@mock.patch("workbench.expenses.rates.requests.get", side_effect=mocked_get)
class ExchangeRatesTest(TestCase):
    def test_exchange_rates_today(self, mock_get):
        """exchange_rates() without arguments fetches today's exchange rates"""
        exchange_rates()
        self.assertEqual(
            mock_get.call_args[0],
            (
                "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/chf.json",
            ),
        )

    def test_exchange_rates_someday(self, mock_get):
        """Exchange rates of a specific day hits the expected URL"""
        exchange_rates(dt.date(2019, 10, 12))
        self.assertEqual(
            mock_get.call_args[0],
            (
                "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@2019-10-12/v1/currencies/chf.json",
            ),
        )

    def test_empty_rates_are_not_stored(self, mock_get):
        """Empty responses aren't stored, the day is fetched again later"""
        with self.assertRaises(ValueError):
            ExchangeRates.objects.for_day(dt.date(2019, 12, 11))
        self.assertFalse(ExchangeRates.objects.exists())
