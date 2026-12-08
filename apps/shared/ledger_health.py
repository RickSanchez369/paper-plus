"""Owner-only, on-demand ledger reconciliation view."""

from itertools import islice

from django.contrib.auth.mixins import LoginRequiredMixin
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.generic import TemplateView

from .ledger_runs import dashboard_health
from .permissions import require_privileged
from .reconciliation import findings


@method_decorator(never_cache, name="dispatch")
class LedgerHealthView(LoginRequiredMixin, TemplateView):
    template_name = "shared/ledger_health.html"
    max_findings = 100

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            require_privileged(request.user)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        found = list(islice(findings(), self.max_findings + 1))
        return {
            **super().get_context_data(**kwargs),
            "checked_at": timezone.now(),
            "saved_health": dashboard_health(),
            "found": found[:self.max_findings],
            "limited": len(found) > self.max_findings,
        }
