"""Purchasing API: purchase orders, receiving against them, supplier invoices, three-way match."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.db.models import (
    Material,
    PurchaseOrder,
    RawMaterialReceipt,
    SupplierInvoice,
)
from pluto_scada.services import procurement_service as procurement
from pluto_scada.timeutil import local_now

router = APIRouter(prefix="/api", tags=["Purchasing"])

PURCHASE_READ = require_any_perm("purchase.view", "purchase.manage", "inventory.view", "report.financial")
PURCHASE_WRITE = require_any_perm("purchase.manage", "inventory.manage")
PURCHASE_APPROVE = require_any_perm("purchase.manage", "report.financial", "system.settings")


# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #
class PoItemIn(BaseModel):
    material_id: int
    qty_kg: float = Field(gt=0)
    unit_price: float = Field(ge=0)
    notes: Optional[str] = None


class PurchaseOrderIn(BaseModel):
    supplier_id: int
    tax_rate: float = Field(default=0.0, ge=0, le=100)
    expected_date: Optional[str] = None
    notes: Optional[str] = None
    items: list[PoItemIn]
    approve_now: bool = False


class ReceiveLineIn(BaseModel):
    item_id: int
    gross_weight_kg: float = Field(gt=0)
    tare_weight_kg: float = 0.0
    unit_price: Optional[float] = None


class ReceiveIn(BaseModel):
    lines: list[ReceiveLineIn]
    vehicle_number: Optional[str] = None
    supplier_invoice: Optional[str] = None
    warehouse_location: str = "مخزن الخامات الرئيسي"
    allow_over_receipt: bool = False
    # 2.10.10 — تاريخ وصول الشحنة الفعلي. استلام على أمر شراء كان يأخذ **لحظة
    # الإدخال** دائماً، فشحنة وصلت 2026-09-15 تُقيَّد في ديسمبر: تقرير سبتمبر
    # يقول «لا استلامات» والمخزون يمتد شهراً بلا رصيد.
    received_at: Optional[str] = None


class InvoiceItemIn(BaseModel):
    po_item_id: Optional[int] = None
    material_id: Optional[int] = None
    qty_kg: float = Field(gt=0)
    unit_price: float = Field(ge=0)
    description: Optional[str] = None


class SupplierInvoiceIn(BaseModel):
    supplier_id: int
    invoice_number: str
    po_id: Optional[int] = None
    tax_rate: float = Field(default=0.0, ge=0, le=100)
    invoice_date: Optional[str] = None
    items: list[InvoiceItemIn]


class OneStepPurchaseIn(BaseModel):
    supplier_id: int
    material_id: int
    gross_weight_kg: float = Field(..., gt=0)
    tare_weight_kg: float = Field(default=0.0, ge=0)
    unit_price: float = Field(..., ge=0)
    supplier_invoice: str
    tax_rate: float = Field(default=0.0, ge=0, le=100)
    vehicle_number: Optional[str] = None
    driver_name: Optional[str] = None
    warehouse_location: str = "مخزن الخامات الرئيسي"
    invoice_date: Optional[str] = None
    notes: Optional[str] = None


class ApproveInvoiceIn(BaseModel):
    force: bool = False
    reason: Optional[str] = None


class RejectInvoiceIn(BaseModel):
    reason: str


class CancelPoIn(BaseModel):
    reason: str


# --------------------------------------------------------------------------- #
# Serialisers
# --------------------------------------------------------------------------- #
def _po_dict(po: PurchaseOrder) -> dict[str, Any]:
    return {
        "id": po.id,
        "po_number": po.po_number,
        "supplier_id": po.supplier_id,
        "supplier": po.supplier.name if po.supplier else "",
        "order_date": po.order_date.strftime("%Y-%m-%d"),
        "expected_date": po.expected_date.strftime("%Y-%m-%d") if po.expected_date else None,
        "status": po.status,
        "status_ar": procurement.STATUS_AR.get(po.status, po.status),
        "subtotal": po.subtotal,
        "tax_rate": po.tax_rate,
        "tax_amount": po.tax_amount,
        "total": po.total,
        "notes": po.notes,
        "created_by": po.created_by,
        "approved_by": po.approved_by,
        "lines": [
            {
                "id": i.id,
                "material_id": i.material_id,
                "material": i.material.name if i.material else "",
                "unit": i.material.unit if i.material else "KG",
                "qty_kg": i.qty_kg,
                "unit_price": i.unit_price,
                "line_total": i.line_total,
                "received_qty_kg": i.received_qty_kg,
                "remaining_qty_kg": round(i.qty_kg - i.received_qty_kg, 3),
            }
            for i in sorted(po.items, key=lambda x: x.id)
        ],
    }


def _invoice_dict(inv: SupplierInvoice) -> dict[str, Any]:
    return {
        "id": inv.id,
        "invoice_number": inv.invoice_number,
        "supplier_id": inv.supplier_id,
        "supplier": inv.supplier.name if inv.supplier else "",
        "po_id": inv.po_id,
        "invoice_date": inv.invoice_date.strftime("%Y-%m-%d"),
        "subtotal": inv.subtotal,
        "tax_rate": inv.tax_rate,
        "tax_amount": inv.tax_amount,
        "total": inv.total,
        "match_status": inv.match_status,
        "match_status_ar": procurement.STATUS_AR.get(inv.match_status, inv.match_status),
        "match_note": inv.match_note,
        "tolerance_pct": inv.tolerance_pct,
        "status": inv.status,
        "status_ar": procurement.STATUS_AR.get(inv.status, inv.status),
        "journal_entry_id": inv.journal_entry_id,
        "created_by": inv.created_by,
        "approved_by": inv.approved_by,
        "lines": [
            {
                "id": l.id,
                "po_item_id": l.po_item_id,
                "material": l.material.name if l.material else (l.description or ""),
                "qty_kg": l.qty_kg,
                "unit_price": l.unit_price,
                "line_total": l.line_total,
            }
            for l in sorted(inv.items, key=lambda x: x.id)
        ],
    }


# --------------------------------------------------------------------------- #
# Purchase orders
# --------------------------------------------------------------------------- #
@router.get("/purchase-orders")
def list_purchase_orders(
    status: Optional[str] = None,
    supplier_id: Optional[int] = None,
    limit: int = 200,
    _ctx: AuthContext = Depends(PURCHASE_READ),
    session: Session = Depends(get_db),
):
    q = select(PurchaseOrder).order_by(PurchaseOrder.id.desc())
    if status:
        q = q.where(PurchaseOrder.status == status.upper())
    if supplier_id:
        q = q.where(PurchaseOrder.supplier_id == supplier_id)
    rows = session.scalars(q.limit(max(1, min(500, limit)))).all()
    return [_po_dict(po) for po in rows]


@router.get("/purchase-orders/{po_id}")
def get_purchase_order(
    po_id: int, _ctx: AuthContext = Depends(PURCHASE_READ), session: Session = Depends(get_db)
):
    po = session.get(PurchaseOrder, po_id)
    if po is None:
        raise HTTPException(status_code=404, detail="أمر الشراء غير موجود")
    receipts = session.scalars(
        select(RawMaterialReceipt)
        .where(RawMaterialReceipt.purchase_order_id == po.id)
        .order_by(RawMaterialReceipt.id.desc())
    ).all()
    invoices = session.scalars(
        select(SupplierInvoice).where(SupplierInvoice.po_id == po.id).order_by(SupplierInvoice.id.desc())
    ).all()
    data = _po_dict(po)
    data["receipts"] = [
        {
            "id": r.id,
            "receipt_number": r.receipt_number,
            "material": r.material.name if r.material else "",
            "net_weight_kg": r.net_weight_kg,
            "total_value": r.total_value,
            "status": r.status,
            "received_at": r.received_at.strftime("%Y-%m-%d %H:%M"),
        }
        for r in receipts
    ]
    data["invoices"] = [_invoice_dict(i) for i in invoices]
    return data


@router.post("/purchase-orders")
def create_purchase_order(
    req: PurchaseOrderIn,
    ctx: AuthContext = Depends(PURCHASE_WRITE),
    session: Session = Depends(get_db),
):
    try:
        po = procurement.create_purchase_order(
            session,
            supplier_id=req.supplier_id,
            items=[i.model_dump() for i in req.items],
            tax_rate=req.tax_rate,
            expected_date=req.expected_date,
            notes=req.notes,
            username=ctx.username,
            user_role=ctx.role_code,
            approve_now=req.approve_now,
        )
        return _po_dict(po)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/purchase-orders/{po_id}/approve")
def approve_purchase_order(
    po_id: int,
    ctx: AuthContext = Depends(PURCHASE_APPROVE),
    session: Session = Depends(get_db),
):
    try:
        po = procurement.approve_purchase_order(
            session, po_id=po_id, username=ctx.username, user_role=ctx.role_code
        )
        return _po_dict(po)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/purchase-orders/{po_id}/cancel")
def cancel_purchase_order(
    po_id: int,
    req: CancelPoIn,
    ctx: AuthContext = Depends(PURCHASE_APPROVE),
    session: Session = Depends(get_db),
):
    try:
        po = procurement.cancel_purchase_order(
            session, po_id=po_id, reason=req.reason, username=ctx.username, user_role=ctx.role_code
        )
        return _po_dict(po)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/purchase-orders/{po_id}/receive")
def receive_purchase_order(
    po_id: int,
    req: ReceiveIn,
    ctx: AuthContext = Depends(PURCHASE_WRITE),
    session: Session = Depends(get_db),
):
    try:
        receipts = procurement.receive_order_items(
            session,
            po_id=po_id,
            lines=[l.model_dump() for l in req.lines],
            vehicle_number=req.vehicle_number,
            supplier_invoice=req.supplier_invoice,
            warehouse_location=req.warehouse_location,
            allow_over_receipt=req.allow_over_receipt,
            received_at=req.received_at,
            username=ctx.username,
            user_role=ctx.role_code,
        )
        po = session.get(PurchaseOrder, po_id)
        return {
            "ok": True,
            "po_status": po.status if po else None,
            "po_status_ar": procurement.STATUS_AR.get(po.status, po.status) if po else None,
            "receipts": [
                {
                    "id": r.id,
                    "receipt_number": r.receipt_number,
                    "net_weight_kg": r.net_weight_kg,
                    "total_value": r.total_value,
                }
                for r in receipts
            ],
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- #
# Supplier invoices + three-way match
# --------------------------------------------------------------------------- #
@router.get("/supplier-invoices")
def list_supplier_invoices(
    status: Optional[str] = None,
    match_status: Optional[str] = None,
    supplier_id: Optional[int] = None,
    limit: int = 200,
    _ctx: AuthContext = Depends(PURCHASE_READ),
    session: Session = Depends(get_db),
):
    q = select(SupplierInvoice).order_by(SupplierInvoice.id.desc())
    if status:
        q = q.where(SupplierInvoice.status == status.upper())
    if match_status:
        q = q.where(SupplierInvoice.match_status == match_status.upper())
    if supplier_id:
        q = q.where(SupplierInvoice.supplier_id == supplier_id)
    rows = session.scalars(q.limit(max(1, min(500, limit)))).all()
    return [_invoice_dict(i) for i in rows]


@router.post("/supplier-invoices")
def create_supplier_invoice(
    req: SupplierInvoiceIn,
    ctx: AuthContext = Depends(PURCHASE_WRITE),
    session: Session = Depends(get_db),
):
    try:
        inv = procurement.create_supplier_invoice(
            session,
            supplier_id=req.supplier_id,
            invoice_number=req.invoice_number,
            items=[i.model_dump() for i in req.items],
            po_id=req.po_id,
            tax_rate=req.tax_rate,
            invoice_date=req.invoice_date,
            username=ctx.username,
            user_role=ctx.role_code,
        )
        return _invoice_dict(inv)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/supplier-invoices/{invoice_id}")
def get_supplier_invoice(
    invoice_id: int, _ctx: AuthContext = Depends(PURCHASE_READ), session: Session = Depends(get_db)
):
    inv = session.get(SupplierInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="فاتورة المورد غير موجودة")
    data = _invoice_dict(inv)
    data["match"] = procurement.match_invoice(session, invoice=inv)
    return data


@router.post("/supplier-invoices/{invoice_id}/match")
def rematch_supplier_invoice(
    invoice_id: int, _ctx: AuthContext = Depends(PURCHASE_READ), session: Session = Depends(get_db)
):
    inv = session.get(SupplierInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="فاتورة المورد غير موجودة")
    return procurement.match_invoice(session, invoice=inv)


@router.post("/supplier-invoices/{invoice_id}/approve")
def approve_supplier_invoice(
    invoice_id: int,
    req: ApproveInvoiceIn = ApproveInvoiceIn(),
    ctx: AuthContext = Depends(PURCHASE_APPROVE),
    session: Session = Depends(get_db),
):
    try:
        inv = procurement.approve_supplier_invoice(
            session,
            invoice_id=invoice_id,
            username=ctx.username,
            user_role=ctx.role_code,
            force=req.force,
            reason=req.reason,
        )
        return _invoice_dict(inv)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/supplier-invoices/{invoice_id}/reject")
def reject_supplier_invoice(
    invoice_id: int,
    req: RejectInvoiceIn,
    ctx: AuthContext = Depends(PURCHASE_APPROVE),
    session: Session = Depends(get_db),
):
    try:
        inv = procurement.reject_supplier_invoice(
            session, invoice_id=invoice_id, reason=req.reason, username=ctx.username, user_role=ctx.role_code
        )
        return _invoice_dict(inv)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #
@router.get("/purchasing/summary")
def purchasing_summary(_ctx: AuthContext = Depends(PURCHASE_READ), session: Session = Depends(get_db)):
    return procurement.purchasing_summary(session)


@router.get("/purchasing/three-way-match")
def three_way_match(
    po_id: Optional[int] = None, _ctx: AuthContext = Depends(PURCHASE_READ), session: Session = Depends(get_db)
):
    return procurement.three_way_report(session, po_id=po_id)


@router.get("/purchasing/three-way-match/print", response_class=HTMLResponse)
def three_way_match_print(
    po_id: Optional[int] = None,
    _ctx: AuthContext = Depends(PURCHASE_READ),
    session: Session = Depends(get_db),
):
    data = procurement.three_way_report(session, po_id=po_id)
    from pluto_scada.services.finance_report_service import render_finance_html

    sections = []
    for order in data["orders"]:
        sections.append(
            {
                "title": f"أمر الشراء {order['po_number']} — {order['supplier']} ({order['status_ar']})",
                "kind": "table",
                "columns": ["الخامة", "المطلوب", "المستلم", "المفوتر", "السعر", "القيمة", "نسبة الاستلام"],
                "rows": [
                    [
                        line["material"],
                        line["ordered_kg"],
                        line["received_kg"],
                        line["invoiced_kg"],
                        line["po_price"],
                        line["ordered_value"],
                        f"{order['received_pct']}%",
                    ]
                    for line in order["lines"]
                ],
            }
        )
    html = render_finance_html(
        "مطابقة الأوامر والاستلام والفواتير",
        f"سماحية السعر ±{data['tolerance']['price_pct']:g}% · {data['generated_at']}",
        sections,
        {},
    )
    return HTMLResponse(content=html)


# --------------------------------------------------------------------------- #
# Material price history — what we actually paid over time
# --------------------------------------------------------------------------- #
@router.get("/purchasing/price-history")
def price_history(
    material_id: int = Query(..., ge=1),
    limit: int = 20,
    _ctx: AuthContext = Depends(PURCHASE_READ),
    session: Session = Depends(get_db),
):
    material = session.get(Material, material_id)
    if material is None:
        raise HTTPException(status_code=404, detail="الخامة غير موجودة")
    receipts = session.scalars(
        select(RawMaterialReceipt)
        .where(
            RawMaterialReceipt.material_id == material_id,
            RawMaterialReceipt.status != "REVERSED",
            RawMaterialReceipt.is_simulated.is_(False),
        )
        .order_by(RawMaterialReceipt.id.desc())
        .limit(max(1, min(100, limit)))
    ).all()
    rows = [
        {
            "date": r.received_at.strftime("%Y-%m-%d"),
            "receipt_number": r.receipt_number,
            "qty_kg": r.net_weight_kg,
            "unit_price": r.unit_price_per_kg,
            "supplier": r.supplier.name if r.supplier else "",
        }
        for r in receipts
    ]
    avg = round(sum(x["unit_price"] for x in rows) / len(rows), 4) if rows else material.avg_cost_per_kg
    return {
        "material_id": material_id,
        "material": material.name,
        "unit": material.unit,
        "current_avg_cost": material.avg_cost_per_kg,
        "simple_average_price": avg,
        "last_price": rows[0]["unit_price"] if rows else None,
        "trend": (
            round((avg - rows[0]["unit_price"]) / rows[0]["unit_price"] * 100, 2)
            if len(rows) > 1 and rows[0]["unit_price"]
            else 0.0
        ),
        "rows": rows,
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# --------------------------------------------------------------------------- #
# Simplified purchasing: order + receipt + invoice in a single action
# --------------------------------------------------------------------------- #
@router.post("/purchasing/one-step")
def one_step_purchase(
    req: OneStepPurchaseIn,
    ctx: AuthContext = Depends(PURCHASE_WRITE),
    session: Session = Depends(get_db),
):
    """Buy in one screen: the weighbridge figures create the order and the receipt, and the
    supplier's invoice is matched automatically. Mismatches come back as warnings."""
    try:
        return procurement.one_step_purchase(
            session,
            supplier_id=req.supplier_id,
            material_id=req.material_id,
            gross_weight_kg=req.gross_weight_kg,
            tare_weight_kg=req.tare_weight_kg,
            unit_price=req.unit_price,
            supplier_invoice=req.supplier_invoice,
            tax_rate=req.tax_rate,
            vehicle_number=req.vehicle_number,
            driver_name=req.driver_name,
            warehouse_location=req.warehouse_location,
            invoice_date=req.invoice_date,
            notes=req.notes,
            username=ctx.username,
            user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
