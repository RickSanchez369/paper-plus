"""Show the individual records that make up reported net profit."""

from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

from django.contrib.auth.mixins import LoginRequiredMixin
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from apps.returns.models import PurchaseReturn, SalesReturn

from . import dates, reports
from .forms import DateRangeForm
from .listing import paginate
from .permissions import require_privileged


@dataclass(frozen=True)
class Contribution:
    date: date
    category: str
    document: str
    amount: int
    url: str


LABELS = {
    "sales": "سود ناخالص فروش",
    "sales_returns": "اثر مرجوعی فروش",
    "purchase_returns": "کرایهٔ ازدست‌رفتهٔ مرجوعی خرید",
    "expenses": "هزینه‌ها",
}


def _range_params(start, end):
    return {"preset": "custom", "start": dates.format_date(start), "end": dates.format_date(end)}


def contributions(start, end):
    for invoice in reports.profit_sales(start, end):
        yield Contribution(invoice.invoice_date, "sales", invoice.invoice_number, invoice.profit,
                           reverse("sales:detail", args=[invoice.pk]))
    for doc in reports.profit_returns(SalesReturn, start, end):
        yield Contribution(doc.return_date, "sales_returns", doc.return_number, -doc.profit_given_back,
                           reverse("returns:sales_detail", args=[doc.pk]))
    for doc in reports.profit_returns(PurchaseReturn, start, end):
        yield Contribution(doc.return_date, "purchase_returns", doc.return_number, -doc.lost_freight,
                           reverse("returns:purchase_detail", args=[doc.pk]))
    for expense in reports.profit_expenses(start, end):
        query = urlencode({**_range_params(expense.expense_date, expense.expense_date), "focus": expense.pk})
        url = f"{reverse('expenses:list')}?{query}#expense-{expense.pk}"
        yield Contribution(expense.expense_date, "expenses", expense.reason, -expense.amount, url)


@method_decorator(never_cache, name="dispatch")
class ProfitTraceView(LoginRequiredMixin, TemplateView):
    template_name = "shared/profit_trace.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            require_privileged(request.user)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        params = self.request.GET
        date_range = DateRangeForm(params or None).range
        prev_range = reports.previous_period(*date_range)
        rows = sorted(contributions(*date_range), key=lambda x: (x.date, x.url), reverse=True)
        previous = reports.profit_totals(*prev_range)
        prev_by_kind = dict(zip(LABELS, (
            previous.gross, -previous.sales_return_profit, -previous.purchase_return_freight, -previous.expenses,
        )))
        amounts = {key: 0 for key in LABELS}
        for row in rows:
            amounts[row.category] += row.amount
        changes = [
            {"label": label, "current": amounts[key], "previous": prev_by_kind[key],
             "delta": amounts[key] - prev_by_kind[key]}
            for key, label in LABELS.items()
        ]
        driver = max(changes, key=lambda x: abs(x["delta"]))
        page = paginate(self.request, rows)
        return {
            **super().get_context_data(**kwargs),
            "date_range": date_range, "prev_range": prev_range,
            "changes": changes, "driver": driver if driver["delta"] else None,
            "page_obj": page,
            "rows": [{"item": row, "label": LABELS[row.category]} for row in page.object_list],
            "net": sum(amounts.values()), "previous_net": previous.net,
            "range_query": urlencode(_range_params(*date_range)),
        }
