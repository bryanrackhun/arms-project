"""Retiring a service (Administrator): hidden from new work, kept on history."""

from datetime import time as dt_time, timedelta

from django.urls import reverse
from django.utils import timezone as dj_timezone

from core import services
from core.forms import AppointmentForm, BookingForm, ServiceAssignmentForm
from core.models import Service
from core.services import ValidationError
from core.tests.base import RoleTestCase


class ServiceRetireTestCase(RoleTestCase):
    def setUp(self):
        self.oil = self.make_service("Oil Change")
        self.tyres = self.make_service("Tyre Rotation", cost="20.00")
        self.date = dj_timezone.localdate() + timedelta(days=1)

    def _book(self, service, slot=dt_time(12, 0)):
        return services.book_appointment(
            "Sam", "Customer", service.Service_code, self.date, slot,
            phone="0400000000", car_model="Toyota Corolla",
        )

    def _retire(self, service):
        services.deactivate_service(service.Service_code)
        service.refresh_from_db()


class ServiceRetireServiceTests(ServiceRetireTestCase):
    def test_new_services_are_active(self):
        self.assertTrue(self.oil.IsActive)

    def test_deactivate_and_reactivate(self):
        self._retire(self.oil)
        self.assertFalse(self.oil.IsActive)
        services.reactivate_service(self.oil.Service_code)
        self.oil.refresh_from_db()
        self.assertTrue(self.oil.IsActive)

    def test_deactivate_twice_is_rejected(self):
        self._retire(self.oil)
        with self.assertRaises(ValidationError):
            services.deactivate_service(self.oil.Service_code)

    def test_reactivate_active_service_is_rejected(self):
        with self.assertRaises(ValidationError):
            services.reactivate_service(self.oil.Service_code)

    def test_unknown_service_is_not_found(self):
        with self.assertRaises(services.NotFoundError):
            services.deactivate_service(9999)

    def test_retired_service_cannot_be_booked(self):
        self._retire(self.oil)
        with self.assertRaisesMessage(ValidationError, "no longer offered"):
            self._book(self.oil)

    def test_existing_booking_keeps_retired_service_on_edit(self):
        appointment = self._book(self.oil)
        self._retire(self.oil)
        updated = services.update_appointment(
            appointment.pk, service_code=self.oil.Service_code, notes="still oil"
        )
        self.assertEqual(updated.ServiceCode, self.oil)

    def test_booking_cannot_switch_to_retired_service(self):
        appointment = self._book(self.oil)
        self._retire(self.tyres)
        with self.assertRaises(ValidationError):
            services.update_appointment(
                appointment.pk, service_code=self.tyres.Service_code
            )

    def test_retired_service_cannot_be_assigned(self):
        _staff, technician = self.make_technician()
        self._retire(self.oil)
        with self.assertRaisesMessage(ValidationError, "retired"):
            services.assign_service(technician.TechnicianID, self.oil.Service_code)

    def test_existing_assignment_survives_retirement(self):
        _staff, technician = self.make_technician()
        services.assign_service(technician.TechnicianID, self.oil.Service_code)
        self._retire(self.oil)
        self.assertIn(
            self.oil, services.list_services_for_technician(technician.TechnicianID)
        )

    def test_list_services_can_hide_retired(self):
        self._retire(self.oil)
        self.assertEqual(services.list_services(include_inactive=False), [self.tyres])
        self.assertEqual(len(services.list_services()), 2)


class ServiceRetireFormTests(ServiceRetireTestCase):
    def test_booking_form_hides_retired(self):
        self._retire(self.oil)
        self.assertNotIn(self.oil, BookingForm().fields["service"].queryset)
        self.assertIn(self.tyres, BookingForm().fields["service"].queryset)

    def test_staff_appointment_form_hides_retired_for_new_bookings(self):
        self._retire(self.oil)
        self.assertNotIn(self.oil, AppointmentForm().fields["service"].queryset)

    def test_staff_appointment_form_keeps_current_retired_service(self):
        appointment = self._book(self.oil)
        self._retire(self.oil)
        queryset = AppointmentForm(appointment=appointment).fields["service"].queryset
        self.assertIn(self.oil, queryset)
        self.assertIn(self.tyres, queryset)

    def test_assignment_form_hides_retired(self):
        _staff, technician = self.make_technician()
        self._retire(self.oil)
        queryset = ServiceAssignmentForm(technician=technician).fields["service"].queryset
        self.assertNotIn(self.oil, queryset)
        self.assertIn(self.tyres, queryset)


class ServiceRetireViewTests(ServiceRetireTestCase):
    def setUp(self):
        super().setUp()
        self.admin = self.make_admin()
        self.login_as(self.admin)

    def test_admin_can_retire_and_reactivate(self):
        response = self.client.post(
            reverse("core:service_deactivate", args=[self.oil.Service_code]),
            follow=True,
        )
        self.assertRedirects(response, reverse("core:service_list"))
        self.assertContains(response, "was retired")
        self.assertContains(response, "Retired")
        self.oil.refresh_from_db()
        self.assertFalse(self.oil.IsActive)

        response = self.client.post(
            reverse("core:service_reactivate", args=[self.oil.Service_code]),
            follow=True,
        )
        self.assertContains(response, "is offered again")
        self.oil.refresh_from_db()
        self.assertTrue(self.oil.IsActive)

    def test_service_list_offers_the_right_action(self):
        self._retire(self.oil)
        response = self.client.get(reverse("core:service_list"))
        self.assertContains(
            response, reverse("core:service_reactivate", args=[self.oil.Service_code])
        )
        self.assertContains(
            response, reverse("core:service_deactivate", args=[self.tyres.Service_code])
        )
        self.assertContains(response, "data-confirm=")

    def test_retiring_twice_shows_a_warning(self):
        self._retire(self.oil)
        response = self.client.post(
            reverse("core:service_deactivate", args=[self.oil.Service_code]),
            follow=True,
        )
        self.assertContains(response, "already retired")

    def test_get_is_not_allowed(self):
        response = self.client.get(
            reverse("core:service_deactivate", args=[self.oil.Service_code])
        )
        self.assertEqual(response.status_code, 405)
        self.oil.refresh_from_db()
        self.assertTrue(self.oil.IsActive)

    def test_public_pages_hide_retired_service(self):
        self._retire(self.oil)
        self.client.logout()
        for name in ("core:booking", "core:home"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertNotContains(response, "Oil Change")
                self.assertContains(response, "Tyre Rotation")

    def test_existing_appointment_still_shows_retired_service(self):
        appointment = self._book(self.oil)
        self._retire(self.oil)
        response = self.client.get(
            reverse("core:appointment_detail", args=[appointment.pk])
        )
        self.assertContains(response, "Oil Change")


class ServiceRetireAccessTests(ServiceRetireTestCase):
    def test_other_roles_are_denied(self):
        for role in (self.receptionist_role, self.technician_role):
            with self.subTest(role=role.RoleName):
                staff = self.make_staff(email=f"{role.RoleName}@x.local", role=role)
                self.client.logout()
                self.login_as(staff)
                for name in ("core:service_deactivate", "core:service_reactivate"):
                    response = self.client.post(
                        reverse(name, args=[self.oil.Service_code])
                    )
                    self.assertRedirects(
                        response, reverse("core:access_denied"),
                        fetch_redirect_response=False,
                    )
                self.assertTrue(Service.objects.get(pk=self.oil.pk).IsActive)

    def test_anonymous_is_sent_to_login(self):
        response = self.client.post(
            reverse("core:service_deactivate", args=[self.oil.Service_code])
        )
        self.assertIn(reverse("core:login"), response["Location"])
        self.assertTrue(Service.objects.get(pk=self.oil.pk).IsActive)
