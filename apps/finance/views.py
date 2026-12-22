from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny

from api.utils import error, success
from api.services import PaymentGateway, WalletService
from api.services._base import USER_TYPE
from .models import Bank, PaymentLog, TransactionLog
from .serializers import BankSerializer, TransactionSerializer, TransferSerializer, WalletSerializer


def _paginate(request, qs, serializer_cls):
    from rest_framework.pagination import PageNumberPagination
    p = PageNumberPagination()
    p.page_size = int(request.query_params.get("per_page", 15))
    page = p.paginate_queryset(qs, request)
    data = serializer_cls(page, many=True, context={"request": request}).data
    return {"data": data, "current_page": p.page.number,
            "last_page": p.page.paginator.num_pages, "total": p.page.paginator.count,
            "per_page": p.page_size}


_wallet_svc = WalletService()


@api_view(["GET"])
def fetch_wallet(request):
    return success("User Wallet retrieved successfully",
                   WalletSerializer(_wallet_svc.balance(request.user)).data, status=201)


@api_view(["GET"])
def wallet_balance(request):
    return success("Wallet balance retrieved",
                   WalletSerializer(_wallet_svc.balance(request.user)).data)


@api_view(["GET"])
def wallet_transactions(request):
    qs = _wallet_svc.transactions(request.user)
    return success("Transactions retrieved", _paginate(request, qs, TransactionSerializer))


@api_view(["POST"])
def wallet_transfer(request):
    from django.contrib.auth.hashers import check_password as _chk
    amount = request.data.get("amount")
    bank_code = request.data.get("bank_code")
    account_number = request.data.get("account_number")
    pin = request.data.get("pin_token") or request.data.get("pin")
    if not all([amount, bank_code, account_number]):
        return error("amount, bank_code and account_number are required", status=422)
    if not request.user.pin:
        return error("Please set a transaction PIN before withdrawing.", status=422)
    if not pin or not _chk(str(pin), request.user.pin):
        return error("Invalid transaction PIN.", status=422)
    try:
        result = _wallet_svc.transfer_to_bank(request.user, amount, bank_code, account_number)
    except ValueError as e:
        return error(str(e), status=422)
    return success("Transfer initiated", result)


@api_view(["GET"])
def banks_index(request):
    return success("Banks retrieved", BankSerializer(Bank.objects.all(), many=True).data)


@api_view(["POST"])
def fund_wallet(request):
    amount = request.data.get("amount")
    if not amount:
        return error("amount is required", status=422)
    gateway_name = request.data.get("gateway") or request.data.get("payment_gateway")
    callback_url = request.data.get("callback_url") or "http://127.0.0.1:8000"
    gateway = PaymentGateway.resolve(gateway_name)
    ref = PaymentGateway.gen_ref("FUND")
    amount_kobo = int(float(amount) * 100)
    result = gateway.initialize_transaction(
        request.user.email, amount_kobo, ref,
        metadata={"user_id": request.user.id, "purpose": "wallet_funding"},
        callback_url=callback_url)
    PaymentLog.objects.get_or_create(
        txn_ref=ref,
        defaults={
            "amount": amount_kobo,
            "status": "pending",
            "provider": gateway_name or "paystack",
            "authorization_url": (result.get("data") or {}).get("authorization_url"),
            "transaction_owner_id": request.user.id,
            "transaction_owner_type": "App\\Models\\User",
            "meta": {"user_id": request.user.id, "purpose": "wallet_funding"},
        },
    )
    return success("Transaction initialized", result)


@api_view(["GET"])
@permission_classes([AllowAny])
def verify_transaction(request, slug):
    return success("Transaction verified", PaymentGateway.resolve().verify_transaction(slug))


@api_view(["POST"])
@permission_classes([AllowAny])
def paystack_webhook_v2(request):
    import hashlib
    import hmac as _hmac
    from django.conf import settings as _settings
    from api.tasks import process_paystack_webhook

    if getattr(_settings, "PAYSTACK_VERIFY_WEBHOOK", False):
        signature = request.META.get("HTTP_X_PAYSTACK_SIGNATURE", "")
        expected = _hmac.new(_settings.PAYSTACK_SECRET_KEY.encode(),
                             request.body, hashlib.sha512).hexdigest()
        if not _hmac.compare_digest(signature, expected):
            return error("You're not authorized to access this resource.", status=403)

    if getattr(_settings, "CELERY_TASK_ALWAYS_EAGER", True):
        payload = process_paystack_webhook.apply(args=[request.data]).get()
    else:
        process_paystack_webhook.delay(request.data)
        payload = {"queued": True}
    return success("success", payload)


@api_view(["GET"])
def payments_all(request):
    """
    Return the user's full wallet transaction history from TransactionLog.
    Covers every money movement: order payments, wallet funding, withdrawals,
    refunds, vendor credits, referral bonuses — anything recorded by
    TransactionLogService.debit / .credit.
    """
    qs = TransactionLog.objects.filter(
        account_owner_type=USER_TYPE,
        account_owner_id=request.user.id,
    ).order_by("-created_at")

    data = [_transaction_row(t, request.user.name) for t in qs[:100]]
    return success("Transactions retrieved successfully", data)


def _transaction_row(t, user_name):
    """One wallet transaction as both apps show it, in the list and the receipt."""
    unit = TransactionLog.SMALLEST_CURRENCY_UNIT  # 100 — amounts stored in kobo-equivalent
    return {
        "id": t.id,
        "txn_ref": t.reference or "",
        "amount": str(round(t.amount / unit, 2)),
        # Flutter wallet screen checks `status == 'success'` to colour-code
        # direction: green + for credits, red - for debits.
        "status": "success" if t.transaction_type == "credit" else "debit",
        "provider": "wallet",
        "gateway_response": t.comment or (
            "Wallet credited" if t.transaction_type == "credit" else "Wallet debited"
        ),
        "transaction_mode": t.transaction_type or "",
        "user_name": user_name,
        "created_at": t.created_at.isoformat() if t.created_at else "",
    }


@api_view(["GET"])
def payment_show(request, id):
    """One entry from the wallet history (payments_all), for the receipt.

    The ids the apps get come from TransactionLog, but this used to look them
    up in PaymentLog: a different table, so almost every tap said "not
    found" -- and since it never checked the owner, an id that happened to
    match returned someone else's payment. Only the caller's own rows now.
    """
    t = TransactionLog.objects.filter(
        id=id, account_owner_type=USER_TYPE, account_owner_id=request.user.id).first()
    if not t:
        return error("Transaction not found", status=404)
    return success("Transaction retrieved", _transaction_row(t, request.user.name))


@api_view(["GET"])
def transfers_index(request):
    qs = _wallet_svc.transfers(request.user)
    total = sum(t.amount for t in qs) / 100
    return success("Transfers fetched successfully", {
        "data": TransferSerializer(qs[:15], many=True).data,
        "total_transfer_amount": f"{total:,.2f}"})


@api_view(["GET"])
@permission_classes([AllowAny])
def delivery_fee(request):
    """Delivery fee for a location, so the app can show it before checkout.

    Accepts ?state_id=&lga_id=, or ?address_id= to read them off one of the
    caller's saved addresses. Falls back to the caller's default address so
    the cart can show a fee before any address is picked. Guests (browsing
    without an account) have no saved addresses, so they get the fee for the
    location they pass, or the default fee.
    """
    from api.services.order import resolve_delivery_fee
    from apps.customers.models import Address

    state_id = request.query_params.get("state_id")
    lga_id = request.query_params.get("lga_id")

    if not state_id and not lga_id and request.user.is_authenticated:
        addresses = Address.objects.filter(user=request.user)
        address_id = request.query_params.get("address_id")
        # Same ordering as the address list endpoint (-is_default, -id).
        # They must agree: the app prices whatever that list hands back as
        # "first", so ordering the two differently means the cart quotes a
        # fee for one address while checkout delivers to another. With a
        # default set both pick it; without one, "id" and "-id" pick
        # opposite ends of the list.
        address = (addresses.filter(id=address_id).first() if address_id
                   else addresses.order_by("-is_default", "-id").first())
        if address:
            state_id, lga_id = address.state_id, address.lga_id

    fee = resolve_delivery_fee(state_id, lga_id)
    return success("Delivery fee retrieved", {
        "delivery_fee": f"{fee:.2f}", "state_id": state_id, "lga_id": lga_id})



@api_view(["GET"])
@permission_classes([AllowAny])
def service_fee_tiers(request):
    """The service fee bands, so the app quotes the same fee the order will
    be charged (api.services.order.calculate_service_fee). A band applies
    when min_amount < subtotal <= max_amount; max_amount null = no cap."""
    from .models import ServiceFeeTier
    tiers = ServiceFeeTier.objects.order_by("min_amount")
    return success("Service fee tiers retrieved", [{
        "min_amount": f"{t.min_amount:.2f}",
        "max_amount": f"{t.max_amount:.2f}" if t.max_amount is not None else None,
        "fee_type": t.fee_type,
        "value": f"{t.value:.2f}",
    } for t in tiers])
