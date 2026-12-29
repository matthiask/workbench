from django.test import Client, TestCase
from django.utils.translation import deactivate_all

from workbench import factories
from workbench.accounts import views
from workbench.accounts.models import User
from workbench.tools.testing import messages


class FakeFlow:
    EMAIL = "user@example.com"
    RAISE_EXCEPTION = False

    def get_authentication_url(self):
        return "http://example.com/auth/"

    def get_user_data(self):
        if self.RAISE_EXCEPTION:
            raise Exception("Email not verified")
        return {"email": self.EMAIL}


views.GoogleOAuth2Client = lambda *a, **kw: FakeFlow()


class LoginTestCase(TestCase):
    def tearDown(self):
        deactivate_all()

    def test_login(self):
        """Basic login and logout redirects"""
        user = factories.UserFactory.create()

        self.assertRedirects(self.client.get("/"), "/accounts/login/")
        self.assertRedirects(self.client.get("/accounts/"), "/accounts/login/")

        self.client.login(email=user.email)

        self.assertContains(
            self.client.get("/"), 'href="/accounts/logout/"', 1, status_code=200
        )
        self.assertRedirects(self.client.get("/accounts/"), "/accounts/update/")
        self.assertRedirects(self.client.get("/accounts/login/"), "/")

    def test_login_hint_removal_on_logout(self):
        """The login_hint cookie is removed when logging out explicitly"""
        user = factories.UserFactory.create()
        self.client.login(email=user.email)
        self.client.cookies.load({"login_hint": "test@example.com"})

        self.assertEqual(
            self.client.cookies.get("login_hint").value, "test@example.com"
        )
        response = self.client.get("/accounts/logout/")
        self.assertRedirects(response, "/accounts/login/")

        self.assertEqual(self.client.cookies.get("login_hint").value, "")

    def test_server_flow(self):
        """Exercise the OAuth2 webserver flow implementation"""
        FakeFlow.EMAIL = "user@example.com"
        FakeFlow.RAISE_EXCEPTION = False

        client = Client()
        response = client.get("/accounts/oauth2/")
        self.assertRedirects(
            response, "http://example.com/auth/", fetch_redirect_response=False
        )

        response = client.get("/accounts/oauth2/?code=x", HTTP_ACCEPT_LANGUAGE="en")
        self.assertRedirects(response, "/accounts/login/?error=1")
        self.assertEqual(
            messages(response),
            ["No user with email address user@example.com found."],
        )

        # No self-registration, personnel administration creates users
        FakeFlow.EMAIL = "user@feinheit.ch"
        response = client.get("/accounts/oauth2/?code=x", HTTP_ACCEPT_LANGUAGE="en")
        self.assertRedirects(response, "/accounts/login/?error=1")
        self.assertEqual(
            messages(response),
            ["No user with email address user@feinheit.ch found."],
        )
        self.assertFalse(User.objects.exists())

        factories.UserFactory.create(email=FakeFlow.EMAIL)
        client = Client()
        response = client.get("/accounts/oauth2/?code=x")
        self.assertRedirects(response, "/")
        self.assertEqual(messages(response), [])
        self.assertEqual(client.cookies.get("login_hint").value, FakeFlow.EMAIL)

        # Disabled user
        User.objects.update(is_active=False)
        client = Client()
        response = client.get("/accounts/oauth2/?code=x", HTTP_ACCEPT_LANGUAGE="en")
        self.assertRedirects(response, "/accounts/login/?error=1")
        self.assertEqual(
            messages(response),
            ["The user with email address user@feinheit.ch is inactive."],
        )

        client = Client()
        client.cookies.load({"login_hint": FakeFlow.EMAIL})

        FakeFlow.EMAIL = "user@example.com"
        response = client.get("/accounts/oauth2/?code=x", HTTP_ACCEPT_LANGUAGE="en")
        self.assertRedirects(response, "/accounts/login/?error=1")
        self.assertEqual(
            messages(response), ["No user with email address user@example.com found."]
        )
        # Login hint cookie has been removed when login fails
        self.assertEqual(client.cookies.get("login_hint").value, "")

    def test_server_flow_ignores_case(self):
        """Email addresses may be spelled differently by Google"""
        user = factories.UserFactory.create(email="Hans.Muster@example.com")
        FakeFlow.EMAIL = "hans.muster@example.com"
        self.addCleanup(setattr, FakeFlow, "EMAIL", "user@example.com")
        response = self.client.get("/accounts/oauth2/?code=x")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))

    def test_server_flow_user_data_failure(self):
        """Failing to fetch user data shouldn't produce an internal server error"""
        FakeFlow.EMAIL = "user@example.com"
        FakeFlow.RAISE_EXCEPTION = True

        response = self.client.get("/accounts/oauth2/?code=x")
        self.assertRedirects(response, "/accounts/login/")
        self.assertEqual(
            messages(response),
            ["Fehler während Abholen der Daten. Bitte nochmals versuchen."],
        )

    def test_accounts_update_404(self):
        """No authentication and no saved email address --> 404"""
        response = self.client.get("/accounts/update/")
        self.assertEqual(response.status_code, 404)

    def test_account_update(self):
        """Users can only update some fields themselves"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        wtm = factories.WorkingTimeModelFactory.create()

        response = self.client.post(
            "/accounts/update/",
            {
                "_full_name": "Test",
                "_short_name": "T",
                "language": "en",
                "working_time_model": wtm.pk,
                "planning_hours_per_day": 6,
            },
        )
        self.assertRedirects(response, "/")

        user.refresh_from_db()
        self.assertEqual(user._short_name, "T")
        self.assertNotEqual(user.working_time_model, wtm)  # Can only be set initially

    def test_next(self):
        """Signing in returns to the page which asked for it, in each tab;
        scripts and fetches don't replace it"""
        FakeFlow.EMAIL = "user@example.com"
        FakeFlow.RAISE_EXCEPTION = False
        factories.UserFactory.create(email=FakeFlow.EMAIL)

        # Two tabs, each with its own page
        self.assertRedirects(
            self.client.get(
                "/projects/?q=Test", headers={"sec-fetch-mode": "navigate"}
            ),
            "/accounts/login/?next=/projects/%3Fq%3DTest",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.get("/offers/", headers={"sec-fetch-mode": "navigate"}),
            "/accounts/login/?next=/offers/",
            fetch_redirect_response=False,
        )
        # The login page's own scripts
        self.assertEqual(self.client.get("/en/jsi18n/").status_code, 200)
        self.assertEqual(self.client.get("/de/jsi18n/").status_code, 200)
        # Fetches of a page which is open already, and posts
        self.assertRedirects(
            self.client.get("/notes/", headers={"sec-fetch-mode": "cors"}),
            "/accounts/login/",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.post("/projects/create/"),
            "/accounts/login/",
            fetch_redirect_response=False,
        )

        # The first tab signs in
        response = self.client.get("/accounts/login/?next=/projects/%3Fq%3DTest")
        self.assertContains(
            response, 'href="/accounts/oauth2/?next=%2Fprojects%2F%3Fq%3DTest"'
        )
        self.client.get("/accounts/oauth2/?next=/projects/%3Fq%3DTest")
        self.assertRedirects(
            self.client.get("/accounts/oauth2/?code=x"),
            "/projects/?q=Test",
            fetch_redirect_response=False,
        )
        # The second tab reloads its login page
        self.assertRedirects(
            self.client.get("/accounts/login/?next=/offers/"),
            "/offers/",
            fetch_redirect_response=False,
        )

    def test_next_elsewhere(self):
        """Signing in doesn't redirect to other sites"""
        FakeFlow.EMAIL = "user@example.com"
        FakeFlow.RAISE_EXCEPTION = False
        factories.UserFactory.create(email=FakeFlow.EMAIL)

        response = self.client.get("/accounts/login/?next=https://example.org/")
        self.assertContains(response, 'href="/accounts/oauth2/"')
        self.client.get("/accounts/oauth2/?next=//example.org/")
        self.assertRedirects(
            self.client.get("/accounts/oauth2/?code=x"),
            "/",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.get("/accounts/login/?next=https://example.org/"),
            "/",
            fetch_redirect_response=False,
        )

    def test_next_after_error(self):
        """Choosing another account after an error still returns to the page"""
        FakeFlow.EMAIL = "nobody@example.com"
        FakeFlow.RAISE_EXCEPTION = False

        self.client.get("/accounts/oauth2/?next=/offers/")
        self.assertRedirects(
            self.client.get("/accounts/oauth2/?code=x"),
            "/accounts/login/?error=1&next=%2Foffers%2F",
            fetch_redirect_response=False,
        )
        response = self.client.get("/accounts/login/?error=1&next=%2Foffers%2F")
        self.assertContains(
            response,
            'href="/accounts/oauth2/?login_hint=&amp;prompt=consent+select_account'
            '&amp;next=%2Foffers%2F"',
        )

    def test_signed_in_meanwhile(self):
        """Tabs still showing the login page don't go through Google again
        when another tab has signed in meanwhile"""
        user = factories.UserFactory.create()
        self.client.force_login(user)

        self.assertRedirects(
            self.client.get("/accounts/oauth2/?next=/offers/"),
            "/offers/",
            fetch_redirect_response=False,
        )
        self.assertRedirects(
            self.client.get("/accounts/oauth2/"), "/", fetch_redirect_response=False
        )

    def test_active_user_with_another_spelling(self):
        """An inactive user with the exact spelling doesn't keep the active
        one from signing in"""
        FakeFlow.EMAIL = "Hans@example.com"
        FakeFlow.RAISE_EXCEPTION = False
        factories.UserFactory.create(email="Hans@example.com", is_active=False)
        user = factories.UserFactory.create(email="hans@example.com")

        response = self.client.get("/accounts/oauth2/?code=x")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))

    def test_next_abandoned(self):
        """A sign-in abandoned at Google doesn't decide where the next one
        goes"""
        FakeFlow.EMAIL = "user@example.com"
        FakeFlow.RAISE_EXCEPTION = False
        factories.UserFactory.create(email=FakeFlow.EMAIL)

        self.client.get("/accounts/oauth2/?next=/offers/")
        self.client.get("/accounts/oauth2/")
        self.assertRedirects(
            self.client.get("/accounts/oauth2/?code=x"),
            "/",
            fetch_redirect_response=False,
        )

    def test_please_authenticate_once(self):
        """Only pages ask to authenticate, requests of scripts don't add up
        on the login page"""
        for _i in range(2):
            self.client.get("/notes/", headers={"sec-fetch-mode": "cors"})
        self.client.get("/offers/", headers={"sec-fetch-mode": "navigate"})
        response = self.client.get("/accounts/login/?next=/offers/")
        self.assertEqual(len(messages(response)), 1)
