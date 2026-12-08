"""Reconcile against synthetic ledger records, with no writes during the check."""

from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.inventory.models import InventoryLayer, InventoryMovement
from apps.payments.models import Payment, PaymentAllocation
from apps.sales.models import SalesInvoice
from apps.shared.models import AuditLog
from apps.shared.reconciliation import findings
from tools.qa.qa_lib import Harness


@override_settings(ALLOWED_HOSTS=["localhost", "testserver"])
class LedgerHealthTests(TestCase):
    def setUp(self):
        self.h = Harness()
        self.account = self.h.account()
        self.customer = self.h.customer()
        self.product = self.h.product(stock=10, cost=70, price=100)
        self.assertEqual(self.h.post_sale(self.customer, [(self.product, 1, 100)], account=self.account).status_code, 302)
        self.sale = SalesInvoice.objects.get(customer=self.customer)

    def test_valid_ledgers_stay_quiet_and_the_owner_can_view_status(self):
        self.assertEqual(list(findings()), [])
        page = self.client
        page.force_login(self.h.su)
        self.assertContains(page.get(reverse("ledger_health")), "مغایرتی پیدا نشد")
        counts = tuple(m.objects.count() for m in (InventoryMovement, AuditLog, Payment, PaymentAllocation))
        response = page.get(reverse("ledger_health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(tuple(m.objects.count() for m in (InventoryMovement, AuditLog, Payment, PaymentAllocation)), counts)

    def test_an_employee_cannot_see_the_owner_report(self):
        self.client.force_login(self.h.user)
        self.assertNotContains(self.client.get(reverse("dashboard")), reverse("ledger_health"))
        self.assertEqual(self.client.get(reverse("ledger_health")).status_code, 403)

    def test_synthetic_stock_drift_points_to_the_correct_product_and_does_not_fix_it(self):
        layer = InventoryLayer.objects.get(product=self.product)
        InventoryLayer.objects.filter(pk=layer.pk).update(quantity_remaining=8)
        detected = {item.code: item for item in findings()}
        self.assertEqual({"stock_vs_fifo", "fifo_layer_remaining"}, set(detected))
        item = detected["stock_vs_fifo"]
        self.assertEqual(item.url, reverse("inventory:detail", args=[self.product.pk]))
        self.assertEqual((item.actual, item.expected), (9, 8))
        layer.refresh_from_db()
        self.assertEqual(layer.quantity_remaining, 8)

    def test_synthetic_allocation_drift_points_to_the_invoice_and_signals_a_warning(self):
        PaymentAllocation.objects.filter(sales_invoice=self.sale).update(amount=125)
        detected = {item.code: item for item in findings()}
        self.assertEqual(set(detected), {"invoice_overpaid", "payment_overallocated"})
        item = detected["invoice_overpaid"]
        self.assertEqual((item.actual, item.expected), (125, 100))
        self.assertEqual(item.url, reverse("sales:detail", args=[self.sale.pk]))
        out = StringIO()
        with self.assertRaises(CommandError) as exc:
            call_command("reconcile_ledgers", "--json", stdout=out)
        self.assertEqual(exc.exception.returncode, 2)
        self.assertIn("invoice_overpaid", out.getvalue())
        self.assertEqual(PaymentAllocation.objects.get(sales_invoice=self.sale).amount, 125)

    def test_explicit_carton_price_is_not_confused_with_pack_price(self):
        response = self.h.post_sale(self.customer, [
            self.h.carton_row(self.product, 1, carton_price=650, unit_price=100),
        ], account=self.account)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(list(findings()), [])
