"""Rider dispatch tests.

Covers the spec's required cases that apply to a hub-consolidation flow.
The concurrency test is the important one: it runs two real riders against
one job in two real threads on two real database connections, because a
sequential test would pass even if the locking were wrong.
"""
import threading

from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature  # noqa: F401
from unittest import skipUnless
from django.utils import timezone

from api.services.rider import RiderDispatchService
from apps.accounts.models import Roles, User
from apps.customers.models import Address
from apps.geo.models import State
from apps.orders.models import Delivery, DeliveryEvent, RiderProfile


def make_rider(email, *, verified=True, online=True):
    user = User.objects.create(email=email, firstname="R", lastname="Ider",
                               role=Roles.RIDER, is_active=True)
    RiderProfile.objects.create(user=user, is_verified=verified,
                                is_online=online)
    return user


def make_delivery(reference="RID-1"):
    from apps.orders.models import Order
    state = State.objects.create(name=f"S-{reference}")
    customer = User.objects.create(email=f"c-{reference}@example.com",
                                   firstname="C", lastname="X",
                                   role=Roles.CUSTOMER, is_active=True)
    address = Address.objects.create(user=customer, state=state,
                                     contact_address="1 Road",
                                     phone_number="080")
    order = Order.objects.create(user=customer, address=address,
                                 reference=reference, status="completed",
                                 total=0, order_date=timezone.now())
    return Delivery.objects.create(order=order, status=Delivery.AVAILABLE)


class RiderEligibilityTests(TestCase):
    """Spec TEST 2: offline or unverified riders cannot take work."""

    def setUp(self):
        self.svc = RiderDispatchService()
        self.delivery = make_delivery("ELIG-1")

    def test_unverified_rider_is_rejected(self):
        """The bar is is_verified, whatever the message says.

        The wording moved when onboarding arrived -- an unverified rider
        now gets told where their application stands rather than the bare
        word "verified" -- so this asserts the refusal and that the reason
        is something the rider can act on, not one particular phrase.
        """
        rider = make_rider("unverified@example.com", verified=False)
        ok, reason = self.svc.is_eligible(rider)
        self.assertFalse(ok)
        self.assertTrue(reason.strip(), "a refusal must explain itself")
        with self.assertRaises(ValueError):
            self.svc.accept(rider, self.delivery.id)

    def test_offline_rider_is_rejected(self):
        rider = make_rider("offline@example.com", online=False)
        ok, reason = self.svc.is_eligible(rider)
        self.assertFalse(ok)
        self.assertIn("offline", reason.lower())

    def test_unverified_rider_cannot_go_online(self):
        rider = make_rider("newbie@example.com", verified=False, online=False)
        with self.assertRaises(ValueError):
            self.svc.set_online(rider, True)

    def test_non_logistics_user_is_rejected(self):
        customer = User.objects.create(email="nope@example.com",
                                       firstname="N", lastname="O",
                                       role=Roles.CUSTOMER, is_active=True)
        ok, _ = self.svc.is_eligible(customer)
        self.assertFalse(ok)

    def test_rider_cannot_hold_two_jobs(self):
        rider = make_rider("busy@example.com")
        self.svc.accept(rider, self.delivery.id)
        second = make_delivery("ELIG-2")
        with self.assertRaises(ValueError):
            self.svc.accept(rider, second.id)


class RiderJourneyTests(TestCase):
    """Spec TESTS 7, 8 and 12: pickup, delivery and the audit trail."""

    def setUp(self):
        self.svc = RiderDispatchService()
        self.rider = make_rider("journey@example.com")
        self.delivery = make_delivery("JRN-1")

    def test_full_journey_and_audit(self):
        self.svc.accept(self.rider, self.delivery.id)
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, Delivery.ASSIGNED)
        self.assertEqual(self.delivery.rider, self.rider)
        # Self-serve, so no manager is recorded as the assigner.
        self.assertIsNone(self.delivery.assigned_by)

        self.svc.confirm_pickup(self.rider, self.delivery.id)
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, Delivery.IN_TRANSIT)
        self.assertIsNotNone(self.delivery.dispatched_at)
        self.assertEqual(self.delivery.order.status, "in_transit")

        self.svc.confirm_delivery(self.rider, self.delivery.id,
                                  code=self.delivery.delivery_code)
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, Delivery.DELIVERED)
        self.assertIsNotNone(self.delivery.delivered_at)

        events = list(DeliveryEvent.objects.filter(delivery=self.delivery)
                      .values_list("event_type", flat=True))
        for expected in ("rider_accepted", "picked_up", "delivered"):
            self.assertIn(expected, events)

    def test_cannot_deliver_before_pickup(self):
        self.svc.accept(self.rider, self.delivery.id)
        with self.assertRaises(ValueError):
            self.svc.confirm_delivery(self.rider, self.delivery.id)

    def test_delivery_does_not_close_the_order(self):
        """The customer's own confirmation is what closes an order."""
        self.svc.accept(self.rider, self.delivery.id)
        self.svc.confirm_pickup(self.rider, self.delivery.id)
        self.svc.confirm_delivery(self.rider, self.delivery.id,
                                  code=self.delivery.delivery_code)
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.order.status, "in_transit")

    def test_another_rider_cannot_move_my_job(self):
        """Spec TEST 11."""
        self.svc.accept(self.rider, self.delivery.id)
        intruder = make_rider("intruder@example.com")
        with self.assertRaises(ValueError):
            self.svc.confirm_pickup(intruder, self.delivery.id)


class ProofOfDeliveryTests(TestCase):

    def setUp(self):
        self.svc = RiderDispatchService()
        self.rider = make_rider("pod@example.com")
        self.delivery = make_delivery("POD-1")
        self.svc.issue_code(self.delivery)
        self.svc.accept(self.rider, self.delivery.id)
        self.svc.confirm_pickup(self.rider, self.delivery.id)

    def test_wrong_code_is_refused(self):
        self.delivery.refresh_from_db()
        wrong = "0000" if self.delivery.delivery_code != "0000" else "1111"
        with self.assertRaises(ValueError):
            self.svc.confirm_delivery(self.rider, self.delivery.id, code=wrong)
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, Delivery.IN_TRANSIT)

    def test_missing_code_is_refused(self):
        with self.assertRaises(ValueError):
            self.svc.confirm_delivery(self.rider, self.delivery.id)


class ManagerInterventionTests(TestCase):
    """Spec TEST 6: revoke and reassign."""

    def setUp(self):
        self.svc = RiderDispatchService()
        self.manager = User.objects.create(email="mgr@example.com",
                                           firstname="M", lastname="Gr",
                                           role=Roles.SUPER_ADMIN,
                                           is_active=True)
        self.rider_a = make_rider("a@example.com")
        self.rider_b = make_rider("b@example.com")
        self.delivery = make_delivery("MGR-1")

    def test_revoke_returns_the_job_to_the_pool(self):
        self.svc.accept(self.rider_a, self.delivery.id)
        self.svc.revoke(self.manager, self.delivery.id, reason="too slow")
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, Delivery.AVAILABLE)
        self.assertIsNone(self.delivery.rider)
        self.assertEqual(self.delivery.reassignment_count, 1)

        # And another rider can then take it.
        self.svc.accept(self.rider_b, self.delivery.id)
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.rider, self.rider_b)

        events = list(DeliveryEvent.objects.filter(delivery=self.delivery)
                      .values_list("event_type", flat=True))
        self.assertIn("assignment_revoked", events)

    def test_revoke_frees_the_rider_for_other_work(self):
        self.svc.accept(self.rider_a, self.delivery.id)
        self.svc.revoke(self.manager, self.delivery.id)
        ok, _ = self.svc.is_eligible(self.rider_a)
        self.assertTrue(ok)


class SequentialAcceptanceTests(TestCase):
    """The guard itself: a second accept on a taken job is refused.

    Runs on every backend. It proves the rule, but not that the rule holds
    under genuine concurrency -- that is the threaded test below.
    """

    def test_second_accept_is_refused(self):
        svc = RiderDispatchService()
        first = make_rider("seq-a@example.com")
        second = make_rider("seq-b@example.com")
        delivery = make_delivery("SEQ-1")

        svc.accept(first, delivery.id)
        with self.assertRaises(ValueError) as caught:
            svc.accept(second, delivery.id)
        self.assertIn("already taken", str(caught.exception).lower())

        delivery.refresh_from_db()
        self.assertEqual(delivery.rider, first)
        self.assertEqual(
            DeliveryEvent.objects.filter(delivery=delivery,
                                         event_type="rider_accepted").count(),
            1)


@skipUnless(connection.vendor in ("postgresql", "mysql"),
            "needs a backend with real row locking; SQLite serialises whole "
            "writes and cannot exercise SELECT ... FOR UPDATE. Production is "
            "PostgreSQL, where this runs for real.")
class SimultaneousAcceptanceTests(TransactionTestCase):
    """Spec TEST 3: two riders, one job, exactly one winner.

    TransactionTestCase (not TestCase) because the threads need real,
    separately-committed transactions -- inside TestCase's wrapping
    transaction they would not see each other's rows and the test would
    prove nothing.
    """

    def test_exactly_one_rider_wins(self):
        svc = RiderDispatchService()
        rider_a = make_rider("race-a@example.com")
        rider_b = make_rider("race-b@example.com")
        delivery = make_delivery("RACE-1")

        results = {}
        barrier = threading.Barrier(2)

        def attempt(name, rider):
            try:
                barrier.wait(timeout=5)      # start together
                with transaction.atomic():
                    svc.accept(rider, delivery.id)
                results[name] = "won"
            except ValueError as exc:
                results[name] = f"lost: {exc}"
            except Exception as exc:          # noqa: BLE001 - surfaced below
                results[name] = f"error: {exc!r}"
            finally:
                connection.close()

        threads = [threading.Thread(target=attempt, args=("a", rider_a)),
                   threading.Thread(target=attempt, args=("b", rider_b))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        winners = [k for k, v in results.items() if v == "won"]
        self.assertEqual(len(winners), 1,
                         f"expected exactly one winner, got {results}")
        self.assertFalse([v for v in results.values()
                          if v.startswith("error:")], results)

        delivery.refresh_from_db()
        self.assertEqual(delivery.status, Delivery.ASSIGNED)
        self.assertIsNotNone(delivery.rider_id)
        # And the loser must not have been recorded as having held it.
        accepted = DeliveryEvent.objects.filter(delivery=delivery,
                                                event_type="rider_accepted")
        self.assertEqual(accepted.count(), 1)


class RiderApiTests(TestCase):
    """The endpoints the ryda app actually calls."""

    def setUp(self):
        from api.services._base import issue_tokens
        self.svc = RiderDispatchService()
        self.rider = make_rider("api@example.com")
        self.delivery = make_delivery("API-1")
        self.svc.issue_code(self.delivery)
        self.token = issue_tokens(self.rider)["access_token"]

    def auth(self):
        return {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}

    def test_me_returns_everything_the_home_screen_needs(self):
        r = self.client.get("/jaram/rider/me", **self.auth())
        self.assertEqual(r.status_code, 200)
        data = r.json()["data"]
        self.assertTrue(data["profile"]["is_online"])
        self.assertTrue(data["can_accept"])
        self.assertIsNone(data["active_delivery"])
        self.assertEqual(data["available_count"], 1)

    def test_pool_hides_the_customer_address(self):
        """The privacy rule: area before accepting, street after."""
        r = self.client.get("/jaram/rider/deliveries/pool", **self.auth())
        self.assertEqual(r.status_code, 200)
        items = r.json()["data"]["items"]
        self.assertEqual(len(items), 1)
        body = r.content.decode()
        self.assertNotIn("1 Road", body)        # contact_address
        self.assertNotIn("080", body)           # phone number
        self.assertIn("delivery_area", items[0])

    def test_address_appears_only_after_accepting(self):
        r = self.client.post(
            f"/jaram/rider/deliveries/{self.delivery.id}/accept", **self.auth())
        self.assertEqual(r.status_code, 200)
        data = r.json()["data"]
        self.assertEqual(data["delivery_address"], "1 Road")
        self.assertEqual(data["customer_phone"], "080")

    def test_taken_job_returns_409(self):
        other = make_rider("api-other@example.com")
        self.svc.accept(other, self.delivery.id)
        r = self.client.post(
            f"/jaram/rider/deliveries/{self.delivery.id}/accept", **self.auth())
        self.assertEqual(r.status_code, 409)

    def test_offline_rider_gets_an_empty_pool_with_a_reason(self):
        self.svc.set_online(self.rider, False)
        r = self.client.get("/jaram/rider/deliveries/pool", **self.auth())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["data"]["items"], [])
        self.assertIn("offline", r.json()["data"]["reason"].lower())

    def test_non_rider_is_refused(self):
        from api.services._base import issue_tokens
        customer = User.objects.create(email="cust-api@example.com",
                                       firstname="C", lastname="X",
                                       role=Roles.CUSTOMER, is_active=True)
        token = issue_tokens(customer)["access_token"]
        r = self.client.get("/jaram/rider/me",
                            HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(r.status_code, 403)

    def test_location_validation(self):
        bad = self.client.post("/jaram/rider/location",
                               {"latitude": 999, "longitude": 3.3},
                               **self.auth())
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post("/jaram/rider/location",
                              {"latitude": 5.03, "longitude": 7.91},
                              **self.auth())
        self.assertEqual(ok.status_code, 200)

    def test_full_flow_over_http(self):
        accept = self.client.post(
            f"/jaram/rider/deliveries/{self.delivery.id}/accept", **self.auth())
        self.assertEqual(accept.status_code, 200)

        pickup = self.client.post(
            f"/jaram/rider/deliveries/{self.delivery.id}/pickup", **self.auth())
        self.assertEqual(pickup.status_code, 200)
        self.assertEqual(pickup.json()["data"]["status"], "in_transit")

        self.delivery.refresh_from_db()
        done = self.client.post(
            f"/jaram/rider/deliveries/{self.delivery.id}/delivered",
            {"code": self.delivery.delivery_code}, **self.auth())
        self.assertEqual(done.status_code, 200)
        self.assertEqual(done.json()["data"]["status"], "delivered")

        history = self.client.get("/jaram/rider/deliveries/history",
                                  **self.auth())
        self.assertEqual(len(history.json()["data"]), 1)


class RiderIsNotAnAdminTests(TestCase):
    """A rider is the subject of dispatch, never an operator of it.

    LOGISTICS (the dispatch manager) and RIDER were once the same role,
    which quietly gave every rider the admin dashboard and the ability to
    modify any order. These assertions exist so that cannot come back.
    """

    def setUp(self):
        self.rider = make_rider("notadmin@example.com")

    def test_rider_is_not_in_admin_roles(self):
        self.assertNotIn(Roles.RIDER, Roles.ADMIN_ROLES)
        self.assertFalse(self.rider.is_admin())

    def test_rider_has_no_dashboard_permissions(self):
        self.assertEqual(Roles.default_permissions(Roles.RIDER), [])
        for slug in ("view_orders", "manage_orders", "view_logistics",
                     "view_dashboard", "view_transactions"):
            self.assertFalse(self.rider.has_perm_slug(slug),
                             f"rider should not hold {slug}")

    def test_rider_cannot_open_the_dashboard(self):
        self.client.force_login(self.rider)
        response = self.client.get("/dashboard/")
        self.assertNotEqual(response.status_code, 200)

    def test_rider_cannot_reach_the_orders_screen(self):
        self.client.force_login(self.rider)
        response = self.client.get("/dashboard/orders")
        self.assertNotEqual(response.status_code, 200)

    def test_rider_cannot_sign_up_as_one(self):
        """Rider accounts are created from the admin, never self-serve."""
        self.assertNotIn(Roles.RIDER, Roles.SELF_SIGNUP_ROLES)

    def test_manager_is_not_treated_as_a_rider(self):
        manager = User.objects.create(email="logi@example.com", firstname="L",
                                      lastname="M", role=Roles.LOGISTICS,
                                      is_active=True)
        svc = RiderDispatchService()
        ok, reason = svc.is_eligible(manager)
        self.assertFalse(ok)
        self.assertIn("rider account", reason.lower())
        # But they DO count as someone who can act on other people's jobs.
        self.assertTrue(svc.is_manager(manager))
        self.assertFalse(svc.is_manager(self.rider))


class RiderCannotTouchOtherOrdersTests(TestCase):
    """The rider exemption in _logistics_order is scoped to their OWN job."""

    def test_rider_cannot_dispatch_an_order_they_are_not_carrying(self):
        from api.services.order import OrderService

        svc = RiderDispatchService()
        mine = make_delivery("OWN-1")
        theirs = make_delivery("OTHER-1")
        rider = make_rider("scoped@example.com")
        other_rider = make_rider("scoped-other@example.com")

        svc.accept(rider, mine.id)
        svc.accept(other_rider, theirs.id)

        with self.assertRaises(ValueError) as caught:
            OrderService().dispatch_delivery(rider, theirs.order_id)
        self.assertIn("access required", str(caught.exception).lower())

    def test_rider_cannot_dispatch_an_unassigned_order(self):
        from api.services.order import OrderService

        unclaimed = make_delivery("UNCLAIMED-1")
        rider = make_rider("nobodys@example.com")
        with self.assertRaises(ValueError):
            OrderService().dispatch_delivery(rider, unclaimed.order_id)


class DispatchDeskTests(TestCase):
    """The manager's screens, and that riders cannot reach them."""

    def setUp(self):
        from apps.accounts.models import Permission, UserPermission
        self.manager = User.objects.create(email="desk@example.com",
                                           firstname="D", lastname="Esk",
                                           role=Roles.SUPER_ADMIN,
                                           is_active=True, is_staff=True)
        self.manager.set_password("pw")
        self.manager.save()
        for slug in ("view_logistics", "view_orders", "manage_orders",
                     "manage_users"):
            p, _ = Permission.objects.get_or_create(slug=slug,
                                                    defaults={"name": slug})
            UserPermission.objects.get_or_create(user=self.manager,
                                                 permission=p)
        self.rider = make_rider("desk-rider@example.com")

    def test_all_desk_pages_render(self):
        self.client.force_login(self.manager)
        for name in ("logistics_active", "logistics_map", "logistics_riders",
                     "logistics_exceptions"):
            response = self.client.get(f"/dashboard/logistics/"
                                       f"{name.replace('logistics_', '')}")
            self.assertEqual(response.status_code, 200, name)

    def test_position_feed_excludes_offline_riders(self):
        from apps.orders.models import RiderLocation, RiderProfile
        RiderLocation.objects.create(rider=self.rider, latitude=5.03,
                                     longitude=7.91,
                                     recorded_at=timezone.now())
        RiderProfile.objects.filter(user=self.rider).update(is_online=False)

        self.client.force_login(self.manager)
        response = self.client.get("/dashboard/logistics/map/feed")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["riders"], [])

    def test_position_feed_includes_an_online_rider(self):
        from apps.orders.models import RiderLocation
        RiderLocation.objects.create(rider=self.rider, latitude=5.03,
                                     longitude=7.91,
                                     recorded_at=timezone.now())
        self.client.force_login(self.manager)
        data = self.client.get("/dashboard/logistics/map/feed").json()
        self.assertEqual(len(data["riders"]), 1)
        self.assertEqual(data["riders"][0]["state"], "available")

    def test_feed_marks_a_carrying_rider(self):
        from apps.orders.models import RiderLocation
        delivery = make_delivery("DESK-1")
        RiderDispatchService().accept(self.rider, delivery.id)
        RiderLocation.objects.create(rider=self.rider, latitude=5.03,
                                     longitude=7.91,
                                     recorded_at=timezone.now())
        self.client.force_login(self.manager)
        data = self.client.get("/dashboard/logistics/map/feed").json()
        self.assertEqual(data["riders"][0]["state"], "collecting")
        self.assertEqual(data["riders"][0]["reference"], "DESK-1")

    def test_rider_cannot_see_the_desk_or_the_feed(self):
        self.client.force_login(self.rider)
        for path in ("/dashboard/logistics/active", "/dashboard/logistics/map",
                     "/dashboard/logistics/map/feed",
                     "/dashboard/logistics/exceptions"):
            response = self.client.get(path)
            self.assertNotEqual(response.status_code, 200, path)

    def test_manager_can_revoke_from_the_desk(self):
        delivery = make_delivery("DESK-2")
        RiderDispatchService().accept(self.rider, delivery.id)
        self.client.force_login(self.manager)
        response = self.client.post(
            f"/dashboard/logistics/deliveries/{delivery.id}/revoke",
            {"reason": "unreachable"})
        self.assertEqual(response.status_code, 302)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, Delivery.AVAILABLE)
        self.assertIsNone(delivery.rider)

    def test_manager_can_verify_a_rider(self):
        from apps.orders.models import RiderProfile
        RiderProfile.objects.filter(user=self.rider).update(is_verified=False)
        self.client.force_login(self.manager)
        self.client.post(f"/dashboard/logistics/riders/{self.rider.id}/verify",
                         {"verified": "1"})
        self.assertTrue(
            RiderProfile.objects.get(user=self.rider).is_verified)


class DeliveryCodeVisibilityTests(TestCase):
    """The code is useless unless the customer can actually read it.

    It was once generated and checked but shown nowhere, which left the
    rider at the door asking for a number that existed only in the database.
    """

    def setUp(self):
        from api.services._base import issue_tokens
        self.svc = RiderDispatchService()
        self.rider = make_rider("code-vis@example.com")
        self.delivery = make_delivery("CODE-1")
        self.svc.issue_code(self.delivery)
        self.customer = self.delivery.order.user
        self.token = issue_tokens(self.customer)["access_token"]

    def _order_payload(self):
        response = self.client.get(
            f"/jaram/orders/{self.delivery.order_id}",
            HTTP_AUTHORIZATION=f"Bearer {self.token}")
        self.assertEqual(response.status_code, 200)
        return response.json()["data"]

    def test_code_is_hidden_before_the_order_sets_off(self):
        data = self._order_payload()
        self.assertIsNone(data["delivery_code"])
        self.assertIsNone(data["rider_name"])

    def test_customer_sees_the_code_once_in_transit(self):
        self.svc.accept(self.rider, self.delivery.id)
        self.svc.confirm_pickup(self.rider, self.delivery.id)
        self.delivery.refresh_from_db()

        data = self._order_payload()
        self.assertEqual(data["delivery_code"], self.delivery.delivery_code)
        self.assertEqual(data["rider_name"], self.rider.name)

    def test_the_shown_code_is_the_one_that_works(self):
        self.svc.accept(self.rider, self.delivery.id)
        self.svc.confirm_pickup(self.rider, self.delivery.id)
        shown = self._order_payload()["delivery_code"]

        self.svc.confirm_delivery(self.rider, self.delivery.id, code=shown)
        self.delivery.refresh_from_db()
        self.assertEqual(self.delivery.status, Delivery.DELIVERED)

    def test_code_is_four_digits(self):
        self.delivery.refresh_from_db()
        self.assertRegex(self.delivery.delivery_code, r"^\d{4}$")


def make_upcoming(reference, status="pending", *, deadlines=()):
    """An order in the pipeline, with NO delivery row -- i.e. not claimable.

    `deadlines` are per-item vendor delivery deadlines; the readiness
    estimate is driven by the latest of them.
    """
    from apps.orders.models import Order, OrderItem
    state = State.objects.create(name=f"S-{reference}")
    lga = None
    customer = User.objects.create(email=f"u-{reference}@example.com",
                                   firstname="C", lastname="X",
                                   role=Roles.CUSTOMER, is_active=True)
    address = Address.objects.create(user=customer, state=state, lga=lga,
                                     contact_address="12 Secret Street",
                                     phone_number="08011112222")
    order = Order.objects.create(user=customer, address=address,
                                 reference=reference, status=status,
                                 total=5000, order_date=timezone.now(),
                                 delivery_type="standard")
    for deadline in (deadlines or [None]):
        OrderItem.objects.create(order=order, quantity=1, price=100,
                                 status="processing" if deadline else "pending",
                                 delivery_deadline=deadline)
    return order


class RiderIncomingTests(TestCase):
    """Riders watch orders coming down the pipeline before they can take
    them, so they can already be moving toward the area."""

    def setUp(self):
        self.svc = RiderDispatchService()
        self.rider = make_rider("incoming@example.com")

    def test_upcoming_orders_are_visible(self):
        make_upcoming("INC-1", "pending")
        make_upcoming("INC-2", "processing")
        make_upcoming("INC-3", "delivered")
        refs = {o.reference for o in self.svc.incoming_for(self.rider)}
        self.assertEqual(refs, {"INC-1", "INC-2", "INC-3"})

    def test_approved_order_leaves_the_incoming_list(self):
        """Once it is claimable it belongs in the pool, not here -- showing
        it in both would have riders watching a job they could take."""
        make_delivery("INC-APPROVED")
        refs = {o.reference for o in self.svc.incoming_for(self.rider)}
        self.assertNotIn("INC-APPROVED", refs)

    def test_cancelled_order_disappears_by_itself(self):
        order = make_upcoming("INC-CANCEL", "pending")
        order.status = "cancelled"
        order.save(update_fields=["status"])
        refs = {o.reference for o in self.svc.incoming_for(self.rider)}
        self.assertNotIn("INC-CANCEL", refs)

    def test_offline_rider_still_sees_whats_coming(self):
        """Deliberately unlike the pool: this list is information, not work,
        and a rider deciding whether to come online needs to see it."""
        offline = make_rider("offline-inc@example.com", online=False)
        make_upcoming("INC-OFF", "processing")
        refs = {o.reference for o in self.svc.incoming_for(offline)}
        self.assertIn("INC-OFF", refs)


class RiderReadyEstimateTests(TestCase):
    def setUp(self):
        self.svc = RiderDispatchService()

    def test_no_estimate_before_any_vendor_accepts(self):
        order = make_upcoming("ETA-NONE", "pending")
        self.assertIsNone(self.svc.ready_estimate(order))

    def test_estimate_uses_the_last_deadline_plus_the_buffer(self):
        """The order is ready when the SLOWEST vendor arrives, not the
        fastest, and the buffer absorbs the overrun."""
        now = timezone.now()
        early = now + timezone.timedelta(minutes=10)
        late = now + timezone.timedelta(minutes=45)
        order = make_upcoming("ETA-MAX", "processing", deadlines=[early, late])
        estimate = self.svc.ready_estimate(order)
        self.assertEqual(estimate, late + timezone.timedelta(minutes=20))

    def test_buffer_is_added_not_substituted(self):
        now = timezone.now()
        deadline = now + timezone.timedelta(minutes=30)
        order = make_upcoming("ETA-BUF", "processing", deadlines=[deadline])
        self.assertGreater(self.svc.ready_estimate(order), deadline)


class RiderPassTests(TestCase):
    def setUp(self):
        self.svc = RiderDispatchService()
        self.rider = make_rider("passer@example.com")
        self.other = make_rider("other@example.com")

    def test_passing_hides_it_from_that_rider_only(self):
        order = make_upcoming("PASS-1", "processing")
        self.svc.dismiss(self.rider, order.id)
        mine = {o.reference for o in self.svc.incoming_for(self.rider)}
        theirs = {o.reference for o in self.svc.incoming_for(self.other)}
        self.assertNotIn("PASS-1", mine)
        self.assertIn("PASS-1", theirs,
                      "one rider passing must not hide the order from all")

    def test_passing_twice_is_a_no_op(self):
        order = make_upcoming("PASS-2", "pending")
        self.svc.dismiss(self.rider, order.id)
        self.svc.dismiss(self.rider, order.id)   # must not raise
        self.assertEqual(
            order.rider_dismissals.filter(rider=self.rider).count(), 1)

    def test_passing_does_not_keep_it_out_of_the_pool(self):
        """The crucial one: passing is a preview preference. If it also
        suppressed the real job, a single tap could strand a delivery."""
        order = make_upcoming("PASS-3", "delivered")
        self.svc.dismiss(self.rider, order.id)
        order.status = "completed"
        order.save(update_fields=["status"])
        Delivery.objects.create(order=order, status=Delivery.AVAILABLE)
        pool = {d.order.reference for d in self.svc.available_deliveries()}
        self.assertIn("PASS-3", pool)

    def test_cannot_pass_an_order_that_is_no_longer_upcoming(self):
        delivery = make_delivery("PASS-4")
        with self.assertRaises(ValueError):
            self.svc.dismiss(self.rider, delivery.order_id)


class IncomingPrivacyTests(TestCase):
    """Same rule as the pool: area only until a rider is carrying it."""

    def test_no_street_address_or_phone_before_accepting(self):
        from apps.orders.rider_serializers import IncomingOrderSerializer
        make_upcoming("PRIV-1", "processing")
        svc = RiderDispatchService()
        rider = make_rider("priv@example.com")
        data = IncomingOrderSerializer(
            svc.incoming_for(rider), many=True,
            context={"service": svc}).data
        blob = str(data)
        self.assertNotIn("12 Secret Street", blob)
        self.assertNotIn("08011112222", blob)
