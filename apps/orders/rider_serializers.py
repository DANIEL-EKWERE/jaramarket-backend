"""Serializers for the rider app.

Two views of the same delivery, and the difference between them is a privacy
rule, not a convenience: before a rider accepts a job they see only the AREA
("Ewet Housing Estate, Uyo"), and the customer's street address and phone
number appear only once that rider is actually carrying it.

Without that split, every rider online could harvest the full address and
phone number of every customer with a live order simply by opening the app.
"""
from rest_framework import serializers

from .models import Delivery, Order, RiderProfile


class RiderProfileSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="user.name", read_only=True)
    phone_number = serializers.CharField(source="user.phone_number",
                                         read_only=True)
    email = serializers.CharField(source="user.email", read_only=True)

    class Meta:
        model = RiderProfile
        fields = ["name", "phone_number", "email", "is_verified", "is_online",
                  "vehicle_type", "last_seen_at"]


class _BaseDeliverySerializer(serializers.ModelSerializer):
    reference = serializers.CharField(source="order.reference", read_only=True)
    order_id = serializers.IntegerField(read_only=True)
    item_count = serializers.SerializerMethodField()
    delivery_area = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()

    def get_item_count(self, obj):
        return obj.order.items.exclude(status="cancelled").count()

    def get_delivery_area(self, obj):
        """Coarse location: enough to judge the trip, not enough to find the
        customer's door."""
        address = getattr(obj.order, "address", None)
        if not address:
            return None
        parts = [p.name for p in (address.lga, address.state) if p]
        return ", ".join(parts) or None

    def get_total(self, obj):
        return str(obj.order.total)


class PoolDeliverySerializer(_BaseDeliverySerializer):
    """A job in the pool, as any eligible rider may see it."""
    distance_km = serializers.SerializerMethodField()
    waiting_since = serializers.DateTimeField(source="created_at",
                                              read_only=True)

    class Meta:
        model = Delivery
        fields = ["id", "order_id", "reference", "delivery_area", "item_count",
                  "total", "distance_km", "waiting_since", "status"]

    def get_distance_km(self, obj):
        # Set by RiderDispatchService.pool_for when the rider has a recent
        # fix. Straight-line, and labelled as such in the app -- never
        # presented as a road travel time.
        return getattr(obj, "distance_km", None)


class ActiveDeliverySerializer(_BaseDeliverySerializer):
    """The job this rider is carrying. Full customer details unlocked."""
    customer_name = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    delivery_address = serializers.SerializerMethodField()
    latitude = serializers.SerializerMethodField()
    longitude = serializers.SerializerMethodField()
    items = serializers.SerializerMethodField()

    class Meta:
        model = Delivery
        fields = ["id", "order_id", "reference", "status", "delivery_area",
                  "customer_name", "customer_phone", "delivery_address",
                  "latitude", "longitude", "item_count", "total", "items",
                  "assigned_at", "dispatched_at", "delivered_at", "note"]

    def get_customer_name(self, obj):
        user = getattr(obj.order, "user", None)
        return user.name if user else None

    def get_customer_phone(self, obj):
        address = getattr(obj.order, "address", None)
        user = getattr(obj.order, "user", None)
        return (getattr(address, "phone_number", None)
                or getattr(user, "phone_number", None))

    def get_delivery_address(self, obj):
        address = getattr(obj.order, "address", None)
        return getattr(address, "contact_address", None) if address else None

    def get_latitude(self, obj):
        address = getattr(obj.order, "address", None)
        lat = getattr(address, "latitude", None) if address else None
        return str(lat) if lat is not None else None

    def get_longitude(self, obj):
        address = getattr(obj.order, "address", None)
        lng = getattr(address, "longitude", None) if address else None
        return str(lng) if lng is not None else None

    def get_items(self, obj):
        """What the rider is carrying, so they can check the handover."""
        rows = obj.order.items.exclude(status="cancelled").select_related(
            "ingredient", "product")
        out = []
        for item in rows:
            name = (item.ingredient.name if item.ingredient_id
                    else (item.product.name if item.product_id else "Item"))
            out.append({"name": name, "quantity": str(item.quantity),
                        "unit": item.unit or ""})
        return out


class DeliveryHistorySerializer(_BaseDeliverySerializer):
    class Meta:
        model = Delivery
        fields = ["id", "order_id", "reference", "status", "delivery_area",
                  "item_count", "assigned_at", "dispatched_at",
                  "delivered_at", "failure_reason"]


class IncomingOrderSerializer(serializers.ModelSerializer):
    """An order a rider can watch but not yet take.

    Serializes an Order, not a Delivery, because no Delivery exists yet --
    that row is created at approval, which is the moment this order leaves
    this list for the pool.

    Same privacy rule as the pool: area only. These orders are earlier in
    their life than pool jobs, so if anything the case for withholding the
    street address is stronger, not weaker.
    """
    order_id = serializers.IntegerField(source="id", read_only=True)
    delivery_area = serializers.SerializerMethodField()
    item_count = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()
    placed_at = serializers.DateTimeField(source="order_date", read_only=True)
    ready_estimate_at = serializers.SerializerMethodField()
    stage = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ["order_id", "reference", "stage", "delivery_area",
                  "item_count", "total", "placed_at", "ready_estimate_at"]

    def get_delivery_area(self, obj):
        address = getattr(obj, "address", None)
        if not address:
            return None
        parts = [p.name for p in (address.lga, address.state) if p]
        return ", ".join(parts) or None

    def get_item_count(self, obj):
        return sum(1 for i in obj.items.all() if i.status != "cancelled")

    def get_total(self, obj):
        return str(obj.total)

    def get_ready_estimate_at(self, obj):
        """Null until a vendor has actually accepted something.

        The app shows the placed time instead when this is null, rather
        than inventing a countdown off an estimate nobody has committed to.
        """
        service = self.context.get("service")
        if service is None:
            from api.services.rider import RiderDispatchService
            service = RiderDispatchService()
        return service.ready_estimate(obj)

    def get_stage(self, obj):
        """Plain words for the rider, not the internal status.

        "delivered" in particular means "vendors delivered to our hub",
        which to a rider reads as the exact opposite of what it is.
        """
        return {
            "pending": "Just placed",
            "processing": "Vendors shopping",
            "delivered": "At hub, awaiting approval",
        }.get(obj.status, obj.status)
