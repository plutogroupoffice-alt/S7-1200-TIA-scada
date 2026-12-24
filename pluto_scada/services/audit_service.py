"""Immutable, tamper-evident audit trail.

Every audit row is chained to the one before it:

    entry_hash = SHA256(prev_hash | username | role | action | entity | old | new | source | time)

so a modified, inserted or removed row breaks the chain and is reported by
`verify_chain()`. Rows are also protected at the database level by SQLite triggers
(see db/engine.py) that reject every UPDATE and DELETE on the audit and journal tables.
Corrections therefore never rewrite history — they append a new reversing row.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.db.models import AuditLog
from pluto_scada.timeutil import local_now

GENESIS_HASH = "0" * 64


def _serialize(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, (dict, list)):
        # Decimal is the money type; str() keeps the trail JSON-safe and exact.
        return json.dumps(val, ensure_ascii=False, default=str)
    return str(val)


def _stamp(created_at) -> str:
    try:
        return created_at.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(created_at)


def compute_hash(
    *,
    prev_hash: str,
    username: str,
    user_role: str | None,
    action: str,
    entity_type: str,
    entity_id: str | None,
    old_value: str | None,
    new_value: str | None,
    source: str,
    created_at,
) -> str:
    payload = "|".join(
        [
            prev_hash or GENESIS_HASH,
            username or "",
            user_role or "",
            action or "",
            entity_type or "",
            entity_id or "",
            old_value or "",
            new_value or "",
            source or "",
            _stamp(created_at),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def log_audit(
    session: Session,
    *,
    username: str,
    user_role: str | None,
    action: str,
    entity_type: str,
    entity_id: str | int | None = None,
    old_value: Any = None,
    new_value: Any = None,
    source: str = "WEB_UI",
) -> AuditLog:
    # Earlier rows of the same transaction must be visible so the chain never forks.
    session.flush()
    prev_hash = session.execute(
        select(AuditLog.entry_hash).order_by(AuditLog.id.desc()).limit(1)
    ).scalar() or GENESIS_HASH

    created_at = local_now()
    entry = AuditLog(
        username=username or "system",
        user_role=user_role,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        old_value=_serialize(old_value),
        new_value=_serialize(new_value),
        source=source,
        created_at=created_at,
        prev_hash=prev_hash,
    )
    entry.entry_hash = compute_hash(
        prev_hash=prev_hash,
        username=entry.username,
        user_role=entry.user_role,
        action=entry.action,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        old_value=entry.old_value,
        new_value=entry.new_value,
        source=entry.source,
        created_at=created_at,
    )
    session.add(entry)
    return entry


def verify_chain(session: Session, limit: Optional[int] = None) -> dict[str, Any]:
    """Recompute the whole chain (or its last `limit` rows) and report the first break.

    Detects: edited rows (hash mismatch), inserted rows (broken link), removed rows in the
    middle (id gap + broken link). A tail deletion is caught by comparing `rows` with the
    row count of the last verified backup.
    """
    rows = session.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    if limit and limit > 0:
        rows = rows[-limit:]

    expected_prev = rows[0].prev_hash if rows else GENESIS_HASH
    if not rows:
        return {"valid": True, "checked": 0, "broken_at": None, "reason_ar": "لا توجد قيود مراجعة بعد", "last_hash": GENESIS_HASH}

    previous_id = None
    last_hash = GENESIS_HASH
    checked = 0
    for row in rows:
        if previous_id is not None and row.id != previous_id + 1:
            return {
                "valid": False,
                "checked": checked,
                "broken_at": row.id,
                "reason_ar": f"فجوة في الترقيم بين القيد {previous_id} والقيد {row.id} — صفوف محذوفة",
                "last_hash": last_hash,
            }
        if (row.prev_hash or GENESIS_HASH) != last_hash and checked > 0:
            return {
                "valid": False,
                "checked": checked,
                "broken_at": row.id,
                "reason_ar": f"انقطاع سلسلة التجزئة عند القيد {row.id} — الصف السابق عُدِّل أو حُذف",
                "last_hash": last_hash,
            }
        recomputed = compute_hash(
            prev_hash=row.prev_hash or expected_prev,
            username=row.username,
            user_role=row.user_role,
            action=row.action,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            old_value=row.old_value,
            new_value=row.new_value,
            source=row.source,
            created_at=row.created_at,
        )
        if row.entry_hash and recomputed != row.entry_hash:
            return {
                "valid": False,
                "checked": checked,
                "broken_at": row.id,
                "reason_ar": f"محتوى القيد {row.id} تغيّر بعد كتابته — تجزئة غير مطابقة",
                "last_hash": last_hash,
            }
        last_hash = row.entry_hash or recomputed
        previous_id = row.id
        checked += 1

    return {
        "valid": True,
        "checked": checked,
        "broken_at": None,
        "reason_ar": "سلسلة سجل المراجعة سليمة ومتصلة بالكامل",
        "last_hash": last_hash,
    }
