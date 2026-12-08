"""Server-reviewed invoice effects, tied to the exact form and signed for confirmation."""

from django.core import signing
from django.shortcuts import render

from .invoice_submission import _payload_digest

SALT = "paper-plus.invoice-review.v1"
MAX_AGE = 30 * 60


def check_invoice_review(request, invoice, submission, *, purchase=False):
    """Return a review response, or None when the just-computed result matches.

    Called inside the posting transaction. Returning a response before marking
    the submission complete rolls back the trial posting, including stock,
    payments, numbering, and activity. No external IO belongs in this flow.
    """
    pending = sum(cheque.amount for cheque in invoice.cheques.all() if cheque.status == "pending")
    total = invoice.total_amount if purchase else invoice.total
    paid = invoice.paid_amount
    rows = [
        {"name": line.product.name, "product": str(line.product_id),
         "quantity": line.quantity, "cartons": line.cartons, "carton_price": line.carton_price,
         "loose_packs": line.loose_packs, "unit_price": line.unit_price, "amount": line.line_total}
        for line in invoice.items.select_related("product").order_by("product_id")
    ]
    amounts = {
        "subtotal": invoice.items_total if purchase else invoice.subtotal,
        "freight": invoice.freight_amount if purchase else 0,
        "discount": 0 if purchase else invoice.discount_amount,
        "total": total,
        "paid": paid,
        "pending": pending,
        "credit": max(total - paid - pending, 0),
    }
    proof = {
        "actor": str(request.user.pk),
        "kind": submission.kind,
        "token": str(submission.token),
        "payload": _payload_digest(request.POST),
        "stock_and_prices": rows,
        "amounts": amounts,
        "payment_methods": sorted(
            [entry.method, str(entry.bank_account_id), entry.amount]
            for entry in invoice.payment_entries.all()
        ),
    }
    party = invoice.supplier if purchase else invoice.customer
    return render_review(request, proof, {
        "heading": "مرور پیش از ثبت فاکتور خرید" if purchase else "مرور پیش از ثبت فاکتور فروش",
        "party": party,
        "document_date": invoice.invoice_date,
        "purchase": purchase,
        "rows": rows,
        "amounts": amounts,
    })


def render_review(request, proof, context):
    confirmation = request.POST.get("review_proof", "")
    if confirmation:
        try:
            if signing.loads(confirmation, salt=SALT, max_age=MAX_AGE) == proof:
                return None
        except signing.BadSignature:
            pass

    fields = [
        (name, value)
        for name, values in request.POST.lists()
        if name not in ("csrfmiddlewaretoken", "review_proof", "review_edit")
        for value in values
    ]
    return render(request, "shared/invoice_review.html", {
        **context,
        "posted_fields": fields,
        "review_proof": signing.dumps(proof, salt=SALT, compress=True),
        "review_changed": bool(confirmation),
    })
