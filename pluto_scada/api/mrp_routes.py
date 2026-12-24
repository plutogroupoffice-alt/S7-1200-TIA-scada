"""MRP planning endpoints and raw-material lot traceability."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm
from pluto_scada.services import lot_service, mrp_service
from pluto_scada.services.finance_report_service import render_finance_html

router = APIRouter(prefix="/api", tags=["MRP & Lots"])

PLAN_READ = require_any_perm("inventory.view", "workorder.view", "report.production", "report.inventory")
PLAN_WRITE = require_any_perm("workorder.manage", "inventory.manage", "purchase.manage")
LOT_WRITE = require_any_perm("inventory.manage", "recipe.manage", "system.settings")


class LotStatusIn(BaseModel):
    status: str
    reason: str = ""


class ReserveIn(BaseModel):
    allow_partial: bool = True


class ReleaseIn(BaseModel):
    reason: str = ""


# --------------------------------------------------------------------------- #
# MRP
# --------------------------------------------------------------------------- #
@router.get("/mrp/plan")
def get_mrp_plan(
    horizon_days: int = 30, _ctx: AuthContext = Depends(PLAN_READ), session: Session = Depends(get_db)
):
    return mrp_service.mrp_plan(session, horizon_days=horizon_days)


@router.get("/mrp/plan/print", response_class=HTMLResponse)
def print_mrp_plan(
    horizon_days: int = 30, _ctx: AuthContext = Depends(PLAN_READ), session: Session = Depends(get_db)
):
    data = mrp_service.mrp_plan(session, horizon_days=horizon_days)
    sections = [
        {
            "title": "ملخص الخطة",
            "kind": "kv",
            "items": [
                ("أوامر تشغيل مفتوحة", data["open_orders_count"]),
                ("خامات بها نقص", data["shortage_count"]),
                ("إجمالي النقص (كجم)", data["shortage_kg"]),
                ("قيمة المشتريات المقترحة", data["purchase_value"]),
            ],
        },
        {
            "title": "صافي الاحتياج لكل خامة",
            "kind": "table",
            "columns": ["الخامة", "المطلوب", "المتاح", "المحجوز", "تحت التوريد", "حد أمان", "صافي الشراء"],
            "rows": [
                [
                    r["material"],
                    r["required_kg"],
                    r["available_kg"],
                    r["reserved_kg"],
                    r["incoming_kg"],
                    r["safety_stock_kg"],
                    r["net_required_kg"],
                ]
                for r in data["rows"]
            ],
        },
        {
            "title": "مشتريات مقترحة",
            "kind": "table",
            "columns": ["المورد", "الخامة", "الكمية (كجم)", "سعر الوحدة", "القيمة"],
            "rows": [
                [s["supplier"], s["material"], s["qty_kg"], s["unit_price"], s["value"]]
                for s in data["suggestions"]
            ],
        },
    ]
    return HTMLResponse(
        render_finance_html(
            "خطة احتياجات الخامات (MRP)",
            f"أفق التخطيط {data['horizon_days']} يوماً · {data['generated_at']}",
            sections,
            {},
        )
    )


@router.post("/mrp/work-orders/{work_order_id}/reserve")
def reserve_work_order(
    work_order_id: int,
    req: ReserveIn = ReserveIn(),
    ctx: AuthContext = Depends(PLAN_WRITE),
    session: Session = Depends(get_db),
):
    try:
        return mrp_service.reserve_for_work_order(
            session,
            work_order_id=work_order_id,
            username=ctx.username,
            user_role=ctx.role_code,
            allow_partial=req.allow_partial,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/mrp/work-orders/{work_order_id}/release")
def release_work_order(
    work_order_id: int,
    req: ReleaseIn = ReleaseIn(),
    ctx: AuthContext = Depends(PLAN_WRITE),
    session: Session = Depends(get_db),
):
    try:
        return mrp_service.release_work_order_reservations(
            session, work_order_id=work_order_id, reason=req.reason,
            username=ctx.username, user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/mrp/reservations")
def list_reservations(_ctx: AuthContext = Depends(PLAN_READ), session: Session = Depends(get_db)):
    return mrp_service.reservations_overview(session)


# --------------------------------------------------------------------------- #
# Lots & expiry
# --------------------------------------------------------------------------- #
@router.get("/lots")
def list_lots(
    material_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = 300,
    _ctx: AuthContext = Depends(PLAN_READ),
    session: Session = Depends(get_db),
):
    return lot_service.lot_status(session, material_id=material_id, status=status, limit=limit)


@router.get("/lots/expiry-report")
def expiry_report(within_days: int = 30, _ctx: AuthContext = Depends(PLAN_READ), session: Session = Depends(get_db)):
    return lot_service.expiry_report(session, within_days=within_days)


@router.get("/lots/expiry-report/print", response_class=HTMLResponse)
def print_expiry_report(
    within_days: int = 30, _ctx: AuthContext = Depends(PLAN_READ), session: Session = Depends(get_db)
):
    data = lot_service.expiry_report(session, within_days=within_days)
    sections = [
        {
            "title": "ملخص الصلاحية",
            "kind": "kv",
            "items": [
                ("أفق التنبيه (يوم)", data["within_days"]),
                ("قيمة ما ينتهي قريباً", data["expiring_value"]),
                ("قيمة المنتهي فعلاً", data["expired_value"]),
                ("قيمة المحجوز للفحص", data["quarantined_value"]),
            ],
        },
    ]
    for key, title in (
        ("expiring_soon", "ألوط تنتهي قريباً"),
        ("expired", "ألوط منتهية الصلاحية"),
        ("quarantined", "ألوط محجوزة للفحص"),
    ):
        sections.append(
            {
                "title": title,
                "kind": "table",
                "columns": ["اللوط", "الخامة", "المتبقي (كجم)", "الانتهاء", "أيام متبقية", "القيمة"],
                "rows": [
                    [r["lot_number"], r["material"], r["remaining_qty_kg"], r["expiry_date"], r["days_to_expiry"], r["value"]]
                    for r in data[key]
                ],
            }
        )
    return HTMLResponse(
        render_finance_html("تقرير صلاحية الخامات (الألوط)", data["generated_at"], sections, {})
    )


@router.post("/lots/{lot_id}/status")
def set_lot_status(
    lot_id: int,
    req: LotStatusIn,
    ctx: AuthContext = Depends(LOT_WRITE),
    session: Session = Depends(get_db),
):
    try:
        lot = lot_service.set_lot_status(
            session,
            lot_id=lot_id,
            status=req.status,
            reason=req.reason,
            username=ctx.username,
            user_role=ctx.role_code,
        )
        return {"ok": True, "lot_number": lot.lot_number, "status": lot.status}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
