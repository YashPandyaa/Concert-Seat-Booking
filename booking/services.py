import random
import threading
import time
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Count, Q
from django.utils import timezone

from .models import Order, Seat, WaitlistEntry

_VIEWER_CACHE_KEY = "booking_seat_viewers_v1"
_viewer_lock = threading.Lock()


class BookingError(Exception):
    status_code = 400

    def __init__(self, message, status_code=None, extra=None):
        super().__init__(message)
        self.message = message
        self.extra = extra or {}
        if status_code is not None:
            self.status_code = status_code


class ValidationError(BookingError):
    status_code = 400


class ConflictError(BookingError):
    status_code = 409


class PaymentDeclinedError(BookingError):
    status_code = 402


class _HoldConflict(Exception):
    """Internal sentinel to force atomic rollback before computing conflict details."""


def _run_with_db_retry(fn, max_retries=5):
    """Retry short SQLite transactions when the writer lock is temporarily contended."""
    for attempt in range(max_retries):
        try:
            return fn()
        except OperationalError as exc:
            message = str(exc).lower()
            is_lock_error = "locked" in message or "busy" in message
            if not is_lock_error or attempt == max_retries - 1:
                raise
            delay = 0.02 * (2**attempt) + random.uniform(0, 0.02)
            time.sleep(delay)


def validate_seat_ids(raw_seat_ids, allow_empty=False):
    if not isinstance(raw_seat_ids, list) or (not allow_empty and not raw_seat_ids):
        raise ValidationError("seat_ids must be a non-empty list of positive integers.")

    cleaned = []
    for item in raw_seat_ids:
        if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
            raise ValidationError("Each seat ID must be a positive integer.")
        cleaned.append(item)

    if len(set(cleaned)) != len(cleaned):
        raise ValidationError("Duplicate seat IDs are not allowed.")

    if len(cleaned) > settings.MAX_SEATS_PER_HOLD:
        raise ValidationError(
            f"You can hold at most {settings.MAX_SEATS_PER_HOLD} seats at once."
        )

    return sorted(cleaned)


def validate_seat_id(raw_seat_id):
    if isinstance(raw_seat_id, bool) or not isinstance(raw_seat_id, int) or raw_seat_id <= 0:
        raise ValidationError("seat_id must be a positive integer.")
    return raw_seat_id


def validate_idempotency_key(raw_key):
    if not isinstance(raw_key, str):
        raise ValidationError("idempotency_key must be a non-empty string.")
    key = raw_key.strip()
    if not key:
        raise ValidationError("idempotency_key is required.")
    if len(key) > 100:
        raise ValidationError("idempotency_key must be at most 100 characters.")
    return key


def _seat_ids_key(seat_ids):
    return ",".join(str(seat_id) for seat_id in sorted(seat_ids))


def _row_index(row_label):
    if row_label and len(row_label) == 1 and row_label.isalpha():
        return ord(row_label.upper()) - ord("A")
    return 0


def _serialize_order(order, idempotent_replay=False):
    return {
        "order_id": order.id,
        "status": order.status,
        "seat_codes": order.seat_codes,
        "total_amount": str(order.total_amount),
        "payment_ref": order.payment_ref,
        "refund_ref": order.refund_ref,
        "idempotency_key": order.idempotency_key,
        "created_at": order.created_at.isoformat(),
        "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "idempotent_replay": idempotent_replay,
    }


def _handle_existing_order(order, expected_seat_ids_key):
    if order.seat_ids_key != expected_seat_ids_key:
        raise ConflictError("Idempotency key was already used for different seats.")

    if order.status == Order.Status.PAID:
        return _serialize_order(order, idempotent_replay=True)

    if order.status == Order.Status.PENDING:
        raise ConflictError("A payment with this idempotency key is already in progress.")

    if order.status == Order.Status.REFUNDED:
        raise ConflictError(
            "This payment was already refunded because the hold could not be finalized."
        )

    raise ConflictError(
        "This payment attempt already failed. Use a new idempotency key to retry."
    )


def _prune_viewer_map(raw_map, now_ts):
    cleaned = {}
    changed = False
    for seat_id, viewers in raw_map.items():
        active = {k: exp for k, exp in viewers.items() if exp > now_ts}
        if len(active) != len(viewers):
            changed = True
        if active:
            cleaned[seat_id] = active
    return cleaned, changed


def record_seat_viewers(user, raw_seat_ids):
    """Record informational viewer heartbeat for selected seats (never locks seats)."""
    seat_ids = validate_seat_ids(raw_seat_ids, allow_empty=True)
    if seat_ids:
        existing_count = Seat.objects.filter(id__in=seat_ids).count()
        if existing_count != len(seat_ids):
            raise ValidationError("One or more requested seats do not exist.")

    viewer_key = f"u:{user.id}"
    now_ts = time.time()
    expires_ts = now_ts + settings.VIEWER_TTL_SECONDS
    seat_id_set = set(seat_ids)

    with _viewer_lock:
        current = cache.get(_VIEWER_CACHE_KEY) or {}
        cleaned, _ = _prune_viewer_map(current, now_ts)

        # Remove this viewer from any seat they are no longer viewing.
        for sid in list(cleaned.keys()):
            if sid not in seat_id_set and viewer_key in cleaned[sid]:
                del cleaned[sid][viewer_key]
                if not cleaned[sid]:
                    del cleaned[sid]

        for sid in seat_ids:
            cleaned.setdefault(sid, {})[viewer_key] = expires_ts

        cache.set(_VIEWER_CACHE_KEY, cleaned, timeout=None)
        counts = {str(sid): len(cleaned.get(sid, {})) for sid in seat_ids}

    return {"viewer_counts": counts, "ttl_seconds": settings.VIEWER_TTL_SECONDS}


def get_viewer_counts():
    """Return {seat_id: active_viewer_count} from cache."""
    now_ts = time.time()
    with _viewer_lock:
        current = cache.get(_VIEWER_CACHE_KEY) or {}
        cleaned, changed = _prune_viewer_map(current, now_ts)
        if changed:
            cache.set(_VIEWER_CACHE_KEY, cleaned, timeout=None)
        return {sid: len(viewers) for sid, viewers in cleaned.items()}


def process_waitlist_for_expired_holds(seat_ids=None):
    """
    Advance waitlist offers lazily (no background cron required):
    - Expire stale offers whose claim window elapsed.
    - Cancel active waitlist entries for sold seats.
    - For free or expired-held seats with waiting users and no active offer,
      offer the seat to the oldest waiting user in FIFO order.
    """
    def _op():
        now = timezone.now()
        offer_expiry = now + timedelta(minutes=settings.WAITLIST_OFFER_MINUTES)

        with transaction.atomic():
            expired_qs = WaitlistEntry.objects.filter(
                status=WaitlistEntry.Status.OFFERED,
                offer_expires_at__lte=now,
            )
            if seat_ids is not None:
                expired_qs = expired_qs.filter(seat_id__in=seat_ids)
            expired_qs.update(status=WaitlistEntry.Status.EXPIRED)

            sold_cancel_qs = WaitlistEntry.objects.filter(
                seat__status=Seat.Status.SOLD,
                status__in=[WaitlistEntry.Status.WAITING, WaitlistEntry.Status.OFFERED],
            )
            if seat_ids is not None:
                sold_cancel_qs = sold_cancel_qs.filter(seat_id__in=seat_ids)
            sold_cancel_qs.update(status=WaitlistEntry.Status.CANCELLED)

            active_offered_seat_ids = set(
                WaitlistEntry.objects.filter(
                    status=WaitlistEntry.Status.OFFERED,
                    offer_expires_at__gt=now,
                ).values_list("seat_id", flat=True)
            )

            candidate_qs = Seat.objects.filter(
                Q(status=Seat.Status.FREE)
                | Q(status=Seat.Status.HELD, held_until__lte=now),
                waitlist_entries__status=WaitlistEntry.Status.WAITING,
            )
            if seat_ids is not None:
                candidate_qs = candidate_qs.filter(id__in=seat_ids)
            if active_offered_seat_ids:
                candidate_qs = candidate_qs.exclude(id__in=active_offered_seat_ids)

            candidate_ids = list(candidate_qs.values_list("id", flat=True).distinct())

        for sid in candidate_ids:
            try:
                with transaction.atomic():
                    if WaitlistEntry.objects.filter(
                        seat_id=sid,
                        status=WaitlistEntry.Status.OFFERED,
                        offer_expires_at__gt=now,
                    ).exists():
                        continue

                    # Cleanly release expired hold so Seat CheckConstraints stay valid.
                    Seat.objects.filter(
                        id=sid,
                        status=Seat.Status.HELD,
                        held_until__lte=now,
                    ).update(
                        status=Seat.Status.FREE,
                        held_by=None,
                        held_until=None,
                    )

                    if not Seat.objects.filter(id=sid, status=Seat.Status.FREE).exists():
                        continue

                    next_entry = (
                        WaitlistEntry.objects.filter(
                            seat_id=sid,
                            status=WaitlistEntry.Status.WAITING,
                        )
                        .order_by("created_at", "id")
                        .first()
                    )
                    if next_entry is None:
                        continue

                    WaitlistEntry.objects.filter(
                        id=next_entry.id,
                        status=WaitlistEntry.Status.WAITING,
                    ).update(
                        status=WaitlistEntry.Status.OFFERED,
                        offered_at=now,
                        offer_expires_at=offer_expiry,
                    )
            except IntegrityError:
                # Another concurrent request offered this seat first; safe to skip.
                continue

    _run_with_db_retry(_op)


def release_expired_holds():
    """Optional cleanup helper; reads and holds already treat expired holds as free."""
    process_waitlist_for_expired_holds()
    now = timezone.now()

    def _op():
        with transaction.atomic():
            return Seat.objects.filter(
                status=Seat.Status.HELD,
                held_until__lte=now,
            ).update(
                status=Seat.Status.FREE,
                held_by=None,
                held_until=None,
            )

    return _run_with_db_retry(_op)


def _suggest_nearby_seats(target_seats, exclude_ids, count, now, other_offered_ids):
    """Suggest up to `count` free nearby seats (same row first, then adjacent rows)."""
    if count <= 0 or not target_seats:
        return []

    candidates = Seat.objects.filter(
        Q(status=Seat.Status.FREE)
        | Q(status=Seat.Status.HELD, held_until__lte=now),
    ).exclude(id__in=set(exclude_ids) | set(other_offered_ids))

    def score(seat):
        seat_row_idx = _row_index(seat.row)
        best = None
        for target in target_seats:
            row_dist = abs(seat_row_idx - _row_index(target.row))
            num_dist = abs(seat.number - target.number)
            key = (row_dist, num_dist, seat_row_idx, seat.number)
            if best is None or key < best:
                best = key
        return best

    ranked = sorted(candidates, key=score)[:count]
    return [
        {"id": seat.id, "code": seat.code, "price": str(seat.price)}
        for seat in ranked
    ]


def list_seats(user=None):
    """Return all seats with effective status, viewer counts, and waitlist state."""
    process_waitlist_for_expired_holds()
    now = timezone.now()
    user_id = user.id if user and user.is_authenticated else None
    viewer_counts = get_viewer_counts()

    active_offers = {
        entry.seat_id: entry
        for entry in WaitlistEntry.objects.filter(
            status=WaitlistEntry.Status.OFFERED,
            offer_expires_at__gt=now,
        )
    }
    waitlist_counts = dict(
        WaitlistEntry.objects.filter(status=WaitlistEntry.Status.WAITING)
        .values("seat_id")
        .annotate(total=Count("id"))
        .values_list("seat_id", "total")
    )
    my_waitlist_seat_ids = set()
    if user_id is not None:
        my_waitlist_seat_ids = set(
            WaitlistEntry.objects.filter(
                user_id=user_id,
                status__in=[WaitlistEntry.Status.WAITING, WaitlistEntry.Status.OFFERED],
            ).values_list("seat_id", flat=True)
        )

    seats = []
    for seat in Seat.objects.all().order_by("row", "number"):
        offer = active_offers.get(seat.id)
        offered_to_me = offer is not None and user_id is not None and offer.user_id == user_id
        offered_to_other = offer is not None and not offered_to_me
        offer_expires_at = None

        if seat.status == Seat.Status.SOLD:
            effective_status = Seat.Status.SOLD
            held_until = None
            held_by_me = False
            sold_to_me = user_id is not None and seat.sold_to_id == user_id
        elif (
            seat.status == Seat.Status.HELD
            and seat.held_until is not None
            and seat.held_until > now
        ):
            effective_status = Seat.Status.HELD
            held_until = seat.held_until.isoformat()
            held_by_me = user_id is not None and seat.held_by_id == user_id
            sold_to_me = False
        elif offer is not None:
            effective_status = Seat.Status.HELD
            held_until = offer.offer_expires_at.isoformat()
            held_by_me = False
            sold_to_me = False
            if offered_to_me:
                offer_expires_at = offer.offer_expires_at.isoformat()
        else:
            effective_status = Seat.Status.FREE
            held_until = None
            held_by_me = False
            sold_to_me = False

        seats.append(
            {
                "id": seat.id,
                "code": seat.code,
                "row": seat.row,
                "number": seat.number,
                "price": str(seat.price),
                "status": effective_status,
                "held_until": held_until,
                "held_by_me": held_by_me,
                "sold_to_me": sold_to_me,
                "viewer_count": viewer_counts.get(seat.id, 0),
                "waitlist_count": waitlist_counts.get(seat.id, 0),
                "offered_to_me": offered_to_me,
                "offered_to_other": offered_to_other,
                "offer_expires_at": offer_expires_at,
                "on_my_waitlist": seat.id in my_waitlist_seat_ids,
            }
        )

    return {
        "server_time": now.isoformat(),
        "hold_duration_minutes": settings.HOLD_DURATION_MINUTES,
        "max_seats_per_hold": settings.MAX_SEATS_PER_HOLD,
        "waitlist_offer_minutes": settings.WAITLIST_OFFER_MINUTES,
        "seats": seats,
    }


def hold_seats(user, raw_seat_ids):
    """Atomically hold all requested seats for HOLD_DURATION_MINUTES or none."""
    seat_ids = validate_seat_ids(raw_seat_ids)

    existing_count = Seat.objects.filter(id__in=seat_ids).count()
    if existing_count != len(seat_ids):
        raise ValidationError("One or more requested seats do not exist.")

    process_waitlist_for_expired_holds(seat_ids)

    def _op():
        try:
            with transaction.atomic():
                now = timezone.now()
                expires_at = now + timedelta(minutes=settings.HOLD_DURATION_MINUTES)

                other_offered = set(
                    WaitlistEntry.objects.filter(
                        seat_id__in=seat_ids,
                        status=WaitlistEntry.Status.OFFERED,
                        offer_expires_at__gt=now,
                    )
                    .exclude(user=user)
                    .values_list("seat_id", flat=True)
                )
                if other_offered:
                    raise _HoldConflict()

                # Single conditional UPDATE prevents race conditions without select_for_update().
                updated = Seat.objects.filter(
                    Q(status=Seat.Status.FREE)
                    | Q(status=Seat.Status.HELD, held_until__lte=now),
                    id__in=seat_ids,
                ).update(
                    status=Seat.Status.HELD,
                    held_by=user,
                    held_until=expires_at,
                )

                if updated != len(seat_ids):
                    transaction.set_rollback(True)
                    raise _HoldConflict()

                WaitlistEntry.objects.filter(
                    seat_id__in=seat_ids,
                    user=user,
                    status=WaitlistEntry.Status.OFFERED,
                ).update(status=WaitlistEntry.Status.CLAIMED)

                held_seats = list(
                    Seat.objects.filter(id__in=seat_ids)
                    .order_by("row", "number")
                    .values("id", "code", "price")
                )
                return {
                    "server_time": now.isoformat(),
                    "held_until": expires_at.isoformat(),
                    "seat_ids": [seat["id"] for seat in held_seats],
                    "seat_codes": [seat["code"] for seat in held_seats],
                    "total_amount": str(
                        sum((seat["price"] for seat in held_seats), Decimal("0.00"))
                    ),
                }
        except _HoldConflict:
            now = timezone.now()
            other_offered_ids = set(
                WaitlistEntry.objects.filter(
                    status=WaitlistEntry.Status.OFFERED,
                    offer_expires_at__gt=now,
                )
                .exclude(user=user)
                .values_list("seat_id", flat=True)
            )
            requested_seats = list(
                Seat.objects.filter(id__in=seat_ids).order_by("row", "number")
            )
            unavailable = [
                seat
                for seat in requested_seats
                if seat.status == Seat.Status.SOLD
                or (
                    seat.status == Seat.Status.HELD
                    and seat.held_until is not None
                    and seat.held_until > now
                )
                or seat.id in other_offered_ids
            ]
            unavailable_ids = [seat.id for seat in unavailable]
            unavailable_codes = [seat.code for seat in unavailable]
            targets = unavailable if unavailable else requested_seats
            suggested = _suggest_nearby_seats(
                targets,
                exclude_ids=seat_ids,
                count=len(seat_ids),
                now=now,
                other_offered_ids=other_offered_ids,
            )

            if len(unavailable_codes) == 1:
                msg = f"Seat {unavailable_codes[0]} was just taken. Please pick another seat."
            elif unavailable_codes:
                msg = (
                    f"Seats {', '.join(unavailable_codes)} were just taken. "
                    "Please pick other seats."
                )
            else:
                msg = "One or more requested seats are no longer available. Please try again."

            raise ConflictError(
                msg,
                extra={
                    "unavailable_seat_ids": unavailable_ids,
                    "unavailable_seat_codes": unavailable_codes,
                    "suggested_seats": suggested,
                },
            )

    return _run_with_db_retry(_op)


def join_waitlist(user, raw_seat_id):
    """Add the user to the FIFO waitlist for a currently held or offered seat."""
    seat_id = validate_seat_id(raw_seat_id)
    seat = Seat.objects.filter(id=seat_id).first()
    if seat is None:
        raise ValidationError("Requested seat does not exist.")

    process_waitlist_for_expired_holds([seat_id])

    def _op():
        now = timezone.now()
        with transaction.atomic():
            current_seat = Seat.objects.get(id=seat_id)
            if current_seat.status == Seat.Status.SOLD:
                raise ConflictError("This seat is already sold.")

            is_actively_held = (
                current_seat.status == Seat.Status.HELD
                and current_seat.held_until is not None
                and current_seat.held_until > now
            )
            if is_actively_held and current_seat.held_by_id == user.id:
                raise ConflictError("You already hold this seat.")

            active_offer = WaitlistEntry.objects.filter(
                seat_id=seat_id,
                status=WaitlistEntry.Status.OFFERED,
                offer_expires_at__gt=now,
            ).first()
            if active_offer is not None and active_offer.user_id == user.id:
                raise ConflictError(
                    "This seat is already offered to you. Claim it from My Bookings."
                )

            if not is_actively_held and active_offer is None:
                raise ConflictError(
                    f"Seat {current_seat.code} is free — you can select and hold it directly."
                )

            try:
                with transaction.atomic():
                    entry = WaitlistEntry.objects.create(
                        seat=current_seat,
                        user=user,
                        status=WaitlistEntry.Status.WAITING,
                    )
            except IntegrityError:
                raise ConflictError("You are already on the waitlist for this seat.")

            position = WaitlistEntry.objects.filter(
                Q(created_at__lt=entry.created_at)
                | Q(created_at=entry.created_at, id__lte=entry.id),
                seat_id=seat_id,
                status=WaitlistEntry.Status.WAITING,
            ).count()

            return {
                "id": entry.id,
                "seat_id": current_seat.id,
                "seat_code": current_seat.code,
                "status": entry.status,
                "position": position,
            }

    return _run_with_db_retry(_op)


def leave_waitlist(user, raw_seat_id):
    """Cancel the user's active waitlist entry (advancing the offer if they held it)."""
    seat_id = validate_seat_id(raw_seat_id)

    def _op():
        with transaction.atomic():
            entry = WaitlistEntry.objects.filter(
                seat_id=seat_id,
                user=user,
                status__in=[WaitlistEntry.Status.WAITING, WaitlistEntry.Status.OFFERED],
            ).first()
            if entry is None:
                raise ConflictError("You are not on the waitlist for this seat.")

            was_offered = entry.status == WaitlistEntry.Status.OFFERED
            entry.status = WaitlistEntry.Status.CANCELLED
            entry.save(update_fields=["status"])
            return was_offered

    was_offered = _run_with_db_retry(_op)
    if was_offered:
        process_waitlist_for_expired_holds([seat_id])
    return {"seat_id": seat_id, "status": "cancelled"}


def mock_charge(amount, idempotency_key):
    """Mock payment gateway charge. Patch in tests to simulate declines or delays."""
    return f"MOCK-{uuid.uuid4().hex[:12].upper()}"


def mock_refund(payment_ref, amount):
    """Mock payment gateway refund."""
    return f"REFUND-{uuid.uuid4().hex[:12].upper()}"


def pay_for_seats(user, raw_seat_ids, raw_idempotency_key):
    """
    Pay for held seats safely using a 3-phase flow:
    1. Reserve an Order row under (user, idempotency_key) and pre-verify holds (no charge yet).
    2. Charge the mock gateway outside the DB write lock (never retried on DB lock errors).
    3. Conditionally mark seats SOLD and Order PAID atomically; refund if any hold was lost.
    """
    seat_ids = validate_seat_ids(raw_seat_ids)
    idempotency_key = validate_idempotency_key(raw_idempotency_key)
    ids_key = _seat_ids_key(seat_ids)

    # Phase 1: Idempotency check + hold ownership/expiry pre-check + PENDING order creation.
    def _reserve_order():
        with transaction.atomic():
            existing = Order.objects.filter(
                user=user, idempotency_key=idempotency_key
            ).first()
            if existing is not None:
                return None, _handle_existing_order(existing, ids_key)

            all_seats = list(Seat.objects.filter(id__in=seat_ids).order_by("row", "number"))
            if len(all_seats) != len(seat_ids):
                raise ValidationError("One or more requested seats do not exist.")

            now = timezone.now()
            unavailable = [
                seat.code
                for seat in all_seats
                if not (
                    seat.status == Seat.Status.HELD
                    and seat.held_by_id == user.id
                    and seat.held_until is not None
                    and seat.held_until > now
                )
            ]
            if unavailable:
                raise ConflictError(
                    f"Seats not actively held by you: {', '.join(unavailable)}. No charge was made."
                )

            seat_codes = sorted(seat.code for seat in all_seats)
            total_amount = sum((seat.price for seat in all_seats), Decimal("0.00"))

            try:
                with transaction.atomic():
                    order = Order.objects.create(
                        user=user,
                        idempotency_key=idempotency_key,
                        seat_ids_key=ids_key,
                        seat_codes=seat_codes,
                        total_amount=total_amount,
                        status=Order.Status.PENDING,
                    )
            except IntegrityError:
                existing = Order.objects.get(
                    user=user, idempotency_key=idempotency_key
                )
                return None, _handle_existing_order(existing, ids_key)

            return order, None

    order, replay_response = _run_with_db_retry(_reserve_order)
    if replay_response is not None:
        return replay_response

    # Phase 2: External payment call happens outside any DB transaction/lock.
    try:
        payment_ref = mock_charge(order.total_amount, idempotency_key)
    except PaymentDeclinedError:
        def _mark_failed():
            with transaction.atomic():
                Order.objects.filter(id=order.id, status=Order.Status.PENDING).update(
                    status=Order.Status.FAILED
                )

        _run_with_db_retry(_mark_failed)
        raise
    except Exception:
        def _mark_failed():
            with transaction.atomic():
                Order.objects.filter(id=order.id, status=Order.Status.PENDING).update(
                    status=Order.Status.FAILED
                )

        _run_with_db_retry(_mark_failed)
        raise

    # Phase 3: Re-check hold ownership and expiry atomically while finalizing the sale.
    def _finalize():
        with transaction.atomic():
            now = timezone.now()
            updated_seats = Seat.objects.filter(
                id__in=seat_ids,
                status=Seat.Status.HELD,
                held_by=user,
                held_until__gt=now,
            ).update(
                status=Seat.Status.SOLD,
                sold_to=user,
                order=order,
                held_by=None,
                held_until=None,
            )

            if updated_seats != len(seat_ids):
                transaction.set_rollback(True)
                return None

            updated_orders = Order.objects.filter(
                id=order.id,
                status=Order.Status.PENDING,
            ).update(
                status=Order.Status.PAID,
                payment_ref=payment_ref,
                paid_at=now,
            )
            if updated_orders != 1:
                transaction.set_rollback(True)
                return None

            WaitlistEntry.objects.filter(
                seat_id__in=seat_ids,
                status__in=[WaitlistEntry.Status.WAITING, WaitlistEntry.Status.OFFERED],
            ).update(status=WaitlistEntry.Status.CANCELLED)

            return now

    paid_at = _run_with_db_retry(_finalize)

    if paid_at is None:
        refund_ref = mock_refund(payment_ref, order.total_amount)

        def _mark_refunded():
            with transaction.atomic():
                Order.objects.filter(id=order.id, status=Order.Status.PENDING).update(
                    status=Order.Status.REFUNDED,
                    payment_ref=payment_ref,
                    refund_ref=refund_ref,
                )

        _run_with_db_retry(_mark_refunded)
        raise ConflictError(
            "Hold expired or seats were no longer held by you. Your payment was refunded."
        )

    order.refresh_from_db()
    return _serialize_order(order, idempotent_replay=False)


def get_my_bookings(user):
    """Return the user's active holds, waitlist entries, and order history."""
    process_waitlist_for_expired_holds()
    now = timezone.now()
    active_holds = [
        {
            "id": seat.id,
            "code": seat.code,
            "price": str(seat.price),
            "held_until": seat.held_until.isoformat(),
        }
        for seat in Seat.objects.filter(
            status=Seat.Status.HELD,
            held_by=user,
            held_until__gt=now,
        ).order_by("row", "number")
    ]

    waitlist_entries = list(
        WaitlistEntry.objects.select_related("seat")
        .filter(
            user=user,
            status__in=[WaitlistEntry.Status.WAITING, WaitlistEntry.Status.OFFERED],
        )
        .order_by("created_at", "id")
    )
    waitlist = []
    for entry in waitlist_entries:
        position = None
        if entry.status == WaitlistEntry.Status.WAITING:
            position = WaitlistEntry.objects.filter(
                Q(created_at__lt=entry.created_at)
                | Q(created_at=entry.created_at, id__lte=entry.id),
                seat_id=entry.seat_id,
                status=WaitlistEntry.Status.WAITING,
            ).count()
        waitlist.append(
            {
                "id": entry.id,
                "seat_id": entry.seat_id,
                "seat_code": entry.seat.code,
                "price": str(entry.seat.price),
                "status": entry.status,
                "position": position,
                "offer_expires_at": (
                    entry.offer_expires_at.isoformat() if entry.offer_expires_at else None
                ),
            }
        )

    orders = [
        _serialize_order(order)
        for order in Order.objects.filter(user=user).order_by("-created_at")
    ]
    return {
        "server_time": now.isoformat(),
        "active_holds": active_holds,
        "waitlist": waitlist,
        "orders": orders,
    }
