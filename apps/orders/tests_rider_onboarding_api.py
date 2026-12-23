"""The onboarding endpoints, called over HTTP.

tests_rider_onboarding.py covers the service layer directly, which is why
a view that imported a class that does not exist still passed every test
and returned 500 to every real rider. These call the URLs the app calls.
"""
import io
from unittest.mock import patch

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


class CanSubmitTests(_Base):
    """can_submit drives the app's Submit button.

    Every required field has to be one the rider can actually fill in.
    state_id and lga_id were required here while the app's form had no
    pickers for them, so can_submit was false forever and no rider could
    submit an application at all.
    """

    def _status(self):
        return self.client.get(STATUS).json()["data"]

    def _complete(self):
        self.client.post(DETAILS, self.details_body(), format="json")
        for kind in RiderDocument.REQUIRED_KINDS:
            self.client.post(DOCUMENTS, {
                "kind": kind,
                "file": SimpleUploadedFile("d.png", _png(), "image/png"),
            }, format="multipart")

    def test_a_new_application_cannot_be_submitted(self):
        self.assertFalse(self._status()["can_submit"])

    @override_settings(MEDIA_ROOT="/tmp/ryda-test-media")
    def test_a_complete_application_can_be(self):
        self._complete()
        self.assertTrue(self._status()["can_submit"],
                        "the Submit button would be dead")

    @override_settings(MEDIA_ROOT="/tmp/ryda-test-media")
    def test_nothing_is_still_reported_missing(self):
        self._complete()
        status = self._status()
        self.assertEqual(status["missing_fields"], [])
        self.assertEqual(status["missing_documents"], [])

    def test_every_required_field_is_one_the_details_endpoint_accepts(self):
        """The guard that would have caught this.

        A field required for submission but not settable through the API
        is a dead end: the rider is told to complete something they have
        no way to send.
        """
        from api.services.rider_onboarding import REQUIRED_FIELDS

        self.client.post(DETAILS, self.details_body(), format="json")
        profile = RiderProfile.objects.get(user=self.rider)
        unsettable = [f for f in REQUIRED_FIELDS
                      if not getattr(profile, f, None)]
        self.assertEqual(unsettable, [],
                         "required but not set by a full details payload")

    def test_the_details_payload_names_every_required_field(self):
        """Mirrors what the app's form sends, so a field added to
        REQUIRED_FIELDS without a form control fails here."""
        from api.services.rider_onboarding import REQUIRED_FIELDS

        sent = set(self.details_body())
        missing = [f for f in REQUIRED_FIELDS if f not in sent]
        self.assertEqual(missing, [],
                         "required fields the sign-up form does not send")


class SavedDetailsAreReadableTests(_Base):
    """The app refills its form from this. Without the values a returning
    rider -- especially a rejected one asked to correct an answer -- gets
    a blank form and cannot see what they wrote."""

    def test_saved_values_come_back(self):
        self.client.post(DETAILS, self.details_body(), format="json")
        details = self.client.get(STATUS).json()["data"]["details"]
        self.assertEqual(details["plate_number"], "AKW-123-XY")
        self.assertEqual(details["licence_number"], "LIC-99")
        self.assertEqual(details["address"], "12 Road")

    def test_the_place_comes_back_as_both_id_and_name(self):
        """The id restores the dropdown; the name is what a person reads."""
        self.client.post(DETAILS, self.details_body(), format="json")
        details = self.client.get(STATUS).json()["data"]["details"]
        self.assertEqual(details["state_id"], self.state.id)
        self.assertEqual(details["state"], "Akwa Ibom")
        self.assertEqual(details["lga_id"], self.lga.id)
        self.assertEqual(details["lga"], "Uyo")

    def test_a_new_application_reports_blanks_not_a_crash(self):
        details = self.client.get(STATUS).json()["data"]["details"]
        self.assertIsNone(details["plate_number"])
        self.assertIsNone(details["state_id"])


@override_settings(MEDIA_ROOT="/tmp/ryda-test-media")
class LockedWhileUnderReviewTests(_Base):
    """Once an application is with the back office it stops moving.

    submit() blocked approved and suspended but not submitted, so a rider
    could press Submit again -- which reset submitted_at, the review
    queue's ordering, quietly sending them to the back of the queue they
    were already in. Details and documents were editable too, so the
    application could change underneath the person reviewing it.
    """

    def _submit(self):
        self.client.post(DETAILS, self.details_body(), format="json")
        for kind in RiderDocument.REQUIRED_KINDS:
            self.client.post(DOCUMENTS, {
                "kind": kind,
                "file": SimpleUploadedFile("d.png", _png(), "image/png"),
            }, format="multipart")
        return self.client.post(SUBMIT)

    def test_the_first_submission_is_accepted(self):
        self.assertEqual(self._submit().status_code, 200)

    def test_a_second_submission_is_refused(self):
        self._submit()
        res = self.client.post(SUBMIT)
        self.assertEqual(res.status_code, 422, res.content)
        self.assertIn("already with our team", res.json()["message"])

    def test_the_queue_position_is_not_reset(self):
        self._submit()
        first = RiderProfile.objects.get(user=self.rider).submitted_at
        self.client.post(SUBMIT)
        self.assertEqual(RiderProfile.objects.get(user=self.rider)
                         .submitted_at, first)

    def test_details_cannot_be_changed_under_the_reviewer(self):
        self._submit()
        res = self.client.post(
            DETAILS, {**self.details_body(), "plate_number": "NEW-999-ZZ"},
            format="json")
        self.assertEqual(res.status_code, 422, res.content)
        self.assertEqual(RiderProfile.objects.get(user=self.rider)
                         .plate_number, "AKW-123-XY")

    def test_documents_cannot_be_swapped_under_the_reviewer(self):
        self._submit()
        res = self.client.post(DOCUMENTS, {
            "kind": "licence",
            "file": SimpleUploadedFile("new.png", _png(), "image/png"),
        }, format="multipart")
        self.assertEqual(res.status_code, 422, res.content)

    def test_can_submit_is_false_while_under_review(self):
        """What the app's button reads."""
        self._submit()
        self.assertFalse(self.client.get(STATUS).json()["data"]["can_submit"])

    def test_a_rejected_rider_may_submit_again(self):
        """The lock is for review, not forever."""
        self._submit()
        profile = RiderProfile.objects.get(user=self.rider)
        profile.onboarding_status = RiderProfile.REJECTED
        profile.save(update_fields=["onboarding_status"])
        self.assertEqual(self.client.post(SUBMIT).status_code, 200)


@override_settings(MEDIA_ROOT="/tmp/ryda-test-media")
class VehiclePapersBundleTests(_Base):
    """Vehicle papers are a bundle in Nigeria -- registration,
    roadworthiness, insurance, hackney permit. One upload slot meant
    photographing a pile of paper in a single frame."""

    def _upload(self, kind="vehicle_papers"):
        return self.client.post(DOCUMENTS, {
            "kind": kind,
            "file": SimpleUploadedFile("v.png", _png(), "image/png"),
        }, format="multipart")

    def _group(self, kind="vehicle_papers"):
        documents = self.client.get(STATUS).json()["data"]["documents"]
        return next(d for d in documents if d["kind"] == kind)

    def test_several_papers_are_all_kept(self):
        for _ in range(3):
            self._upload()
        self.assertEqual(
            RiderDocument.objects.filter(rider=self.rider,
                                         kind="vehicle_papers").count(), 3)

    def test_they_all_come_back_in_one_group(self):
        for _ in range(3):
            self._upload()
        self.assertEqual(len(self._group()["files"]), 3)

    def test_the_group_is_marked_as_taking_several(self):
        group = self._group()
        self.assertTrue(group["multiple"])
        self.assertGreater(group["max_files"], 1)

    def test_a_single_kind_still_replaces_rather_than_piles_up(self):
        self._upload(kind="licence")
        self._upload(kind="licence")
        self.assertEqual(
            RiderDocument.objects.filter(rider=self.rider,
                                         kind="licence").count(), 1)
        self.assertFalse(self._group("licence")["multiple"])

    def test_there_is_a_limit(self):
        from api.services.rider_onboarding import MAX_FILES_PER_KIND
        for _ in range(MAX_FILES_PER_KIND):
            self._upload()
        res = self._upload()
        self.assertEqual(res.status_code, 422)
        self.assertIn("up to", res.json()["message"])

    def test_one_paper_can_be_removed(self):
        self._upload()
        self._upload()
        first = RiderDocument.objects.filter(
            rider=self.rider, kind="vehicle_papers").first()
        res = self.client.post(
            f"/api/jaram/rider/onboarding/documents/{first.id}/remove")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(
            RiderDocument.objects.filter(rider=self.rider,
                                         kind="vehicle_papers").count(), 1)

    def test_a_single_kind_cannot_be_removed(self):
        """Removing the one licence leaves a gap the rider has to notice;
        replacing it does not."""
        self._upload(kind="licence")
        doc = RiderDocument.objects.get(rider=self.rider, kind="licence")
        res = self.client.post(
            f"/api/jaram/rider/onboarding/documents/{doc.id}/remove")
        self.assertEqual(res.status_code, 422)
        self.assertIn("replacement", res.json()["message"])

    def test_another_riders_document_cannot_be_removed(self):
        other = User.objects.create(email="other@example.com", firstname="O",
                                    lastname="Ther", role=Roles.RIDER,
                                    is_active=True)
        doc = RiderDocument.objects.create(rider=other, kind="vehicle_papers",
                                           file_key="x.png")
        res = self.client.post(
            f"/api/jaram/rider/onboarding/documents/{doc.id}/remove")
        self.assertEqual(res.status_code, 422)
        self.assertTrue(RiderDocument.objects.filter(id=doc.id).exists())


@override_settings(MEDIA_ROOT="/tmp/ryda-test-media",
                   MEDIA_BASE_URL="https://cdn.example.com")
class DocumentPreviewTests(_Base):
    """The app shows these back to the rider.

    Riders photograph documents on the street with no way to tell a usable
    shot from a blurred one until a reviewer rejects it days later. The
    payload carried no URL at all, so nothing could be shown.
    """

    def _files(self, kind="licence"):
        documents = self.client.get(STATUS).json()["data"]["documents"]
        group = next(d for d in documents if d["kind"] == kind)
        return group["files"]

    def _upload(self, kind="licence"):
        return self.client.post(DOCUMENTS, {
            "kind": kind,
            "file": SimpleUploadedFile("l.png", _png(), "image/png"),
        }, format="multipart")

    def test_an_uploaded_document_has_a_viewable_url(self):
        self._upload()
        files = self._files()
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0]["url"].startswith("http"),
                        "Image.network needs an absolute URL")

    def test_an_s3_key_is_prefixed_with_the_media_base(self):
        """What production stores: a relative key, which is only useful to
        the app once the bucket URL is in front of it."""
        RiderDocument.objects.create(rider=self.rider, kind="nin",
                                     file_key="rider-documents/abc.jpg")
        self.assertEqual(self._files("nin")[0]["url"],
                         "https://cdn.example.com/rider-documents/abc.jpg")

    def test_an_absolute_url_is_not_prefixed_twice(self):
        """What local dev stores. Prefixing it again would 404."""
        RiderDocument.objects.create(
            rider=self.rider, kind="photo",
            file_key="http://localhost:8000/media/rider-documents/a.jpg")
        self.assertEqual(
            self._files("photo")[0]["url"],
            "http://localhost:8000/media/rider-documents/a.jpg")

    def test_each_file_carries_its_own_id_for_removal(self):
        self._upload()
        doc = RiderDocument.objects.get(rider=self.rider, kind="licence")
        self.assertEqual(self._files()[0]["id"], doc.id)

    def test_nothing_uploaded_means_no_files(self):
        self.assertEqual(self._files(), [])

    @override_settings(MEDIA_BASE_URL="")
    def test_a_missing_media_base_does_not_crash_the_screen(self):
        """It degrades to a relative key rather than taking the whole
        onboarding screen down."""
        self._upload()
        res = self.client.get(STATUS)
        self.assertEqual(res.status_code, 200)
        self.assertIsNotNone(self._files()[0]["url"])


class BundleApprovalTests(TestCase):
    """A reviewer approving a bundle has to approve every sheet.

    status was read per kind through a dict keyed by kind, which kept only
    the last row -- so approving one sheet of vehicle paper would have
    passed the bundle with the rest unreviewed.
    """

    def setUp(self):
        self.rider = User.objects.create(email="b@example.com", firstname="B",
                                         lastname="Und", role=Roles.RIDER,
                                         is_active=True)
        self.reviewer = User.objects.create(email="rev@example.com",
                                            firstname="R", lastname="Ev",
                                            role=Roles.SUPER_ADMIN,
                                            is_active=True)
        state = State.objects.create(name="Akwa Ibom")
        lga = Lga.objects.create(name="Uyo", state=state)
        from api.services import rider_onboarding as onboarding
        from datetime import date
        onboarding.save_details(self.rider, {
            "vehicle_type": RiderProfile.MOTORCYCLE,
            "plate_number": "AKW-1", "licence_number": "L-1",
            "licence_expiry": date(2030, 1, 1), "address": "1 Road",
            "next_of_kin_name": "K", "next_of_kin_phone": "080",
            "state_id": state.id, "lga_id": lga.id})
        for kind in (RiderDocument.LICENCE, RiderDocument.NIN,
                     RiderDocument.PHOTO):
            onboarding.attach_document(self.rider, kind, f"{kind}.png")
        # Three sheets of vehicle paper.
        for n in range(3):
            onboarding.attach_document(self.rider,
                                       RiderDocument.VEHICLE_PAPERS,
                                       f"paper{n}.png")
        onboarding.submit(self.rider)

    def _approve_all_but_one_paper(self):
        from api.services import rider_onboarding as onboarding
        papers = list(RiderDocument.objects.filter(
            rider=self.rider, kind=RiderDocument.VEHICLE_PAPERS))
        for doc in RiderDocument.objects.filter(rider=self.rider):
            if doc.id == papers[-1].id:
                continue
            onboarding.review_document(self.reviewer, doc.id, approve=True)
        return papers[-1]

    def test_approval_is_refused_while_one_sheet_is_unreviewed(self):
        from api.services import rider_onboarding as onboarding
        self._approve_all_but_one_paper()
        with self.assertRaises(onboarding.OnboardingError):
            onboarding.decide(self.reviewer, self.rider, approve=True)

    def test_the_rider_is_not_verified_by_that_attempt(self):
        from api.services import rider_onboarding as onboarding
        self._approve_all_but_one_paper()
        try:
            onboarding.decide(self.reviewer, self.rider, approve=True)
        except onboarding.OnboardingError:
            pass
        self.assertFalse(
            RiderProfile.objects.get(user=self.rider).is_verified)

    def test_approval_succeeds_once_every_sheet_is_approved(self):
        from api.services import rider_onboarding as onboarding
        last = self._approve_all_but_one_paper()
        onboarding.review_document(self.reviewer, last.id, approve=True)
        onboarding.decide(self.reviewer, self.rider, approve=True)
        self.assertTrue(
            RiderProfile.objects.get(user=self.rider).is_verified)


class DecisionNotifiesTheRiderTests(TestCase):
    """A decision the rider is never told about.

    decide() changed the status and stopped. The app's own banner said
    "you will be told as soon as this is decided", and nothing told them --
    an approved rider sat on "Under review" until they restarted the app.
    """

    def setUp(self):
        self.rider = User.objects.create(email="n@example.com", firstname="N",
                                         lastname="Oti", role=Roles.RIDER,
                                         is_active=True)
        self.reviewer = User.objects.create(email="rev2@example.com",
                                            firstname="R", lastname="Ev",
                                            role=Roles.SUPER_ADMIN,
                                            is_active=True)
        from api.services import rider_onboarding as onboarding
        from datetime import date
        state = State.objects.create(name="Akwa Ibom")
        lga = Lga.objects.create(name="Uyo", state=state)
        onboarding.save_details(self.rider, {
            "vehicle_type": RiderProfile.MOTORCYCLE,
            "plate_number": "AK-9", "licence_number": "L-9",
            "licence_expiry": date(2030, 1, 1), "address": "9 Road",
            "next_of_kin_name": "K", "next_of_kin_phone": "080",
            "state_id": state.id, "lga_id": lga.id})
        for kind in RiderDocument.REQUIRED_KINDS:
            onboarding.attach_document(self.rider, kind, f"{kind}.png")
        onboarding.submit(self.rider)

    def _decide(self, approve, reason=None):
        """Runs the on_commit hook, which a plain TestCase would swallow."""
        from api.services import rider_onboarding as onboarding
        sent = []
        with patch("api.notifications.notify",
                   side_effect=lambda u, t, p, **k: sent.append((u, t, p))):
            with self.captureOnCommitCallbacks(execute=True):
                if approve:
                    for doc in RiderDocument.objects.filter(rider=self.rider):
                        onboarding.review_document(self.reviewer, doc.id,
                                                   approve=True)
                onboarding.decide(self.reviewer, self.rider, approve=approve,
                                  reason=reason)
        return sent

    def test_approval_tells_the_rider(self):
        sent = self._decide(approve=True)
        self.assertEqual(len(sent), 1, "the rider was told nothing")
        user, kind, payload = sent[0]
        self.assertEqual(user, self.rider)
        self.assertEqual(kind, "RiderApplicationNotification")

    def test_approval_says_what_they_can_now_do(self):
        _, _, payload = self._decide(approve=True)[0]
        self.assertIn("go online", payload["message"])
        self.assertEqual(payload["status"], "approved")

    def test_rejection_carries_the_reason_the_reviewer_gave(self):
        sent = self._decide(approve=False, reason="Licence photo is blurred")
        _, _, payload = sent[0]
        self.assertEqual(payload["message"], "Licence photo is blurred")
        self.assertEqual(payload["status"], "rejected")

    def test_the_payload_carries_the_status_for_the_app_to_route_on(self):
        """The app reads this to send an approved rider straight to the
        dashboard instead of waiting for its next poll."""
        _, _, payload = self._decide(approve=True)[0]
        self.assertEqual(payload["type"], "rider_application")
        self.assertIn("status", payload)

    def test_a_failed_push_does_not_undo_the_decision(self):
        """A reviewer's decision must not depend on a rider's phone being
        reachable."""
        from api.services import rider_onboarding as onboarding
        for doc in RiderDocument.objects.filter(rider=self.rider):
            onboarding.review_document(self.reviewer, doc.id, approve=True)
        with patch("api.notifications.notify",
                   side_effect=RuntimeError("fcm down")):
            try:
                with self.captureOnCommitCallbacks(execute=True):
                    onboarding.decide(self.reviewer, self.rider, approve=True)
            except RuntimeError:
                pass
        profile = RiderProfile.objects.get(user=self.rider)
        self.assertEqual(profile.onboarding_status, RiderProfile.APPROVED)
        self.assertTrue(profile.is_verified)
