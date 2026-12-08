"""Net profit must be reproducible from the linked documents."""

from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.payments.models import Expense
from apps.returns.models import ItemCondition, SettleMode
from apps.returns.services import record_sales_return
from apps.sales.models import SalesInvoice
from apps.shared import dates
from tools.qa.qa_lib import Harness


@override_settings(ALLOWED_HOSTS=["localhost"])
class ProfitTraceTests(TestCase):
    def test_trace_ties_to_reports_and_links_to_exact_documents(self):
        h = Harness()
        today = timezone.localdate()
        account = h.account()
        customer = h.customer()
        product = h.product(stock=20, cost=140, price=200)
        day = lambda value: dates.to_ascii_digits(dates.format_date(value))
        self.assertEqual(h.post_sale(customer, [(product, 3, 200)], account=account, date=day(today)).status_code, 302)
        sale = SalesInvoice.objects.get(customer=customer)
        returned = record_sales_return(
            sale, [(sale.items.get(), 0, 1, ItemCondition.RESALABLE, 0)],
            today, SettleMode.REFUND, h.su, bank_account=account,
        )
        for date, amount in ((today, 30), (today - timedelta(days=1), 40)):
            self.assertEqual(h.c.post("/expenses/new/", {
                "expense_date": day(date), "reason": "هزینهٔ نمونه", "amount": amount,
                "payment_method": "transfer", "bank_account": account.pk,
            }).status_code, 302)
        report = h.c.get("/reports/", {"preset": "today"})
        trace_url = reverse("reports:profit_trace")
        self.assertContains(report, f'{trace_url}?preset=today')
        trace = h.c.get(trace_url, {"preset": "today"})
        self.assertContains(trace, "سندهای داخل محاسبه")
        self.assertEqual(trace.context["net"], report.context["cards"]["net_profit"]["value"])
        self.assertEqual(trace.context["net"], 90)
        self.assertEqual(trace.context["previous_net"], -40)
        self.assertEqual(trace.context["driver"]["delta"], 180)
        rows = [r["item"] for r in trace.context["rows"]]
        self.assertEqual(sum(r.amount for r in rows), 90)
        self.assertEqual({r.url for r in rows if r.category != "expenses"}, {
            reverse("sales:detail", args=[sale.pk]), reverse("returns:sales_detail", args=[returned.pk]),
        })
        only_expense = next(r.url for r in rows if r.category == "expenses")
        expense = Expense.objects.get(expense_date=today)
        self.assertContains(h.c.get(only_expense.split("#", 1)[0]), f'id="expense-{expense.pk}"')

    def test_non_owner_has_no_trace_link_or_access(self):
        h = Harness()
        url = reverse("reports:profit_trace")
        self.assertNotContains(h.cu.get("/reports/"), url)
        self.assertEqual(h.cu.get(url).status_code, 403)

    def test_owner_actions_link_to_a_recent_break_even_sale(self):
        h = Harness()
        account = h.account()
        customer = h.customer()
        product = h.product(stock=2, cost=100, price=100)
        self.assertEqual(h.post_sale(customer, [(product, 1, 100)], account=account).status_code, 302)
        sale = SalesInvoice.objects.get(customer=customer)
        response = h.c.get("/")
        self.assertContains(response, "اقدام امروز")
        self.assertEqual(response.context["sales_to_review"], [{
            "number": sale.invoice_number, "profit": 0, "url": reverse("sales:detail", args=[sale.pk]),
        }])
        self.assertNotContains(h.cu.get("/"), "اقدام امروز")
