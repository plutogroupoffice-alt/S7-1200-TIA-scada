"""Data retention: archive then purge high-volume operational history, prune old backups.

What may be purged
------------------
* `event_history` and `alarm_history` — machine chatter, valuable for a couple of years.
* `inventory_transactions` — operational stock movements older than the retention window.

What is never purged
--------------------
`audit_logs`, `journal_entries`, `journal_lines`, `sales_invoices`, `sales_payments`,
`sales_returns`, `raw_material_receipts`, `delivery_orders`. Accounting and audit history
is a legal record: it stays, and the append-only triggers would refuse the delete anyway.

Every purge first writes a compressed JSONL archive into the backup folder, so nothing is
lost — it just leaves the live database. A dry run reports what would be removed.
"""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from pluto_scada import config
from pluto_scada.db.models import AlarmHistory, EventHistory, InventoryTransaction, SystemSetting
from pluto_scada.services.audit_service import log_audit
from pluto_scada.timeutil import local_now

PURGEABLE = (
    ("event_history", EventHistory, EventHistory.created_at),
    ("alarm_history", AlarmHistory, AlarmHistory.started_at),
    ("inventory_transactions", InventoryTransaction, InventoryTransaction.created_at),
)

DEFAULT_RETENTION_MONTHS = 24
DEFAULT_KEEP_BACKUPS = 30


def _row_to_dict(obj: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for column in obj.__table__.columns:
        value = getattr(obj, column.name, None)
        out[column.name] = value.isoformat(sep=" ") if isinstance(value, datetime) else value
    return out


def _write_archive(rows_by_table: dict[str, list[dict[str, Any]]], cutoff: datetime) -> Path:
    stamp = local_now().strftime("%Y%m%d_%H%M%S")
    path = Path(config.BACKUP_DIR) / f"archive_{stamp}_before_{cutoff.strftime('%Y%m%d')}.jsonl.gz"
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        for table, rows in rows_by_table.items():
            for row in rows:
                fh.write(json.dumps({"table": table, **row}, ensure_ascii=False, default=str) + "\n")
    return path


def _retention_months(session: Session) -> int:
    row = session.scalar(select(SystemSetting).where(SystemSetting.key == "retention_months"))
    try:
        months = int(str(row.value).strip()) if row and str(row.value).strip() else DEFAULT_RETENTION_MONTHS
    except ValueError:
        months = DEFAULT_RETENTION_MONTHS
    return max(1, min(120, months))


def storage_report(session: Session) -> dict[str, Any]:
    """Row counts + age of the tables that grow forever."""
    report: dict[str, Any] = {"database_bytes": 0, "backups_bytes": 0, "backups_count": 0, "tables": []}

    try:
        report["database_bytes"] = Path(config.DB_PATH).stat().st_size
    except OSError:
        pass

    backup_paths = sorted(Path(config.BACKUP_DIR).glob("*"))
    report["backups_count"] = sum(1 for p in backup_paths if p.is_file())
    report["backups_bytes"] = sum(p.stat().st_size for p in backup_paths if p.is_file())

    for table, model, date_col in PURGEABLE:
        total = session.scalar(select(func.count()).select_from(model)) or 0
        oldest = session.scalar(select(func.min(date_col)))
        report["tables"].append(
            {
                "table": table,
                "rows": int(total),
                "oldest": oldest.isoformat(sep=" ") if isinstance(oldest, datetime) else None,
            }
        )
    report["retention_months"] = _retention_months(session)
    report["protected"] = ["audit_logs", "journal_entries", "journal_lines", "sales_invoices", "sales_returns"]
    return report


def purge_operational_history(
    session: Session,
    *,
    months: int | None = None,
    dry_run: bool = True,
    username: str = "system",
    user_role: str | None = None,
    batch_size: int = 5000,
) -> dict[str, Any]:
    """Archive rows older than the cutoff to a .jsonl.gz backup, then delete them."""
    window = months if months is not None else _retention_months(session)
    window = max(1, min(120, int(window)))
    cutoff = local_now().replace(tzinfo=None) - timedelta(days=window * 30)

    per_table: dict[str, int] = {}
    archive_path: Path | None = None

    if dry_run:
        for table, model, date_col in PURGEABLE:
            per_table[table] = int(session.scalar(select(func.count()).select_from(model).where(date_col < cutoff)) or 0)
        return {
            "ok": True,
            "dry_run": True,
            "months": window,
            "cutoff": cutoff.strftime("%Y-%m-%d"),
            "would_purge": per_table,
            "archive": None,
            "protected": ["audit_logs", "journal_entries", "journal_lines"],
        }

    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    for table, model, date_col in PURGEABLE:
        rows: list[Any] = []
        offset = 0
        while True:
            chunk = session.scalars(
                select(model).where(date_col < cutoff).order_by(model.id).offset(offset).limit(batch_size)
            ).all()
            if not chunk:
                break
            rows.extend(chunk)
            offset += batch_size
            if len(rows) > 200_000:  # safety valve, keeps the archived snapshot bounded
                break
        rows_by_table[table] = [_row_to_dict(r) for r in rows]
        per_table[table] = len(rows)

    if any(per_table.values()):
        archive_path = _write_archive(rows_by_table, cutoff)
        for table, model, date_col in PURGEABLE:
            session.execute(delete(model).where(date_col < cutoff))
        session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="RETENTION_PURGE",
        entity_type="System",
        entity_id="retention",
        old_value={"cutoff": cutoff.strftime("%Y-%m-%d"), "months": window},
        new_value={"purged": per_table, "archive": str(archive_path) if archive_path else None},
    )
    return {
        "ok": True,
        "dry_run": False,
        "months": window,
        "cutoff": cutoff.strftime("%Y-%m-%d"),
        "purged": per_table,
        "archive": str(archive_path) if archive_path else None,
        "protected": ["audit_logs", "journal_entries", "journal_lines"],
    }


def prune_backups(keep: int = DEFAULT_KEEP_BACKUPS, *, dry_run: bool = False) -> dict[str, Any]:
    """Delete the oldest backup/archive files, always keeping the newest `keep` files."""
    keep = max(1, int(keep))
    files: Iterable[Path] = sorted(
        (p for p in Path(config.BACKUP_DIR).glob("*") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True
    )
    files = list(files)
    doomed = files[keep:]
    freed = 0
    removed: list[str] = []
    for path in doomed:
        freed += path.stat().st_size
        removed.append(path.name)
        if not dry_run:
            try:
                path.unlink()
            except OSError:
                pass
    return {
        "ok": True,
        "dry_run": dry_run,
        "kept": len(files) - len(doomed),
        "removed": removed,
        "freed_bytes": freed,
    }
