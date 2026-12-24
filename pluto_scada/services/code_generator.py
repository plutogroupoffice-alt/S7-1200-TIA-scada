"""Automatic, professional, collision-free document numbering.

Every business object in the plant gets its identifier from here — nobody types a code
by hand (not even the admin), so a code is always unique and always traceable:

    MAT-0001      خامة
    RCP-0001      تركيبة
    CUS-0001      عميل
    SUP-0001      مورد
    WO-2026-0001  أمر تشغيل (سنوي)
    SP-0001       قطعة غيار
    MNT-00001     سجل صيانة
    INV-2026-00001 / RET-2026-00001 / PO-…  (فواتير ومرتجعات ومشتريات)

The generator reads the highest existing serial for the same prefix and continues from it,
so deleting the newest record never causes a duplicate (we always look at the maximum).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import local_now


def _now() -> datetime:
    """Plant-local time: a year prefix must change at the plant's New Year, not UTC's."""
    return local_now()


def next_serial_code(
    session: Session,
    model,
    column_name: str,
    prefix: str,
    *,
    width: int = 4,
    with_year: bool = False,
    separator: str = "-",
) -> str:
    """Return the next unused code such as ``RCP-0007`` or ``WO-2026-0003``."""
    # Rows created earlier in the same transaction must be visible: without this flush two
    # documents generated in one loop both get the same number and the second insert fails.
    session.flush()
    year = _now().strftime("%Y")
    stem = f"{prefix}{separator}{year}{separator}" if with_year else f"{prefix}{separator}"
    col = getattr(model, column_name)

    pattern = re.compile(rf"^{re.escape(stem)}(\d+)$")
    highest = 0
    for code in session.scalars(select(col).where(col.like(f"{stem}%"))).all():
        if not code:
            continue
        m = pattern.match(str(code))
        if m:
            highest = max(highest, int(m.group(1)))
    return f"{stem}{highest + 1:0{width}d}"


def ensure_unique_code(
    session: Session,
    model,
    column_name: str,
    requested: str | None,
    prefix: str,
    *,
    width: int = 4,
    with_year: bool = False,
) -> str:
    """Keep an explicitly requested code when it is still free, otherwise allocate one.

    Used for legacy imports and for the «كود» that already exists on seeds — new records
    created through the API never pass a code at all.
    """
    col = getattr(model, column_name)
    if requested:
        candidate = str(requested).strip().upper()
        if candidate and not session.scalar(select(col).where(col == candidate)):
            return candidate
    return next_serial_code(
        session, model, column_name, prefix, width=width, with_year=with_year
    )
