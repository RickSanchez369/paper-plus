"""Run internal ledger checks without changing financial records."""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.shared.ledger_runs import run_reconciliation


class Command(BaseCommand):
    help = "Check internal inventory and payment ledgers without writing to them."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", dest="as_json")
        parser.add_argument("--record", action="store_true", help="Save the daily health snapshot.")
        parser.add_argument("--check-backup", action="store_true", help="Check the newest local backup without restoring it.")

    def handle(self, *args, **options):
        report = run_reconciliation(record=options["record"], verify_backup=options["check_backup"])
        results = report["findings"]
        backup_status = report["backup"]["status"]
        if options["as_json"]:
            self.stdout.write(json.dumps(report, ensure_ascii=False))
        else:
            if results:
                for finding in results:
                    self.stdout.write(f"{finding['document']}: {finding['message']} [{finding['url']}]")
            else:
                self.stdout.write("No discrepancies detected by the configured internal checks.")
            if options["check_backup"]:
                self.stdout.write(f"Backup: {backup_status}")
        if results or backup_status not in ("ok", "not_checked"):
            raise CommandError(
                f"{len(results)} finding(s); backup status={backup_status}; no financial records changed.",
                returncode=2,
            )
