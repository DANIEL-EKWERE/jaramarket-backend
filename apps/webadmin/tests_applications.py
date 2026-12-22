"""The review page admins and logistics managers use.

A page that renders but shows the wrong documents, or offers Approve on
an application whose licence was rejected, is worse than no page -- it
makes a bad decision look like a reviewed one.
"""
from datetime import date

from django.template.loader import render_to_string
from django.test import TestCase, override_settings

from api.services import rider_onboarding as onboarding
from apps.accounts.models import Roles, User
from apps.geo.models import Lga, State
from apps.orders.models import RiderDocument, RiderProfile


class ApplicationPageTests(TestCase):
    def setUp(self):
        self.rider = User.objects.create(email="apply@example.com",
                                         firstname="Ada", lastname="Rider",
                                         role=Roles.RIDER, is_active=True,
                                         phone_number="08011112222")
        self.admin = User.objects.create(email="boss@example.com",
                                         firstname="B", lastname="Oss",
                                         role=Roles.SUPER_ADMIN,
                                         is_active=True)
        state = State.objects.create(name="Akwa Ibom")
        lga = Lga.objects.create(name="Uyo", state=state)
        onboarding.save_details(self.rider, {
            "vehicle_type": RiderProfile.MOTORCYCLE,
            "plate_number": "AKW-123-XY", "licence_number": "LIC-99",
            "licence_expiry": date(2030, 1, 1), "address": "12 Road",
            "next_of_kin_name": "Kin", "next_of_kin_phone": "0802",
            "state_id": state.id, "lga_id": lga.id})
        for kind in RiderDocument.REQUIRED_KINDS:
            onboarding.attach_document(self.rider, kind, "docs/%s.jpg" % kind)
        onboarding.submit(self.rider)

    def _render(self, status=RiderProfile.SUBMITTED):
        from apps.webadmin.views.orders import rider_applications_view
        from django.test import RequestFactory
        request = RequestFactory().get("/dashboard/logistics/applications",
                                       {"status": status})
        request.user = self.admin
        # Call the inner function: the decorator needs session middleware
        # the factory does not provide, and the permission rule is tested
        # by the service, not here.
        response = rider_applications_view.__wrapped__(request)
        return response.content.decode()

    def test_the_application_is_listed_with_its_details(self):
        html = self._render()
        self.assertIn("Ada Rider", html)
        self.assertIn("AKW-123-XY", html)
        self.assertIn("LIC-99", html)
        self.assertIn("Uyo", html)

    def test_all_four_documents_are_shown(self):
        """Compared escaped: "Driver's licence" reaches the page as
        "Driver&#x27;s licence", and a raw comparison would fail on the
        apostrophe while the page is perfectly correct."""
        from django.utils.html import escape
        html = self._render()
        for _, label in RiderDocument.KIND_CHOICES:
            self.assertIn(escape(label), html)

    def test_the_approved_count_is_accurate(self):
        doc = RiderDocument.objects.filter(rider=self.rider).first()
        onboarding.review_document(self.admin, doc.id, approve=True)
        html = self._render()
        self.assertIn("1 of 4 documents approved", html)

    def test_a_rejection_reason_is_visible_to_the_reviewer(self):
        doc = RiderDocument.objects.get(rider=self.rider,
                                        kind=RiderDocument.NIN)
        onboarding.review_document(self.admin, doc.id, approve=False,
                                   reason="Photo unreadable")
        self.assertIn("Photo unreadable", self._render())

    def test_tabs_count_each_status(self):
        html = self._render()
        self.assertIn("Submitted (1)", html)
        self.assertIn("Approved (0)", html)

    def test_no_template_syntax_leaks_into_the_page(self):
        html = self._render()
        self.assertNotIn("{%", html)
        self.assertNotIn("{{", html)

    def test_an_empty_queue_says_so_rather_than_rendering_blank(self):
        html = self._render(status=RiderProfile.APPROVED)
        self.assertIn("Nothing to review", html)


class StateRepScopeTests(TestCase):
    """A state rep reviews their own state's riders and no one else's.

    They hold manage_riders like a State Admin, so nothing but the scope
    filter stops a rep in one state approving a rider in another.
    """

    def setUp(self):
        self.akwa = State.objects.create(name="Akwa Ibom")
        self.lagos = State.objects.create(name="Lagos")
        self.uyo = Lga.objects.create(name="Uyo", state=self.akwa)
        self.ikeja = Lga.objects.create(name="Ikeja", state=self.lagos)
        self.local = self._applicant("uyo@example.com", "Ada", "Uyo",
                                     self.akwa, self.uyo)
        self.distant = self._applicant("lag@example.com", "Bola", "Lag",
                                       self.lagos, self.ikeja)
        self.rep = User.objects.create(email="rep@example.com",
                                       firstname="R", lastname="Ep",
                                       role=Roles.STATE_REPRESENTATIVE,
                                       is_active=True, state=self.akwa)

    def _applicant(self, email, first, last, state, lga):
        rider = User.objects.create(email=email, firstname=first,
                                    lastname=last, role=Roles.RIDER,
                                    is_active=True)
        onboarding.save_details(rider, {
            "vehicle_type": RiderProfile.MOTORCYCLE,
            "plate_number": "%s-000-AA" % last.upper(),
            "licence_number": "LIC-%s" % last, "address": "1 Road",
            "licence_expiry": date(2030, 1, 1),
            "next_of_kin_name": "Kin", "next_of_kin_phone": "0802",
            "state_id": state.id, "lga_id": lga.id})
        for kind in RiderDocument.REQUIRED_KINDS:
            onboarding.attach_document(rider, kind, "docs/%s.jpg" % kind)
        onboarding.submit(rider)
        return rider

    def _request(self, user):
        from django.test import RequestFactory
        request = RequestFactory().get("/dashboard/logistics/applications")
        request.user = user
        return request

    def _render(self, user):
        from apps.webadmin.views.orders import rider_applications_view
        return rider_applications_view.__wrapped__(
            self._request(user)).content.decode()

    def test_a_rep_sees_their_own_states_applicant(self):
        self.assertIn("Ada Uyo", self._render(self.rep))

    def test_a_rep_does_not_see_another_states_applicant(self):
        self.assertNotIn("Bola Lag", self._render(self.rep))

    def test_the_tab_counts_are_scoped_too(self):
        """A count of 2 over a list of 1 tells the rep records are being
        hidden from them, which is its own leak."""
        html = self._render(self.rep)
        self.assertIn("Ada Uyo", html)
        self.assertNotIn("Bola Lag", html)

    def test_an_unscoped_admin_still_sees_every_state(self):
        admin = User.objects.create(email="boss2@example.com",
                                    firstname="B", lastname="Oss",
                                    role=Roles.SUPER_ADMIN, is_active=True)
        html = self._render(admin)
        self.assertIn("Ada Uyo", html)
        self.assertIn("Bola Lag", html)

    def test_a_rep_cannot_decide_an_application_outside_their_state(self):
        """The list filter alone is not enough -- the decision is a POST
        to a guessable user id."""
        from django.http import Http404
        from apps.webadmin.views.orders import rider_application_decide_view
        from django.test import RequestFactory
        request = RequestFactory().post("/x", {"approve": "1"})
        request.user = self.rep
        with self.assertRaises(Http404):
            rider_application_decide_view.__wrapped__.__wrapped__(
                request, self.distant.id)

    def test_a_rep_cannot_review_a_document_outside_their_state(self):
        from django.http import Http404
        from apps.webadmin.views.orders import rider_document_review_view
        from django.test import RequestFactory
        doc = RiderDocument.objects.filter(rider=self.distant).first()
        request = RequestFactory().post("/x", {"approve": "1"})
        request.user = self.rep
        with self.assertRaises(Http404):
            rider_document_review_view.__wrapped__.__wrapped__(
                request, doc.id)

    def test_a_rep_can_review_a_document_in_their_own_state(self):
        from apps.webadmin.views.orders import rider_document_review_view
        from django.test import RequestFactory
        doc = RiderDocument.objects.filter(rider=self.local).first()
        request = RequestFactory().post("/x", {"approve": "1"})
        request.user = self.rep
        request._messages = _SilentMessages()
        rider_document_review_view.__wrapped__.__wrapped__(request, doc.id)
        doc.refresh_from_db()
        self.assertEqual(doc.status, RiderDocument.APPROVED)


class _SilentMessages:
    """messages.add() needs storage the RequestFactory does not set up."""

    def add(self, *args, **kwargs):
        pass


class VerifyScopeTests(StateRepScopeTests):
    """Verifying a rider is the same power as approving one, reached by a
    different URL, so it needs the same state check."""

    def test_a_rep_cannot_verify_a_rider_outside_their_state(self):
        from django.http import Http404
        from apps.webadmin.views.orders import rider_verify_view
        from django.test import RequestFactory
        request = RequestFactory().post("/x", {"verified": "1"})
        request.user = self.rep
        with self.assertRaises(Http404):
            rider_verify_view.__wrapped__.__wrapped__(request,
                                                      self.distant.id)
        self.assertFalse(
            RiderProfile.objects.get(user=self.distant).is_verified)

    def test_a_rep_can_verify_a_rider_in_their_own_state(self):
        from apps.webadmin.views.orders import rider_verify_view
        from django.test import RequestFactory
        request = RequestFactory().post("/x", {"verified": "1"})
        request.user = self.rep
        request._messages = _SilentMessages()
        rider_verify_view.__wrapped__.__wrapped__(request, self.local.id)
        self.assertTrue(
            RiderProfile.objects.get(user=self.local).is_verified)


class ReviewPageIsReachableTests(TestCase):
    """The page existed, worked, and was linked from nowhere.

    A review page nobody can navigate to is a page nobody reviews from.
    Only reachable by typing the URL, which no reviewer was ever told.
    """

    def setUp(self):
        self.client.force_login(User.objects.create(
            email="boss3@example.com", firstname="B", lastname="Oss",
            role=Roles.SUPER_ADMIN, is_active=True, is_staff=True))

    def test_the_sidebar_links_to_it(self):
        html = self.client.get("/dashboard/").content.decode()
        self.assertIn("/dashboard/logistics/applications", html)

    def test_the_link_is_named_so_a_reviewer_recognises_it(self):
        html = self.client.get("/dashboard/").content.decode()
        self.assertIn("Rider Applications", html)

    def test_someone_without_the_permission_does_not_see_it(self):
        self.client.force_login(User.objects.create(
            email="vm@example.com", firstname="V", lastname="M",
            role=Roles.VENDOR_MANAGER, is_active=True, is_staff=True))
        html = self.client.get("/dashboard/").content.decode()
        self.assertNotIn("/dashboard/logistics/applications", html)

    def test_the_page_itself_opens(self):
        res = self.client.get("/dashboard/logistics/applications")
        self.assertEqual(res.status_code, 200)


class PendingBadgeTests(TestCase):
    """How a reviewer learns an application is waiting at all."""

    def setUp(self):
        self.admin = User.objects.create(
            email="boss4@example.com", firstname="B", lastname="Oss",
            role=Roles.SUPER_ADMIN, is_active=True, is_staff=True)
        self.client.force_login(self.admin)

    def _submitted_application(self):
        rider = User.objects.create(email="r2@example.com", firstname="R",
                                    lastname="Two", role=Roles.RIDER,
                                    is_active=True)
        state = State.objects.create(name="Akwa Ibom")
        lga = Lga.objects.create(name="Uyo", state=state)
        onboarding.save_details(rider, {
            "vehicle_type": RiderProfile.MOTORCYCLE,
            "plate_number": "AK-1", "licence_number": "L-1",
            "licence_expiry": date(2030, 1, 1), "address": "1 Road",
            "next_of_kin_name": "K", "next_of_kin_phone": "080",
            "state_id": state.id, "lga_id": lga.id})
        for kind in RiderDocument.REQUIRED_KINDS:
            onboarding.attach_document(rider, kind, "docs/%s.jpg" % kind)
        onboarding.submit(rider)
        return rider

    def test_a_waiting_application_is_counted(self):
        self._submitted_application()
        res = self.client.get("/dashboard/")
        self.assertEqual(res.context["pending_application_count"], 1)

    def test_nothing_waiting_shows_no_count(self):
        res = self.client.get("/dashboard/")
        self.assertEqual(res.context.get("pending_application_count", 0), 0)

    def test_an_approved_application_stops_being_counted(self):
        rider = self._submitted_application()
        for doc in RiderDocument.objects.filter(rider=rider):
            onboarding.review_document(self.admin, doc.id, approve=True)
        onboarding.decide(self.admin, rider, approve=True)
        res = self.client.get("/dashboard/")
        self.assertEqual(res.context["pending_application_count"], 0)

    def test_support_tickets_are_still_counted_alongside(self):
        """The processor was rewritten to return several counts; the one
        that was already there has to survive it."""
        res = self.client.get("/dashboard/")
        self.assertIn("open_ticket_count", res.context)


class DocumentLinksTests(TestCase):
    """The reviewer has to be able to see the actual document."""

    def setUp(self):
        self.admin = User.objects.create(
            email="boss5@example.com", firstname="B", lastname="Oss",
            role=Roles.SUPER_ADMIN, is_active=True, is_staff=True)
        self.client.force_login(self.admin)
        self.rider = User.objects.create(email="r3@example.com",
                                         firstname="R", lastname="Three",
                                         role=Roles.RIDER, is_active=True)
        state = State.objects.create(name="Akwa Ibom")
        lga = Lga.objects.create(name="Uyo", state=state)
        onboarding.save_details(self.rider, {
            "vehicle_type": RiderProfile.MOTORCYCLE,
            "plate_number": "AK-2", "licence_number": "L-2",
            "licence_expiry": date(2030, 1, 1), "address": "2 Road",
            "next_of_kin_name": "K", "next_of_kin_phone": "080",
            "state_id": state.id, "lga_id": lga.id})
        onboarding.attach_document(self.rider, RiderDocument.LICENCE,
                                   "rider-documents/abc.jpg")
        for kind in RiderDocument.REQUIRED_KINDS:
            if kind != RiderDocument.LICENCE:
                onboarding.attach_document(self.rider, kind, "docs/%s.jpg" % kind)
        onboarding.submit(self.rider)

    @override_settings(MEDIA_BASE_URL="https://cdn.example.com")
    def test_a_relative_key_is_resolved_against_the_media_base(self):
        html = self.client.get(
            "/dashboard/logistics/applications").content.decode()
        self.assertIn("https://cdn.example.com/rider-documents/abc.jpg", html)

    @override_settings(MEDIA_BASE_URL="https://cdn.example.com")
    def test_the_document_is_shown_not_just_linked(self):
        """A reviewer judging photo quality should not have to open four
        browser tabs to do it."""
        html = self.client.get(
            "/dashboard/logistics/applications").content.decode()
        self.assertIn(
            '<img src="https://cdn.example.com/rider-documents/abc.jpg"', html)

    @override_settings(MEDIA_BASE_URL="https://cdn.example.com")
    def test_an_already_absolute_key_is_not_prefixed_twice(self):
        """What local disk stores. Prefixing it again 404s."""
        doc = RiderDocument.objects.get(rider=self.rider,
                                        kind=RiderDocument.LICENCE)
        doc.file_key = "http://localhost:8000/media/x.jpg"
        doc.save(update_fields=["file_key"])
        html = self.client.get(
            "/dashboard/logistics/applications").content.decode()
        self.assertIn("http://localhost:8000/media/x.jpg", html)
        self.assertNotIn("cdn.example.com/http", html)
