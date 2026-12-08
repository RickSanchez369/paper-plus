"""Record daily read-only checks and distinguish new, persistent and resolved findings."""

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .backup import FORMAT_VERSION
from .ledger_notices import notice_payload
from .models import LedgerCheckRun, LedgerNotice
from .reconciliation import findings

RUN_MAX_AGE = timedelta(hours=26)
BACKUP_MAX_AGE = timedelta(hours=36)
BACKUP_LABELS = {
    "not_checked": "بررسی نشده",
    "ok": "آرشیو خوانا و به‌روز است",
    "missing": "آرشیو پیدا نشد",
    "stale": "آرشیو از ۳۶ ساعت قدیمی‌تر است",
    "unreadable": "آرشیو یا زمان ثبت آن معتبر نیست",
}


@dataclass(frozen=True)
class BackupHealth:
    status: str
    created_at: datetime | None = None

    def as_json(self):
        return {"status": self.status, "created_at": self.created_at.isoformat() if self.created_at else None}


def check_latest_backup(now):
    """Read the newest local archive and check its CRC. Never restore or extract it."""
    try:
        archive_path = max(
            (p for p in Path(settings.BACKUP_DIR).glob("paper-plus-backup-*.zip")
             if not p.is_symlink() and p.is_file()),
            key=lambda p: p.name,
            default=None,
        )
        if archive_path is None:
            return BackupHealth("missing")
        with ZipFile(archive_path) as archive:
            if "database.json" not in archive.namelist():
                return BackupHealth("unreadable")
            entry = archive.getinfo("manifest.json")
            if entry.file_size > 128 * 1024:
                return BackupHealth("unreadable")
            manifest = json.loads(archive.read(entry))
            created_at = datetime.fromisoformat(manifest["created_at"])
            if (
                manifest["format"] != FORMAT_VERSION
                or timezone.is_naive(created_at)
                or created_at > now + timedelta(minutes=5)
                or archive.testzip() is not None
            ):
                return BackupHealth("unreadable")
    except (OSError, BadZipFile, ValueError, TypeError, KeyError, RuntimeError, NotImplementedError, ZlibError):
        return BackupHealth("unreadable")
    return BackupHealth("stale" if now - created_at > BACKUP_MAX_AGE else "ok", created_at)


def snapshot_changes(current, prior):
    def keyed(items):
        return {(row["code"], row["record_id"]): row for row in items}

    latest = keyed(current)
    if prior is None:
        return {"initial": True, "new": [], "persistent": [], "resolved": []}
    earlier = keyed(prior)
    return {
        "initial": False,
        "new": [row for key, row in latest.items() if key not in earlier],
        "persistent": [row for key, row in latest.items() if key in earlier],
        "resolved": [row for key, row in earlier.items() if key not in latest],
    }


def run_reconciliation(*, record=False, verify_backup=False, now=None):
    """Financial rows remain read-only; opt-in writes just a daily health snapshot."""
    now = now or timezone.now()
    day = timezone.localdate(now)
    # A backup archive can be large. Read it outside the database transaction.
    backup = check_latest_backup(now) if verify_backup else BackupHealth("not_checked")
    notice = None
    if record:
        with transaction.atomic():
            run, created = LedgerCheckRun.objects.select_for_update().get_or_create(
                day=day, defaults={"checked_at": now},
            )
            if run.checked_at > now:
                # A delayed concurrent process must not replace a newer snapshot.
                now = run.checked_at
                rows = run.findings
                backup = BackupHealth(run.backup_status, run.backup_created_at)
            else:
                prior_run = LedgerCheckRun.objects.filter(day__lt=day).first() if created else run
                prior_backup = LedgerCheckRun.objects.filter(day__lte=day).exclude(
                    backup_status="not_checked",
                ).first() if verify_backup else None
                rows = [asdict(item) for item in findings()]
                notice = notice_payload(
                    prior_run.findings if prior_run else [], rows,
                    old_backup=prior_backup.backup_status if prior_backup else "not_checked",
                    new_backup=backup.status,
                )
                run.checked_at = now
                run.findings = rows
                if verify_backup:
                    run.backup_status = backup.status
                    run.backup_created_at = backup.created_at
                    run.backup_checked_at = now
                run.save(update_fields=[
                    "checked_at", "findings", "backup_status", "backup_created_at",
                    "backup_checked_at", "updated_at",
                ])
                if notice is not None:
                    LedgerNotice.objects.create(day=run, observed_at=now, payload=notice)
    else:
        rows = [asdict(item) for item in findings()]
    prior = LedgerCheckRun.objects.filter(day__lt=day).first() if record else None
    return {
        "checked_at": now.isoformat(),
        "recorded": record,
        "new_notice": notice,
        "findings": rows,
        "backup": backup.as_json(),
        "changes": snapshot_changes(rows, prior.findings if prior else None),
    }


def dashboard_health(now=None):
    now = now or timezone.now()
    recent = list(LedgerCheckRun.objects.all()[:2])
    if not recent:
        return {"state": "not_started"}
    last = recent[0]
    prior = recent[1] if len(recent) > 1 else None
    changes = snapshot_changes(last.findings, prior.findings if prior else None)
    return {
        "state": "late" if now - last.checked_at > RUN_MAX_AGE else "recent",
        "last": last,
        "count": len(last.findings),
        "backup_label": BACKUP_LABELS.get(last.backup_status, BACKUP_LABELS["not_checked"]),
        **changes,
    }
