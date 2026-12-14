"""The command that switches coverage enforcement on.

Two reported bugs -- food showing in cities we don't serve, and orders
accepted to them -- had one cause: an empty service_areas table means
enforcement is off and everything is permitted. The guards were already in
the code; nothing had ever been declared for them to enforce.
"""
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from apps.geo.models import Lga, ServiceArea, State
from apps.geo.services import catalogue_access, enforcement_enabled, is_serviced


class SetServiceAreasTests(TestCase):
    def setUp(self):
        self.state = State.objects.create(name="Akwa Ibom")
        self.uyo = Lga.objects.create(name="Uyo", state=self.state)
        self.oron = Lga.objects.create(name="Oron", state=self.state)

    def run_cmd(self, *args):
        out = StringIO()
        call_command("set_service_areas", *args, stdout=out, stderr=out)
        return out.getvalue()

    def test_enforcement_is_off_until_something_is_declared(self):
        self.assertFalse(enforcement_enabled())
        self.assertTrue(is_serviced(self.state.id, self.oron.id),
                        "an empty allowlist must permit everything")

    def test_adding_one_lga_turns_enforcement_on(self):
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo")
        self.assertTrue(enforcement_enabled())
        self.assertTrue(is_serviced(self.state.id, self.uyo.id))
        self.assertFalse(is_serviced(self.state.id, self.oron.id))

    def test_unserved_lga_sees_no_food(self):
        """Reported bug 1."""
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo")
        access = catalogue_access(state_id=self.state.id, lga_id=self.oron.id)
        self.assertFalse(access["visible"])
        self.assertTrue(access["message"])

    def test_served_lga_still_sees_food(self):
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo")
        access = catalogue_access(state_id=self.state.id, lga_id=self.uyo.id)
        self.assertTrue(access["visible"])

    def test_state_name_is_case_insensitive(self):
        self.run_cmd("--state", "akwa ibom", "--lga", "uyo")
        self.assertTrue(is_serviced(self.state.id, self.uyo.id))

    def test_unknown_lga_is_reported_not_silently_ignored(self):
        output = self.run_cmd("--state", "Akwa Ibom", "--lga", "Nowhere")
        self.assertIn("no LGA named", output)
        self.assertFalse(enforcement_enabled())

    def test_unknown_state_suggests_alternatives(self):
        output = self.run_cmd("--state", "Akwa Ibon", "--lga", "Uyo")
        self.assertIn("Did you mean", output)
        self.assertIn("Akwa Ibom", output)

    def test_whole_state_covers_every_lga_and_warns(self):
        output = self.run_cmd("--state", "Akwa Ibom", "--whole-state")
        self.assertTrue(is_serviced(self.state.id, self.oron.id))
        self.assertIn("EVERY LGA", output)

    def test_remove_deactivates(self):
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo")
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo", "--remove")
        self.assertFalse(
            ServiceArea.objects.filter(is_active=True).exists())

    def test_adding_twice_is_idempotent(self):
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo")
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo")
        self.assertEqual(
            ServiceArea.objects.filter(state=self.state, lga=self.uyo).count(),
            1)

    def test_re_adding_a_removed_area_reactivates_it(self):
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo")
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo", "--remove")
        self.run_cmd("--state", "Akwa Ibom", "--lga", "Uyo")
        self.assertTrue(is_serviced(self.state.id, self.uyo.id))
