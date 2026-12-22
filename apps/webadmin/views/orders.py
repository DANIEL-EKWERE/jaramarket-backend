"""Admin-wide order management -- not in the original plan/mirror set
(OrderService.all() is user-scoped, for the customer-facing API), but the
PHP admin has a full Orders controller (index/show/updateStatus/destroy)
that was missed in the initial port. Reuses OrderService.cancel_order() /
mark_completed() for the actions so business rules aren't duplicated."""
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from api.services import OrderService
from apps.accounts.models import Roles, User
from apps.orders.models import Order, OrderItem
from ..decorators import perm_required
from ..scoping import ensure_in_scope, scope
from ..templatetags.webadmin_extras import (item_badge_class,
                                            order_badge_class, status_label)

_svc = OrderService()


@perm_required("view_orders")
def orders_list_view(request):
    qs = (Order.objects.select_related("user")
          .prefetch_related("items__market").order_by("-created_at"))
    qs = scope(qs, request, "address__state_id")
    if request.GET.get("status"):
        qs = qs.filter(status=request.GET["status"])
    if request.GET.get("search"):
        s = request.GET["search"]
        qs = qs.filter(reference__icontains=s)
    if request.GET.get("market_id"):
        qs = qs.filter(items__market_id=request.GET["market_id"]).distinct()
    if request.GET.get("shopping_type"):
        qs = qs.filter(shopping_type=request.GET["shopping_type"])
    paginator = Paginator(qs, request.GET.get("per_page", 20))
    page = paginator.get_page(request.GET.get("page"))
    # Items are routed to markets individually, so an order can span several
    # (or none yet, while it's still awaiting dispatch).
    for order in page:
        items = list(order.items.all())
        order.routed_markets = sorted({i.market.name for i in items if i.market_id})
        order.unrouted_count = sum(1 for i in items if i.ingredient_id and not i.market_id)
    from apps.vendors.models import Market
    return render(request, "webadmin/orders/list.html", {
        "page": page,
        "markets": Market.objects.filter(is_active=True).order_by("name")})


@perm_required("view_orders")
def order_detail_view(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related("user", "address", "address__lga", "address__state"),
        id=order_id)
    ensure_in_scope(request, order.address.state_id if order.address_id else None)
    items = list(order.items.select_related("product", "ingredient", "vendor", "market").all())
    # Offer counts make a stuck item legible: routed to a market but with no
    # pending offers means no eligible vendor there ever got it.
    from apps.orders.models import MarketOfferResponse
    for item in items:
        offers = MarketOfferResponse.objects.filter(attempt__order_item=item)
        item.total_offers = offers.count()
        item.pending_offers = offers.filter(decision="pending", attempt__status="offered").count()
    can_manage = request.user.has_perm_slug("manage_orders")
    from api.services.order import UNCOMPLETABLE_STATUSES
    is_qa_or_admin = request.user.role in Roles.ADMIN_ROLES or request.user.role == Roles.QA
    # Approval pays vendors out, so only offer it while the order is actually
    # still awaiting approval.
    can_complete = is_qa_or_admin and order.status not in UNCOMPLETABLE_STATUSES
    return render(request, "webadmin/orders/detail.html", {
        "order": order, "items": items, "can_manage": can_manage, "can_complete": can_complete})


# ── Logistics ────────────────────────────────────────────────────────────────
# The last leg. Items are consolidated once admin approval pays the vendors
# out, so one in-house rider carries the whole order; the customer's own
# "received" confirmation closes it.

@perm_required("view_orders")
def logistics_queue_view(request):
    from apps.accounts.models import User
    from apps.orders.models import Delivery

    qs = (Order.objects.filter(status__in=("completed", "in_transit"))
          .select_related("user", "address", "address__lga", "address__state",
                          "delivery", "delivery__rider")
          .order_by("status", "-created_at"))
    qs = scope(qs, request, "address__state_id")
    if request.GET.get("state") == "unassigned":
        qs = qs.filter(Q(delivery__isnull=True) | Q(delivery__rider__isnull=True))
    elif request.GET.get("state") == "in_transit":
        qs = qs.filter(status="in_transit")

    paginator = Paginator(qs, request.GET.get("per_page", 20))
    page = paginator.get_page(request.GET.get("page"))
    for order in page:
        order.delivery_row = getattr(order, "delivery", None)
    return render(request, "webadmin/orders/logistics.html", {
        "page": page,
        "riders": User.objects.filter(role=Roles.RIDER, is_active=True).order_by("firstname"),
        "awaiting": scope(Order.objects.filter(status="completed"), request, "address__state_id").count(),
        "in_transit": scope(Order.objects.filter(status="in_transit"), request, "address__state_id").count(),
    })


@require_POST
@perm_required("manage_orders")
def order_assign_rider_view(request, order_id):
    try:
        delivery = _svc.assign_rider(request.user, order_id,
                                     request.POST.get("rider_id"),
                                     note=request.POST.get("note") or None)
        messages.success(request, f"Assigned to {delivery.rider}.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect(request.POST.get("next") or "webadmin:logistics_queue")


@require_POST
@perm_required("manage_orders")
def order_dispatch_view(request, order_id):
    try:
        _svc.dispatch_delivery(request.user, order_id)
        messages.success(request, "Order dispatched — customer notified it's on the way.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect(request.POST.get("next") or "webadmin:logistics_queue")


@require_POST
@perm_required("manage_orders")
def order_mark_received_view(request, order_id):
    """Admin override for the customer's final confirmation -- otherwise an
    order that has been approved and shipped stays open indefinitely if the
    customer never taps 'received' in the app."""
    order = get_object_or_404(Order, id=order_id)
    try:
        _svc.mark_received(request.user, order.id)
        messages.success(request, f"Order #{order.reference} marked as received.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect("webadmin:order_detail", order_id=order.id)


@require_POST
@perm_required("manage_orders")
def order_cancel_view(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    try:
        _svc.cancel_order(order)
        messages.success(request, f"Order #{order.reference} cancelled and refunded.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect("webadmin:order_detail", order_id=order_id)


@require_POST
def order_complete_view(request, order_id):
    if not (request.user.role in Roles.ADMIN_ROLES or request.user.role == Roles.QA):
        messages.error(request, "QA or admin access required.")
        return redirect("webadmin:order_detail", order_id=order_id)
    try:
        _svc.mark_completed(request.user, order_id)
        messages.success(request, "Order marked as completed.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect("webadmin:order_detail", order_id=order_id)


@perm_required("view_orders")
def orders_status_feed_view(request):
    """Current status of specific orders (and optionally their items), as JSON.

    The orders screen polls this every few seconds. It answers only for the
    ids the page is actually showing rather than returning everything,
    because the alternative -- reloading the page on a timer -- throws away
    the admin's filters, scroll position and half-typed form fields every few
    seconds, which makes the screen unusable precisely when it is busiest.

    Goes through the same perm_required and scope() as the page itself: a
    state representative must not be able to read another state's orders just
    because the request arrives as JSON.
    """
    def _ids(name, limit=400):
        raw = (request.GET.get(name) or "").split(",")
        seen = []
        for part in raw:
            part = part.strip()
            if part.isdigit():
                value = int(part)
                if value not in seen:
                    seen.append(value)
        return seen[:limit]

    order_ids = _ids("ids")
    item_ids = _ids("item_ids")

    orders = {}
    if order_ids:
        qs = Order.objects.filter(id__in=order_ids)
        qs = scope(qs, request, "address__state_id")
        for order in qs.only("id", "status"):
            orders[str(order.id)] = {
                "status": order.status,
                "label": status_label(order.status),
                "badge": order_badge_class(order.status),
            }

    items = {}
    if item_ids:
        iqs = OrderItem.objects.filter(id__in=item_ids)
        iqs = scope(iqs, request, "order__address__state_id")
        for item in iqs.only("id", "status"):
            items[str(item.id)] = {
                "status": item.status,
                "label": status_label(item.status),
                "badge": item_badge_class(item.status),
            }

    return JsonResponse({"orders": orders, "items": items})


@perm_required("view_orders")
def orders_manual_queue_view(request):
    """Order items every nearby market's vendors declined/timed out on (or
    that had no eligible vendor at all) — flagged by MarketDispatchService
    (re_assigned=True) for a human to assign directly."""
    qs = (OrderItem.objects
          .filter(re_assigned=True, vendor__isnull=True)
          .select_related("ingredient", "product", "order__user")
          .order_by("-created_at"))
    qs = scope(qs, request, "order__address__state_id")
    paginator = Paginator(qs, request.GET.get("per_page", 20))
    page = paginator.get_page(request.GET.get("page"))

    from apps.accounts.models import User
    vendors_by_category = {}
    for item in page:
        item.display_name = item.ingredient.name if item.ingredient_id else (
            item.product.name if item.product_id else "—")
        cat_id = item.ingredient.category_id if item.ingredient_id else None
        if cat_id and cat_id not in vendors_by_category:
            vendors_by_category[cat_id] = list(
                User.objects.filter(role=Roles.VENDOR, is_active=True, categories__id=cat_id)
                .distinct().order_by("firstname"))
        item.candidate_vendors = vendors_by_category.get(cat_id, [])

    return render(request, "webadmin/orders/manual_queue.html", {"page": page})


@require_POST
@perm_required("manage_orders")
def order_item_manual_assign_view(request, item_id):
    vendor_id = request.POST.get("vendor_id")
    if not vendor_id:
        messages.error(request, "Select a vendor to assign.")
        return redirect("webadmin:orders_manual_queue")
    try:
        _svc.decide(request.user, item_id, {"status": "accepted", "vendor_id": vendor_id})
        messages.success(request, "Order item assigned successfully.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect("webadmin:orders_manual_queue")


# ── Rider dispatch desk ─────────────────────────────────────────────────────
# Three views the logistics manager runs the day from: who is carrying what,
# where they are, and what has gone wrong. Riders themselves never reach any
# of this -- RIDER is outside ADMIN_ROLES and holds no permission slugs.

def _rider_svc():
    from api.services.rider import RiderDispatchService
    return RiderDispatchService()


@perm_required("view_logistics")
def logistics_active_view(request):
    """Every delivery currently in someone's hands."""
    from apps.orders.models import Delivery

    qs = (Delivery.objects
          .filter(status__in=(Delivery.ASSIGNED, Delivery.IN_TRANSIT))
          .select_related("order", "order__user", "order__address",
                          "order__address__lga", "order__address__state",
                          "rider", "rider__location")
          .order_by("assigned_at"))
    qs = scope(qs, request, "order__address__state_id")

    now = timezone.now()
    rows = []
    for delivery in qs:
        location = getattr(delivery.rider, "location", None) if delivery.rider else None
        stale_minutes = None
        if location and location.recorded_at:
            stale_minutes = int((now - location.recorded_at).total_seconds() // 60)
        rows.append({
            "delivery": delivery,
            "location": location,
            # How old the last fix is. Shown explicitly so nobody mistakes a
            # three-hour-old position for where the rider is now.
            "stale_minutes": stale_minutes,
            "carrying_minutes": (
                int((now - delivery.assigned_at).total_seconds() // 60)
                if delivery.assigned_at else None),
        })

    return render(request, "webadmin/orders/logistics_active.html", {
        "rows": rows,
        "riders": User.objects.filter(role=Roles.RIDER, is_active=True)
                              .order_by("firstname"),
    })


@perm_required("view_logistics")
def logistics_map_view(request):
    # Tile sources come from settings so a blocked provider can be swapped
    # without a code change. See MAP_TILE_* in jaraman/settings.py.
    return render(request, "webadmin/orders/logistics_map.html", {
        "tile_url": settings.MAP_TILE_URL,
        "tile_attribution": settings.MAP_TILE_ATTRIBUTION,
        "tile_fallback_url": settings.MAP_TILE_FALLBACK_URL,
        "tile_fallback_attribution": settings.MAP_TILE_FALLBACK_ATTRIBUTION,
        "tile_max_zoom": settings.MAP_TILE_MAX_ZOOM,
        "tile_max_native_zoom": settings.MAP_TILE_MAX_NATIVE_ZOOM,
    })


@perm_required("view_logistics")
def rider_positions_feed(request):
    """Rider positions as JSON, polled by the live map.

    Only riders who are online or carrying something are returned: plotting
    an off-duty rider's last known position would be both useless and an
    unreasonable thing to do to them.
    """
    from django.http import JsonResponse
    from apps.orders.models import Delivery, RiderProfile

    now = timezone.now()
    profiles = (RiderProfile.objects
                .filter(user__is_active=True)
                .select_related("user", "user__location"))

    active = {d.rider_id: d for d in Delivery.objects
              .filter(status__in=(Delivery.ASSIGNED, Delivery.IN_TRANSIT),
                      rider__isnull=False)
              .select_related("order")}

    out = []
    for profile in profiles:
        delivery = active.get(profile.user_id)
        if not profile.is_online and delivery is None:
            continue
        location = getattr(profile.user, "location", None)
        if location is None:
            continue
        age = (int((now - location.recorded_at).total_seconds())
               if location.recorded_at else None)
        if delivery is None:
            state = "available"
        elif delivery.status == Delivery.IN_TRANSIT:
            state = "delivering"
        else:
            state = "collecting"
        out.append({
            "rider_id": profile.user_id,
            "name": profile.user.name or profile.user.email,
            "phone": profile.user.phone_number,
            "vehicle": profile.vehicle_type,
            "state": state,
            "latitude": float(location.latitude),
            "longitude": float(location.longitude),
            "age_seconds": age,
            "reference": delivery.order.reference if delivery else None,
            "delivery_id": delivery.id if delivery else None,
        })
    return JsonResponse({"riders": out,
                         "generated_at": now.isoformat()})


@perm_required("view_logistics")
def logistics_exceptions_view(request):
    """Everything that needs a human.

    Deliberately one screen rather than alerts scattered across the app: a
    dispatch desk needs a single place that answers "is anything wrong?".
    """
    from datetime import timedelta
    from apps.orders.models import Delivery, DeliveryEvent

    now = timezone.now()
    unclaimed_after = int(request.GET.get("unclaimed_minutes", 20))

    pool = scope(Delivery.objects.filter(status=Delivery.AVAILABLE),
                 request, "order__address__state_id")
    unclaimed = [d for d in pool.select_related("order", "order__address",
                                                "order__address__lga")
                 if d.created_at
                 and (now - d.created_at) > timedelta(minutes=unclaimed_after)]

    failed = scope(
        Delivery.objects.filter(status=Delivery.FAILED),
        request, "order__address__state_id").select_related(
            "order", "rider").order_by("-updated_at")[:25]

    # A rider carrying something whose position has gone quiet.
    stale = []
    carrying = scope(
        Delivery.objects.filter(status__in=(Delivery.ASSIGNED,
                                            Delivery.IN_TRANSIT),
                                rider__isnull=False),
        request, "order__address__state_id").select_related(
            "order", "rider", "rider__location")
    for delivery in carrying:
        location = getattr(delivery.rider, "location", None)
        minutes = None
        if location and location.recorded_at:
            minutes = int((now - location.recorded_at).total_seconds() // 60)
        if minutes is None or minutes > 15:
            stale.append({"delivery": delivery, "minutes": minutes})

    reassigned = (DeliveryEvent.objects
                  .filter(event_type__in=("assignment_revoked",
                                          "delivery_failed"))
                  .select_related("delivery", "delivery__order", "rider",
                                  "performed_by")
                  .order_by("-created_at")[:25])

    return render(request, "webadmin/orders/logistics_exceptions.html", {
        "unclaimed": unclaimed,
        "unclaimed_after": unclaimed_after,
        "failed": failed,
        "stale": stale,
        "reassigned": reassigned,
        "riders": User.objects.filter(role=Roles.RIDER, is_active=True)
                              .order_by("firstname"),
    })


@require_POST
@perm_required("manage_orders")
def delivery_revoke_view(request, delivery_id):
    try:
        _rider_svc().revoke(request.user, delivery_id,
                            reason=request.POST.get("reason") or None)
        messages.success(request, "Taken off the rider and returned to the pool.")
    except ValueError as e:
        messages.error(request, str(e))
    return redirect(request.POST.get("next") or "webadmin:logistics_active")


@require_POST
@perm_required("manage_riders")
def rider_verify_view(request, user_id):
    """Approve a rider so they may go online and take work."""
    from apps.orders.models import RiderProfile

    rider = get_object_or_404(User, id=user_id, role=Roles.RIDER)
    ensure_in_scope(request, _rider_state_id(rider.id))
    profile, _ = RiderProfile.objects.get_or_create(user=rider)
    profile.is_verified = request.POST.get("verified") == "1"
    profile.save(update_fields=["is_verified", "updated_at"])
    messages.success(
        request,
        f"{rider.name} {'verified' if profile.is_verified else 'unverified'}.")
    return redirect(request.POST.get("next") or "webadmin:logistics_riders")


@perm_required("view_logistics")
def logistics_riders_view(request):
    """The rider roster: who exists, who is verified, who is working."""
    from apps.orders.models import Delivery, RiderProfile

    riders = (User.objects.filter(role=Roles.RIDER)
              .select_related("rider_profile", "location")
              .order_by("firstname"))
    riders = scope(riders, request, "state_id")

    active = {d.rider_id: d for d in
              Delivery.objects.filter(status__in=(Delivery.ASSIGNED,
                                                  Delivery.IN_TRANSIT))}
    rows = []
    for rider in riders:
        profile = getattr(rider, "rider_profile", None)
        if profile is None:
            profile = RiderProfile.objects.create(user=rider)
        rows.append({
            "rider": rider,
            "profile": profile,
            "active": active.get(rider.id),
            "completed": Delivery.objects.filter(
                rider=rider, status=Delivery.DELIVERED).count(),
        })
    return render(request, "webadmin/orders/logistics_riders.html",
                  {"rows": rows})


# ── Rider onboarding review ─────────────────────────────────────────────

def _rider_state_id(rider_id):
    """The state a rider applied from, or None if they never set one.

    None fails the scope check for a state rep, which is the behaviour we
    want: an application with no state is not theirs to decide.
    """
    from apps.orders.models import RiderProfile

    return (RiderProfile.objects.filter(user_id=rider_id)
            .values_list("state_id", flat=True).first())


@perm_required("manage_riders")
def rider_applications_view(request):
    """Applications waiting on a human.

    Separate from the rider roster: the roster answers "who is working",
    this answers "who is asking to". Mixing them buries a new application
    among people already on the road.
    """
    from apps.orders.models import RiderDocument, RiderProfile

    wanted = request.GET.get("status") or RiderProfile.SUBMITTED
    # A state rep is a State Admin for their own patch only, so they see
    # applications from their state and nowhere else.
    visible = scope(RiderProfile.objects.all(), request, "state_id")
    profiles = (visible
                .select_related("user", "state", "lga", "reviewed_by")
                .order_by("submitted_at", "id"))
    if wanted != "all":
        profiles = profiles.filter(onboarding_status=wanted)

    documents = {}
    for doc in RiderDocument.objects.filter(
            rider_id__in=[p.user_id for p in profiles]):
        documents.setdefault(doc.rider_id, []).append(doc)

    rows = []
    for profile in profiles:
        docs = documents.get(profile.user_id, [])
        rows.append({
            "profile": profile,
            "documents": docs,
            "approved_count": sum(1 for d in docs
                                  if d.status == RiderDocument.APPROVED),
            # Counted against the files actually uploaded, not the four
            # kinds: vehicle papers can be several sheets, so "5 of 4
            # approved" was reachable and read like a bug.
            "required_count": max(len(docs),
                                  len(RiderDocument.REQUIRED_KINDS)),
        })

    # Counts built here rather than in the template: Django cannot index a
    # dict by a loop variable, and the workarounds for it are worse than
    # just shaping the data properly.
    tabs = [{"value": value, "label": label.title(),
             "count": visible.filter(onboarding_status=value).count(),
             "active": wanted == value}
            for value, label in RiderProfile.ONBOARDING_CHOICES]
    return render(request, "webadmin/orders/rider_applications.html", {
        "rows": rows, "status": wanted, "tabs": tabs,
        "media_base": getattr(settings, "MEDIA_BASE_URL", ""),
    })


@require_POST
@perm_required("manage_riders")
def rider_document_review_view(request, document_id):
    from api.services import rider_onboarding
    from apps.orders.models import RiderDocument, RiderProfile

    ensure_in_scope(request, _rider_state_id(
        get_object_or_404(RiderDocument, id=document_id).rider_id))

    try:
        document = rider_onboarding.review_document(
            request.user, document_id,
            approve=request.POST.get("approve") == "1",
            reason=request.POST.get("reason"))
    except rider_onboarding.OnboardingError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "%s marked %s." % (
            document.get_kind_display(), document.status))
    return redirect(request.POST.get("next")
                    or "webadmin:rider_applications")


@require_POST
@perm_required("manage_riders")
def rider_application_decide_view(request, user_id):
    from api.services import rider_onboarding

    rider = get_object_or_404(User, id=user_id, role=Roles.RIDER)
    ensure_in_scope(request, _rider_state_id(rider.id))
    try:
        profile = rider_onboarding.decide(
            request.user, rider,
            approve=request.POST.get("approve") == "1",
            reason=request.POST.get("reason"))
    except rider_onboarding.OnboardingError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "%s %s." % (
            rider.name, profile.onboarding_status))
    return redirect(request.POST.get("next")
                    or "webadmin:rider_applications")
