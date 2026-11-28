"""Part 1b fix: two bookings racing for the same slot.

``_validate_slot`` checks the diary before the insert, but a second request can
take the slot between that check and ``Appointment.objects.create``. The
database constraint ``uq_appointments_active_slot`` then raises IntegrityError,
which must reach the customer as the ordinary "already booked" message rather
than "Something went wrong".
"""

from datetime import time as dt_time, timedelta
from unittest import mock

from django.db import IntegrityError
from django.test import override_settings
from django.utils import timezone as dj_timezone

from core import services
from core.models import APPOINTMENT_PENDING, Appointment, Vehicle
from core.services import ServiceError, ValidationError

from .base import RoleTestCase

FAST_HASHER = ["django.contrib.auth.hashers.MD5PasswordHasher"]
SLOT_TAKEN = "That date and time is already booked. Please choose another slot."


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class BookingSlotRaceTests(RoleTestCase):
    def setUp(self):
        self.service = self.make_service()
        self.date = dj_timezone.localdate() + timedelta(days=3)
        self.slot = dt_time(10, 0)

    def _book(self, plate="RACE001"):
        return services.book_appointment(
            "Ada", "Racer", self.service.Service_code, self.date, self.slot,
            phone="0400000001", car_model="Honda Fit",
        )

    def test_slot_integrity_error_reports_slot_taken(self):
        """The rival's booking is already committed, but our _validate_slot ran
        before it was (simulated by letting the pre-check pass), so the insert
        hits the real uq_appointments_active_slot constraint."""
        Appointment.objects.create(
            ReferenceCode="RIVAL001", CustomerFirstName="Rival",
            CustomerLastName="Customer", CustomerPhone="0400000002",
            ServiceCode=self.service, AppointmentDate=self.date,
            AppointmentTime=self.slot, Status=APPOINTMENT_PENDING,
        )
        vehicles_before = Vehicle.objects.count()

        with mock.patch(
            "core.services._validate_slot",
            side_effect=lambda date, time, *a, **k: (date, time),
        ):
            with self.assertRaises(ValidationError) as ctx:
                self._book()

        self.assertEqual(str(ctx.exception), SLOT_TAKEN)
        # Booking never creates a vehicle, so none is left behind either way.
        self.assertEqual(Vehicle.objects.count(), vehicles_before)
        self.assertEqual(
            Appointment.objects.filter(AppointmentDate=self.date, AppointmentTime=self.slot).count(), 1
        )

    def test_unrelated_integrity_error_still_reports_generic_error(self):
        with mock.patch.object(
            Appointment.objects, "create", side_effect=IntegrityError("some other constraint")
        ):
            with self.assertRaises(ServiceError) as ctx:
                self._book()
        self.assertNotIsInstance(ctx.exception, ValidationError)
        self.assertEqual(str(ctx.exception), "Something went wrong, please try again.")

    def test_normal_booking_unaffected(self):
        appointment = self._book()
        self.assertEqual(appointment.Status, APPOINTMENT_PENDING)
