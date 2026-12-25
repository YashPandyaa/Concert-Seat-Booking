# Concert Seat Booking Service (StagePass)

A minimal, concurrency-safe concert seat booking service built with Django 5, SQLite, and vanilla HTML/CSS/JavaScript.

## Built (This Project)

- `Seat`, `Order`, and `WaitlistEntry` models with database-level `UniqueConstraint`, partial unique constraints, `CheckConstraint`, and indexes
- Business logic isolated in `booking/services.py` with thin views in `booking/views.py`
- Atomic all-or-none holds (max 6 seats, 5-minute TTL) using `transaction.atomic()` and conditional `UPDATE`s (no `select_for_update()`)
- SQLite concurrency hardening: WAL mode, `busy_timeout=20000`, `timeout=20`, and exponential-backoff retry on `"database is locked"` errors
- Detailed `409 Conflict` responses returning exact `unavailable_seat_ids`, `unavailable_seat_codes`, and `suggested_seats` (closest same-row / adjacent-row free seats) with rollback of partial updates
- Automatic expiry: reads and holds treat `held_until <= now` as free (or offer the seat to the next FIFO waitlist user)
- FIFO waitlist for held/offered seats with a 2-minute claim window (`WAITLIST_OFFER_MINUTES`) before advancing to the next waiting user or releasing back to `free`
- Informational live seat viewer heartbeats via Django cache (`VIEWER_TTL_SECONDS = 30`, never locks seats)
- 3-phase payment flow: reserve `PENDING` order under `(user, idempotency_key)` -> mock charge outside DB lock -> conditional finalization with ownership/expiry re-check (refunds automatically if the hold is lost mid-charge)
- Per-user idempotency key enforcement (replays return the same order without double-charging; reusing a key for different seats returns `409`)
- Strict input validation, CSRF protection (JSON `403` handler), Django built-in login/logout, and proper HTTP status codes (`400`, `401`, `409`, plus `402` for declined mock payment)
- Responsive `StagePass` dashboard in plain HTML/CSS/JS: top bar, concert header, curved stage + seat map, colour legend, sticky booking summary, live 3-second polling without losing selection, nearby seat suggestions, viewer counts, waitlist UI, countdown timer, and My Bookings table
- 14 automated tests covering concurrent holds, `409` details + nearby suggestions, expired holds, payment after expiry, refund on mid-charge expiry, idempotent retries, partial seat unavailability, viewer heartbeats, FIFO waitlist handoff/leave, input validation, auth, CSRF, and lock retry

## Planned (Not Built)

- PostgreSQL, Redis, background workers, queue/waiting room, multi-event/venue support, and real payment gateway webhooks (see scaling note below).

## Setup & Run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_seats
.\.venv\Scripts\python.exe manage.py createsuperuser
.\.venv\Scripts\python.exe manage.py runserver
```

Open `http://127.0.0.1:8000/` in your browser (and `http://127.0.0.1:8000/admin/` for Django Admin).

## Run Tests

```powershell
.\.venv\Scripts\python.exe manage.py test -v 2
```

## API Endpoints

| Method | Path | Auth | Purpose |
| ------ | ---- | ---- | ------- |
| `GET` | `/api/seats/` | Optional | Returns all seats with effective status (`free`, `held`, `sold`), `held_until`, `held_by_me`, `sold_to_me`, `viewer_count`, waitlist metadata, and `server_time`. |
| `POST` | `/api/seats/viewing/` | Required (`401`) | Body: `{"seat_ids": [1, 2]}` (or `[]` to clear). Records informational viewer heartbeat (TTL 30s). |
| `POST` | `/api/hold/` | Required (`401`) | Body: `{"seat_ids": [1, 2]}`. Atomically holds 1–6 seats for 5 minutes (all or none). Returns `409` with `unavailable_seat_ids`, `unavailable_seat_codes`, and `suggested_seats` on conflict. |
| `POST` | `/api/pay/` | Required (`401`) | Body: `{"seat_ids": [1, 2], "idempotency_key": "..."}` (also accepts `Idempotency-Key` header). Verifies ownership/expiry, charges mock gateway once, marks seats `sold`. Returns `409` on expired hold, key mismatch, or refunded race; `402` if declined. |
| `POST` | `/api/waitlist/` | Required (`401`) | Body: `{"seat_id": 1}`. Joins FIFO waitlist for a currently held/offered seat. |
| `POST` | `/api/waitlist/leave/` | Required (`401`) | Body: `{"seat_id": 1}`. Leaves waitlist and advances offer to the next waiting user if applicable. |
| `GET` | `/api/my-bookings/` | Required (`401`) | Returns active holds, waitlist entries/offers, and order history. |

All `POST` requests require a valid CSRF token (`X-CSRFToken` header matching the `csrftoken` cookie).

## Design Note: Scaling to 50,000 Seats & 500,000 Users in 10 Minutes (Planned)

- **Move from SQLite to PostgreSQL**: SQLite allows only one writer at a time; PostgreSQL supports high-concurrency row-level locking (`SELECT ... FOR UPDATE SKIP LOCKED` or conditional `UPDATE`) across many app servers.
- **Admission control with a waiting room**: Place a CDN-backed virtual queue / rate limiter in front of booking endpoints so 500k users trickle into the write path at a sustainable rate instead of hammering the database simultaneously.
- **Cache hot seat-map reads in Redis**: Serve `GET /api/seats/` from a short-TTL Redis snapshot (or section-level bitmaps/hashes) updated on seat state changes, keeping 95%+ of read traffic off the primary database.
- **Partition seats by event and section**: Model `Event` and `Section` so locks, queries, and seat-map payloads stay small (e.g., 500–2,000 seats per section instead of loading 50,000 rows per request).
- **Atomic Redis holds + durable DB commit**: Optionally pre-claim holds atomically in Redis Lua scripts with native TTL expiry, then persist holds/orders asynchronously or synchronously to Postgres while keeping Postgres unique/check constraints as the final source of truth.
- **Decoupled payment webhooks & reconciliation**: Integrate a real payment provider with idempotency keys, handle asynchronous webhooks via a message queue (Celery/SQS), and run a reconciliation job to refund/release any stuck `PENDING` orders after timeouts.
