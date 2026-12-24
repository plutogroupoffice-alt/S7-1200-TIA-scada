"""Fiscal period control: monthly lock/unlock of the general ledger.

A closed period accepts no new journal entry, so a month that has been reported to the
owner or to the tax authority can never change afterwards. Closing requires a balanced
trial balance; reopening is a privileged, audited action.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.db.models import FiscalPeriod, JournalEntry
from pluto_scada.timeutil import local_now, local_today


class PeriodClosedError(ValueError):
    """Raised when a posting targets a closed fiscal period."""

    def __init__(self, year: int, month: int):
        self.year = year
        self.month = month
        super().__init__(f"الفترة المالية {year}-{month:02d} مقفلة — لا يمكن الترحيل فيها")


def _to_year_month(value: Any) -> tuple[int, int]:
    if isinstance(value, (date, datetime)):
        return value.year, value.month
    if isinstance(value, str) and value.strip():
        cleaned = value.strip()[:10]
        try:
            d = datetime.strptime(cleaned.replace("/", "-"), "%Y-%m-%d").date()
            return d.year, d.month
        except ValueError:
            pass
        parts = cleaned.split("-")
        if len(parts) >= 2 and ''.join(parts[:2]).isdigit():
            return int(parts[0]), int(parts[1])
    today = date.fromisoformat(local_today())
    return today.year, today.month


def ensure_period(session: Session, year: int, month: int) -> FiscalPeriod:
    period = session.scalar(select(FiscalPeriod).where(FiscalPeriod.year == year, FiscalPeriod.month == month))
    if period is None:
        period = FiscalPeriod(year=year, month=month, status="OPEN")
        session.add(period)
        session.flush()
    return period


def get_period(session: Session, value: Any) -> Optional[FiscalPeriod]:
    year, month = _to_year_month(value)
    return session.scalar(select(FiscalPeriod).where(FiscalPeriod.year == year, FiscalPeriod.month == month))


def is_closed(session: Session, value: Any) -> bool:
    period = get_period(session, value)
    return bool(period and period.status == "CLOSED")


def assert_open_http(session: Session, value: Any) -> None:
    """Endpoint-level guard: refuse a document dated inside a closed month."""
    year, month = _to_year_month(value)
    if is_closed(session, value):
        raise HTTPException(
            status_code=400,
            detail=f"الفترة المالية {year}-{month:02d} مقفلة محاسبياً — اختر تاريخاً داخل فترة مفتوحة أو اطلب من مدير النظام فتحها",
        )


def seed_recent_periods(session: Session, months: int = 13) -> int:
    """Make sure the current month and the previous `months` exist as OPEN periods."""
    today = date.fromisoformat(local_today())
    created = 0
    year, month = today.year, today.month
    for _ in range(months):
        if session.scalar(select(FiscalPeriod).where(FiscalPeriod.year == year, FiscalPeriod.month == month)) is None:
            session.add(FiscalPeriod(year=year, month=month, status="OPEN"))
            created += 1
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    session.flush()
    return created


def list_periods(session: Session, limit: int = 24) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(FiscalPeriod).order_by(FiscalPeriod.year.desc(), FiscalPeriod.month.desc()).limit(max(1, min(120, limit)))
    ).all()
    today = date.fromisoformat(local_today())
    out: list[dict[str, Any]] = []
    for p in rows:
        entries = session.scalar(
            select(JournalEntry.id).where(
                JournalEntry.entry_date >= f"{p.year:04d}-{p.month:02d}-01",
                JournalEntry.entry_date <= f"{p.year:04d}-{p.month:02d}-31",
            ).limit(1)
        )
        has_entries = session.scalar(
            select(JournalEntry.id)
            .where(JournalEntry.entry_date.like(f"{p.year:04d}-{p.month:02d}-%"))
            .limit(1)
        )
        out.append(
            {
                "id": p.id,
                "year": p.year,
                "month": p.month,
                "label": f"{p.year}-{p.month:02d}",
                "status": p.status,
                "is_current": (p.year == today.year and p.month == today.month),
                "closed_by": p.closed_by,
                "closed_at": p.closed_at.strftime("%Y-%m-%d %H:%M:%S") if p.closed_at else None,
                "note": p.note,
                "has_entries": bool(has_entries or entries),
            }
        )
    return out


def close_period(session: Session, year: int, month: int, username: str, note: str | None = None) -> FiscalPeriod:
    if not (1 <= month <= 12):
        raise HTTPException(status_code=400, detail="الشهر يجب أن يكون بين 1 و 12")
    period = ensure_period(session, year, month)
    if period.status == "CLOSED":
        raise HTTPException(status_code=400, detail=f"الفترة {year}-{month:02d} مقفلة بالفعل")

    from pluto_scada.services import ledger_service

    balance = ledger_service.trial_balance(
        session, date_from=f"{year:04d}-{month:02d}-01", date_to=f"{year:04d}-{month:02d}-31"
    )
    if not balance["balanced"]:
        raise HTTPException(
            status_code=400,
            detail=f"لا يمكن إقفال فترة ميزانها غير متوازن (فرق {balance['total_debit'] - balance['total_credit']:.2f})",
        )

    period.status = "CLOSED"
    period.closed_by = username
    period.closed_at = local_now()
    period.note = note
    session.flush()
    return period


def reopen_period(session: Session, year: int, month: int, username: str, reason: str | None = None) -> FiscalPeriod:
    period = ensure_period(session, year, month)
    if period.status == "OPEN":
        raise HTTPException(status_code=400, detail=f"الفترة {year}-{month:02d} مفتوحة بالفعل")
    period.status = "OPEN"
    period.reopened_by = username
    period.note = reason or period.note
    session.flush()
    return period
