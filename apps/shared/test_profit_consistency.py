"""Accounting regression tests across the two user-facing profit views."""

import jdatetime
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.purchasing.models import PurchaseInvoice
from apps.returns.models import ItemCondition, SettleMode
from apps.returns.services import (
    cancel_sales_return,
    record_purchase_return,
    record_sales_return,
)
from apps.sales.models import SalesInvoice
from tools.qa.qa_lib import Harness


@override_settings(ALLOWED_HOSTS=["localhost"])
class NetProfitConsistencyTests(TestCase):
    def setUp(self):
        self.h = Harness()
        self.today = timezone.localdate()
        self.date_input = jdatetime.date.fromgregorian(date=self.today).strftime("%Y/%m/%d")
        self.account = self.h.account()
        customer = self.h.customer()
        product = self.h.product(stock=20, cost=140, price=200)
        response = self.h.post_sale(
            customer, [(product, 3, 200)], account=self.account, date=self.date_input
        )
        self.assertEqual(response.status_code, 302)
        self.sale = SalesInvoice.objects.get(customer=customer)

    def assert_same_day_profit(self, expected):
        dashboard_response = self.h.c.get("/")
        report_response = self.h.c.get("/reports/", {"preset": "today"})
        self.assertEqual(dashboard_response.status_code, 200)
        self.assertEqual(report_response.status_code, 200)
        self.assertEqual(dashboard_response.context["today"], self.today)
        self.assertEqual(report_response.context["date_range"], (self.today, self.today))
        dashboard = dashboard_response.context["kpi"]["today"]["net_profit"]
        report = report_response.context["cards"]["net_profit"]["value"]
        self.assertEqual((dashboard, report), (expected, expected), "(dashboard, financial report)")

    def refund_one_sold_pack(self):
        return record_sales_return(
            self.sale,
            [(self.sale.items.get(), 0, 1, ItemCondition.RESALABLE, 0)],
            self.today,
            SettleMode.REFUND,
            self.h.su,
            bank_account=self.account,
        )

    def test_before_returns(self):
        self.assert_same_day_profit(3 * (200 - 140))

    def test_sales_return_reduces_both_figures(self):
        self.refund_one_sold_pack()
        self.assert_same_day_profit(2 * (200 - 140))

    def test_cancelled_sales_return_restores_both_figures(self):
        cancel_sales_return(self.refund_one_sold_pack(), self.h.su)
        self.assert_same_day_profit(3 * (200 - 140))

    def test_purchase_return_freight_reduces_both_figures(self):
        supplier = self.h.supplier()
        product = self.h.product()
        response = self.h.post_purchase(
            supplier,
            [self.h.item_row(product, 10, 500)],
            account=self.account,
            date=self.date_input,
            extra={"has_freight": "on", "freight_amount": "1000"},
        )
        self.assertEqual(response.status_code, 302)
        purchase = PurchaseInvoice.objects.get(supplier=supplier)
        record_purchase_return(
            purchase,
            [(purchase.items.get(), 0, 5)],
            self.today,
            SettleMode.CREDIT,
            self.h.su,
        )
        # The supplier returns the goods price, not half the original freight.
        self.assert_same_day_profit(3 * (200 - 140) - 500)
