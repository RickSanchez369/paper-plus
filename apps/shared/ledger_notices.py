"""Deterministic, owner-visible changes between completed health runs."""

from .models import LedgerNotice

BAD_BACKUP_STATES = {"missing", "stale", "unreadable"}
DETAIL_LIMIT = 10


def _keyed(rows):
    return {(row["code"], row["record_id"]): row for row in rows}


def notice_payload(old_rows, new_rows, *, old_backup, new_backup):
    prior = _keyed(old_rows)
    latest = _keyed(new_rows)

    def amounts(row):
        return row["actual"], row["expected"]

    groups = {
        "new": [row for key, row in latest.items() if key not in prior],
        "changed": [row for key, row in latest.items() if key in prior and amounts(row) != amounts(prior[key])],
        "resolved": [row for key, row in prior.items() if key not in latest],
    }
    counts = {name: len(items) for name, items in groups.items()}
    backup_transition = None
    if new_backup != old_backup and (
        new_backup in BAD_BACKUP_STATES or (new_backup == "ok" and old_backup in BAD_BACKUP_STATES)
    ):
        backup_transition = {"previous": old_backup, "current": new_backup}
    if not any(counts.values()) and not backup_transition:
        return None
    return {
        "counts": counts,
        "details": {name: items[:DETAIL_LIMIT] for name, items in groups.items()},
        "backup_transition": backup_transition,
    }


def unread_count():
    return LedgerNotice.objects.filter(acknowledged_at__isnull=True).count()
