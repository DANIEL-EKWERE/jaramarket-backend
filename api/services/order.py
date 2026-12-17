"""Order service and transaction ledger."""
import secrets
import string
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.accounts.models import Roles, User
from apps.catalogue.models import Ingredient, IngredientProduct, Product
from apps.customers.models import Address
from apps.finance.models import Commission, DeliveryFee, ServiceFeeTier, TransactionLog, Wallet
from apps.orders.models import MarketOfferResponse, Order, OrderItem, OrderItemLog
from apps.support.models import Setting
from ._base import ORDER_TYPE, USER_TYPE, _d, _setting


# Statuses at or past admin approval. Vendors have already been paid at this
# point, so mark_completed must never run again from any of them -- doing so
# would credit every vendor a second time.
PAID_OUT_STATUSES = ("completed", "in_transit", "received")
UNCOMPLETABLE_STATUSES = PAID_OUT_STATUSES + ("cancelled",)


def get_commission(amount, total):
    """Return {'percentage', 'commission'} for a line `amount` within `total`."""
    amount = _d(amount)
    total = _d(total)
    min_order = _d(_setting("minimum_order_amount", 0))
    if total <= min_order:
        return {"percentage": Decimal("0"), "commission": Decimal("0")}

    lowest = Commission.objects.order_by("min_amount").first()
    if lowest and amount < lowest.min_amount:
        pct = _d(lowest.percentage)
        fee = (amount * pct / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
        return {"percentage": pct, "commission": fee}

    band = (Commission.objects
            .filter(min_amount__lte=amount)
            .filter(models_q_max(amount))
            .order_by("-min_amount").first())
    pct = _d(band.percentage) if band else Decimal("0")
    fee = (amount * pct / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return {"percentage": pct, "commission": fee}


def models_q_max(amount):
    return Q(max_amount__isnull=True) | Q(max_amount__gte=amount)


def calculate_service_fee(subtotal):
    """Return the order-level service fee for a given subtotal, per the
    tiered bands configured in ServiceFeeTier. Each tier applies when
    min_amount < subtotal <= max_amount (max_amount null = no upper bound),
    so the lower tier owns its own boundary (e.g. exactly ₦10,000 still
    gets the flat-fee tier below it, not the percentage tier above it)."""
    subtotal = _d(subtotal)
    if subtotal <= 0:
        return Decimal("0")
    tier = (ServiceFeeTier.objects
            .filter(min_amount__lt=subtotal)
            .filter(Q(max_amount__isnull=True) | Q(max_amount__gte=subtotal))
            .order_by("-min_amount").first())
    if not tier:
        return Decimal("0")
    if tier.fee_type == ServiceFeeTier.FLAT:
        return _d(tier.value)
    return (subtotal * _d(tier.value) / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)


def resolve_delivery_fee(state_id=None, lga_id=None):
    """Return the delivery fee for a customer location, most specific first:
    an LGA-specific row wins over its state-wide row, and when nothing
    matches the `delivery_fee_default` setting applies so checkout never
    breaks on an unconfigured location."""
    if lga_id:
        row = DeliveryFee.objects.filter(lga_id=lga_id).first()
        if row:
            return _d(row.fee)
    if state_id:
        row = DeliveryFee.objects.filter(state_id=state_id, lga__isnull=True).first()
        if row:
            return _d(row.fee)
    return _d(_setting("delivery_fee_default", 2000))


def _get_wallet(user_id):
    """Fetch a user's wallet, tolerating pre-existing duplicate rows (some
    accounts have more than one Wallet row with no DB-level uniqueness
    constraint ever enforced, e.g. from race conditions or the legacy data
    import) -- get_or_create() would crash with MultipleObjectsReturned in
    that case. Picks the oldest row deterministically rather than erroring;
    it does not merge/delete the other duplicate rows' balances."""
    wallet = Wallet.objects.filter(user_id=user_id).order_by("id").first()
    if wallet is None:
        wallet = Wallet.objects.create(user_id=user_id, balance=0)
    return wallet


class TransactionLogService:
    @staticmethod
    def _ref():
        return "TXN-" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(14))

    @classmethod
    @transaction.atomic
    def debit(cls, account_owner_id, account_owner_type, amount, owner_id=None,
              owner_type=None, currency="NGN", comment=None):
        amount = _d(amount)
        wallet = _get_wallet(account_owner_id)
        old = _d(wallet.balance)
        new = old - amount
        wallet.balance = new
        wallet.save(update_fields=["balance"])
        return TransactionLog.objects.create(
            account_owner_id=account_owner_id, account_owner_type=account_owner_type,
            owner_id=owner_id, owner_type=owner_type,
            amount=float(amount) * TransactionLog.SMALLEST_CURRENCY_UNIT,
            transaction_type="debit", reference=cls._ref(),
            old_balance=float(old), new_balance=float(new),
            wallet=wallet, currency=currency, comment=comment,
            is_refund=False, has_refund=False)

    @classmethod
    @transaction.atomic
    def credit(cls, account_owner_id, account_owner_type, amount, owner_id=None,
               owner_type=None, currency="NGN", comment=None):
        amount = _d(amount)
        wallet = _get_wallet(account_owner_id)
        old = _d(wallet.balance)
        new = old + amount
        wallet.balance = new
        wallet.save(update_fields=["balance"])
        return TransactionLog.objects.create(
            account_owner_id=account_owner_id, account_owner_type=account_owner_type,
            owner_id=owner_id, owner_type=owner_type,
            amount=float(amount) * TransactionLog.SMALLEST_CURRENCY_UNIT,
            transaction_type="credit", reference=cls._ref(),
            old_balance=float(old), new_balance=float(new),
            wallet=wallet, currency=currency, comment=comment,
            is_refund=True, has_refund=False)


class OrderService:
    def all(self, user):
        return Order.objects.filter(user=user).order_by("-created_at")

    def get_order_by_id(self, user, order_id):
        return Order.objects.filter(user=user, id=order_id).first()

    def _recipe_lines(self, product, ordered_quantity):
        """Yield (link, unit_price, quantity) for one product line.

        Both the subtotal and the saved OrderItems go through here so they
        can never drift apart. A recipe row's cost is its per-recipe price
        override when set (that's what the admin edits, and what the
        product's own price is the sum of), otherwise the ingredient's
        price times the recipe quantity -- and the whole recipe scales by
        how many of the dish were actually ordered.
        """
        ordered_quantity = int(ordered_quantity or 1) or 1
        for link in IngredientProduct.objects.filter(product=product).select_related("ingredient"):
            recipe_quantity = _d(link.quantity or 1)
            if link.price is not None and recipe_quantity:
                unit_price = (_d(link.price) / recipe_quantity).quantize(
                    Decimal("0.01"), ROUND_HALF_UP)
            else:
                unit_price = _d(link.ingredient.price)
            yield link, unit_price, recipe_quantity * ordered_quantity

    @staticmethod
    def _clean_remarks(raw):
        """The customer's note, or None. Older apps sent the placeholder
        "This is a sample order" when the customer wrote nothing, and vendors
        then read it as an instruction."""
        note = (raw or "").strip()
        if not note or note.lower() == "this is a sample order":
            return None
        return note

    @staticmethod
    def _is_corporate(pd):
        return str(pd.get("shopping_type") or "").lower() == "corporate"

    @staticmethod
    def _lowest_valid_price(ingredient, address):
        """The least a customer may pay per unit of an ingredient in a food.

        The app prices ingredients for the location the customer is browsing,
        which can differ from the delivery address, so this is the lowest of
        the delivery location's price, the base price and any discounted
        price -- enough to stop a tampered client underpaying without
        rejecting an honest order priced for another area.
        """
        loc = ingredient.get_price_for_location(
            lga_id=getattr(address, "lga_id", None),
            state_id=getattr(address, "state_id", None))
        candidates = [_d(loc["price"]), _d(ingredient.price)]
        for dp in (loc.get("discounted_price"), ingredient.discounted_price):
            if dp:
                candidates.append(_d(dp))
        return min(c for c in candidates if c > 0) if any(c > 0 for c in candidates) \
            else Decimal("0")

    def _product_lines(self, product, pd, address=None):
        """Yield (ingredient, unit, unit_price, quantity, shopping_type) for one
        ordered product.

        The order is charged what the customer's cart shows: the app sends
        each ingredient line it priced (`pd["ingredients"]`, with the
        quantities and any custom prices the customer chose), and each line
        is checked -- the ingredient must be in the recipe and the price may
        not go below the server's own price (`_lowest_valid_price`), or below
        the admin's `corporate_min_price` setting for corporate shopping.

        Older clients that send no lines are charged the recipe at server
        prices (_recipe_lines), as before.
        """
        corporate = self._is_corporate(pd)
        shopping_type = "corporate" if corporate else "individual"
        if not pd.get("ingredients"):
            for link, unit_price, quantity in self._recipe_lines(product, pd.get("quantity")):
                yield link.ingredient, link.unit, unit_price, quantity, shopping_type
            return

        links = {link.ingredient_id: link for link in
                 IngredientProduct.objects.filter(product=product).select_related("ingredient")}
        corporate_min = _d(_setting("corporate_min_price", 0)) if corporate else Decimal("0")
        for line in pd["ingredients"]:
            link = links.get(int(line.get("ingredient_id") or 0))
            if not link:
                raise ValueError(
                    f"Ingredient {line.get('ingredient_id')} is not part of {product.name}.")
            if line.get("price") is None:
                raise ValueError(f"A price is required for {link.ingredient.name}.")
            price = _d(line["price"])
            floor = max(self._lowest_valid_price(link.ingredient, address), corporate_min)
            if price <= 0 or price < floor:
                label = "Corporate price" if corporate else "Price"
                raise ValueError(
                    f"{label} for {link.ingredient.name} must be at least "
                    f"₦{max(floor, Decimal('0.01')):,.2f}. Please refresh your cart.")
            quantity = int(line.get("quantity") or 1)
            if quantity < 1:
                raise ValueError("Quantity must be at least 1.")
            yield link.ingredient, link.unit, price, _d(quantity), shopping_type

    def _calculate_subtotal(self, data, address=None):
        """Independently resolve the order's subtotal server-side, mirroring
        how _save_food/_save_ingredients price each line item, so the
        service fee is computed against the real order value rather than
        whatever the client claims."""
        subtotal = Decimal("0")
        for ing in data.get("ingredients", []):
            model = Ingredient.objects.filter(id=ing["ingredient_id"]).first()
            if not model:
                raise ValueError(f"Ingredient {ing['ingredient_id']} not found")
            price = _d(ing.get("price") if ing.get("price") is not None else model.price)
            subtotal += price * _d(ing["quantity"])
        for pd in data.get("products", []):
            product = Product.objects.filter(id=pd["product_id"]).first()
            if not product:
                raise ValueError(f"Product {pd['product_id']} not found")
            for _ing, _unit, unit_price, quantity, _type in \
                    self._product_lines(product, pd, address):
                subtotal += unit_price * quantity
        return subtotal

    @staticmethod
    def _resolve_order_date(raw):
        """When the order was actually placed.

        The app sends a date with no time ("2026-11-18"), which Django reads
        as midnight -- so every order looked like it was placed at 00:00, and
        under a +01:00 timezone that stores as 23:00 the PREVIOUS day. The
        wall-clock moment the request arrives is the truth, so a value with
        no time of day is ignored rather than trusted. A full timestamp is
        still honoured (and made timezone-aware) for scheduled orders.
        """
        now = timezone.now()
        if not raw:
            return now
        if isinstance(raw, datetime):
            parsed = raw
        else:
            text = str(raw).strip()
            # Date-only: no time was given, so there is nothing to honour.
            if len(text) <= 10:
                return now
            parsed = parse_datetime(text)
            if parsed is None:
                return now
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
        return parsed

    @transaction.atomic
    def create_order(self, user, data, audio_file=None):
        # The delivery address is resolved first because the delivery fee is
        # derived from it -- the client's shipping_fee is display-only and is
        # never trusted for what the customer is actually charged.
        address = None
        if data.get("address_id"):
            address = Address.objects.filter(id=data["address_id"], user=user).first()
            if not address:
                raise ValueError("Invalid delivery address")
        if not address or address.latitude is None or address.longitude is None:
            raise ValueError("A delivery address with a location is required to place an order.")

        # We can only take money for an order we can actually deliver. The
        # demand is logged by the caller, not here: this raise aborts the
        # surrounding transaction, which would take the log row with it.
        from apps.geo.services import (LocationNotServiced, catalogue_access,
                                       enforcement_enabled,
                                       unavailable_message)

        # Judged on the DELIVERY address, with the same function that decides
        # whether the catalogue is visible. Browsing is gated on where the
        # customer is SHOPPING from; an order is gated on where it is going.
        # Those are different places the moment someone changes the delivery
        # address at checkout, which is exactly how an order reached a city
        # we do not operate in: the storefront said yes about one location
        # while the order was for another.
        #
        # Using catalogue_access here rather than the bare is_serviced()
        # allowlist also keeps the two answers identical, so "I could see
        # the items" and "I could order them" can never disagree again.
        if enforcement_enabled() and not address.lga_id:
            # A state-wide service area covers every LGA in that state, so an
            # address with no LGA slips through it regardless of where it
            # actually is. We cannot price or route that, let alone promise
            # delivery.
            raise LocationNotServiced(
                "Please pick the local government area for this address so "
                "we can confirm we deliver there.",
                state_id=address.state_id, lga_id=None,
                city=address.contact_address)

        access = catalogue_access(
            state_id=address.state_id, lga_id=address.lga_id,
            latitude=address.latitude, longitude=address.longitude)
        if not access["visible"]:
            raise LocationNotServiced(
                access.get("message") or unavailable_message(
                    address.state.name if address.state_id else None,
                    address.lga.name if address.lga_id else None),
                state_id=address.state_id, lga_id=address.lga_id,
                city=address.contact_address)

        subtotal = self._calculate_subtotal(data, address)
        shipping_fee = resolve_delivery_fee(address.state_id, address.lga_id)
        vat = _d(data.get("vat", 0))
        service_charge = calculate_service_fee(subtotal)
        total = subtotal + shipping_fee + vat + service_charge

        wallet = _get_wallet(user.id)
        if _d(wallet.balance) < total:
            raise ValueError("Insufficient wallet balance.")

        audio_url = None
        if audio_file:
            from api.utils import save_uploaded_file
            audio_url = save_uploaded_file(audio_file, "orders")

        order = Order.objects.create(
            order_date=self._resolve_order_date(data.get("order_date")),
            reference=self._reference(), user=user, address=address,
            delivery_type=data.get("delivery_type", "standard"),
            shipping_fee=shipping_fee,
            service_charge=service_charge,
            vat=vat, total=total,
            remarks=self._clean_remarks(data.get("remarks")),
            meal_prep=data.get("meal_prep"),
            audio=audio_url,
            # Derived from the products, not the client's top-level flag, so
            # it always matches how the lines were actually priced.
            shopping_type=("corporate" if any(self._is_corporate(pd)
                                              for pd in data.get("products", []))
                           else "individual"),
            status="pending")

        TransactionLogService.debit(user.id, USER_TYPE, total, order.id, ORDER_TYPE,
                                    "NGN", f"Payment for Order #{order.reference}")

        self._save_food(data, order, user)
        self._save_ingredients(data, order, user)

        from ..notifications import (_order_label, wallet_notification,
                                     order_placed_notification)
        wallet = Wallet.objects.filter(user=user).first()
        # The comment becomes the push body, so name the food rather than the
        # reference. The reference still rides along as the second argument
        # and stays on the ledger entry for support to search by.
        wallet_notification(user, "debit", total, wallet.balance if wallet else 0,
                            order.reference, f"Payment for {_order_label(order)}")

        # Whether the order is paused has to be settled BEFORE the customer is
        # told it was placed -- otherwise they get "placed successfully" and
        # then watch nothing happen until morning with no explanation.
        from .dispatch import MarketDispatchService, next_dispatch_time
        dispatch_at = next_dispatch_time()
        if dispatch_at is not None:
            order.scheduled_dispatch_at = dispatch_at
            order.save(update_fields=["scheduled_dispatch_at"])

        order_placed_notification(user, order)

        # Route each item to the closest market that can fulfil it, and offer
        # it to the eligible vendors stationed there -- unless the order landed
        # outside the dispatch window (08:00-18:00 by default), in which
        # case it waits. The real values are the order_dispatch_resume_time
        # and order_dispatch_cutoff_time settings, not these numbers.
        if dispatch_at is None:
            MarketDispatchService().resolve(list(order.items.filter(ingredient__isnull=False)), address)
        return order

    def _get_bonuses(self, price, quantity, order, user):
        item_total = _d(price) * _d(quantity)
        commission = get_commission(item_total, order.total)["commission"]
        referral_commission = Decimal("0")
        referral_id = None
        if user.referrer_id:
            prev = Order.objects.filter(user=user).exclude(id=order.id).count()
            is_first = prev == 0
            pct = _d(_setting("first_order_bonus", 0) if is_first
                     else _setting("repeat_order_bonus", 0))
            referral_commission = (commission * pct / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
            referral_id = user.referrer_id
        return {"item_total": item_total, "commission": commission,
                "referral_commission": referral_commission, "referral_id": referral_id}

    def _save_ingredients(self, data, order, user):
        for ing in data.get("ingredients", []):
            model = Ingredient.objects.filter(id=ing["ingredient_id"]).first()
            if not model:
                raise ValueError(f"Ingredient {ing['ingredient_id']} not found")
            price = _d(ing.get("price") if ing.get("price") is not None else model.price)
            b = self._get_bonuses(price, ing["quantity"], order, user)
            OrderItem.objects.create(
                order=order, ingredient=model, quantity=ing["quantity"], price=price,
                unit=ing.get("unit"), amount=b["item_total"], commision=b["commission"],
                vendor_amount=b["item_total"] - b["commission"],
                referral=b["referral_commission"], referral_user_id=b["referral_id"],
                status="pending")

    def _save_food(self, data, order, user):
        for pd in data.get("products", []):
            product = Product.objects.filter(id=pd["product_id"]).first()
            if not product:
                raise ValueError(f"Product {pd['product_id']} not found")
            for ingredient, unit, unit_price, quantity, shopping_type in \
                    self._product_lines(product, pd, order.address):
                b = self._get_bonuses(unit_price, quantity, order, user)
                OrderItem.objects.create(
                    order=order, product=product, ingredient=ingredient,
                    quantity=int(quantity), price=unit_price, unit=unit,
                    amount=b["item_total"], commision=b["commission"],
                    vendor_amount=b["item_total"] - b["commission"],
                    referral=b["referral_commission"], referral_user_id=b["referral_id"],
                    shopping_type=shopping_type, status="pending")

    def replacement_options(self, user, item_id, limit=40):
        """Ingredients that could actually replace an unavailable item.

        Only offers ones a vendor near the delivery address can genuinely
        supply -- otherwise the customer would just pick another dead end.
        """
        from .dispatch import MarketDispatchService

        item = self._owned_item(user, item_id)
        order = item.order
        address = order.address
        if not address or address.latitude is None:
            return item, []

        dispatcher = MarketDispatchService()
        markets = dispatcher.rank_markets(address.latitude, address.longitude)
        # Which categories can be served near this customer at all?
        servable = set()
        for market in markets:
            for cat_id in User.objects.filter(
                    role=Roles.VENDOR, is_active=True,
                    vendor_profile__market=market, vendor_profile__is_active=True,
            ).values_list("categories__id", flat=True):
                if cat_id:
                    servable.add(cat_id)
        if not servable:
            return item, []

        qs = (Ingredient.objects.filter(is_active=True, category_id__in=servable)
              .exclude(id=item.ingredient_id)
              .select_related("category").order_by("name"))
        # Respect the same location suspensions the catalogue honours.
        qs = qs.exclude(state_suspensions__state_id=address.state_id) if address.state_id else qs
        qs = qs.exclude(lga_suspensions__lga_id=address.lga_id) if address.lga_id else qs
        return item, list(qs[:limit])

    @transaction.atomic
    def replace_item(self, user, item_id, ingredient_id, quantity=None):
        """Swap an unavailable item for one the customer picked, settle the
        price difference against their wallet, and put it back through
        dispatch. The order total moves with it so the books stay straight."""
        from .dispatch import MarketDispatchService

        from .dispatch import replace_window_minutes

        item = self._owned_item(user, item_id)
        if item.status != "unavailable":
            raise ValueError("Only an unavailable item can be replaced.")
        # The automatic sweep never drops an order's last item, so for that
        # item the deadline closes nothing -- let the customer still replace
        # it rather than leave them with no way forward.
        if (item.replace_deadline and timezone.now() > item.replace_deadline
                and not self._is_last_live_item(item)):
            raise ValueError(
                f"The {replace_window_minutes()}-minute window to replace this "
                f"item has passed — it is being removed and refunded instead.")

        replacement = Ingredient.objects.filter(id=ingredient_id, is_active=True).first()
        if not replacement:
            raise ValueError("Replacement ingredient not found.")
        if replacement.id == item.ingredient_id:
            raise ValueError("Pick a different ingredient.")

        order = item.order
        qty = int(quantity or item.quantity or 1)
        if qty < 1:
            raise ValueError("Quantity must be at least 1.")

        old_amount = _d(item.amount)
        new_price = _d(replacement.price)
        new_amount = new_price * _d(qty)
        difference = new_amount - old_amount

        # Settle the difference before committing the swap.
        if difference > 0:
            wallet = _get_wallet(user.id)
            if _d(wallet.balance) < difference:
                raise ValueError(
                    f"Insufficient wallet balance — you need ₦{difference:.2f} more "
                    f"for this replacement.")
            TransactionLogService.debit(
                user.id, USER_TYPE, difference, order.id, ORDER_TYPE, "NGN",
                f"Replacement top-up for Order #{order.reference}")
        elif difference < 0:
            TransactionLogService.credit(
                user.id, USER_TYPE, -difference, order.id, ORDER_TYPE, "NGN",
                f"Replacement refund for Order #{order.reference}")

        b = self._get_bonuses(new_price, qty, order, user)
        item.ingredient = replacement
        item.quantity = qty
        item.price = new_price
        item.unit = replacement.unit
        item.amount = b["item_total"]
        item.commision = b["commission"]
        item.vendor_amount = b["item_total"] - b["commission"]
        item.referral = b["referral_commission"]
        item.referral_user_id = b["referral_id"]
        item.status = "pending"
        item.re_assigned = False
        item.market = None
        item.replace_deadline = None   # the swap succeeded; no clock to run
        item.save()

        order.total = _d(order.total) + difference
        order.save(update_fields=["total"])

        # Give the replacement a real shot at a vendor straight away.
        if order.address and order.address.latitude is not None:
            MarketDispatchService().resolve([item], order.address)
        item.refresh_from_db()
        return item, difference

    @staticmethod
    def _is_last_live_item(item):
        return not item.order.items.exclude(id=item.id).exclude(status="cancelled").exists()

    @transaction.atomic
    def forgo_item(self, user, item_id):
        """Customer-initiated drop of an unavailable item.

        Dropping the last item would leave an empty order, so in that case
        the whole order is cancelled and fully refunded instead. Refusing
        (as this used to) left the customer stuck: the item couldn't be
        replaced after its window, couldn't be dropped, and the automatic
        sweep skips last items -- nothing could ever close the order.
        """
        item = self._owned_item(user, item_id)
        if item.status != "unavailable":
            raise ValueError("Only an unavailable item can be dropped.")
        if self._is_last_live_item(item) and self.can_cancel(item.order):
            refund = _d(item.order.total)
            order = self.cancel_order(item.order)
            item.refresh_from_db()
            return item, refund, order
        return self.drop_item(item, automatic=False)

    @transaction.atomic
    def drop_item(self, item, automatic=False):
        """Remove an unavailable item from its order and refund it.

        The refund is the line amount PLUS any service-fee difference: the fee
        is banded on the subtotal, so removing a line can drop the order into a
        cheaper band and the customer shouldn't keep paying the old one. The
        shipping fee is untouched -- it's still one delivery to one address.

        `automatic` marks the timeout sweep, which needs different wording:
        the customer didn't choose this, so the notification has to explain
        why it happened rather than confirm something they did.
        """
        order = item.order
        user = order.user
        siblings = [i for i in order.items.exclude(id=item.id)
                    if i.status != "cancelled"]
        if not siblings:
            raise ValueError(
                "This is the only item left — cancel the whole order instead.")

        old_service_charge = _d(order.service_charge)
        new_subtotal = sum((_d(i.amount) for i in siblings), Decimal("0"))
        new_service_charge = calculate_service_fee(new_subtotal)
        # Guard against a mis-seeded tier table refunding a fee increase.
        fee_refund = max(old_service_charge - new_service_charge, Decimal("0"))
        refund = _d(item.amount) + fee_refund

        if refund > 0:
            TransactionLogService.credit(
                user.id, USER_TYPE, refund, order.id, ORDER_TYPE, "NGN",
                f"Refund for dropped item in Order #{order.reference}")

        item.status = "cancelled"
        item.market = None
        item.vendor = None
        item.re_assigned = False
        item.replace_deadline = None
        item.save(update_fields=["status", "market", "vendor", "re_assigned",
                                 "replace_deadline"])

        order.service_charge = new_service_charge
        order.total = (new_subtotal + _d(order.shipping_fee) + _d(order.vat)
                       + new_service_charge)
        order.save(update_fields=["service_charge", "total"])

        from ..notifications import order_item_forgone_notification
        try:
            order_item_forgone_notification(order.user, order, item, refund,
                                            automatic=automatic)
        except Exception:  # a notification must never undo a refund
            import logging
            logging.getLogger(__name__).exception(
                "Item %s dropped but the customer was not notified", item.id)

        order.refresh_from_db()
        item.refresh_from_db()
        return item, refund, order

    def _owned_item(self, user, item_id):
        item = OrderItem.objects.select_related("order", "ingredient", "product").filter(id=item_id).first()
        if not item:
            raise ValueError("Order item not found")
        if item.order.user_id != user.id and user.role not in Roles.ADMIN_ROLES:
            raise ValueError("This item is not yours.")
        return item

    def _logistics_order(self, user, order_id, allowed_statuses):
        order = Order.objects.filter(id=order_id).first()
        if not order:
            raise ValueError("Order not found")
        # A manager runs the dispatch desk; the rider actually carrying the
        # order may also move it along, but only their OWN order. Riders are
        # outside ADMIN_ROLES by design, so without this the rider app could
        # not confirm its own pickup.
        if user.role not in Roles.ADMIN_ROLES:
            carrying = getattr(order, "delivery", None)
            if not (user.role == Roles.RIDER and carrying
                    and carrying.rider_id == user.id):
                raise ValueError("Logistics or admin access required.")
        if order.status not in allowed_statuses:
            raise ValueError(
                f"Order #{order.reference} is '{order.status}' — it must be "
                f"admin-approved before it can be handled by logistics.")
        return order

    @transaction.atomic
    def assign_rider(self, user, order_id, rider_id, note=None):
        """Hand an approved order to an in-house rider. Items are already
        consolidated at this point, so it's one rider for the whole order."""
        from apps.orders.models import Delivery

        order = self._logistics_order(user, order_id, ("completed", "in_transit"))
        rider = User.objects.filter(id=rider_id, is_active=True).first()
        if not rider:
            raise ValueError("Rider not found.")
        if rider.role != Roles.RIDER:
            raise ValueError("That user is not a rider.")

        delivery, _ = Delivery.objects.get_or_create(order=order)
        if delivery.status == Delivery.DELIVERED:
            raise ValueError("This delivery is already completed.")
        delivery.rider = rider
        delivery.assigned_at = timezone.now()
        if delivery.status != Delivery.IN_TRANSIT:
            delivery.status = Delivery.ASSIGNED
        if note:
            delivery.note = note
        delivery.save()
        return delivery

    @transaction.atomic
    def dispatch_delivery(self, user, order_id):
        """Rider has the goods and is on the way -- this is what actually
        puts the order in the customer's 'Logistics' stage."""
        from apps.orders.models import Delivery

        order = self._logistics_order(user, order_id, ("completed",))
        delivery = Delivery.objects.filter(order=order).first()
        if not delivery or not delivery.rider_id:
            raise ValueError("Assign a rider before dispatching.")
        if delivery.status == Delivery.DELIVERED:
            raise ValueError("This delivery is already completed.")

        delivery.status = Delivery.IN_TRANSIT
        delivery.dispatched_at = timezone.now()
        delivery.save(update_fields=["status", "dispatched_at", "updated_at"])
        order.status = "in_transit"
        order.save(update_fields=["status"])

        from ..notifications import order_status_notification
        order_status_notification(order.user, order, "in_transit")
        return delivery

    @transaction.atomic
    def mark_received(self, user, order_id):
        """Customer-facing final step. Admin approval (mark_completed) is what
        pays the vendors out and hands the order to logistics; this is the
        customer confirming the goods actually reached them, which closes
        the order for good."""
        order = Order.objects.filter(id=order_id).first()
        if not order:
            raise ValueError("Order not found")
        if order.user_id != user.id and user.role not in Roles.ADMIN_ROLES:
            raise ValueError("This order is not yours.")
        if order.status == "received":
            raise ValueError("This order is already marked as received.")
        if order.status not in ("completed", "in_transit"):
            raise ValueError(
                "This order is not out for delivery yet — it can only be "
                "marked received after admin approval.")

        order.status = "received"
        order.save(update_fields=["status"])

        # Close the delivery leg too, so riders' records stay accurate.
        from apps.orders.models import Delivery
        delivery = Delivery.objects.filter(order=order).first()
        if delivery and delivery.status != Delivery.DELIVERED:
            delivery.status = Delivery.DELIVERED
            delivery.delivered_at = timezone.now()
            delivery.save(update_fields=["status", "delivered_at", "updated_at"])
        from ..notifications import order_status_notification
        order_status_notification(order.user, order, "received")
        return order

    @staticmethod
    def can_cancel(order):
        """A customer may cancel until any vendor takes any item.

        The order's own status stays "pending" until EVERY item is accepted,
        so it can't answer this on its own -- the items have to be checked.
        """
        if order.status != "pending":
            return False
        # "unavailable" items are waiting on the customer, not a vendor.
        return not order.items.exclude(
            status__in=("pending", "offered", "unavailable", "cancelled")) \
            .exists() and not order.items.filter(vendor__isnull=False) \
            .exclude(status="cancelled").exists()

    @transaction.atomic
    def cancel_order(self, order):
        # Lock the order and its items: decide() locks the item it accepts,
        # so a vendor accepting at this same moment either lands first (and
        # the check below refuses) or finds the item cancelled.
        order = Order.objects.select_for_update().get(id=order.id)
        list(order.items.select_for_update())
        if not self.can_cancel(order):
            raise ValueError(
                "A vendor has already started on this order, so it can no "
                "longer be cancelled.")

        # Pull the live offers so no vendor can accept a cancelled item, and
        # stop a deferred order from being dispatched later.
        from apps.orders.models import OrderItemMarketAttempt
        OrderItemMarketAttempt.objects.filter(
            order_item__order=order, status="offered",
        ).update(status="withdrawn", resolved_at=timezone.now())
        order.items.exclude(status="cancelled").update(status="cancelled", market=None)

        # order.total already excludes any item dropped and refunded earlier.
        TransactionLogService.credit(order.user_id, USER_TYPE, order.total, order.id,
                                     ORDER_TYPE, "NGN", f"Refund from Order #{order.reference}")
        order.status = "cancelled"
        order.scheduled_dispatch_at = None
        order.save(update_fields=["status", "scheduled_dispatch_at"])
        from ..notifications import (_order_label, order_status_notification,
                                     wallet_notification)
        from apps.finance.models import Wallet as _Wallet
        wallet = _Wallet.objects.filter(user_id=order.user_id).first()
        wallet_notification(order.user, "credit", order.total,
                            wallet.balance if wallet else 0,
                            order.reference,
                            f"Refund for your cancelled {_order_label(order).removeprefix('your ')}")
        order_status_notification(order.user, order, "cancelled")
        return order

    def _reference(self):
        return "ORD-" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(12))

    # ── Vendor ──
    def available_orders(self, vendor):
        qs = OrderItem.objects.select_related("ingredient", "product", "order__user", "market")
        if vendor.role == Roles.ADMIN:
            return qs.filter(status__in=["pending", "offered"]).order_by("-created_at")
        # Only items currently offered to this vendor's market, where this
        # vendor hasn't already responded — first to accept wins.
        offered_item_ids = MarketOfferResponse.objects.filter(
            vendor=vendor, decision="pending", attempt__status="offered"
        ).values_list("attempt__order_item_id", flat=True)
        qs = qs.filter(status="offered", id__in=offered_item_ids)
        return qs.order_by("-created_at")

    def my_orders(self, vendor):
        qs = OrderItem.objects.select_related("ingredient", "product", "order__user", "market")
        if vendor.role == Roles.ADMIN:
            qs = qs.filter(vendor__isnull=False)
        else:
            qs = qs.filter(vendor=vendor)
        return qs.order_by("-vendor_at")

    def show_item(self, item_id):
        return OrderItem.objects.filter(id=item_id).first()

    @transaction.atomic
    def decide(self, vendor, item_id, data):
        item = OrderItem.objects.select_for_update().filter(id=item_id).first()
        if not item:
            raise ValueError("Order item not found")
        accepted = data.get("status") == "accepted"
        is_admin_override = vendor.is_admin() and data.get("vendor_id")
        vendor_id = data["vendor_id"] if is_admin_override else vendor.id

        from ..notifications import order_status_notification, order_item_status_notification

        # Self-service vendor offers are exclusive to whoever the market
        # broadcast is currently live for. An admin manually assigning from
        # the fallback queue bypasses this (there's no live offer by then).
        attempt = item.market_attempts.filter(status="offered").order_by("-offered_at").first()
        response = None
        if not is_admin_override:
            if item.vendor_id is not None or item.status != "offered":
                raise ValueError("This order is no longer available.")
            response = attempt.responses.filter(vendor_id=vendor_id).first() if attempt else None

        if not accepted:
            OrderItemLog.objects.create(order_item=item, vendor_id=vendor_id,
                                        status="rejected", changed_at=timezone.now())
            if item.vendor_id == vendor_id:
                item.vendor_id = None
                item.save(update_fields=["vendor_id"])
            if response:
                response.decision = "declined"
                response.decided_at = timezone.now()
                response.save(update_fields=["decision", "decided_at"])
            if attempt and not attempt.responses.filter(decision__in=["pending", "accepted"]).exists():
                from .dispatch import MarketDispatchService
                MarketDispatchService().escalate(item, "all_declined")
            return item

        from .dispatch import _delivery_timeout_minutes
        item.status = "processing"
        item.vendor_id = vendor_id
        item.vendor_at = timezone.now()
        item.delivery_deadline = item.vendor_at + timedelta(minutes=_delivery_timeout_minutes())
        item.save(update_fields=["status", "vendor_id", "vendor_at", "delivery_deadline"])
        OrderItemLog.objects.create(order_item=item, vendor_id=vendor_id,
                                    status="processing", changed_at=timezone.now())
        if response:
            response.decision = "accepted"
            response.decided_at = timezone.now()
            response.save(update_fields=["decision", "decided_at"])
        if attempt:
            attempt.status = "accepted"
            attempt.resolved_at = timezone.now()
            attempt.save(update_fields=["status", "resolved_at"])
        order_item_status_notification(item.order.user, item, "processing")
        order = item.order
        if order.items.exclude(status="processing").count() == 0:
            order.status = "processing"
            order.save(update_fields=["status"])
            order_status_notification(order.user, order, "processing")
        return item

    @transaction.atomic
    def mark_delivered(self, vendor, item_id):
        """Vendor-facing: mark just their own line item as delivered. Does
        not pay anyone out or complete the order — that's still a separate
        QA/admin step via mark_completed, since one order can span multiple
        vendors and paying everyone out the moment one of them delivers
        would be wrong."""
        item = OrderItem.objects.filter(id=item_id).first()
        if not item:
            raise ValueError("Order item not found")
        if item.vendor_id != vendor.id and vendor.role not in Roles.ADMIN_ROLES:
            raise ValueError("This item is not assigned to you.")
        if item.status != "processing":
            raise ValueError(f"Item cannot be marked delivered from status '{item.status}'.")

        item.status = "delivered"
        item.delivery_deadline = None
        item.save(update_fields=["status", "delivery_deadline"])
        OrderItemLog.objects.create(order_item=item, vendor_id=item.vendor_id,
                                    status="delivered", changed_at=timezone.now())

        from ..notifications import order_status_notification, order_item_status_notification
        order_item_status_notification(item.order.user, item, "delivered")
        order = item.order
        if order.items.exclude(status__in=("delivered", "completed")).count() == 0:
            order.status = "delivered"
            order.save(update_fields=["status"])
            order_status_notification(order.user, order, "delivered")
        return item

    @transaction.atomic
    def mark_completed(self, qa_user, order_id):
        from django.db.models import Sum
        order = Order.objects.filter(id=order_id).first()
        if not order:
            raise ValueError("Order not found")
        if order.status in UNCOMPLETABLE_STATUSES:
            raise ValueError(
                f"Order #{order.reference} is already '{order.status}' — it cannot be "
                f"approved again (vendors would be paid twice).")
        order.status = "completed"
        order.save(update_fields=["status"])
        # Items the customer dropped were refunded and are out of the order --
        # sweeping them into "completed" would resurrect them on the receipt.
        order.items.exclude(status="cancelled").update(
            status="completed", assurance_user=qa_user,
            assurance_at=timezone.now(), pass_quality_assurance=True)
        from ..notifications import order_status_notification
        order_status_notification(order.user, order, "completed")

        # Approval is the hand-off to logistics: the goods are consolidated
        # at the hub, so the delivery becomes claimable by a rider. Created
        # here rather than on a timer so the pool can never lag approval.
        from apps.orders.models import Delivery
        delivery, created = Delivery.objects.get_or_create(
            order=order, defaults={"status": Delivery.AVAILABLE})
        if created:
            from .rider import RiderDispatchService
            service = RiderDispatchService()
            service.issue_code(delivery)
            service._record(delivery, "entered_pool", performed_by=qa_user)
            # The one push riders get per order. They can already see it
            # coming in the app's incoming list; this is the moment it
            # becomes something they can actually take.
            try:
                from ..notifications import rider_job_available_notification
                rider_job_available_notification(order)
            except Exception:
                # A failed push must never roll back an approval that has
                # already paid vendors.
                import logging
                logging.getLogger(__name__).exception(
                    "Could not notify riders about order %s", order.id)

        from ..notifications import wallet_notification
        from apps.accounts.models import User as _User
        from apps.finance.models import Wallet as _Wallet

        vendor_credits = (order.items.filter(vendor__isnull=False)
                          .exclude(status="cancelled")
                          .values("vendor_id").annotate(total=Sum("vendor_amount")))
        for row in vendor_credits:
            if _d(row["total"]) <= 0:
                continue
            TransactionLogService.credit(row["vendor_id"], USER_TYPE, row["total"],
                                         order.id, ORDER_TYPE, "NGN",
                                         f"Payment from Order #{order.reference}")
            vendor_user = _User.objects.filter(id=row["vendor_id"]).first()
            if vendor_user:
                w = _Wallet.objects.filter(user_id=row["vendor_id"]).first()
                wallet_notification(vendor_user, "credit", row["total"],
                                    w.balance if w else 0, order.reference,
                                    f"Payment from Order #{order.reference}")

        referral_credits = (order.items.filter(referral_user__isnull=False)
                            .values("referral_user_id").annotate(total=Sum("referral")))
        for row in referral_credits:
            if _d(row["total"]) <= 0:
                continue
            TransactionLogService.credit(row["referral_user_id"], USER_TYPE, row["total"],
                                         order.id, ORDER_TYPE, "NGN", "Referral commission")
            ref_user = _User.objects.filter(id=row["referral_user_id"]).first()
            if ref_user:
                w = _Wallet.objects.filter(user_id=row["referral_user_id"]).first()
                wallet_notification(ref_user, "credit", row["total"],
                                    w.balance if w else 0, order.reference,
                                    "Referral commission earned")
        return order
