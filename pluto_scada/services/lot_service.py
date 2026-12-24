"""Lot traceability (FEFO) and expiry control for raw materials.

Feed premixes, oils and vitamins degrade. Until now a receipt disappeared into an
aggregate kilogram balance, so nobody could answer three questions an auditor, a customer
or a recall will always ask:

1. *Which delivery* is this bag from?  → every receipt is now a **lot**.
2. *When does it expire*?              → the lot carries a shelf life and an expiry date.
3. *Was anything expired consumed?*    → consumption is FEFO and refuses dead lots.

FEFO = First-Expired, First-Out. Consuming strictly by expiry (not by arrival) is what
keeps an old pallet from sitting behind a new one until it rots.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import Material, MaterialLot, RawMaterialReceipt, StockReservation
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_now

_logger = logging.getLogger("pluto.lots")

STATUS_AR = {
    "ACTIVE": "سليم",
    "QUARANTINE": "محجوز للفحص",
    "EXPIRED": "منتهي الصلاحية",
    "EXHAUSTED": "مستهلك بالكامل",
}


def _today() -> str:
    return local_now().strftime("%Y-%m-%d")


def create_lot_for_receipt(
    session: Session,
    *,
    receipt: RawMaterialReceipt,
    material: Material,
    username: str = "warehouse",
) -> Optional[MaterialLot]:
    """Create the lot for a goods receipt, with its expiry derived from the shelf life."""
    shelf = int(material.shelf_life_days or 0)
    expiry: Optional[str] = None
    if shelf > 0:
        expiry = (receipt.received_at + timedelta(days=shelf)).strftime("%Y-%m-%d")
    lot = MaterialLot(
        lot_number=next_serial_code(session, MaterialLot, "lot_number", "LOT", width=5, with_year=True),
        material_id=material.id,
        supplier_id=receipt.supplier_id,
        receipt_id=receipt.id,
        received_qty_kg=round(float(receipt.net_weight_kg), 3),
        remaining_qty_kg=round(float(receipt.net_weight_kg), 3),
        unit_cost_per_kg=float(receipt.unit_price_per_kg or 0.0),
        production_date=str(receipt.received_at)[:10],
        expiry_date=expiry,
        storage_location=receipt.warehouse_location,
        status="ACTIVE",
        created_by=username,
    )
    session.add(lot)
    session.flush()
    return lot


def refresh_expired(session: Session) -> int:
    """Flag lots whose expiry has passed. Idempotent; runs before every report."""
    today = _today()
    lots = session.scalars(
        select(MaterialLot).where(
            MaterialLot.expiry_date.isnot(None),
            MaterialLot.expiry_date < today,
            MaterialLot.status == "ACTIVE",
            MaterialLot.remaining_qty_kg > 0,
        )
    ).all()
    for lot in lots:
        lot.status = "EXPIRED"
    if lots:
        session.flush()
    return len(lots)


def consume_lots_fefo(
    session: Session,
    *,
    material_id: int,
    qty_kg: float,
    warehouse_location: Optional[str] = None,
    allow_expired: bool = False,
) -> dict[str, Any]:
    """Consume ``qty_kg`` of a material from the soonest-expiring usable lots.

    Returns the per-lot breakdown plus any shortfall. A shortfall is **not** an error here:
    the stock balance already went negative elsewhere and is flagged separately — but the
    caller learns exactly how many kilograms had no lot behind them.
    """
    need = round(float(qty_kg or 0.0), 3)
    if need <= 0:
        return {"consumed": [], "shortfall_kg": 0.0, "consumed_kg": 0.0}

    refresh_expired(session)
    q = select(MaterialLot).where(
        MaterialLot.material_id == material_id,
        MaterialLot.remaining_qty_kg > 0,
    )
    if warehouse_location:
        q = q.where(MaterialLot.storage_location == warehouse_location)
    if not allow_expired:
        q = q.where(MaterialLot.status == "ACTIVE")
    lots = session.scalars(
        q.order_by(
            MaterialLot.expiry_date.is_(None),
            MaterialLot.expiry_date,
            MaterialLot.received_qty_kg.desc(),
            MaterialLot.id,
        )
    ).all()

    consumed: list[dict[str, Any]] = []
    remaining_need = need
    for lot in lots:
        if remaining_need <= 0:
            break
        take = min(remaining_need, float(lot.remaining_qty_kg))
        take = round(take, 3)
        if take <= 0:
            continue
        lot.remaining_qty_kg = round(lot.remaining_qty_kg - take, 3)
        if lot.remaining_qty_kg <= 0:
            lot.status = "EXHAUSTED"
        consumed.append(
            {
                "lot_number": lot.lot_number,
                "qty_kg": take,
                "expiry_date": lot.expiry_date,
                "unit_cost": lot.unit_cost_per_kg,
            }
        )
        remaining_need = round(remaining_need - take, 3)

    session.flush()
    return {
        "consumed": consumed,
        "consumed_kg": round(need - remaining_need, 3),
        "shortfall_kg": round(max(0.0, remaining_need), 3),
    }


def lot_status(session: Session, *, material_id: Optional[int] = None, status: Optional[str] = None, limit: int = 300):
    refresh_expired(session)
    q = select(MaterialLot).order_by(
        MaterialLot.expiry_date.is_(None), MaterialLot.expiry_date, MaterialLot.id.desc()
    )
    if material_id:
        q = q.where(MaterialLot.material_id == material_id)
    if status:
        q = q.where(MaterialLot.status == status.upper())
    rows = session.scalars(q.limit(max(1, min(1000, limit)))).all()
    return [
        {
            "id": r.id,
            "lot_number": r.lot_number,
            "material_id": r.material_id,
            "material": r.material.name if r.material else "",
            "supplier": r.supplier.name if r.supplier else "",
            "received_qty_kg": r.received_qty_kg,
            "remaining_qty_kg": r.remaining_qty_kg,
            "unit_cost_per_kg": r.unit_cost_per_kg,
            "production_date": r.production_date,
            "expiry_date": r.expiry_date,
            "days_to_expiry": _days_to(r.expiry_date),
            "storage_location": r.storage_location,
            "status": r.status,
            "status_ar": STATUS_AR.get(r.status, r.status),
            "created_at": r.created_at.strftime("%Y-%m-%d %H:%M"),
        }
        for r in rows
    ]


def expiry_report(session: Session, *, within_days: int = 30) -> dict[str, Any]:
    """What expires soon, what has already expired, and how much money is at risk."""
    refresh_expired(session)
    limit_date = (local_now() + timedelta(days=int(within_days))).strftime("%Y-%m-%d")
    rows = session.scalars(
        select(MaterialLot).where(
            MaterialLot.remaining_qty_kg > 0,
            MaterialLot.status.in_(("ACTIVE", "EXPIRED", "QUARANTINE")),
        )
    ).all()
    expiring = [
        r
        for r in rows
        if r.expiry_date and r.status == "ACTIVE" and _today() <= r.expiry_date <= limit_date
    ]
    expired = [r for r in rows if r.expiry_date and r.expiry_date < _today()]
    quarantined = [r for r in rows if r.status == "QUARANTINE"]

    def _value(items) -> float:
        return round(sum(float(r.remaining_qty_kg) * float(r.unit_cost_per_kg or 0.0) for r in items), 2)

    def _row(r: MaterialLot) -> dict[str, Any]:
        return {
            "id": r.id,
            "lot_number": r.lot_number,
            "material": r.material.name if r.material else "",
            "remaining_qty_kg": round(float(r.remaining_qty_kg), 3),
            "expiry_date": r.expiry_date,
            "days_to_expiry": _days_to(r.expiry_date),
            "value": round(float(r.remaining_qty_kg) * float(r.unit_cost_per_kg or 0.0), 2),
            "status": r.status,
            "status_ar": STATUS_AR.get(r.status, r.status),
        }

    return {
        "within_days": int(within_days),
        "expiring_soon": [_row(r) for r in sorted(expiring, key=lambda x: x.expiry_date or "")],
        "expired": [_row(r) for r in sorted(expired, key=lambda x: x.expiry_date or "")],
        "quarantined": [_row(r) for r in quarantined],
        "expiring_value": _value(expiring),
        "expired_value": _value(expired),
        "quarantined_value": _value(quarantined),
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def set_lot_status(
    session: Session,
    *,
    lot_id: int,
    status: str,
    reason: str = "",
    username: str = "quality",
    user_role: str = "admin",
) -> MaterialLot:
    """Quality hold / release. A quarantined lot is excluded from FEFO consumption."""
    status = (status or "").upper()
    if status not in ("ACTIVE", "QUARANTINE"):
        raise ValueError("الحالة المسموحة: ACTIVE أو QUARANTINE")
    lot = session.get(MaterialLot, lot_id)
    if lot is None:
        raise ValueError("اللوط غير موجود")
    if lot.status in ("EXPIRED", "EXHAUSTED"):
        raise ValueError(f"لا يمكن تعديل لوط حالته {STATUS_AR.get(lot.status, lot.status)}")
    old = lot.status
    lot.status = status
    if reason:
        lot.notes = f"{(lot.notes or '')} | {_today()} {reason}".strip(" |")[:500]
    session.flush()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="MATERIAL_LOT_STATUS",
        entity_type="MaterialLot",
        entity_id=lot.lot_number,
        old_value=old,
        new_value={"status": status, "reason": reason},
    )
    return lot


def _days_to(expiry: Optional[str]) -> Optional[int]:
    if not expiry:
        return None
    try:
        target = datetime.strptime(expiry[:10], "%Y-%m-%d")
        return (target - datetime.strptime(_today(), "%Y-%m-%d")).days
    except ValueError:
        return None
