"""Password reset must not claim success when nothing was sent.

The reset flow is an emailed OTP. send_email catches every exception and
logs it, send_otp ignored that result, and the endpoint returned
"An OTP has been sent" regardless -- so a misconfigured mailer looked
exactly like a working one, and the customer waited for a code that was
never sent. BREVO_API_KEY defaults to empty, which makes that a live
possibility rather than a theoretical one.
"""
import json
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import Roles, User
from apps.orders.models import Order  # noqa: F401  (app loading)


class OtpDeliveryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(email="reset@example.com",
                                        firstname="R", lastname="Eset",
                                        role=Roles.CUSTOMER, is_active=True)
        self.client = APIClient()

    def _forgot(self):
        return self.client.post("/jaram/forgot-password",
                                {"email": self.user.email}, format="json")

    def test_success_when_the_email_actually_sends(self):
        with patch("api.notifications.send_email",
                   return_value={"sent": True}):
            response = self._forgot()
        self.assertEqual(response.status_code, 201)

    def test_failure_is_reported_not_hidden(self):
        """The bug: a dead mailer used to return 201."""
        with patch("api.notifications.send_email",
                   return_value={"sent": False, "error": "no API key"}):
            response = self._forgot()
        self.assertEqual(response.status_code, 502)
        self.assertIn("could not send", json.loads(response.content)["message"])

    def test_an_otp_is_still_recorded_so_support_can_read_it_out(self):
        """Even on a send failure the OTP row exists -- useful for manual
        recovery, and harmless since it expires."""
        from apps.accounts.models import UserOtp
        with patch("api.notifications.send_email",
                   return_value={"sent": False}):
            self._forgot()
        self.assertTrue(UserOtp.objects.filter(email=self.user.email).exists())

    def test_vendor_sms_rescues_a_failed_email(self):
        """Vendors get the code by SMS too; either channel counts."""
        vendor = User.objects.create(email="v@example.com", firstname="V",
                                     lastname="Endor", role=Roles.VENDOR,
                                     is_active=True, phone_number="08011112222")
        with patch("api.notifications.send_email",
                   return_value={"sent": False}), \
             patch("api.services.sms.Termii.send", return_value=True):
            response = self.client.post("/jaram/forgot-password",
                                        {"email": vendor.email},
                                        format="json")
        self.assertEqual(response.status_code, 201)

    def test_sms_blowing_up_does_not_500_the_request(self):
        vendor = User.objects.create(email="v2@example.com", firstname="V",
                                     lastname="Two", role=Roles.VENDOR,
                                     is_active=True, phone_number="08011112222")
        with patch("api.notifications.send_email",
                   return_value={"sent": True}), \
             patch("api.services.sms.Termii.send",
                   side_effect=RuntimeError("termii down")):
            response = self.client.post("/jaram/forgot-password",
                                        {"email": vendor.email},
                                        format="json")
        self.assertEqual(response.status_code, 201)

    def test_reset_still_works_end_to_end(self):
        """The actual feature, not just the plumbing."""
        from apps.accounts.models import UserOtp
        with patch("api.notifications.send_email",
                   return_value={"sent": True}):
            self._forgot()
        otp = UserOtp.objects.filter(email=self.user.email).latest("created_at")
        response = self.client.post("/jaram/reset-password", {
            "email": self.user.email, "otp": otp.otp,
            "password": "BrandNewPass123",
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("BrandNewPass123"))
