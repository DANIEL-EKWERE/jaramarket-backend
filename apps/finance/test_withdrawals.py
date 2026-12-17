"""Bank withdrawals must never keep a vendor's money for a transfer that
wasn't sent. These used to debit the wallet first: a Paystack outage then
crashed the request ("Network error" in the app) with the money gone, and a
refusal reported "Transfer initiated" over a transfer that never completed."""
from unittest.mock import patch

import requests
from django.contrib.auth.hashers import make_password
from django.test import TestCase
from rest_framework.test import APIClient

from api.services._base import USER_TYPE, issue_tokens
from api.services.payment import HandlePaystackWebhookService
from apps.accounts.models import Roles, User
from apps.finance.models import Transfer, Wallet

URL = "/api/jaram/wallet/transfer-to-bank"
BODY = {"amount": 1000, "bank_code": "058", "account_number": "0123456789", "pin_token": "1234"}


class _Reply:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


def paystack(recipient=None, transfer=None):
    """Fake requests.post: answers per Paystack endpoint, or raises."""
    def post(url, *args, **kwargs):
        step = recipient if url.endswith("/transferrecipient") else transfer
        if isinstance(step, Exception):
            raise step
        return _Reply(step)
    return patch("api.services.payment.requests.post", side_effect=post)


OK_RECIPIENT = {"status": True, "data": {"recipient_code": "RCP_1"}}
OK_TRANSFER = {"status": True, "message": "Transfer has been queued",
               "data": {"status": "pending", "transfer_code": "TRF_x"}}


class WithdrawalTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            "v@example.com", "secret123", firstname="V", lastname="D",
            role=Roles.VENDOR, is_active=True, pin=make_password("1234"))
        Wallet.objects.create(user=self.user, balance=5000)
        self.client = APIClient(raise_request_exception=False)
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {issue_tokens(self.user)['access_token']}")

    def balance(self):
        return Wallet.objects.get(user=self.user).balance

    def withdraw(self, **fakes):
        with paystack(**fakes):
            return self.client.post(URL, BODY, format="json")

    def test_paystack_unreachable_keeps_the_money_and_says_so(self):
        res = self.withdraw(recipient=OK_RECIPIENT,
                            transfer=requests.ConnectionError("down"))
        self.assertEqual(res.status_code, 422, res.content)
        self.assertIn("No money was taken", res.json()["message"])
        self.assertEqual(self.balance(), 5000)
        self.assertEqual(Transfer.objects.get().status, "failed")

    def test_paystack_refusal_keeps_the_money(self):
        res = self.withdraw(recipient=OK_RECIPIENT,
                            transfer={"status": False, "message": "Insufficient Paystack balance"})
        self.assertEqual(res.status_code, 422, res.content)
        self.assertEqual(res.json()["message"], "Insufficient Paystack balance")
        self.assertEqual(self.balance(), 5000)

    def test_unverifiable_account_takes_nothing(self):
        res = self.withdraw(recipient={"status": False, "message": "Invalid account"})
        self.assertEqual(res.status_code, 422, res.content)
        self.assertEqual(self.balance(), 5000)
        self.assertFalse(Transfer.objects.exists())

    def test_provider_down_before_verifying_takes_nothing(self):
        res = self.withdraw(recipient=requests.ConnectionError("down"))
        self.assertEqual(res.status_code, 422, res.content)
        self.assertEqual(self.balance(), 5000)

    def test_success_debits_and_records_the_reference(self):
        res = self.withdraw(recipient=OK_RECIPIENT, transfer=OK_TRANSFER)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.balance(), 4000)
        t = Transfer.objects.get()
        self.assertEqual((t.status, t.recipient_code), ("pending", "RCP_1"))
        self.assertEqual(res.json()["data"]["reference"], t.reference)

    def test_timeout_after_sending_stays_pending_for_the_webhook(self):
        res = self.withdraw(recipient=OK_RECIPIENT, transfer=requests.ReadTimeout("slow"))
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.balance(), 4000)
        self.assertEqual(Transfer.objects.get().status, "pending")

    def test_more_than_the_balance_is_refused(self):
        with paystack(recipient=OK_RECIPIENT, transfer=OK_TRANSFER):
            res = self.client.post(URL, {**BODY, "amount": 9000}, format="json")
        self.assertEqual(res.status_code, 422, res.content)
        self.assertEqual(self.balance(), 5000)

    def test_zero_is_refused(self):
        with paystack(recipient=OK_RECIPIENT, transfer=OK_TRANSFER):
            res = self.client.post(URL, {**BODY, "amount": "0"}, format="json")
        self.assertEqual(res.status_code, 422, res.content)

    def test_failed_webhook_refunds_once(self):
        self.withdraw(recipient=OK_RECIPIENT, transfer=OK_TRANSFER)
        ref = Transfer.objects.get().reference
        handler = HandlePaystackWebhookService()
        handler.handle({"event": "transfer.failed", "data": {"reference": ref}})
        handler.handle({"event": "transfer.failed", "data": {"reference": ref}})
        self.assertEqual(self.balance(), 5000)

    def test_reversed_transfer_is_refunded(self):
        self.withdraw(recipient=OK_RECIPIENT, transfer=OK_TRANSFER)
        ref = Transfer.objects.get().reference
        HandlePaystackWebhookService().handle({"event": "transfer.reversed", "data": {"reference": ref}})
        self.assertEqual(self.balance(), 5000)
