"""Timebox 4: parts, invoices, payroll and the customer status view.

Test IDs TC4-01..TC4-15 are those in requirements/timebox4_requirements.md.
Money is checked against figures worked out by hand in each docstring, not
recomputed with the code under test.

Fixture prices (MMK): service "Brake Service" base cost 75,000, 90 minutes;
part "Brake Pad Set" 180,000 each; technician rate 4,000/hour.
"""

from datetime import timedelta
from decimal import Decimal

from django.test import override_settings
from django.utils import timezone as dj_timezone

from core import services
from core.models import (
    CUSTOMER_STAGE_BOOKED,
    CUSTOMER_STAGE_CANCELLED,
    CUSTOMER_STAGE_CHECKED_IN,
    CUSTOMER_STAGE_COMPLETED,
    CUSTOMER_STAGE_IN_PROGRESS,
    CUSTOMER_STAGE_INSPECTED,
    CUSTOMER_STAGE_JOB_ASSIGNED,
    PAYMENT_PAID,
    PAYMENT_PENDING,
    REPAIR_COMPLETED,
    REPAIR_IN_PROGRESS,
    Invoice,
    PartsUsage,
    Repair,
)
from core.services import (
    AuthorizationError,
    DuplicateError,
    ServiceError,
    ValidationError,
)

from .test_timebox3 import RepairWorkflowTestCase, TempMediaMixin

FAST_HASHER = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class TB4TestCase(RepairWorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.service = self.make_service("Brake Service", "75000.00", 90)
        self.part = services.create_part("Brake Pad Set", "180000.00", 10, 5)

    def in_progress_job(self, rate="4000.00"):
        pair = self.qualified_technician(rate=rate)
        bay = services.create_service_bay(f"Bay T{self.next_index()}")
        repair, tech_staff, technician, _ = self.assigned_repair(technician=pair, bay=bay)
        services.set_repair_status(repair.pk, REPAIR_IN_PROGRESS)
        return repair, tech_staff, technician

    def complete(self, repair):
        return services.set_repair_status(repair.pk, REPAIR_COMPLETED)

    def stock(self, part=None):
        part = part or self.part
        part.refresh_from_db()
        return part.StockQty


class PartsUsageTests(TB4TestCase):
    def test_tc4_01_usage_reduces_stock_by_quantity(self):
        repair, tech, _ = self.in_progress_job()
        services.record_parts_usage(repair.pk, self.part.pk, 3, tech)
        self.assertEqual(self.stock(), 7)

    def test_tc4_02_over_stock_blocked_and_stock_unchanged(self):
        repair, tech, _ = self.in_progress_job()
        with self.assertRaises(ValidationError):
            services.record_parts_usage(repair.pk, self.part.pk, 11, tech)
        self.assertEqual(self.stock(), 10)
        self.assertFalse(PartsUsage.objects.filter(RepairID=repair).exists())

    def test_tc4_03_price_copied_at_time_of_use(self):
        repair, tech, _ = self.in_progress_job()
        usage, _ = services.record_parts_usage(repair.pk, self.part.pk, 1, tech)
        services.update_part(self.part.pk, unit_price="200000.00")
        usage.refresh_from_db()
        self.assertEqual(usage.Unit_Price, Decimal("180000.00"))

    def test_tc4_04_removal_restores_stock(self):
        repair, tech, _ = self.in_progress_job()
        usage, _ = services.record_parts_usage(repair.pk, self.part.pk, 2, tech)
        services.remove_parts_usage(usage.pk, self.admin)
        self.assertEqual(self.stock(), 10)
        self.assertFalse(PartsUsage.objects.filter(pk=usage.pk).exists())

    def test_tc4_04_removal_is_administrator_only(self):
        repair, tech, _ = self.in_progress_job()
        usage, _ = services.record_parts_usage(repair.pk, self.part.pk, 2, tech)
        with self.assertRaises(AuthorizationError):
            services.remove_parts_usage(usage.pk, tech)
        self.assertEqual(self.stock(), 8)

    def test_tc4_04_removal_blocked_once_invoiced(self):
        repair, tech, _ = self.in_progress_job()
        usage, _ = services.record_parts_usage(repair.pk, self.part.pk, 2, tech)
        self.complete(repair)
        services.generate_invoice(repair.pk, "5", self.receptionist)
        with self.assertRaises(ValidationError):
            services.remove_parts_usage(usage.pk, self.admin)
        self.assertEqual(self.stock(), 8)
        self.assertTrue(PartsUsage.objects.filter(pk=usage.pk).exists())

    def test_tc4_05_low_stock_flag_at_threshold_cleared_by_restock(self):
        part = services.create_part("Wiper Blade", "40000.00", 6, 5)
        self.assertFalse(part.is_low_stock)
        repair, tech, _ = self.in_progress_job()
        services.record_parts_usage(repair.pk, part.pk, 1, tech)  # 6 -> 5
        part.refresh_from_db()
        self.assertTrue(part.is_low_stock)  # at the threshold, not only below
        self.assertIn(part.pk, [p.pk for p in services.list_low_stock_parts()])

        part = services.update_part(part.pk, stock_qty=20)
        self.assertFalse(part.is_low_stock)
        self.assertNotIn(part.pk, [p.pk for p in services.list_low_stock_parts()])

    def test_tc4_06_technician_cannot_record_on_another_job(self):
        repair, _, _ = self.in_progress_job()
        other_staff, _ = self.qualified_technician()
        with self.assertRaises(AuthorizationError):
            services.record_parts_usage(repair.pk, self.part.pk, 1, other_staff)
        self.assertEqual(self.stock(), 10)


class InvoiceTests(TB4TestCase):
    def test_tc4_07_total_matches_hand_calculation(self):
        """75,000 + 2 x 180,000 = 435,000; 5% tax = 21,750; total 456,750."""
        repair, tech, _ = self.in_progress_job()
        services.record_parts_usage(repair.pk, self.part.pk, 2, tech)
        self.complete(repair)
        invoice = services.generate_invoice(repair.pk, "5", self.receptionist)
        self.assertEqual(invoice.LabourCost, Decimal("75000.00"))
        self.assertEqual(invoice.PartsCost, Decimal("360000.00"))
        self.assertEqual(invoice.TaxAmount, Decimal("21750.00"))
        self.assertEqual(invoice.TotalAmount, Decimal("456750.00"))
        self.assertEqual(invoice.PaymentStatus, PAYMENT_PENDING)

    def test_tc4_08_labour_only_needs_confirmation(self):
        """No parts: 75,000 + 5% (3,750) = 78,750 once confirmed."""
        repair, _, _ = self.in_progress_job()
        self.complete(repair)
        with self.assertRaises(ValidationError):
            services.generate_invoice(repair.pk, "5", self.receptionist)
        self.assertFalse(Invoice.objects.filter(RepairID=repair).exists())
        invoice = services.generate_invoice(
            repair.pk, "5", self.receptionist, confirm_no_parts=True
        )
        self.assertEqual(invoice.TotalAmount, Decimal("78750.00"))

    def test_tc4_09_blocked_before_completed(self):
        repair, _, _ = self.in_progress_job()
        with self.assertRaises(ValidationError):
            services.generate_invoice(repair.pk, "5", self.receptionist, confirm_no_parts=True)
        self.assertFalse(Invoice.objects.filter(RepairID=repair).exists())

    def test_tc4_09_blocked_the_second_time(self):
        repair, _, _ = self.in_progress_job()
        self.complete(repair)
        services.generate_invoice(repair.pk, "5", self.receptionist, confirm_no_parts=True)
        with self.assertRaises(DuplicateError):
            services.generate_invoice(repair.pk, "5", self.receptionist, confirm_no_parts=True)
        self.assertEqual(Invoice.objects.filter(RepairID=repair).count(), 1)

    def _pending_invoice(self):
        repair, _, _ = self.in_progress_job()
        self.complete(repair)
        return services.generate_invoice(
            repair.pk, "5", self.receptionist, confirm_no_parts=True
        )

    def test_tc4_10_paid_sets_paidat_and_is_final_for_receptionist(self):
        invoice = self._pending_invoice()
        paid = services.mark_invoice_paid(invoice.pk, self.receptionist)
        self.assertEqual(paid.PaymentStatus, PAYMENT_PAID)
        self.assertIsNotNone(paid.PaidAt)
        stamped = paid.PaidAt

        with self.assertRaises(ValidationError):
            services.mark_invoice_paid(invoice.pk, self.receptionist)
        with self.assertRaises(AuthorizationError):
            services.undo_invoice_payment(invoice.pk, "Mistake", self.receptionist)
        with self.assertRaises(ServiceError):
            services.update_invoice_tax_rate(invoice.pk, "10", self.receptionist)
        invoice.refresh_from_db()
        self.assertEqual(invoice.PaymentStatus, PAYMENT_PAID)
        self.assertEqual(invoice.PaidAt, stamped)

    def test_void_is_admin_only(self):
        invoice = self._pending_invoice()
        with self.assertRaises(AuthorizationError):
            services.void_invoice(invoice.pk, "Wrong job", self.receptionist)
        invoice.refresh_from_db()
        self.assertTrue(invoice.is_pending)
        voided = services.void_invoice(invoice.pk, "Wrong job", self.admin)
        self.assertTrue(voided.is_void)

    def test_tax_correction_is_admin_only(self):
        """Admin moves 5% -> 10%: 75,000 + 7,500 = 82,500."""
        invoice = self._pending_invoice()
        with self.assertRaises(AuthorizationError):
            services.update_invoice_tax_rate(invoice.pk, "10", self.receptionist)
        services.update_invoice_tax_rate(invoice.pk, "10", self.admin)
        invoice.refresh_from_db()
        self.assertEqual(invoice.TotalAmount, Decimal("82500.00"))

    def test_undo_payment_is_admin_only(self):
        invoice = self._pending_invoice()
        services.mark_invoice_paid(invoice.pk, self.receptionist)
        services.undo_invoice_payment(invoice.pk, "Recorded on the wrong bill", self.admin)
        invoice.refresh_from_db()
        self.assertEqual(invoice.PaymentStatus, PAYMENT_PENDING)
        self.assertIsNone(invoice.PaidAt)


class PayrollTests(TB4TestCase):
    def today(self):
        return dj_timezone.localdate()

    def test_tc4_11_payroll_matches_hand_calculation(self):
        """Tech A: 90/60 x 4,000 = 6,000. Tech B: 90/60 x 3,000 = 4,500. All: 10,500."""
        job_a, _, tech_a = self.in_progress_job(rate="4000.00")
        self.complete(job_a)
        job_b, _, tech_b = self.in_progress_job(rate="3000.00")
        self.complete(job_b)

        one = services.calculate_payroll(self.today(), self.today(), technician_id=tech_a.pk)
        self.assertEqual(one["grand_total"], Decimal("6000.00"))
        self.assertEqual(one["job_count"], 1)

        everyone = services.calculate_payroll(self.today(), self.today())
        totals = {e["technician"].pk: e["total"] for e in everyone["entries"]}
        self.assertEqual(totals[tech_a.pk], Decimal("6000.00"))
        self.assertEqual(totals[tech_b.pk], Decimal("4500.00"))
        self.assertEqual(everyone["grand_total"], Decimal("10500.00"))

    def test_tc4_12_jobs_outside_range_excluded(self):
        job, _, tech = self.in_progress_job()
        self.complete(job)
        Repair.objects.filter(pk=job.pk).update(
            CompletedAt=dj_timezone.now() - timedelta(days=40)
        )
        report = services.calculate_payroll(self.today(), self.today(), technician_id=tech.pk)
        self.assertEqual(report["job_count"], 0)
        self.assertEqual(report["grand_total"], Decimal("0.00"))

    def test_tc4_13_zero_jobs_is_zero_with_message(self):
        _, tech = self.qualified_technician()
        report = services.calculate_payroll(self.today(), self.today(), technician_id=tech.pk)
        entry = report["entries"][0]
        self.assertEqual(entry["total"], Decimal("0.00"))
        self.assertIn("completed no repair jobs", entry["message"])

    def test_tc4_13_missing_rate_excluded_by_name(self):
        self.make_staff(
            email="norate@test.local", role=self.technician_role,
            first_name="Sam", last_name="Patel",
        )
        report = services.calculate_payroll(self.today(), self.today())
        self.assertTrue(any("Sam Patel" in e["reason"] for e in report["excluded"]))
        self.assertNotIn(
            "Sam Patel", [e["technician_name"] for e in report["entries"]]
        )


class CustomerStatusTests(TempMediaMixin, TB4TestCase):
    def stage(self, code):
        return services.get_customer_repair_status(code)["current_stage"]

    def test_tc4_14_stage_at_every_lifecycle_point(self):
        appointment = self.book()
        code = appointment.ReferenceCode
        self.assertEqual(self.stage(code), CUSTOMER_STAGE_BOOKED)

        services.accept_appointment(appointment.pk)
        self.assertEqual(self.stage(code), CUSTOMER_STAGE_BOOKED)

        services.set_appointment_status(appointment.pk, "Checked In")
        self.assertEqual(self.stage(code), CUSTOMER_STAGE_CHECKED_IN)

        # Booking links no vehicle; the desk checks it in and matches it (FR5).
        car, _created = services.check_in_vehicle(
            "Toyota", appointment.CarModel, license_plate="TC414",
        )
        services.match_vehicle_to_appointment(appointment.pk, car.pk)

        tech_staff, technician = self.qualified_technician()
        repair = services.create_repair(appointment.pk, technician_id=technician.pk)
        self.assertEqual(self.stage(code), CUSTOMER_STAGE_JOB_ASSIGNED)

        services.create_inspection(repair.pk, tech_staff, "Light scratches on bumper")
        self.assertEqual(self.stage(code), CUSTOMER_STAGE_INSPECTED)

        services.set_repair_status(repair.pk, REPAIR_IN_PROGRESS)
        self.assertEqual(self.stage(code), CUSTOMER_STAGE_IN_PROGRESS)

        self.complete(repair)
        status = services.get_customer_repair_status(code)
        self.assertEqual(status["current_stage"], CUSTOMER_STAGE_COMPLETED)
        self.assertFalse(status["has_invoice"])

    def test_tc4_14_cancelled_booking_shows_cancelled(self):
        appointment = self.book()
        services.cancel_appointment(appointment.pk, reason="Rescheduled")
        status = services.get_customer_repair_status(appointment.ReferenceCode)
        self.assertEqual(status["current_stage"], CUSTOMER_STAGE_CANCELLED)
        self.assertTrue(status["is_cancelled"])

    def test_invalid_code_shows_error(self):
        status = services.get_customer_repair_status("ZZZZ9999")
        self.assertFalse(status["found"])
        self.assertTrue(status["error"])

    def test_tc4_15_end_to_end(self):
        """Book -> accept -> check in -> job -> part -> complete -> invoice -> paid.

        75,000 + 180,000 = 255,000; 5% = 12,750; total 267,750. Pay 6,000.
        """
        appointment = self.checked_in_appointment()
        tech_staff, technician = self.qualified_technician(rate="4000.00")
        repair = services.create_repair(appointment.pk, technician_id=technician.pk)
        services.set_repair_status(repair.pk, REPAIR_IN_PROGRESS)
        services.record_parts_usage(repair.pk, self.part.pk, 1, tech_staff)
        self.complete(repair)
        invoice = services.generate_invoice(repair.pk, "5", self.receptionist)
        self.assertEqual(invoice.TotalAmount, Decimal("267750.00"))
        services.mark_invoice_paid(invoice.pk, self.receptionist)

        status = services.get_customer_repair_status(appointment.ReferenceCode)
        self.assertTrue(status["has_invoice"])
        self.assertTrue(status["invoice_is_paid"])
        report = services.calculate_payroll(
            dj_timezone.localdate(), dj_timezone.localdate(), technician_id=technician.pk
        )
        self.assertEqual(report["grand_total"], Decimal("6000.00"))
