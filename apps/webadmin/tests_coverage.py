"""The service-areas page shows the distances the radius is compared against.

Choosing a boundary radius blind means either promising delivery somewhere
you cannot reach or refusing somewhere you can. The table has to be
measured by the same rule the storefront uses, or the page and the live
decision drift apart and the number stops meaning anything.
"""
from decimal import Decimal

from django.test import TestCase

from apps.geo.models import Lga, ServiceArea, State
from apps.support.models import Setting
from apps.vendors.models import Market
from apps.webadmin.views.geography import _coverage_rows

UYO = (Decimal("4.9893785"), Decimal("7.9977190"))
ORON = (Decimal("4.8236"), Decimal("8.2336"))        # ~32km from Uyo
IKOT_ABASI = (Decimal("4.5667"), Decimal("7.5500"))  # ~68km


class CoverageTableTests(TestCase):
    def setUp(self):
        self.state = State.objects.create(name="Akwa Ibom")
        self.uyo = Lga.objects.create(name="Uyo", state=self.state,
                                      latitude=UYO[0], longitude=UYO[1])
        self.oron = Lga.objects.create(name="Oron", state=self.state,
                                       latitude=ORON[0], longitude=ORON[1])
        self.far = Lga.objects.create(name="Ikot Abasi", state=self.state,
                                      latitude=IKOT_ABASI[0],
                                      longitude=IKOT_ABASI[1])
        ServiceArea.objects.create(state=self.state, lga=self.uyo)
        Market.objects.create(name="Akpan Andem Market", state=self.state,
                              lga=self.uyo, latitude=UYO[0], longitude=UYO[1],
                              is_active=True)

    def test_rows_are_sorted_nearest_first(self):
        rows, _, _ = _coverage_rows(50)
        self.assertEqual([r["lga"].name for r in rows],
                         ["Uyo", "Oron", "Ikot Abasi"])

    def test_a_service_area_is_marked_as_such(self):
        rows, _, _ = _coverage_rows(50)
        uyo = next(r for r in rows if r["lga"].name == "Uyo")
        self.assertTrue(uyo["in_area"])
        self.assertTrue(uyo["served"])

    def test_the_radius_decides_the_neighbours(self):
        rows, _, _ = _coverage_rows(50)
        by_name = {r["lga"].name: r for r in rows}
        self.assertTrue(by_name["Oron"]["served"])        # ~32km
        self.assertFalse(by_name["Ikot Abasi"]["served"])  # ~68km

    def test_a_service_area_is_served_even_at_radius_zero(self):
        """Turning the allowance off must never lock out a listed LGA."""
        rows, _, _ = _coverage_rows(0)
        by_name = {r["lga"].name: r for r in rows}
        self.assertTrue(by_name["Uyo"]["served"])
        self.assertFalse(by_name["Oron"]["served"])

    def test_radius_options_show_what_each_would_reach(self):
        _, options, _ = _coverage_rows(50)
        counts = {o["km"]: o["count"] for o in options}
        self.assertEqual(counts[10], 1)    # Uyo only
        self.assertEqual(counts[40], 2)    # + Oron
        self.assertEqual(counts[75], 3)    # + Ikot Abasi

    def test_the_current_radius_is_flagged(self):
        _, options, _ = _coverage_rows(50)
        current = [o for o in options if o["current"]]
        self.assertEqual([o["km"] for o in current], [50])

    def test_lgas_without_coordinates_are_counted_not_dropped_silently(self):
        Lga.objects.create(name="Nowhere", state=self.state)
        _, _, missing = _coverage_rows(50)
        self.assertEqual(missing, 1)

    def test_no_usable_market_yields_nothing_rather_than_zeros(self):
        """Reporting 0km for everything would read as total coverage.

        Market coordinates are NOT NULL, so the realistic version of this
        is a market that is switched off or sits outside a service area.
        """
        Market.objects.all().update(is_active=False)
        rows, options, _ = _coverage_rows(50)
        self.assertEqual(rows, [])
        self.assertEqual(options, [])

    def test_states_we_do_not_operate_in_are_excluded(self):
        other = State.objects.create(name="Lagos")
        Lga.objects.create(name="Ikeja", state=other,
                           latitude=Decimal("6.6"), longitude=Decimal("3.35"))
        rows, _, _ = _coverage_rows(500)
        self.assertNotIn("Ikeja", [r["lga"].name for r in rows])

    def test_the_page_renders_with_the_table(self):
        from django.template.loader import render_to_string
        rows, options, missing = _coverage_rows(50)
        html = render_to_string("webadmin/geo/service_areas.html", {
            "areas": ServiceArea.objects.all(), "enforced": True,
            "states": State.objects.all(), "lgas": Lga.objects.all(),
            "watchlist_count": 0, "radius_km": 50,
            "coverage": rows, "radius_options": options,
            "missing_coords": missing,
        })
        self.assertIn("Coverage by distance", html)
        self.assertIn("Akpan Andem Market", html)
        self.assertIn("Oron", html)
        self.assertNotIn("{%", html)
