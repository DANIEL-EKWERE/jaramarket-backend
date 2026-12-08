"""End-to-end check of the two new rider endpoints.

The service tests cover the rules; these cover the wire contract the ryda
app actually parses -- field names, and the fact that Pass is reachable by
the exact URL the app builds.
"""
import json

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Roles, User
from apps.orders.tests_rider import make_rider, make_upcoming


class IncomingApiTests(TestCase):
    def setUp(self):
        self.rider = make_rider("api-incoming@example.com")
        self.client = APIClient()
        self.client.force_authenticate(user=self.rider)

    def test_incoming_returns_the_fields_the_app_reads(self):
        now = timezone.now()
        make_upcoming("API-INC", "processing",
                      deadlines=[now + timezone.timedelta(minutes=30)])
        response = self.client.get("/jaram/rider/deliveries/incoming")
        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.content)
        self.assertTrue(payload["status"])
        item = payload["data"]["items"][0]
        for field in ("order_id", "reference", "stage", "delivery_area",
                      "item_count", "total", "placed_at",
                      "ready_estimate_at"):
            self.assertIn(field, item, f"app parses {field}")
        self.assertEqual(item["stage"], "Vendors shopping")
        self.assertIsNotNone(item["ready_estimate_at"])

    def test_placed_at_present_without_an_estimate(self):
        """Before any vendor accepts, the app falls back to the placed
        time -- so that field must never be null."""
        make_upcoming("API-PEND", "pending")
        payload = json.loads(
            self.client.get("/jaram/rider/deliveries/incoming").content)
        item = payload["data"]["items"][0]
        self.assertIsNotNone(item["placed_at"])
        self.assertIsNone(item["ready_estimate_at"])

    def test_pass_endpoint_hides_it(self):
        order = make_upcoming("API-PASS", "pending")
        response = self.client.post(f"/jaram/rider/incoming/{order.id}/pass")
        self.assertEqual(response.status_code, 200)
        payload = json.loads(
            self.client.get("/jaram/rider/deliveries/incoming").content)
        refs = [i["reference"] for i in payload["data"]["items"]]
        self.assertNotIn("API-PASS", refs)

    def test_non_rider_is_refused(self):
        customer = User.objects.create(email="nosy@example.com",
                                       firstname="N", lastname="O",
                                       role=Roles.CUSTOMER, is_active=True)
        client = APIClient()
        client.force_authenticate(user=customer)
        self.assertEqual(
            client.get("/jaram/rider/deliveries/incoming").status_code, 403)
