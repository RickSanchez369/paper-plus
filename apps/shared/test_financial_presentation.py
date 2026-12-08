"""A search can span dates explicitly; loss-to-profit is a money difference."""

from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.sales.models import SalesInvoice
from apps.shared import dates
from tools.qa.qa_lib import Harness


@override_settings(ALLOWED_HOSTS=["localhost"])
class FinancialPresentationTests(TestCase):
    def setUp(self):
        self.h = Harness()
        self.account = self.h.account()
        self.customer = self.h.customer()
        self.product = self.h.product(stock=5, cost=70, price=100)
        self.today = timezone.localdate()

    def post_sale(self, date):
        response = self.h.post_sale(
            self.customer, [(self.product, 1, 200)], account=self.account,
            date=dates.to_ascii_digits(dates.format_date(date)),
        )
        self.assertEqual(response.status_code, 302)
        return SalesInvoice.objects.get(invoice_date=date, customer=self.customer)

    def test_explicit_all_date_search_includes_older_invoice_even_with_recent_match(self):
        older = self.post_sale(self.today - timedelta(days=45))
        recent = self.post_sale(self.today)
        range_data = {"preset": "today", "q": self.customer.name}
        limited = self.h.c.get("/sales/", range_data)
        self.assertEqual([x.pk for x in limited.context["invoices"]], [recent.pk])
        expanded = self.h.c.get("/sales/", {**range_data, "all_dates": "1"})
        self.assertContains(expanded, "بازهٔ جست‌وجو: همهٔ تاریخ‌ها")
        self.assertEqual([x.pk for x in expanded.context["invoices"]], [recent.pk, older.pk])

    def test_reports_show_loss_to_profit_in_money_not_a_negative_percentage(self):
        yesterday = self.today - timedelta(days=1)
        expense = self.h.c.post("/expenses/new/", {
            "expense_date": dates.to_ascii_digits(dates.format_date(yesterday)),
            "reason": "هزینهٔ آزمایشی", "amount": "100", "payment_method": "transfer",
            "bank_account": self.account.pk,
        })
        self.assertEqual(expense.status_code, 302)
        self.post_sale(self.today)
        response = self.h.c.get("/reports/", {"preset": "today"})
        self.assertContains(response, "از زیان به سود")
        card = response.context["cards"]["net_profit"]
        self.assertEqual(card["value"], 130)
        self.assertEqual(card["difference"], 230)
        self.assertIsNone(card["change"])
