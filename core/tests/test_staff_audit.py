"""Staff account changes are written to the audit log (NFR2)."""

from django.urls import reverse

from core.models import (
    AUDIT_CREATED,
    AUDIT_DEACTIVATED,
    AUDIT_REACTIVATED,
    AUDIT_RECORD_TYPES,
    AUDIT_UPDATED,
    AuditLog,
    Staff,
)
from core.tests.base import RoleTestCase


class StaffAuditTests(RoleTestCase):
    def setUp(self):
        self.admin = self.make_admin()
        self.login_as(self.admin)
        self.target = self.make_staff(
            email="rita@test.local", role=self.receptionist_role,
            first_name="Rita", last_name="Desk",
        )

    def _entry(self, action):
        return AuditLog.objects.get(RecordType="Staff", Action=action)

    def _edit_data(self, **overrides):
        data = {
            "first_name": "Rita",
            "last_name": "Desk",
            "email": "rita@test.local",
            "phone": "",
            "role": self.receptionist_role.RoleID,
            "password": "",
            "confirm_password": "",
        }
        data.update(overrides)
        return data

    def test_staff_is_an_audit_record_type(self):
        self.assertIn("Staff", AUDIT_RECORD_TYPES)

    def test_create_is_logged(self):
        self.client.post(reverse("core:staff_create"), {
            "first_name": "Nina", "last_name": "New", "email": "nina@test.local",
            "phone": "", "role": self.technician_role.RoleID,
            "password": "Secret123!", "confirm_password": "Secret123!",
        })
        nina = Staff.objects.get(Email="nina@test.local")
        entry = self._entry(AUDIT_CREATED)
        self.assertEqual(entry.RecordID, nina.StaffID)
        self.assertEqual(entry.StaffID, self.admin)
        self.assertIn("Nina New", entry.Description)
        self.assertIn("Technician", entry.Description)
        self.assertNotIn("Secret123!", entry.Description)

    def test_edit_records_role_change_and_password_reset(self):
        self.client.post(
            reverse("core:staff_edit", args=[self.target.StaffID]),
            self._edit_data(
                role=self.admin_role.RoleID,
                password="NewSecret1", confirm_password="NewSecret1",
            ),
        )
        entry = self._entry(AUDIT_UPDATED)
        self.assertEqual(entry.RecordID, self.target.StaffID)
        self.assertIn("role changed from 'Receptionist' to 'Administrator'", entry.Description)
        self.assertIn("password reset", entry.Description)
        self.assertNotIn("NewSecret1", entry.Description)

    def test_edit_without_changes_is_still_logged(self):
        self.client.post(
            reverse("core:staff_edit", args=[self.target.StaffID]), self._edit_data()
        )
        self.assertIn("no changes", self._entry(AUDIT_UPDATED).Description)

    def test_failed_edit_is_not_logged(self):
        self.client.post(
            reverse("core:staff_edit", args=[self.target.StaffID]),
            self._edit_data(email="admin@test.local"),
        )
        self.assertFalse(AuditLog.objects.filter(RecordType="Staff").exists())

    def test_deactivate_and_reactivate_are_logged(self):
        self.client.post(reverse("core:staff_deactivate", args=[self.target.StaffID]))
        self.client.post(reverse("core:staff_reactivate", args=[self.target.StaffID]))
        self.target.refresh_from_db()
        self.assertTrue(self.target.IsActive)
        self.assertEqual(self._entry(AUDIT_DEACTIVATED).RecordID, self.target.StaffID)
        self.assertEqual(self._entry(AUDIT_REACTIVATED).RecordID, self.target.StaffID)

    def test_refused_self_deactivation_is_not_logged(self):
        self.client.post(reverse("core:staff_deactivate", args=[self.admin.StaffID]))
        self.assertFalse(AuditLog.objects.filter(RecordType="Staff").exists())

    def test_own_profile_changes_are_logged(self):
        self.client.post(reverse("core:profile_update"), {
            "first_name": "Alice", "last_name": "Admin",
            "email": "alice@test.local", "phone": "0911111",
        })
        entry = self._entry(AUDIT_UPDATED)
        self.assertEqual(entry.RecordID, self.admin.StaffID)
        self.assertIn("email changed from 'admin@test.local' to 'alice@test.local'",
                      entry.Description)

        self.client.post(reverse("core:profile_password"), {
            "current_password": "Passw0rd!",
            "new_password": "Another123", "confirm_password": "Another123",
        })
        entry = AuditLog.objects.filter(
            RecordType="Staff", Description__contains="password"
        ).get()
        self.assertNotIn("Another123", entry.Description)

    def test_audit_page_filters_and_links_staff_entries(self):
        self.client.post(reverse("core:staff_deactivate", args=[self.target.StaffID]))
        response = self.client.get(reverse("core:audit_log"), {"type": "Staff"})
        self.assertEqual(response.context["selected_type"], "Staff")
        self.assertEqual(
            [e.RecordType for e in response.context["entries"]], ["Staff"]
        )
        self.assertContains(
            response, reverse("core:staff_edit", args=[self.target.StaffID])
        )


class StaffAuditAccessTests(RoleTestCase):
    def test_non_admin_cannot_change_staff_or_read_the_log(self):
        target = self.make_staff(email="t@test.local", role=self.technician_role)
        for role in (self.receptionist_role, self.technician_role):
            with self.subTest(role=role.RoleName):
                staff = self.make_staff(email=f"{role.RoleName}@x.local", role=role)
                self.client.logout()
                self.login_as(staff)
                for url in (
                    reverse("core:staff_deactivate", args=[target.StaffID]),
                    reverse("core:staff_reactivate", args=[target.StaffID]),
                ):
                    response = self.client.post(url)
                    self.assertRedirects(
                        response, reverse("core:access_denied"),
                        fetch_redirect_response=False,
                    )
                response = self.client.get(reverse("core:audit_log"))
                self.assertRedirects(
                    response, reverse("core:access_denied"),
                    fetch_redirect_response=False,
                )
        self.assertFalse(AuditLog.objects.filter(RecordType="Staff").exists())
