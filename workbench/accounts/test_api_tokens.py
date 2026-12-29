import datetime as dt
from unittest.mock import ANY

import time_machine
from django.test import Client, TestCase
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts.features import FEATURES, F
from workbench.accounts.models import API_TOKEN_LIFETIME, APIToken
from workbench.accounts.tasks import prune_api_tokens
from workbench.audit.models import LoggedAction


class APITokenTest(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_bearer_auth(self):
        """Personal API tokens authenticate as their active user"""
        project = factories.ProjectFactory.create()
        user = factories.UserFactory.create()
        token, secret = APIToken.create_for(user=user, title="CLI", access="write")
        self.assertNotIn(secret, token.key_hash)

        url = f"/api/projects/{project.pk}/planning/context/"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(
            self.client.get(
                url, headers={"authorization": "Bearer wb_nope"}
            ).status_code,
            401,
        )

        response = self.client.get(url, headers={"authorization": f"Bearer {secret}"})
        self.assertEqual(response.status_code, 200)
        token.refresh_from_db()
        self.assertIsNotNone(token.last_used_at)

        # The reporting API accepts tokens of users with the controlling feature
        self.assertEqual(
            self.client.get(
                "/api/reports/cash-data/", headers={"authorization": f"Bearer {secret}"}
            ).status_code,
            200,
        )

        user.is_active = False
        user.save()
        self.assertEqual(
            self.client.get(
                url, headers={"authorization": f"Bearer {secret}"}
            ).status_code,
            401,
        )

    def test_bearer_auth_without_csrf(self):
        """Token authenticated requests do not need a CSRF token"""
        project = factories.ProjectFactory.create()
        _token, secret = APIToken.create_for(
            user=project.owned_by, title="CLI", access="write"
        )

        client = Client(enforce_csrf_checks=True)
        response = client.post(
            f"/api/projects/{project.pk}/planning/import/?dry_run=true",
            {},
            content_type="application/json",
            headers={"authorization": f"Bearer {secret}"},
        )
        self.assertEqual(response.status_code, 200)

    def test_invalid_token_on_writes(self):
        """Invalid tokens are a 401 on writes too, not the CSRF failure of the
        session authentication, so that wb logs in again"""
        client = Client(enforce_csrf_checks=True)
        response = client.delete(
            "/api/tokens/current/", headers={"authorization": "Bearer wb_nope"}
        )
        self.assertEqual(response.status_code, 401)

    def test_me(self):
        """The authenticated user"""
        user = factories.UserFactory.create(_short_name="ab", _full_name="A B")
        _token, secret = APIToken.create_for(user=user, title="CLI", access="write")

        self.assertEqual(self.client.get("/api/me/").status_code, 401)
        self.assertEqual(
            self.client.get(
                "/api/me/", headers={"authorization": f"Bearer {secret}"}
            ).json(),
            {
                "id": user.pk,
                "short_name": "ab",
                "full_name": "A B",
                "email": user.email,
                "url": "http://testserver/",
                "access": "write",
                "features": ANY,
            },
        )

    @override_settings(
        FEATURES={FEATURES.CONTROLLING: F.ALWAYS, FEATURES.DEALS: F.NEVER}
    )
    def test_me_features(self):
        """The user's features tell what's accessible"""
        self.client.force_login(factories.UserFactory.create())
        features = self.client.get("/api/me/").json()["features"]
        self.assertIn("controlling", features)
        self.assertNotIn("deals", features)

    def test_token_page(self):
        """Users create and delete their own tokens"""
        user = factories.UserFactory.create()
        other, _secret = APIToken.create_for(
            user=factories.UserFactory.create(), title="Other", access="write"
        )

        response = self.client.get("/accounts/api-tokens/")
        self.assertEqual(response.status_code, 302)

        self.client.force_login(user)
        # The access has to be chosen
        self.client.post("/accounts/api-tokens/", {"title": "Laptop"})
        self.assertFalse(user.api_tokens.exists())
        response = self.client.post(
            "/accounts/api-tokens/", {"title": "Laptop", "access": "read"}
        )
        token = user.api_tokens.get()
        self.assertEqual((token.title, token.access), ("Laptop", "read"))
        self.assertContains(response, "wb_")
        self.assertNotContains(response, "Other")

        self.client.post("/accounts/api-tokens/", {"delete": other.pk})
        self.assertTrue(APIToken.objects.filter(pk=other.pk).exists())

        self.client.post("/accounts/api-tokens/", {"delete": token.pk})
        self.assertFalse(user.api_tokens.exists())

    def test_nonsense(self):
        """Invalid IDs and characters aren't server errors"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        url = "/accounts/api-tokens/"
        for pk in ["abc", "\N{SUPERSCRIPT TWO}", "9" * 5000]:
            with self.subTest(pk=pk[:5]):
                response = self.client.post(url, {"delete": pk})
                self.assertEqual(response.status_code, 404)
        self.client.post(url, {"title": "Lap\0top", "access": "read"})
        self.assertEqual(user.api_tokens.get().title, "Laptop")

    def test_admin(self):
        """Admins can revoke tokens, but not create or change them"""
        token, _secret = APIToken.create_for(
            user=factories.UserFactory.create(), title="Laptop", access="write"
        )
        self.client.force_login(factories.UserFactory.create(is_admin=True))

        response = self.client.get("/admin/accounts/apitoken/")
        self.assertContains(response, "Laptop")
        self.assertEqual(
            self.client.get("/admin/accounts/apitoken/add/").status_code, 403
        )

        response = self.client.post(
            f"/admin/accounts/apitoken/{token.pk}/delete/", {"post": "yes"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(APIToken.objects.exists())

    def test_inactive_session(self):
        """Sessions of deactivated users do not work anymore"""
        user = factories.UserFactory.create()
        self.client.force_login(user)
        self.assertEqual(self.client.get("/api/me/").status_code, 200)

        user.is_active = False
        user.save()
        self.assertEqual(self.client.get("/api/me/").status_code, 401)

    def test_expiry(self):
        """Tokens expire, creating a token removes the user's expired tokens"""
        user = factories.UserFactory.create()
        token, secret = APIToken.create_for(user=user, title="CLI", access="write")
        headers = {"authorization": f"Bearer {secret}"}
        self.assertEqual(self.client.get("/api/me/", headers=headers).status_code, 200)

        token.expires_at = timezone.now()
        token.save()
        self.assertEqual(self.client.get("/api/me/", headers=headers).status_code, 401)

        APIToken.create_for(user=user, title="New", access="write")
        self.assertEqual(list(user.api_tokens.values_list("title", flat=True)), ["New"])

    def test_tokens_extend_themselves(self):
        """A token in use stays valid, one nobody uses expires after 30 days"""
        user = factories.UserFactory.create()
        _token, secret = APIToken.create_for(user=user, title="CLI", access="read")
        headers = {"authorization": f"Bearer {secret}"}
        start = timezone.now()
        for days, status in [(20, 200), (45, 200), (80, 401)]:
            with time_machine.travel(start + dt.timedelta(days=days)):
                self.assertEqual(
                    self.client.get("/api/me/", headers=headers).status_code, status
                )

    def test_read_only(self):
        """Read only tokens can't change anything, not even in dry runs"""
        project = factories.ProjectFactory.create()
        _token, secret = APIToken.create_for(
            user=project.owned_by, title="CLI", access="read"
        )
        headers = {"authorization": f"Bearer {secret}"}
        response = self.client.patch(
            f"/api/projects/{project.pk}/?dry_run=true",
            {"title": "Changed"},
            content_type="application/json",
            headers=headers,
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn("only allows reading", response.content.decode())
        # Rejected changes aren't a use of the token
        token = APIToken.objects.get()
        self.assertIsNone(token.last_used_at)

        response = self.client.get("/api/me/", headers=headers)
        self.assertEqual(response.json()["access"], "read")
        response = self.client.get(f"/api/projects/{project.pk}/", headers=headers)
        self.assertEqual(response.status_code, 200)
        token.refresh_from_db()
        self.assertIsNotNone(token.last_used_at)

        _token, secret = APIToken.create_for(
            user=project.owned_by, title="CLI", access="write"
        )
        response = self.client.get(
            "/api/me/", headers={"authorization": f"Bearer {secret}"}
        )
        self.assertEqual(response.json()["access"], "write")

    def test_cli_login(self):
        """The CLI is authorized through the browser"""
        url = "/cli-login/?port=8123&state=abcdefghijklmnop&name=laptop&access=read"

        # Signing in returns here
        response = self.client.get(url)
        self.assertRedirects(
            response,
            "/accounts/login/?" + urlencode({"next": url}),
            fetch_redirect_response=False,
        )

        user = factories.UserFactory.create()
        self.client.force_login(user)
        self.assertContains(self.client.get(url), "laptop")
        self.assertContains(self.client.get(url), "read only")
        for invalid in [
            "/cli-login/",
            # wb has to ask for an access explicitly
            "/cli-login/?port=8123&state=abcdefghijklmnop",
            "/cli-login/?port=8123&state=abcdefghijklmnop&access=all",
            "/cli-login/?port=80&state=abcdefghijklmnop",
            "/cli-login/?port=8123&state=short",
            "/cli-login/?port=8123&state=abcdefghijklmnop%22",
        ]:
            with self.subTest(url=invalid):
                self.assertEqual(self.client.get(invalid).status_code, 400)

        response = self.client.post(url)
        token = user.api_tokens.get()
        self.assertEqual((token.title, token.access), ("wb (laptop)", "read"))
        self.assertContains(response, 'action="http://127.0.0.1:8123/"')
        self.assertContains(response, 'value="abcdefghijklmnop"')
        secret = (
            response.content.decode().split('name="token" value="')[1].split('"')[0]
        )
        self.assertEqual(APIToken.objects.for_secret(secret).user, user)

    def test_language(self):
        """Token authenticated requests use the user's language"""
        user = factories.UserFactory.create(language="en")
        _token, secret = APIToken.create_for(user=user, title="CLI", access="write")
        response = self.client.post(
            "/api/projects/",
            {"title": "X", "customer": 0},
            content_type="application/json",
            headers={"authorization": f"Bearer {secret}", "accept-language": "de"},
        )
        self.assertEqual(
            response.json()["detail"][0]["msg"],
            "Select a valid choice. That choice is not one of the available choices.",
        )

    def test_audit_user(self):
        """Changes through the API are logged with the token's user, the
        token is part of the audit log's user name"""
        project = factories.ProjectFactory.create()
        token, secret = APIToken.create_for(
            user=project.owned_by, title="CLI", access="write"
        )

        response = self.client.patch(
            f"/api/projects/{project.pk}/",
            {"title": "Changed"},
            content_type="application/json",
            headers={"authorization": f"Bearer {secret}"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        # Changes of a test happen in the same transaction
        action = (
            LoggedAction.objects
            .for_model(project)
            .with_data(id=project.id)
            .latest("event_id")
        )
        self.assertEqual(action.user_id, project.owned_by.id, action.user_name)
        self.assertEqual(
            action.user_name,
            f"user-{project.owned_by.id}-{project.owned_by.get_short_name()}"
            f"-token-{token.id}",
        )

    def test_prune_expired_tokens(self):
        """The fairy tasks delete tokens a while after they expired"""
        user = factories.UserFactory.create()
        old, _secret = APIToken.create_for(user=user, title="Old", access="read")
        recent, _secret = APIToken.create_for(user=user, title="Recent", access="read")
        valid, _secret = APIToken.create_for(user=user, title="New", access="read")
        APIToken.objects.filter(pk=old.pk).update(
            expires_at=timezone.now() - API_TOKEN_LIFETIME
        )
        APIToken.objects.filter(pk=recent.pk).update(expires_at=timezone.now())

        prune_api_tokens()
        self.assertEqual(set(APIToken.objects.all()), {recent, valid})

    def test_list_and_revoke(self):
        """Users list and revoke their own tokens through the API, read only
        tokens may only revoke themselves"""
        user = factories.UserFactory.create()
        write, write_secret = APIToken.create_for(
            user=user, title="Laptop", access="write"
        )
        read, read_secret = APIToken.create_for(user=user, title="Agent", access="read")
        expired, _secret = APIToken.create_for(user=user, title="Old", access="read")
        APIToken.objects.filter(pk=expired.pk).update(expires_at=timezone.now())
        other, _secret = APIToken.create_for(
            user=factories.UserFactory.create(), title="Other", access="write"
        )

        def auth(secret):
            return {"authorization": f"Bearer {secret}"}

        response = self.client.get("/api/tokens/", headers=auth(read_secret))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [(token["title"], token["current"]) for token in response.json()],
            [("Agent", True), ("Laptop", False)],
        )

        # Read only tokens may not revoke others
        response = self.client.delete(
            f"/api/tokens/{write.pk}/", headers=auth(read_secret)
        )
        self.assertEqual(response.status_code, 403)
        # Tokens of other users aren't found
        response = self.client.delete(
            f"/api/tokens/{other.pk}/", headers=auth(write_secret)
        )
        self.assertEqual(response.status_code, 404)

        response = self.client.delete("/api/tokens/current/", headers=auth(read_secret))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["title"], "Agent")
        self.assertTrue(response.json()["current"])
        self.assertFalse(APIToken.objects.filter(pk=read.pk).exists())
        response = self.client.get("/api/tokens/", headers=auth(read_secret))
        self.assertEqual(response.status_code, 401)

        response = self.client.delete(
            f"/api/tokens/{write.pk}/", headers=auth(write_secret)
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.get("/api/tokens/", headers=auth(write_secret)).status_code,
            401,
        )

        # Sessions have no current token
        self.client.force_login(user)
        response = self.client.delete("/api/tokens/current/")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/api/tokens/").json(), [])
