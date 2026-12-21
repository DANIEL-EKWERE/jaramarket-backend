from django.db import models
from api.base import SoftDeleteModel, TimestampedModel

SHOPPING_TYPE_CHOICES = [("individual", "Individual"), ("corporate", "Corporate")]


class Order(SoftDeleteModel):
    order_date = models.DateTimeField()
    user = models.ForeignKey("accounts.User", on_delete=models.CASCADE,
                             db_column="user_id", related_name="orders")
    address = models.ForeignKey("customers.Address", on_delete=models.CASCADE,
                                db_column="address_id", null=True, blank=True)
    delivery_type = models.CharField(max_length=255)
    shipping_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    service_charge = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    vat = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    remarks = models.TextField(null=True, blank=True)
    audio = models.CharField(max_length=255, null=True, blank=True)
    status = models.CharField(max_length=255, default="pending")
    meal_prep = models.TextField(null=True, blank=True)
    reference = models.CharField(max_length=255, null=True, blank=True)
    scheduled_dispatch_at = models.DateTimeField(null=True, blank=True)
    # Corporate when any food in it was bought for a business (restaurants,
    # hotels, caterers) -- those lines are priced at the customer's own
    # per-ingredient prices, floored at the `corporate_min_price` setting.
    shopping_type = models.CharField(max_length=20, choices=SHOPPING_TYPE_CHOICES,
                                     default="individual")

    class Meta:
        db_table = "orders"

    def __str__(self):
        return f"{self.reference} — {self.user} ({self.status})"


class OrderItem(TimestampedModel):
    order = models.ForeignKey(Order, on_delete=models.CASCADE,
                              db_column="order_id", related_name="items")
    product = models.ForeignKey("catalogue.Product", on_delete=models.DO_NOTHING,
                                null=True, blank=True, db_column="product_id")
    ingredient = models.ForeignKey("catalogue.Ingredient", on_delete=models.DO_NOTHING,
                                   null=True, blank=True, db_column="ingredient_id")
    quantity = models.IntegerField()
    price = models.DecimalField(max_digits=10, decimal_places=2)
    unit = models.CharField(max_length=255, null=True, blank=True)
    vendor = models.ForeignKey("accounts.User", on_delete=models.CASCADE, null=True, blank=True,
                               db_column="vendor_id", related_name="vendor_order_items")
    vendor_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=255, default="pending")
    market = models.ForeignKey("vendors.Market", on_delete=models.SET_NULL, null=True, blank=True,
                               db_column="market_id", related_name="order_items")
    offer_expires_at = models.DateTimeField(null=True, blank=True)
    delivery_deadline = models.DateTimeField(null=True, blank=True)
    # How long the customer has to replace an item nobody could source. Past
    # this the item is dropped and refunded automatically rather than holding
    # the whole order open indefinitely.
    replace_deadline = models.DateTimeField(null=True, blank=True)
    assurance_user = models.ForeignKey("accounts.User", on_delete=models.CASCADE, null=True, blank=True,
                                       db_column="assurance_user_id", related_name="qa_order_items")
    assurance_at = models.DateTimeField(null=True, blank=True)
    pass_quality_assurance = models.BooleanField(null=True, blank=True)
    remark = models.TextField(null=True, blank=True)
    re_assigned = models.BooleanField(null=True, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    vendor_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    commision = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    referral = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    referral_user = models.ForeignKey("accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
                                      db_column="referral_id", related_name="referral_order_items")
    shopping_type = models.CharField(max_length=20, choices=SHOPPING_TYPE_CHOICES,
                                     default="individual")

    class Meta:
        db_table = "order_items"

    def __str__(self):
        item = self.ingredient or self.product or "item"
        return f"{item} x{self.quantity} ({self.status})"


class OrderItemLog(TimestampedModel):
    STATUS_CHOICES = [("accepted", "accepted"), ("processing", "processing"),
                      ("completed", "completed"), ("pending", "pending"), ("cancelled", "cancelled"),
                      ("rejected", "rejected"), ("delivered", "delivered"),
                      ("delivery_timeout", "delivery_timeout")]
    order_item = models.ForeignKey(OrderItem, on_delete=models.CASCADE,
                                   db_column="order_item_id", related_name="logs")
    vendor = models.ForeignKey("accounts.User", on_delete=models.CASCADE, db_column="vendor_id")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES)
    changed_at = models.DateTimeField()

    class Meta:
        db_table = "order_item_logs"

    def __str__(self):
        return f"{self.order_item} -> {self.status}"


class OrderItemMarketAttempt(TimestampedModel):
    """One row per market an OrderItem's vendor-offer has been tried at —
    the audit trail that also drives escalation (which markets are already
    exhausted for this item)."""
    STATUS_CHOICES = [
        ("offered", "offered"),
        ("accepted", "accepted"),
        ("escalated_timeout", "escalated_timeout"),
        ("escalated_all_declined", "escalated_all_declined"),
        ("escalated_no_vendor", "escalated_no_vendor"),
        # The customer cancelled before any vendor took the item.
        ("withdrawn", "withdrawn"),
    ]
    order_item = models.ForeignKey(OrderItem, on_delete=models.CASCADE,
                                   db_column="order_item_id", related_name="market_attempts")
    market = models.ForeignKey("vendors.Market", on_delete=models.CASCADE,
                               db_column="market_id", related_name="order_attempts")
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default="offered")
    offered_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "order_item_market_attempts"

    def __str__(self):
        return f"{self.order_item} @ {self.market} ({self.status})"


class MarketOfferResponse(TimestampedModel):
    """One row per vendor notified within a market attempt — lets us tell
    when every eligible vendor at that market has declined."""
    DECISION_CHOICES = [("pending", "pending"), ("accepted", "accepted"), ("declined", "declined")]
    attempt = models.ForeignKey(OrderItemMarketAttempt, on_delete=models.CASCADE,
                                db_column="attempt_id", related_name="responses")
    vendor = models.ForeignKey("accounts.User", on_delete=models.CASCADE, db_column="vendor_id")
    decision = models.CharField(max_length=10, choices=DECISION_CHOICES, default="pending")
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "market_offer_responses"
        unique_together = (("attempt", "vendor"),)

    def __str__(self):
        return f"{self.vendor} — {self.decision}"


class Delivery(TimestampedModel):
    """The last leg: getting an approved order from the hub to the customer.

    One delivery per order — items are consolidated after admin approval, so
    a single rider carries the whole order regardless of how many markets
    the items came from. The customer's own "received" confirmation is what
    finally closes it (see OrderService.mark_received).
    """
    # AVAILABLE is the rider pool: approved, consolidated, nobody carrying it
    # yet. There is no "en route to vendor" leg -- vendors deliver to the hub
    # before admin approval, so by the time a rider is involved the goods are
    # already in one place and the only journey left is hub -> customer.
    AVAILABLE = "available"
    ASSIGNED = "assigned"
    IN_TRANSIT = "in_transit"
    DELIVERED = "delivered"
    FAILED = "failed"
    STATUS_CHOICES = [(AVAILABLE, "available"), (ASSIGNED, "assigned"),
                      (IN_TRANSIT, "in_transit"), (DELIVERED, "delivered"),
                      (FAILED, "failed")]

    order = models.OneToOneField(Order, on_delete=models.CASCADE,
                                 db_column="order_id", related_name="delivery")
    rider = models.ForeignKey("accounts.User", on_delete=models.SET_NULL, null=True, blank=True,
                              db_column="rider_id", related_name="deliveries")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=AVAILABLE)
    assigned_at = models.DateTimeField(null=True, blank=True)
    # Collection at the hub and departure are the same moment for us, so
    # dispatched_at doubles as the pickup timestamp rather than adding a
    # second field that would always hold the same value.
    dispatched_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    note = models.TextField(null=True, blank=True)

    # Null when the rider took the job from the pool; set to the manager who
    # pushed it to them. Tells "nobody wanted it" apart from "we directed it".
    assigned_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL,
                                    null=True, blank=True,
                                    db_column="assigned_by_id",
                                    related_name="deliveries_assigned")
    reassignment_count = models.PositiveIntegerField(default=0)
    failure_reason = models.CharField(max_length=255, null=True, blank=True)
    # Proof of delivery: a short code read to the rider by the customer.
    delivery_code = models.CharField(max_length=8, null=True, blank=True)

    class Meta:
        db_table = "deliveries"

    def __str__(self):
        who = self.rider or "unassigned"
        return f"{self.order.reference} → {who} ({self.status})"


class RiderProfile(TimestampedModel):
    """Dispatch state for a logistics user.

    Separate from User because availability changes many times a day and has
    nothing to do with the account itself -- and because a rider going
    offline must never look like an account being deactivated.
    """
    MOTORCYCLE = "motorcycle"
    BICYCLE = "bicycle"
    CAR = "car"
    VAN = "van"
    VEHICLE_CHOICES = [(MOTORCYCLE, "motorcycle"), (BICYCLE, "bicycle"),
                       (CAR, "car"), (VAN, "van")]

    # Where an application is in review. is_verified stays as the single
    # thing dispatch checks, so nothing in the delivery flow has to learn
    # about onboarding; this records how it got there and why not.
    DRAFT = "draft"
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUSPENDED = "suspended"
    ONBOARDING_CHOICES = [(DRAFT, "draft"), (SUBMITTED, "submitted"),
                          (APPROVED, "approved"), (REJECTED, "rejected"),
                          (SUSPENDED, "suspended")]

    user = models.OneToOneField("accounts.User", on_delete=models.CASCADE,
                                db_column="user_id", related_name="rider_profile")
    # Verification is a back-office decision; a rider cannot set it.
    is_verified = models.BooleanField(default=False)
    is_online = models.BooleanField(default=False)
    vehicle_type = models.CharField(max_length=20, choices=VEHICLE_CHOICES,
                                    default=MOTORCYCLE)
    last_seen_at = models.DateTimeField(null=True, blank=True)

    # ── Onboarding ──────────────────────────────────────────────────────
    onboarding_status = models.CharField(max_length=20,
                                         choices=ONBOARDING_CHOICES,
                                         default=DRAFT)
    plate_number = models.CharField(max_length=32, null=True, blank=True)
    vehicle_model = models.CharField(max_length=64, null=True, blank=True)
    licence_number = models.CharField(max_length=64, null=True, blank=True)
    licence_expiry = models.DateField(null=True, blank=True)
    # Where they operate from, so dispatch and review can see at a glance
    # whether a rider is near the hub they would serve.
    state = models.ForeignKey("geo.State", on_delete=models.SET_NULL,
                              null=True, blank=True, db_column="state_id",
                              related_name="riders")
    lga = models.ForeignKey("geo.Lga", on_delete=models.SET_NULL,
                            null=True, blank=True, db_column="lga_id",
                            related_name="riders")
    address = models.CharField(max_length=255, null=True, blank=True)
    # Someone to call if a rider disappears mid-delivery with goods.
    next_of_kin_name = models.CharField(max_length=120, null=True, blank=True)
    next_of_kin_phone = models.CharField(max_length=32, null=True, blank=True)

    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL,
                                    null=True, blank=True,
                                    db_column="reviewed_by_id",
                                    related_name="riders_reviewed")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        db_table = "rider_profiles"

    def __str__(self):
        state = "online" if self.is_online else "offline"
        return f"{self.user} ({state})"


class RiderLocation(TimestampedModel):
    """The rider's CURRENT position -- one row per rider, overwritten.

    A row per GPS ping would add thousands of rows a day to answer a question
    ("where is this rider now?") that only ever needs the latest value. The
    timestamp is kept so the dashboard can say how stale a fix is instead of
    presenting an old position as live.
    """
    rider = models.OneToOneField("accounts.User", on_delete=models.CASCADE,
                                 db_column="rider_id", related_name="location")
    latitude = models.DecimalField(max_digits=10, decimal_places=7)
    longitude = models.DecimalField(max_digits=10, decimal_places=7)
    accuracy_meters = models.PositiveIntegerField(null=True, blank=True)
    speed_kph = models.DecimalField(max_digits=6, decimal_places=2,
                                    null=True, blank=True)
    delivery = models.ForeignKey(Delivery, on_delete=models.SET_NULL,
                                 null=True, blank=True,
                                 db_column="delivery_id",
                                 related_name="rider_pings")
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "rider_locations"

    def __str__(self):
        return f"{self.rider} @ {self.latitude},{self.longitude}"


class DeliveryEvent(TimestampedModel):
    """Append-only record of everything that happened to a delivery.

    Deliveries get reassigned, revoked and disputed, and the status field
    only ever shows the latest state. Without this there is no way to answer
    "who had it, and when did it change hands?" after the fact.
    """
    delivery = models.ForeignKey(Delivery, on_delete=models.CASCADE,
                                 db_column="delivery_id", related_name="events")
    event_type = models.CharField(max_length=40)
    rider = models.ForeignKey("accounts.User", on_delete=models.SET_NULL,
                              null=True, blank=True, db_column="rider_id",
                              related_name="delivery_events")
    performed_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL,
                                     null=True, blank=True,
                                     db_column="performed_by_id",
                                     related_name="delivery_events_performed")
    reason = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        db_table = "delivery_events"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.delivery_id}: {self.event_type}"


class RiderOrderDismissal(TimestampedModel):
    """A rider has chosen to hide one upcoming order from their own list.

    Scoped to a single rider on purpose: passing is a personal "not for me",
    not a decision about the order. Another rider must still see it, and the
    order must still enter the pool normally when it is approved -- otherwise
    one rider tapping Pass could quietly strand a delivery nobody notices.

    Rows are only ever read while the order is still upcoming, so there is
    nothing to clean up: once the order is delivered the row stops matching
    anything.
    """
    rider = models.ForeignKey("accounts.User", on_delete=models.CASCADE,
                              db_column="rider_id",
                              related_name="dismissed_orders")
    order = models.ForeignKey(Order, on_delete=models.CASCADE,
                              db_column="order_id",
                              related_name="rider_dismissals")

    class Meta:
        db_table = "rider_order_dismissals"
        # One row per rider per order; passing twice is not an error, it is
        # a no-op, so the service upserts rather than letting this raise.
        unique_together = [("rider", "order")]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.rider_id} passed {self.order_id}"


class RiderDocument(TimestampedModel):
    """One uploaded credential, reviewed on its own.

    A row per document rather than four columns on the profile, because
    each is approved or rejected separately: a rider whose NIN photo is
    unreadable needs to replace that one file, not resubmit the whole
    application. The rejection reason has to live beside the document for
    the app to show "re-upload this one, because X".

    Re-uploading REPLACES the file on the same row and resets it to
    pending, so the history of a rejection does not linger as a second
    row claiming the document is still bad.
    """
    LICENCE = "licence"
    NIN = "nin"
    PHOTO = "photo"
    VEHICLE_PAPERS = "vehicle_papers"
    KIND_CHOICES = [
        (LICENCE, "Driver's licence"),
        (NIN, "Government ID / NIN"),
        (PHOTO, "Passport photograph"),
        (VEHICLE_PAPERS, "Vehicle papers"),
    ]
    # Every one of these must be approved before a rider can be verified.
    REQUIRED_KINDS = (LICENCE, NIN, PHOTO, VEHICLE_PAPERS)
    # Kinds that are genuinely several documents. Vehicle papers are a
    # bundle in Nigeria -- registration, roadworthiness, insurance, hackney
    # permit -- and forcing them into one upload meant photographing a pile
    # of paper in one frame, which is unreadable at review.
    MULTIPLE_KINDS = (VEHICLE_PAPERS,)

    @classmethod
    def allows_multiple(cls, kind):
        return kind in cls.MULTIPLE_KINDS

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    STATUS_CHOICES = [(PENDING, "pending"), (APPROVED, "approved"),
                      (REJECTED, "rejected")]

    rider = models.ForeignKey("accounts.User", on_delete=models.CASCADE,
                              db_column="rider_id",
                              related_name="rider_documents")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    # Relative S3 key, same convention as every other upload here.
    file_key = models.CharField(max_length=255)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES,
                              default=PENDING)
    rejection_reason = models.CharField(max_length=255, null=True, blank=True)
    reviewed_by = models.ForeignKey("accounts.User", on_delete=models.SET_NULL,
                                    null=True, blank=True,
                                    db_column="reviewed_by_id",
                                    related_name="rider_documents_reviewed")
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "rider_documents"
        # One current file per kind, EXCEPT the kinds that are a bundle --
        # those get a row each. A plain unique_together would have capped
        # vehicle papers at a single sheet.
        constraints = [
            models.UniqueConstraint(
                fields=["rider", "kind"],
                condition=~models.Q(kind="vehicle_papers"),
                name="one_document_per_single_kind"),
        ]
        ordering = ["kind", "id"]

    def __str__(self):
        return f"{self.rider_id}: {self.kind} ({self.status})"
