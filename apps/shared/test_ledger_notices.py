"""Operational notices are private, deduplicated and separate from finance."""

from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import json

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.inventory.models import InventoryLayer, InventoryMovement
from apps.shared.backup import FORMAT_VERSION
from apps.shared.ledger_runs import run_reconciliation
from apps.shared.models import LedgerCheckRun, LedgerNotice
from tools.qa.qa_lib import Harness


@override_settings(ALLOWED_HOSTS=["localhost", "testserver"])
class LedgerNoticeTests(TestCase):
    def setUp(self):
        self.now = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
        self.h = Harness()
        product = self.h.product(stock=5)
        self.layer = InventoryLayer.objects.get(product=product)

    def test_only_new_changed_and_resolved_drift_create_notices(self):
        self.assertIsNone(run_reconciliation(record=True, now=self.now)["new_notice"])
        InventoryLayer.objects.filter(pk=self.layer.pk).update(quantity_remaining=4)
        self.assertIsNone(run_reconciliation(now=self.now)["new_notice"])
        self.assertFalse(LedgerNotice.objects.exists())
        report = run_reconciliation(record=True, now=self.now + timedelta(minutes=5))
        self.assertEqual(report["new_notice"]["counts"], {"new": 2, "changed": 0, "resolved": 0})

        report = run_reconciliation(record=True, now=self.now + timedelta(days=1))
        self.assertIsNone(report["new_notice"])
        self.assertEqual(LedgerNotice.objects.count(), 1)
        InventoryLayer.objects.filter(pk=self.layer.pk).update(quantity_remaining=3)
        report = run_reconciliation(record=True, now=self.now + timedelta(days=1, minutes=5))
        self.assertEqual(report["new_notice"]["counts"], {"new": 0, "changed": 2, "resolved": 0})

        InventoryLayer.objects.filter(pk=self.layer.pk).update(quantity_remaining=5)
        report = run_reconciliation(record=True, now=self.now + timedelta(days=1, minutes=6))
        self.assertEqual(report["new_notice"]["counts"], {"new": 0, "changed": 0, "resolved": 2})
        self.assertEqual(LedgerNotice.objects.count(), 3)
        self.assertEqual(InventoryMovement.objects.count(), 1)

    def test_only_real_backup_transitions_alert_and_uncaptured_check_is_not_recovery(self):
        with TemporaryDirectory() as path, override_settings(BACKUP_DIR=path):
            report = run_reconciliation(record=True, verify_backup=True, now=self.now)
            self.assertEqual(report["new_notice"]["backup_transition"]["current"], "missing")
            self.assertIsNone(run_reconciliation(record=True, now=self.now + timedelta(minutes=1))["new_notice"])
            self.assertEqual(LedgerCheckRun.objects.get().backup_status, "missing")
            self.assertIsNone(run_reconciliation(
                record=True, verify_backup=True, now=self.now + timedelta(days=1),
            )["new_notice"])
            archive = Path(path) / "paper-plus-backup-2026-12-01_0100.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("database.json", "[]")
                z.writestr("manifest.json", json.dumps({
                    "format": FORMAT_VERSION, "created_at": (self.now + timedelta(days=1)).isoformat(),
                }))
            report = run_reconciliation(record=True, verify_backup=True, now=self.now + timedelta(days=1, minutes=1))
            self.assertEqual(report["new_notice"]["backup_transition"], {"previous": "missing", "current": "ok"})
            self.assertEqual(LedgerNotice.objects.count(), 2)

    def test_acknowledging_is_owner_only_and_does_not_change_findings(self):
        InventoryLayer.objects.filter(pk=self.layer.pk).update(quantity_remaining=4)
        run_reconciliation(record=True, now=self.now)
        notice = LedgerNotice.objects.get()
        url = reverse("ack_ledger_notice", args=[notice.pk])
        self.assertContains(self.h.c.get(reverse("dashboard")), "هشدار بررسی‌نشده")
        self.assertNotContains(self.h.cu.get(reverse("dashboard")), "هشدار بررسی‌نشده")
        self.assertEqual(self.h.cu.post(url).status_code, 403)
        self.assertEqual(self.h.c.get(url).status_code, 405)
        self.assertIsNone(LedgerNotice.objects.get().acknowledged_at)
        self.assertEqual(self.h.c.post(url).status_code, 302)
        notice.refresh_from_db()
        first_ack = notice.acknowledged_at
        self.assertEqual(notice.acknowledged_by, self.h.su)
        self.assertEqual(self.h.c.post(url).status_code, 302)
        notice.refresh_from_db()
        self.assertEqual(notice.acknowledged_at, first_ack)
        self.assertNotContains(self.h.c.get(reverse("dashboard")), "هشدار بررسی‌نشده")
        self.assertEqual(len(run_reconciliation()["findings"]), 2)
