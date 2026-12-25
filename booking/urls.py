from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("api/seats/", views.api_seats, name="api_seats"),
    path("api/seats/viewing/", views.api_viewing, name="api_viewing"),
    path("api/hold/", views.api_hold, name="api_hold"),
    path("api/pay/", views.api_pay, name="api_pay"),
    path("api/waitlist/", views.api_waitlist_join, name="api_waitlist_join"),
    path("api/waitlist/leave/", views.api_waitlist_leave, name="api_waitlist_leave"),
    path("api/my-bookings/", views.api_my_bookings, name="api_my_bookings"),
]
