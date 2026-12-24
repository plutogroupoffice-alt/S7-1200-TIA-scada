"""Idempotent financial POSTs.

A double click on «إصدار الفاتورة» must not create two invoices, and a retried payment
must not collect twice. The client sends an ``Idempotency-Key`` header; the first
successful response is remembered and replayed verbatim for the same key.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.db.models import IdempotencyKey


def get_cached_response(session: Session, scope: str, key: str) -> Optional[dict[str, Any]]:
    if not key:
        return None
    row = session.scalar(
        select(IdempotencyKey).where(IdempotencyKey.scope == scope, IdempotencyKey.key == str(key)[:120])
    )
    if row is None:
        return None
    try:
        return json.loads(row.response_json)
    except json.JSONDecodeError:
        return None


def store_response(session: Session, scope: str, key: str, payload: dict[str, Any]) -> None:
    if not key:
        return
    session.add(
        IdempotencyKey(
            scope=scope,
            key=str(key)[:120],
            response_json=json.dumps(payload, ensure_ascii=False, default=str),
        )
    )
    session.flush()
