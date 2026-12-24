"""Global session id — one switch that invalidates every issued token.

A stateless signed token cannot be recalled, but the plant still needs a way to say
"everybody logs in again" after a database restore, a bulk password reset or an incident.

Each token carries the *session id* that was current when it was issued. Restoring a
backup (where the same numeric user id may now belong to a different person) or pressing
"reset all sessions" writes a new random id, and every token carrying the old one stops
working immediately — without storing per-token state, and without depending on clock
resolution.
"""

from __future__ import annotations

import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.db.models import SystemSetting

SESSION_ID_KEY = "auth_session_id"


def get_session_id(session: Session, *, create: bool = False) -> str:
    row = session.scalar(select(SystemSetting).where(SystemSetting.key == SESSION_ID_KEY))
    if row is not None and str(row.value or "").strip():
        return str(row.value).strip()
    if not create:
        return "INITIAL"
    new_id = secrets.token_hex(16)
    if row is None:
        session.add(
            SystemSetting(
                key=SESSION_ID_KEY,
                value=new_id,
                description_ar="مُعرّف الجلسة الحالية — أي توكن يحمل مُعرّفاً أقدم يُرفض فوراً",
            )
        )
    else:
        row.value = new_id
    session.flush()
    return new_id


def bump_session_id(session: Session, reason: str = "session reset") -> str:
    """Invalidate every token issued so far; returns the new session id."""
    row = session.scalar(select(SystemSetting).where(SystemSetting.key == SESSION_ID_KEY))
    new_id = secrets.token_hex(16)
    if row is None:
        session.add(
            SystemSetting(
                key=SESSION_ID_KEY,
                value=new_id,
                description_ar=f"مُعرّف الجلسة الحالية ({reason}) — أي توكن يحمل مُعرّفاً أقدم يُرفض فوراً",
            )
        )
    else:
        row.value = new_id
    session.flush()
    return new_id
