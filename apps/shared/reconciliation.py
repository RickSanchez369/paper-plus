"""Read-only, source-linked consistency checks over the internal ledgers."""

from dataclasses import dataclass

from django.db.models import BigIntegerField, Case, F, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.urls import reverse

from apps.inventory.models import InventoryLayer, InventoryMovement
from apps.payments.models import Cheque, Payment, PaymentAllocation
from apps.purchasing.models import PurchaseInvoice, PurchaseItem
from apps.products.models import Product
from apps.returns.models import PurchaseReturn, ReturnStatus, SalesReturn
from apps.sales.models import SaleItem, SalesInvoice


@dataclass(frozen=True)
class Finding:
    code: str
    document: str
    message: str
    actual: int | None
    expected: int | None
    unit: str
    url: str
    record_id: str


def _sum_by_key(rows, key, value):
    query = rows.filter(**{key: OuterRef("pk")}).order_by().values(key)
    query = query.annotate(total=Sum(value)).values("total")
    return Coalesce(Subquery(query, output_field=BigIntegerField()), Value(0), output_field=BigIntegerField())


def stock_findings():
    signed = Case(
        When(movement_type__in=InventoryMovement.INFLOW_TYPES, then=F("quantity")),
        default=-F("quantity"), output_field=BigIntegerField(),
    )
    products = Product.objects.annotate(
        booked=_sum_by_key(InventoryMovement.objects.all(), "product_id", signed),
        remaining=_sum_by_key(InventoryLayer.objects.filter(cancelled_at__isnull=True),
                              "product_id", "quantity_remaining"),
    ).filter(~Q(booked=F("remaining")) | Q(booked__lt=0)).order_by("name", "pk")
    for p in products.iterator():
        url = reverse("inventory:detail", args=[p.pk])
        if p.booked != p.remaining:
            yield Finding("stock_vs_fifo", p.name, "دفتر انبار با ماندهٔ لایه‌های بهای تمام‌شده نمی‌خواند.",
                          p.booked, p.remaining, "بسته", url, str(p.pk))
        if p.booked < 0:
            yield Finding("negative_stock", p.name, "دفتر انبار موجودی منفی دارد.",
                          p.booked, 0, "بسته", url, str(p.pk))


def layer_findings():
    layers = InventoryLayer.objects.filter(cancelled_at__isnull=True).select_related(
        "product", "purchase_item", "sales_return_item",
    ).annotate(
        used=Coalesce(Sum("consumptions__quantity"), Value(0), output_field=BigIntegerField()),
    ).filter(~Q(quantity_remaining=F("quantity") - F("used"))).order_by("pk")
    for layer in layers.iterator():
        if layer.purchase_item_id:
            url = reverse("purchasing:detail", args=[layer.purchase_item.invoice_id])
        elif layer.sales_return_item_id:
            url = reverse("returns:sales_detail", args=[layer.sales_return_item.sales_return_id])
        else:
            url = reverse("inventory:detail", args=[layer.product_id])
        yield Finding("fifo_layer_remaining", layer.product.name,
                      "ماندهٔ لایه با تعداد اولیه منهای برداشت‌ها نمی‌خواند.",
                      layer.quantity_remaining, layer.quantity - layer.used, "بسته", url, str(layer.pk))


def sale_findings():
    lines = SaleItem.objects.select_related("invoice", "product").annotate(
        consumed=Coalesce(Sum("consumptions__quantity"), Value(0), output_field=BigIntegerField()),
        expected=Case(
            When(invoice__status=SalesInvoice.Status.CONFIRMED, then=F("quantity")),
            default=Value(0), output_field=BigIntegerField(),
        ),
    ).exclude(consumed=F("expected")).order_by("invoice__invoice_number", "pk")
    for line in lines.iterator():
        yield Finding(
            "sale_line_consumption", f"{line.invoice.invoice_number} · {line.product.name}",
            "تعداد برداشت از لایه‌های انبار با وضعیت ردیف فروش نمی‌خواند.",
            line.consumed, line.expected, "بسته", reverse("sales:detail", args=[line.invoice_id]), str(line.pk),
        )


def payment_findings():
    payments = Payment.objects.annotate(
        allocated=Coalesce(Sum("allocations__amount"), Value(0), output_field=BigIntegerField()),
    ).filter(allocated__gt=F("amount")).order_by("payment_date", "pk")
    for p in payments.iterator():
        if p.bank_account_id:
            url = reverse("bank_accounts:detail", args=[p.bank_account_id])
        elif p.customer_id:
            url = reverse("customers:detail", args=[p.customer_id])
        elif p.supplier_id:
            url = reverse("purchasing:supplier_detail", args=[p.supplier_id])
        else:
            url = reverse("bank_accounts:list")
        yield Finding("payment_overallocated", str(p.pk), "جمع تخصیص‌ها از مبلغ ثبت‌شدهٔ پرداخت بیشتر است.",
                      p.allocated, p.amount, "تومان", url, str(p.pk))


def invoice_payment_findings():
    allocations = PaymentAllocation.objects.filter(reversal_payment__isnull=True)
    # A priced carton is not necessarily pack price multiplied by its size.
    line_total = F("cartons") * F("carton_price") + (
        F("quantity") - F("cartons") * F("pack_per_carton")
    ) * F("unit_price")
    for model, line_model, invoice_key, adjustment, route in (
        (SalesInvoice, SaleItem, "sales_invoice_id", -F("discount_amount"), "sales:detail"),
        (PurchaseInvoice, PurchaseItem, "purchase_invoice_id", F("freight_amount"), "purchasing:detail"),
    ):
        invoices = model.objects.filter(status=model.Status.CONFIRMED).annotate(
            allocated=_sum_by_key(allocations, invoice_key, "amount"),
            invoice_total=_sum_by_key(line_model.objects.all(), "invoice_id", line_total) + adjustment,
        ).filter(allocated__gt=F("invoice_total")).order_by("invoice_number", "pk")
        for invoice in invoices.iterator():
            yield Finding("invoice_overpaid", invoice.invoice_number, "جمع پرداخت‌های فعال از مبلغ فاکتور بیشتر است.",
                          invoice.allocated, invoice.invoice_total, "تومان", reverse(route, args=[invoice.pk]), str(invoice.pk))


def cheque_findings():
    cleared = Q(status=Cheque.Status.CLEARED)
    different_payment = (
        Q(payment__isnull=True)
        | ~Q(payment__amount=F("amount"))
        | ~Q(payment__direction=F("direction"))
    )
    cheques = Cheque.objects.select_related("payment").filter(
        (cleared & different_payment) | (~cleared & Q(payment__isnull=False)),
    ).order_by("pk")
    for cheque in cheques.iterator():
        is_cleared = cheque.status == Cheque.Status.CLEARED
        if cheque.payment_id and is_cleared and cheque.payment.direction != cheque.direction:
            message = "جهت دریافت یا پرداخت چک با سند بانکی آن متفاوت است."
            actual = expected = None
        else:
            message = "وضعیت یا مبلغ چک با پرداخت بانکی ثبت‌شده نمی‌خواند."
            actual = cheque.payment.amount if cheque.payment_id else 0
            expected = cheque.amount if is_cleared else 0
        yield Finding("cheque_payment_mismatch", cheque.cheque_number or str(cheque.pk),
                      message, actual, expected, "تومان", reverse("cheques:detail", args=[cheque.pk]), str(cheque.pk))


def return_findings():
    for model, detail in ((SalesReturn, "returns:sales_detail"), (PurchaseReturn, "returns:purchase_detail")):
        documents = model.objects.filter(status=ReturnStatus.ACTIVE).annotate(
            settlement=F("applied_amount") + F("credit_amount") + F("refund_amount"),
        ).exclude(settlement=F("total_amount")).order_by("return_number", "pk")
        for doc in documents.iterator():
            yield Finding("return_settlement_mismatch", doc.return_number,
                          "کاهش بدهی، بستانکاری و برگشت وجه با مبلغ مرجوعی جمع نمی‌شوند.",
                          doc.settlement, doc.total_amount, "تومان", reverse(detail, args=[doc.pk]), str(doc.pk))


CHECKS = (stock_findings, layer_findings, sale_findings, payment_findings,
          invoice_payment_findings, cheque_findings, return_findings)


def findings():
    """Each check compares records in one SQL statement, without writing or fixing anything."""
    for check in CHECKS:
        yield from check()
