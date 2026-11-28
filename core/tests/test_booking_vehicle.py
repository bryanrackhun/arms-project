"""Booking records the car model as text; the vehicle is linked at check-in.

The public booking form asks for the car model only - no registration number -
and :func:`core.services.book_appointment` stores it in ``Appointment.CarModel``
without creating or linking a ``Vehicles`` row. These tests pin the promises
that matter:

* a booking saves ``CarModel`` and leaves ``VehicleID`` NULL;
* a plate that already exists on a vehicle is never used to link it, and no
  vehicle row is created by booking;
* the car model is required and at most 40 characters, refused with a clear
  message before anything is written;
* editing the car model changes only the text, never ``VehicleID``;
* the vehicle is linked through check-in followed by matching, and a checked-in
  appointment without a vehicle still cannot open a repair job (TC-44).
"""

from datetime import time as dt_time, timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone as dj_timezone

from core import services
from core.forms import AppointmentForm, BookingForm
from core.models import (
    APPOINTMENT_CHECKED_IN,
    Appointment,
    Repair,
    Vehicle,
)

from .base import RoleTestCase


class BookingVehicleTestCase(RoleTestCase):
    """Shared fixtures: a service and a future slot for the public form."""

    def setUp(self):
        self.service = self.make_service()
        # Tomorrow keeps the slot in the future whenever the suite runs.
        self.date = dj_timezone.localdate() + timedelta(days=1)

    def _book(self, *, slot=dt_time(12, 0), first="Sam", last="Customer",
              car_model="Toyota Corolla"):
        return services.book_appointment(
            first, last, self.service.Service_code, self.date, slot,
            phone="0400000000", email="sam@example.com",
            car_model=car_model,
        )

    def _payload(self, **overrides):
        data = {
            "first_name": "Sam",
            "last_name": "Customer",
            "phone": "0400000000",
            "email": "sam@example.com",
            "service": self.service.Service_code,
            "car_model": "Toyota Corolla",
            "appointment_date": self.date.isoformat(),
            "appointment_time": "12:00",
        }
        data.update(overrides)
        return data


# ---------------------------------------------------------------------------
# Booking stores the car model and links no vehicle
# ---------------------------------------------------------------------------
class BookingStoresCarModelTests(BookingVehicleTestCase):

    def test_booking_saves_the_car_model_and_leaves_vehicle_unset(self):
        appointment = self._book(car_model="Honda Civic")

        stored = Appointment.objects.get(pk=appointment.pk)
        self.assertEqual(stored.CarModel, "Honda Civic")
        self.assertIsNone(stored.VehicleID_id)

    def test_booking_creates_no_vehicle(self):
        self._book()

        self.assertFalse(Vehicle.objects.exists())

    def test_the_car_model_is_trimmed(self):
        appointment = self._book(car_model="  Mazda 3  ")

        self.assertEqual(appointment.CarModel, "Mazda 3")

    def test_an_existing_plate_is_never_linked_and_no_vehicle_is_created(self):
        """A returning customer's car is matched at check-in, not by booking."""
        services.create_vehicle(
            "Toyota", "Corolla", license_plate="OLD123", year=2015,
        )

        # The booking form has no plate field; a stray value is ignored.
        response = self.client.post(
            reverse("core:booking"), self._payload(license_plate="OLD123"),
        )

        self.assertEqual(response.status_code, 302)
        appointment = Appointment.objects.get()
        self.assertIsNone(appointment.VehicleID_id)
        self.assertEqual(Vehicle.objects.count(), 1)

    def test_book_appointment_no_longer_accepts_a_plate(self):
        with self.assertRaises(TypeError):
            services.book_appointment(
                "Sam", "Customer", self.service.Service_code, self.date,
                dt_time(12, 0), phone="0400000000",
                car_model="Toyota Corolla", license_plate="OLD123",
            )


# ---------------------------------------------------------------------------
# A failed booking leaves nothing behind (TC-38)
# ---------------------------------------------------------------------------
class RollbackTests(BookingVehicleTestCase):

    def test_a_clashing_slot_leaves_no_vehicle_behind(self):
        """Neither a successful nor a refused booking writes a vehicle row."""
        self._book(slot=dt_time(9, 0))

        with self.assertRaises(services.ValidationError):
            self._book(slot=dt_time(9, 0), first="Alex")

        self.assertEqual(Appointment.objects.count(), 1)
        self.assertFalse(Vehicle.objects.exists())


# ---------------------------------------------------------------------------
# The car model is required and at most 40 characters
# ---------------------------------------------------------------------------
class CarModelValidationTests(BookingVehicleTestCase):

    def test_missing_car_model_is_refused_with_a_clear_message(self):
        with self.assertRaisesMessage(
            services.ValidationError, "The car model is required."
        ):
            self._book(car_model="")

        self.assertFalse(Appointment.objects.exists())
        self.assertFalse(Vehicle.objects.exists())

    def test_whitespace_only_car_model_is_treated_as_missing(self):
        with self.assertRaisesMessage(
            services.ValidationError, "The car model is required."
        ):
            self._book(car_model="   ")

        self.assertFalse(Appointment.objects.exists())

    def test_a_too_long_car_model_is_refused_with_a_clear_message(self):
        with self.assertRaisesMessage(
            services.ValidationError,
            "The car model must be 40 characters or fewer.",
        ):
            self._book(car_model="X" * 41)

        self.assertFalse(Appointment.objects.exists())

    def test_exactly_forty_characters_is_accepted(self):
        appointment = self._book(car_model="X" * 40)

        self.assertEqual(appointment.CarModel, "X" * 40)


# ---------------------------------------------------------------------------
# The forms ask for the car model only
# ---------------------------------------------------------------------------
class BookingFormCarModelTests(BookingVehicleTestCase):

    def test_the_booking_form_has_no_registration_field(self):
        self.assertNotIn("license_plate", BookingForm().fields)
        self.assertNotIn("license_plate", AppointmentForm().fields)

    def test_car_model_is_required_on_the_booking_form(self):
        form = BookingForm(data=self._payload(car_model=""))

        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors["car_model"], ["This field is required."])

    def test_whitespace_car_model_is_refused_by_the_booking_form(self):
        form = BookingForm(data=self._payload(car_model="   "))

        self.assertFalse(form.is_valid())
        self.assertIn("car_model", form.errors)

    def test_an_over_long_car_model_is_refused_by_the_booking_form(self):
        form = BookingForm(data=self._payload(car_model="X" * 41))

        self.assertFalse(form.is_valid())
        self.assertEqual(
            form.errors["car_model"],
            ["Ensure this value has at most 40 characters (it has 41)."],
        )

    def test_the_form_trims_the_car_model(self):
        form = BookingForm(data=self._payload(car_model="  Toyota Corolla  "))

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["car_model"], "Toyota Corolla")

    def test_car_model_is_required_on_the_receptionist_form(self):
        form = AppointmentForm(data=self._payload(car_model=""))

        self.assertFalse(form.is_valid())
        self.assertIn("car_model", form.errors)


# ---------------------------------------------------------------------------
# The public page, end to end
# ---------------------------------------------------------------------------
class BookingPageTests(BookingVehicleTestCase):

    def test_the_booking_page_asks_for_the_car_model_only(self):
        response = self.client.get(reverse("core:booking"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Car model")
        self.assertNotContains(response, "Registration number")

    def test_posting_the_form_saves_the_car_model_without_a_vehicle(self):
        response = self.client.post(
            reverse("core:booking"), self._payload(car_model="Suzuki Swift"),
        )

        self.assertEqual(response.status_code, 302)
        appointment = Appointment.objects.get()
        self.assertEqual(appointment.CarModel, "Suzuki Swift")
        self.assertIsNone(appointment.VehicleID_id)
        self.assertFalse(Vehicle.objects.exists())

    def test_the_success_page_shows_the_car_model(self):
        response = self.client.post(
            reverse("core:booking"), self._payload(car_model="Suzuki Swift"),
            follow=True,
        )

        self.assertContains(response, "Suzuki Swift")

    def test_posting_without_the_car_model_is_refused_by_the_form(self):
        payload = self._payload()
        del payload["car_model"]

        response = self.client.post(reverse("core:booking"), payload)

        # The form redisplays with inline errors rather than booking anything.
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Appointment.objects.exists())
        self.assertFalse(Vehicle.objects.exists())


# ---------------------------------------------------------------------------
# Editing the car model never touches the vehicle link
# ---------------------------------------------------------------------------
class EditCarModelTests(BookingVehicleTestCase):

    def test_editing_the_car_model_leaves_an_unlinked_appointment_unlinked(self):
        appointment = self._book(car_model="Toyota Corolla")

        updated = services.update_appointment(appointment.pk, car_model="Honda Fit")

        stored = Appointment.objects.get(pk=updated.pk)
        self.assertEqual(stored.CarModel, "Honda Fit")
        self.assertIsNone(stored.VehicleID_id)
        self.assertFalse(Vehicle.objects.exists())

    def test_editing_the_car_model_keeps_an_existing_vehicle_link(self):
        appointment = self._book(car_model="Toyota Corolla")
        vehicle = services.create_vehicle(
            "Toyota", "Corolla", license_plate="KEEP123", year=2012,
        )
        services.match_vehicle_to_appointment(appointment.pk, vehicle.VehicleID)

        services.update_appointment(appointment.pk, car_model="Something Else")

        stored = Appointment.objects.get(pk=appointment.pk)
        self.assertEqual(stored.CarModel, "Something Else")
        self.assertEqual(stored.VehicleID_id, vehicle.VehicleID)
        # The vehicle record itself is untouched by the edit.
        self.assertEqual(Vehicle.objects.get(pk=vehicle.pk).Model, "Corolla")

    def test_an_invalid_edited_car_model_is_refused(self):
        appointment = self._book()

        with self.assertRaisesMessage(
            services.ValidationError, "The car model is required."
        ):
            services.update_appointment(appointment.pk, car_model="  ")

        self.assertEqual(
            Appointment.objects.get(pk=appointment.pk).CarModel, "Toyota Corolla"
        )


# ---------------------------------------------------------------------------
# The vehicle is linked at check-in
# ---------------------------------------------------------------------------
class CheckInLinksVehicleTests(BookingVehicleTestCase):

    def test_check_in_then_match_links_the_vehicle(self):
        appointment = self._book(car_model="Mazda 3")
        self.assertIsNone(appointment.VehicleID_id)

        vehicle, created = services.check_in_vehicle(
            make="Mazda", model="3", license_plate="fb 1000",
        )
        services.match_vehicle_to_appointment(appointment.pk, vehicle.VehicleID)

        self.assertTrue(created)
        self.assertEqual(
            Appointment.objects.get(pk=appointment.pk).VehicleID_id,
            vehicle.VehicleID,
        )

    def test_check_in_reuses_a_returning_customers_vehicle(self):
        existing = services.create_vehicle(
            "Toyota", "Corolla", license_plate="AB12CDE", year=2015,
        )
        appointment = self._book()

        vehicle, created = services.check_in_vehicle(
            make="Toyota", model="Corolla", license_plate="ab12 cde",
        )
        services.match_vehicle_to_appointment(appointment.pk, vehicle.VehicleID)

        self.assertFalse(created)
        self.assertEqual(vehicle.VehicleID, existing.VehicleID)
        self.assertEqual(Vehicle.objects.count(), 1)
        self.assertEqual(
            Appointment.objects.get(pk=appointment.pk).VehicleID_id,
            existing.VehicleID,
        )

    def test_checked_in_without_a_vehicle_cannot_open_a_repair_job(self):
        """TC-44: check-in alone is not enough - there must be a car to work on."""
        appointment = self._book()
        services.accept_appointment(appointment.pk)
        services.set_appointment_status(appointment.pk, APPOINTMENT_CHECKED_IN)

        with self.assertRaises(services.ValidationError):
            services.create_repair(appointment.pk)
        self.assertFalse(Repair.objects.exists())

    def test_a_repair_job_opens_once_the_vehicle_is_matched(self):
        appointment = self._book()
        services.accept_appointment(appointment.pk)
        vehicle, _created = services.check_in_vehicle(
            make="Toyota", model="Corolla", license_plate="TC44OK",
        )
        services.match_vehicle_to_appointment(appointment.pk, vehicle.VehicleID)
        services.set_appointment_status(appointment.pk, APPOINTMENT_CHECKED_IN)

        repair = services.create_repair(appointment.pk)

        self.assertEqual(repair.AppointmentID_id, appointment.pk)


# ---------------------------------------------------------------------------
# Staff see the car model as a hint
# ---------------------------------------------------------------------------
class CarModelHintTests(BookingVehicleTestCase):

    def setUp(self):
        super().setUp()
        self.receptionist = self.make_staff(
            email="reception@test.local", role=self.receptionist_role,
            first_name="Rachel", last_name="Receptionist",
        )
        self.login_as(self.receptionist)
        self.appointment = self._book(car_model="Nissan Leaf")

    def test_the_appointment_list_shows_the_car_model(self):
        response = self.client.get(reverse("core:appointment_list"))

        self.assertContains(response, "Nissan Leaf")

    def test_the_appointment_detail_shows_the_car_model(self):
        response = self.client.get(
            reverse("core:appointment_detail", args=[self.appointment.pk])
        )

        self.assertContains(response, "Nissan Leaf")

    def test_the_standalone_check_in_page_is_unchanged(self):
        """Vehicles -> Check-in neither prefills nor links anything."""
        response = self.client.get(
            reverse("core:vehicle_check_in"),
            {"appointment": self.appointment.pk},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["form"]["model"].value())
        self.assertNotContains(response, "Nissan Leaf")


# ---------------------------------------------------------------------------
# One-step "Check in vehicle" from a Confirmed appointment
# ---------------------------------------------------------------------------
class AppointmentCheckInTests(BookingVehicleTestCase):

    def setUp(self):
        super().setUp()
        self.receptionist = self.make_staff(
            email="reception@test.local", role=self.receptionist_role,
            first_name="Rachel", last_name="Receptionist",
        )
        self.login_as(self.receptionist)
        self.appointment = self._book(car_model="Nissan Leaf")
        services.accept_appointment(self.appointment.pk)
        self.url = reverse("core:appointment_check_in", args=[self.appointment.pk])
        self.detail_url = reverse(
            "core:appointment_detail", args=[self.appointment.pk]
        )

    def _post(self, **overrides):
        data = {"make": "Nissan", "model": "Leaf", "license_plate": "EV 1234"}
        data.update(overrides)
        return self.client.post(self.url, data, follow=True)

    def _linked_vehicle_id(self):
        return Appointment.objects.get(pk=self.appointment.pk).VehicleID_id

    # ---- the button ------------------------------------------------------
    def test_the_button_is_shown_for_a_confirmed_appointment_without_a_vehicle(self):
        response = self.client.get(self.detail_url)

        self.assertContains(response, "Check in vehicle")
        self.assertContains(response, self.url)

    def test_the_button_is_hidden_once_a_vehicle_is_linked(self):
        self._post()

        response = self.client.get(self.detail_url)

        self.assertNotContains(response, "Check in vehicle")
        self.assertNotContains(response, self.url)

    def test_the_button_is_hidden_for_a_pending_request(self):
        pending = self._book(slot=dt_time(13, 0), first="Alex")

        response = self.client.get(
            reverse("core:appointment_detail", args=[pending.pk])
        )

        self.assertNotContains(response, "Check in vehicle")

    # ---- the form ----------------------------------------------------------
    def test_the_form_prefills_the_model_from_the_booking(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"]["model"].value(), "Nissan Leaf")
        self.assertContains(response, "Back to appointment")

    # ---- submitting --------------------------------------------------------
    def test_a_new_vehicle_is_created_and_linked_in_one_step(self):
        response = self._post()

        self.assertRedirects(response, self.detail_url)
        vehicle = Vehicle.objects.get()
        self.assertEqual(vehicle.LicensePlate, "EV1234")
        self.assertEqual(self._linked_vehicle_id(), vehicle.VehicleID)
        self.assertContains(response, "New vehicle")
        self.assertContains(response, "created")

    def test_an_existing_plate_is_reused_and_linked(self):
        existing = services.create_vehicle(
            "Nissan", "Leaf", license_plate="EV1234", year=2019, colour="White",
        )

        response = self._post(license_plate="ev 12-34", year="", colour="")

        self.assertRedirects(response, self.detail_url)
        self.assertEqual(Vehicle.objects.count(), 1)
        self.assertEqual(self._linked_vehicle_id(), existing.VehicleID)
        self.assertContains(response, "Existing vehicle")
        self.assertContains(response, "reused")
        # The fuller record captured earlier is kept as it was.
        self.assertEqual(Vehicle.objects.get(pk=existing.pk).Year, 2019)

    def test_check_in_is_refused_once_a_vehicle_is_linked(self):
        self._post()

        response = self._post(license_plate="OTHER1")

        self.assertRedirects(response, self.detail_url)
        self.assertContains(response, "already has a vehicle linked")
        self.assertEqual(Vehicle.objects.count(), 1)

    def test_check_in_is_refused_for_a_pending_request(self):
        pending = self._book(slot=dt_time(13, 0), first="Alex")

        response = self.client.post(
            reverse("core:appointment_check_in", args=[pending.pk]),
            {"model": "Leaf", "license_plate": "EV9999"},
        )

        self.assertRedirects(
            response, reverse("core:appointment_detail", args=[pending.pk])
        )
        self.assertFalse(Vehicle.objects.exists())
        self.assertIsNone(Appointment.objects.get(pk=pending.pk).VehicleID_id)

    def test_a_refused_match_rolls_the_new_vehicle_back(self):
        """Check-in and match share one transaction: both or neither."""
        with mock.patch(
            "core.services.match_vehicle_to_appointment",
            side_effect=services.ServiceError("Something went wrong, please try again."),
        ):
            with self.assertRaises(services.ServiceError):
                services.check_in_vehicle_for_appointment(
                    self.appointment.pk, make="Nissan", model="Leaf",
                    license_plate="EV1234",
                )

        self.assertFalse(Vehicle.objects.exists())
        self.assertIsNone(self._linked_vehicle_id())
