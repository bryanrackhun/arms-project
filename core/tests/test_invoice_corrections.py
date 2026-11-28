"""Correcting or voiding an invoice (Administrator only).

The fixture is a Completed, billed job: labour 49.99, parts 2 x 12.50, tax 10%.
"""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.urls import reverse

from core import services
from core.models import (
    AUDIT_PAYMENT_UNDONE,
    AUDIT_UPDATED,
    AUDIT_VOIDED,
    PAYMENT_PAID,
    PAYMENT_PENDING,
    PAYMENT_VOID,
    AuditLog,
    Invoice,
)
from core.services import AuthorizationError, ValidationError

from .test_customer_invoice import CustomerInvoiceTestCase


class InvoiceCorrectionServiceTests(CustomerInvoiceTestCase):
    # ---- tax rate ---------------------------------------------------------
    def test_tax_rate_change_recalculates_total(self):
        invoice, old_rate = services.update_invoice_tax_rate(
            self.invoice.pk, "5", self.admin
        )
        self.assertEqual(old_rate, Decimal("10.00"))
        self.assertEqual(invoice.TaxRate, Decimal("5.00"))
        expected = services.calculate_invoice_amounts(
            invoice.LabourCost, invoice.PartsCost, "5"
        )
        self.assertEqual(invoice.TaxAmount, expected["tax_amount"])
        self.assertEqual(invoice.TotalAmount, expected["total_amount"])
        self.assertEqual(invoice.TotalAmount, Decimal("78.74"))
        # labour and parts stay frozen
        self.assertEqual(invoice.LabourCost, self.invoice.LabourCost)
        self.assertEqual(invoice.PartsCost, self.invoice.PartsCost)

    def test_tax_rate_change_rejected_when_paid(self):
        services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        with self.assertRaisesMessage(ValidationError, "only be changed while"):
            services.update_invoice_tax_rate(self.invoice.pk, "5", self.admin)

    def test_tax_rate_out_of_range_rejected(self):
        for rate in ("-1", "100.01", "", "abc"):
            with self.subTest(rate=rate), self.assertRaises(ValidationError):
                services.update_invoice_tax_rate(self.invoice.pk, rate, self.admin)

    def test_unchanged_tax_rate_rejected(self):
        with self.assertRaisesMessage(ValidationError, "already"):
            services.update_invoice_tax_rate(self.invoice.pk, "10.00", self.admin)

    def test_tax_rate_change_admin_only(self):
        with self.assertRaises(AuthorizationError):
            services.update_invoice_tax_rate(self.invoice.pk, "5", self.receptionist)

    # ---- void -------------------------------------------------------------
    def test_void_records_reason_and_time(self):
        invoice = services.void_invoice(self.invoice.pk, "  Wrong   job  ", self.admin)
        self.assertEqual(invoice.PaymentStatus, PAYMENT_VOID)
        self.assertEqual(invoice.VoidReason, "Wrong job")
        self.assertIsNotNone(invoice.VoidedAt)
        self.assertTrue(invoice.is_void)

    def test_void_requires_reason(self):
        with self.assertRaisesMessage(ValidationError, "reason is required"):
            services.void_invoice(self.invoice.pk, "   ", self.admin)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.PaymentStatus, PAYMENT_PENDING)

    def test_void_reason_length_limit(self):
        with self.assertRaises(ValidationError):
            services.void_invoice(self.invoice.pk, "x" * 256, self.admin)

    def test_void_admin_only(self):
        with self.assertRaises(AuthorizationError):
            services.void_invoice(self.invoice.pk, "Mistake", self.receptionist)

    def test_paid_invoice_cannot_be_voided(self):
        services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        with self.assertRaisesMessage(ValidationError, "Undo the payment"):
            services.void_invoice(self.invoice.pk, "Mistake", self.admin)

    def test_void_twice_rejected(self):
        services.void_invoice(self.invoice.pk, "Mistake", self.admin)
        with self.assertRaisesMessage(ValidationError, "already void"):
            services.void_invoice(self.invoice.pk, "Again", self.admin)

    def test_void_invoice_cannot_be_paid(self):
        services.void_invoice(self.invoice.pk, "Mistake", self.admin)
        with self.assertRaisesMessage(ValidationError, "void and cannot be paid"):
            services.mark_invoice_paid(self.invoice.pk, self.receptionist)

    def test_void_invoice_tax_cannot_be_changed(self):
        services.void_invoice(self.invoice.pk, "Mistake", self.admin)
        with self.assertRaises(ValidationError):
            services.update_invoice_tax_rate(self.invoice.pk, "5", self.admin)

    def test_repair_can_be_invoiced_again_after_void(self):
        with self.assertRaises(services.DuplicateError):
            services.generate_invoice(self.repair.pk, "10", self.receptionist)
        services.void_invoice(self.invoice.pk, "Wrong tax", self.admin)

        self.assertIn(self.repair, services.list_repairs_eligible_for_invoice())
        self.assertIsNone(services.invoice_for_repair(self.repair.pk))
        self.assertIsNone(self.repair.invoice)

        replacement = services.generate_invoice(self.repair.pk, "5", self.receptionist)
        self.assertNotEqual(replacement.pk, self.invoice.pk)
        self.assertEqual(services.invoice_for_repair(self.repair.pk), replacement)
        self.assertEqual(self.repair.invoice, replacement)
        self.assertNotIn(self.repair, services.list_repairs_eligible_for_invoice())
        self.assertEqual(
            services.list_void_invoices_for_repair(self.repair.pk), [self.invoice]
        )

    def test_database_still_allows_only_one_live_invoice(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Invoice.objects.create(
                RepairID=self.repair, LabourCost="1", TaxRate="0", TaxAmount="0",
                TotalAmount="1", GeneratedBy=self.receptionist,
            )

    def test_void_invoice_hidden_from_customer(self):
        services.void_invoice(self.invoice.pk, "Mistake", self.admin)
        status = services.get_customer_repair_status(self.ref)
        self.assertFalse(status["has_invoice"])
        with self.assertRaises(services.NotFoundError):
            services.get_customer_invoice(self.ref)

    def test_void_invoice_not_counted_as_revenue(self):
        services.void_invoice(self.invoice.pk, "Mistake", self.admin)
        replacement = services.generate_invoice(self.repair.pk, "5", self.receptionist)
        today = replacement.GeneratedAt.date()
        report = services.build_business_report(today, today)
        self.assertEqual(report["invoice_count"], 1)
        self.assertEqual(report["invoice_total"], replacement.TotalAmount)

    def test_void_filter_on_invoice_list(self):
        services.void_invoice(self.invoice.pk, "Mistake", self.admin)
        self.assertEqual(services.list_invoices(PAYMENT_VOID), [self.invoice])
        self.assertEqual(services.list_invoices(PAYMENT_PENDING), [])

    # ---- undo payment -----------------------------------------------------
    def test_undo_payment_returns_to_pending(self):
        services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        invoice, reason = services.undo_invoice_payment(
            self.invoice.pk, "Card declined after all", self.admin
        )
        self.assertEqual(invoice.PaymentStatus, PAYMENT_PENDING)
        self.assertIsNone(invoice.PaidAt)
        self.assertEqual(reason, "Card declined after all")
        # and it can be paid again afterwards
        paid = services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        self.assertEqual(paid.PaymentStatus, PAYMENT_PAID)

    def test_undo_payment_requires_reason(self):
        services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        with self.assertRaises(ValidationError):
            services.undo_invoice_payment(self.invoice.pk, "", self.admin)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.PaymentStatus, PAYMENT_PAID)

    def test_undo_payment_only_when_paid(self):
        with self.assertRaisesMessage(ValidationError, "no payment to undo"):
            services.undo_invoice_payment(self.invoice.pk, "Mistake", self.admin)

    def test_undo_payment_admin_only(self):
        services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        with self.assertRaises(AuthorizationError):
            services.undo_invoice_payment(self.invoice.pk, "Mistake", self.receptionist)


class InvoiceCorrectionViewTests(CustomerInvoiceTestCase):
    def setUp(self):
        super().setUp()
        self.login_as(self.admin)
        self.detail = reverse("core:invoice_detail", args=[self.invoice.pk])

    def test_admin_sees_correction_forms(self):
        response = self.client.get(self.detail)
        self.assertContains(response, reverse("core:invoice_tax", args=[self.invoice.pk]))
        self.assertContains(response, reverse("core:invoice_void", args=[self.invoice.pk]))
        self.assertNotContains(
            response, reverse("core:invoice_undo_payment", args=[self.invoice.pk])
        )

    def test_change_tax_rate_and_audit(self):
        response = self.client.post(
            reverse("core:invoice_tax", args=[self.invoice.pk]),
            {"tax_rate": "5"}, follow=True,
        )
        self.assertRedirects(response, self.detail)
        self.assertContains(response, "tax rate changed to 5.00%")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.TotalAmount, Decimal("78.74"))
        entry = AuditLog.objects.get(RecordType="Invoice", Action=AUDIT_UPDATED)
        self.assertEqual(entry.RecordID, self.invoice.pk)
        self.assertEqual(entry.StaffID, self.admin)
        self.assertIn("10.00% to 5.00%", entry.Description)

    def test_invalid_tax_rate_shows_error(self):
        response = self.client.post(
            reverse("core:invoice_tax", args=[self.invoice.pk]),
            {"tax_rate": "150"}, follow=True,
        )
        self.assertContains(response, "less than or equal to 100")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.TaxRate, Decimal("10.00"))
        self.assertFalse(AuditLog.objects.filter(RecordType="Invoice").exists())

    def test_void_with_reason_and_audit(self):
        response = self.client.post(
            reverse("core:invoice_void", args=[self.invoice.pk]),
            {"void-reason": "Billed the wrong customer"}, follow=True,
        )
        self.assertContains(response, "was voided")
        self.assertContains(response, "Billed the wrong customer")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.PaymentStatus, PAYMENT_VOID)
        entry = AuditLog.objects.get(Action=AUDIT_VOIDED)
        self.assertEqual(entry.RecordID, self.invoice.pk)
        self.assertIn("Billed the wrong customer", entry.Description)
        # no pay button on a void invoice
        self.assertNotContains(response, reverse("core:invoice_pay", args=[self.invoice.pk]))

    def test_void_without_reason_rejected(self):
        response = self.client.post(
            reverse("core:invoice_void", args=[self.invoice.pk]),
            {"void-reason": "   "}, follow=True,
        )
        self.assertContains(response, "required")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.PaymentStatus, PAYMENT_PENDING)
        self.assertFalse(AuditLog.objects.filter(Action=AUDIT_VOIDED).exists())

    def test_pay_view_refuses_void_invoice(self):
        services.void_invoice(self.invoice.pk, "Mistake", self.admin)
        self.client.post(reverse("core:invoice_pay", args=[self.invoice.pk]))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.PaymentStatus, PAYMENT_VOID)

    def test_undo_payment_with_reason_and_audit(self):
        services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        response = self.client.get(self.detail)
        self.assertContains(
            response, reverse("core:invoice_undo_payment", args=[self.invoice.pk])
        )
        response = self.client.post(
            reverse("core:invoice_undo_payment", args=[self.invoice.pk]),
            {"undo-reason": "Marked the wrong invoice"}, follow=True,
        )
        self.assertContains(response, "is back to Pending")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.PaymentStatus, PAYMENT_PENDING)
        entry = AuditLog.objects.get(Action=AUDIT_PAYMENT_UNDONE)
        self.assertIn("Marked the wrong invoice", entry.Description)

    def test_undo_payment_without_reason_rejected(self):
        services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        self.client.post(
            reverse("core:invoice_undo_payment", args=[self.invoice.pk]),
            {"undo-reason": ""},
        )
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.PaymentStatus, PAYMENT_PAID)

    def test_get_not_allowed(self):
        for name in ("core:invoice_tax", "core:invoice_void", "core:invoice_undo_payment"):
            with self.subTest(url=name):
                response = self.client.get(reverse(name, args=[self.invoice.pk]))
                self.assertEqual(response.status_code, 405)

    def test_unknown_invoice(self):
        response = self.client.post(
            reverse("core:invoice_void", args=[9999]), {"void-reason": "x"}
        )
        self.assertRedirects(response, reverse("core:invoice_list"))


class InvoiceCorrectionAccessTests(CustomerInvoiceTestCase):
    def test_receptionist_and_technician_denied(self):
        services.mark_invoice_paid(self.invoice.pk, self.receptionist)
        technician, _record = self.make_technician()
        for staff in (self.receptionist, technician):
            with self.subTest(role=staff.role_name):
                self.client.logout()
                self.login_as(staff)
                for name, data in (
                    ("core:invoice_tax", {"tax_rate": "5"}),
                    ("core:invoice_void", {"void-reason": "x"}),
                    ("core:invoice_undo_payment", {"undo-reason": "x"}),
                ):
                    response = self.client.post(
                        reverse(name, args=[self.invoice.pk]), data
                    )
                    self.assertRedirects(
                        response, reverse("core:access_denied"),
                        fetch_redirect_response=False,
                    )
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.PaymentStatus, PAYMENT_PAID)
        self.assertEqual(self.invoice.TaxRate, Decimal("10.00"))

    def test_receptionist_does_not_see_correction_forms(self):
        self.login_as(self.receptionist)
        response = self.client.get(reverse("core:invoice_detail", args=[self.invoice.pk]))
        self.assertNotContains(response, reverse("core:invoice_void", args=[self.invoice.pk]))
        self.assertNotContains(response, reverse("core:invoice_tax", args=[self.invoice.pk]))
