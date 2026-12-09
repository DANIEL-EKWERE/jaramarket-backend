"""The cart and checkout must quote the same delivery fee.

They are two different endpoints resolving "which address is this going
to?" independently. When those two answers disagree, the customer sees one
fee in the cart and another at checkout -- which is what happened here.
"""
import json

from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import Roles, User
from apps.customers.models import Address
from apps.finance.models import DeliveryFee
from apps.geo.models import Lga, State


class DeliveryFeeAddressSelectionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(email="fee@example.com",
                                        firstname="F", lastname="Ee",
                                        role=Roles.CUSTOMER, is_active=True)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

        self.state = State.objects.create(name="Akwa Ibom")
        self.cheap_lga = Lga.objects.create(name="Uyo", state=self.state)
        self.pricey_lga = Lga.objects.create(name="Eket", state=self.state)
        DeliveryFee.objects.create(state=self.state, lga=self.cheap_lga, fee=1500)
        DeliveryFee.objects.create(state=self.state, lga=self.pricey_lga, fee=3500)

    def _address(self, lga, is_default=False):
        return Address.objects.create(user=self.user, state=self.state,
                                      lga=lga, contact_address="x",
                                      phone_number="080",
                                      is_default=is_default)

    def _fee(self, **params):
        response = self.client.get("/jaram/delivery-fee", params)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)["data"]["delivery_fee"]

    def _listed_first_address(self):
        """The address the app treats as current -- it takes the first row
        the list endpoint returns."""
        response = self.client.get("/jaram/addresses")
        self.assertEqual(response.status_code, 200)
        rows = json.loads(response.content)["data"]
        return rows[0]

    def test_explicit_lga_is_priced_directly(self):
        self.assertEqual(self._fee(lga_id=self.pricey_lga.id), "3500.00")

    def test_default_address_is_used_when_nothing_is_passed(self):
        self._address(self.pricey_lga)
        self._address(self.cheap_lga, is_default=True)
        self.assertEqual(self._fee(), "1500.00")

    def test_fee_matches_the_address_the_app_shows_without_a_default(self):
        """The reported bug. With no default set, the list endpoint and the
        fee endpoint ordered their tie-break oppositely (-id vs id), so the
        cart quoted the fee for one address while the app displayed
        another."""
        self._address(self.pricey_lga)            # older row
        self._address(self.cheap_lga)             # newer row
        shown = self._listed_first_address()
        expected = "1500.00" if shown["lga_id"] == self.cheap_lga.id \
            else "3500.00"
        self.assertEqual(self._fee(), expected,
                         "fee endpoint priced a different address than the "
                         "one the app displays")

    def test_address_id_overrides_the_default(self):
        self._address(self.cheap_lga, is_default=True)
        pricey = self._address(self.pricey_lga)
        self.assertEqual(self._fee(address_id=pricey.id), "3500.00")

    def test_unconfigured_location_falls_back_rather_than_failing(self):
        other = State.objects.create(name="Nowhere")
        self.assertEqual(self._fee(state_id=other.id), "2000.00")

    def test_lga_row_beats_the_state_row(self):
        DeliveryFee.objects.create(state=self.state, lga=None, fee=9999)
        self.assertEqual(self._fee(lga_id=self.cheap_lga.id), "1500.00")


class QuotedFeeMatchesChargedFeeTests(TestCase):
    """What checkout quotes must equal what create_order charges.

    They are computed in two different places -- the /delivery-fee endpoint
    for the screen, resolve_delivery_fee() inside create_order for the
    money. Nothing forces them to agree, so this does.
    """

    def setUp(self):
        self.user = User.objects.create(email="quote@example.com",
                                        firstname="Q", lastname="Uote",
                                        role=Roles.CUSTOMER, is_active=True)
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.state = State.objects.create(name="Akwa Ibom")
        self.home = Lga.objects.create(name="Uyo", state=self.state)
        self.other = Lga.objects.create(name="Eket", state=self.state)
        DeliveryFee.objects.create(state=self.state, lga=self.home, fee=1500)
        DeliveryFee.objects.create(state=self.state, lga=self.other, fee=3500)

    def _address(self, lga, is_default=False):
        return Address.objects.create(user=self.user, state=self.state,
                                      lga=lga, contact_address="x",
                                      phone_number="080",
                                      is_default=is_default,
                                      latitude=5.03, longitude=7.91)

    def _quoted(self, address_id):
        response = self.client.get("/jaram/delivery-fee",
                                   {"address_id": address_id})
        return json.loads(response.content)["data"]["delivery_fee"]

    def _charged(self, address):
        from api.services.order import resolve_delivery_fee
        return f"{resolve_delivery_fee(address.state_id, address.lga_id):.2f}"

    def test_default_address_quote_matches_the_charge(self):
        address = self._address(self.home, is_default=True)
        self.assertEqual(self._quoted(address.id), self._charged(address))

    def test_non_default_address_quote_matches_the_charge(self):
        """The gap that remained after the cart fix: choosing a non-default
        address at checkout re-prices, so the summary is not left showing
        the default address's fee while the server charges for this one."""
        self._address(self.home, is_default=True)
        chosen = self._address(self.other)
        self.assertEqual(self._quoted(chosen.id), "3500.00")
        self.assertEqual(self._quoted(chosen.id), self._charged(chosen))

    def test_quoting_by_id_ignores_which_row_sorts_first(self):
        """An explicit address_id must win outright -- that is what makes
        the checkout screen's re-price trustworthy."""
        self._address(self.other)
        chosen = self._address(self.home)
        self.assertEqual(self._quoted(chosen.id), "1500.00")
