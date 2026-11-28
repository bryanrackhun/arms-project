"""Cancelling a repair job (Administrator only)."""

from django.urls import reverse

from core import services
from core.models import (
    AUDIT_CANCELLED,
    BAY_AVAILABLE,
    BAY_OCCUPIED,
    CUSTOMER_STAGE_CANCELLED,
    REPAIR_CANCELLED,
    REPAIR_COMPLETED,
    REPAIR_IN_PROGRESS,
    REPAIR_NOT_STARTED,
    AuditLog,
    Repair,
    ServiceBay,
)
from core.services import AuthorizationError, ValidationError

from .test_reference_code import ReferenceCodeTestCase


class RepairCancelTestCase(ReferenceCodeTestCase):
    """A booked job sitting in an Occupied bay, Not Started."""

    def setUp(self):
        super().setUp()
        self.appointment = self._book()
        self.bay = ServiceBay.objects.create(BayName="Bay 1", Status=BAY_OCCUPIED)
        self.repair = Repair.objects.create(
            AppointmentID=self.appointment, BayID=self.bay, Status=REPAIR_NOT_STARTED
        )
        self.tech_staff, self.technician = self.make_technician()

    def _cancel(self, reason="Customer withdrew", staff=None):
        return services.cancel_repair(self.repair.pk, reason, staff or self.admin)


class RepairCancelServiceTests(RepairCancelTestCase):
    def test_cancel_not_started_job_releases_bay(self):
        repair = self._cancel()
        self.assertEqual(repair.Status, REPAIR_CANCELLED)
        self.assertEqual(repair.CancelReason, "Customer withdrew")
        self.assertIsNotNone(repair.CancelledAt)
        self.assertTrue(repair.is_cancelled)
        self.assertFalse(repair.is_active)
        self.bay.refresh_from_db()
        self.assertEqual(self.bay.Status, BAY_AVAILABLE)
        # the bay stays named on the job as history
        self.assertEqual(repair.BayID, self.bay)

    def test_cancel_in_progress_job(self):
        Repair.objects.filter(pk=self.repair.pk).update(Status=REPAIR_IN_PROGRESS)
        self.assertEqual(self._cancel().Status, REPAIR_CANCELLED)

    def test_bay_stays_occupied_if_another_active_job_holds_it(self):
        other = self._book(slot=self.appointment.AppointmentTime.replace(hour=13))
        Repair.objects.create(AppointmentID=other, BayID=self.bay)
        self._cancel()
        self.bay.refresh_from_db()
        self.assertEqual(self.bay.Status, BAY_OCCUPIED)

    def test_cancel_without_bay(self):
        Repair.objects.filter(pk=self.repair.pk).update(BayID=None)
        self.assertEqual(self._cancel().Status, REPAIR_CANCELLED)

    def test_completed_job_cannot_be_cancelled(self):
        Repair.objects.filter(pk=self.repair.pk).update(Status=REPAIR_COMPLETED)
        with self.assertRaisesMessage(ValidationError, "can be cancelled"):
            self._cancel()

    def test_cancelled_job_cannot_be_cancelled_again(self):
        self._cancel()
        with self.assertRaises(ValidationError):
            self._cancel()

    def test_reason_required(self):
        with self.assertRaisesMessage(ValidationError, "reason is required"):
            self._cancel(reason="  ")
        self.repair.refresh_from_db()
        self.assertEqual(self.repair.Status, REPAIR_NOT_STARTED)

    def test_admin_only(self):
        for staff in (self.receptionist, self.tech_staff):
            with self.subTest(role=staff.role_name), self.assertRaises(AuthorizationError):
                self._cancel(staff=staff)

    def test_status_form_path_cannot_cancel(self):
        with self.assertRaises(ValidationError):
            services.set_repair_status(self.repair.pk, REPAIR_CANCELLED)

    def test_cancelled_job_is_closed(self):
        self._cancel()
        with self.assertRaises(ValidationError):
            services.set_repair_status(self.repair.pk, REPAIR_IN_PROGRESS)
        with self.assertRaises(ValidationError):
            services.assign_bay(self.repair.pk, self.bay.pk)
        with self.assertRaises(ValidationError):
            services.assign_technician(self.repair.pk, self.technician.pk)
        self.bay.refresh_from_db()
        self.assertEqual(self.bay.Status, BAY_AVAILABLE)

    def test_cancelled_job_cannot_be_invoiced(self):
        self._cancel()
        self.assertNotIn(self.repair, services.list_repairs_eligible_for_invoice())
        with self.assertRaises(ValidationError):
            services.generate_invoice(
                self.repair.pk, "10", self.receptionist, confirm_no_parts=True
            )

    def test_customer_status_shows_cancelled(self):
        self._cancel(reason="Parts unavailable")
        status = services.get_customer_repair_status(self.appointment.ReferenceCode)
        self.assertEqual(status["current_stage"], CUSTOMER_STAGE_CANCELLED)
        self.assertTrue(status["is_cancelled"])
        self.assertTrue(status["is_repair_cancelled"])
        self.assertEqual(status["cancel_reason"], "Parts unavailable")
        self.assertEqual(status["stages"], [])

    def test_cancelled_filter_on_repair_board(self):
        self._cancel()
        self.assertEqual(services.list_repairs(status=REPAIR_CANCELLED), [self.repair])


class RepairCancelViewTests(RepairCancelTestCase):
    def setUp(self):
        super().setUp()
        self.login_as(self.admin)
        self.url = reverse("core:repair_cancel", args=[self.repair.pk])
        self.detail = reverse("core:repair_detail", args=[self.repair.pk])

    def test_admin_sees_cancel_form(self):
        response = self.client.get(self.detail)
        self.assertContains(response, self.url)
        self.assertContains(response, "data-confirm=")

    def test_cancel_with_reason_and_audit(self):
        response = self.client.post(
            self.url, {"cancel-reason": "Customer sold the car"}, follow=True
        )
        self.assertRedirects(response, self.detail)
        self.assertContains(response, "was cancelled")
        self.assertContains(response, "Customer sold the car")
        self.assertNotContains(response, self.url)  # form gone once cancelled
        self.repair.refresh_from_db()
        self.assertEqual(self.repair.Status, REPAIR_CANCELLED)
        entry = AuditLog.objects.get(Action=AUDIT_CANCELLED)
        self.assertEqual(entry.RecordType, "Repair")
        self.assertEqual(entry.RecordID, self.repair.pk)
        self.assertEqual(entry.StaffID, self.admin)
        self.assertIn("Customer sold the car", entry.Description)

    def test_cancel_without_reason_rejected(self):
        response = self.client.post(self.url, {"cancel-reason": ""}, follow=True)
        self.assertContains(response, "required")
        self.repair.refresh_from_db()
        self.assertEqual(self.repair.Status, REPAIR_NOT_STARTED)
        self.assertFalse(AuditLog.objects.filter(Action=AUDIT_CANCELLED).exists())

    def test_cancel_completed_job_rejected(self):
        Repair.objects.filter(pk=self.repair.pk).update(Status=REPAIR_COMPLETED)
        response = self.client.post(self.url, {"cancel-reason": "x"}, follow=True)
        self.assertContains(response, "can be cancelled")
        self.repair.refresh_from_db()
        self.assertEqual(self.repair.Status, REPAIR_COMPLETED)

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_board_and_public_page_show_cancelled(self):
        services.cancel_repair(self.repair.pk, "Parts unavailable", self.admin)
        response = self.client.get(reverse("core:repair_list"))
        self.assertContains(response, "Cancelled")
        self.client.logout()
        response = self.client.post(
            reverse("core:repair_status_lookup"),
            {"reference_code": self.appointment.ReferenceCode},
        )
        self.assertContains(response, "The repair on your vehicle was")
        self.assertContains(response, "Parts unavailable")


class RepairCancelAccessTests(RepairCancelTestCase):
    def test_receptionist_and_technician_denied(self):
        Repair.objects.filter(pk=self.repair.pk).update(TechnicianID=self.technician)
        for staff in (self.receptionist, self.tech_staff):
            with self.subTest(role=staff.role_name):
                self.client.logout()
                self.login_as(staff)
                response = self.client.post(
                    reverse("core:repair_cancel", args=[self.repair.pk]),
                    {"cancel-reason": "x"},
                )
                self.assertRedirects(
                    response, reverse("core:access_denied"),
                    fetch_redirect_response=False,
                )
        self.repair.refresh_from_db()
        self.assertEqual(self.repair.Status, REPAIR_NOT_STARTED)
