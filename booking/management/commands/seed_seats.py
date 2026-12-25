from decimal import Decimal

from django.core.management.base import BaseCommand

from booking.models import Seat

ROWS = [
    ("A", Decimal("150.00")),
    ("B", Decimal("120.00")),
    ("C", Decimal("100.00")),
    ("D", Decimal("80.00")),
    ("E", Decimal("60.00")),
]
SEATS_PER_ROW = 10


class Command(BaseCommand):
    help = "Create default concert seats (A1-E10) idempotently."

    def handle(self, *args, **options):
        created = 0
        for row, price in ROWS:
            for number in range(1, SEATS_PER_ROW + 1):
                code = f"{row}{number}"
                _, was_created = Seat.objects.get_or_create(
                    code=code,
                    defaults={
                        "row": row,
                        "number": number,
                        "price": price,
                        "status": Seat.Status.FREE,
                    },
                )
                if was_created:
                    created += 1

        self.stdout.write(
            self.style.SUCCESS(f"Seed complete: {created} seat(s) created (total: {Seat.objects.count()}).")
        )

