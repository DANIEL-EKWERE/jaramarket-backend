"""Tests for customer addresses."""
import json

from django.test import TestCase

class AddressDetailTests(TestCase):
    """Editing an address must change that row, not add another one."""

    def setUp(self):
        from api.services._base import issue_tokens
        from apps.accounts.models import Roles, User
        from apps.customers.models import Address
        from apps.geo.models import Country, Lga, State

        self.state = State.objects.create(name="Addr State")
        self.lga = Lga.objects.create(state=self.state, name="Addr Lga")
        self.country = Country.objects.create(name="Addr Country")

        self.user = User.objects.create(email="owner@example.com",
                                        firstname="O", lastname="W",
                                        role=Roles.CUSTOMER, is_active=True)
        self.other = User.objects.create(email="other@example.com",
                                         firstname="X", lastname="Y",
                                         role=Roles.CUSTOMER, is_active=True)
        self.token = issue_tokens(self.user)["access_token"]
        self.address = Address.objects.create(
            user=self.user, country=self.country, state=self.state,
            lga=self.lga, contact_address="12 Old Road",
            phone_number="08011112222", is_default=True)
        self.theirs = Address.objects.create(
            user=self.other, country=self.country, state=self.state,
            lga=self.lga, contact_address="Someone else's house",
            phone_number="08099998888")

    def auth(self):
        return {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}

    def test_update_changes_the_row_rather_than_adding_one(self):
        from apps.customers.models import Address

        before = Address.objects.filter(user=self.user).count()
        response = self.client.patch(
            f"/jaram/addresses/{self.address.id}",
            data=json.dumps({"contact_address": "99 New Street",
                             "latitude": "5.03", "longitude": "7.91"}),
            content_type="application/json", **self.auth())
        self.assertEqual(response.status_code, 200)

        self.address.refresh_from_db()
        self.assertEqual(self.address.contact_address, "99 New Street")
        self.assertEqual(Address.objects.filter(user=self.user).count(), before)

    def test_partial_update_keeps_untouched_fields(self):
        self.client.patch(
            f"/jaram/addresses/{self.address.id}",
            data=json.dumps({"contact_address": "Only this changed"}),
            content_type="application/json", **self.auth())
        self.address.refresh_from_db()
        self.assertEqual(self.address.phone_number, "08011112222")
        self.assertEqual(self.address.lga_id, self.lga.id)

    def test_cannot_touch_another_customers_address(self):
        response = self.client.patch(
            f"/jaram/addresses/{self.theirs.id}",
            data=json.dumps({"contact_address": "hijacked"}),
            content_type="application/json", **self.auth())
        # 404, not 403: a 403 would confirm the row exists.
        self.assertEqual(response.status_code, 404)
        self.theirs.refresh_from_db()
        self.assertEqual(self.theirs.contact_address, "Someone else's house")

    def test_only_one_address_stays_default(self):
        from apps.customers.models import Address

        second = Address.objects.create(
            user=self.user, country=self.country, state=self.state,
            lga=self.lga, contact_address="Second", phone_number="0803",
            is_default=False)
        self.client.patch(
            f"/jaram/addresses/{second.id}",
            data=json.dumps({"is_default": True}),
            content_type="application/json", **self.auth())
        self.address.refresh_from_db()
        second.refresh_from_db()
        self.assertTrue(second.is_default)
        self.assertFalse(self.address.is_default)

    def test_newest_or_default_comes_back_first(self):
        rows = self.client.get("/jaram/addresses", **self.auth()).json()["data"]
        self.assertEqual(rows[0]["id"], self.address.id)
