"""What a customer is told when their order misses the dispatch window.

A real 6:44am order was answered with "We've closed for the day" -- which
describes an overnight wait to someone who is actually about an hour from
opening. The deferral itself was correct; only the words were wrong, and
these pin the two cases apart.
"""
from datetime import time

from django.test import TestCase
from django.utils import timezone

from api.services.dispatch import (AFTER_CLOSE, BEFORE_OPEN, deferral_reason,
                                   next_dispatch_time)


def at(hour, minute=0):
    """A local-time datetime today, in the project timezone (Africa/Lagos)."""
    now = timezone.localtime(timezone.now())
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


class DeferralReasonTests(TestCase):
    """Defaults are 08:00 open, 18:00 cutoff."""

    def test_early_morning_is_before_open_not_closed(self):
        """The reported bug: 06:44."""
        self.assertEqual(deferral_reason(at(6, 44)), BEFORE_OPEN)

    def test_just_before_opening_is_before_open(self):
        self.assertEqual(deferral_reason(at(7, 59)), BEFORE_OPEN)

    def test_midnight_is_before_open(self):
        """00:00 is the start of the pre-opening window, not the end of
        yesterday's closure."""
        self.assertEqual(deferral_reason(at(0, 0)), BEFORE_OPEN)

    def test_opening_time_itself_is_inside_the_window(self):
        self.assertIsNone(deferral_reason(at(8, 0)))

    def test_midday_is_inside_the_window(self):
        self.assertIsNone(deferral_reason(at(12, 0)))

    def test_cutoff_time_itself_is_closed(self):
        self.assertEqual(deferral_reason(at(18, 0)), AFTER_CLOSE)

    def test_evening_is_after_close(self):
        self.assertEqual(deferral_reason(at(19, 30)), AFTER_CLOSE)

    def test_late_night_is_after_close(self):
        self.assertEqual(deferral_reason(at(23, 59)), AFTER_CLOSE)


class ResumeTimeStillCorrectTests(TestCase):
    """The scheduling was never the bug -- guard against 'fixing' it."""

    def test_early_order_resumes_the_same_morning(self):
        resumes = next_dispatch_time(at(6, 44))
        self.assertEqual(resumes.date(), at(6, 44).date())
        self.assertEqual(resumes.time(), time(8, 0))

    def test_evening_order_resumes_next_morning(self):
        placed = at(19, 30)
        resumes = next_dispatch_time(placed)
        self.assertEqual((resumes.date() - placed.date()).days, 1)
        self.assertEqual(resumes.time(), time(8, 0))

    def test_two_orders_can_share_a_resume_time_from_opposite_sides(self):
        """Why the reason cannot be inferred from the resume time alone:
        06:44 today and 23:30 yesterday both resume at 08:00 today."""
        early = next_dispatch_time(at(6, 44))
        self.assertEqual(early.time(), time(8, 0))
        self.assertEqual(next_dispatch_time(at(23, 30)).time(), time(8, 0))
        self.assertNotEqual(deferral_reason(at(6, 44)),
                            deferral_reason(at(23, 30)))


class EmailCopyTests(TestCase):
    def _html(self, closure_lead):
        from api.email_templates import order_placed_email
        return order_placed_email("Daniel", "JRM-1", 5000.0, 3,
                                  resume_text="today at 8:00 am",
                                  closure_lead=closure_lead)

    def test_before_open_email_does_not_claim_we_closed(self):
        html = self._html("We're not open yet.")
        self.assertIn("not open yet", html)
        self.assertNotIn("closed for the day", html)

    def test_after_close_email_says_closed(self):
        html = self._html("We've closed for the day.")
        self.assertIn("closed for the day", html)

    def test_defaults_to_closed_when_not_told(self):
        """Old callers must not crash or print 'None'."""
        html = self._html(None)
        self.assertIn("closed for the day", html)
        self.assertNotIn("None", html)


class BusinessHoursTests(TestCase):
    """JaraMarket opens at 08:00 and stops dispatching at 18:00.

    Pinned deliberately. These two numbers are now quoted to customers in
    the order-placed push and email ("shopped today at 8:00 am"), so moving
    the default silently turns every one of those messages into a broken
    promise. If trading hours genuinely change, change them here too -- the
    failure should be a red test, not a confused customer.
    """

    def test_opens_at_eight(self):
        from api.services.dispatch import _dispatch_resume_time
        self.assertEqual(_dispatch_resume_time(), time(8, 0))

    def test_cutoff_at_six_in_the_evening(self):
        from api.services.dispatch import _dispatch_cutoff_time
        self.assertEqual(_dispatch_cutoff_time(), time(18, 0))

    def test_the_quoted_time_matches_the_actual_resume_time(self):
        """The customer is told an hour; dispatch must use the same one."""
        from api.services.dispatch import _dispatch_resume_time
        resumes = next_dispatch_time(at(6, 44))
        self.assertEqual(resumes.time(), _dispatch_resume_time())
        self.assertEqual(resumes.strftime("%-I:%M %p").lower(), "8:00 am")
