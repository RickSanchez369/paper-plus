"""Run internal ledger checks without changing records."""

import json
from dataclasses import asdict

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.shared.reconciliation import findings


class Command(BaseCommand):
    help = "Check internal inventory and payment ledgers without writing to them."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", dest="as_json")

    def handle(self, *args, **options):
        results = list(findings())
        if options["as_json"]:
            self.stdout.write(json.dumps({
                "checked_at": timezone.now().isoformat(),
                "findings": [asdict(item) for item in results],
            }, ensure_ascii=False))
        elif results:
            for finding in results:
                self.stdout.write(f"{finding.document}: {finding.message} [{finding.url}]")
        else:
            self.stdout.write("No discrepancies detected by the configured internal checks.")
        if results:
            raise CommandError(f"{len(results)} finding(s) require review; no changes have been made.", returncode=2)
