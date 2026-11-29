from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from workbench import factories
from workbench.api_codes import by_id_or_code
from workbench.offers.models import Offer
from workbench.projects.models import Project


class CodesTest(TestCase):
    """Codes of projects and offers are unique; duplicates from before
    Workbench got letters (2008-0001a, 2008-0001b)"""

    def test_project_codes(self):
        first = factories.ProjectFactory.create()
        second = factories.ProjectFactory.create()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Project.objects.filter(pk=second.pk).update(_code=first._code)

        Project.objects.filter(pk=first.pk).update(_code_suffix="a")
        Project.objects.filter(pk=second.pk).update(_code=first._code, _code_suffix="b")
        second.refresh_from_db()
        self.assertEqual(second.code, f"{first.code}b")
        self.assertEqual(Project.objects.get(pk=first.pk).code, f"{first.code}a")
        self.assertEqual(by_id_or_code(Project.objects.all(), second.code), second)

    def test_offer_codes(self):
        project = factories.ProjectFactory.create()
        first = factories.OfferFactory.create(project=project)
        second = factories.OfferFactory.create(project=project)
        # The constraint is deferred to the end of the transaction
        with self.assertRaises(IntegrityError), transaction.atomic():
            Offer.objects.filter(pk=second.pk).update(_code=first._code)
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS offers_offer_unique_code IMMEDIATE")

        # Swapping codes when renumbering is possible
        with transaction.atomic():
            Offer.objects.filter(pk=first.pk).update(_code=second._code)
            Offer.objects.filter(pk=second.pk).update(_code=first._code)
            with connection.cursor() as cursor:
                cursor.execute("SET CONSTRAINTS offers_offer_unique_code IMMEDIATE")
        first.refresh_from_db()
        second.refresh_from_db()

        Offer.objects.filter(pk=second.pk).update(_code=first._code, _code_suffix="b")
        second.refresh_from_db()
        self.assertEqual(second.code, f"{project.code}-o02b")
        self.assertEqual(by_id_or_code(Offer.objects.all(), second.code), second)
