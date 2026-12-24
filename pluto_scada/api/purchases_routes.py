"""مركز المشتريات (2.10.0) — **جدول واحد** لأوامر الشراء وفواتير الموردين، و**نموذج واحد**.

نفس مبدأ مركز الفواتير: القراءة مُجمَّعة من `purchase_orders` و`supplier_invoices`،
والكتابة تُوجَّه إلى دوال اليوم (`procurement.create_purchase_order` ودوال فاتورة
المورد القائمة). لا مطابقة ثلاثية جديدة هنا ولا معادلة ثانية.
"""

from __future__ import annotations

import io
from datetime import date as Day
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm
from pluto_scada.db.models import (
    Material,
    PurchaseOrder,
    PurchaseOrderItem,
    Supplier,
    SupplierInvoice,
)
from pluto_scada.services import procurement_service as procurement
from pluto_scada.timeutil import local_today

router = APIRouter(prefix="/api", tags=["Purchases Hub"])

READ_PERMS = ("purchase.view", "purchase.manage", "report.financial")

DOC_TYPES = {"PO": "أمر شراء", "SUPPLIER_INVOICE": "فاتورة مورد"}


class PurchaseFilters(BaseModel):
    doc_type: Literal["ALL", "PO", "SUPPLIER_INVOICE"] = "ALL"
    supplier_id: Optional[int] = None
    status: Optional[str] = None
    unmatched: bool = False
    date_from: Optional[Day] = None
    date_to: Optional[Day] = None
    q: str = ""


def _documents(session: Session, filters: PurchaseFilters) -> dict:
    if filters.date_from and filters.date_to and filters.date_to < filters.date_from:
        raise HTTPException(400, "نهاية الفترة تسبق بدايتها")
    rows = []
    for kind, model, number, day in (
        ("PO", PurchaseOrder, PurchaseOrder.po_number, PurchaseOrder.order_date),
        (
            "SUPPLIER_INVOICE",
            SupplierInvoice,
            SupplierInvoice.invoice_number,
            SupplierInvoice.invoice_date,
        ),
    ):
        if filters.doc_type not in ("ALL", kind) or (
            filters.unmatched and kind == "PO"
        ):
            continue
        # Read scalar columns only: listing documents must not eagerly load their lines.
        is_po = kind == "PO"
        columns = [
            model.id,
            number,
            day,
            Supplier.id,
            Supplier.name,
            model.total,
            model.tax_amount,
            model.status,
            PurchaseOrder.expected_date if is_po else SupplierInvoice.match_status,
        ]
        stmt = (
            select(*columns)
            .select_from(model)
            .join(Supplier, Supplier.id == model.supplier_id)
        )
        if filters.supplier_id is not None:
            stmt = stmt.where(Supplier.id == filters.supplier_id)
        if filters.status:
            stmt = stmt.where(model.status == filters.status.upper())
        if filters.unmatched:
            stmt = stmt.where(SupplierInvoice.match_status != "MATCHED")
        if filters.date_from:
            stmt = stmt.where(func.date(day) >= filters.date_from.isoformat())
        if filters.date_to:
            stmt = stmt.where(func.date(day) <= filters.date_to.isoformat())
        if filters.q.strip():
            term = filters.q.strip().lower()
            stmt = stmt.where(
                or_(
                    func.lower(number).contains(term, autoescape=True),
                    func.lower(Supplier.name).contains(term, autoescape=True),
                )
            )
        for pk, num, dt, sid, name, total, tax, status, extra in session.execute(stmt):
            match = None if is_po else extra
            rows.append(
                dict(
                    row_key=f"{kind}:{pk}",
                    doc_type=kind,
                    doc_type_ar=DOC_TYPES[kind],
                    id=pk,
                    number=num,
                    date=dt.date().isoformat(),
                    supplier_id=sid,
                    supplier_name=name,
                    total=total,
                    tax=tax,
                    status=status,
                    status_ar=procurement.STATUS_AR.get(status, status),
                    expected=extra.date().isoformat() if is_po and extra else None,
                    match_status=match,
                    match_ar=procurement.STATUS_AR.get(match, match),
                    print_url=f"/api/documents/{'purchase-order' if is_po else 'supplier-invoice'}/{pk}",
                )
            )
    rows.sort(key=lambda r: (r["date"], r["id"], r["doc_type"]), reverse=True)
    return {
        "rows": rows,
        "count": len(rows),
        "today": local_today(),
        "doc_types": [{"key": k, "label": v} for k, v in DOC_TYPES.items()],
        "summary": {
            "count": len(rows),
            "ordered": round(
                sum(
                    r["total"]
                    for r in rows
                    if r["doc_type"] == "PO" and r["status"] != "CANCELLED"
                ),
                2,
            ),
            "invoiced": round(
                sum(
                    r["total"]
                    for r in rows
                    if r["doc_type"] == "SUPPLIER_INVOICE" and r["status"] != "REJECTED"
                ),
                2,
            ),
            "pending_approval": sum(r["status"] == "PENDING" for r in rows),
            "unmatched": sum(r["match_status"] not in (None, "MATCHED") for r in rows),
            "by_type": {k: sum(r["doc_type"] == k for r in rows) for k in DOC_TYPES},
        },
    }


@router.get("/purchases")
def list_purchases(
    filters: PurchaseFilters = Depends(),
    _ctx: AuthContext = Depends(require_any_perm(*READ_PERMS)),
    session: Session = Depends(get_db),
):
    return _documents(session, filters)


@router.get("/purchases/order-lines")
def order_line_options(
    _ctx: AuthContext = Depends(require_any_perm(*READ_PERMS, "inventory.manage")),
    session: Session = Depends(get_db),
):
    """Keys for the receipt/invoice selectors, independent of the currently filtered table."""
    stmt = (
        select(
            PurchaseOrder.id.label("po_id"),
            PurchaseOrder.po_number,
            PurchaseOrder.status,
            PurchaseOrder.supplier_id,
            PurchaseOrderItem.id,
            PurchaseOrderItem.material_id,
            Material.name.label("material"),
            PurchaseOrderItem.qty_kg,
            PurchaseOrderItem.unit_price,
            PurchaseOrderItem.received_qty_kg,
        )
        .select_from(PurchaseOrderItem)
        .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderItem.po_id)
        .join(Material, Material.id == PurchaseOrderItem.material_id)
        .where(PurchaseOrder.status.in_(("APPROVED", "PARTIALLY_RECEIVED", "RECEIVED")))
        .order_by(PurchaseOrder.id.desc(), PurchaseOrderItem.id)
    )
    return [dict(row) for row in session.execute(stmt).mappings()]


@router.get("/purchases/suppliers")
def purchase_suppliers(
    _ctx: AuthContext = Depends(require_any_perm(*READ_PERMS)),
    session: Session = Depends(get_db),
):
    rows = session.scalars(select(Supplier).order_by(Supplier.name)).all()
    return [
        {"id": s.id, "name": s.name, "code": s.code, "is_active": bool(s.is_active)}
        for s in rows
    ]


def _excel(rows: list[dict], summary: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "المشتريات"
    ws.sheet_view.rightToLeft = True
    headers = [
        "رقم المستند",
        "النوع",
        "المورد",
        "التاريخ",
        "الإجمالي",
        "الحالة",
        "المطابقة",
    ]
    ws.append(headers)
    for col in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0B3D5C")
        c.alignment = Alignment(horizontal="center")
    for row_number, r in enumerate(rows, 2):
        ws.append(
            [
                r["number"],
                r["doc_type_ar"],
                r["supplier_name"],
                r["date"],
                r["total"],
                r["status_ar"],
                r["match_ar"] or "",
            ]
        )
        for cell in ws[row_number]:
            if cell.data_type == "f":
                cell.data_type = (
                    "s"  # document numbers and supplier names are literal text
                )
    ws.append([])
    ws.append(["إجمالي الأوامر", "", "", "", summary["ordered"], "", ""])
    ws.append(["إجمالي الفواتير", "", "", "", summary["invoiced"], "", ""])
    for w, idx in zip([18, 18, 28, 12, 14, 18, 14], range(1, 8)):
        ws.column_dimensions[get_column_letter(idx)].width = w
    for row in ws.iter_rows(min_row=2, min_col=5, max_col=5):
        for cell in row:
            cell.number_format = "#,##0.00"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@router.get("/purchases/export.xlsx")
def export_purchases(
    filters: PurchaseFilters = Depends(),
    _ctx: AuthContext = Depends(require_any_perm(*READ_PERMS)),
    session: Session = Depends(get_db),
):
    data = _documents(session, filters)
    payload = _excel(data["rows"], data["summary"])
    return Response(
        content=payload,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="purchases-{local_today()}.xlsx"'
        },
    )


class HubPurchaseLine(BaseModel):
    material_id: Optional[int] = None
    po_item_id: Optional[int] = None
    description: Optional[str] = None
    qty_kg: float = Field(gt=0, allow_inf_nan=False)
    unit_price: float = Field(ge=0, allow_inf_nan=False)


class HubPurchaseIn(BaseModel):
    doc_type: Literal["PO", "SUPPLIER_INVOICE"]
    supplier_id: int
    tax_rate: float = Field(default=0, ge=0, le=100)
    date: Optional[Day] = None
    expected_date: Optional[Day] = None
    invoice_number: Optional[str] = None
    po_id: Optional[int] = None
    notes: Optional[str] = None
    approve_now: bool = False
    items: list[HubPurchaseLine] = Field(min_length=1)


@router.post("/purchases")
def create_purchase_document(
    req: HubPurchaseIn,
    ctx: AuthContext = Depends(require_any_perm("purchase.manage")),
    session: Session = Depends(get_db),
):
    common = dict(
        supplier_id=req.supplier_id,
        tax_rate=req.tax_rate,
        items=[i.model_dump() for i in req.items],
        username=ctx.username,
        user_role=ctx.role_code,
    )
    try:
        if req.doc_type == "PO":
            po = procurement.create_purchase_order(
                session,
                **common,
                expected_date=str(req.expected_date or ""),
                order_date=str(req.date or ""),
                notes=req.notes,
                approve_now=req.approve_now,
            )
            return {
                "ok": True,
                "doc_type": "PO",
                "id": po.id,
                "number": po.po_number,
                "message_ar": "أُنشئ أمر الشراء",
            }
        if req.po_id is not None and session.get(PurchaseOrder, req.po_id) is None:
            raise ValueError("أمر الشراء غير موجود")
        for item in req.items:
            if item.po_item_id is not None or req.po_id is not None:
                line = (
                    session.get(PurchaseOrderItem, item.po_item_id)
                    if item.po_item_id
                    else None
                )
                if (
                    not line
                    or line.po_id != req.po_id
                    or item.material_id not in (None, line.material_id)
                ):
                    raise ValueError("اختر بنداً من أمر الشراء نفسه")
            elif item.material_id is None and not (item.description or "").strip():
                raise ValueError("اختر الخامة أو أدخل وصف البند")
            elif (
                item.material_id is not None
                and session.get(Material, item.material_id) is None
            ):
                raise ValueError("الخامة غير موجودة")
        inv = procurement.create_supplier_invoice(
            session,
            **common,
            invoice_number=req.invoice_number or "",
            invoice_date=str(req.date or ""),
            po_id=req.po_id,
        )
        return {
            "ok": True,
            "doc_type": req.doc_type,
            "id": inv.id,
            "number": inv.invoice_number,
            "match": inv.match_status,
            "message_ar": "سُجّلت فاتورة المورد",
        }
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
