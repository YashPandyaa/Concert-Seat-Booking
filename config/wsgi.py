import os
import threading

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()

_bootstrap_lock = threading.Lock()
_bootstrapped = False


def _bootstrap_vercel_db():
    global _bootstrapped
    if _bootstrapped:
        return
    with _bootstrap_lock:
        if _bootstrapped:
            return
        from django.contrib.auth import get_user_model
        from django.core.management import call_command

        call_command("migrate", interactive=False, verbosity=0)
        call_command("seed_seats", verbosity=0)

        User = get_user_model()
        for username in ("alice", "bob"):
            user, created = User.objects.get_or_create(username=username)
            if created:
                user.set_password("TestPass123!")
                user.save(update_fields=["password"])

        _bootstrapped = True


if os.environ.get("VERCEL"):
    _bootstrap_vercel_db()

# Vercel's @vercel/python runtime looks for a WSGI callable named `app`.
app = application
