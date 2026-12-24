"""
Spare-parts store & maintenance log.

Two things the plant asked for:

1. Spare parts inventory split into electrical / mechanical sections and their
   sub-categories, with every receipt, issue and count adjustment journalled.
2. A maintenance log where the technician adds the parts he actually used.
   Parts taken from our store are deducted; parts supplied by an outside technician
   are recorded with their own price and with zero store balance — the record exists
   (for costing and history) but nothing is added to the store.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import local_now
from pluto_scada.api.deps import AuthContext, get_db, require_perm
from pluto_scada.db.models import MaintenancePart, MaintenanceRecord, SparePart, SparePartCategory, SparePartMovement
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.services.similarity import rank, similarity

router = APIRouter(prefix="/api", tags=["Spare Parts & Maintenance"])


def _next_code(session: Session, prefix: str, model, column) -> str:
    """Sequential, collision-free document number (SP-0018 / MNT-00001)."""
    return next_serial_code(session, model, column.key, prefix, width=5)


class SparePartIn(BaseModel):
    code: Optional[str] = None
    name_ar: str = Field(..., min_length=2, max_length=180)
    category_code: str
    unit: str = "قطعة"
    min_qty: float = 0.0
    unit_price: float = 0.0
    location: Optional[str] = None
    notes: Optional[str] = None


class StockMoveIn(BaseModel):
    qty: float = Field(..., gt=0)
    unit_price: Optional[float] = None
    notes: Optional[str] = None
    reference: Optional[str] = None


class MaintenanceRecordIn(BaseModel):
    equipment_id: Optional[int] = None
    record_type: str = "CORRECTIVE"  # PREVENTIVE | CORRECTIVE | EXTERNAL
    technician_name: Optional[str] = None
    external_company: Optional[str] = None
    work_description: Optional[str] = None
    # 2.10.11 — أمر صيانة **مستند بتاريخ**: الصيانة تمت 2026-09-15 وتُدخَل
    # بعد أسبوع. كان `started_at` يأخذ لحظة الإدخال دائماً، فتقرير الصيانة
    # الشهري ينسب العمل لشهر الإدخال لا لشهر التنفيذ.
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    # أجرة الفني/الورشة — خارج قيمة قطع الغيار، ولو لم تُسجَّل لظهرت الصيانة
    # الخارجية بصفر تكلفة على الورقة والتقارير.
    labor_cost: Optional[float] = None


class SparePartUpdateIn(BaseModel):
    name_ar: Optional[str] = Field(default=None, min_length=2, max_length=180)
    category_code: Optional[str] = None
    unit: Optional[str] = None
    min_qty: Optional[float] = None
    unit_price: Optional[float] = None
    location: Optional[str] = None
    notes: Optional[str] = None


class MaintenanceUpdateIn(BaseModel):
    record_type: Optional[str] = None
    technician_name: Optional[str] = None
    external_company: Optional[str] = None
    work_description: Optional[str] = None


class MaintenancePartIn(BaseModel):
    part_id: Optional[int] = None
    part_name: Optional[str] = None
    category_name_ar: Optional[str] = None
    source: str = "STOCK"  # STOCK | EXTERNAL
    qty: float = Field(..., gt=0)
    unit_price: float = 0.0
    notes: Optional[str] = None


# --------------------------------------------------------------------------- #
# Categories & parts
# --------------------------------------------------------------------------- #
def _post_spare_movement(session, mv, part, *, txn_type: str, username: str) -> None:
    """صرف قطعة غيار = مصروف، وتوريدها = أصل — كل حركة مخزن تُقيَّد في الدفتر فوراً.

    لو كان شهر الحركة مقفلاً مالياً لا نُسقط الحركة المخزنية؛ نتخطى القيد فقط،
    وشاشة المصروفات تعيد ترحيل الحركات غير المُقيَّدة عند فتحها.
    """
    from pluto_scada.services import expense_service as expense_svc
    from pluto_scada.services import period_service

    try:
        if txn_type == "ISSUE":
            expense_svc.post_spare_part_issue(session, mv, username=username, part_name=part.name_ar)
        elif txn_type == "RECEIPT":
            expense_svc.post_spare_part_receipt(session, mv, username=username, part_name=part.name_ar)
        elif txn_type == "RETURN":
            # رجوع قطعة للمخزن يردّ المصروف بقيمتها
            from pluto_scada.services import ledger_service as ledger
            from pluto_scada.services import money as money_utils

            value = money_utils.money(abs(float(mv.qty_change or 0.0)) * float(mv.unit_price or 0.0))
            if value > 0:
                ledger.post_entry(
                    session,
                    entry_date=mv.created_at.strftime("%Y-%m-%d"),
                    description=f"ردّ قطعة غيار للمخزن — {part.name_ar}",
                    lines=[
                        (ledger.SPARE_PARTS_INVENTORY, value, 0.0),
                        (ledger.SPARE_PARTS_EXPENSE, 0.0, value),
                    ],
                    source_type="SPARE_RETURN",
                    source_id=mv.id,
                    reference=f"SPM-{mv.id}",
                    username=username,
                )
    except period_service.PeriodClosedError:
        pass
    except ValueError:
        # القيد غير المتوازن أو حساب مفقود لا يجوز أن يُفقد حركة مخزنية صحيحة
        pass


@router.get("/spare-categories")
def list_spare_categories(
    ctx: AuthContext = Depends(require_perm("spare.parts")), session: Session = Depends(get_db)
):
    cats = session.scalars(
        select(SparePartCategory).where(SparePartCategory.is_active.is_(True)).order_by(SparePartCategory.sort_order)
    ).all()
    return [
        {"id": c.id, "code": c.code, "name_ar": c.name_ar, "section": c.section, "sort_order": c.sort_order}
        for c in cats
    ]


@router.get("/spare-parts")
def list_spare_parts(
    q: Optional[str] = None,
    category: Optional[str] = None,
    low_only: bool = False,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    stmt = select(SparePart).where(SparePart.is_active.is_(True))
    if category:
        stmt = stmt.join(SparePartCategory).where(SparePartCategory.code == category)
    parts = session.scalars(stmt.order_by(SparePart.name_ar)).all()
    rows = [
        {
            "id": p.id,
            "code": p.code,
            "name_ar": p.name_ar,
            "category_code": p.category.code if p.category else "",
            "category_name_ar": p.category.name_ar if p.category else "",
            "section": p.category.section if p.category else "",
            "unit": p.unit,
            "qty": round(p.quantity_on_hand, 3),
            "min_qty": p.min_qty,
            "unit_price": p.unit_price,
            "value": round(p.quantity_on_hand * p.unit_price, 2),
            "location": p.location,
            "notes": p.notes,
            "low": p.quantity_on_hand <= p.min_qty,
        }
        for p in parts
    ]
    if q:
        rows = [{**r, "score": similarity(q, r["name_ar"], r["code"])} for r in rows]
        rows = [r for r in rows if r["score"] > 0.2]
        rows.sort(key=lambda r: r["score"], reverse=True)
    if low_only:
        rows = [r for r in rows if r["low"]]
    return rows


@router.get("/spare-parts/search")
def search_spare_parts(
    q: str,
    limit: int = 10,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    """Closest-match suggestions for the maintenance log (type a few letters, pick one)."""
    parts = session.scalars(select(SparePart).where(SparePart.is_active.is_(True))).all()
    pool = [
        {
            "id": p.id,
            "code": p.code,
            "name_ar": p.name_ar,
            "unit": p.unit,
            "qty": p.quantity_on_hand,
            "unit_price": p.unit_price,
            "category_name_ar": p.category.name_ar if p.category else "",
        }
        for p in parts
    ]
    return rank(q, pool, limit=max(1, min(limit, 25)), min_score=0.28)


@router.post("/spare-parts")
def create_spare_part(
    req: SparePartIn,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    cat = session.scalar(select(SparePartCategory).where(SparePartCategory.code == req.category_code))
    if cat is None:
        raise HTTPException(status_code=400, detail="تصنيف قطعة الغيار غير موجود")
    code = (req.code or _next_code(session, "SP", SparePart, SparePart.code)).strip().upper()
    if session.scalar(select(SparePart.id).where(SparePart.code == code)):
        raise HTTPException(status_code=400, detail="كود القطعة مستخدم بالفعل")
    p = SparePart(
        code=code,
        name_ar=req.name_ar.strip(),
        category_id=cat.id,
        unit=req.unit or "قطعة",
        quantity_on_hand=0.0,
        min_qty=req.min_qty,
        unit_price=req.unit_price,
        location=req.location,
        notes=req.notes,
    )
    session.add(p)
    session.flush()
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CREATE_SPARE_PART",
        entity_type="SparePart",
        entity_id=p.code,
        new_value={"name_ar": p.name_ar, "category": cat.code},
    )
    return {"ok": True, "id": p.id, "code": p.code}


@router.post("/spare-parts/{part_id}/stock")
def move_spare_stock(
    part_id: int,
    req: StockMoveIn,
    txn_type: str = "RECEIPT",
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    p = session.get(SparePart, part_id)
    if p is None:
        raise HTTPException(status_code=404, detail="قطعة الغيار غير موجودة")
    if txn_type not in ("RECEIPT", "RETURN", "ADJUST", "ISSUE"):
        raise HTTPException(status_code=400, detail="نوع الحركة غير صحيح")

    delta = -req.qty if txn_type == "ISSUE" else req.qty
    if txn_type == "ADJUST":
        delta = req.qty - p.quantity_on_hand  # الجرد: الكمية المُدخلة هي الرصيد الفعلي
    new_balance = round(p.quantity_on_hand + delta, 3)
    if new_balance < -0.0001:
        raise HTTPException(
            status_code=400,
            detail=f"الرصيد المتاح من «{p.name_ar}» هو {p.quantity_on_hand:g} {p.unit} — لا يمكن صرف {req.qty:g}",
        )

    # الاستلام هو الحركة الوحيدة التي تُدخل سعراً جديداً (شراء).
    # الصرف/الجرد/المرتجع تُقيَّم بسعر المخزن دائماً — وإلا تغيّر رصيد
    # قطع الغيار الدفتري بمجرد كتابة رقم في خانة السعر.
    if txn_type == "RECEIPT":
        price = req.unit_price if req.unit_price is not None else p.unit_price
    else:
        price = float(p.unit_price or 0.0)
        if req.unit_price is not None and abs(float(req.unit_price) - price) > 0.005:
            log_audit(
                session,
                username=ctx.username,
                user_role=ctx.role_code,
                action="SPARE_MOVE_PRICE_OVERRIDE_IGNORED",
                entity_type="SparePart",
                entity_id=p.code,
                new_value={
                    "txn_type": txn_type,
                    "requested_unit_price": float(req.unit_price),
                    "applied_unit_price": price,
                },
            )
    p.quantity_on_hand = new_balance
    if txn_type == "RECEIPT" and price:
        # weighted average purchase price
        prior_value = (new_balance - req.qty) * p.unit_price
        p.unit_price = round((prior_value + req.qty * price) / max(new_balance, 0.0001), 4)

    mv = SparePartMovement(
        part_id=p.id,
        txn_type=txn_type,
        qty_change=round(delta, 3),
        balance_after=new_balance,
        unit_price=price,
        reference_type=(req.reference or "MANUAL"),
        performed_by=ctx.username,
        notes=req.notes,
    )
    session.add(mv)
    session.flush()
    _post_spare_movement(session, mv, p, txn_type=txn_type, username=ctx.username)
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action=f"SPARE_STOCK_{txn_type}",
        entity_type="SparePart",
        entity_id=p.code,
        new_value={"qty_change": round(delta, 3), "balance": new_balance},
    )
    return {"ok": True, "balance": new_balance, "movement_id": mv.id if mv.id else None}


@router.get("/spare-parts/{part_id}/movements")
def spare_movements(
    part_id: int,
    offset: int = 0, limit: int = 200,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    p = session.get(SparePart, part_id)
    if p is None:
        raise HTTPException(status_code=404, detail="قطعة الغيار غير موجودة")
    rows = session.scalars(
        select(SparePartMovement)
        .where(SparePartMovement.part_id == part_id)
        .order_by(SparePartMovement.id.desc())
        .offset(max(0, offset)).limit(max(1, min(limit, 500)))
    ).all()
    return [
        {
            "id": m.id,
            "txn_type": m.txn_type,
            "qty_change": m.qty_change,
            "balance_after": m.balance_after,
            "unit_price": m.unit_price,
            "reference_type": m.reference_type,
            "reference_id": m.reference_id,
            "performed_by": m.performed_by,
            "notes": m.notes,
            "created_at": m.created_at.strftime("%Y-%m-%d %H:%M"),
        }
        for m in rows
    ]


# --------------------------------------------------------------------------- #
# Maintenance records
# --------------------------------------------------------------------------- #
@router.get("/maintenance-records")
def list_maintenance_records(
    equipment_id: Optional[int] = None,
    limit: int = 100,
    offset: int = 0,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    stmt = select(MaintenanceRecord)
    if equipment_id:
        stmt = stmt.where(MaintenanceRecord.equipment_id == equipment_id)
    recs = session.scalars(stmt.order_by(MaintenanceRecord.id.desc()).offset(max(0, offset)).limit(max(1, min(limit, 300)))).all()
    out = []
    for r in recs:
        parts = session.scalars(select(MaintenancePart).where(MaintenancePart.record_id == r.id)).all()
        out.append(
            {
                "id": r.id,
                "record_number": r.record_number,
                "equipment_code": r.equipment.code if r.equipment else None,
                "equipment_name_ar": r.equipment.name_ar if r.equipment else None,
                "record_type": r.record_type,
                "technician_name": r.technician_name,
                "external_company": r.external_company,
                "work_description": r.work_description,
                "status": r.status,
                "created_by": r.created_by,
                "started_at": r.started_at.strftime("%Y-%m-%d %H:%M") if r.started_at else None,
                "finished_at": r.finished_at.strftime("%Y-%m-%d %H:%M") if r.finished_at else None,
                "parts_count": len(parts),
                "parts_cost": round(sum(p.qty * p.unit_price for p in parts), 2),
            }
        )
    return out


@router.post("/maintenance-records")
def open_maintenance_record(
    req: MaintenanceRecordIn,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    from pluto_scada.timeutil import parse_document_datetime

    try:
        started = parse_document_datetime(req.started_at, "تاريخ بدء الصيانة") or local_now()
        finished = parse_document_datetime(req.finished_at, "تاريخ انتهاء الصيانة")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if finished is not None and finished < started:
        raise HTTPException(status_code=400, detail="انتهاء الصيانة يسبق بدايتها")

    rec = MaintenanceRecord(
        record_number=_next_code(session, "MNT", MaintenanceRecord, MaintenanceRecord.record_number),
        equipment_id=req.equipment_id,
        record_type=req.record_type if req.record_type in ("PREVENTIVE", "CORRECTIVE", "EXTERNAL") else "CORRECTIVE",
        technician_name=req.technician_name,
        external_company=req.external_company,
        work_description=req.work_description,
        created_by=ctx.username,
    )
    rec.started_at = started
    if finished is not None:
        rec.finished_at = finished
    if req.labor_cost is not None and req.labor_cost < 0:
        raise HTTPException(status_code=400, detail="أجرة الصيانة لا يمكن أن تكون سالبة")
    rec.labor_cost = round(float(req.labor_cost or 0.0), 2)

    # أجرة الفني/الورشة مصروف صيانة مستقل عن قطع الغيار (5200 / 1215 = قطع الغيار).
    # تُقيَّد على 5200 مقابل حساب نقدي/دائن — نستخدم التزاماً مؤقتاً على 2000
    # (مورد) لأن الورشة الخارجية دائن، ويُسوّى بسند صرف عند السداد.
    if rec.labor_cost > 0:
        from pluto_scada.services import ledger_service as _ledger

        _ledger.post_entry(
            session,
            entry_date=started.strftime("%Y-%m-%d"),
            description=f"أجرة صيانة — {req.external_company or req.technician_name or 'فني داخلي'}",
            lines=[(_ledger.SPARE_PARTS_EXPENSE, rec.labor_cost, 0.0), (_ledger.AP, 0.0, rec.labor_cost)],
            source_type="MAINTENANCE_LABOR",
            source_id=None,
            reference=f"LAB-{rec.record_number}",
            username=ctx.username,
        )
    session.add(rec)
    session.flush()
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="OPEN_MAINTENANCE_RECORD",
        entity_type="MaintenanceRecord",
        entity_id=rec.record_number,
    )
    return {"ok": True, "id": rec.id, "record_number": rec.record_number}


@router.put("/spare-parts/{part_id}")
def update_spare_part(
    part_id: int,
    req: SparePartUpdateIn,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    """Correct a spare-part card after the fact — codes are immutable, everything else is editable."""
    p = session.get(SparePart, part_id)
    if p is None or not p.is_active:
        raise HTTPException(status_code=404, detail="قطعة الغيار غير موجودة")
    old = {"name_ar": p.name_ar, "min_qty": p.min_qty, "unit_price": p.unit_price, "location": p.location}
    if req.name_ar is not None:
        p.name_ar = req.name_ar.strip()
    if req.unit is not None:
        p.unit = req.unit
    if req.min_qty is not None:
        p.min_qty = req.min_qty
    if req.unit_price is not None:
        p.unit_price = req.unit_price
    if req.location is not None:
        p.location = req.location
    if req.notes is not None:
        p.notes = req.notes
    if req.category_code:
        cat = session.scalar(select(SparePartCategory).where(SparePartCategory.code == req.category_code))
        if cat is None:
            raise HTTPException(status_code=400, detail="تصنيف قطعة الغيار غير موجود")
        p.category_id = cat.id
    session.flush()
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="UPDATE_SPARE_PART",
        entity_type="SparePart",
        entity_id=p.code,
        old_value=old,
        new_value={"name_ar": p.name_ar, "min_qty": p.min_qty, "unit_price": p.unit_price, "location": p.location},
    )
    return {"ok": True, "id": p.id, "code": p.code}


@router.delete("/spare-parts/{part_id}")
def delete_spare_part(
    part_id: int,
    reason: str = "",
    ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    """Admin delete: only a part with no stock and no movement history can leave the catalogue."""
    p = session.get(SparePart, part_id)
    if p is None or not p.is_active:
        raise HTTPException(status_code=404, detail="قطعة الغيار غير موجودة")
    if round(p.quantity_on_hand or 0.0, 3) != 0:
        raise HTTPException(status_code=400, detail=f"القطعة لها رصيد ({p.quantity_on_hand}) — صفّر الرصيد أولاً")
    movements = session.scalar(select(func.count()).select_from(SparePartMovement).where(SparePartMovement.part_id == p.id))
    if movements:
        raise HTTPException(status_code=400, detail="للقطعة حركات مخزنية — لا يمكن حذفها، عطّلها بدلاً من ذلك")
    p.is_active = False
    session.flush()
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="DELETE_SPARE_PART",
        entity_type="SparePart",
        entity_id=p.code,
        old_value={"name_ar": p.name_ar},
        new_value={"is_active": False, "reason": reason},
    )
    return {"ok": True, "code": p.code, "message_ar": "حُذفت القطعة من الكتالوج (السجل محفوظ)"}


@router.put("/maintenance-records/{record_id}")
def update_maintenance_record(
    record_id: int,
    req: MaintenanceUpdateIn,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    r = session.get(MaintenanceRecord, record_id)
    if r is None:
        raise HTTPException(status_code=404, detail="سجل الصيانة غير موجود")
    old = {"technician_name": r.technician_name, "work_description": r.work_description, "record_type": r.record_type}
    if req.technician_name is not None:
        r.technician_name = req.technician_name
    if req.external_company is not None:
        r.external_company = req.external_company
    if req.work_description is not None:
        r.work_description = req.work_description
    if req.record_type in ("PREVENTIVE", "CORRECTIVE", "EXTERNAL"):
        r.record_type = req.record_type
    session.flush()
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="UPDATE_MAINTENANCE_RECORD",
        entity_type="MaintenanceRecord",
        entity_id=r.record_number,
        old_value=old,
        new_value={"technician_name": r.technician_name, "work_description": r.work_description},
    )
    return {"ok": True, "id": r.id, "record_number": r.record_number}


@router.delete("/maintenance-records/{record_id}")
def delete_maintenance_record(
    record_id: int,
    reason: str = "",
    ctx: AuthContext = Depends(require_perm("user.manage")),
    session: Session = Depends(get_db),
):
    """Admin delete for a log entered by mistake — blocked once parts were issued."""
    r = session.get(MaintenanceRecord, record_id)
    if r is None:
        raise HTTPException(status_code=404, detail="سجل الصيانة غير موجود")
    issued = session.scalar(select(func.count()).select_from(MaintenancePart).where(MaintenancePart.record_id == r.id))
    if issued:
        raise HTTPException(status_code=400, detail="صُرفت قطع غيار على هذا السجل — لا يمكن حذفه")
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="DELETE_MAINTENANCE_RECORD",
        entity_type="MaintenanceRecord",
        entity_id=r.record_number,
        old_value={"work_description": r.work_description, "technician": r.technician_name},
        new_value={"reason": reason},
    )
    session.delete(r)
    session.flush()
    return {"ok": True, "record_number": r.record_number, "message_ar": "حُذف سجل الصيانة — الإجراء مسجّل في سجل المراجعة"}


@router.get("/maintenance-records/{record_id}")
def get_maintenance_record(
    record_id: int,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    r = session.get(MaintenanceRecord, record_id)
    if r is None:
        raise HTTPException(status_code=404, detail="سجل الصيانة غير موجود")
    parts = session.scalars(
        select(MaintenancePart).where(MaintenancePart.record_id == r.id).order_by(MaintenancePart.id)
    ).all()
    return {
        "id": r.id,
        "record_number": r.record_number,
        "equipment_code": r.equipment.code if r.equipment else None,
        "equipment_name_ar": r.equipment.name_ar if r.equipment else None,
        "record_type": r.record_type,
        "technician_name": r.technician_name,
        "external_company": r.external_company,
        "work_description": r.work_description,
        "status": r.status,
        "created_by": r.created_by,
        "started_at": r.started_at.strftime("%Y-%m-%d %H:%M") if r.started_at else None,
        "finished_at": r.finished_at.strftime("%Y-%m-%d %H:%M") if r.finished_at else None,
        "items": [
            {
                "id": p.id,
                "part_id": p.part_id,
                "part_name": p.part_name,
                "category_name_ar": p.category_name_ar,
                "source": p.source,
                "qty": p.qty,
                "unit": p.unit,
                "unit_price": p.unit_price,
                "total": round(p.qty * p.unit_price, 2),
                "notes": p.notes,
            }
            for p in parts
        ],
        "total_cost": round(sum(p.qty * p.unit_price for p in parts), 2),
    }


@router.post("/maintenance-records/{record_id}/parts")
def add_maintenance_part(
    record_id: int,
    req: MaintenancePartIn,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    """Add a consumed part to the maintenance log.

    STOCK    → deducted from the spare-parts store with a movement row.
    EXTERNAL → recorded only (came with an outside technician, zero store balance).
    """
    r = session.get(MaintenanceRecord, record_id)
    if r is None:
        raise HTTPException(status_code=404, detail="سجل الصيانة غير موجود")
    if r.status == "CLOSED":
        raise HTTPException(status_code=400, detail="السجل مغلق — لا يمكن إضافة قطع بعد الإغلاق")

    if req.source == "STOCK":
        if req.part_id is None:
            raise HTTPException(status_code=400, detail="اختر القطعة من مخزن قطع الغيار")
        part = session.get(SparePart, req.part_id)
        if part is None:
            raise HTTPException(status_code=404, detail="قطعة الغيار غير موجودة")
        if part.quantity_on_hand + 0.0001 < req.qty:
            raise HTTPException(
                status_code=400,
                detail=f"الرصيد المتاح من «{part.name_ar}» هو {part.quantity_on_hand:g} {part.unit} فقط",
            )
        # سعر المخزن هو المرجع الوحيد لتقييم الصرف.
        #
        # كان `req.unit_price or part.unit_price` يسمح لمُدخِل الحركة بأن يكتب
        # سعراً أقل/أعلى فيقلّ أو يزيد المصروف وقيد 5200/1215 بصمت، ويخرج
        # مخزون قطع الغيار عن رصيده الدفتري. الآن يُتجاهل السعر المُرسل
        # وتُسجَّل المحاولة في سجل التدقيق.
        price = float(part.unit_price or 0.0)
        if req.unit_price is not None and abs(float(req.unit_price) - price) > 0.005:
            log_audit(
                session,
                username=ctx.username,
                user_role=ctx.role_code,
                action="SPARE_ISSUE_PRICE_OVERRIDE_IGNORED",
                entity_type="SparePart",
                entity_id=part.code,
                new_value={
                    "requested_unit_price": float(req.unit_price),
                    "applied_unit_price": price,
                    "record": r.record_number,
                },
            )
        new_balance = round(part.quantity_on_hand - req.qty, 3)
        part.quantity_on_hand = new_balance
        mv = SparePartMovement(
            part_id=part.id,
            txn_type="ISSUE",
            qty_change=round(-req.qty, 3),
            balance_after=new_balance,
            unit_price=price,
            reference_type="MAINTENANCE",
            reference_id=r.id,
            performed_by=ctx.username,
            notes=f"صرف لسجل صيانة {r.record_number}",
        )
        # قطعة تُصرف لأمر صيانة نُفِّذ 2026-10-05 لا تُقيَّد في تاريخ إدخالها:
        # كانت الحركة والقيد يأخذان `local_now()` فيظهر مصروف أكتوبر في ديسمبر.
        if r.started_at is not None:
            mv.created_at = r.started_at
        session.add(mv)
        session.flush()
        _post_spare_movement(session, mv, part, txn_type="ISSUE", username=ctx.username)
        line = MaintenancePart(
            record_id=r.id,
            part_id=part.id,
            part_name=part.name_ar,
            category_name_ar=part.category.name_ar if part.category else None,
            source="STOCK",
            qty=req.qty,
            unit=part.unit,
            unit_price=price,
            movement_id=mv.id,
            notes=req.notes,
        )
    else:
        if not (req.part_name or req.part_id):
            raise HTTPException(status_code=400, detail="اكتب اسم القطعة التي جاءت مع الفني الخارجي")
        name = req.part_name or (session.get(SparePart, req.part_id).name_ar if req.part_id else "")
        line = MaintenancePart(
            record_id=r.id,
            part_id=req.part_id,
            part_name=name.strip(),
            category_name_ar=req.category_name_ar,
            source="EXTERNAL",
            qty=req.qty,
            unit="قطعة",
            unit_price=req.unit_price,
            notes=req.notes,
        )

    session.add(line)
    session.flush()
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="MAINTENANCE_PART_ADDED",
        entity_type="MaintenanceRecord",
        entity_id=r.record_number,
        new_value={"part": line.part_name, "qty": line.qty, "source": line.source},
    )
    return {"ok": True, "id": line.id}


class MaintenanceCloseIn(BaseModel):
    # 2.10.11 — توثيق انتهاء الصيانة بتاريخ التنفيذ الفعلي لا بتاريخ كبس زر الإغلاق.
    finished_at: Optional[str] = None


@router.post("/maintenance-records/{record_id}/close")
def close_maintenance_record(
    record_id: int,
    payload: Optional[MaintenanceCloseIn] = None,
    ctx: AuthContext = Depends(require_perm("spare.parts")),
    session: Session = Depends(get_db),
):
    r = session.get(MaintenanceRecord, record_id)
    if r is None:
        raise HTTPException(status_code=404, detail="سجل الصيانة غير موجود")
    from pluto_scada.timeutil import parse_document_datetime

    raw_finish = payload.finished_at if payload else None
    try:
        finish = parse_document_datetime(raw_finish, "تاريخ انتهاء الصيانة") or local_now()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if r.started_at and finish < r.started_at:
        raise HTTPException(status_code=400, detail="انتهاء الصيانة يسبق بدايتها")
    r.status = "CLOSED"
    r.finished_at = finish
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CLOSE_MAINTENANCE_RECORD",
        entity_type="MaintenanceRecord",
        entity_id=r.record_number,
    )
    return {"ok": True, "status": r.status, "finished_at": str(r.finished_at)[:19]}


@router.get("/spare-parts-summary")
def spare_parts_summary(
    ctx: AuthContext = Depends(require_perm("spare.parts")), session: Session = Depends(get_db)
):
    parts = session.scalars(select(SparePart).where(SparePart.is_active.is_(True))).all()
    total_value = round(sum(p.quantity_on_hand * p.unit_price for p in parts), 2)
    low = [p for p in parts if p.quantity_on_hand <= p.min_qty]
    by_section: dict[str, dict[str, float]] = {}
    for p in parts:
        sec = p.category.section if p.category else "OTHER"
        bucket = by_section.setdefault(sec, {"items": 0, "value": 0.0})
        bucket["items"] += 1
        bucket["value"] += p.quantity_on_hand * p.unit_price
    return {
        "items": len(parts),
        "total_value": total_value,
        "low_stock": len(low),
        "low_stock_items": [{"id": p.id, "name_ar": p.name_ar, "qty": p.quantity_on_hand} for p in low[:10]],
        "by_section": {k: {"items": v["items"], "value": round(v["value"], 2)} for k, v in by_section.items()},
    }