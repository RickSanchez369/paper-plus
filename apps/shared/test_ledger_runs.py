"""Daily health-run lifecycle and archive checks on synthetic data only."""

from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.inventory.models import InventoryLayer, InventoryMovement
from apps.shared.backup import FORMAT_VERSION
from apps.shared.ledger_runs import check_latest_backup, dashboard_health, run_reconciliation
from apps.shared.models import LedgerCheckRun
from tools.qa.qa_lib import Harness


@override_settings(ALLOWED_HOSTS=["localhost", "testserver"])
class LedgerRunTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.h = Harness()
        p = self.h.product(stock=5)
        self.layer = InventoryLayer.objects.get(product=p)

    def test_record_only_operational_snapshots_and_separate_new_persistent_resolved(self):
        first = self.now - timedelta(days=3)
        self.assertEqual(LedgerCheckRun.objects.count(), 0)
        self.assertFalse(run_reconciliation(now=first)["recorded"])
        self.assertEqual(dashboard_health(self.now)["state"], "not_started")
        self.assertEqual(LedgerCheckRun.objects.count(), 0)

        self.assertTrue(run_reconciliation(record=True, now=first)["changes"]["initial"])
        InventoryLayer.objects.filter(pk=self.layer.pk).update(quantity_remaining=4)
        second = run_reconciliation(record=True, now=first + timedelta(days=1))
        self.assertEqual(len(second["changes"]["new"]), 2)
        self.assertFalse(second["changes"]["resolved"])

        repeated = run_reconciliation(record=True, now=first + timedelta(days=1, seconds=1))
        self.assertEqual(len(repeated["changes"]["new"]), 2)
        self.assertEqual(LedgerCheckRun.objects.count(), 2)

        third = run_reconciliation(record=True, now=first + timedelta(days=2))
        self.assertFalse(third["changes"]["new"])
        self.assertEqual(len(third["changes"]["persistent"]), 2)
        self.assertEqual(dashboard_health(self.now + timedelta(hours=4))["state"], "late")

        InventoryLayer.objects.filter(pk=self.layer.pk).update(quantity_remaining=5)
        finished = run_reconciliation(record=True, now=self.now)
        self.assertFalse(finished["findings"])
        self.assertEqual(len(finished["changes"]["resolved"]), 2)
        self.assertEqual(InventoryMovement.objects.count(), 1)
        self.assertEqual(dashboard_health(self.now)["state"], "recent")

    def test_delayed_same_day_run_does_not_replace_newer_result(self):
        start = self.now - timedelta(hours=1)
        run_reconciliation(record=True, now=start)
        InventoryLayer.objects.filter(pk=self.layer.pk).update(quantity_remaining=4)
        delay = run_reconciliation(record=True, now=start - timedelta(seconds=1))
        self.assertEqual(LedgerCheckRun.objects.count(), 1)
        self.assertEqual(delay["checked_at"], start.isoformat())
        self.assertFalse(delay["findings"])

    def test_dashboard_shows_when_check_is_late_only_to_an_owner(self):
        run_reconciliation(record=True, now=self.now - timedelta(hours=27))
        url = reverse("dashboard")
        self.assertContains(self.h.c.get(url), "بیش از ۲۶ ساعت")
        self.assertNotContains(self.h.cu.get(url), "بیش از ۲۶ ساعت")

    def test_archive_states_distinguish_missing_old_and_unreadable(self):
        with TemporaryDirectory() as folder, override_settings(BACKUP_DIR=folder):
            path = Path(folder) / "paper-plus-backup-2026-12-01_0100.zip"
            self.assertEqual(check_latest_backup(self.now).status, "missing")
            path.write_bytes(b"not an archive")
            self.assertEqual(check_latest_backup(self.now).status, "unreadable")

            for delta, expected in ((timedelta(days=2), "stale"), (timedelta(hours=1), "ok")):
                stamp = (self.now - delta).isoformat()
                with ZipFile(path, "w") as archive:
                    archive.writestr("database.json", "[]")
                    archive.writestr("manifest.json", json.dumps({"format": FORMAT_VERSION, "created_at": stamp}))
                result = run_reconciliation(record=True, verify_backup=True, now=self.now)
                self.assertEqual(result["backup"], {"status": expected, "created_at": stamp})
                self.assertEqual(LedgerCheckRun.objects.get().backup_status, expected)
