from django.conf import settings
from django.db import models
from django.db.models import Q


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"
        REFUNDED = "refunded", "Refunded"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="orders",
    )
    idempotency_key = models.CharField(max_length=100)
    seat_ids_key = models.CharField(max_length=100)
    seat_codes = models.JSONField()
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.PENDING,
    )
    payment_ref = models.CharField(max_length=64, blank=True, default="")
    refund_ref = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "idempotency_key"],
                name="unique_order_user_idempotency_key",
            ),
            models.CheckConstraint(
                check=Q(total_amount__gt=0),
                name="order_total_positive",
            ),
            models.CheckConstraint(
                check=~Q(status="paid") | Q(paid_at__isnull=False),
                name="order_paid_has_timestamp",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="idx_order_user_created"),
        ]

    def __str__(self):
        return f"Order #{self.pk} ({self.user}) - {self.status}"


class Seat(models.Model):
    class Status(models.TextChoices):
        FREE = "free", "Free"
        HELD = "held", "Held"
        SOLD = "sold", "Sold"

    code = models.CharField(max_length=10, unique=True)
    row = models.CharField(max_length=5)
    number = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=8, decimal_places=2)
    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.FREE,
    )
    held_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="held_seats",
    )
    held_until = models.DateTimeField(null=True, blank=True)
    sold_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sold_seats",
    )
    order = models.ForeignKey(
        Order,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="seats",
    )

    class Meta:
        ordering = ["row", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["row", "number"],
                name="unique_seat_row_number",
            ),
            models.CheckConstraint(
                check=Q(price__gt=0),
                name="seat_price_positive",
            ),
            models.CheckConstraint(
                check=~Q(status="free")
                | (
                    Q(held_by__isnull=True)
                    & Q(held_until__isnull=True)
                    & Q(sold_to__isnull=True)
                    & Q(order__isnull=True)
                ),
                name="seat_free_clean_state",
            ),
            models.CheckConstraint(
                check=~Q(status="held")
                | (
                    Q(held_by__isnull=False)
                    & Q(held_until__isnull=False)
                    & Q(sold_to__isnull=True)
                    & Q(order__isnull=True)
                ),
                name="seat_held_requires_owner_and_expiry",
            ),
            models.CheckConstraint(
                check=~Q(status="sold")
                | (
                    Q(sold_to__isnull=False)
                    & Q(order__isnull=False)
                    & Q(held_by__isnull=True)
                    & Q(held_until__isnull=True)
                ),
                name="seat_sold_requires_buyer_and_order",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "held_until"], name="idx_seat_status_held_until"),
        ]

    def __str__(self):
        return f"{self.code} ({self.status})"


class WaitlistEntry(models.Model):
    class Status(models.TextChoices):
        WAITING = "waiting", "Waiting"
        OFFERED = "offered", "Offered"
        CLAIMED = "claimed", "Claimed"
        EXPIRED = "expired", "Expired"
        CANCELLED = "cancelled", "Cancelled"

    seat = models.ForeignKey(
        Seat,
        on_delete=models.CASCADE,
        related_name="waitlist_entries",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="waitlist_entries",
    )
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.WAITING,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    offered_at = models.DateTimeField(null=True, blank=True)
    offer_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["seat", "user"],
                condition=Q(status__in=["waiting", "offered"]),
                name="unique_active_waitlist_seat_user",
            ),
            models.UniqueConstraint(
                fields=["seat"],
                condition=Q(status="offered"),
                name="unique_active_waitlist_offer_per_seat",
            ),
            models.CheckConstraint(
                check=~Q(status="offered") | Q(offer_expires_at__isnull=False),
                name="waitlist_offered_has_expiry",
            ),
        ]
        indexes = [
            models.Index(
                fields=["seat", "status", "created_at", "id"],
                name="idx_waitlist_fifo",
            ),
        ]

    def __str__(self):
        return f"Waitlist {self.seat.code} - {self.user} ({self.status})"

