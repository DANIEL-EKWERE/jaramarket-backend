"""An order must never be deliverable somewhere we do not operate.

A customer browsed from a city we serve, changed the delivery address at
checkout to one we do not, and the order went through. Browsing is gated on
where you are SHOPPING from; the order is gated on where it is GOING. Those
are different places the moment the address changes, so the order-time check
is the only one that can catch this.
"""
from django.test import TestCase

from apps.accounts.models import Roles, User
from apps.customers.models import Address
from apps.geo.models import Lga, ServiceArea, State
from apps.geo.services import LocationNotServiced, catalogue_access, is_serviced


class ServiceAreaGuardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(email="guard@example.com",
                                        firstname="G", lastname="Uard",
                                        role=Roles.CUSTOMER, is_active=True)
        self.state = State.objects.create(name="Akwa Ibom")
        self.served = Lga.objects.create(name="Uyo", state=self.state)
        self.unserved = Lga.objects.create(name="Oron", state=self.state)
        self.far_state = State.objects.create(name="Kano")
        self.far_lga = Lga.objects.create(name="Dala", state=self.far_state)

    def _address(self, state, lga, lat=5.03, lng=7.91):
        return Address.objects.create(user=self.user, state=state, lga=lga,
                                      contact_address="somewhere",
                                      phone_number="080",
                                      latitude=lat, longitude=lng)

    def _place(self, address):
        from api.services.order import OrderService
        return OrderService().create_order(self.user, {
            "address_id": address.id, "items": [], "vat": 0,
        })

    def test_enforcement_off_allows_everything(self):
        """Documents the most likely explanation: with no active service
        area rows, nothing is restricted at all."""
        self.assertFalse(ServiceArea.objects.filter(is_active=True).exists())
        self.assertTrue(is_serviced(self.far_state.id, self.far_lga.id))

    def test_unserved_lga_is_refused_once_lgas_are_listed(self):
        ServiceArea.objects.create(state=self.state, lga=self.served)
        address = self._address(self.state, self.unserved)
        with self.assertRaises(LocationNotServiced):
            self._place(address)

    def test_served_lga_passes_the_guard(self):
        """Must fail for a reason OTHER than location -- an empty cart. If
        it raised LocationNotServiced the guard would be over-blocking."""
        ServiceArea.objects.create(state=self.state, lga=self.served)
        address = self._address(self.state, self.served)
        with self.assertRaises(Exception) as caught:
            self._place(address)
        self.assertNotIsInstance(caught.exception, LocationNotServiced)

    def test_unserved_state_is_refused(self):
        ServiceArea.objects.create(state=self.state, lga=self.served)
        address = self._address(self.far_state, self.far_lga,
                                lat=12.0, lng=8.5)
        with self.assertRaises(LocationNotServiced):
            self._place(address)

    def test_address_without_an_lga_is_refused_while_enforcing(self):
        """The hole a state-wide row opens: with no LGA on the address,
        a whole-state row covers it wherever it actually is."""
        ServiceArea.objects.create(state=self.state, lga=None)
        address = self._address(self.state, None)
        with self.assertRaises(LocationNotServiced) as caught:
            self._place(address)
        self.assertIn("local government area", str(caught.exception).lower())

    def test_statewide_row_still_covers_a_named_lga(self):
        """Not over-tightened: a whole-state row is a deliberate admin
        choice and must keep working for addresses that name their LGA."""
        ServiceArea.objects.create(state=self.state, lga=None)
        self.assertTrue(is_serviced(self.state.id, self.unserved.id))

    def test_browsing_and_ordering_agree(self):
        """The two used different functions. Whatever the catalogue says
        about a location, ordering to it must say the same."""
        ServiceArea.objects.create(state=self.state, lga=self.served)
        for lga in (self.served, self.unserved):
            access = catalogue_access(state_id=self.state.id, lga_id=lga.id,
                                      latitude=5.03, longitude=7.91)
            address = self._address(self.state, lga)
            try:
                self._place(address)
                refused = False
            except LocationNotServiced:
                refused = True
            except Exception:
                refused = False      # failed for some non-location reason
            self.assertEqual(access["visible"], not refused,
                             f"{lga.name}: catalogue says "
                             f"visible={access['visible']} but ordering "
                             f"refused={refused}")
