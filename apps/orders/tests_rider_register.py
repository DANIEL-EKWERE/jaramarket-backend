"""Rider sign-up from the app.

This endpoint returned a 500 to every rider who filled in the form: it
imported a RegistrationService that does not exist, so the ImportError
fired on the first real request. Nothing here was covered by a test that
actually called the URL, which is why it shipped.
"""
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import Roles, User
from apps.orders.models import RiderProfile

URL = "/api/jaram/rider/register"
BODY = {"firstname": "Ada", "lastname": "Bike", "email": "ada@example.com",
        "phone_number": "08031112222", "password": "secret123"}


class RiderRegisterTests(TestCase):
    def setUp(self):
        self.client = APIClient(raise_request_exception=False)

    def post(self, **overrides):
        body = {**BODY, **overrides}
        with patch("api.notifications.send_email", return_value={"sent": True}):
            return self.client.post(URL, body, format="json")

    def test_it_creates_the_account(self):
        res = self.post()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(User.objects.filter(email="ada@example.com").exists())

    def test_the_account_is_a_rider(self):
        self.post()
        self.assertEqual(User.objects.get(email="ada@example.com").role,
                         Roles.RIDER)

    def test_it_starts_a_draft_application(self):
        """Same starting state as an admin-created rider, so there is one
        review flow rather than two."""
        self.post()
        user = User.objects.get(email="ada@example.com")
        profile = RiderProfile.objects.get(user=user)
        self.assertEqual(profile.onboarding_status, RiderProfile.DRAFT)

    def test_signing_up_cannot_make_a_rider_verified(self):
        """The only thing standing between a stranger and taking real
        deliveries is a reviewer."""
        self.post()
        user = User.objects.get(email="ada@example.com")
        self.assertFalse(RiderProfile.objects.get(user=user).is_verified)

    def test_the_account_is_inactive_until_the_email_is_confirmed(self):
        self.post()
        self.assertFalse(User.objects.get(email="ada@example.com").is_active)

    def test_a_duplicate_email_is_a_422_not_a_crash(self):
        self.post()
        res = self.post()
        self.assertEqual(res.status_code, 422)
        self.assertIn("already exists", res.json()["message"])

    def test_missing_fields_are_named(self):
        res = self.client.post(URL, {"firstname": "Ada"}, format="json")
        self.assertEqual(res.status_code, 422)
        message = res.json()["message"]
        for field in ("lastname", "email", "password", "phone_number"):
            self.assertIn(field, message)

    def test_it_needs_no_token(self):
        """A rider signing up has no account to authenticate with."""
        self.assertNotEqual(self.post().status_code, 401)

    def test_the_response_never_comes_back_as_html(self):
        """A 500 reached the app as an HTML page, which it reported as
        "We're having trouble on our end"."""
        res = self.post()
        self.assertEqual(res["Content-Type"].split(";")[0],
                         "application/json")

    def test_a_rider_can_sign_in_once_confirmed(self):
        """The whole point of the flow: register, confirm, sign in. This
        is the step the app had no screen for."""
        self.post()
        user = User.objects.get(email="ada@example.com")

        from apps.accounts.models import UserOtp
        otp = UserOtp.objects.filter(email=user.email).latest("id").otp
        res = self.client.post("/api/jaram/validate-otp",
                               {"email": user.email, "otp": otp},
                               format="json")
        self.assertEqual(res.status_code, 201, res.content)
        user.refresh_from_db()
        self.assertTrue(user.is_active)

        login = self.client.post("/api/jaram/login",
                                 {"email": user.email,
                                  "password": "secret123"},
                                 format="json")
        self.assertEqual(login.status_code, 200, login.content)

    def test_an_unconfirmed_rider_cannot_sign_in(self):
        self.post()
        res = self.client.post("/api/jaram/login",
                               {"email": "ada@example.com",
                                "password": "secret123"}, format="json")
        self.assertNotEqual(res.status_code, 200)


class UndeliveredCodeTests(TestCase):
    """When the mailer is down.

    send_email swallows its own exceptions, so a dead mailer used to look
    exactly like a working one: the rider was told to check their email
    for a code that was never sent, could not activate the account, and
    could not sign up again either -- the email was now taken.
    """

    def setUp(self):
        self.client = APIClient(raise_request_exception=False)

    def post(self, delivered):
        with patch("api.notifications.send_email",
                   return_value={"sent": delivered}):
            return self.client.post(URL, BODY, format="json")

    def test_the_account_is_still_created(self):
        """Refusing the registration would send them back to sign up and
        hit "email already exists"."""
        res = self.post(delivered=False)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(User.objects.filter(email=BODY["email"]).exists())

    def test_the_app_is_told_the_code_did_not_go(self):
        res = self.post(delivered=False)
        self.assertIs(res.json()["data"]["otp_delivered"], False)

    def test_the_message_does_not_tell_them_to_check_their_email(self):
        res = self.post(delivered=False)
        message = res.json()["message"].lower()
        self.assertIn("could not send", message)
        self.assertIn("resend", message)

    def test_a_delivered_code_says_so(self):
        res = self.post(delivered=True)
        self.assertIs(res.json()["data"]["otp_delivered"], True)
        self.assertIn("Check your email", res.json()["message"])

    def test_the_rider_can_still_get_in_after_a_resend(self):
        """The recovery path has to actually work."""
        self.post(delivered=False)
        user = User.objects.get(email=BODY["email"])

        from apps.accounts.models import UserOtp
        with patch("api.notifications.send_email",
                   return_value={"sent": True}):
            resend = self.client.post("/api/jaram/resend-otp",
                                      {"email": user.email}, format="json")
        self.assertEqual(resend.status_code, 201, resend.content)

        otp = UserOtp.objects.filter(email=user.email).latest("id").otp
        self.client.post("/api/jaram/validate-otp",
                         {"email": user.email, "otp": otp}, format="json")
        user.refresh_from_db()
        self.assertTrue(user.is_active)
