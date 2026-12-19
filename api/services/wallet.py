"""Wallet service."""
import logging

import requests
from django.db import transaction

from apps.finance.models import Transfer, TransactionLog, Wallet
from ._base import USER_TYPE, _d, naira
from .order import TransactionLogService
from .payment import PaymentGateway

logger = logging.getLogger(__name__)

NOT_REACHED_MESSAGE = ("We couldn't reach the payment provider. No money was taken "
                       "-- please try again in a moment.")

# Paystack's own word for a transfer it is holding until someone types a
# code it sent to the BUSINESS owner (Transfers OTP, under Settings >
# Preferences). Nothing in the vendor app can supply that code, so such a
# transfer sits forever -- with the wallet already debited and no money
# ever reaching the bank. Treated as not sent.
OTP_HELD = "otp"
# Accepted and on its way: the transfer webhook settles these.
IN_FLIGHT = ("success", "pending", "received", "queued", "processing")
OTP_MESSAGE = ("Withdrawals are temporarily unavailable while our payout "
               "account is being verified. No money was taken -- please "
               "try again later or contact support.")


class WalletService:
    def balance(self, user):
        wallet = Wallet.objects.filter(user=user).order_by("id").first()
        if wallet is None:
            wallet = Wallet.objects.create(user=user, balance=0)
        return wallet

    def transactions(self, user, tx_type=None):
        qs = TransactionLog.objects.filter(account_owner_type=USER_TYPE, account_owner_id=user.id)
        if tx_type:
            qs = qs.filter(transaction_type=tx_type)
        return qs.order_by("-created_at")

    def credit(self, user, amount, reference=None, comment=""):
        log = TransactionLogService.credit(user.id, USER_TYPE, amount, comment=comment)
        from ..notifications import wallet_notification
        wallet = Wallet.objects.filter(user=user).first()
        wallet_notification(user, "credit", amount,
                            wallet.balance if wallet else 0,
                            reference or log.reference, comment or "Wallet credited")
        return log

    def transfer_to_bank(self, user, amount, bank_code, account_number):
        """Withdraw to a bank account through Paystack.

        Money only leaves the wallet once the destination is verified, and
        comes straight back if Paystack refuses the transfer or can't be
        reached. This used to debit first and hope: a Paystack outage crashed
        the request (the app showed "Network error") after the wallet was
        already debited, and a refusal was reported as "Transfer initiated"
        while the money sat in a transfer that would never complete.
        """
        try:
            amount = _d(amount)
        except Exception:
            raise ValueError("Enter a valid amount.")
        if amount <= 0:
            raise ValueError("Enter an amount greater than zero.")
        if _d(self.balance(user).balance) < amount:
            raise ValueError("Insufficient balance.")

        gateway = PaymentGateway.resolve("paystack")
        # 1. Verify the destination before touching the wallet. (Always for
        # THIS account: a stored recipient_code could be an old account.)
        try:
            recipient_code = gateway.create_transfer_recipient(
                account_number, bank_code, user.name)
        except (requests.RequestException, ValueError):
            raise ValueError(NOT_REACHED_MESSAGE)
        if not recipient_code:
            raise ValueError("We couldn't verify that bank account. Check the bank "
                             "and account number and try again. No money was taken.")

        reference = PaymentGateway.gen_ref("TRF")
        amount_kobo = int(amount * 100)
        # 2. Debit and record together, with the wallet locked so two taps
        # can't both spend the same balance.
        with transaction.atomic():
            wallet = (Wallet.objects.select_for_update()
                      .filter(user=user).order_by("id").first())
            if wallet is None or _d(wallet.balance) < amount:
                raise ValueError("Insufficient balance.")
            TransactionLogService.debit(user.id, USER_TYPE, amount, comment="Bank withdrawal")
            transfer = Transfer.objects.create(
                reference=reference, recipient_code=recipient_code, amount=amount_kobo,
                owner_type=USER_TYPE, owner_id=user.id, bank_code=bank_code,
                account_number=account_number, bank_name=user.bank_name or "",
                account_name=user.account_name or "", status="pending")

        # 3. Ask Paystack to send it.
        try:
            reply = gateway.initiate_transfer(amount_kobo, recipient_code, reference=reference)
        except requests.ConnectionError:
            # Never reached Paystack, so nothing was sent.
            self._refund_unsent(transfer, user, amount)
            raise ValueError(NOT_REACHED_MESSAGE)
        except (requests.RequestException, ValueError):
            # Sent, but no clear answer (e.g. timed out waiting). It may have
            # gone through, so keep it pending: the transfer webhook settles
            # it either way, refunding if it failed.
            return {"status": "pending", "reference": reference}

        if not reply.get("status"):
            self._refund_unsent(transfer, user, amount)
            raise ValueError(reply.get("message") or
                             "The transfer was declined. No money was taken.")

        data = reply.get("data") or {}
        status = str(data.get("status") or "pending").lower()

        # Paystack said yes, but not every yes means the money moved.
        if status == OTP_HELD:
            self._refund_unsent(transfer, user, amount)
            logger.error(
                "Transfer %s came back as 'otp': Transfers OTP is switched on "
                "for this Paystack account, so no vendor withdrawal can ever "
                "complete. Turn it off under Settings > Preferences.",
                reference)
            raise ValueError(OTP_MESSAGE)
        if status not in IN_FLIGHT:
            self._refund_unsent(transfer, user, amount)
            raise ValueError(reply.get("message") or
                             "The transfer was declined. No money was taken.")

        transfer.status = status
        transfer.save(update_fields=["status"])

        # One notification, not two. This used to send a wallet debit AND a
        # payment update for the same withdrawal, the second one reading
        # "Payment of ₦5000.0 is otp." The webhook sends the next word on
        # it -- sent, or failed and refunded -- so there is nothing more to
        # say here.
        from ..notifications import wallet_notification, send_email
        from ..email_templates import transfer_initiated_email
        wallet = Wallet.objects.filter(user=user).order_by("id").first()
        wallet_notification(user, "debit", amount,
                            wallet.balance if wallet else 0, reference,
                            f"Withdrawal of {naira(amount)} is being processed.")
        html = transfer_initiated_email(user.firstname or user.email, amount,
                                        user.bank_name, account_number)
        send_email(user.email, "Withdrawal Initiated",
                   f"Your withdrawal of {naira(amount)} is being processed.",
                   html=html)
        return {**data, "reference": reference, "status": transfer.status}

    @staticmethod
    def _refund_unsent(transfer, user, amount):
        """Paystack never took this transfer: mark it failed, return the money."""
        with transaction.atomic():
            transfer.status = "failed"
            transfer.save(update_fields=["status"])
            TransactionLogService.credit(user.id, USER_TYPE, amount,
                                         comment="Refund: withdrawal not sent")

    def transfers(self, user):
        return Transfer.objects.filter(owner_type=USER_TYPE, owner_id=user.id).order_by("-created_at")
