"""Rider app API.

Shaped to match the vendor endpoints (`vendor/orders`, `.../decision`,
`.../deliver`) so the two mobile clients talk to the backend the same way and
there is one pattern to learn rather than two.

Every state change goes through RiderDispatchService -- no view mutates a
delivery directly. The service owns the locking, the eligibility rules and
the audit trail, and a second code path into those would eventually disagree
with the first.
"""
from rest_framework import permissions
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from api.services.rider import RiderDispatchService
from api.utils import error, success

from .models import Delivery
from .rider_serializers import (ActiveDeliverySerializer,
                                DeliveryHistorySerializer,
                                IncomingOrderSerializer,
                                PoolDeliverySerializer,
                                RiderProfileSerializer)

_svc = RiderDispatchService()


class IsRider(permissions.BasePermission):
    message = "Rider access required."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_rider())


@api_view(["GET"])
@permission_classes([IsAuthenticated, IsRider])
def rider_me(request):
    """Everything the home screen needs in one call.

    One round trip rather than four: riders are on mobile data, often poor,
    and the home screen is opened constantly.
    """
    try:
        profile = _svc.profile(request.user)
    except ValueError as exc:
        return error(str(exc), status=403)

    active = _svc.active_delivery(request.user)
    eligible, reason = _svc.is_eligible(request.user)
    available = _svc.available_deliveries().count() if profile.is_online else 0

    return success("Rider profile retrieved", {
        "profile": RiderProfileSerializer(profile).data,
        "active_delivery": (ActiveDeliverySerializer(active).data
                            if active else None),
        "available_count": available,
        "can_accept": eligible,
        # Why they can't take work, phrased for the rider, not for a log.
        "blocked_reason": None if eligible else reason,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_set_online(request):
    online = request.data.get("online")
    if isinstance(online, str):
        online = online.lower() in ("1", "true", "yes", "on")
    if online is None:
        return error("Say whether you're going online or offline.", status=400)
    try:
        profile = _svc.set_online(request.user, bool(online))
    except ValueError as exc:
        return error(str(exc), status=400)
    return success("Availability updated", RiderProfileSerializer(profile).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_update_location(request):
    lat = request.data.get("latitude")
    lng = request.data.get("longitude")
    if lat in (None, "") or lng in (None, ""):
        return error("Location is required.", status=400)
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return error("Location is not valid.", status=400)
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return error("Location is out of range.", status=400)

    def _num(key):
        raw = request.data.get(key)
        try:
            return float(raw) if raw not in (None, "") else None
        except (TypeError, ValueError):
            return None

    try:
        _svc.update_location(request.user, lat, lng,
                             accuracy_meters=_num("accuracy_meters"),
                             speed_kph=_num("speed_kph"))
    except ValueError as exc:
        return error(str(exc), status=400)
    # Deliberately a thin response: this is the most frequent call the app
    # makes and there is nothing useful to send back.
    return success("Location updated")


@api_view(["GET"])
@permission_classes([IsAuthenticated, IsRider])
def rider_pool(request):
    try:
        deliveries = _svc.pool_for(request.user)
    except ValueError as exc:
        # Not an error the rider did anything wrong by making -- being
        # offline or mid-delivery is a normal state, so return an empty pool
        # with the reason rather than a failure the app has to special-case.
        return success("No jobs available", {"items": [], "reason": str(exc)})
    return success("Available deliveries retrieved", {
        "items": PoolDeliverySerializer(deliveries, many=True).data,
        "reason": None,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_accept(request, delivery_id):
    try:
        delivery = _svc.accept(request.user, delivery_id)
    except ValueError as exc:
        # 409: somebody else got there first, which the app shows as a
        # "already taken" message rather than a generic failure.
        return error(str(exc), status=409)
    return success("Delivery accepted", ActiveDeliverySerializer(delivery).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated, IsRider])
def rider_active(request):
    active = _svc.active_delivery(request.user)
    if not active:
        return success("No active delivery", None)
    return success("Active delivery retrieved",
                   ActiveDeliverySerializer(active).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_confirm_pickup(request, delivery_id):
    try:
        delivery = _svc.confirm_pickup(request.user, delivery_id)
    except ValueError as exc:
        return error(str(exc), status=400)
    return success("Pickup confirmed", ActiveDeliverySerializer(delivery).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_confirm_delivery(request, delivery_id):
    try:
        delivery = _svc.confirm_delivery(request.user, delivery_id,
                                         code=request.data.get("code"))
    except ValueError as exc:
        return error(str(exc), status=400)
    return success("Delivery completed",
                   ActiveDeliverySerializer(delivery).data)


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_report_failure(request, delivery_id):
    try:
        delivery = _svc.report_failure(request.user, delivery_id,
                                       request.data.get("reason"))
    except ValueError as exc:
        return error(str(exc), status=400)
    return success("Delivery marked as failed",
                   ActiveDeliverySerializer(delivery).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated, IsRider])
def rider_history(request):
    qs = (Delivery.objects
          .filter(rider=request.user,
                  status__in=(Delivery.DELIVERED, Delivery.FAILED))
          .select_related("order", "order__address", "order__address__state",
                          "order__address__lga")
          .order_by("-delivered_at", "-updated_at")[:50])
    return success("Delivery history retrieved",
                   DeliveryHistorySerializer(qs, many=True).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated, IsRider])
def rider_incoming(request):
    """Orders on their way to becoming jobs. Read-only.

    Unlike the pool this never refuses: an offline rider, or one already
    carrying a delivery, can still see what is coming next -- that is the
    whole point of the screen. Nothing here can be acted on, so there is no
    eligibility rule to enforce.
    """
    orders = _svc.incoming_for(request.user)
    data = IncomingOrderSerializer(orders, many=True,
                                   context={"service": _svc}).data
    return success("Incoming orders retrieved", {"items": data})


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_pass_incoming(request, order_id):
    """Hide one upcoming order from THIS rider's incoming list.

    Does not affect any other rider, and does not stop the order entering
    the pool at approval -- a rider passing on the preview must not be able
    to make a delivery invisible to everyone.
    """
    try:
        _svc.dismiss(request.user, order_id)
    except ValueError as exc:
        return error(str(exc), status=404)
    return success("Order hidden from your incoming list")


# ── Onboarding ──────────────────────────────────────────────────────────

@api_view(["POST"])
@permission_classes([permissions.AllowAny])
def rider_register(request):
    """Create a rider account from the app.

    Riders can also be created by an admin; both paths land in the same
    place -- an account with role=rider and a draft application -- so
    there is one review flow rather than two.

    The account is NOT verified by this: it can log in and complete its
    application, nothing else. is_verified is set only by a reviewer.
    """
    from api.services.auth import UserRegistrationService
    from apps.accounts.models import Roles

    required = ("firstname", "lastname", "email", "password", "phone_number")
    missing = [f for f in required if not request.data.get(f)]
    if missing:
        return error("Please provide: %s." % ", ".join(missing), status=422)

    data = {f: request.data.get(f) for f in required}
    data["role"] = Roles.RIDER
    try:
        user = UserRegistrationService().register(data)
    except ValueError as exc:
        return error(str(exc), status=422)
    except Exception as exc:
        # Two riders submitting the same email at once get past the
        # existence check and collide at the database instead. The
        # customer endpoint already handles this the same way.
        text = str(exc).lower()
        if "unique" in text or "duplicate entry" in text:
            return error("An account with this email already exists.",
                         status=422)
        raise

    from api.services import rider_onboarding
    rider_onboarding.profile_for(user)

    # The account exists either way, so this is a 201 -- telling the app it
    # failed would send the rider back to sign up again, straight into
    # "an account with this email already exists". But if the code never
    # left, saying "check your email" strands them: the account cannot be
    # activated and they have nothing to retry with. Say which it was and
    # let the app point them at resend.
    delivered = getattr(user, "otp_delivered", True)
    return success(
        "Account created. Check your email for the code, then complete "
        "your application." if delivered else
        "Account created, but we could not send your code just now. "
        "Tap resend on the next screen.",
        {"user_id": user.id, "email": user.email,
         "otp_delivered": bool(delivered)}, status=201)


@api_view(["GET"])
@permission_classes([IsAuthenticated, IsRider])
def rider_onboarding_status(request):
    from api.services import rider_onboarding
    return success("Onboarding status",
                   rider_onboarding.status_payload(request.user))


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_onboarding_details(request):
    """Save the typed half of the application."""
    from api.services import rider_onboarding

    payload = {k: request.data.get(k) for k in (
        "vehicle_type", "plate_number", "vehicle_model", "licence_number",
        "licence_expiry", "address", "next_of_kin_name",
        "next_of_kin_phone", "state_id", "lga_id") if k in request.data}
    try:
        rider_onboarding.save_details(request.user, payload)
    except rider_onboarding.OnboardingError as exc:
        return error(str(exc), status=422)
    return success("Details saved",
                   rider_onboarding.status_payload(request.user))


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_onboarding_document(request):
    """Upload one credential. Multipart: kind=<licence|nin|photo|
    vehicle_papers>, file=<image>."""
    from api.services import rider_onboarding
    from api.utils import save_uploaded_file

    kind = request.data.get("kind")
    upload = request.FILES.get("file")
    if not kind or not upload:
        return error("kind and file are required.", status=422)
    try:
        key = save_uploaded_file(upload, "rider-documents")
        rider_onboarding.attach_document(request.user, kind, key)
    except rider_onboarding.OnboardingError as exc:
        return error(str(exc), status=422)
    return success("Document uploaded",
                   rider_onboarding.status_payload(request.user))


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_onboarding_document_remove(request, document_id):
    """Drop one file from a multi-file credential (vehicle papers)."""
    from api.services import rider_onboarding
    try:
        rider_onboarding.remove_document(request.user, document_id)
    except rider_onboarding.OnboardingError as exc:
        return error(str(exc), status=422)
    return success("Document removed",
                   rider_onboarding.status_payload(request.user))


@api_view(["POST"])
@permission_classes([IsAuthenticated, IsRider])
def rider_onboarding_submit(request):
    from api.services import rider_onboarding
    try:
        rider_onboarding.submit(request.user)
    except rider_onboarding.OnboardingError as exc:
        return error(str(exc), status=422)
    return success("Application submitted for review",
                   rider_onboarding.status_payload(request.user))
