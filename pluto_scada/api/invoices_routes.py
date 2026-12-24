"""مركز الفواتير (2.10.0) — **جدول واحد** لكل مستند مالي للعميل، و**نموذج واحد** لإصداره.

المبدأ الذي بُني عليه الملف:

* **القراءة مُجمَّعة**: مسار واحد (`GET /api/invoices`) يقرأ من الجداول القائمة
  (`sales_invoices` · `toll_fee_invoices` · `sales_returns`) ويعيد صفوفاً موحّدة.
  الفلترة تحدث هنا (SQL + تصفية على الحقول المحسوبة) فيفلتر المستخدم لا الكود.
* **الكتابة مُوجَّهة**: `POST /api/invoices` يستقبل الاختيارات الأربعة
  (نوع العميل · نوع المستند · نوع الدفع · العميل) ويُنادي **نفس دوال اليوم**
  (`create_invoice` · `create_return` · `toll_service.create_fee_invoice` ·
  `toll_service.invoice_material_supplies`). لا معادلة محاسبية جديدة في هذا الملف،
  ولا مسار قيد ثانٍ، ولا احتمال رقمين مختلفين لنفس المستند.
* **لا حذف ولا تغيير للبيانات**: هذا الملف يُنشئ ويقرأ فقط ما تسمح به الخدمات القائمة.
"""

from __future__ import annotations

import io
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm
from pluto_scada.timeutil import local_today
from pluto_scada.db.models import Customer, FinishedProduct, SalesInvoice, SalesReturn, TollFeeInvoice

router = APIRouter(prefix="/api", tags=["Invoices Hub"])

# الفواتير تحمل أسعاراً وأرصدة: تُقرأ بصلاحيات المال فقط — لا المخازن ولا المراقب العام.
READ_PERMS = ("sales.manage", "toll.invoice", "report.financial")

DOC_TYPES: dict[str, str] = {
    "SALES": "فاتورة مبيعات",
    "TOLL_FEE": "فاتورة أجرة تصنيع",
    "TOLL_MATERIAL": "فاتورة خامات تصنيع",
    "RETURN": "مرتجع مبيعات",
}

PAY_STATUS_AR: dict[str, str] = {
    "PAID": "مدفوعة",
    "PARTIAL": "مدفوعة جزئياً",
    "CREDIT": "آجلة",
    "CANCELLED": "ملغاة",
    "RETURNED": "مرتجع",
}


def customer_kind(customer: Optional[Customer]) -> str:
    """نوع العميل كما يراه المحاسب: عميل مصنع أو عميل تصنيع لدى الغير."""
    if customer is None:
        return "PLANT"
    return "TOLL" if (customer.customer_type or "").upper() in ("TOLL", "BOTH") else "PLANT"


def _print_url(doc_type: str, doc_id: int) -> str:
    if doc_type == "SALES":
        return f"/api/documents/sales-invoice/{doc_id}"
    if doc_type in ("TOLL_FEE", "TOLL_MATERIAL"):
        return f"/api/documents/toll-invoice/{doc_id}"
    return f"/api/documents/sales-return/{doc_id}"


def _row(
    *,
    doc_type: str,
    doc_id: int,
    number: str,
    date_value: str,
    customer: Optional[Customer],
    total: float,
    paid: float,
    status: str,
    due_date: Optional[str] = None,
    extra: Optional[dict] = None,
) -> dict:
    total = round(float(total or 0.0), 2)
    paid = round(float(paid or 0.0), 2)
    remaining = 0.0 if doc_type == "RETURN" else round(total - paid, 2)
    today = local_today()
    overdue = bool(
        doc_type != "RETURN"
        and status in ("CREDIT", "PARTIAL")
        and due_date
        and due_date < today
    )
    row = {
        "doc_type": doc_type,
        "doc_type_ar": DOC_TYPES.get(doc_type, doc_type),
        "id": doc_id,
        "number": number,
        "date": date_value or "",
        "due_date": due_date,
        "customer_id": customer.id if customer else None,
        "customer_name": customer.name if customer else "—",
        "customer_type": ("TOLL" if doc_type.startswith("TOLL_") else "PLANT")
        if customer and customer.customer_type == "BOTH" else customer_kind(customer),
        "total": total,
        "paid": paid,
        "remaining": remaining,
        "pay_status": status,
        "pay_status_ar": PAY_STATUS_AR.get(status, status),
        "overdue": overdue,
        "print_url": _print_url(doc_type, doc_id),
        "can_pay": doc_type != "RETURN" and status in ("CREDIT", "PARTIAL") and remaining > 0.009,
        # لا مسار إلغاء لفواتير التصنيع بعد — الواجهة لا تعرض ما لا يعمل
        "can_cancel": status != "CANCELLED" and doc_type in ("SALES", "RETURN"),
        "is_return": doc_type == "RETURN",
        "signed_total": -total if doc_type == "RETURN" else total,
    }
    if extra:
        row.update(extra)
    return row


def _load_rows(
    session: Session,
    *,
    customer_id: Optional[int],
    date_from: Optional[str],
    date_to: Optional[str],
    include_cancelled: bool,
) -> list[dict]:
    rows: list[dict] = []
    cache: dict[int, Optional[Customer]] = {}

    def _cust(cid: Optional[int]) -> Optional[Customer]:
        if not cid:
            return None
        if cid not in cache:
            cache[cid] = session.get(Customer, cid)
        return cache[cid]

    # ---- 1. فواتير المبيعات (عملاء المصنع) ----
    stmt = select(SalesInvoice)
    if customer_id:
        stmt = stmt.where(SalesInvoice.customer_id == customer_id)
    if date_from:
        stmt = stmt.where(SalesInvoice.invoice_date >= date_from)
    if date_to:
        stmt = stmt.where(SalesInvoice.invoice_date <= date_to)
    for inv in session.scalars(stmt).all():
        rows.append(
            _row(
                doc_type="SALES",
                doc_id=inv.id,
                number=inv.invoice_number,
                date_value=inv.invoice_date,
                customer=_cust(inv.customer_id),
                total=inv.total,
                paid=inv.paid_amount,
                status=inv.status,
                due_date=inv.due_date,
                extra={"payment_terms": inv.payment_terms, "tax": round(float(inv.tax_amount or 0.0), 2)},
            )
        )

    # ---- 2. فواتير التصنيع لدى الغير (أجرة · خامات) ----
    stmt = select(TollFeeInvoice)
    if customer_id:
        stmt = stmt.where(TollFeeInvoice.customer_id == customer_id)
    if date_from:
        stmt = stmt.where(TollFeeInvoice.invoice_date >= date_from)
    if date_to:
        stmt = stmt.where(TollFeeInvoice.invoice_date <= date_to)
    for inv in session.scalars(stmt).all():
        kind = (inv.kind or "FEE").upper()
        rows.append(
            _row(
                doc_type="TOLL_MATERIAL" if kind == "MATERIAL" else "TOLL_FEE",
                doc_id=inv.id,
                number=inv.invoice_number,
                date_value=inv.invoice_date,
                customer=_cust(inv.customer_id),
                total=inv.total,
                paid=inv.paid_amount,
                status=inv.status,
                extra={
                    "qty_kg": round(float(inv.qty_kg or 0.0), 3),
                    "tax": round(float(inv.tax_amount or 0.0), 2),
                },
            )
        )

    # ---- 3. مرتجعات المبيعات ----
    stmt = select(SalesReturn)
    if customer_id:
        stmt = stmt.where(SalesReturn.customer_id == customer_id)
    if date_from:
        stmt = stmt.where(SalesReturn.return_date >= date_from)
    if date_to:
        stmt = stmt.where(SalesReturn.return_date <= date_to)
    for ret in session.scalars(stmt).all():
        status = "CANCELLED" if (ret.status or "").upper() == "CANCELLED" else "RETURNED"
        rows.append(
            _row(
                doc_type="RETURN",
                doc_id=ret.id,
                number=ret.return_number,
                date_value=ret.return_date,
                customer=_cust(ret.customer_id),
                total=ret.total_amount,
                paid=0.0,
                status=status,
                extra={
                    "qty_kg": round(float(ret.total_qty_kg or 0.0), 3),
                    "restock": bool(ret.restock),
                    "source_invoice_id": ret.invoice_id,
                },
            )
        )

    rows.sort(key=lambda r: (r["date"] or "", r["id"]), reverse=True)
    return rows


def _filter_rows(
    rows: list[dict],
    *,
    doc_type: Optional[str],
    customer_type: Optional[str],
    pay_status: Optional[str],
    q: Optional[str],
) -> list[dict]:
    out = rows
    if doc_type and doc_type.upper() != "ALL":
        wanted = {t.strip().upper() for t in doc_type.split(",") if t.strip()}
        out = [r for r in out if r["doc_type"] in wanted]
    if customer_type and customer_type.upper() != "ALL":
        ct = customer_type.upper()
        out = [r for r in out if r["customer_type"] == ct]
    if pay_status and pay_status.upper() != "ALL":
        ps = pay_status.upper()
        if ps == "OVERDUE":
            out = [r for r in out if r["overdue"]]
        elif ps == "COLLECTED":
            out = [r for r in out if r["paid"] > 0 and r["pay_status"] != "CANCELLED"]
        elif ps == "OPEN":
            out = [r for r in out if r["pay_status"] in ("CREDIT", "PARTIAL")]
        else:
            out = [r for r in out if r["pay_status"] == ps]
    if q:
        needle = q.strip().lower()
        out = [
            r
            for r in out
            if needle in (r["number"] or "").lower() or needle in (r["customer_name"] or "").lower()
        ]
    return out


def _summary(rows: list[dict]) -> dict:
    live = [r for r in rows if r["pay_status"] != "CANCELLED"]
    invoiced = sum(r["total"] for r in live if not r["is_return"])
    returns = sum(r["total"] for r in live if r["is_return"])
    paid = sum(r["paid"] for r in live if not r["is_return"])
    by_type: dict[str, dict] = {}
    for r in rows:
        bucket = by_type.setdefault(
            r["doc_type"], {"doc_type_ar": r["doc_type_ar"], "count": 0, "total": 0.0}
        )
        bucket["count"] += 1
        bucket["total"] = round(bucket["total"] + r["total"], 2)
    return {
        "count": len(rows),
        "invoiced": round(invoiced, 2),
        "returns": round(returns, 2),
        "net": round(invoiced - returns, 2),
        "paid": round(paid, 2),
        # 2.10.6 — المستحق = الصافي − المدفوع (المرتجعات تُنقِص الذمة، لا تُضاف إليها).
        #
        # كان المستحق يجمع `remaining` لغير المرتجعات فقط، بينما الصافي يخصم المرتجعات،
        # فكانت المعادلة المحاسبية لا تُقفل: المدفوع + المستحق = الصافي + المرتجعات
        # (فارق 6,869.25 جنيهاً في بيانات العرض = مجموع المرتجعات الثلاث).
        # والأسوأ أن الرقم كان يخالف دفتر الأستاذ: حساب العملاء (1100) يسجّل 3,809,585.66
        # بينما هذه البطاقة تقول 3,816,454.91 — رقم يختلف عن الدفاتر بلا سبب.
        # الآن: 3,254,996.86 + 3,809,585.66 = 7,064,582.52 = الصافي، ومطابق للدفتر.
        "outstanding": round(round(invoiced - returns, 2) - paid, 2),
        "overdue": round(sum(r["remaining"] for r in live if r["overdue"]), 2),
        "by_type": by_type,
        "open_count": sum(1 for r in live if r["pay_status"] in ("CREDIT", "PARTIAL")),
        "currency": "EGP",
    }


# --------------------------------------------------------------------------- #
# القراءة
# --------------------------------------------------------------------------- #
@router.get("/invoices")
def list_invoices(
    doc_type: Optional[str] = None,
    customer_type: Optional[str] = None,
    customer_id: Optional[int] = None,
    pay_status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = 300,
    offset: int = 0,
    _ctx: AuthContext = Depends(require_any_perm(*READ_PERMS)),
    session: Session = Depends(get_db),
):
    """جدول الفواتير الواحد — كل مستند مالي للعميل مرة واحدة بالضبط."""
    rows = _load_rows(
        session,
        customer_id=customer_id,
        date_from=date_from,
        date_to=date_to,
        include_cancelled=True,
    )
    filtered = _filter_rows(
        rows,
        doc_type=doc_type,
        customer_type=customer_type,
        pay_status=pay_status,
        q=q,
    )
    limit = max(1, min(int(limit or 300), 2000))
    offset = max(0, int(offset or 0))
    page = filtered[offset : offset + limit]
    from pluto_scada.api.sales_routes import _default_vat_rate

    return {
        "default_sales_vat": _default_vat_rate(session),
        "rows": page,
        "count": len(filtered),
        "returned": len(page),
        "offset": offset,
        "limit": limit,
        "summary": _summary(filtered),
        "doc_types": [{"key": k, "label": v} for k, v in DOC_TYPES.items()],
        "today": local_today(),
    }


@router.get("/invoices/customers")
def invoice_customers(
    _ctx: AuthContext = Depends(require_any_perm(*READ_PERMS)),
    session: Session = Depends(get_db),
):
    """قائمة العملاء مقسومة بنوعها — تُغذّي القائمة المنسدلة في النموذج الواحد."""
    rows = session.scalars(select(Customer).order_by(Customer.name)).all()
    return [
        {
            "id": c.id,
            "name": c.name,
            "code": c.code,
            "customer_type": customer_kind(c),
            "raw_type": c.customer_type,
            "account_status": c.account_status,
        }
        for c in rows
    ]


def _excel_bytes(rows: list[dict], summary: dict) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "الفواتير"
    ws.sheet_view.rightToLeft = True

    headers = [
        "رقم المستند",
        "نوع المستند",
        "نوع العميل",
        "العميل",
        "التاريخ",
        "الاستحقاق",
        "الإجمالي",
        "المدفوع",
        "المتبقي",
        "الحالة",
        "متأخرة",
    ]
    ws.append(headers)
    head_fill = PatternFill("solid", fgColor="0B3D5C")
    for col in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center")

    for r in rows:
        ws.append(
            [
                r["number"],
                r["doc_type_ar"],
                "تصنيع لدى الغير" if r["customer_type"] == "TOLL" else "عميل مصنع",
                r["customer_name"],
                r["date"],
                r["due_date"] or "",
                r["signed_total"],
                r["paid"],
                r["remaining"],
                r["pay_status_ar"],
                "نعم" if r["overdue"] else "",
            ]
        )

    # Identifiers and customer names must remain literal even when they begin with '='.
    for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
        for cell in row:
            if cell.data_type == "f":
                cell.data_type = "s"
    ws.append([])
    ws.append(["الإجمالي", "", "", "", "", "", summary["net"], summary["paid"], summary["outstanding"], "", ""])
    last = ws.max_row
    for col in range(1, len(headers) + 1):
        ws.cell(row=last, column=col).font = Font(bold=True)

    widths = [16, 20, 18, 30, 12, 12, 14, 14, 14, 14, 9]
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    for row in ws.iter_rows(min_row=2, min_col=7, max_col=9):
        for cell in row:
            cell.number_format = "#,##0.00"

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


@router.get("/invoices/export.xlsx")
def export_invoices(
    doc_type: Optional[str] = None,
    customer_type: Optional[str] = None,
    customer_id: Optional[int] = None,
    pay_status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    q: Optional[str] = None,
    _ctx: AuthContext = Depends(require_any_perm(*READ_PERMS)),
    session: Session = Depends(get_db),
):
    """تصدير **نفس الجدول المفلتر** إلى إكسل — لا تقرير ثانٍ ولا أرقام أخرى."""
    rows = _filter_rows(
        _load_rows(session, customer_id=customer_id, date_from=date_from, date_to=date_to, include_cancelled=True),
        doc_type=doc_type,
        customer_type=customer_type,
        pay_status=pay_status,
        q=q,
    )
    payload = _excel_bytes(rows, _summary(rows))
    filename = f"invoices-{local_today()}.xlsx"
    return Response(
        content=payload,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# --------------------------------------------------------------------------- #
# الكتابة — نموذج واحد يوزّع على الخدمات القائمة
# --------------------------------------------------------------------------- #
class HubLineIn(BaseModel):
    finished_product_id: Optional[int] = None
    description: Optional[str] = None
    qty_kg: float = Field(..., gt=0)
    unit_price: float = Field(default=0.0, ge=0)
    discount: float = Field(default=0.0, ge=0)


class HubInvoiceIn(BaseModel):
    customer_id: int
    customer_type: Optional[str] = None  # PLANT | TOLL — تحقّق فقط، لا يغيّر الحساب
    doc_type: str  # SALES | RETURN | TOLL_FEE | TOLL_MATERIAL
    payment_mode: str = "CASH"  # CASH | PARTIAL | CREDIT
    paid_now: float = Field(default=0.0, ge=0)
    payment_method: str = "CASH"
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    tax_rate: Optional[float] = Field(default=None, ge=0, le=100)
    discount: float = Field(default=0.0, ge=0)
    notes: Optional[str] = None

    lines: list[HubLineIn] = Field(default_factory=list)

    # --- مرتجع ---
    invoice_id: Optional[int] = None
    return_reason: Optional[str] = None
    restock: bool = True

    # --- تصنيع لدى الغير ---
    toll_work_order_id: Optional[int] = None
    fee_per_kg: Optional[float] = None
    material_id: Optional[int] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None


def _require(ctx: AuthContext, perm: str, doc_type: str) -> None:
    if perm not in ctx.permissions:
        raise HTTPException(
            status_code=403,
            detail=(
                f"ليس لديك صلاحية ({perm}) لإصدار ({DOC_TYPES.get(doc_type, doc_type)}) "
                f"— الدور الحالي: {ctx.role_name_ar}"
            ),
        )


def _normalize_mode(mode: str) -> str:
    m = (mode or "CASH").strip().upper()
    if m not in ("CASH", "PARTIAL", "CREDIT"):
        raise HTTPException(400, "نوع الدفع غير معروف")
    return m


@router.post("/invoices")
def create_document(
    req: HubInvoiceIn,
    ctx: AuthContext = Depends(require_any_perm("sales.manage", "toll.invoice")),
    session: Session = Depends(get_db),
):
    """إصدار **أي** مستند مالي للعميل من نموذج واحد.

    الاختيارات الأربعة تُوجّه الطلب إلى الدالة الموجودة أصلاً لذلك المستند:
    لا يوجد هنا حساب ضريبة ولا قيد، بل استدعاء لنفس الكود المُختبَر.
    """
    doc_type = (req.doc_type or "").strip().upper()
    if doc_type not in DOC_TYPES:
        raise HTTPException(status_code=400, detail=f"نوع مستند غير معروف: {req.doc_type}")

    customer = session.get(Customer, req.customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="العميل غير موجود")

    # تحقّق «نوع العميل»: يمنع إصدار فاتورة مبيعات على عميل تصنيع بالخطأ
    if req.customer_type and req.customer_type.strip().upper() in ("PLANT", "TOLL"):
        actual = customer_kind(customer)
        if customer.customer_type != "BOTH" and actual != req.customer_type.strip().upper():
            raise HTTPException(
                status_code=400,
                detail=(
                    f"العميل «{customer.name}» مسجّل كـ"
                    f"{'عميل تصنيع لدى الغير' if actual == 'TOLL' else 'عميل مصنع'} — "
                    "غيّر نوع العميل في القائمة أو راجع بطاقته"
                ),
            )

    mode = _normalize_mode(req.payment_mode)
    if doc_type != "RETURN" and mode == "PARTIAL" and req.paid_now <= 0:
        raise HTTPException(400, "أدخل المبلغ المحصل للسداد الجزئي")

    # ---------------------------------------------------------------- بيع
    if doc_type == "SALES":
        _require(ctx, "sales.manage", doc_type)
        if not req.lines:
            raise HTTPException(status_code=400, detail="أضف بنداً واحداً على الأقل للفاتورة")
        from pluto_scada.api.sales_routes import InvoiceIn, InvoiceItemIn, PaymentIn, create_invoice, record_payment

        lots = {}
        for line in req.lines:
            if line.finished_product_id is not None:
                lot = session.get(FinishedProduct, line.finished_product_id)
                if not lot or (lot.work_order and lot.work_order.customer_id not in (None, customer.id)):
                    raise HTTPException(400, "الباتشة ليست ضمن أوامر هذا العميل")
                lots[lot.id] = lot
        payload = InvoiceIn(
            customer_id=req.customer_id,
            invoice_date=req.invoice_date,
            due_date=req.due_date,
            payment_terms={"CASH": "CASH", "PARTIAL": "PARTIAL", "CREDIT": "CREDIT"}[mode],
            discount=req.discount,
            tax_rate=req.tax_rate,
            payment_method=req.payment_method,
            paid_now=req.paid_now if mode == "PARTIAL" else 0.0,
            notes=req.notes,
            items=[
                InvoiceItemIn(
                    finished_product_id=line.finished_product_id,
                    batch_id=lots[line.finished_product_id].batch_id if line.finished_product_id else None,
                    description=line.description,
                    qty_kg=line.qty_kg,
                    unit_price=line.unit_price,
                    discount=line.discount,
                )
                for line in req.lines
            ],
        )
        result = create_invoice(payload, ctx, session, None)
        collected = float(result["paid_amount"])
        if mode == "CASH":
            amount = round(float(result["total"]), 2)
            if amount > 0:
                record_payment(
                    invoice_id=result["id"],
                    req=PaymentIn(
                        amount=amount,
                        method=req.payment_method,
                        notes="تحصيل من نموذج الفاتورة الموحّد",
                    ),
                    ctx=ctx,
                    session=session,
                    idempotency_key=None,
                )
                collected = amount
        return {
            "ok": True,
            "doc_type": doc_type,
            "doc_type_ar": DOC_TYPES[doc_type],
            "id": result["id"],
            "number": result["invoice_number"],
            "total": result["total"],
            "collected": collected,
            "remaining": round(float(result["total"]) - collected, 2),
            "print_url": _print_url(doc_type, result["id"]),
            "message_ar": f"أُصدرت {DOC_TYPES[doc_type]} {result['invoice_number']}",
        }

    # ------------------------------------------------------------- مرتجع
    if doc_type == "RETURN":
        _require(ctx, "sales.manage", doc_type)
        if not req.lines:
            raise HTTPException(status_code=400, detail="أضف بنداً واحداً على الأقل للمرتجع")
        from pluto_scada.api.sales_routes import ReturnIn, ReturnItemIn, create_return

        payload = ReturnIn(
            customer_id=req.customer_id,
            invoice_id=req.invoice_id,
            return_date=req.invoice_date,
            reason=req.return_reason or req.notes,
            restock=bool(req.restock),
            items=[
                ReturnItemIn(
                    finished_product_id=line.finished_product_id,
                    description=line.description or "مرتجع",
                    qty_kg=line.qty_kg,
                    unit_price=line.unit_price,
                )
                for line in req.lines
            ],
        )
        result = create_return(payload, ctx, session)
        return {
            "ok": True,
            "doc_type": doc_type,
            "doc_type_ar": DOC_TYPES[doc_type],
            "id": result["id"],
            "number": result["return_number"],
            "total": result["total_amount"],
            "collected": 0.0,
            "remaining": 0.0,
            "print_url": _print_url(doc_type, result["id"]),
            "message_ar": result["message_ar"],
        }

    # ------------------------------------------- تصنيع لدى الغير: أجرة
    if doc_type == "TOLL_FEE":
        _require(ctx, "toll.invoice", doc_type)
        from pluto_scada.services import toll_service

        try:
            inv = toll_service.create_fee_invoice(
                session,
                customer_id=req.customer_id,
                work_order_id=req.toll_work_order_id,
                qty_kg=req.lines[0].qty_kg if req.lines else 0.0,
                fee_per_kg=req.fee_per_kg if req.fee_per_kg is not None else (req.lines[0].unit_price if req.lines else None),
                tax_rate=req.tax_rate or 0.0,
                invoice_date=req.invoice_date,
                username=ctx.username,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        collected = _collect_toll(session, ctx, inv, req, mode)
        return {
            "ok": True,
            "doc_type": doc_type,
            "doc_type_ar": DOC_TYPES[doc_type],
            "id": inv.id,
            "number": inv.invoice_number,
            "total": round(float(inv.total), 2),
            "collected": collected,
            "remaining": round(float(inv.total) - collected, 2),
            "print_url": _print_url(doc_type, inv.id),
            "message_ar": f"أُصدرت {DOC_TYPES[doc_type]} {inv.invoice_number}",
        }

    # ------------------------------------------- تصنيع لدى الغير: خامات
    _require(ctx, "toll.invoice", doc_type)
    from pluto_scada.services import toll_service

    try:
        result = toll_service.invoice_material_supplies(
            session,
            customer_id=req.customer_id,
            material_id=req.material_id,
            date_from=req.date_from,
            date_to=req.date_to,
            tax_rate=req.tax_rate or 0.0,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    invoice_id = int(result.get("id") or result.get("invoice_id") or 0)
    total = float(result.get("total") or 0.0)
    collected = 0.0
    if invoice_id and mode in ("CASH", "PARTIAL"):
        inv = session.get(TollFeeInvoice, invoice_id)
        if inv is not None:
            collected = _collect_toll(session, ctx, inv, req, mode)
    return {
        "ok": True,
        "doc_type": doc_type,
        "doc_type_ar": DOC_TYPES[doc_type],
        "id": invoice_id,
        "number": result.get("invoice_number") or "",
        "total": round(total, 2),
        "collected": collected,
        "remaining": round(total - collected, 2),
        "print_url": _print_url(doc_type, invoice_id) if invoice_id else "",
        "message_ar": result.get("message_ar") or f"أُصدرت {DOC_TYPES[doc_type]}",
    }


def _collect_toll(session, ctx: AuthContext, inv, req: HubInvoiceIn, mode: str) -> float:
    """تحصيل فاتورة تصنيع داخل نفس النموذج — بنفس دالة التحصيل القائمة."""
    from pluto_scada.services import toll_service

    if mode == "CREDIT":
        return 0.0
    amount = round(float(inv.total) - float(inv.paid_amount or 0.0), 2) if mode == "CASH" else round(
        float(req.paid_now), 2
    )
    if amount > inv.total - inv.paid_amount + 0.001:
        raise HTTPException(400, "المبلغ المدفوع أكبر من إجمالي الفاتورة")
    if amount <= 0.009:
        return 0.0
    try:
        toll_service.pay_fee_invoice(
            session,
            invoice_id=inv.id,
            amount=amount,
            method=req.payment_method,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return amount
