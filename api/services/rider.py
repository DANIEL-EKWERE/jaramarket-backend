"""Rider dispatch: getting an approved order from the hub to the customer.

Deliberately NOT called "dispatch" -- MarketDispatchService already owns that
word for offering items to vendors at markets. This is the last leg only.

Shape is copied from the vendor offer pool rather than invented, because that
flow already solves the same problem in production: a shared pool several
people can see, with exactly one winner decided by the database. The rules
differ (one rider carries a whole consolidated order; a vendor takes single
items) but the concurrency mechanism is identical --
`select_for_update()` plus a status guard inside one transaction.
"""
import math
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Roles, User
from apps.orders.models import (Delivery, DeliveryEvent, Order,
                                RiderLocation, RiderOrderDismissal,
                                RiderProfile)

from ._base import _setting

# A fix older than this is not a live position. Used both to decide whether a
# rider is eligible for the pool and to label staleness on the dashboard.
DEFAULT_LOCATION_MAX_AGE_MINUTES = 10


def _location_max_age():
    try:
        return int(_setting("rider_location_max_age_minutes",
                            DEFAULT_LOCATION_MAX_AGE_MINUTES)
                   or DEFAULT_LOCATION_MAX_AGE_MINUTES)
    except (TypeError, ValueError):
        return DEFAULT_LOCATION_MAX_AGE_MINUTES


def haversine_km(lat1, lng1, lat2, lng2):
    """Straight-line distance. Used for ORDERING candidates only.

    Never presented to a rider as a travel time: a straight line across Uyo
    is not a road, and calling 2.1 km "6 minutes" when the bridge is the long
    way round is how you lose a rider's trust on their first job.
    """
    lat1, lng1, lat2, lng2 = (math.radians(float(v))
                              for v in (lat1, lng1, lat2, lng2))
    d_lat, d_lng = lat2 - lat1, lng2 - lng1
    a = (math.sin(d_lat / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin(d_lng / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(a))


class RiderDispatchService:

    # ── Rider state ─────────────────────────────────────────────────────

    def profile(self, user):
        """The rider's dispatch profile, created on first use.

        is_verified defaults to False, so a brand-new logistics account can
        sign in and see the app but cannot take work until someone approves
        them in the dashboard.
        """
        if user.role != Roles.RIDER:
            raise ValueError("This account is not a rider account.")
        profile, _ = RiderProfile.objects.get_or_create(user=user)
        return profile

    def set_online(self, user, online):
        profile = self.profile(user)
        if online and not profile.is_verified:
            raise ValueError(
                "Your rider account hasn't been verified yet. "
                "Please contact the logistics team.")
        profile.is_online = bool(online)
        profile.last_seen_at = timezone.now()
        profile.save(update_fields=["is_online", "last_seen_at", "updated_at"])
        return profile

    def update_location(self, user, latitude, longitude,
                        accuracy_meters=None, speed_kph=None):
        """Record where a rider is now, overwriting the previous fix."""
        profile = self.profile(user)
        active = self.active_delivery(user)
        location, _ = RiderLocation.objects.update_or_create(
            rider=user,
            defaults={
                "latitude": latitude, "longitude": longitude,
                "accuracy_meters": accuracy_meters, "speed_kph": speed_kph,
                "delivery": active, "recorded_at": timezone.now(),
            })
        profile.last_seen_at = timezone.now()
        profile.save(update_fields=["last_seen_at", "updated_at"])
        return location

    def active_delivery(self, user):
        """The one job a rider is currently carrying, if any."""
        return (Delivery.objects
                .filter(rider=user,
                        status__in=(Delivery.ASSIGNED, Delivery.IN_TRANSIT))
                .select_related("order", "order__user", "order__address")
                .first())

    def is_eligible(self, user):
        """(ok, reason) -- why a rider may not take work right now."""
        if user.role != Roles.RIDER:
            return False, "This account is not a rider account."
        if not user.is_active:
            return False, "This rider account is not active."
        profile = RiderProfile.objects.filter(user=user).first()
        if profile is None or not profile.is_verified:
            # Say where the application actually stands. "Not verified"
            # is the same words for "we have not looked yet" and "we said
            # no, here is why", and a rider can act on only one of them.
            status = getattr(profile, "onboarding_status", None)
            if status == RiderProfile.SUBMITTED:
                return False, ("Your application is under review. You can "
                               "take jobs once it is approved.")
            if status == RiderProfile.REJECTED:
                reason = (profile.rejection_reason or "").strip()
                return False, ("Your application was not approved%s"
                               % (": %s" % reason if reason else "."))
            if status == RiderProfile.SUSPENDED:
                return False, "Your account is suspended. Contact support."
            return False, ("Finish your application before you can take "
                           "jobs.")
        if not profile.is_online:
            return False, "You are offline. Go online to see available jobs."
        if self.active_delivery(user) is not None:
            return False, "Finish your current delivery first."
        return True, ""

    # ── The pool ────────────────────────────────────────────────────────

    def available_deliveries(self, user=None):
        """Jobs any eligible rider may take.

        A delivery is in the pool when the order has been admin-approved
        (goods are at the hub and vendors have been paid) and no rider holds
        it. Anything earlier is still being shopped for.
        """
        return (Delivery.objects
                .filter(status=Delivery.AVAILABLE, rider__isnull=True,
                        order__status="completed")
                .select_related("order", "order__address",
                                "order__address__state", "order__address__lga")
                .order_by("created_at"))

    # ── Heads-up: orders on their way to becoming jobs ──────────────────

    # Statuses an order passes through before admin approval puts it in the
    # pool. "delivered" means the vendors have dropped everything at the hub
    # and it is waiting on approval -- the closest to claimable without
    # being claimable.
    UPCOMING_STATUSES = ("pending", "processing", "delivered")

    # Padding on the vendor's own deadline before a rider is told the goods
    # will be ready. Vendors run late; promising a rider the earlier time
    # just has them standing at the hub.
    DEFAULT_ETA_BUFFER_MINUTES = 20

    @staticmethod
    def _eta_buffer_minutes():
        try:
            return int(_setting("rider_eta_buffer_minutes",
                                RiderDispatchService.DEFAULT_ETA_BUFFER_MINUTES)
                       or RiderDispatchService.DEFAULT_ETA_BUFFER_MINUTES)
        except (TypeError, ValueError):
            return RiderDispatchService.DEFAULT_ETA_BUFFER_MINUTES

    def incoming_for(self, user):
        """Orders a rider can watch coming, but not yet take.

        The point is lead time: a rider who can see an order being shopped
        for in Ewet Housing can start moving that way instead of learning
        about it only once it is approved.

        Nothing here is actionable, so it deliberately does NOT go through
        is_eligible() the way pool_for() does -- a rider who is offline or
        already carrying something should still be able to see what is
        coming next. The pool stays the only place a job can be taken.
        """
        dismissed = (RiderOrderDismissal.objects
                     .filter(rider=user).values_list("order_id", flat=True))
        return (Order.objects
                .filter(status__in=self.UPCOMING_STATUSES)
                .exclude(id__in=list(dismissed))
                # An order that already has a delivery row is in the pool or
                # beyond it; it belongs on the jobs list, not this one.
                .filter(delivery__isnull=True)
                .select_related("address", "address__state", "address__lga")
                .prefetch_related("items")
                .order_by("order_date"))

    def ready_estimate(self, order):
        """When the last vendor should have everything at the hub, padded.

        None while no vendor has accepted anything yet: before that there is
        no deadline to base a number on, and a made-up one is worse than
        showing the rider the time the order was placed and letting them
        judge. The LAST deadline is the one that matters -- the order is only
        ready when every item has arrived.
        """
        deadlines = [item.delivery_deadline for item in order.items.all()
                     if item.delivery_deadline]
        if not deadlines:
            return None
        return max(deadlines) + timedelta(minutes=self._eta_buffer_minutes())

    def dismiss(self, user, order_id):
        """Hide one upcoming order from this rider's list.

        Idempotent: tapping Pass twice is not an error. Restricted to
        upcoming orders so a rider cannot use it to hide a job they are
        actually carrying.
        """
        order = Order.objects.filter(
            id=order_id, status__in=self.UPCOMING_STATUSES).first()
        if not order:
            raise ValueError("That order is no longer upcoming.")
        RiderOrderDismissal.objects.get_or_create(rider=user, order=order)
        return order

    def pool_for(self, user):
        """The pool as this rider should see it, nearest first.

        Ordered by straight-line distance when we have a recent fix for them,
        otherwise oldest-first so nothing sits unclaimed indefinitely.
        """
        ok, reason = self.is_eligible(user)
        if not ok:
            raise ValueError(reason)

        deliveries = list(self.available_deliveries(user))
        location = RiderLocation.objects.filter(rider=user).first()
        cutoff = timezone.now() - timedelta(minutes=_location_max_age())
        if location and location.recorded_at and location.recorded_at >= cutoff:
            def distance(delivery):
                address = delivery.order.address
                lat = getattr(address, "latitude", None)
                lng = getattr(address, "longitude", None)
                if lat is None or lng is None:
                    # Unknown destination sorts last rather than first.
                    return float("inf")
                return haversine_km(location.latitude, location.longitude,
                                    lat, lng)
            for delivery in deliveries:
                delivery.distance_km = round(distance(delivery), 1) \
                    if distance(delivery) != float("inf") else None
            deliveries.sort(key=lambda d: distance(d))
        return deliveries

    # ── Taking and losing a job ─────────────────────────────────────────

    @transaction.atomic
    def accept(self, user, delivery_id):
        """Claim a job from the pool. Exactly one rider can win.

        select_for_update() makes the second caller wait for the first to
        commit, and the status check then fails for them -- so the race is
        settled by the database rather than by whoever's request arrived
        first. Same mechanism as OrderService.decide() for vendors.
        """
        ok, reason = self.is_eligible(user)
        if not ok:
            raise ValueError(reason)

        delivery = (Delivery.objects.select_for_update()
                    .filter(id=delivery_id).first())
        if not delivery:
            raise ValueError("Delivery not found.")
        if delivery.rider_id is not None or delivery.status != Delivery.AVAILABLE:
            raise ValueError("Another rider has already taken this delivery.")

        delivery.rider = user
        delivery.status = Delivery.ASSIGNED
        delivery.assigned_at = timezone.now()
        delivery.assigned_by = None          # self-serve, not directed
        delivery.save(update_fields=["rider", "status", "assigned_at",
                                     "assigned_by", "updated_at"])
        self._record(delivery, "rider_accepted", rider=user, performed_by=user)
        self._notify_rider_assigned(delivery)
        return delivery

    @transaction.atomic
    def revoke(self, manager, delivery_id, reason=None):
        """Take a job back off a rider and return it to the pool."""
        delivery = (Delivery.objects.select_for_update()
                    .filter(id=delivery_id).first())
        if not delivery:
            raise ValueError("Delivery not found.")
        if delivery.status == Delivery.DELIVERED:
            raise ValueError("This delivery is already completed.")

        previous = delivery.rider
        delivery.rider = None
        delivery.status = Delivery.AVAILABLE
        delivery.assigned_at = None
        delivery.assigned_by = None
        delivery.reassignment_count += 1
        delivery.save(update_fields=["rider", "status", "assigned_at",
                                     "assigned_by", "reassignment_count",
                                     "updated_at"])
        self._record(delivery, "assignment_revoked", rider=previous,
                     performed_by=manager, reason=reason)
        if previous:
            self._push(previous, "Delivery reassigned",
                       f"Order {delivery.order.reference} has been taken off "
                       f"your list by the logistics team.",
                       {"type": "delivery_revoked",
                        "delivery_id": str(delivery.id)})
        return delivery

    # ── Progress ────────────────────────────────────────────────────────

    @transaction.atomic
    def confirm_pickup(self, user, delivery_id):
        """Rider has the goods and is leaving the hub.

        Delegates the order-level consequences to OrderService.dispatch_
        delivery so the customer notification and the order status stay in
        one place rather than being duplicated here.
        """
        delivery = self._own_delivery(user, delivery_id)
        if delivery.status == Delivery.IN_TRANSIT:
            return delivery
        if delivery.status != Delivery.ASSIGNED:
            raise ValueError("This delivery is not ready to be picked up.")

        from .order import OrderService
        delivery = OrderService().dispatch_delivery(user, delivery.order_id)
        self._record(delivery, "picked_up", rider=user, performed_by=user)
        return delivery

    @transaction.atomic
    def confirm_delivery(self, user, delivery_id, code=None):
        """Rider has handed the goods over.

        This closes the RIDER's job. It deliberately does not mark the order
        received -- that is the customer's own confirmation (mark_received),
        and collapsing the two would let a rider close an order the customer
        never got.
        """
        delivery = self._own_delivery(user, delivery_id)
        if delivery.status == Delivery.DELIVERED:
            return delivery
        if delivery.status != Delivery.IN_TRANSIT:
            raise ValueError("Confirm pickup before completing the delivery.")

        if delivery.delivery_code:
            if not code or str(code).strip() != delivery.delivery_code:
                raise ValueError(
                    "That code doesn't match. Ask the customer to read out "
                    "the code from their order screen.")

        delivery.status = Delivery.DELIVERED
        delivery.delivered_at = timezone.now()
        delivery.save(update_fields=["status", "delivered_at", "updated_at"])
        self._record(delivery, "delivered", rider=user, performed_by=user)

        # Tracking stops with the job; keep the last fix but unlink it.
        RiderLocation.objects.filter(rider=user).update(delivery=None)
        return delivery

    @transaction.atomic
    def report_failure(self, user, delivery_id, reason):
        """Rider could not complete the drop (nobody home, bad address)."""
        delivery = self._own_delivery(user, delivery_id)
        if delivery.status == Delivery.DELIVERED:
            raise ValueError("This delivery is already completed.")
        if not (reason or "").strip():
            raise ValueError("Please say what went wrong.")

        delivery.status = Delivery.FAILED
        delivery.failure_reason = str(reason).strip()[:255]
        delivery.save(update_fields=["status", "failure_reason", "updated_at"])
        self._record(delivery, "delivery_failed", rider=user,
                     performed_by=user, reason=delivery.failure_reason)
        return delivery

    # ── Proof of delivery ───────────────────────────────────────────────

    def issue_code(self, delivery):
        """Short numeric code the customer reads out to the rider.

        Generated when the job enters the pool so it is visible on the
        customer's order screen before anyone sets off.
        """
        if not delivery.delivery_code:
            delivery.delivery_code = f"{secrets.randbelow(10000):04d}"
            delivery.save(update_fields=["delivery_code", "updated_at"])
        return delivery.delivery_code

    # ── Internals ───────────────────────────────────────────────────────

    @staticmethod
    def is_manager(user):
        """Someone who may act on a delivery they are not carrying.

        RIDER is deliberately outside ADMIN_ROLES, so this is simply the
        admin test -- but it is spelled out because an earlier version used
        LOGISTICS for both roles, and that let every rider move every other
        rider's job.
        """
        return user.role in Roles.ADMIN_ROLES and user.role != Roles.RIDER

    def _own_delivery(self, user, delivery_id):
        delivery = (Delivery.objects.select_for_update()
                    .filter(id=delivery_id).first())
        if not delivery:
            raise ValueError("Delivery not found.")
        # A manager acting on a rider's behalf is legitimate; another rider
        # is not, and must not be able to move someone else's job along.
        if delivery.rider_id != user.id and not self.is_manager(user):
            raise ValueError("This delivery is not assigned to you.")
        return delivery

    def _record(self, delivery, event_type, rider=None, performed_by=None,
                reason=None):
        return DeliveryEvent.objects.create(
            delivery=delivery, event_type=event_type, rider=rider,
            performed_by=performed_by, reason=reason)

    def _push(self, user, title, message, data):
        from ..notifications import notify
        try:
            notify(user, "DeliveryNotification",
                   {"title": title, "message": message, **data},
                   channels=("database", "fcm"))
        except Exception:
            import logging
            logging.getLogger(__name__).exception(
                "Could not notify rider %s about %s", user.id, data)

    def _notify_rider_assigned(self, delivery):
        if not delivery.rider:
            return
        self._push(delivery.rider, "Delivery accepted",
                   f"Order {delivery.order.reference} is yours. "
                   f"Collect it from the hub.",
                   {"type": "delivery_assigned",
                    "delivery_id": str(delivery.id),
                    "order_id": str(delivery.order_id)})
