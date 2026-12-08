"""Review must not post a return, and retries must not pay it twice."""

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.payments.models import Payment
from apps.payments.selectors import get_bank_account_balance
from apps.purchasing.models import PurchaseInvoice
from apps.returns.models import PurchaseReturn, SalesReturn
from apps.sales.models import SalesInvoice
from tools.qa.qa_lib import Harness, TODAY_J, review_proof


@override_settings(ALLOWED_HOSTS=["localhost"])
class ReturnReviewTests(TestCase):
    def setUp(self):
        self.h = Harness()
        self.account = self.h.account()
        self.product = self.h.product(stock=5, cost=70, price=100)

    def form(self, url, item_id, **extra):
        page = self.h.c.get(url)
        self.assertEqual(page.status_code, 200)
        return {
            "submission_token": str(page.context["submission_token"]),
            "return_date": TODAY_J, "settle_mode": "refund", "bank_account": self.account.pk,
            f"packs_{item_id}": 1, **extra,
        }

    def assert_preview_and_confirm(self, url, data, model, expected_amounts, expected_stock, cash_delta):
        prior_stock = self.h.stock(self.product)
        cash = get_bank_account_balance(self.account)
        payments = Payment.objects.count()
        preview = self.h.c.post(url, data)
        self.assertContains(preview, "مرور پیش از ثبت مرجوعی")
        self.assertEqual(preview.context["amounts"], expected_amounts)
        self.assertEqual(preview.context["rows"][0]["stock"], expected_stock - prior_stock)
        self.assertFalse(model.objects.exists())
        self.assertEqual(self.h.stock(self.product), prior_stock)
        self.assertEqual(Payment.objects.count(), payments)
        self.assertEqual(get_bank_account_balance(self.account), cash)
        proof = review_proof(preview)
        self.assertIsNotNone(proof)
        confirmed_data = {**data, "review_proof": proof}
        result = self.h.c.post(url, confirmed_data)
        retry = self.h.c.post(url, confirmed_data)
        self.assertEqual((result.status_code, retry.status_code), (302, 302))
        self.assertEqual(result["Location"], retry["Location"])
        self.assertEqual(model.objects.count(), 1)
        self.assertEqual(Payment.objects.count(), payments + 1)
        self.assertEqual(get_bank_account_balance(self.account), cash + cash_delta)
        self.assertEqual(self.h.stock(self.product), expected_stock)

    def test_damaged_sale_return_reviews_refund_without_restocking(self):
        customer = self.h.customer()
        self.assertEqual(self.h.post_sale(customer, [(self.product, 2, 100)], account=self.account).status_code, 302)
        invoice = SalesInvoice.objects.get(customer=customer)
        item_id = invoice.items.get().pk
        url = reverse("returns:sales_new", kwargs={"invoice_pk": invoice.pk})
        data = self.form(url, item_id, **{f"condition_{item_id}": "damaged", f"deduction_{item_id}": 20})
        self.assert_preview_and_confirm(url, data, SalesReturn, {
            "total": 80, "applied": 0, "refund": 80, "credit": 0, "deduction": 20, "lost_freight": 0,
        }, expected_stock=3, cash_delta=-80)

    def test_purchase_return_reviews_freight_and_bank_refund(self):
        supplier = self.h.supplier()
        response = self.h.post_purchase(supplier, [self.h.item_row(self.product, 2, 100)], account=self.account,
                                        extra={"has_freight": "on", "freight_amount": "100"})
        self.assertEqual(response.status_code, 302)
        invoice = PurchaseInvoice.objects.get(supplier=supplier)
        url = reverse("returns:purchase_new", kwargs={"invoice_pk": invoice.pk})
        self.assert_preview_and_confirm(url, self.form(url, invoice.items.get().pk), PurchaseReturn, {
            "total": 100, "applied": 0, "refund": 100, "credit": 0, "deduction": 0, "lost_freight": 50,
        }, expected_stock=6, cash_delta=100)
