"""Notifications name an order by its food, not its reference.

"Your order #ORD-8US4KQ9IGAZF" means nothing to a customer -- they have
never seen that string and cannot match it to anything they did. They
remember what they ordered. The reference still travels in the push
payload and in every email body's details table, so support can look it
up; it just stops being the headline.
"""
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import Roles, User
from apps.catalogue.models import Ingredient
from apps.orders.models import Order, OrderItem


class OrderNamingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(email="name@example.com",
                                        firstname="N", lastname="Ame",
                                        role=Roles.CUSTOMER, is_active=True)
        self.order = Order.objects.create(
            user=self.user, reference="ORD-8US4KQ9IGAZF", status="pending",
            total=Decimal("5000"), order_date=timezone.now(),
            delivery_type="delivery")

    def _add(self, name, status="pending"):
        ingredient = Ingredient.objects.create(
            name=name, price=Decimal("100"), unit="kg")
        return OrderItem.objects.create(order=self.order, ingredient=ingredient,
                                        quantity=1, price=Decimal("100"),
                                        status=status)

    def _contents(self):
        from api.notifications import _order_contents
        return _order_contents(self.order)

    def _label(self):
        from api.notifications import _order_label
        return _order_label(self.order)

    def _title(self):
        from api.notifications import _order_title
        return _order_title(self.order)

    def test_one_item(self):
        self._add("Egusi Soup")
        self.assertEqual(self._contents(), "Egusi Soup")
        self.assertEqual(self._label(), "your Egusi Soup order")
        self.assertEqual(self._title(), "Egusi Soup order")

    def test_two_items_are_joined(self):
        self._add("Egusi Soup")
        self._add("Jollof Rice")
        self.assertEqual(self._contents(), "Egusi Soup and Jollof Rice")

    def test_many_items_are_summarised(self):
        for name in ["Egusi Soup", "Jollof Rice", "Plantain", "Beans"]:
            self._add(name)
        self.assertEqual(self._contents(),
                         "Egusi Soup, Jollof Rice and 2 more")

    def test_cancelled_items_are_not_named(self):
        self._add("Egusi Soup")
        self._add("Removed Thing", status="cancelled")
        self.assertEqual(self._contents(), "Egusi Soup")

    def test_duplicates_are_not_repeated(self):
        """A food order repeats an ingredient across dishes."""
        self._add("Tomatoes")
        self._add("Tomatoes")
        self.assertEqual(self._contents(), "Tomatoes")

    def test_reference_is_the_fallback_when_nothing_is_nameable(self):
        self.assertIsNone(self._contents())
        self.assertIn("ORD-8US4KQ9IGAZF", self._label())
        self.assertIn("ORD-8US4KQ9IGAZF", self._title())


class SentMessagesTests(TestCase):
    """What actually reaches the customer."""

    def setUp(self):
        self.user = User.objects.create(email="msg@example.com",
                                        firstname="M", lastname="Sg",
                                        role=Roles.CUSTOMER, is_active=True)
        self.order = Order.objects.create(
            user=self.user, reference="ORD-ZZZ999", status="pending",
            total=Decimal("5000"), order_date=timezone.now(),
            delivery_type="delivery")
        ingredient = Ingredient.objects.create(
            name="Egusi Soup", price=Decimal("100"), unit="kg")
        OrderItem.objects.create(order=self.order, ingredient=ingredient,
                                 quantity=1, price=Decimal("100"),
                                 status="pending")

    def test_order_placed_push_names_the_food(self):
        from api.notifications import order_placed_notification
        with patch("api.notifications.notify") as notify, \
             patch("api.notifications.send_email"):
            order_placed_notification(self.user, self.order)
        payload = notify.call_args[0][2]
        self.assertIn("Egusi Soup", payload["message"])
        self.assertNotIn("ORD-ZZZ999", payload["message"])
        # Still available to the app and to support.
        self.assertEqual(payload["order_id"], str(self.order.id))

    def test_order_placed_email_subject_names_the_food(self):
        from api.notifications import order_placed_notification
        with patch("api.notifications.notify"), \
             patch("api.notifications.send_email") as send:
            order_placed_notification(self.user, self.order)
        subject = send.call_args[0][1]
        self.assertIn("Egusi Soup", subject)
        self.assertNotIn("ORD-ZZZ999", subject)

    def test_status_email_subject_names_the_food(self):
        from api.notifications import order_status_notification
        with patch("api.notifications.notify"), \
             patch("api.notifications.send_email") as send:
            order_status_notification(self.user, self.order, "processing")
        subject = send.call_args[0][1]
        self.assertIn("Egusi Soup", subject)

    def test_the_reference_still_reaches_the_email_body(self):
        """It must stay findable -- it is just not the headline."""
        from api.notifications import order_placed_notification
        with patch("api.notifications.notify"), \
             patch("api.email_templates.order_placed_email") as template, \
             patch("api.notifications.send_email"):
            order_placed_notification(self.user, self.order)
        self.assertIn("ORD-ZZZ999", [str(a) for a in template.call_args[0]])

    def test_vendor_push_names_the_food_too(self):
        from api.notifications import new_order_notification
        vendor = User.objects.create(email="vend@example.com", firstname="V",
                                     lastname="D", role=Roles.VENDOR,
                                     is_active=True)
        with patch("api.notifications.notify") as notify, \
             patch("api.notifications.send_email"):
            new_order_notification(vendor, self.order)
        self.assertIn("Egusi Soup", notify.call_args[0][2]["message"])
