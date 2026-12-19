from decimal import Decimal

from django.test import TestCase

from api.services import OrderService
from apps.catalogue.models import Ingredient, IngredientProduct, Product
from apps.support.models import Setting


class CorporatePricingTests(TestCase):
    def setUp(self):
        self.svc = OrderService()
        self.rice = Ingredient.objects.create(name="Rice", price=Decimal("2000"), unit="cup")
        self.oil = Ingredient.objects.create(name="Oil", price=Decimal("1500"), unit="bottle")
        self.other = Ingredient.objects.create(name="Salt", price=Decimal("100"), unit="pack")
        self.jollof = Product.objects.create(name="Jollof Rice", price=Decimal("3500"))
        IngredientProduct.objects.create(product=self.jollof, ingredient=self.rice, quantity=1)
        IngredientProduct.objects.create(product=self.jollof, ingredient=self.oil, quantity=1)
        Setting.objects.create(key="corporate_min_price", value="50000")

    def _corporate(self, *lines):
        return {"product_id": self.jollof.id, "quantity": 1, "shopping_type": "corporate",
                "ingredients": [{"ingredient_id": i, "quantity": q, "price": p} for i, q, p in lines]}

    def test_individual_uses_recipe_prices(self):
        data = {"products": [{"product_id": self.jollof.id, "quantity": 2,
                              "shopping_type": "individual"}]}
        self.assertEqual(self.svc._calculate_subtotal(data), Decimal("7000"))

    def _individual(self, *lines):
        return {"product_id": self.jollof.id, "quantity": 1, "shopping_type": "individual",
                "ingredients": [{"ingredient_id": i, "quantity": q, "price": p} for i, q, p in lines]}

    def test_individual_is_charged_what_the_cart_shows(self):
        # Customer bumped rice to 3 and set a custom oil price; salt-free
        # recipe means only these two lines.
        data = {"products": [self._individual((self.rice.id, 3, 2000), (self.oil.id, 1, 2500))]}
        self.assertEqual(self.svc._calculate_subtotal(data), Decimal("8500"))

    def test_individual_price_below_server_price_is_rejected(self):
        data = {"products": [self._individual((self.rice.id, 1, 1))]}
        with self.assertRaisesMessage(ValueError, "at least"):
            self.svc._calculate_subtotal(data)

    def test_corporate_uses_customer_prices(self):
        data = {"products": [self._corporate((self.rice.id, 1, 60000), (self.oil.id, 2, 50000))]}
        self.assertEqual(self.svc._calculate_subtotal(data), Decimal("160000"))
        lines = list(self.svc._product_lines(self.jollof, data["products"][0]))
        self.assertEqual({line[4] for line in lines}, {"corporate"})

    def test_corporate_price_below_minimum_is_rejected(self):
        data = {"products": [self._corporate((self.rice.id, 1, 49999))]}
        with self.assertRaisesMessage(ValueError, "at least"):
            self.svc._calculate_subtotal(data)

    def test_corporate_ingredient_outside_recipe_is_rejected(self):
        data = {"products": [self._corporate((self.other.id, 1, 60000))]}
        with self.assertRaisesMessage(ValueError, "not part of"):
            self.svc._calculate_subtotal(data)

    def test_corporate_without_minimum_still_needs_a_positive_price(self):
        Setting.objects.filter(key="corporate_min_price").delete()
        data = {"products": [self._corporate((self.rice.id, 1, 0))]}
        with self.assertRaises(ValueError):
            self.svc._calculate_subtotal(data)

    def test_corporate_without_ingredient_lines_falls_back_to_recipe(self):
        data = {"products": [{"product_id": self.jollof.id, "quantity": 1,
                              "shopping_type": "corporate"}]}
        self.assertEqual(self.svc._calculate_subtotal(data), Decimal("3500"))


class ReferralEarningsTests(TestCase):
    def setUp(self):
        from django.utils import timezone
        from rest_framework.test import APIClient
        from apps.accounts.models import Roles, User
        from apps.orders.models import Order, OrderItem
        from api.services.order import TransactionLogService
        from api.services._base import USER_TYPE

        self.inviter = User.objects.create_user(
            "ada@example.com", "secret123", firstname="Ada", lastname="Obi",
            role=Roles.CUSTOMER, is_active=True, referral_code="ADA00001")
        friend = User.objects.create_user(
            "eve@example.com", "secret123", firstname="Eve", lastname="X",
            role=Roles.CUSTOMER, is_active=True, referrer=self.inviter)
        rice = Ingredient.objects.create(name="Rice", price=Decimal("2000"), unit="cup")

        def order(status, referral):
            o = Order.objects.create(order_date=timezone.now(), user=friend,
                                     delivery_type="standard", total=Decimal("5000"),
                                     status=status)
            OrderItem.objects.create(order=o, ingredient=rice, quantity=1,
                                     price=Decimal("2000"), referral=Decimal(referral),
                                     referral_user=self.inviter)
            return o

        paid = order("completed", "150")
        order("pending", "40")
        order("cancelled", "999")
        # What mark_completed records when admin approves `paid`.
        TransactionLogService.credit(self.inviter.id, USER_TYPE, Decimal("150"),
                                     paid.id, "App\\Models\\Order", "NGN",
                                     "Referral commission")
        self.client = APIClient()
        self.client.force_authenticate(self.inviter)

    def test_summary(self):
        data = self.client.get("/api/jaram/referral-earnings").json()["data"]
        self.assertEqual(data["total_earned"], "150.00")
        self.assertEqual(data["pending"], "40.00")
        self.assertEqual(data["referrals_count"], 1)
        self.assertEqual(len(data["recent"]), 1)

    def test_per_friend_earned(self):
        data = self.client.get("/api/jaram/my-referrals").json()["data"]
        self.assertEqual(data[0]["earned"], "150.00")


class ServiceFeeTiersEndpointTests(TestCase):
    def test_lists_tiers_publicly(self):
        from rest_framework.test import APIClient
        from apps.finance.models import ServiceFeeTier
        ServiceFeeTier.objects.all().delete()  # a migration seeds defaults
        ServiceFeeTier.objects.create(min_amount=0, max_amount=10000,
                                      fee_type="flat", value=1000)
        ServiceFeeTier.objects.create(min_amount=10000, max_amount=None,
                                      fee_type="percentage", value=10)
        res = APIClient().get("/api/jaram/service-fee-tiers")
        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertEqual([t["fee_type"] for t in data], ["flat", "percentage"])
        self.assertIsNone(data[1]["max_amount"])


class CustomerCancelTests(TestCase):
    def setUp(self):
        from django.utils import timezone
        from rest_framework.test import APIClient
        from apps.accounts.models import Roles, User
        from apps.finance.models import Wallet
        from apps.orders.models import Order, OrderItem, OrderItemMarketAttempt
        from apps.vendors.models import Market
        self.Attempt = OrderItemMarketAttempt
        self.Wallet = Wallet
        self.user = User.objects.create_user(
            "ada@example.com", "secret123", firstname="Ada", lastname="Obi",
            role=Roles.CUSTOMER, is_active=True)
        Wallet.objects.create(user=self.user, balance=0)
        rice = Ingredient.objects.create(name="Rice", price=Decimal("2000"), unit="cup")
        self.order = Order.objects.create(order_date=timezone.now(), user=self.user,
                                          delivery_type="standard", total=Decimal("5000"),
                                          status="pending")
        self.items = [OrderItem.objects.create(order=self.order, ingredient=rice, quantity=1,
                                               price=Decimal("2000"), status="offered")
                      for _ in range(2)]
        market = Market.objects.create(name="Mile 12", latitude=6.6, longitude=3.4)
        for item in self.items:
            OrderItemMarketAttempt.objects.create(order_item=item, market=market,
                                                  status="offered")
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _cancel(self):
        return self.client.post(f"/api/jaram/orders/{self.order.id}/cancel")

    def test_cancel_before_any_vendor_takes_it(self):
        self.assertTrue(self.client.get(f"/api/jaram/orders/{self.order.id}")
                        .json()["data"]["can_cancel"])
        res = self._cancel()
        self.assertEqual(res.status_code, 200, res.content)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "cancelled")
        self.assertEqual(self.Wallet.objects.get(user=self.user).balance, Decimal("5000"))
        self.assertFalse(self.Attempt.objects.filter(status="offered").exists())
        self.assertEqual({i.status for i in self.order.items.all()}, {"cancelled"})

    def test_refused_once_a_vendor_accepts_one_item(self):
        # The order stays "pending" until EVERY item is taken.
        self.items[0].status = "processing"
        self.items[0].save(update_fields=["status"])
        res = self._cancel()
        self.assertEqual(res.status_code, 422, res.content)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "pending")


class LastUnavailableItemTests(TestCase):
    """The order's other items were auto-dropped; the one left is unavailable
    and past its replace window. The customer must still have a way out."""

    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        from rest_framework.test import APIClient
        from apps.accounts.models import Roles, User
        from apps.finance.models import Wallet
        from apps.orders.models import Order, OrderItem
        self.Wallet = Wallet
        self.user = User.objects.create_user(
            "ada@example.com", "secret123", firstname="Ada", lastname="Obi",
            role=Roles.CUSTOMER, is_active=True)
        Wallet.objects.create(user=self.user, balance=0)
        self.rice = Ingredient.objects.create(name="Rice", price=Decimal("2000"), unit="cup")
        self.beans = Ingredient.objects.create(name="Beans", price=Decimal("1500"), unit="cup")
        self.order = Order.objects.create(order_date=timezone.now(), user=self.user,
                                          delivery_type="standard", total=Decimal("4000"),
                                          status="pending")
        OrderItem.objects.create(order=self.order, ingredient=self.rice, quantity=1,
                                 price=Decimal("2000"), status="cancelled")
        self.item = OrderItem.objects.create(
            order=self.order, ingredient=self.rice, quantity=1, price=Decimal("2000"),
            amount=Decimal("2000"), status="unavailable",
            replace_deadline=timezone.now() - timedelta(minutes=5))
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def test_forgo_last_item_cancels_and_refunds_order(self):
        res = self.client.post(f"/api/jaram/orders/items/{self.item.id}/forgo")
        self.assertEqual(res.status_code, 200, res.content)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "cancelled")
        self.assertEqual(self.Wallet.objects.get(user=self.user).balance, Decimal("4000"))

    def test_last_item_can_still_be_replaced_after_window(self):
        from api.services import OrderService
        item, _ = OrderService().replace_item(self.user, self.item.id, self.beans.id)
        self.assertEqual(item.ingredient_id, self.beans.id)

    def test_order_is_cancellable(self):
        data = self.client.get(f"/api/jaram/orders/{self.order.id}").json()["data"]
        self.assertTrue(data["can_cancel"])

    def test_sweep_cancels_order_instead_of_skipping(self):
        from django.core.management import call_command
        call_command("drop_unreplaced_items", stdout=open("/dev/null", "w"))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "cancelled")


class FoodRequestTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        from apps.accounts.models import Roles, User
        self.client = APIClient()
        self.user = User.objects.create_user(
            "ada@example.com", "secret123", firstname="Ada", lastname="Obi",
            role=Roles.CUSTOMER, is_active=True)

    def _ask(self, name):
        return self.client.post("/api/jaram/food-requests", {"name": name}, format="json")

    def test_counts_requests_and_people_separately(self):
        from apps.catalogue.models import FoodRequest
        self.client.force_authenticate(self.user)
        self.assertEqual(self._ask("Banga Soup").status_code, 201)
        self._ask("  banga   soup ")  # same food, same person
        row = FoodRequest.objects.get()
        self.assertEqual((row.request_count, row.unique_users), (2, 1))

    def test_guest_can_request(self):
        self.assertEqual(self._ask("Ofada Rice").status_code, 201)

    def test_rejects_empty_name(self):
        self.assertEqual(self._ask(" ").status_code, 422)


class ReferralEndToEndTests(TestCase):
    """Sign up with a friend's code -> order -> admin approval -> the friend
    is credited and sees it in their earnings."""

    def test_full_referral_flow(self):
        from unittest.mock import patch
        from rest_framework.test import APIClient
        from apps.accounts.models import Roles, User
        from apps.customers.models import Address
        from apps.finance.models import Commission, Wallet
        from apps.support.models import Setting
        from api.services import OrderService

        Setting.objects.update_or_create(key="first_order_bonus", defaults={"value": "10"})
        Setting.objects.update_or_create(key="minimum_order_amount", defaults={"value": "1000"})
        Commission.objects.all().delete()
        Commission.objects.create(min_amount=0, max_amount=None, percentage=10)

        inviter = User.objects.create_user(
            "ada@example.com", "secret123", firstname="Ada", lastname="Obi",
            role=Roles.CUSTOMER, is_active=True, referral_code="ADAREF01")
        Wallet.objects.create(user=inviter, balance=0)

        # 1. Friend signs up through the real endpoint with Ada's code.
        # Returns (otp, delivered), like the real one.
        with patch("api.services.auth.UserRegistrationService.send_otp",
                   return_value=("1234", True)):
            res = APIClient().post("/api/jaram/register", {
                "firstname": "Eve", "lastname": "X", "email": "eve@example.com",
                "password": "secret123", "role": Roles.CUSTOMER,
                "referral_code": "ADAREF01"}, format="json")
        self.assertIn(res.status_code, (200, 201), res.content)
        friend = User.objects.get(email="eve@example.com")
        self.assertEqual(friend.referrer_id, inviter.id)
        friend.is_active = True
        friend.save(update_fields=["is_active"])
        Wallet.objects.filter(user=friend).update(balance=100000)

        # 2. Friend orders (₦20,000 of rice).
        rice = Ingredient.objects.create(name="Rice", price=Decimal("2000"), unit="cup")
        address = Address.objects.create(user=friend, latitude=6.5, longitude=3.3)
        with patch("apps.geo.services.is_serviced", return_value=True):
            order = OrderService().create_order(friend, {
                "address_id": address.id,
                "ingredients": [{"ingredient_id": rice.id, "quantity": 10, "price": 2000}],
            })
        line = order.items.get()
        # commission 10% of 20,000 = 2,000; first-order bonus 10% of that = 200
        self.assertEqual(line.referral_user_id, inviter.id)
        self.assertEqual(line.referral, Decimal("200.00"))

        client = APIClient()
        client.force_authenticate(inviter)
        pending = client.get("/api/jaram/referral-earnings").json()["data"]
        self.assertEqual(pending["pending"], "200.00")

        # 3. Admin approves -> Ada is paid.
        admin = User.objects.create_user("boss@example.com", "secret123",
                                         firstname="B", lastname="O",
                                         role=Roles.ADMIN, is_active=True)
        OrderService().mark_completed(admin, order.id)
        self.assertEqual(Wallet.objects.get(user=inviter).balance, Decimal("200.00"))

        # 4. Ada's earnings show it, and her friend list credits Eve.
        earned = client.get("/api/jaram/referral-earnings").json()["data"]
        self.assertEqual((earned["total_earned"], earned["pending"],
                          earned["referrals_count"]), ("200.00", "0.00", 1))
        friends = client.get("/api/jaram/my-referrals").json()["data"]
        self.assertEqual(friends[0]["earned"], "200.00")


class VendorOrderMarketNameTests(TestCase):
    """The vendor app shows the drop-off as our store at the item's market."""

    def test_market_name_is_sent_and_null_without_a_market(self):
        from django.utils import timezone
        from apps.accounts.models import Roles, User
        from apps.orders.models import Order, OrderItem
        from apps.orders.serializers import VendorOrderItemSerializer
        from apps.vendors.models import Market

        buyer = User.objects.create_user("b@example.com", "secret123", firstname="B",
                                         lastname="C", role=Roles.CUSTOMER, is_active=True)
        order = Order.objects.create(user=buyer, order_date=timezone.now(),
                                     delivery_type="delivery", total=1000)
        market = Market.objects.create(name="Itam", latitude=5.0, longitude=7.9)
        with_market = OrderItem.objects.create(order=order, market=market, quantity=1, price=500)
        without = OrderItem.objects.create(order=order, quantity=1, price=500)

        self.assertEqual(VendorOrderItemSerializer(with_market).data["market_name"], "Itam")
        self.assertIsNone(VendorOrderItemSerializer(without).data["market_name"])


class VendorOrderDeadlineTests(TestCase):
    """The vendor app resumes its delivery timer from these two fields."""

    def test_accepting_sends_back_the_window(self):
        from django.utils import timezone
        from api.services._base import issue_tokens
        from apps.accounts.models import Roles, User
        from apps.orders.models import (MarketOfferResponse, Order, OrderItem,
                                        OrderItemMarketAttempt)
        from apps.vendors.models import Market
        from rest_framework.test import APIClient

        buyer = User.objects.create_user("b@example.com", "secret123", firstname="B",
                                         lastname="C", role=Roles.CUSTOMER, is_active=True)
        vendor = User.objects.create_user("v@example.com", "secret123", firstname="V",
                                          lastname="D", role=Roles.VENDOR, is_active=True)
        order = Order.objects.create(user=buyer, order_date=timezone.now(),
                                     delivery_type="delivery", total=1000)
        market = Market.objects.create(name="Itam", latitude=5.0, longitude=7.9)
        item = OrderItem.objects.create(order=order, market=market, quantity=1,
                                        price=500, status="offered")
        attempt = OrderItemMarketAttempt.objects.create(order_item=item, market=market,
                                                        status="offered")
        MarketOfferResponse.objects.create(attempt=attempt, vendor=vendor)

        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_tokens(vendor)['access_token']}")
        with self.settings(FCM_ENABLED=False):
            res = client.post(f"/api/jaram/vendor/orders/item/{item.id}/decision",
                              {"status": "accepted"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()["data"]
        self.assertIsNotNone(data["vendor_at"])
        self.assertIsNotNone(data["delivery_deadline"])

        listed = client.get("/api/jaram/vendor/orders/accepted").json()["data"]["data"]
        self.assertEqual(listed[0]["delivery_deadline"], data["delivery_deadline"])
