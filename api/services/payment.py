"""Payment gateway integrations and webhook handler."""
import secrets
import string

import requests
from django.conf import settings

from ..models import Transfer, Wallet
from ._base import USER_TYPE, _d
from .order import TransactionLogService
from ..notifications import wallet_notification, payment_notification, send_email


class PaymentGateway:
    @staticmethod
    def gen_ref(prefix="JRM"):
        return f"{prefix}-" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(16))

    @staticmethod
    def resolve(name=None):
        name = (name or settings.PAYMENT_DEFAULT_GATEWAY).lower()
        return {"paystack": Paystack(), "flutterwave": Flutterwave()}.get(name, Paystack())

    def initialize_transaction(self, email, amount_kobo, reference, metadata=None): ...
    def verify_transaction(self, reference): ...
    def create_transfer_recipient(self, account_number, bank_code, name): ...
    def initiate_transfer(self, amount_kobo, recipient_code, reference=None): ...


class Paystack(PaymentGateway):
    def __init__(self):
        self.base = settings.PAYSTACK_BASE_URL
        self.secret = settings.PAYSTACK_SECRET_KEY

    @property
    def _h(self):
        return {"Authorization": f"Bearer {self.secret}", "Content-Type": "application/json"}

    def initialize_transaction(self, email, amount_kobo, reference, metadata=None, callback_url=None):
        body = {"email": email, "amount": amount_kobo, "reference": reference, "metadata": metadata or {}}
        if callback_url:
            body["callback_url"] = callback_url
        return requests.post(f"{self.base}/transaction/initialize", json=body,
                             headers=self._h, timeout=30).json()

    def verify_transaction(self, reference):
        return requests.get(f"{self.base}/transaction/verify/{reference}",
                            headers=self._h, timeout=30).json()

    def create_transfer_recipient(self, account_number, bank_code, name):
        r = requests.post(f"{self.base}/transferrecipient", json={
            "type": "nuban", "name": name, "account_number": account_number,
            "bank_code": bank_code, "currency": "NGN"}, headers=self._h, timeout=30)
        return r.json().get("data", {}).get("recipient_code")

    def initiate_transfer(self, amount_kobo, recipient_code, reference=None):
        """Paystack's whole reply ({status, message, data}). The caller needs
        status/message to tell a refusal (nothing was sent) from an accepted
        transfer, and passes its own reference so the webhook can find it."""
        return requests.post(f"{self.base}/transfer", json={
            "source": "balance", "amount": amount_kobo, "recipient": recipient_code,
            "reference": reference or self.gen_ref("TRF")},
            headers=self._h, timeout=30).json()

    def list_banks(self):
        return requests.get(f"{self.base}/bank?currency=NGN", headers=self._h, timeout=30).json().get("data", [])


class Flutterwave(PaymentGateway):
    def __init__(self):
        self.base = settings.FLUTTERWAVE_BASE_URL
        self.secret = settings.FLUTTERWAVE_SECRET_KEY

    @property
    def _h(self):
        return {"Authorization": f"Bearer {self.secret}", "Content-Type": "application/json"}

    def initialize_transaction(self, email, amount_kobo, reference, metadata=None):
        return requests.post(f"{self.base}/payments", json={
            "tx_ref": reference, "amount": amount_kobo / 100, "currency": "NGN",
            "customer": {"email": email}, "meta": metadata or {}}, headers=self._h, timeout=30).json()

    def verify_transaction(self, reference):
        return requests.get(f"{self.base}/transactions/verify_by_reference?tx_ref={reference}",
                            headers=self._h, timeout=30).json()


class HandlePaystackWebhookService:
    """
    Mirror app/Services/HandlePaystackWebhookService — dispatch by event:
      charge.success   -> credit the funding user's wallet
      transfer.success -> mark the matching Transfer successful
      transfer.failed  -> mark Transfer failed and refund the wallet
      charge.failed    -> no-op (logged)
    """
    def handle(self, payload):
        event = payload.get("event")
        data = payload.get("data", {}) or {}
        if event == "charge.success":
            return self._charge_success(data)
        if event == "transfer.success":
            return self._transfer_status(data, "success")
        if event == "transfer.failed":
            return self._transfer_status(data, "failed", refund=True)
        if event == "transfer.reversed":
            return self._transfer_status(data, "reversed", refund=True)
        if event == "charge.failed":
            return {"event": event, "handled": True, "note": "payment failed"}
        return {"event": event, "handled": False, "note": "unknown event"}

    def _charge_success(self, data):
        from apps.accounts.models import User as _User
        from apps.finance.models import PaymentLog as _PaymentLog
        meta = data.get("metadata", {}) or {}
        user_id = meta.get("user_id")
        amount_naira = _d(data.get("amount", 0)) / 100
        reference = data.get("reference", "")

        # Deduplicate: skip if this reference was already processed
        log = _PaymentLog.objects.filter(txn_ref=reference).first()
        if log and log.status == "success":
            return {"event": "charge.success", "handled": True, "note": "already processed"}

        # Paystack keeps a cut of every charge, and it is NOT included in what
        # reaches our balance. Crediting the gross amount therefore funded the
        # wallet with money we never received, and the shortfall came out of
        # the platform on every single top-up.
        #
        # The fee is taken from what Paystack reports on the transaction rather
        # than recomputed from their published schedule: the schedule changes
        # without notice, differs by channel (card vs bank transfer vs USSD),
        # waives the flat fee under a threshold and caps the total. Their
        # number is the one that actually moved.
        fee_naira = _d(data.get("fees") or 0) / 100
        if fee_naira < 0:
            fee_naira = _d(0)
        # A fee at or above the charge means we have misread the payload, so
        # take nothing rather than credit a negative or empty amount.
        if fee_naira >= amount_naira:
            import logging
            logging.getLogger(__name__).error(
                "Paystack fee %s >= amount %s on %s - crediting gross and "
                "not deducting; check the webhook payload.",
                fee_naira, amount_naira, reference)
            fee_naira = _d(0)
        credit_naira = amount_naira - fee_naira

        if user_id and credit_naira > 0:
            TransactionLogService.credit(int(user_id), USER_TYPE, credit_naira,
                                         comment=f"Wallet funding ({reference})")
            if log:
                log.status = "success"
                log.gateway_response = "Paystack charge.success"
                # Keep amount as the gross charged; the split lives in meta so
                # a top-up can be reconciled against the Paystack settlement.
                log.meta = {**(log.meta or {}),
                            "gross_naira": str(amount_naira),
                            "gateway_fee_naira": str(fee_naira),
                            "credited_naira": str(credit_naira)}
                log.save(update_fields=["status", "gateway_response", "meta"])
            user = _User.objects.filter(id=user_id).first()
            if user:
                from ..email_templates import wallet_funded_email
                wallet = Wallet.objects.filter(user=user).first()
                # Say the fee out loud. Someone who pays 10,000 and sees 9,750
                # will otherwise assume they have been short-changed, and that
                # is a support ticket every time.
                note = (f"Wallet funded with ₦{credit_naira}"
                        if fee_naira <= 0 else
                        f"Wallet funded with ₦{credit_naira} "
                        f"(₦{amount_naira} less ₦{fee_naira} payment charge)")
                wallet_notification(user, "credit", credit_naira,
                                    wallet.balance if wallet else 0,
                                    reference, note)
                html = wallet_funded_email(user.firstname or user.email,
                                          credit_naira,
                                          wallet.balance if wallet else 0,
                                          reference,
                                          gross=amount_naira, fee=fee_naira)
                send_email(user.email, "Wallet Funded Successfully",
                           f"Your wallet has been credited with ₦{credit_naira}.",
                           html=html)
        return {"event": "charge.success", "handled": True,
                "gross": str(amount_naira), "fee": str(fee_naira),
                "credited": str(credit_naira)}

    def _transfer_status(self, data, status, refund=False):
        from apps.accounts.models import User as _User
        reference = data.get("reference")
        transfer = Transfer.objects.filter(reference=reference).first() if reference else None
        if transfer:
            # Paystack can repeat a webhook, and a transfer refused up front is
            # already refunded -- never put the money back twice.
            if transfer.status in ("failed", "reversed"):
                refund = False
            transfer.status = status
            if status == "failed":
                transfer.failures = (transfer.failures or 0) + 1
            transfer.save(update_fields=["status", "failures"])
            user = _User.objects.filter(id=transfer.owner_id).first() if transfer.owner_type == USER_TYPE else None
            if user:
                amount_naira = _d(transfer.amount) / 100
                payment_notification(user, amount_naira, status, reference)
            if refund and transfer.owner_type == USER_TYPE:
                refund_amount = _d(transfer.amount) / 100
                TransactionLogService.credit(transfer.owner_id, USER_TYPE,
                                             refund_amount,
                                             comment="Refund: failed transfer")
                if user:
                    wallet = Wallet.objects.filter(user=user).first()
                    wallet_notification(user, "credit", refund_amount,
                                        wallet.balance if wallet else 0,
                                        reference, "Refund: failed bank transfer")
        return {"event": f"transfer.{status}", "handled": bool(transfer)}
