"""Removing inspection photos and deleting an inspection.

Allowed for the job's assigned technician or an Administrator. Photos can be
removed at any time; a whole inspection only while the job is Not Started.
"""

import os

from django.urls import reverse

from core import services
from core.models import (
    AUDIT_DELETED,
    AUDIT_UPDATED,
    REPAIR_IN_PROGRESS,
    AuditLog,
    Inspection,
    Repair,
)
from core.services import AuthorizationError, NotFoundError, ValidationError

from .test_timebox3 import RepairWorkflowTestCase, TempMediaMixin, make_png


class InspectionRemoveTestCase(TempMediaMixin, RepairWorkflowTestCase):
    """A Not Started job with an inspection holding three photographs."""

    def setUp(self):
        super().setUp()
        self.job, self.tech_staff, self.technician, self.bay = self.assigned_repair()
        _repair, self.inspection = services.create_inspection(
            self.job.pk, staff=self.tech_staff, description="Dent on door.",
            images=[make_png("a.png"), make_png("b.png"), make_png("c.png")],
        )
        self.paths = [image.path for image in self.inspection.images]

    def reload(self):
        self.inspection.refresh_from_db()
        self.job.refresh_from_db()


class InspectionRemoveServiceTests(InspectionRemoveTestCase):
    def test_remove_one_photo_deletes_file_and_frees_slot(self):
        with self.captureOnCommitCallbacks(execute=True):
            services.remove_inspection_image(self.job.pk, self.tech_staff, 2)
        self.reload()
        self.assertFalse(self.inspection.Image2)
        self.assertTrue(self.inspection.Image1)
        self.assertTrue(self.inspection.Image3)
        self.assertEqual([n for n, _ in self.inspection.image_slots], [1, 3])
        self.assertFalse(os.path.exists(self.paths[1]))
        self.assertTrue(os.path.exists(self.paths[0]))
        # the freed slot takes the next upload
        services.update_inspection(
            self.job.pk, staff=self.tech_staff, images=[make_png("new.png")]
        )
        self.reload()
        self.assertTrue(self.inspection.Image2)

    def test_admin_can_remove_photo(self):
        services.remove_inspection_image(self.job.pk, self.admin, 1)
        self.reload()
        self.assertFalse(self.inspection.Image1)

    def test_empty_or_invalid_slot_rejected(self):
        services.remove_inspection_image(self.job.pk, self.tech_staff, 1)
        with self.assertRaisesMessage(ValidationError, "no photograph 1"):
            services.remove_inspection_image(self.job.pk, self.tech_staff, 1)
        for slot in (0, 4):
            with self.subTest(slot=slot), self.assertRaises(ValidationError):
                services.remove_inspection_image(self.job.pk, self.tech_staff, slot)

    def test_other_technician_and_receptionist_refused(self):
        other_staff, _other = self.qualified_technician()
        for staff in (other_staff, self.receptionist):
            with self.subTest(role=staff.role_name), self.assertRaises(AuthorizationError):
                services.remove_inspection_image(self.job.pk, staff, 1)
        self.reload()
        self.assertEqual(self.inspection.image_count, 3)

    def test_photo_removal_allowed_after_work_starts(self):
        services.start_repair(self.job.pk)
        services.remove_inspection_image(self.job.pk, self.tech_staff, 3)
        self.reload()
        self.assertEqual(self.inspection.image_count, 2)

    def test_delete_inspection_while_not_started(self):
        with self.captureOnCommitCallbacks(execute=True):
            deleted_id = services.delete_inspection(self.job.pk, self.tech_staff)
        self.assertEqual(deleted_id, self.inspection.pk)
        self.assertFalse(Inspection.objects.filter(pk=deleted_id).exists())
        self.job.refresh_from_db()
        self.assertIsNone(self.job.InspectionID)
        for path in self.paths:
            self.assertFalse(os.path.exists(path))
        # and a new inspection can be recorded afterwards
        services.create_inspection(
            self.job.pk, staff=self.tech_staff, description="Re-recorded."
        )

    def test_delete_inspection_refused_once_work_started(self):
        services.start_repair(self.job.pk)
        with self.assertRaisesMessage(ValidationError, "Not Started"):
            services.delete_inspection(self.job.pk, self.tech_staff)
        self.assertTrue(Inspection.objects.filter(pk=self.inspection.pk).exists())

    def test_delete_inspection_refused_for_other_staff(self):
        other_staff, _other = self.qualified_technician()
        for staff in (other_staff, self.receptionist):
            with self.subTest(role=staff.role_name), self.assertRaises(AuthorizationError):
                services.delete_inspection(self.job.pk, staff)
        self.assertTrue(Inspection.objects.filter(pk=self.inspection.pk).exists())

    def test_delete_without_inspection(self):
        services.delete_inspection(self.job.pk, self.admin)
        with self.assertRaises(NotFoundError):
            services.delete_inspection(self.job.pk, self.admin)


class InspectionRemoveViewTests(InspectionRemoveTestCase):
    def setUp(self):
        super().setUp()
        self.login_as(self.tech_staff)
        self.edit_url = reverse("core:inspection_edit", args=[self.job.pk])

    def remove_url(self, slot):
        return reverse("core:inspection_image_remove", args=[self.job.pk, slot])

    def test_edit_page_offers_remove_and_delete(self):
        response = self.client.get(self.edit_url)
        for slot in (1, 2, 3):
            self.assertContains(response, self.remove_url(slot))
        self.assertContains(
            response, reverse("core:inspection_delete", args=[self.job.pk])
        )
        self.assertContains(response, "data-confirm=")

    def test_delete_not_offered_once_work_started(self):
        services.start_repair(self.job.pk)
        response = self.client.get(self.edit_url)
        self.assertNotContains(
            response, reverse("core:inspection_delete", args=[self.job.pk])
        )

    def test_remove_photo_and_audit(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.remove_url(2), follow=True)
        self.assertRedirects(response, self.edit_url)
        self.assertContains(response, "Photograph 2 was removed.")
        self.reload()
        self.assertFalse(self.inspection.Image2)
        self.assertFalse(os.path.exists(self.paths[1]))
        entry = AuditLog.objects.filter(Action=AUDIT_UPDATED, RecordType="Inspection").get(
            Description__contains="Photograph 2 removed"
        )
        self.assertEqual(entry.RecordID, self.inspection.pk)
        self.assertEqual(entry.StaffID, self.tech_staff)

    def test_remove_empty_slot_shows_warning(self):
        services.remove_inspection_image(self.job.pk, self.tech_staff, 1)
        response = self.client.post(self.remove_url(1), follow=True)
        self.assertContains(response, "no photograph 1")

    def test_delete_inspection_and_audit(self):
        response = self.client.post(
            reverse("core:inspection_delete", args=[self.job.pk]), follow=True
        )
        self.assertRedirects(
            response, reverse("core:repair_detail", args=[self.job.pk])
        )
        self.assertContains(response, "was deleted")
        self.assertFalse(Inspection.objects.exists())
        entry = AuditLog.objects.get(Action=AUDIT_DELETED, RecordType="Inspection")
        self.assertEqual(entry.RecordID, self.inspection.pk)

    def test_delete_refused_once_work_started(self):
        Repair.objects.filter(pk=self.job.pk).update(Status=REPAIR_IN_PROGRESS)
        response = self.client.post(
            reverse("core:inspection_delete", args=[self.job.pk]), follow=True
        )
        self.assertContains(response, "only be deleted while the job is Not Started")
        self.assertTrue(Inspection.objects.exists())

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.remove_url(1)).status_code, 405)
        self.assertEqual(
            self.client.get(
                reverse("core:inspection_delete", args=[self.job.pk])
            ).status_code,
            405,
        )


class InspectionRemoveAccessTests(InspectionRemoveTestCase):
    def test_unassigned_technician_and_receptionist_denied(self):
        other_staff, _other = self.qualified_technician()
        for staff in (other_staff, self.receptionist):
            with self.subTest(role=staff.role_name):
                self.client.logout()
                self.login_as(staff)
                for url in (
                    reverse("core:inspection_image_remove", args=[self.job.pk, 1]),
                    reverse("core:inspection_delete", args=[self.job.pk]),
                ):
                    response = self.client.post(url)
                    self.assertRedirects(
                        response, reverse("core:access_denied"),
                        fetch_redirect_response=False,
                    )
        self.reload()
        self.assertEqual(self.inspection.image_count, 3)
        self.assertFalse(AuditLog.objects.filter(RecordType="Inspection").exclude(
            Action="Created"
        ).exists())

    def test_admin_can_delete(self):
        self.login_as(self.admin)
        self.client.post(reverse("core:inspection_delete", args=[self.job.pk]))
        self.assertFalse(Inspection.objects.exists())
