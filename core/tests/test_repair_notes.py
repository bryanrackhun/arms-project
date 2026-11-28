"""Technician work notes: the work log behind each repair job."""

from django.urls import reverse

from core import services
from core.models import (
    REPAIR_CANCELLED,
    REPAIR_COMPLETED,
    REPAIR_IN_PROGRESS,
    REPAIR_NOT_STARTED,
    Repair,
    RepairNote,
)
from core.services import ValidationError

from .test_reference_code import ReferenceCodeTestCase


class RepairNoteTestCase(ReferenceCodeTestCase):
    """A Not Started job assigned to a technician."""

    def setUp(self):
        super().setUp()
        self.appointment = self._book()
        self.tech_staff, self.technician = self.make_technician()
        self.repair = Repair.objects.create(
            AppointmentID=self.appointment,
            TechnicianID=self.technician,
            Status=REPAIR_NOT_STARTED,
        )

    def _lookup(self):
        return self.client.post(
            reverse("core:repair_status_lookup"),
            {"reference_code": self.appointment.ReferenceCode},
        )


class RepairNoteServiceTests(RepairNoteTestCase):
    def test_note_added_without_changing_status(self):
        entry = services.add_repair_note(self.repair.pk, " Waiting on parts ", self.tech_staff)
        self.assertEqual(entry.Note, "Waiting on parts")
        self.assertEqual(entry.StatusAtTime, REPAIR_NOT_STARTED)
        self.assertEqual(entry.StaffName, self.tech_staff.full_name)
        self.repair.refresh_from_db()
        self.assertEqual(self.repair.Status, REPAIR_NOT_STARTED)

    def test_newest_note_is_latest(self):
        services.add_repair_note(self.repair.pk, "First", self.tech_staff)
        services.add_repair_note(self.repair.pk, "Second", self.tech_staff)
        self.assertEqual(self.repair.latest_note.Note, "Second")
        self.assertEqual(
            [n.Note for n in services.list_repair_notes(self.repair.pk)],
            ["Second", "First"],
        )

    def test_empty_note_rejected(self):
        with self.assertRaises(ValidationError):
            services.add_repair_note(self.repair.pk, "   ", self.tech_staff)

    def test_cancelled_job_takes_no_notes(self):
        Repair.objects.filter(pk=self.repair.pk).update(Status=REPAIR_CANCELLED)
        with self.assertRaisesMessage(ValidationError, "cancelled"):
            services.add_repair_note(self.repair.pk, "x", self.tech_staff)

    def test_completed_job_still_takes_notes(self):
        Repair.objects.filter(pk=self.repair.pk).update(Status=REPAIR_COMPLETED)
        entry = services.add_repair_note(self.repair.pk, "Ready", self.tech_staff)
        self.assertEqual(entry.StatusAtTime, REPAIR_COMPLETED)

    def test_entries_are_read_only(self):
        entry = services.add_repair_note(self.repair.pk, "x", self.tech_staff)
        with self.assertRaises(ValueError):
            entry.save()
        with self.assertRaises(ValueError):
            entry.delete()
        with self.assertRaises(ValueError):
            RepairNote.objects.all().update(Note="y")


class RepairNoteViewTests(RepairNoteTestCase):
    def setUp(self):
        super().setUp()
        self.login_as(self.tech_staff)
        self.note_url = reverse("core:repair_note", args=[self.repair.pk])
        self.status_url = reverse("core:repair_status", args=[self.repair.pk])
        self.detail = reverse("core:repair_detail", args=[self.repair.pk])

    def test_detail_shows_note_form(self):
        response = self.client.get(self.detail)
        self.assertContains(response, self.note_url)
        self.assertContains(response, "Work log")

    def test_note_only_keeps_status(self):
        response = self.client.post(self.note_url, {"note": "Diagnosing noise"}, follow=True)
        self.assertRedirects(response, self.detail)
        self.assertContains(response, "Diagnosing noise")
        self.repair.refresh_from_db()
        self.assertEqual(self.repair.Status, REPAIR_NOT_STARTED)

    def test_status_change_with_note(self):
        self.client.post(
            self.status_url, {"status": REPAIR_IN_PROGRESS, "note": "Started work"}
        )
        entry = RepairNote.objects.get()
        self.assertEqual(entry.StatusAtTime, REPAIR_IN_PROGRESS)

    def test_completing_job_adds_completion_note_as_latest(self):
        Repair.objects.filter(pk=self.repair.pk).update(Status=REPAIR_IN_PROGRESS)
        self.client.post(self.status_url, {"status": REPAIR_COMPLETED, "note": "All done"})
        self.repair.refresh_from_db()
        self.assertEqual(self.repair.latest_note.Note, services.COMPLETED_REPAIR_NOTE)
        self.assertEqual(self.repair.latest_note.StatusAtTime, REPAIR_COMPLETED)
        self.assertEqual(self.repair.notes.count(), 2)
        self.client.logout()
        self.assertContains(self._lookup(), "check the invoice and pay at the workshop")

    def test_completed_job_leads_with_completion_message(self):
        # Even a note written after completion does not replace the headline.
        Repair.objects.filter(pk=self.repair.pk).update(Status=REPAIR_COMPLETED)
        services.add_repair_note(self.repair.pk, "Washed the car", self.tech_staff)
        status = services.get_customer_repair_status(self.appointment.ReferenceCode)
        self.assertEqual(status["current_note"]["note"], services.COMPLETED_REPAIR_NOTE)
        self.client.logout()
        response = self._lookup()
        self.assertContains(response, "check the invoice and pay at the workshop")
        self.assertContains(response, "Washed the car")

    def test_status_change_without_note_logs_nothing(self):
        self.client.post(self.status_url, {"status": REPAIR_IN_PROGRESS})
        self.assertFalse(RepairNote.objects.exists())

    def test_customer_sees_latest_note_and_history_without_names(self):
        services.add_repair_note(self.repair.pk, "Car on the lift", self.tech_staff)
        services.add_repair_note(self.repair.pk, "Oil drained", self.tech_staff)
        self.client.logout()
        response = self._lookup()
        self.assertContains(response, "Update from the technician")
        self.assertContains(response, "Oil drained")
        self.assertContains(response, "Car on the lift")
        self.assertNotContains(response, self.tech_staff.full_name)

    def test_unassigned_technician_denied(self):
        other_staff, _ = self.make_technician(email="other@test.local")
        self.client.logout()
        self.login_as(other_staff)
        response = self.client.post(self.note_url, {"note": "x"})
        self.assertRedirects(
            response, reverse("core:access_denied"), fetch_redirect_response=False
        )
        self.assertFalse(RepairNote.objects.exists())

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.note_url).status_code, 405)
