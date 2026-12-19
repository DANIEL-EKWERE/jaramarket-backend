"""Rider applications and their review.

The rule that matters: a rider reaches the road only when a human has
looked at every document. Everything else here protects that -- an
application cannot approve itself, a rejection has to say why, and a
rejected rider comes off the pool immediately rather than at their next
login.
"""
from datetime import date

from django.test import TestCase

from api.services import rider_onboarding as onboarding
from api.services.rider import RiderDispatchService
from apps.accounts.models import Roles, User
from apps.geo.models import Lga, State
from apps.orders.models import RiderDocument, RiderProfile


def make_user(email, role=Roles.RIDER):
    return User.objects.create(email=email, firstname="R", lastname="Ider",
                               role=role, is_active=True)


class OnboardingFlowTests(TestCase):
    def setUp(self):
        self.rider = make_user("applicant@example.com")
        self.admin = make_user("admin@example.com", Roles.SUPER_ADMIN)
        self.state = State.objects.create(name="Akwa Ibom")
        self.lga = Lga.objects.create(name="Uyo", state=self.state)

    def _complete_details(self):
        onboarding.save_details(self.rider, {
            "vehicle_type": RiderProfile.MOTORCYCLE,
            "plate_number": "AKW-123-XY", "licence_number": "LIC-99",
            "licence_expiry": date(2030, 1, 1), "address": "12 Road",
            "next_of_kin_name": "Kin", "next_of_kin_phone": "08011112222",
            "state_id": self.state.id, "lga_id": self.lga.id,
        })

    def _upload_all(self):
        for kind in RiderDocument.REQUIRED_KINDS:
            onboarding.attach_document(self.rider, kind,
                                       "rider-documents/%s.jpg" % kind)

    def _approve_all_documents(self):
        for doc in RiderDocument.objects.filter(rider=self.rider):
            onboarding.review_document(self.admin, doc.id, approve=True)

    def test_a_new_rider_starts_as_a_draft(self):
        payload = onboarding.status_payload(self.rider)
        self.assertEqual(payload["status"], RiderProfile.DRAFT)
        self.assertFalse(payload["can_submit"])
        self.assertEqual(len(payload["documents"]), 4)

    def test_cannot_submit_without_details(self):
        self._upload_all()
        with self.assertRaises(onboarding.OnboardingError) as caught:
            onboarding.submit(self.rider)
        self.assertIn("complete", str(caught.exception).lower())

    def test_cannot_submit_without_every_document(self):
        self._complete_details()
        onboarding.attach_document(self.rider, RiderDocument.LICENCE, "a.jpg")
        with self.assertRaises(onboarding.OnboardingError) as caught:
            onboarding.submit(self.rider)
        self.assertIn("upload", str(caught.exception).lower())

    def test_a_complete_application_submits(self):
        self._complete_details()
        self._upload_all()
        profile = onboarding.submit(self.rider)
        self.assertEqual(profile.onboarding_status, RiderProfile.SUBMITTED)
        self.assertIsNotNone(profile.submitted_at)
        self.assertFalse(profile.is_verified, "submitting is not approving")

    def test_approval_requires_every_document_approved(self):
        self._complete_details()
        self._upload_all()
        onboarding.submit(self.rider)
        with self.assertRaises(onboarding.OnboardingError) as caught:
            onboarding.decide(self.admin, self.rider, approve=True)
        self.assertIn("document", str(caught.exception).lower())

    def test_approval_verifies_the_rider(self):
        self._complete_details()
        self._upload_all()
        onboarding.submit(self.rider)
        self._approve_all_documents()
        profile = onboarding.decide(self.admin, self.rider, approve=True)
        self.assertEqual(profile.onboarding_status, RiderProfile.APPROVED)
        self.assertTrue(profile.is_verified)

    def test_rejection_needs_a_reason(self):
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.decide(self.admin, self.rider, approve=False)

    def test_rejection_takes_a_rider_off_the_road_at_once(self):
        """Not at their next login -- they may be online right now."""
        self._complete_details()
        self._upload_all()
        onboarding.submit(self.rider)
        self._approve_all_documents()
        onboarding.decide(self.admin, self.rider, approve=True)
        RiderProfile.objects.filter(user=self.rider).update(is_online=True)

        profile = onboarding.decide(self.admin, self.rider, approve=False,
                                    reason="Licence expired")
        self.assertFalse(profile.is_verified)
        self.assertFalse(profile.is_online)
        self.assertEqual(profile.rejection_reason, "Licence expired")

    def test_re_uploading_clears_the_rejection(self):
        self._complete_details()
        self._upload_all()
        doc = RiderDocument.objects.get(rider=self.rider,
                                        kind=RiderDocument.NIN)
        onboarding.review_document(self.admin, doc.id, approve=False,
                                   reason="Photo unreadable")
        onboarding.attach_document(self.rider, RiderDocument.NIN, "new.jpg")
        doc.refresh_from_db()
        self.assertEqual(doc.status, RiderDocument.PENDING)
        self.assertIsNone(doc.rejection_reason)
        self.assertEqual(doc.file_key, "new.jpg")

    def test_a_document_is_replaced_not_duplicated(self):
        onboarding.attach_document(self.rider, RiderDocument.PHOTO, "a.jpg")
        onboarding.attach_document(self.rider, RiderDocument.PHOTO, "b.jpg")
        self.assertEqual(RiderDocument.objects.filter(
            rider=self.rider, kind=RiderDocument.PHOTO).count(), 1)

    def test_details_are_frozen_once_approved(self):
        """Changing a plate number after approval would put an unreviewed
        vehicle on the road."""
        self._complete_details()
        self._upload_all()
        onboarding.submit(self.rider)
        self._approve_all_documents()
        onboarding.decide(self.admin, self.rider, approve=True)
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.save_details(self.rider, {"plate_number": "NEW-1"})


class ReviewPermissionTests(TestCase):
    def setUp(self):
        self.rider = make_user("r@example.com")
        self.other_rider = make_user("r2@example.com")

    def test_a_rider_cannot_approve_anyone(self):
        self.assertFalse(onboarding.can_review(self.rider))
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.decide(self.rider, self.other_rider, approve=True)

    def test_a_rider_cannot_approve_themselves(self):
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.decide(self.rider, self.rider, approve=True)

    def test_a_customer_cannot_review(self):
        customer = make_user("c@example.com", Roles.CUSTOMER)
        self.assertFalse(onboarding.can_review(customer))

    def test_admin_and_logistics_can_review(self):
        self.assertTrue(onboarding.can_review(
            make_user("a@example.com", Roles.SUPER_ADMIN)))
        self.assertTrue(onboarding.can_review(
            make_user("l@example.com", Roles.LOGISTICS)))


class DispatchGateTests(TestCase):
    """An unapproved rider must not reach work, and must be told why."""

    def setUp(self):
        self.svc = RiderDispatchService()
        self.rider = make_user("gate@example.com")

    def test_a_draft_application_cannot_take_work(self):
        ok, reason = self.svc.is_eligible(self.rider)
        self.assertFalse(ok)
        self.assertIn("application", reason.lower())

    def test_a_submitted_application_says_under_review(self):
        RiderProfile.objects.update_or_create(
            user=self.rider,
            defaults={"onboarding_status": RiderProfile.SUBMITTED})
        ok, reason = self.svc.is_eligible(self.rider)
        self.assertFalse(ok)
        self.assertIn("under review", reason.lower())

    def test_a_rejection_tells_the_rider_the_reason(self):
        RiderProfile.objects.update_or_create(
            user=self.rider,
            defaults={"onboarding_status": RiderProfile.REJECTED,
                      "rejection_reason": "Licence expired"})
        ok, reason = self.svc.is_eligible(self.rider)
        self.assertFalse(ok)
        self.assertIn("Licence expired", reason)
