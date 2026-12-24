"""Plant-local time — one single source of truth for every timestamp.

The controller room, the shift calendar and the accounting day all live on the *plant's*
wall clock, not on UTC. Storing UTC and rendering it as-is made a batch produced at
23:30 in Egypt belong to the previous day and to the wrong shift, and could date an
invoice one day early. Everything that touches a date, a shift window or a document
number therefore goes through this module.

Storage stays naive (SQLite has no time zone type) but the value is now the plant's local
wall-clock time, i.e. exactly what the operator reads on the HMI and what the accountant
expects on the invoice.

Configuration
-------------
``PLUTO_TIMEZONE``   IANA name, default ``Africa/Cairo`` (needs the ``tzdata`` package on
                     Windows images that do not ship a system tz database).
``PLUTO_TZ_OFFSET_HOURS``  fixed offset used only when the IANA database is unavailable.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

TZ_NAME: str = os.environ.get("PLUTO_TIMEZONE", "Africa/Cairo")
_FALLBACK_OFFSET_HOURS: float = float(os.environ.get("PLUTO_TZ_OFFSET_HOURS", "2"))

try:  # pragma: no cover - depends on the host image
    from zoneinfo import ZoneInfo

    _TZ = ZoneInfo(TZ_NAME)
except Exception:  # no tz database available (bare Windows install)
    _TZ = None


def local_now() -> datetime:
    """Current plant wall-clock time as a naive datetime (what we store in SQLite)."""
    if _TZ is not None:
        return datetime.now(_TZ).replace(tzinfo=None)
    return (datetime.now(timezone.utc) + timedelta(hours=_FALLBACK_OFFSET_HOURS)).replace(tzinfo=None)


def local_today() -> str:
    """Today at the plant, ``YYYY-MM-DD`` — the accounting/production day."""
    return local_now().strftime("%Y-%m-%d")


def local_today_date():
    return local_now().date()


def tz_label() -> str:
    """Human readable indicator used by the diagnostics screens and the health endpoint."""
    if _TZ is not None:
        return TZ_NAME
    return f"UTC{_FALLBACK_OFFSET_HOURS:+g} (tzdata unavailable)"


def parse_document_datetime(raw, field_label: str = "التاريخ"):
    """يقرأ تاريخ مستند أدخله المستخدم، ويرفض النص غير الصالح صراحةً.

    يقبل `YYYY-MM-DD` و`YYYY-MM-DD HH:MM` و`YYYY-MM-DD HH:MM:SS` وISO كامل.
    لا يسقط على «الآن» بهدوء: تاريخ خاطئ بصمت أسوأ من رسالة خطأ — وهو نفس القرار
    الذي اتُّخذ في 2.10.6 لتاريخ استلام الشحنات.
    """
    from datetime import datetime as _dt

    text = (raw or "").strip() if isinstance(raw, str) else ""
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return _dt.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return _dt.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field_label} غير صالح: «{raw}» — استخدم YYYY-MM-DD") from exc
