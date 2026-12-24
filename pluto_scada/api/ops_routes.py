"""OEE, downtime, preventive maintenance and the multi-site registry."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.services import oee_service, site_service
from pluto_scada.services.finance_report_service import render_finance_html
from pluto_scada.timeutil import local_now

router = APIRouter(prefix="/api", tags=["OEE & Sites"])

OPS_READ = require_any_perm("report.production", "alarm.view", "equipment.manage", "report.view")
OPS_WRITE = require_any_perm("equipment.manage", "scada.control", "system.settings")
SITE_ADMIN = require_perm("system.settings")


class DowntimeIn(BaseModel):
    reason: str
    category: str = "UNPLANNED"
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    minutes: Optional[float] = Field(default=None, ge=0)
    equipment_id: Optional[int] = None
    work_order_id: Optional[int] = None
    notes: Optional[str] = None


class DowntimeCloseIn(BaseModel):
    ended_at: Optional[str] = None


class SiteIn(BaseModel):
    name: str
    code: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    tax_id: Optional[str] = None


class SiteUpdateIn(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    tax_id: Optional[str] = None
    timezone: Optional[str] = None
    currency: Optional[str] = None
    is_active: Optional[bool] = None


# --------------------------------------------------------------------------- #
# OEE
# --------------------------------------------------------------------------- #
@router.get("/oee")
def get_oee(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    equipment_id: Optional[int] = None,
    _ctx: AuthContext = Depends(OPS_READ),
    session: Session = Depends(get_db),
):
    return oee_service.oee_summary(
        session, date_from=date_from, date_to=date_to, equipment_id=equipment_id
    )


@router.get("/oee/print", response_class=HTMLResponse)
def print_oee(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(OPS_READ),
    session: Session = Depends(get_db),
):
    d = oee_service.oee_summary(session, date_from=date_from, date_to=date_to)
    sections = [
        {
            "title": "مؤشرات الفترة",
            "kind": "kv",
            "items": [
                ("الفترة", f"{d['date_from']} → {d['date_to']} ({d['days']} يوم)"),
                ("الإتاحية", f"{d['availability_pct']}%"),
                ("الأداء", f"{d['performance_pct']}%"),
                ("الجودة", f"{d['quality_pct']}%"),
                ("OEE", f"{d['oee_pct']}% — {d['oee_ar']}"),
                ("الوقت المخطط (دقيقة)", d["planned_minutes"]),
                ("وقت الفقد (دقيقة)", d["loss_minutes"]),
                ("الإنتاج (كجم)", d["total_kg"]),
                ("السليم داخل التسامح (كجم)", d["good_kg"]),
            ],
        },
        {
            "title": "شجرة الفقد",
            "kind": "table",
            "columns": ["التصنيف", "الدقائق", "النسبة"],
            "rows": [[c["category_ar"], c["minutes"], f"{c['share_pct']}%"] for c in d["downtime_by_category"]],
        },
        {
            "title": "الاتجاه اليومي",
            "kind": "table",
            "columns": ["التاريخ", "كجم", "إتاحية %", "أداء %", "جودة %", "OEE %"],
            "rows": [
                [t["date"], t["kg"], t["availability_pct"], t["performance_pct"], t["quality_pct"], t["oee_pct"]]
                for t in d["trend"]
            ],
        },
    ]
    return HTMLResponse(
        render_finance_html("تقرير كفاءة المعدات الشاملة (OEE)", f"كما في {d['generated_at']}", sections, {})
    )


# --------------------------------------------------------------------------- #
# Downtime
# --------------------------------------------------------------------------- #
@router.get("/downtime")
def list_downtime(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    category: Optional[str] = None,
    limit: int = 200,
    _ctx: AuthContext = Depends(OPS_READ),
    session: Session = Depends(get_db),
):
    return oee_service.list_downtime(
        session, date_from=date_from, date_to=date_to, category=category, limit=limit
    )


@router.post("/downtime")
def record_downtime(
    req: DowntimeIn, ctx: AuthContext = Depends(OPS_WRITE), session: Session = Depends(get_db)
):
    try:
        return oee_service.record_downtime(
            session,
            reason=req.reason,
            category=req.category,
            started_at=req.started_at,
            ended_at=req.ended_at,
            minutes=req.minutes,
            equipment_id=req.equipment_id,
            work_order_id=req.work_order_id,
            notes=req.notes,
            username=ctx.username,
            user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/downtime/{event_id}/close")
def close_downtime(
    event_id: int,
    req: DowntimeCloseIn = DowntimeCloseIn(),
    ctx: AuthContext = Depends(OPS_WRITE),
    session: Session = Depends(get_db),
):
    try:
        return oee_service.close_downtime(
            session, event_id=event_id, ended_at=req.ended_at, username=ctx.username, user_role=ctx.role_code
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/maintenance/pm-due")
def preventive_maintenance_due(
    _ctx: AuthContext = Depends(OPS_READ), session: Session = Depends(get_db)
):
    return oee_service.pm_due(session)


# --------------------------------------------------------------------------- #
# Sites
# --------------------------------------------------------------------------- #
@router.get("/sites")
def list_sites(_ctx: AuthContext = Depends(OPS_READ), session: Session = Depends(get_db)):
    return site_service.list_sites(session)


@router.post("/sites")
def create_site(req: SiteIn, ctx: AuthContext = Depends(SITE_ADMIN), session: Session = Depends(get_db)):
    try:
        site = site_service.create_site(
            session,
            name=req.name,
            code=req.code,
            address=req.address,
            phone=req.phone,
            tax_id=req.tax_id,
            username=ctx.username,
            user_role=ctx.role_code,
        )
        return {"id": site.id, "code": site.code, "name": site.name}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/sites/{site_id}")
def update_site(
    site_id: int, req: SiteUpdateIn, ctx: AuthContext = Depends(SITE_ADMIN), session: Session = Depends(get_db)
):
    try:
        site = site_service.update_site(
            session,
            site_id=site_id,
            changes=req.model_dump(exclude_none=True),
            username=ctx.username,
            user_role=ctx.role_code,
        )
        return {"id": site.id, "code": site.code, "name": site.name, "is_active": site.is_active}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/sites/{site_id}/default")
def make_default_site(
    site_id: int, ctx: AuthContext = Depends(SITE_ADMIN), session: Session = Depends(get_db)
):
    try:
        site = site_service.set_default_site(
            session, site_id=site_id, username=ctx.username, user_role=ctx.role_code
        )
        return {"id": site.id, "name": site.name, "is_default": site.is_default}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/sites/summary")
def sites_summary(_ctx: AuthContext = Depends(OPS_READ), session: Session = Depends(get_db)):
    """Documents per site — the honest way to show what the tagging actually covers."""
    from sqlalchemy import func, select

    from pluto_scada.db.models import (
        DeliveryOrder,
        ProductionBatch,
        RawMaterialReceipt,
        SalesInvoice,
        WorkOrder,
    )

    rows = site_service.list_sites(session)
    out = []
    for site in rows:
        counts = {}
        for label, model in (
            ("work_orders", WorkOrder),
            ("batches", ProductionBatch),
            ("receipts", RawMaterialReceipt),
            ("deliveries", DeliveryOrder),
            ("invoices", SalesInvoice),
        ):
            counts[label] = int(
                session.scalar(
                    select(func.count()).select_from(model).where(model.site_id == site["id"])
                )
                or 0
            )
        out.append({**site, **counts})
    return {"sites": out, "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S")}
