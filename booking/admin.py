from django.contrib import admin

from .models import Order, Seat, WaitlistEntry


@admin.register(Seat)
class SeatAdmin(admin.ModelAdmin):
    list_display = ("code", "row", "number", "price", "status", "held_by", "held_until", "sold_to", "order")
    list_filter = ("status", "row")
    search_fields = ("code",)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "status", "total_amount", "idempotency_key", "created_at", "paid_at")
    list_filter = ("status",)
    search_fields = ("idempotency_key", "payment_ref", "user__username")


@admin.register(WaitlistEntry)
class WaitlistEntryAdmin(admin.ModelAdmin):
    list_display = ("id", "seat", "user", "status", "created_at", "offered_at", "offer_expires_at")
    list_filter = ("status",)
    search_fields = ("seat__code", "user__username")

