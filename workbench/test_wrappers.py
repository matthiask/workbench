import re

from django.test import TestCase
from django.utils.translation import deactivate_all

from workbench import factories


class WrappersTest(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_accessible_descriptions(self):
        """Fields refer to their help texts and errors by ID"""
        offer = factories.OfferFactory.create()
        self.client.force_login(offer.owned_by)
        for data in [None, {"title": "", "discount": "x"}]:
            with self.subTest(data=data):
                url = offer.urls["update"]
                response = self.client.post(url, data) if data else self.client.get(url)
                content = response.content.decode()
                ids = {
                    id
                    for ids in re.findall(r'aria-describedby="([^"]+)"', content)
                    for id in ids.split()
                    # The template of added rows
                    if "__prefix__" not in id
                }
                self.assertTrue(ids)
                missing = {id for id in ids if f'id="{id}"' not in content}
                self.assertEqual(missing, set())

    def test_autocompletes(self):
        """Labels, help texts and errors belong to the visible field"""
        self.client.force_login(factories.UserFactory.create())
        project = factories.ProjectFactory.create()
        response = self.client.post(project.urls["update"], {"title": ""})
        content = response.content.decode()
        self.assertRegex(content, r'<label[^>]* for="id_customer_pretty"')
        [hidden] = re.findall(r'<input[^>]*name="customer"[^>]*>', content)
        self.assertNotIn("aria-describedby", hidden)
        self.assertRegex(
            content, r'id="id_customer_pretty"[^>]*aria-describedby="id_customer_'
        )

    def test_accessible_names(self):
        """Fields without a visible label have a name nevertheless"""
        self.client.force_login(factories.UserFactory.create())
        response = self.client.get("/projects/")
        self.assertRegex(
            response.content.decode(), r'<select[^>]*name="s"[^>]*aria-label="[^"]+"'
        )
