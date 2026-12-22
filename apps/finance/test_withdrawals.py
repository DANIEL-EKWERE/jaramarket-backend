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


OTP_TRANSFER = {"status": True, "message": "Transfer requires OTP to continue",
                "data": {"status": "otp", "transfer_code": "TRF_otp"}}


class TransferHeldForOtpTests(WithdrawalTests):
    """Paystack answers a transfer with status "otp" when Transfers OTP is
    switched on for the business: it is holding the money until someone
    types a code it sent to the account owner. The vendor app cannot
    supply that code, so the transfer never completes.

    This used to report success. The vendor got two push notifications --
    the second reading "Payment of NGN5000.0 is otp." -- while their wallet
    stayed debited for a transfer that would sit unpaid forever.
    """

    def _withdraw(self):
        with patch("api.notifications.send_email"):
            return self.withdraw(recipient=OK_RECIPIENT, transfer=OTP_TRANSFER)

    def test_the_money_goes_back_to_the_wallet(self):
        self._withdraw()
        self.assertEqual(self.balance(), 5000)

    def test_it_is_reported_as_a_failure_not_a_success(self):
        res = self._withdraw()
        self.assertEqual(res.status_code, 422, res.content)

    def test_the_vendor_is_told_no_money_was_taken(self):
        res = self._withdraw()
        self.assertIn("No money was taken", res.json()["message"])

    def test_the_vendor_is_not_shown_the_word_otp(self):
        res = self._withdraw()
        self.assertNotIn("otp", res.json()["message"].lower())

    def test_the_transfer_is_marked_failed(self):
        self._withdraw()
        self.assertEqual(Transfer.objects.get().status, "failed")

    def test_nothing_claims_the_withdrawal_is_on_its_way(self):
        sent = []
        with patch("api.notifications.notify",
                   side_effect=lambda u, t, p, **k: sent.append(p)), \
             patch("api.notifications.send_email"):
            self.withdraw(recipient=OK_RECIPIENT, transfer=OTP_TRANSFER)
        for payload in sent:
            self.assertNotIn("being processed", payload.get("message", ""))


class OneNotificationPerWithdrawalTests(WithdrawalTests):
    """A single withdrawal sent two pushes: a wallet debit and a payment
    update. The webhook already says what happened next, so the second was
    both duplicate and, at this point, not yet true."""

    def _pushes(self, transfer):
        sent = []
        with patch("api.notifications.notify",
                   side_effect=lambda u, t, p, **k: sent.append(p)), \
             patch("api.notifications.send_email"):
            self.withdraw(recipient=OK_RECIPIENT, transfer=transfer)
        return sent

    def test_an_accepted_withdrawal_sends_exactly_one(self):
        self.assertEqual(len(self._pushes(OK_TRANSFER)), 1)

    def test_that_one_says_the_withdrawal_is_being_processed(self):
        push = self._pushes(OK_TRANSFER)[0]
        self.assertIn("being processed", push["message"])

    def test_the_amount_is_written_the_way_money_is_written(self):
        """NGN5000.0 is not a sum of money anyone writes down."""
        push = self._pushes(OK_TRANSFER)[0]
        self.assertIn("₦1,000.00", push["message"])
        self.assertNotIn("1000.0 ", push["message"])

    def test_a_held_withdrawal_sends_none(self):
        self.assertEqual(self._pushes(OTP_TRANSFER), [])


class WithdrawalWordingTests(TestCase):
    """What the webhook later says about the transfer."""

    def setUp(self):
        self.user = User.objects.create_user(
            "w@example.com", "secret123", firstname="W", lastname="D",
            role=Roles.VENDOR, is_active=True)
        Wallet.objects.create(user=self.user, balance=0)

    def _message(self, status):
        from api.notifications import payment_notification
        sent = []
        with patch("api.notifications.notify",
                   side_effect=lambda u, t, p, **k: sent.append(p)), \
             patch("api.notifications.send_email"):
            payment_notification(self.user, 5000, status, "TRF-1")
        return sent[0]["message"]

    def test_success_says_the_money_was_sent(self):
        self.assertEqual(
            self._message("success"),
            "Your withdrawal of ₦5,000.00 has been sent to your bank "
            "account.")

    def test_failure_says_where_the_money_is(self):
        self.assertIn("back in your wallet", self._message("failed"))

    def test_an_unknown_gateway_word_never_reaches_the_vendor(self):
        msg = self._message("some_new_paystack_status")
        self.assertNotIn("some_new_paystack_status", msg)
        self.assertIn("being processed", msg)

    def test_the_title_names_a_withdrawal_not_a_payment(self):
        from api.notifications import payment_notification
        sent = []
        with patch("api.notifications.notify",
                   side_effect=lambda u, t, p, **k: sent.append(p)), \
             patch("api.notifications.send_email"):
            payment_notification(self.user, 5000, "success", "TRF-1")
        self.assertEqual(sent[0]["title"], "Withdrawal Update")


class TransactionDetailTests(TestCase):
    """Tapping a row in the wallet history opens that same row."""

    def setUp(self):
        from api.services.order import TransactionLogService
        self.user = User.objects.create_user(
            "a@example.com", "secret123", firstname="A", lastname="B",
            role=Roles.VENDOR, is_active=True)
        other = User.objects.create_user(
            "z@example.com", "secret123", firstname="Z", lastname="Y",
            role=Roles.CUSTOMER, is_active=True)
        for u in (self.user, other):
            Wallet.objects.create(user=u, balance=0)
        TransactionLogService.credit(self.user.id, USER_TYPE, 450, comment="Order payout")
        self.others = TransactionLogService.credit(other.id, USER_TYPE, 99, comment="Theirs")
        self.client = APIClient()
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {issue_tokens(self.user)['access_token']}")

    def test_detail_matches_the_list_row(self):
        row = self.client.get("/api/jaram/payments").json()["data"][0]
        res = self.client.get(f"/api/jaram/payments/{row['id']}")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["data"], row)
        self.assertEqual(row["amount"], "450.0")

    def test_cannot_open_someone_elses_transaction(self):
        res = self.client.get(f"/api/jaram/payments/{self.others.id}")
        self.assertEqual(res.status_code, 404)
