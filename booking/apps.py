from django.apps import AppConfig
from django.db.backends.signals import connection_created
from django.template.context import BaseContext


def _fixed_base_context_copy(self):
    """Work around Django 5.0.6 + Python 3.14 incompatibility in BaseContext.__copy__."""
    duplicate = object.__new__(self.__class__)
    duplicate.__dict__ = self.__dict__.copy()
    duplicate.dicts = self.dicts[:]
    return duplicate


def configure_sqlite(sender, connection, **kwargs):
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=20000;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")


class BookingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "booking"

    def ready(self):
        BaseContext.__copy__ = _fixed_base_context_copy
        connection_created.connect(configure_sqlite, dispatch_uid="booking_configure_sqlite")

