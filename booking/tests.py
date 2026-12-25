import json
import threading
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import OperationalError, connections
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from . import services
from .models import Order, Seat, WaitlistEntry

User = get_user_model()


def create_seats(codes):
    seats = []
    for idx, code in enumerate(codes, start=1):
        seats.append(
            Seat.objects.create(
                code=code,
                row=code[0],
                number=idx,
                price=Decimal("100.00"),
                status=Seat.Status.FREE,
            )
        )
    return seats


class BookingAPITests(TestCase):
    def setUp(self):
        self.alice = User.objects.create_user(username="alice", password="password123")
        self.bob = User.objects.create_user(username="bob", password="password123")
        self.seats = create_seats(["A1", "A2", "A3", "A4", "A5", "A6", "A7"])

    def _post_json(self, client, url, payload):
        return client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
        )

    def test_auth_required_returns_401(self):
        client = Client()
        self.assertEqual(self._post_json(client, "/api/hold/", {"seat_ids": [self.seats[0].id]}).status_code, 401)
        self.assertEqual(
            self._post_json(
                client,
                "/api/pay/",
                {"seat_ids": [self.seats[0].id], "idempotency_key": "k1"},
            ).status_code,
            401,
        )
        self.assertEqual(client.get("/api/my-bookings/").status_code, 401)

    def test_csrf_protection_enforced(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.alice)
        response = self._post_json(client, "/api/hold/", {"seat_ids": [self.seats[0].id]})
        self.assertEqual(response.status_code, 403)

    def test_input_validation_returns_400(self):
        client = Client()
        client.force_login(self.alice)

        self.assertEqual(self._post_json(client, "/api/hold/", {"seat_ids": []}).status_code, 400)
        self.assertEqual(
            self._post_json(client, "/api/hold/", {"seat_ids": [s.id for s in self.seats]}).status_code,
            400,
        )
        self.assertEqual(
            self._post_json(client, "/api/hold/", {"seat_ids": [self.seats[0].id, self.seats[0].id]}).status_code,
            400,
        )
        self.assertEqual(
            self._post_json(client, "/api/hold/", {"seat_ids": [True]}).status_code,
            400,
        )
        self.assertEqual(
            self._post_json(client, "/api/hold/", {"seat_ids": [999999]}).status_code,
            400,
        )
        self.assertEqual(
            self._post_json(client, "/api/pay/", {"seat_ids": [self.seats[0].id], "idempotency_key": "   "}).status_code,
            400,
        )

    def test_partial_seat_unavailability_is_all_or_none(self):
        alice_client = Client()
        alice_client.force_login(self.alice)
        bob_client = Client()
        bob_client.force_login(self.bob)

        a1, a2 = self.seats[0], self.seats[1]
        self.assertEqual(self._post_json(bob_client, "/api/hold/", {"seat_ids": [a2.id]}).status_code, 200)

        resp = self._post_json(alice_client, "/api/hold/", {"seat_ids": [a1.id, a2.id]})
        self.assertEqual(resp.status_code, 409)

        a1.refresh_from_db()
        a2.refresh_from_db()
        self.assertEqual(a1.status, Seat.Status.FREE)
        self.assertIsNone(a1.held_by)
        self.assertEqual(a2.status, Seat.Status.HELD)
        self.assertEqual(a2.held_by, self.bob)

    def test_expired_hold_shows_free_and_can_be_reheld(self):
        alice_client = Client()
        alice_client.force_login(self.alice)
        bob_client = Client()
        bob_client.force_login(self.bob)

        a1 = self.seats[0]
        self.assertEqual(self._post_json(alice_client, "/api/hold/", {"seat_ids": [a1.id]}).status_code, 200)

        Seat.objects.filter(id=a1.id).update(held_until=timezone.now() - timedelta(seconds=1))

        seats_resp = bob_client.get("/api/seats/")
        self.assertEqual(seats_resp.status_code, 200)
        seat_data = next(s for s in seats_resp.json()["seats"] if s["id"] == a1.id)
        self.assertEqual(seat_data["status"], "free")

        rehold_resp = self._post_json(bob_client, "/api/hold/", {"seat_ids": [a1.id]})
        self.assertEqual(rehold_resp.status_code, 200)

        a1.refresh_from_db()
        self.assertEqual(a1.held_by, self.bob)

    def test_payment_after_expiry_rejected_without_charge(self):
        client = Client()
        client.force_login(self.alice)
        a1 = self.seats[0]

        self.assertEqual(self._post_json(client, "/api/hold/", {"seat_ids": [a1.id]}).status_code, 200)
        Seat.objects.filter(id=a1.id).update(held_until=timezone.now() - timedelta(seconds=5))

        with patch("booking.services.mock_charge") as charge_mock:
            resp = self._post_json(
                client,
                "/api/pay/",
                {"seat_ids": [a1.id], "idempotency_key": "expired-key-1"},
            )

        self.assertEqual(resp.status_code, 409)
        charge_mock.assert_not_called()
        self.assertEqual(Order.objects.count(), 0)
        a1.refresh_from_db()
        self.assertEqual(a1.status, Seat.Status.HELD)

    def test_hold_expiring_during_charge_triggers_refund(self):
        client = Client()
        client.force_login(self.alice)
        a1 = self.seats[0]

        self.assertEqual(self._post_json(client, "/api/hold/", {"seat_ids": [a1.id]}).status_code, 200)

        def expire_during_charge(amount, key):
            Seat.objects.filter(id=a1.id).update(held_until=timezone.now() - timedelta(seconds=1))
            return "MOCK-CHARGE-123"

        with patch("booking.services.mock_charge", side_effect=expire_during_charge) as charge_mock, \
             patch("booking.services.mock_refund", return_value="REFUND-123") as refund_mock:
            resp = self._post_json(
                client,
                "/api/pay/",
                {"seat_ids": [a1.id], "idempotency_key": "race-expire-key"},
            )

        self.assertEqual(resp.status_code, 409)
        charge_mock.assert_called_once()
        refund_mock.assert_called_once_with("MOCK-CHARGE-123", Decimal("100.00"))

        order = Order.objects.get(user=self.alice, idempotency_key="race-expire-key")
        self.assertEqual(order.status, Order.Status.REFUNDED)
        self.assertEqual(order.refund_ref, "REFUND-123")

        a1.refresh_from_db()
        self.assertNotEqual(a1.status, Seat.Status.SOLD)

    def test_repeated_payment_is_idempotent_and_rejects_different_seats(self):
        client = Client()
        client.force_login(self.alice)
        a1, a2 = self.seats[0], self.seats[1]

        self.assertEqual(self._post_json(client, "/api/hold/", {"seat_ids": [a1.id, a2.id]}).status_code, 200)

        with patch("booking.services.mock_charge", return_value="MOCK-ONCE") as charge_mock:
            first = self._post_json(
                client,
                "/api/pay/",
                {"seat_ids": [a1.id, a2.id], "idempotency_key": "idem-1"},
            )
            second = self._post_json(
                client,
                "/api/pay/",
                {"seat_ids": [a2.id, a1.id], "idempotency_key": "idem-1"},
            )
            mismatch = self._post_json(
                client,
                "/api/pay/",
                {"seat_ids": [a1.id], "idempotency_key": "idem-1"},
            )

        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.json()["idempotent_replay"])
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["idempotent_replay"])
        self.assertEqual(first.json()["order_id"], second.json()["order_id"])
        self.assertEqual(mismatch.status_code, 409)
        charge_mock.assert_called_once()
        self.assertEqual(Order.objects.count(), 1)

    def test_db_lock_retry_recovers(self):
        attempts = {"count": 0}

        def flaky():
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise OperationalError("database is locked")
            return "ok"

        with patch("booking.services.time.sleep"):
            result = services._run_with_db_retry(flaky)

        self.assertEqual(result, "ok")
        self.assertEqual(attempts["count"], 2)

    def test_409_returns_exact_unavailable_seats_and_nearby_suggestions(self):
        cache.clear()
        b1 = Seat.objects.create(code="B1", row="B", number=1, price=Decimal("80.00"))
        alice_client = Client()
        alice_client.force_login(self.alice)
        bob_client = Client()
        bob_client.force_login(self.bob)

        a1, a2, a3, a4 = self.seats[0], self.seats[1], self.seats[2], self.seats[3]
        self.assertEqual(self._post_json(bob_client, "/api/hold/", {"seat_ids": [a2.id]}).status_code, 200)

        resp = self._post_json(alice_client, "/api/hold/", {"seat_ids": [a1.id, a2.id]})
        self.assertEqual(resp.status_code, 409)
        data = resp.json()

        self.assertEqual(data["unavailable_seat_ids"], [a2.id])
        self.assertEqual(data["unavailable_seat_codes"], ["A2"])
        self.assertIn("A2", data["error"])
        self.assertEqual(len(data["suggested_seats"]), 2)
        suggested_codes = [s["code"] for s in data["suggested_seats"]]
        # Same-row closest seats (A3, A4) come before row B (B1).
        self.assertEqual(suggested_codes, [a3.code, a4.code])
        self.assertNotIn(b1.code, suggested_codes)

        # All-or-none rollback confirmed.
        a1.refresh_from_db()
        self.assertEqual(a1.status, Seat.Status.FREE)
        self.assertIsNone(a1.held_by)

    def test_live_seat_viewers_are_informational_only(self):
        cache.clear()
        alice_client = Client()
        alice_client.force_login(self.alice)
        bob_client = Client()
        bob_client.force_login(self.bob)
        a1 = self.seats[0]

        anon = Client()
        self.assertEqual(
            self._post_json(anon, "/api/seats/viewing/", {"seat_ids": [a1.id]}).status_code,
            401,
        )

        self.assertEqual(
            self._post_json(alice_client, "/api/seats/viewing/", {"seat_ids": [a1.id]}).status_code,
            200,
        )
        self.assertEqual(
            self._post_json(bob_client, "/api/seats/viewing/", {"seat_ids": [a1.id]}).status_code,
            200,
        )

        seats_resp = alice_client.get("/api/seats/")
        seat_data = next(s for s in seats_resp.json()["seats"] if s["id"] == a1.id)
        self.assertEqual(seat_data["status"], "free")
        self.assertEqual(seat_data["viewer_count"], 2)

        # Viewing never locks the seat.
        self.assertEqual(self._post_json(bob_client, "/api/hold/", {"seat_ids": [a1.id]}).status_code, 200)

        # Clearing Alice's viewing state drops count to 1.
        self.assertEqual(
            self._post_json(alice_client, "/api/seats/viewing/", {"seat_ids": []}).status_code,
            200,
        )
        seats_resp = bob_client.get("/api/seats/")
        seat_data = next(s for s in seats_resp.json()["seats"] if s["id"] == a1.id)
        self.assertEqual(seat_data["viewer_count"], 1)

    def test_waitlist_fifo_offer_handoff_and_claim(self):
        charlie = User.objects.create_user(username="charlie", password="password123")
        alice_client = Client()
        alice_client.force_login(self.alice)
        bob_client = Client()
        bob_client.force_login(self.bob)
        charlie_client = Client()
        charlie_client.force_login(charlie)
        a1 = self.seats[0]

        anon = Client()
        self.assertEqual(
            self._post_json(anon, "/api/waitlist/", {"seat_id": a1.id}).status_code,
            401,
        )
        # Cannot join waitlist for a free seat.
        self.assertEqual(
            self._post_json(bob_client, "/api/waitlist/", {"seat_id": a1.id}).status_code,
            409,
        )

        # Alice holds A1; Bob joins first (#1), Charlie joins second (#2).
        self.assertEqual(self._post_json(alice_client, "/api/hold/", {"seat_ids": [a1.id]}).status_code, 200)

        bob_join = self._post_json(bob_client, "/api/waitlist/", {"seat_id": a1.id})
        self.assertEqual(bob_join.status_code, 200)
        self.assertEqual(bob_join.json()["position"], 1)

        # Duplicate join rejected.
        self.assertEqual(
            self._post_json(bob_client, "/api/waitlist/", {"seat_id": a1.id}).status_code,
            409,
        )

        charlie_join = self._post_json(charlie_client, "/api/waitlist/", {"seat_id": a1.id})
        self.assertEqual(charlie_join.status_code, 200)
        self.assertEqual(charlie_join.json()["position"], 2)

        # Expire Alice's hold -> offered exclusively to Bob (FIFO #1).
        Seat.objects.filter(id=a1.id).update(held_until=timezone.now() - timedelta(seconds=5))

        bob_bookings = bob_client.get("/api/my-bookings/").json()
        self.assertEqual(len(bob_bookings["waitlist"]), 1)
        self.assertEqual(bob_bookings["waitlist"][0]["status"], "offered")
        self.assertEqual(bob_bookings["waitlist"][0]["seat_code"], "A1")

        # Charlie cannot jump the queue while Bob's offer is active.
        charlie_jump = self._post_json(charlie_client, "/api/hold/", {"seat_ids": [a1.id]})
        self.assertEqual(charlie_jump.status_code, 409)
        self.assertEqual(charlie_jump.json()["unavailable_seat_ids"], [a1.id])

        # Expire Bob's offer -> automatically hands off to Charlie (#2).
        WaitlistEntry.objects.filter(user=self.bob, seat=a1).update(
            offer_expires_at=timezone.now() - timedelta(seconds=1)
        )
        charlie_bookings = charlie_client.get("/api/my-bookings/").json()
        self.assertEqual(charlie_bookings["waitlist"][0]["status"], "offered")

        # Charlie claims the offered seat and holds it cleanly.
        claim_resp = self._post_json(charlie_client, "/api/hold/", {"seat_ids": [a1.id]})
        self.assertEqual(claim_resp.status_code, 200)

        a1.refresh_from_db()
        self.assertEqual(a1.status, Seat.Status.HELD)
        self.assertEqual(a1.held_by, charlie)

        charlie_entry = WaitlistEntry.objects.get(user=charlie, seat=a1)
        self.assertEqual(charlie_entry.status, WaitlistEntry.Status.CLAIMED)

        # When Charlie's hold expires with an empty queue, seat becomes free again.
        Seat.objects.filter(id=a1.id).update(held_until=timezone.now() - timedelta(seconds=1))
        seats_data = alice_client.get("/api/seats/").json()["seats"]
        a1_state = next(s for s in seats_data if s["id"] == a1.id)
        self.assertEqual(a1_state["status"], "free")

    def test_waitlist_leave_advances_offer(self):
        charlie = User.objects.create_user(username="charlie", password="password123")
        alice_client = Client()
        alice_client.force_login(self.alice)
        bob_client = Client()
        bob_client.force_login(self.bob)
        charlie_client = Client()
        charlie_client.force_login(charlie)
        a1 = self.seats[0]

        self.assertEqual(self._post_json(alice_client, "/api/hold/", {"seat_ids": [a1.id]}).status_code, 200)
        self.assertEqual(self._post_json(bob_client, "/api/waitlist/", {"seat_id": a1.id}).status_code, 200)
        self.assertEqual(self._post_json(charlie_client, "/api/waitlist/", {"seat_id": a1.id}).status_code, 200)

        Seat.objects.filter(id=a1.id).update(held_until=timezone.now() - timedelta(seconds=5))
        self.assertEqual(bob_client.get("/api/my-bookings/").json()["waitlist"][0]["status"], "offered")

        leave_resp = self._post_json(bob_client, "/api/waitlist/leave/", {"seat_id": a1.id})
        self.assertEqual(leave_resp.status_code, 200)

        charlie_bookings = charlie_client.get("/api/my-bookings/").json()
        self.assertEqual(charlie_bookings["waitlist"][0]["status"], "offered")


class ConcurrentHoldTests(TransactionTestCase):
    def test_concurrent_holds_on_same_seat_allow_only_one_winner(self):
        seat = Seat.objects.create(
            code="A1",
            row="A",
            number=1,
            price=Decimal("150.00"),
            status=Seat.Status.FREE,
        )
        users = [
            User.objects.create_user(username=f"user{i}", password="password123")
            for i in range(6)
        ]

        barrier = threading.Barrier(len(users))
        results = []
        lock = threading.Lock()

        def worker(user):
            connections.close_all()
            try:
                barrier.wait(timeout=5)
                services.hold_seats(user, [seat.id])
                outcome = ("won", user.username)
            except services.ConflictError:
                outcome = ("conflict", user.username)
            except Exception as exc:
                outcome = ("error", repr(exc))
            finally:
                connections.close_all()
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=worker, args=(u,)) for u in users]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        winners = [r for r in results if r[0] == "won"]
        conflicts = [r for r in results if r[0] == "conflict"]
        errors = [r for r in results if r[0] == "error"]

        self.assertEqual(errors, [])
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(conflicts), len(users) - 1)

        seat.refresh_from_db()
        self.assertEqual(seat.status, Seat.Status.HELD)
        self.assertEqual(seat.held_by.username, winners[0][1])

