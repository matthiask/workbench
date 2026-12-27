from django.contrib.messages.storage.cookie import CookieStorage
from django.core.exceptions import ValidationError
from django.test import RequestFactory, TestCase
from django.test.utils import override_settings
from django.utils.translation import deactivate_all
from ninja.errors import ValidationError as NinjaValidationError

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.deals.models import Deal
from workbench.invoices.forms import InvoiceForm
from workbench.invoices.models import Invoice
from workbench.offers.forms import OfferDeleteForm
from workbench.offers.models import Offer
from workbench.planning.models import PlannedWork
from workbench.projects.forms import CampaignDeleteForm, ProjectForm
from workbench.projects.models import Campaign, Project, Service
from workbench.reporting.models import FreezeDate
from workbench.tools.api import (
    active_user,
    api_key,
    check_allow_delete,
    delete_with_form,
    object_pk,
    patch_with_form,
)
from workbench.tools.validation import in_days, monday


def _request(user):
    request = RequestFactory().get("/")
    request.user = user
    request._messages = CookieStorage(request)
    return request


def _errors(cm):
    return [
        {key: error[key] for key in ("loc", "msg", "code") if key in error}
        for error in cm.exception.errors
    ]


class DeleteWithFormTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_refused_by_allow_delete(self):
        """What the web interface refuses to delete stays refused, its
        messages become errors"""
        offer = factories.OfferFactory.create(status=Offer.ACCEPTED)
        request = _request(offer.owned_by)
        with self.assertRaises(NinjaValidationError) as cm:
            delete_with_form(
                offer,
                request,
                loc=["path", "offer_id"],
                delete_form_class=OfferDeleteForm,
                dry_run=False,
            )
        self.assertEqual(
            _errors(cm),
            [
                {
                    "loc": ["path", "offer_id"],
                    "msg": "Offers which have been sent or accepted cannot be deleted.",
                }
            ],
        )
        self.assertTrue(Offer.objects.filter(pk=offer.pk).exists())

    def test_refused_without_reason(self):
        """allow_delete() refusing without saying why is a programming error,
        not an empty list of errors"""
        offer = factories.OfferFactory.create()
        request = _request(offer.owned_by)
        offer.allow_delete = lambda instance, request: False
        with self.assertRaisesMessage(RuntimeError, "without a message"):
            check_allow_delete(offer, request, ["path", "offer_id"])

    def test_delete_form_questions(self):
        """The questions of the delete form are its fields, required ones are
        errors located like the caller says"""
        offer = factories.OfferFactory.create()
        offer_pk = offer.pk
        work = factories.PlannedWorkFactory.create(
            project=offer.project, offer=offer, weeks=[monday()]
        )
        request = _request(offer.owned_by)

        def delete(data=None, *, dry_run=False):
            delete_with_form(
                offer,
                request,
                loc=["path", "offer_id"],
                delete_form_class=OfferDeleteForm,
                data=data,
                fields={"delete_planned_work": ["query", "delete_planned_work"]},
                dry_run=dry_run,
            )

        with self.assertRaises(NinjaValidationError) as cm:
            delete()
        self.assertEqual(
            [error["loc"] for error in _errors(cm)],
            [["query", "delete_planned_work"]],
        )

        delete({"delete_planned_work": True}, dry_run=True)
        # Deleting sets the PK to None, also when rolled back
        self.assertTrue(Offer.objects.filter(pk=offer_pk).exists())
        offer = Offer.objects.get(pk=offer_pk)
        self.assertTrue(PlannedWork.objects.filter(pk=work.pk).exists())

        delete({"delete_planned_work": True})
        self.assertFalse(Offer.objects.filter(pk=offer_pk).exists())
        self.assertFalse(PlannedWork.objects.filter(pk=work.pk).exists())

    def test_delete_form_warnings(self):
        """Warnings of the delete form are errors with their code unless
        ignored"""
        campaign = factories.CampaignFactory.create()
        campaign_pk = campaign.pk
        project = factories.ProjectFactory.create(campaign=campaign)
        request = _request(campaign.owned_by)

        with self.assertRaises(NinjaValidationError) as cm:
            delete_with_form(
                campaign,
                request,
                loc=["path", "campaign_id"],
                delete_form_class=CampaignDeleteForm,
                dry_run=False,
            )
        self.assertEqual(
            [error.get("code") for error in _errors(cm)], ["release-projects"]
        )

        delete_with_form(
            campaign,
            request,
            loc=["path", "campaign_id"],
            delete_form_class=CampaignDeleteForm,
            ignore_warnings=["release-projects"],
            dry_run=False,
        )
        self.assertFalse(Campaign.objects.filter(pk=campaign_pk).exists())
        project.refresh_from_db()
        self.assertIsNone(project.campaign)

    def test_without_delete_form(self):
        """Without a delete form the instance is deleted if allow_delete()
        allows it, related objects which protect it refuse"""
        service = factories.ServiceFactory.create()
        pk = service.pk
        request = _request(service.project.owned_by)
        delete_with_form(service, request, loc=["path", "service_id"], dry_run=True)
        self.assertTrue(Service.objects.filter(pk=pk).exists())
        service = Service.objects.get(pk=pk)
        delete_with_form(service, request, loc=["path", "service_id"], dry_run=False)
        self.assertFalse(Service.objects.filter(pk=pk).exists())

        project = factories.ProjectFactory.create()
        factories.InvoiceFactory.create(
            project=project, customer=project.customer, contact=project.contact
        )
        with self.assertRaises(NinjaValidationError) as cm:
            delete_with_form(
                project, _request(project.owned_by), loc=["path"], dry_run=False
            )
        self.assertEqual([error["loc"] for error in _errors(cm)], [["path"]])
        self.assertIn("because of related objects", _errors(cm)[0]["msg"])


class PatchWithFormTest(TestCase):
    def setUp(self):
        deactivate_all()

    def test_patch(self):
        """Fields are renamed and converted, errors are located at the API
        field, dry runs return the result and change nothing"""
        project = factories.ProjectFactory.create(title="Before")
        request = _request(project.owned_by)
        field_map = {"name": "title", "owner": ("owned_by", active_user)}

        def patch(data, **kwargs):
            return patch_with_form(
                ProjectForm,
                project,
                data,
                request,
                out=lambda project: (project.title, project.owned_by_id),
                field_map=field_map,
                **kwargs,
            )

        inactive = factories.UserFactory.create(is_active=False)
        with self.assertRaises(NinjaValidationError) as cm:
            patch({"owner": inactive.get_short_name()})
        self.assertEqual(
            [error["loc"] for error in _errors(cm)], [["body", "data", "owner"]]
        )

        with self.assertRaises(NinjaValidationError) as cm:
            patch({"name": None})
        self.assertEqual(
            [error["loc"] for error in _errors(cm)], [["body", "data", "name"]]
        )

        # null only empties fields which can be null, text is emptied with ""
        project.description = "Text"
        project.save()
        with self.assertRaises(NinjaValidationError) as cm:
            patch({"description": None})
        self.assertEqual(
            [(e["loc"], e["code"]) for e in _errors(cm)],
            [(["body", "data", "description"], "null")],
        )
        patch({"description": "", "campaign": None})
        project.refresh_from_db()
        self.assertEqual((project.description, project.campaign), ("", None))

        user = factories.UserFactory.create()
        self.assertEqual(
            patch({"name": "After", "owner": user.get_short_name()}, dry_run=True),
            ("After", user.pk),
        )
        project.refresh_from_db()
        self.assertEqual(project.title, "Before")

        patch({"name": "After"})
        project.refresh_from_db()
        self.assertEqual((project.title, project.owned_by), ("After", request.user))

    def test_disabled_and_missing_fields(self):
        """Fields which the form disables or leaves out can't be changed,
        they aren't ignored silently"""
        FreezeDate.objects.create(up_to=in_days(-10))
        invoice = factories.InvoiceFactory.create(
            status=Invoice.PAID,
            invoiced_on=in_days(-20),
            due_on=in_days(-5),
            closed_on=in_days(-15),
            payment_notice="Paid",
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        # Without payment it could be set back to sent
        factories.CreditEntryFactory.create(invoice=invoice)
        request = _request(invoice.owned_by)

        def patch(data):
            return patch_with_form(
                InvoiceForm,
                invoice,
                data,
                request,
                out=lambda invoice: invoice.title,
                field_map={"down_payments": "apply_down_payment"},
                ignore_warnings=["maybe-unintentional-invoice-change"],
            )

        # Disabled because the invoice is freezed; the status of freezed
        # invoices which aren't sent anymore isn't in the form at all
        with self.assertRaises(NinjaValidationError) as cm:
            patch({"subtotal": 200, "status": Invoice.SENT, "title": "Ok"})
        self.assertEqual(
            _errors(cm),
            [
                {
                    "loc": ["body", "data", "subtotal"],
                    "msg": "This field cannot be changed.",
                },
                {
                    "loc": ["body", "data", "status"],
                    "msg": "This field cannot be changed.",
                },
            ],
        )
        # Empty values of fields which aren't in the form are fine
        self.assertEqual(patch({"title": "Ok", "down_payments": []}), "Ok")
        # Unchanged values of disabled fields and of fields which aren't in
        # the form too
        self.assertEqual(
            patch({
                "subtotal": invoice.subtotal,
                "status": Invoice.PAID,
                "closed_on": invoice.closed_on,
                "payment_notice": "Paid",
                "title": "Fine",
            }),
            "Fine",
        )
        with self.assertRaises(NinjaValidationError) as cm:
            patch({"closed_on": in_days(-14), "payment_notice": "Other"})
        self.assertEqual(
            [error["loc"][-1] for error in _errors(cm)], ["closed_on", "payment_notice"]
        )

    def test_ignored_warnings_reach_the_form(self):
        """Forms which act on ignored warnings get them like in the web
        interface: reopening a paid invoice resets its closing date"""
        invoice = factories.InvoiceFactory.create(
            status=Invoice.PAID,
            due_on=in_days(14),
            closed_on=in_days(-1),
            payment_notice="Paid",
            postal_address="Beispiel AG\nMusterweg 1\n8000 Zürich",
        )
        request = _request(invoice.owned_by)
        patch_with_form(
            InvoiceForm,
            invoice,
            {"status": Invoice.SENT},
            request,
            out=lambda invoice: invoice,
            ignore_warnings=["status-unexpected", "status-change-but-already-closed"],
        )
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.SENT)
        self.assertIsNone(invoice.closed_on)

    def test_converters(self):
        self.assertEqual(api_key("deal_probability")("high"), Deal.HIGH)
        with self.assertRaises(ValidationError):
            api_key("deal_probability")("maybe")

        project = factories.ProjectFactory.create()
        convert = object_pk(Project.objects.all())
        self.assertEqual(convert(project.pk), project.pk)
        self.assertEqual(convert(project.code), project.pk)
        with self.assertRaises(ValidationError):
            convert(project.pk + 1)


class NonsenseTest(TestCase):
    """Request bodies refuse nonsense the same way on all routes"""

    def setUp(self):
        deactivate_all()
        self.pw = factories.PlannedWorkFactory.create(weeks=[monday()])
        self.project = self.pw.project
        self.client.force_login(self.project.owned_by)

    def send(self, method, path, data):
        response = getattr(self.client, method)(
            f"/api/{path}", data, content_type="application/json"
        )
        return response.status_code, [
            (error["loc"][-1], error["msg"]) for error in response.json()["detail"]
        ] if response.status_code != 200 else None

    def test_blank_titles(self):
        for path in [f"projects/{self.project.pk}/offers/", "projects/"]:
            with self.subTest(path=path):
                status, errors = self.send("post", path, {"title": " "})
                self.assertEqual(status, 422)
                self.assertIn(("title", "This field cannot be blank."), errors)
        self.assertEqual(
            self.send("patch", f"planning/work/{self.pw.pk}/", {"title": " \n"}),
            (422, [("title", "This field cannot be blank.")]),
        )

    def test_yes_and_no_are_no_numbers(self):
        """Pydantic reads true as 1 (one hour, the ID 1), YAML reads on as
        true"""
        error = "Yes or no isn't valid here."
        path = f"projects/{self.project.pk}/"
        self.assertEqual(
            self.send("patch", path, {"customer": True}), (422, [("customer", error)])
        )
        status, errors = self.send(
            "post", "deals/", {"title": "Relaunch", "values": {"Design": True}}
        )
        self.assertEqual(status, 422)
        self.assertIn(("values", error), errors)
        # Where they belong they're fine, also in objects
        status, _errors = self.send(
            "patch", f"planning/work/{self.pw.pk}/", {"is_provisional": True}
        )
        self.assertEqual(status, 200)

    def test_numbers_are_no_dates(self):
        """Pydantic reads numbers as timestamps"""
        for value in [0, "0", 86400, True]:
            with self.subTest(value=value):
                self.assertEqual(
                    self.send(
                        "patch", f"projects/{self.project.pk}/", {"closed_on": value}
                    ),
                    (422, [("closed_on", "Dates are written like 2026-12-31.")]),
                )
        status, _errors = self.send(
            "patch", f"planning/work/{self.pw.pk}/", {"weeks": [0]}
        )
        self.assertEqual(status, 422)

    def test_planning_dates_far_away(self):
        for path, data in [
            (f"planning/work/{self.pw.pk}/", {"weeks": ["0206-03-03"]}),
            (
                f"projects/{self.project.pk}/planning/import/",
                {"milestones": [{"title": "Launch", "date": "0206-03-01"}]},
            ),
            (
                f"projects/{self.project.pk}/planning/import/",
                {
                    "milestones": [
                        {
                            "title": "Launch",
                            "date": "2026-03-01",
                            "phase_starts_on": "0206-03-01",
                        }
                    ]
                },
            ),
        ]:
            with self.subTest(data=data):
                method = "post" if "import" in path else "patch"
                status, errors = self.send(method, path, data)
                self.assertEqual(status, 422)
                self.assertIn("between 1900-01-01 and 2999-12-31", errors[0][1])

    def test_invalid_characters(self):
        """Dry runs refuse what can't be saved too"""
        for title in ["Launch\x00", "Launch\ud800"]:
            for query in ["", "?dry_run=true"]:
                with self.subTest(title=title, query=query):
                    status, errors = self.send(
                        "patch", f"planning/work/{self.pw.pk}/{query}", {"title": title}
                    )
                    self.assertEqual(status, 422)
                    self.assertEqual(errors[0][1], "Invalid characters or numbers.")

    def test_very_long_numbers(self):
        """Python refuses to convert more than 4300 digits"""
        response = self.client.get(f"/api/projects/{'9' * 4301}/")
        self.assertEqual(response.status_code, 422)

    def test_id_zero(self):
        """0 is an unknown ID, not a missing one"""
        organization = factories.OrganizationFactory.create()
        status, errors = self.send(
            "post",
            "projects/?ignore_warnings=no-contact",
            {
                "title": "Website",
                "customer": organization.pk,
                "contact": 0,
                "type": "order",
            },
        )
        self.assertEqual((status, errors[0][0]), (422, "contact"))
        offer = factories.OfferFactory.create(project=self.project)
        response = self.client.post(
            "/api/services/",
            {"title": "Design", "project": 0, "offer": offer.pk},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)

    @override_settings(
        FEATURES={FEATURES.CONTROLLING: F.NEVER, FEATURES.CAMPAIGNS: F.NEVER}
    )
    def test_null_for_fields_left_out(self):
        """Emptying a value which may not be changed isn't ignored silently"""
        url = f"projects/{self.project.pk}/"
        self.assertEqual(self.send("patch", url, {"flat_rate": None}), (200, None))
        Project.objects.filter(pk=self.project.pk).update(
            flat_rate=100, campaign=factories.CampaignFactory.create()
        )
        for field in ["flat_rate", "campaign"]:
            with self.subTest(field=field):
                self.assertEqual(
                    self.send("patch", url, {field: None}),
                    (422, [(field, "This field cannot be changed.")]),
                )
