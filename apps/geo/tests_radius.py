"""The boundary allowance can swallow a whole state.

Service areas are Uyo and Eket. Every other Akwa Ibom LGA still showed
food, which looks like the allowlist being ignored. It is not: gate 3 of
catalogue_access lets anyone within `catalogue_visibility_radius_km` of an
operating MARKET see the catalogue, on the reasoning that LGA borders are
administrative and supply is not. Akwa Ibom is about 80km across and the
radius defaults to 50km, so the exception covers the state.
"""
from django.test import TestCase

from apps.geo.models import Lga, ServiceArea, State
from apps.geo.services import catalogue_access
from apps.support.models import Setting
from apps.vendors.models import Market

UYO = (5.0377, 7.9128)
ORON = (4.8236, 8.2336)        # ~43km from Uyo -- inside the default radius


class VisibilityRadiusTests(TestCase):
    def setUp(self):
        self.state = State.objects.create(name="Akwa Ibom")
        self.uyo = Lga.objects.create(name="Uyo", state=self.state)
        self.oron = Lga.objects.create(name="Oron", state=self.state)
        ServiceArea.objects.create(state=self.state, lga=self.uyo)
        Market.objects.create(name="Uyo Main Market", state=self.state,
                              lga=self.uyo, latitude=UYO[0], longitude=UYO[1],
                              is_active=True)

    def _access_from_oron(self):
        return catalogue_access(state_id=self.state.id, lga_id=self.oron.id,
                                latitude=ORON[0], longitude=ORON[1])

    def _set_radius(self, km):
        Setting.objects.update_or_create(
            key="catalogue_visibility_radius_km", defaults={"value": str(km)})

    def test_distance_is_measured_from_the_lga_not_the_handset(self):
        """The bug: a customer standing in Uyo picked Oron as their
        delivery area and was measured 0km from the Uyo market, so every
        LGA passed at any radius.

        Oron is ~43km from Uyo, so a 10km radius must refuse it however
        close the phone is to the market.
        """
        self.oron.latitude, self.oron.longitude = ORON
        self.oron.save(update_fields=["latitude", "longitude"])
        self._set_radius(10)
        access = catalogue_access(state_id=self.state.id, lga_id=self.oron.id,
                                  latitude=UYO[0], longitude=UYO[1])
        self.assertFalse(access["visible"])
        self.assertEqual(access["measured_from"], "lga")
        self.assertGreater(access["distance_km"], 40)

    def test_a_neighbour_inside_the_radius_is_served(self):
        """The point of the allowance: Oron is 43km out, so a 100km radius
        should show it food even though only Uyo is a service area."""
        self.oron.latitude, self.oron.longitude = ORON
        self.oron.save(update_fields=["latitude", "longitude"])
        self._set_radius(100)
        access = catalogue_access(state_id=self.state.id, lga_id=self.oron.id,
                                  latitude=UYO[0], longitude=UYO[1])
        self.assertTrue(access["visible"])
        self.assertEqual(access["reason"], "within_radius")
        self.assertEqual(access["measured_from"], "lga")

    def test_an_lga_without_coordinates_falls_back_to_the_handset(self):
        """Not a regression for LGAs the backfill has not reached."""
        self.assertIsNone(self.oron.latitude)
        self._set_radius(10)
        access = catalogue_access(state_id=self.state.id, lga_id=self.oron.id,
                                  latitude=UYO[0], longitude=UYO[1])
        self.assertTrue(access["visible"])
        self.assertEqual(access["measured_from"], "device")

    def test_the_allowance_still_works_with_no_lga_at_all(self):
        """What gate 3 was written for: a new install with GPS and no
        saved address, judged purely on position."""
        access = catalogue_access(state_id=None, lga_id=None,
                                  latitude=UYO[0], longitude=UYO[1])
        self.assertTrue(access["visible"])
        self.assertEqual(access["reason"], "within_radius")

    def test_radius_zero_enforces_the_allowlist_strictly(self):
        """Radius 0 means no allowance at all: the listed LGAs and nothing
        else, whatever the distances."""
        self.oron.latitude, self.oron.longitude = ORON
        self.oron.save(update_fields=["latitude", "longitude"])
        self._set_radius(0)
        access = self._access_from_oron()
        self.assertFalse(access["visible"])
        self.assertEqual(access["reason"], "lga_not_served")
        self.assertTrue(access["message"])

    def test_zero_is_not_mistaken_for_unset(self):
        """visibility_radius_km() does `value or DEFAULT`; a stored "0"
        must survive that rather than falling back to 50."""
        from apps.geo.services import visibility_radius_km
        self._set_radius(0)
        self.assertEqual(visibility_radius_km(), 0.0)

    def test_a_small_radius_still_covers_the_serviced_lga_itself(self):
        """Turning it down must not lock out the area we do serve."""
        self._set_radius(0)
        access = catalogue_access(state_id=self.state.id, lga_id=self.uyo.id,
                                  latitude=UYO[0], longitude=UYO[1])
        self.assertTrue(access["visible"])

    def test_another_state_is_still_refused(self):
        other = State.objects.create(name="Lagos")
        lga = Lga.objects.create(name="Ikeja", state=other)
        access = catalogue_access(state_id=other.id, lga_id=lga.id,
                                  latitude=6.6, longitude=3.35)
        self.assertFalse(access["visible"])
        self.assertEqual(access["reason"], "state_not_served")
