"""Transaction PIN checks.

The vendor app showed "Network error. Please try again." both for a wrong
PIN and for an account that had never set one. Part of that was the app
mishandling the response, but the response itself could not tell the two
apart either: both came back as "Invalid PIN", which sends someone who has
no PIN hunting for one they never created.
"""
from django.contrib.auth.hashers import make_password
from django.test import TestCase
from rest_framework.test import APIClient

from api.services._base import issue_tokens
from apps.accounts.models import Roles, User

VERIFY = "/api/jaram/pin/verify"


class PinVerifyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "p@example.com", "secret123", firstname="P", lastname="N",
            role=Roles.VENDOR, is_active=True)
        self.client = APIClient(raise_request_exception=False)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {issue_tokens(self.user)['access_token']}")

    def _post(self, pin):
        return self.client.post(VERIFY, {"pin": pin}, format="json")

    def _set_pin(self, pin="1234"):
        self.user.pin = make_password(pin)
        self.user.save(update_fields=["pin"])

    def test_the_right_pin_is_accepted(self):
        self._set_pin()
        self.assertEqual(self._post("1234").status_code, 200)

    def test_a_wrong_pin_says_the_pin_is_wrong(self):
        self._set_pin()
        res = self._post("9999")
        self.assertEqual(res.status_code, 422)
        self.assertIn("Incorrect PIN", res.json()["message"])

    def test_no_pin_set_says_so_and_where_to_set_one(self):
        res = self._post("1234")
        self.assertEqual(res.status_code, 422)
        message = res.json()["message"]
        self.assertIn("haven't set a transaction PIN", message)
        self.assertIn("Profile", message)

    def test_the_two_failures_do_not_read_the_same(self):
        no_pin = self._post("1234").json()["message"]
        self._set_pin()
        wrong = self._post("9999").json()["message"]
        self.assertNotEqual(no_pin, wrong)

    def test_a_missing_pin_field_does_not_crash(self):
        """check_password(None, ...) is not something to find out in
        production."""
        self._set_pin()
        res = self.client.post(VERIFY, {}, format="json")
        self.assertEqual(res.status_code, 422)

    def test_an_empty_pin_is_rejected_not_accepted(self):
        self._set_pin()
        self.assertEqual(self._post("").status_code, 422)

    def test_every_failure_answers_in_json(self):
        """The app decodes this body. An HTML error page is what made a
        rejected PIN look like a dead connection."""
        for res in (self._post("1234"), self.client.post(VERIFY, {},
                                                         format="json")):
            self.assertEqual(res["Content-Type"].split(";")[0],
                             "application/json")
