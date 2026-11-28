"""FR5 vehicles: check-in find-or-create, uniqueness on edit, matching, deletion.

Check-in is the one place a car enters the system at the desk, so the rule that
matters most is "reuse, never duplicate": a returning car found by VIN *or* by
registration must come back as the existing row. Editing must not be able to
create the duplicate that check-in avoids, matching must respect the
appointment's lifecycle, and a vehicle with history must never be deleted.
"""

from django.test import override_settings

from core import services
from core.models import APPOINTMENT_CANCELLED, Appointment, Vehicle
from core.services import DuplicateError, ValidationError

from .test_timebox3 import RepairWorkflowTestCase

FAST_HASHER = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class VehicleCheckInTests(RepairWorkflowTestCase):
    """Find-or-create by VIN or registration (FR5)."""

    def test_new_vehicle_is_created_on_check_in(self):
        vehicle, created = services.check_in_vehicle(
            "Mazda", "CX-5", vin="JM3KFBCM1N0123456", license_plate="FR5 1A-0001"
        )
        self.assertTrue(created)
        self.assertEqual(Vehicle.objects.filter(VIN="JM3KFBCM1N0123456").count(), 1)
        self.assertEqual(vehicle.LicensePlate, "FR51A0001")  # normalised

    def test_same_vin_reuses_the_existing_record(self):
        first, _ = services.check_in_vehicle("Mazda", "CX-5", vin="JM3KFBCM1N0123456")
        before = Vehicle.objects.count()

        again, created = services.check_in_vehicle("Mazda", "CX-5", vin="jm3kfbcm1n0123456")

        self.assertFalse(created)
        self.assertEqual(again.pk, first.pk)
        self.assertEqual(Vehicle.objects.count(), before)

    def test_same_plate_in_another_spelling_reuses_the_existing_record(self):
        first, _ = services.check_in_vehicle("Honda", "Fit", license_plate="AB12 CDE")

        again, created = services.check_in_vehicle("Honda", "Fit", license_plate="ab12-cde")

        self.assertFalse(created)
        self.assertEqual(again.pk, first.pk)
        self.assertEqual(Vehicle.objects.filter(LicensePlate="AB12CDE").count(), 1)


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class VehicleEditUniquenessTests(RepairWorkflowTestCase):
    """Editing cannot give a vehicle another vehicle's VIN or plate."""

    def test_duplicate_vin_rejected_on_edit(self):
        taken = self.vehicle()
        other = self.vehicle()
        with self.assertRaises(DuplicateError):
            services.update_vehicle(other.pk, vin=taken.VIN)
        other.refresh_from_db()
        self.assertNotEqual(other.VIN, taken.VIN)

    def test_duplicate_plate_rejected_on_edit(self):
        taken = self.vehicle()
        other = self.vehicle()
        with self.assertRaises(DuplicateError):
            services.update_vehicle(other.pk, license_plate=taken.LicensePlate)
        other.refresh_from_db()
        self.assertNotEqual(other.LicensePlate, taken.LicensePlate)


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class VehicleMatchingTests(RepairWorkflowTestCase):
    """Linking a recorded vehicle to an appointment."""

    def test_match_vehicle_to_appointment(self):
        appointment = self.book()
        appointment.VehicleID = None
        appointment.save(update_fields=["VehicleID"])
        car = self.vehicle()

        services.match_vehicle_to_appointment(appointment.pk, car.pk)

        appointment.refresh_from_db()
        self.assertEqual(appointment.VehicleID_id, car.pk)

    def test_rematch_needs_confirmation_then_replaces(self):
        appointment = self.book()
        first_car = self.vehicle()
        services.match_vehicle_to_appointment(appointment.pk, first_car.pk)
        original = first_car.pk
        car = self.vehicle()

        with self.assertRaises(ValidationError):
            services.match_vehicle_to_appointment(appointment.pk, car.pk)
        appointment.refresh_from_db()
        self.assertEqual(appointment.VehicleID_id, original)

        services.match_vehicle_to_appointment(appointment.pk, car.pk, confirm_replace=True)
        appointment.refresh_from_db()
        self.assertEqual(appointment.VehicleID_id, car.pk)

    def test_match_to_cancelled_appointment_blocked(self):
        appointment = self.book()
        services.cancel_appointment(appointment.pk, reason="Customer cancelled")
        car = self.vehicle()

        with self.assertRaises(ValidationError) as ctx:
            services.match_vehicle_to_appointment(appointment.pk, car.pk, confirm_replace=True)

        self.assertIn("cancelled", str(ctx.exception))
        self.assertEqual(
            Appointment.objects.get(pk=appointment.pk).Status, APPOINTMENT_CANCELLED
        )


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class VehicleDeletionTests(RepairWorkflowTestCase):
    """A vehicle with history is kept; one without can be removed."""

    def test_delete_blocked_when_vehicle_has_appointment_history(self):
        appointment = self.book()
        vehicle_id = self.vehicle().pk
        services.match_vehicle_to_appointment(appointment.pk, vehicle_id)

        with self.assertRaises(ValidationError):
            services.delete_vehicle(vehicle_id)
        self.assertTrue(Vehicle.objects.filter(pk=vehicle_id).exists())

    def test_delete_allowed_without_history(self):
        car = self.vehicle()
        services.delete_vehicle(car.pk)
        self.assertFalse(Vehicle.objects.filter(pk=car.pk).exists())
