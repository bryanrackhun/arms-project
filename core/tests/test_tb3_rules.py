"""Timebox 3 rules, one test per rule the report's test table cites.

Each class pins a single business rule from FR6-FR9 and asserts both the refusal
and that nothing was written - a rule that raises but still saves would pass a
raise-only test.
"""

import unittest

from django.test import override_settings
from django.urls import reverse

from core import services
from core.forms import InspectionForm
from core.models import (
    BAY_AVAILABLE,
    BAY_OCCUPIED,
    REPAIR_CANCELLED,
    REPAIR_COMPLETED,
    REPAIR_IN_PROGRESS,
    REPAIR_NOT_STARTED,
    Repair,
)
from core.services import AuthorizationError, ServiceError, ValidationError

from .test_timebox3 import RepairWorkflowTestCase, TempMediaMixin, make_png

FAST_HASHER = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class RepairCreationGateTests(RepairWorkflowTestCase):
    def test_job_refused_for_confirmed_but_not_checked_in_appointment(self):
        appointment = self.book()
        services.accept_appointment(appointment.pk)
        with self.assertRaises(ValidationError):
            services.create_repair(appointment.pk)
        self.assertFalse(Repair.objects.filter(AppointmentID=appointment).exists())

    def test_job_refused_for_checked_in_appointment_without_vehicle(self):
        appointment = self.checked_in_appointment(with_vehicle=False)
        with self.assertRaises(ValidationError):
            services.create_repair(appointment.pk)
        self.assertFalse(Repair.objects.filter(AppointmentID=appointment).exists())

    def test_job_created_for_checked_in_appointment_with_vehicle(self):
        appointment = self.checked_in_appointment()
        repair = services.create_repair(appointment.pk)
        self.assertEqual(repair.Status, REPAIR_NOT_STARTED)

    def test_only_one_job_per_appointment(self):
        appointment = self.checked_in_appointment()
        services.create_repair(appointment.pk)
        with self.assertRaises(ServiceError):
            services.create_repair(appointment.pk)
        self.assertEqual(Repair.objects.filter(AppointmentID=appointment).count(), 1)


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class AssignmentRuleTests(RepairWorkflowTestCase):
    def test_unqualified_technician_rejected(self):
        _, technician = self.unqualified_technician()
        appointment = self.checked_in_appointment()
        with self.assertRaises(ValidationError):
            services.create_repair(appointment.pk, technician_id=technician.pk)
        self.assertFalse(Repair.objects.filter(AppointmentID=appointment).exists())

    def test_occupied_bay_rejected(self):
        self.assigned_repair()  # takes self.bay
        appointment = self.checked_in_appointment()
        with self.assertRaises(ValidationError):
            services.create_repair(appointment.pk, bay_id=self.bay.pk)
        self.assertFalse(Repair.objects.filter(AppointmentID=appointment).exists())

    def test_bay_occupied_on_assignment_and_released_on_completion(self):
        self.bay.refresh_from_db()
        self.assertEqual(self.bay.Status, BAY_AVAILABLE)
        repair, *_ = self.assigned_repair()
        self.bay.refresh_from_db()
        self.assertEqual(self.bay.Status, BAY_OCCUPIED)

        services.set_repair_status(repair.pk, REPAIR_IN_PROGRESS)
        services.set_repair_status(repair.pk, REPAIR_COMPLETED)

        self.bay.refresh_from_db()
        self.assertEqual(self.bay.Status, BAY_AVAILABLE)

    def test_completed_job_cannot_be_reassigned(self):
        repair, *_ = self.assigned_repair()
        services.set_repair_status(repair.pk, REPAIR_IN_PROGRESS)
        services.set_repair_status(repair.pk, REPAIR_COMPLETED)
        _, other = self.qualified_technician()
        with self.assertRaises(ValidationError):
            services.update_repair_assignment(repair.pk, technician_id=other.pk)
        repair.refresh_from_db()
        self.assertNotEqual(repair.TechnicianID_id, other.pk)


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class StatusRuleTests(RepairWorkflowTestCase):
    def test_status_cannot_skip_in_progress(self):
        repair, *_ = self.assigned_repair()
        with self.assertRaises(ValidationError):
            services.set_repair_status(repair.pk, REPAIR_COMPLETED)
        repair.refresh_from_db()
        self.assertEqual(repair.Status, REPAIR_NOT_STARTED)

    def test_cancellation_releases_the_bay(self):
        repair, *_ = self.assigned_repair()
        services.cancel_repair(repair.pk, "Customer withdrew the car", self.admin)
        repair.refresh_from_db()
        self.bay.refresh_from_db()
        self.assertEqual(repair.Status, REPAIR_CANCELLED)
        self.assertEqual(self.bay.Status, BAY_AVAILABLE)


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class InspectionLimitTests(TempMediaMixin, RepairWorkflowTestCase):
    def test_four_images_refused_on_a_new_inspection(self):
        repair, tech_staff, *_ = self.assigned_repair()
        with self.assertRaises(ValidationError):
            services.create_inspection(
                repair.pk, tech_staff, "Scratched door",
                images=[make_png(f"p{i}.png") for i in range(4)],
            )
        repair.refresh_from_db()
        self.assertIsNone(repair.InspectionID_id)

    def test_fourth_image_refused_when_three_are_stored(self):
        repair, tech_staff, *_ = self.assigned_repair()
        services.create_inspection(
            repair.pk, tech_staff, "Scratched door",
            images=[make_png(f"p{i}.png") for i in range(3)],
        )
        with self.assertRaises(ValidationError):
            services.update_inspection(repair.pk, tech_staff, images=[make_png("p4.png")])
        repair.refresh_from_db()
        self.assertEqual(repair.InspectionID.image_count, 3)

    @unittest.expectedFailure
    def test_stale_form_posting_more_images_than_free_slots_is_refused(self):
        """KNOWN BUG (reported, not fixed): the extra upload is silently dropped.

        With 2 photos stored only slot 1 is free; a form opened when 2 slots were
        free posts two files. ``InspectionForm`` re-renders slot 2 as a
        ``HiddenInput``, which reads ``request.POST`` rather than ``FILES``, so the
        second file disappears and the form is valid instead of reporting
        "at most 3 images". The form's docstring promises a refusal.
        """
        repair, tech_staff, *_ = self.assigned_repair()
        services.create_inspection(
            repair.pk, tech_staff, "Scratched door",
            images=[make_png("a.png"), make_png("b.png")],
        )
        repair.refresh_from_db()
        form = InspectionForm(
            {"description": ""},
            {"image_1": make_png("c.png"), "image_2": make_png("d.png")},
            repair=repair,
        )
        self.assertFalse(form.is_valid())


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class RepairAccessTests(RepairWorkflowTestCase):
    def test_technician_cannot_act_on_another_technicians_job(self):
        repair, *_ = self.assigned_repair()
        other_staff, _ = self.qualified_technician()
        self.assertFalse(services.can_manage_repair(repair, other_staff))

        self.login_as(other_staff)
        self.client.post(
            reverse("core:repair_status", args=[repair.pk]),
            {"status": REPAIR_IN_PROGRESS},
        )
        repair.refresh_from_db()
        self.assertEqual(repair.Status, REPAIR_NOT_STARTED)

    def test_assigned_technician_can_progress_own_job(self):
        repair, tech_staff, *_ = self.assigned_repair()
        self.login_as(tech_staff)
        self.client.post(
            reverse("core:repair_status", args=[repair.pk]),
            {"status": REPAIR_IN_PROGRESS},
        )
        repair.refresh_from_db()
        self.assertEqual(repair.Status, REPAIR_IN_PROGRESS)

    def test_receptionist_is_read_only(self):
        repair, *_ = self.assigned_repair()
        self.assertFalse(services.can_manage_repair(repair, self.receptionist))

        self.login_as(self.receptionist)
        page = self.client.get(reverse("core:repair_detail", args=[repair.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, reverse("core:repair_status", args=[repair.pk]))
        self.assertNotContains(page, reverse("core:repair_cancel", args=[repair.pk]))

        self.client.post(
            reverse("core:repair_status", args=[repair.pk]),
            {"status": REPAIR_IN_PROGRESS},
        )
        repair.refresh_from_db()
        self.assertEqual(repair.Status, REPAIR_NOT_STARTED)

    def test_receptionist_cannot_cancel_a_job(self):
        repair, *_ = self.assigned_repair()
        with self.assertRaises(AuthorizationError):
            services.cancel_repair(repair.pk, "No reason", self.receptionist)
