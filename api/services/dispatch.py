"""Closest-market order dispatch.

Routes each OrderItem to whichever Market is nearest the buyer's delivery
address and actually has a vendor able to fulfil it, broadcasts the offer to
every eligible vendor stationed there, and escalates outward to the next
market when nobody accepts (timeout, explicit decline by everyone, or no
vendor available at all). Falls back to the manual-assignment queue once
every market has been tried.
"""
import math
from datetime import datetime, timedelta

from django.utils import timezone

from apps.accounts.models import Roles, User
from apps.orders.models import MarketOfferResponse, OrderItemMarketAttempt
from apps.vendors.models import Market
from ._base import _setting


def _dispatch_cutoff_time():
    # 18:00 -- markets have closed, so an order taken after this can't be
    # shopped until they reopen. Override with the order_dispatch_cutoff_time
    # setting.
    return datetime.strptime(_setting("order_dispatch_cutoff_time", "18:00") or "18:00", "%H:%M").time()


def _dispatch_resume_time():
    # 08:00 -- when markets reopen and deferred orders start being shopped.
    # Override with the order_dispatch_resume_time setting.
    return datetime.strptime(_setting("order_dispatch_resume_time", "08:00") or "08:00", "%H:%M").time()


# Why an order missed the dispatch window. The two cases need opposite
# wording: "we've closed for the day" at 6:44am describes an overnight wait
# when the real wait is about an hour, and reads as though the customer did
# something wrong by ordering early.
BEFORE_OPEN = "before_open"
AFTER_CLOSE = "after_close"


def deferral_reason(now=None):
    """None when `now` is inside the dispatch window, otherwise which side
    of it we fell on.

    Separate from next_dispatch_time() because the *time* a deferred order
    resumes does not say which side it came from: 06:44 and 23:30 can both
    resume at 08:00, one of them today and one tomorrow.
    """
    now = now or timezone.localtime(timezone.now())
    cutoff, resume = _dispatch_cutoff_time(), _dispatch_resume_time()
    if resume <= now.time() < cutoff:
        return None
    return BEFORE_OPEN if now.time() < resume else AFTER_CLOSE


def next_dispatch_time(now=None):
    """None if `now` falls inside the dispatch window (dispatch immediately);
    otherwise the next datetime dispatch resumes at (defer until then) --
    orders placed at/after the cutoff (18:00 by default) wait until the
    resume time (08:00 by default) the same or next day."""
    now = now or timezone.localtime(timezone.now())
    cutoff, resume = _dispatch_cutoff_time(), _dispatch_resume_time()
    if resume <= now.time() < cutoff:
        return None
    resume_dt = now.replace(hour=resume.hour, minute=resume.minute, second=0, microsecond=0)
    return resume_dt if now.time() < resume else resume_dt + timedelta(days=1)


def _coverage_threshold():
    return float(_setting("market_coverage_threshold", 0.8) or 0.8)


def _offer_timeout_minutes():
    return int(_setting("market_offer_timeout_minutes", 30) or 30)


def _delivery_timeout_minutes():
    return int(_setting("vendor_delivery_timeout_minutes", 20) or 20)


def replace_window_minutes():
    """How long a customer has to replace an unsourceable item before it is
    dropped and refunded automatically."""
    return int(_setting("unavailable_replace_window_minutes", 15) or 15)


def haversine_km(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = (math.radians(float(v)) for v in (lat1, lng1, lat2, lng2))
    d_lat, d_lng = lat2 - lat1, lng2 - lng1
    a = math.sin(d_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lng / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


class MarketDispatchService:
    def rank_markets(self, latitude, longitude, exclude_ids=()):
        """Active markets nearest -> farthest from (latitude, longitude)."""
        markets = Market.objects.filter(is_active=True).exclude(id__in=exclude_ids)
        return sorted(markets, key=lambda m: haversine_km(latitude, longitude, m.latitude, m.longitude))

    def eligible_vendors(self, market, category_id):
        # An uncategorised ingredient can't be matched to a vendor by
        # category. Guard explicitly: `categories__id=None` would compile to
        # `category_id IS NULL` over a LEFT JOIN and wrongly match vendors
        # who hold no categories at all.
        if category_id is None:
            return User.objects.none()
        return User.objects.filter(
            role=Roles.VENDOR, is_active=True,
            vendor_profile__market=market, vendor_profile__is_active=True,
            categories__id=category_id,
        ).distinct()

    def __init__(self):
        # Resolution recurses (group phase -> leftovers -> per item), and each
        # branch can strand items. Collect them across the whole run so the
        # customer gets ONE "items unavailable" push per order instead of one
        # per item.
        self._batch_depth = 0
        self._pending_unavailable = []

    def resolve(self, items, address):
        """Assign each item in `items` (an iterable of OrderItem, all with an
        ingredient set) to the closest market that can fulfil it. Items a
        market can't cover recurse into their own independent resolution."""
        self._batch_depth += 1
        try:
            self._resolve(items, address)
        finally:
            self._batch_depth -= 1
            if self._batch_depth == 0:
                self._flush_unavailable()

    def _resolve(self, items, address):
        items = [i for i in items if i.ingredient_id]
        if not items:
            return
        markets = self.rank_markets(address.latitude, address.longitude)
        if not markets:
            self._send_to_manual_queue(items)
            return

        if len(items) > 1:
            threshold = _coverage_threshold()
            for market in markets:
                covered = [i for i in items
                           if self.eligible_vendors(market, i.ingredient.category_id).exists()]
                if covered and len(covered) / len(items) >= threshold:
                    for item in covered:
                        self.offer_to_market(item, market)
                    leftover = [i for i in items if i not in covered]
                    if leftover:
                        self.resolve(leftover, address)
                    return
            # No market clears the group threshold — resolve each item on its own.
            for item in items:
                self.resolve([item], address)
            return

        # Single item: nearest market with at least one eligible vendor.
        item = items[0]
        for market in markets:
            if self.eligible_vendors(market, item.ingredient.category_id).exists():
                self.offer_to_market(item, market)
                return
        self._send_to_manual_queue(items)

    def offer_to_market(self, item, market, exclude_vendor_ids=()):
        from api.notifications import order_item_offer_notification

        eligible = list(self.eligible_vendors(market, item.ingredient.category_id)
                        .exclude(id__in=exclude_vendor_ids))
        attempt = OrderItemMarketAttempt.objects.create(order_item=item, market=market, status="offered")
        MarketOfferResponse.objects.bulk_create(
            [MarketOfferResponse(attempt=attempt, vendor=v) for v in eligible]
        )
        item.market = market
        item.status = "offered"
        item.offer_expires_at = timezone.now() + timedelta(minutes=_offer_timeout_minutes())
        item.re_assigned = False
        item.save(update_fields=["market", "status", "offer_expires_at", "re_assigned"])
        for vendor in eligible:
            order_item_offer_notification(vendor, item, market)
        return attempt

    def escalate(self, item, reason):
        """reason: 'timeout' | 'all_declined' | 'no_vendor'"""
        attempt = item.market_attempts.filter(status="offered").order_by("-offered_at").first()
        if attempt:
            attempt.status = f"escalated_{reason}"
            attempt.resolved_at = timezone.now()
            attempt.save(update_fields=["status", "resolved_at"])

        if not item.ingredient_id or not item.order or not item.order.address:
            self._send_to_manual_queue([item])
            return

        tried_ids = list(item.market_attempts.values_list("market_id", flat=True))
        address = item.order.address
        for market in self.rank_markets(address.latitude, address.longitude, exclude_ids=tried_ids):
            if self.eligible_vendors(market, item.ingredient.category_id).exists():
                self.offer_to_market(item, market)
                return
        self._send_to_manual_queue([item])

    def reopen_after_delivery_timeout(self, item):
        """A vendor accepted but didn't mark the item delivered within the
        delivery window -- pull it back from them and put it in front of
        other vendors again: same market first (excluding the vendor who
        missed it), escalating outward only if nobody else is there."""
        from apps.orders.models import OrderItemLog

        failed_vendor_id = item.vendor_id
        if failed_vendor_id:
            OrderItemLog.objects.create(order_item=item, vendor_id=failed_vendor_id,
                                        status="delivery_timeout", changed_at=timezone.now())
        item.vendor_id = None
        item.vendor_at = None
        item.delivery_deadline = None

        market = item.market
        if market and item.ingredient_id and self.eligible_vendors(
                market, item.ingredient.category_id).exclude(id=failed_vendor_id).exists():
            item.save(update_fields=["vendor_id", "vendor_at", "delivery_deadline"])
            exclude = {failed_vendor_id} if failed_vendor_id else ()
            self.offer_to_market(item, market, exclude_vendor_ids=exclude)
            return

        item.status = "pending"
        item.save(update_fields=["vendor_id", "vendor_at", "delivery_deadline", "status"])
        self.escalate(item, "delivery_timeout")

    def _send_to_manual_queue(self, items):
        """No market could fulfil these. They stay in the admin's manual
        queue (re_assigned=True), but are also flagged `unavailable` so the
        customer is told and offered a replacement instead of the order
        silently hanging with their money already taken."""
        deadline = timezone.now() + timedelta(minutes=replace_window_minutes())
        for item in items:
            already_flagged = item.status == "unavailable"
            item.re_assigned = True
            item.status = "unavailable"
            # Only start the clock on a NEW failure -- a re-sweep must not
            # keep pushing the deadline out and leave the item open forever.
            if not already_flagged or item.replace_deadline is None:
                item.replace_deadline = deadline
            item.save(update_fields=["re_assigned", "status", "replace_deadline"])
            # Only a NEW failure is worth telling the customer about --
            # re-running dispatch shouldn't re-notify.
            if not already_flagged and item.order_id and item.order.user_id:
                self._pending_unavailable.append(item)
        if self._batch_depth == 0:
            # Reached outside a resolve() run (escalation, delivery timeout):
            # nothing is going to flush this later, so send it now.
            self._flush_unavailable()

    def _flush_unavailable(self):
        """Send one notification per affected order, then clear the batch."""
        from api.notifications import order_items_unavailable_notification

        pending, self._pending_unavailable = self._pending_unavailable, []
        if not pending:
            return
        by_order = {}
        for item in pending:
            by_order.setdefault(item.order_id, []).append(item)
        for order_items in by_order.values():
            order = order_items[0].order
            try:
                order_items_unavailable_notification(order.user, order, order_items)
            except Exception:  # notification must never break dispatch
                import logging
                logging.getLogger(__name__).exception(
                    "Failed to send unavailable-items notification for order %s",
                    order.id)
