"""Financial write-path tests for retried sale and purchase forms."""

import re
from uuid import UUID

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.payments.models import Payment
from apps.payments.selectors import get_bank_account_balance
from apps.purchasing.models import PurchaseInvoice
from apps.sales.models import SalesInvoice
from apps.shared.models import InvoiceSubmission
from tools.qa.qa_lib import Harness, TODAY_J


@override_settings(ALLOWED_HOSTS=["localhost"])
class InvoiceSubmissionTests(TestCase):
    def setUp(self):
        self.h = Harness()
        self.account = self.h.account()
        self.customer = self.h.customer()
        self.supplier = self.h.supplier()
        self.product = self.h.product(stock=5, cost=70, price=100)
        self.sale_url = reverse("sales:new")
        self.purchase_url = reverse("purchasing:new")

    def get_token(self, url, client=None):
        response = (client or self.h.c).get(url)
        self.assertEqual(response.status_code, 200)
        input_token = re.search(rb'name="submission_token" value="([^"]+)"', response.content)
        self.assertIsNotNone(input_token)
        return str(UUID(input_token[1].decode("ascii")))

    def form(self, url, token, *, qty=2):
        party = {"customer": self.customer.pk} if url == self.sale_url else {"supplier": self.supplier.pk}
        return {
            **party,
            "submission_token": token,
            "invoice_date": TODAY_J,
            "payment_mode": "full",
            "transfer_account": self.account.pk,
            "use_transfer": "on",
            **self.h._rows("items", [self.h.item_row(self.product, qty, 100)]),
            **self.h._rows("payments", []),
        }

    def assert_replay(self, url, model, expected_stock, expected_money):
        data = self.form(url, self.get_token(url))
        first = self.h.c.post(url, data)
        # Simulate the operator retrying when the first response was lost,
        # including a refreshed CSRF token from signing back in.
        retry = self.h.c.post(url, {**data, "csrfmiddlewaretoken": "refreshed"})
        self.assertEqual((first.status_code, retry.status_code), (302, 302))
        self.assertEqual(first["Location"], retry["Location"])
        self.assertEqual(model.objects.count(), 1)
        self.assertEqual(Payment.objects.filter(bank_account=self.account).count(), 1)
        self.assertEqual(get_bank_account_balance(self.account), expected_money)
        self.assertEqual(self.h.stock(self.product), expected_stock)
        self.assertEqual(InvoiceSubmission.objects.get().invoice_id, model.objects.get().pk)

    def test_sale_retry_does_not_duplicate_invoice_payment_or_stock_movement(self):
        self.assert_replay(self.sale_url, SalesInvoice, 3, 200)

    def test_purchase_retry_does_not_duplicate_invoice_payment_or_stock_movement(self):
        self.assert_replay(self.purchase_url, PurchaseInvoice, 7, -200)

    def test_same_token_can_be_corrected_after_stock_validation_rolls_back(self):
        token = self.get_token(self.sale_url)
        invalid = self.h.c.post(self.sale_url, self.form(self.sale_url, token, qty=6))
        self.assertContains(invalid, f'value="{token}"')
        self.assertFalse(InvoiceSubmission.objects.exists())
        self.assertFalse(SalesInvoice.objects.exists())
        self.assertFalse(Payment.objects.exists())
        self.assertEqual(self.h.stock(self.product), 5)
        self.assertEqual(self.h.c.post(self.sale_url, self.form(self.sale_url, token)).status_code, 302)
        self.assertEqual(SalesInvoice.objects.count(), 1)
        self.assertEqual(self.h.stock(self.product), 3)

    def test_changed_payload_cannot_silently_reuse_a_completed_form(self):
        token = self.get_token(self.sale_url)
        self.assertEqual(self.h.c.post(self.sale_url, self.form(self.sale_url, token)).status_code, 302)
        changed = self.h.c.post(self.sale_url, self.form(self.sale_url, token, qty=1))
        self.assertContains(changed, "این فرم قبلاً ثبت شده است", status_code=409)
        self.assertEqual(SalesInvoice.objects.count(), 1)
        self.assertEqual(self.h.stock(self.product), 3)

    def test_fresh_form_with_identical_fields_creates_an_intentional_second_invoice(self):
        first_token = self.get_token(self.sale_url)
        second_token = self.get_token(self.sale_url)
        self.assertNotEqual(first_token, second_token)
        responses = [
            self.h.c.post(self.sale_url, self.form(self.sale_url, token))
            for token in (first_token, second_token)
        ]
        self.assertEqual([r.status_code for r in responses], [302, 302])
        self.assertNotEqual(responses[0]["Location"], responses[1]["Location"])
        self.assertEqual(SalesInvoice.objects.count(), 2)
        self.assertEqual(Payment.objects.filter(bank_account=self.account).count(), 2)
        self.assertEqual(self.h.stock(self.product), 1)

    def test_missing_form_token_preserves_fields_but_does_not_post(self):
        data = self.form(self.sale_url, self.get_token(self.sale_url))
        data.pop("submission_token")
        response = self.h.c.post(self.sale_url, data)
        self.assertContains(response, "هیچ فاکتوری ثبت نشد", status_code=400)
        self.assertContains(response, 'name="submission_token"', status_code=400)
        self.assertFalse(SalesInvoice.objects.exists())
        self.assertFalse(InvoiceSubmission.objects.exists())
