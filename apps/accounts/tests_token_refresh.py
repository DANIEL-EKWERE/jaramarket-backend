"""Keeping a signed-in session alive.

Every app saved the refresh token at login and then never used it: nothing
called token/refresh, so a session ended hard when the access token aged
out and the person had to log in again. The route also existed only under
/jaram, while the vendor app talks to /api/jaram -- where refreshing was a
404, so even an app that tried could not have renewed.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import Roles, User


class RefreshRouteTests(TestCase):
    def test_it_is_reachable_under_both_api_prefixes(self):
        """Both mounts are in use: ryda talks to /jaram, the vendor app to
        /api/jaram. A route on only one of them is a route one app cannot
        reach."""
        for prefix in ("/jaram", "/api/jaram"):
            res = self.client.post(f"{prefix}/token/refresh", {},
                                   content_type="application/json")
            self.assertNotEqual(res.status_code, 404,
                                f"no refresh route under {prefix}")


class RefreshFlowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "rider@example.com", "secret123", firstname="R", lastname="Ider",
            role=Roles.RIDER, is_active=True)
        self.client = APIClient()

    def _login(self):
        res = self.client.post("/jaram/login",
                               {"email": "rider@example.com",
                                "password": "secret123"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()["data"]

    def test_login_hands_back_a_refresh_token(self):
        """Without this in the response there is nothing to renew with."""
        data = self._login()
        self.assertTrue(data.get("refresh_token"))

    def test_the_refresh_token_buys_a_new_access_token(self):
        data = self._login()
        res = self.client.post("/jaram/token/refresh",
                               {"refresh": data["refresh_token"]},
                               format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json().get("access"))

    def test_the_renewed_token_actually_works(self):
        """The point of the whole exercise."""
        data = self._login()
        renewed = self.client.post("/jaram/token/refresh",
                                   {"refresh": data["refresh_token"]},
                                   format="json").json()["access"]
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {renewed}")
        self.assertEqual(client.get("/jaram/rider/onboarding").status_code,
                         200)

    def test_a_junk_refresh_token_is_refused(self):
        res = self.client.post("/jaram/token/refresh",
                               {"refresh": "not-a-token"}, format="json")
        self.assertEqual(res.status_code, 401)


class VendorSessionSurvivesRefreshTests(TestCase):
    """Vendors are pinned to one device by a session id carried in the
    token. If that claim were dropped on refresh, every renewed vendor
    token would be rejected as "signed in on another device" -- turning
    the fix into an instant logout."""

    def setUp(self):
        self.user = User.objects.create_user(
            "shop@example.com", "secret123", firstname="S", lastname="Hop",
            role=Roles.VENDOR, is_active=True)
        self.client = APIClient()

    def _login(self):
        res = self.client.post("/jaram/login",
                               {"email": "shop@example.com",
                                "password": "secret123"}, format="json")
        return res.json()["data"]

    def test_the_session_claim_survives_the_refresh(self):
        from api.services._base import SESSION_CLAIM
        from rest_framework_simplejwt.tokens import AccessToken

        data = self._login()
        renewed = self.client.post("/jaram/token/refresh",
                                   {"refresh": data["refresh_token"]},
                                   format="json").json()["access"]
        self.user.refresh_from_db()
        self.assertEqual(AccessToken(renewed).get(SESSION_CLAIM),
                         self.user.active_session_id)

    def test_a_renewed_vendor_token_is_still_accepted(self):
        data = self._login()
        renewed = self.client.post("/jaram/token/refresh",
                                   {"refresh": data["refresh_token"]},
                                   format="json").json()["access"]
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {renewed}")
        self.assertEqual(client.get("/jaram/fetch-user").status_code, 200)

    def test_a_second_login_still_ends_the_first_session(self):
        """Refreshing must not become a way around the one-device rule."""
        first = self._login()
        APIClient().post("/jaram/login", {"email": "shop@example.com",
                                          "password": "secret123"},
                         format="json")
        # The old refresh token still mints tokens -- it is the session
        # claim inside them that no longer matches.
        renewed = self.client.post("/jaram/token/refresh",
                                   {"refresh": first["refresh_token"]},
                                   format="json").json()["access"]
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {renewed}")
        self.assertEqual(client.get("/jaram/fetch-user").status_code, 401)
