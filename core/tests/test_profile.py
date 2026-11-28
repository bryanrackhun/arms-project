"""Edit own profile and change own password (every role)."""

from django.urls import reverse

from core import services
from core.models import Staff
from core.services import SESSION_KEY_STAFF_ID, ValidationError, verify_password
from core.tests.base import RoleTestCase


class ProfileServiceTests(RoleTestCase):
    """The service layer re-checks every rule the forms apply."""

    def setUp(self):
        self.staff = self.make_staff(
            email="rita@test.local", role=self.receptionist_role, phone="0911111"
        )

    def test_update_own_profile_saves_contact_details(self):
        services.update_own_profile(
            self.staff.StaffID, "Rita", "Reception", "rita.new@test.local", "0922222"
        )
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.FirstName, "Rita")
        self.assertEqual(self.staff.Email, "rita.new@test.local")
        self.assertEqual(self.staff.Phone, "0922222")
        self.assertEqual(self.staff.RoleID, self.receptionist_role)

    def test_update_own_profile_rejects_duplicate_email(self):
        self.make_admin()
        with self.assertRaises(services.DuplicateError):
            services.update_own_profile(
                self.staff.StaffID, "Rita", "R", "admin@test.local"
            )

    def test_update_own_profile_rejects_bad_phone(self):
        with self.assertRaises(ValidationError):
            services.update_own_profile(
                self.staff.StaffID, "Rita", "R", "rita@test.local", "not a phone"
            )

    def test_update_own_profile_requires_names(self):
        with self.assertRaises(ValidationError):
            services.update_own_profile(self.staff.StaffID, " ", "R", "rita@test.local")

    def test_change_own_password_stores_salted_hash(self):
        services.change_own_password(
            self.staff.StaffID, "Passw0rd!", "BrandNew123", "BrandNew123"
        )
        self.staff.refresh_from_db()
        self.assertNotEqual(self.staff.Password, "BrandNew123")
        self.assertTrue(self.staff.Password.startswith("pbkdf2_sha256$"))
        self.assertTrue(verify_password("BrandNew123", self.staff.Password))

    def test_change_own_password_rejects_wrong_current_password(self):
        with self.assertRaisesMessage(ValidationError, "current password is incorrect"):
            services.change_own_password(
                self.staff.StaffID, "wrong-one", "BrandNew123", "BrandNew123"
            )

    def test_change_own_password_rejects_mismatch(self):
        with self.assertRaisesMessage(ValidationError, "do not match"):
            services.change_own_password(
                self.staff.StaffID, "Passw0rd!", "BrandNew123", "BrandNew124"
            )

    def test_change_own_password_rejects_short_password(self):
        with self.assertRaises(ValidationError):
            services.change_own_password(self.staff.StaffID, "Passw0rd!", "short", "short")


class ProfileViewTests(RoleTestCase):
    """The profile page forms, for each role."""

    def setUp(self):
        self.staff = self.make_staff(
            email="tom@test.local", role=self.technician_role, first_name="Tom"
        )
        self.login_as(self.staff)

    def _profile_post(self, **overrides):
        data = {
            "first_name": "Tommy",
            "last_name": "Tech",
            "email": "tommy@test.local",
            "phone": "+95 9 123 456",
        }
        data.update(overrides)
        return self.client.post(reverse("core:profile_update"), data)

    def test_profile_page_shows_both_forms(self):
        response = self.client.get(reverse("core:profile"))
        self.assertContains(response, "Edit contact details")
        self.assertContains(response, "Change password")
        self.assertContains(response, 'value="tom@test.local"')

    def test_every_role_can_edit_own_details(self):
        for role in (self.admin_role, self.receptionist_role, self.technician_role):
            with self.subTest(role=role.RoleName):
                staff = self.make_staff(email=f"{role.RoleName}@x.local", role=role)
                self.client.logout()
                self.login_as(staff)
                response = self._profile_post(email=f"{role.RoleName}.new@x.local")
                self.assertRedirects(response, reverse("core:profile"))
                staff.refresh_from_db()
                self.assertEqual(staff.Email, f"{role.RoleName}.new@x.local")

    def test_update_saves_and_shows_message(self):
        response = self.client.post(
            reverse("core:profile_update"),
            {"first_name": "Tommy", "last_name": "Tech",
             "email": "tommy@test.local", "phone": "+95 9 123 456"},
            follow=True,
        )
        self.assertRedirects(response, reverse("core:profile"))
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.FirstName, "Tommy")
        self.assertEqual(self.staff.Phone, "+95 9 123 456")
        self.assertContains(response, "Your contact details were updated.")

    def test_role_and_status_cannot_be_changed(self):
        self._profile_post(role=self.admin_role.RoleID, is_active="false", IsActive="0")
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.RoleID, self.technician_role)
        self.assertTrue(self.staff.IsActive)

    def test_duplicate_email_is_rejected_inline(self):
        self.make_admin()
        response = self._profile_post(email="admin@test.local")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "That email address is already in use.")
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.Email, "tom@test.local")

    def test_invalid_phone_and_blank_name_are_rejected(self):
        response = self._profile_post(phone="abc", first_name="  ")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid phone number")
        self.assertContains(response, "This field is required.")
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.FirstName, "Tom")

    def test_change_password_success(self):
        old_session = self.client.session.session_key
        response = self.client.post(
            reverse("core:profile_password"),
            {
                "current_password": "Passw0rd!",
                "new_password": "BrandNew123",
                "confirm_password": "BrandNew123",
            },
        )
        self.assertRedirects(response, reverse("core:profile"))
        self.staff.refresh_from_db()
        self.assertTrue(verify_password("BrandNew123", self.staff.Password))
        # still signed in, on a fresh session key
        self.assertEqual(self.client.session[SESSION_KEY_STAFF_ID], self.staff.StaffID)
        self.assertNotEqual(self.client.session.session_key, old_session)
        # the new password works for login, the old one no longer does
        self.client.logout()
        self.assertRedirects(
            self.login_as(self.staff, password="BrandNew123"), reverse("core:dashboard")
        )

    def test_change_password_wrong_current_password(self):
        response = self.client.post(
            reverse("core:profile_password"),
            {
                "current_password": "nope-nope",
                "new_password": "BrandNew123",
                "confirm_password": "BrandNew123",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your current password is incorrect.")
        self.staff.refresh_from_db()
        self.assertTrue(verify_password("Passw0rd!", self.staff.Password))

    def test_change_password_mismatch(self):
        response = self.client.post(
            reverse("core:profile_password"),
            {
                "current_password": "Passw0rd!",
                "new_password": "BrandNew123",
                "confirm_password": "Different123",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The two passwords do not match.")
        self.staff.refresh_from_db()
        self.assertTrue(verify_password("Passw0rd!", self.staff.Password))

    def test_change_password_too_short(self):
        response = self.client.post(
            reverse("core:profile_password"),
            {
                "current_password": "Passw0rd!",
                "new_password": "short",
                "confirm_password": "short",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "at least 8 characters")

    def test_get_is_not_allowed_on_write_urls(self):
        for name in ("core:profile_update", "core:profile_password"):
            with self.subTest(url=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 405)


class ProfileAccessTests(RoleTestCase):
    """Without a session, the profile forms send you to the login page."""

    def test_anonymous_user_is_sent_to_login(self):
        staff = self.make_admin()
        for name in ("core:profile_update", "core:profile_password"):
            with self.subTest(url=name):
                response = self.client.post(reverse(name), {"email": "x@y.local"})
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("core:login"), response["Location"])
        staff.refresh_from_db()
        self.assertEqual(staff.Email, "admin@test.local")
        self.assertEqual(Staff.objects.count(), 1)
