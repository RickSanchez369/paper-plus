"""One durable submission per rendered sale or purchase form."""

import hashlib
import json
import uuid

from django.db import transaction
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache

from .models import InvoiceSubmission


def _payload_digest(post, scope=None):
    # Sorting keys ignores form encoding order; repeated field values retain
    # their order. A refreshed CSRF token does not change the intended invoice.
    fields = sorted(
        (name, values) for name, values in post.lists()
        if name not in ("csrfmiddlewaretoken", "submission_token", "review_proof", "review_edit")
    )
    fingerprint = (scope, fields) if scope is not None else fields
    return hashlib.sha256(json.dumps(fingerprint, ensure_ascii=False).encode("utf-8")).hexdigest()


class InvoiceSubmissionMixin:
    submission_kind = None
    submission_detail_url = None

    @method_decorator(never_cache)
    def dispatch(self, *args, **kwargs):
        return super().dispatch(*args, **kwargs)

    def post(self, request, **kwargs):
        values = request.POST.getlist("submission_token")
        try:
            token = uuid.UUID(values[0]) if len(values) == 1 and len(values[0]) == 36 else None
        except ValueError:
            token = None
        if not token:
            return self.submit_invoice(
                request, **kwargs, submission=None, submission_token=uuid.uuid4(), status=400,
                submission_error="شناسهٔ این فرم معتبر نیست و هیچ سندی ثبت نشد. قبل از ارسال دوباره، فهرست اسناد را بررسی کنید.",
            )

        if request.POST.get("review_edit") == "1":
            return self.submit_invoice(request, **kwargs, submission=None, submission_token=token, status=200)

        digest = _payload_digest(request.POST, scope=request.path if kwargs else None)
        with transaction.atomic():
            attempt, created = InvoiceSubmission.objects.get_or_create(
                actor=request.user, kind=self.submission_kind, token=token,
                defaults={"payload_digest": digest},
            )
            if not created:
                if attempt.payload_digest == digest and attempt.invoice_id:
                    return redirect(self.submission_detail_url, pk=attempt.invoice_id)
                return self.submit_invoice(
                    request, **kwargs, submission=None, submission_token=token, status=409,
                    submission_error="این فرم قبلاً ثبت شده است. سند قبلی را در فهرست ببینید و برای ثبت سند دیگری فرم تازه باز کنید.",
                )

            response = self.submit_invoice(request, **kwargs, submission=attempt, submission_token=token)
            if attempt.invoice_id is None:
                # The view has already rendered any validation message. Drop
                # the claim so a corrected version of this form can be sent.
                transaction.set_rollback(True)
            return response
