import json

from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from . import services


def _parse_json_body(request):
    if not request.body:
        raise services.ValidationError("Request body must be valid JSON.")
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise services.ValidationError("Request body must be valid JSON.")
    if not isinstance(data, dict):
        raise services.ValidationError("JSON body must be an object.")
    return data


def _require_auth(request):
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Authentication required."}, status=401)
    return None


def _error_response(exc):
    payload = {"error": exc.message, **exc.extra}
    return JsonResponse(payload, status=exc.status_code)


def csrf_failure(request, reason=""):
    return JsonResponse(
        {"error": f"CSRF verification failed: {reason}"},
        status=403,
    )


@ensure_csrf_cookie
@require_GET
def dashboard(request):
    return render(request, "booking/dashboard.html")


@ensure_csrf_cookie
@require_GET
def api_seats(request):
    return JsonResponse(services.list_seats(request.user))


@require_POST
def api_hold(request):
    auth_error = _require_auth(request)
    if auth_error is not None:
        return auth_error

    try:
        payload = _parse_json_body(request)
        result = services.hold_seats(request.user, payload.get("seat_ids"))
        return JsonResponse(result, status=200)
    except services.BookingError as exc:
        return _error_response(exc)


@require_POST
def api_pay(request):
    auth_error = _require_auth(request)
    if auth_error is not None:
        return auth_error

    try:
        payload = _parse_json_body(request)
        idempotency_key = payload.get("idempotency_key")
        if idempotency_key is None:
            idempotency_key = request.headers.get("Idempotency-Key")
        result = services.pay_for_seats(
            request.user,
            payload.get("seat_ids"),
            idempotency_key,
        )
        return JsonResponse(result, status=200)
    except services.BookingError as exc:
        return _error_response(exc)


@require_POST
def api_viewing(request):
    auth_error = _require_auth(request)
    if auth_error is not None:
        return auth_error

    try:
        payload = _parse_json_body(request)
        result = services.record_seat_viewers(request.user, payload.get("seat_ids", []))
        return JsonResponse(result, status=200)
    except services.BookingError as exc:
        return _error_response(exc)


@require_POST
def api_waitlist_join(request):
    auth_error = _require_auth(request)
    if auth_error is not None:
        return auth_error

    try:
        payload = _parse_json_body(request)
        result = services.join_waitlist(request.user, payload.get("seat_id"))
        return JsonResponse(result, status=200)
    except services.BookingError as exc:
        return _error_response(exc)


@require_POST
def api_waitlist_leave(request):
    auth_error = _require_auth(request)
    if auth_error is not None:
        return auth_error

    try:
        payload = _parse_json_body(request)
        result = services.leave_waitlist(request.user, payload.get("seat_id"))
        return JsonResponse(result, status=200)
    except services.BookingError as exc:
        return _error_response(exc)


@require_GET
def api_my_bookings(request):
    auth_error = _require_auth(request)
    if auth_error is not None:
        return auth_error

    return JsonResponse(services.get_my_bookings(request.user))
