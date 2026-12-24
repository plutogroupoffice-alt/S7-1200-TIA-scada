"""MRP: what the open orders will eat, what is already promised, and what must be bought.

A feed mill plans several customer orders at once, and every one of them quietly assumes the
same silos. Two approved orders of 40 tonnes each look perfectly fine on paper while the
plant only owns 50 tonnes of maize — the shortage only appears at the mixer, mid-shift.

This module answers three questions in order:

1. **Explosion** — for each work order, how many kilograms of each material does its own
   recipe version actually require?
2. **Reservation** — how much of that is *promised* to this order, so no other order can
   plan with it? (``stock_reservations``)
3. **Net requirement** — on-hand − reserved − incoming purchase orders + safety stock, per
   material, with a purchase suggestion the buyer can act on today.
"""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    Material,
    PurchaseOrder,
    PurchaseOrderItem,
    RawMaterialReceipt,
    RawMaterialStock,
    RecipeItem,
    StockReservation,
    Supplier,
    WorkOrder,
)
from pluto_scada.services import money as money_utils
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_now

OPEN_WO_STATUSES = ("APPROVED", "WAITING", "RUNNING", "PAUSED")
STATUS_AR = {
    "DRAFT": "مسودة",
    "APPROVED": "معتمد",
    "WAITING": "في الانتظار",
    "RUNNING": "قيد التنفيذ",
    "PAUSED": "متوقف مؤقتاً",
    "COMPLETED": "مكتمل",
    "CANCELLED": "ملغى",
}


# --------------------------------------------------------------------------- #
# Explosion
# --------------------------------------------------------------------------- #
def work_order_requirements(session: Session, wo: WorkOrder) -> list[dict[str, Any]]:
    """Kilograms per material for one work order, from its own frozen recipe version."""
    items = session.scalars(
        select(RecipeItem).where(RecipeItem.recipe_version_id == wo.recipe_version_id)
    ).all()
    remaining_batches = max(0, int(wo.planned_batches or 0) - int(wo.completed_batches or 0))
    rows: list[dict[str, Any]] = []
    for item in items:
        material = session.get(Material, item.material_id)
        if material is None:
            continue
        per_batch = round(float(item.target_qty_per_batch_kg or 0.0), 3)
        if per_batch <= 0:
            per_batch = round(float(wo.batch_size_kg or 0.0) * float(item.percentage or 0.0) / 100.0, 3)
        required_total = round(per_batch * remaining_batches, 3)
        reserved = float(
            session.scalar(
                select(func.coalesce(func.sum(StockReservation.qty_kg), 0.0)).where(
                    StockReservation.work_order_id == wo.id,
                    StockReservation.material_id == material.id,
                    StockReservation.status == "ACTIVE",
                )
            )
            or 0.0
        )
        rows.append(
            {
                "material_id": material.id,
                "material": material.name,
                "unit": material.unit,
                "percentage": item.percentage,
                "per_batch_kg": per_batch,
                "remaining_batches": remaining_batches,
                "required_kg": required_total,
                "reserved_kg": round(reserved, 3),
                "uncovered_kg": round(max(0.0, required_total - reserved), 3),
            }
        )
    return rows


def _on_hand(session: Session, material_id: int) -> float:
    total = session.scalar(
        select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
            RawMaterialStock.material_id == material_id,
            RawMaterialStock.is_simulated.is_(False),
        )
    )
    return round(float(total or 0.0), 3)


def _reserved(session: Session, material_id: int) -> float:
    total = session.scalar(
        select(func.coalesce(func.sum(StockReservation.qty_kg), 0.0)).where(
            StockReservation.material_id == material_id,
            StockReservation.status == "ACTIVE",
        )
    )
    return round(float(total or 0.0), 3)


def _incoming(session: Session, material_id: int) -> float:
    """Quantity still expected on approved purchase orders."""
    rows = session.execute(
        select(PurchaseOrderItem.qty_kg, PurchaseOrderItem.received_qty_kg)
        .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderItem.po_id)
        .where(
            PurchaseOrderItem.material_id == material_id,
            PurchaseOrder.status.in_(("APPROVED", "PARTIALLY_RECEIVED")),
        )
    ).all()
    return round(sum(max(0.0, float(q) - float(r)) for q, r in rows), 3)


def _last_supplier(session: Session, material: Material) -> Optional[dict[str, Any]]:
    if material.supplier_id:
        sup = session.get(Supplier, material.supplier_id)
        if sup is not None:
            return {"id": sup.id, "name": sup.name}
    row = session.execute(
        select(Supplier.id, Supplier.name)
        .join(RawMaterialReceipt, RawMaterialReceipt.supplier_id == Supplier.id)
        .where(
            RawMaterialReceipt.material_id == material.id,
            RawMaterialReceipt.status != "REVERSED",
            RawMaterialReceipt.is_simulated.is_(False),
        )
        .order_by(RawMaterialReceipt.id.desc())
        .limit(1)
    ).first()
    return {"id": row[0], "name": row[1]} if row else None


# --------------------------------------------------------------------------- #
# Reservations
# --------------------------------------------------------------------------- #
def reserve_for_work_order(
    session: Session,
    *,
    work_order_id: int,
    username: str = "planner",
    user_role: str = "manager",
    allow_partial: bool = True,
) -> dict[str, Any]:
    """Promises available stock to one order. Idempotent: existing reservations are reused."""
    wo = session.get(WorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر التشغيل غير موجود")
    if wo.status not in OPEN_WO_STATUSES:
        raise ValueError(
            f"لا يمكن حجز خامات لأمر حالته {STATUS_AR.get(wo.status, wo.status)} — يجب أن يكون معتمداً على الأقل"
        )

    requirements = work_order_requirements(session, wo)
    rows: list[dict[str, Any]] = []
    created_total = 0.0
    shortages: list[str] = []

    for req in requirements:
        need = round(req["uncovered_kg"], 3)
        if need <= 0:
            rows.append({**req, "reserved_now_kg": 0.0, "status_ar": "مُغطّى بالكامل"})
            continue
        # Available = physical stock − everything already promised to other orders
        # (this order's own reservations are excluded from the deduction).
        other_reserved = round(
            float(
                session.scalar(
                    select(func.coalesce(func.sum(StockReservation.qty_kg), 0.0)).where(
                        StockReservation.material_id == req["material_id"],
                        StockReservation.status == "ACTIVE",
                        StockReservation.work_order_id != wo.id,
                    )
                )
                or 0.0
            ),
            3,
        )
        available = round(_on_hand(session, req["material_id"]) - other_reserved, 3)
        take = round(min(need, max(0.0, available)), 3)
        if take < need:
            shortages.append(
                f"{req['material']}: مطلوب {need:,.3f} كجم — متاح {max(0.0, available):,.3f} كجم "
                f"(عجز {need - take:,.3f} كجم)"
            )
        if take > 0:
            session.add(
                StockReservation(
                    reservation_number=next_serial_code(
                        session, StockReservation, "reservation_number", "RSV", width=5, with_year=True
                    ),
                    material_id=req["material_id"],
                    work_order_id=wo.id,
                    qty_kg=take,
                    status="ACTIVE",
                    note=f"حجز تلقائي لأمر {wo.order_number}",
                    created_by=username,
                )
            )
            session.flush()
            created_total = round(created_total + take, 3)
        rows.append({**req, "reserved_now_kg": take, "status_ar": "محجوز" if take else "لا يوجد رصيد"})

    if shortages and not allow_partial and created_total > 0:
        raise ValueError("نقص في الخامات: " + " · ".join(shortages))

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="RESERVE_STOCK",
        entity_type="WorkOrder",
        entity_id=wo.order_number,
        new_value={"reserved_kg": created_total, "shortages": shortages},
    )
    return {
        "work_order": wo.order_number,
        "reserved_kg": created_total,
        "rows": rows,
        "shortages": shortages,
        "complete": not shortages,
        "message_ar": (
            f"حُجز {created_total:,.3f} كجم لأمر {wo.order_number}"
            if not shortages
            else f"حُجز {created_total:,.3f} كجم — يوجد نقص في {len(shortages)} خامة"
        ),
    }


def release_work_order_reservations(
    session: Session,
    *,
    work_order_id: int,
    reason: str = "",
    username: str = "planner",
    user_role: str = "manager",
) -> dict[str, Any]:
    wo = session.get(WorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر التشغيل غير موجود")
    rows = session.scalars(
        select(StockReservation).where(
            StockReservation.work_order_id == wo.id, StockReservation.status == "ACTIVE"
        )
    ).all()
    total = 0.0
    for row in rows:
        total = round(total + float(row.qty_kg), 3)
        row.status = "RELEASED"
        row.released_at = local_now()
        if reason:
            row.note = f"{(row.note or '')} | إفراج: {reason}".strip(" |")[:255]
    session.flush()
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="RELEASE_STOCK_RESERVATION",
        entity_type="WorkOrder",
        entity_id=wo.order_number,
        new_value={"released_kg": total, "reason": reason},
    )
    return {
        "work_order": wo.order_number,
        "released_kg": total,
        "count": len(rows),
        "message_ar": f"أُفرج عن {total:,.3f} كجم ({len(rows)} حجز)",
    }


def consume_reservations_for_completed_batch(session: Session, batch) -> int:
    """A completed batch turns its order's reservations into consumed material."""
    if not getattr(batch, "work_order_id", None):
        return 0
    conditions = [
        StockReservation.work_order_id == batch.work_order_id,
        StockReservation.status == "ACTIVE",
    ]
    if batch.recipe_version_id:
        conditions.append(
            StockReservation.material_id.in_(
                select(RecipeItem.material_id).where(RecipeItem.recipe_version_id == batch.recipe_version_id)
            )
        )
    rows = session.scalars(select(StockReservation).where(*conditions)).all()
    for row in rows:
        row.status = "CONSUMED"
    if rows:
        session.flush()
    return len(rows)


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #
def mrp_plan(session: Session, *, horizon_days: int = 30) -> dict[str, Any]:
    """Net requirement per material across every open work order."""
    orders = session.scalars(select(WorkOrder).where(WorkOrder.status.in_(OPEN_WO_STATUSES))).all()
    demand: dict[int, dict[str, Any]] = {}
    for wo in orders:
        for req in work_order_requirements(session, wo):
            slot = demand.setdefault(
                req["material_id"], {"material_id": req["material_id"], "required_kg": 0.0, "orders": []}
            )
            slot["required_kg"] = round(slot["required_kg"] + req["required_kg"], 3)
            if req["required_kg"] > 0:
                slot["orders"].append(f"{wo.order_number} ({req['required_kg']:,.3f} كجم)")

    # Materials below their minimum stock matter even when no order needs them today.
    for material in session.scalars(select(Material).where(Material.is_active.is_(True))).all():
        if material.min_stock_kg and material.id not in demand:
            if _on_hand(session, material.id) < float(material.min_stock_kg):
                demand.setdefault(
                    material.id,
                    {"material_id": material.id, "required_kg": 0.0, "orders": ["حد أدنى للمخزون"]},
                )

    rows: list[dict[str, Any]] = []
    total_purchase = 0.0
    for material_id, slot in demand.items():
        material = session.get(Material, material_id)
        if material is None:
            continue
        on_hand = _on_hand(session, material_id)
        reserved = _reserved(session, material_id)
        incoming = _incoming(session, material_id)
        safety = float(material.min_stock_kg or 0.0)
        available = round(on_hand - reserved, 3)
        net_required = round(slot["required_kg"] + safety - available - incoming, 3)
        net_required = max(0.0, net_required)
        unit_price = float(material.avg_cost_per_kg or 0.0)
        if unit_price <= 0:
            last = session.scalar(
                select(RawMaterialReceipt.unit_price_per_kg)
                .where(
                    RawMaterialReceipt.material_id == material_id,
                    RawMaterialReceipt.status != "REVERSED",
                )
                .order_by(RawMaterialReceipt.id.desc())
                .limit(1)
            )
            unit_price = float(last or 0.0)
        value = money_utils.mul(net_required, unit_price)
        total_purchase = money_utils.money(money_utils.dec(total_purchase) + money_utils.dec(value))
        shortage = round(max(0.0, slot["required_kg"] - available), 3)
        rows.append(
            {
                "material_id": material_id,
                "material": material.name,
                "code": material.code,
                "unit": material.unit,
                "on_hand_kg": on_hand,
                "reserved_kg": reserved,
                "available_kg": available,
                "incoming_kg": incoming,
                "safety_stock_kg": safety,
                "required_kg": slot["required_kg"],
                "net_required_kg": net_required,
                "shortage_kg": shortage,
                "unit_price": round(unit_price, 4),
                "purchase_value": value,
                "supplier": _last_supplier(session, material),
                "orders": slot["orders"],
                "status": "SHORTAGE" if shortage > 0 else ("BUY" if net_required > 0 else "COVERED"),
            }
        )

    rows.sort(key=lambda r: (-r["shortage_kg"], -r["net_required_kg"]))
    shortages = [r for r in rows if r["shortage_kg"] > 0]
    return {
        "horizon_days": int(horizon_days),
        "open_orders": [
            {
                "id": wo.id,
                "order_number": wo.order_number,
                "status": wo.status,
                "status_ar": STATUS_AR.get(wo.status, wo.status),
                "required_kg": wo.total_required_kg,
                "remaining_batches": max(0, int(wo.planned_batches) - int(wo.completed_batches)),
            }
            for wo in orders
        ],
        "open_orders_count": len(orders),
        "rows": rows,
        "shortage_count": len(shortages),
        "shortage_kg": round(sum(r["shortage_kg"] for r in shortages), 3),
        "purchase_value": total_purchase,
        "suggestions": [
            {
                "supplier": r["supplier"]["name"] if r["supplier"] else "—",
                "material": r["material"],
                "qty_kg": r["net_required_kg"],
                "unit_price": r["unit_price"],
                "value": r["purchase_value"],
            }
            for r in rows
            if r["net_required_kg"] > 0
        ],
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def reservations_overview(session: Session) -> dict[str, Any]:
    rows = session.scalars(
        select(StockReservation).where(StockReservation.status == "ACTIVE").order_by(StockReservation.id.desc())
    ).all()
    orders = {wo.id: wo for wo in session.scalars(select(WorkOrder)).all()}
    return {
        "count": len(rows),
        "total_kg": round(sum(float(r.qty_kg) for r in rows), 3),
        "rows": [
            {
                "id": r.id,
                "reservation_number": r.reservation_number,
                "material": r.material.name if r.material else "",
                "qty_kg": r.qty_kg,
                "work_order": orders[r.work_order_id].order_number if r.work_order_id in orders else "—",
                "created_by": r.created_by,
                "created_at": r.created_at.strftime("%Y-%m-%d %H:%M"),
            }
            for r in rows
        ],
    }
