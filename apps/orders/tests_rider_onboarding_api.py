"""The onboarding endpoints, called over HTTP.

tests_rider_onboarding.py covers the service layer directly, which is why
a view that imported a class that does not exist still passed every test
and returned 500 to every real rider. These call the URLs the app calls.
"""
import io

from django.contrib.auth.hashers import make_password
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from api.services._base import issue_tokens
from apps.accounts.models import Roles, User
from apps.geo.models import Lga, State
from apps.orders.models import RiderDocument, RiderProfile

STATUS = "/api/jaram/rider/onboarding"
DETAILS = "/api/jaram/rider/onboarding/details"
DOCUMENTS = "/api/jaram/rider/onboarding/documents"
SUBMIT = "/api/jaram/rider/onboarding/submit"


def _png():
    """A real one-pixel PNG: the upload path checks image bytes."""
    return (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00"
            b"\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx"
            b"\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND"
            b"\xaeB`\x82")


class _Base(TestCase):
    def setUp(self):
        self.rider = User.objects.create(
            email="r@example.com", firstname="R", lastname="Ider",
            role=Roles.RIDER, is_active=True, password=make_password("x"))
        self.state = State.objects.create(name="Akwa Ibom")
        self.lga = Lga.objects.create(name="Uyo", state=self.state)
        self.client = APIClient(raise_request_exception=False)
        self.auth(self.rider)

    def auth(self, user):
        self.client.credentials(
            HTTP_AUTHORIZATION=f"Bearer {issue_tokens(user)['access_token']}")

    def details_body(self):
        return {"vehicle_type": RiderProfile.MOTORCYCLE,
                "plate_number": "AKW-123-XY", "licence_number": "LIC-99",
                "licence_expiry": "2030-01-01", "address": "12 Road",
                "next_of_kin_name": "Kin", "next_of_kin_phone": "08022",
                "state_id": self.state.id, "lga_id": self.lga.id}


class StatusEndpointTests(_Base):
    def test_a_new_rider_can_read_their_status(self):
        res = self.client.get(STATUS)
        self.assertEqual(res.status_code, 200, res.content)

    def test_it_answers_in_json(self):
        res = self.client.get(STATUS)
        self.assertEqual(res["Content-Type"].split(";")[0],
                         "application/json")

    def test_it_needs_a_token(self):
        self.client.credentials()
        self.assertEqual(self.client.get(STATUS).status_code, 401)

    def test_a_customer_cannot_read_it(self):
        other = User.objects.create(email="c@example.com", firstname="C",
                                    lastname="Ust", role=Roles.CUSTOMER,
                                    is_active=True)
        self.auth(other)
        self.assertEqual(self.client.get(STATUS).status_code, 403)


class DetailsEndpointTests(_Base):
    def test_details_save(self):
        res = self.client.post(DETAILS, self.details_body(), format="json")
        self.assertEqual(res.status_code, 200, res.content)

    def test_they_are_stored_against_the_rider(self):
        self.client.post(DETAILS, self.details_body(), format="json")
        profile = RiderProfile.objects.get(user=self.rider)
        self.assertEqual(profile.plate_number, "AKW-123-XY")
        self.assertEqual(profile.lga_id, self.lga.id)

    def test_an_empty_body_does_not_crash(self):
        res = self.client.post(DETAILS, {}, format="json")
        self.assertLess(res.status_code, 500, res.content)

    def test_rubbish_in_a_field_is_a_422_not_a_500(self):
        body = {**self.details_body(), "licence_expiry": "not-a-date"}
        res = self.client.post(DETAILS, body, format="json")
        self.assertLess(res.status_code, 500, res.content)


@override_settings(MEDIA_ROOT="/tmp/ryda-test-media")
class DocumentEndpointTests(_Base):
    def _upload(self, kind="licence"):
        return self.client.post(DOCUMENTS, {
            "kind": kind,
            "file": SimpleUploadedFile("l.png", _png(), "image/png"),
        }, format="multipart")

    def test_a_document_uploads(self):
        res = self._upload()
        self.assertEqual(res.status_code, 200, res.content)

    def test_it_is_recorded_as_pending_review(self):
        self._upload()
        doc = RiderDocument.objects.get(rider=self.rider, kind="licence")
        self.assertEqual(doc.status, RiderDocument.PENDING)

    def test_a_missing_file_is_a_422(self):
        res = self.client.post(DOCUMENTS, {"kind": "licence"},
                               format="multipart")
        self.assertEqual(res.status_code, 422)

    def test_an_unknown_kind_is_not_a_500(self):
        res = self._upload(kind="passport_of_some_kind")
        self.assertLess(res.status_code, 500, res.content)

    def test_re_uploading_replaces_rather_than_duplicates(self):
        self._upload()
        self._upload()
        self.assertEqual(
            RiderDocument.objects.filter(rider=self.rider,
                                         kind="licence").count(), 1)


@override_settings(MEDIA_ROOT="/tmp/ryda-test-media")
class SubmitEndpointTests(_Base):
    def test_submitting_too_early_is_a_422_listing_what_is_missing(self):
        res = self.client.post(SUBMIT)
        self.assertEqual(res.status_code, 422, res.content)

    def test_a_complete_application_submits(self):
        self.client.post(DETAILS, self.details_body(), format="json")
        for kind in RiderDocument.REQUIRED_KINDS:
            self.client.post(DOCUMENTS, {
                "kind": kind,
                "file": SimpleUploadedFile("d.png", _png(), "image/png"),
            }, format="multipart")
        res = self.client.post(SUBMIT)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(
            RiderProfile.objects.get(user=self.rider).onboarding_status,
            RiderProfile.SUBMITTED)

    def test_submitting_cannot_verify_the_rider(self):
        self.client.post(DETAILS, self.details_body(), format="json")
        for kind in RiderDocument.REQUIRED_KINDS:
            self.client.post(DOCUMENTS, {
                "kind": kind,
                "file": SimpleUploadedFile("d.png", _png(), "image/png"),
            }, format="multipart")
        self.client.post(SUBMIT)
        self.assertFalse(
            RiderProfile.objects.get(user=self.rider).is_verified)


class DetailsValidationTests(_Base):
    """Values a rider can type that the model cannot store.

    Each of these reached the database and came back as a 500, which the
    app reports as "We're having trouble on our end" -- our fault, by the
    look of it, for their typo.
    """

    def _post(self, **overrides):
        return self.client.post(DETAILS, {**self.details_body(), **overrides},
                                format="json")

    def test_a_bad_date_names_the_field_and_shows_the_format(self):
        res = self._post(licence_expiry="31/01/2030")
        self.assertEqual(res.status_code, 422, res.content)
        self.assertIn("2030-01-31", res.json()["message"])

    def test_a_date_with_a_timestamp_is_accepted(self):
        """Some pickers send a full timestamp."""
        res = self._post(licence_expiry="2030-01-31T00:00:00Z")
        self.assertEqual(res.status_code, 200, res.content)

    def test_an_unknown_vehicle_type_lists_the_real_ones(self):
        res = self._post(vehicle_type="helicopter")
        self.assertEqual(res.status_code, 422)
        self.assertIn("motorcycle", res.json()["message"])

    def test_a_state_that_does_not_exist_is_not_a_500(self):
        res = self._post(state_id=999999)
        self.assertEqual(res.status_code, 422, res.content)

    def test_an_lga_that_does_not_exist_is_not_a_500(self):
        res = self._post(lga_id=999999)
        self.assertEqual(res.status_code, 422, res.content)

    def test_a_non_numeric_id_is_not_a_500(self):
        res = self._post(state_id="Akwa Ibom")
        self.assertEqual(res.status_code, 422, res.content)

    def test_clearing_a_field_is_still_allowed(self):
        """Blanking an optional field is not the same as sending rubbish."""
        res = self._post(vehicle_model="")
        self.assertEqual(res.status_code, 200, res.content)

    def test_no_failure_here_ever_renders_html(self):
        for res in (self._post(licence_expiry="nope"),
                    self._post(vehicle_type="helicopter"),
                    self._post(state_id=999999)):
            self.assertEqual(res["Content-Type"].split(";")[0],
                             "application/json")
