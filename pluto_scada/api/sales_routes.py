"""
Sales, collection and returns — the accounting half of the plant.

Rules enforced here (see docs/PLAN_ACCOUNTING_AND_ADDITIVES_AR.md):

* An invoice always belongs to a customer and its status is DERIVED from the payments
  recorded against it: PAID / PARTIAL / CREDIT. Nothing is typed by hand.
* A finished batch is marked INVOICED when it appears on an invoice, so the
  "produced but not sold" view stays exact.
* Returns are recorded against the customer (and optionally the invoice) and the
  accountant decides per return whether the goods go back to the store or not.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import (
    local_now,
    local_today,
    local_today_date,
    parse_document_datetime,
)
from pluto_scada.services.inventory_service import invoiced_kg_by_lot
from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm


def _site_id(session):
    from pluto_scada.services.site_service import default_site_id

    return default_site_id(session)
from pluto_scada.db.models import (
    Customer,
    FinishedProduct,
    Material,
    ProductionBatch,
    RawMaterialStock,
    Recipe,
    SalesInvoice,
    SalesInvoiceItem,
    SalesPayment,
    SalesReturn,
    SalesReturnItem,
    JournalEntry,
    WorkOrder,
)
from pluto_scada.services import ledger_service as ledger
from pluto_scada.services import money as money_utils
from pluto_scada.services import period_service
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.idempotency import get_cached_response, store_response
from pluto_scada.services.code_generator import next_serial_code

router = APIRouter(prefix="/api", tags=["Sales, Collection & Returns"])


def _today() -> str:
    """The plant's accounting day (local time) — never UTC."""
    return local_today()


def _next_number(session: Session, prefix: str, model) -> str:
    """Sequential document number from the highest existing one (never reused, never typed)."""
    column = "invoice_number" if prefix == "INV" else "return_number"
    return next_serial_code(session, model, column, prefix, width=5, with_year=True)


def _doc_date(value: str | None, field_ar: str = "تاريخ المستند", *, allow_future: bool = False) -> str:
    """Accept only a real ISO date that is not in the future and not ancient."""
    if not value:
        return local_today()
    try:
        parsed = datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail=f"{field_ar} غير صحيح — الصيغة المطلوبة YYYY-MM-DD")
    today = local_today_date()
    if parsed > today and not allow_future:
        raise HTTPException(status_code=400, detail=f"{field_ar} لا يمكن أن يكون في المستقبل ({value})")
    if parsed.year < 2000:
        raise HTTPException(status_code=400, detail=f"{field_ar} أقدم من بداية النظام ({value})")
    return parsed.strftime("%Y-%m-%d")


def _default_vat_rate(session: Session) -> float:
    from pluto_scada.db.models import SystemSetting

    row = session.scalar(select(SystemSetting).where(SystemSetting.key == "vat_rate"))
    try:
        return max(0.0, min(100.0, float(row.value))) if row and row.value else 0.0
    except (TypeError, ValueError):
        return 0.0


def _invoice_status(total: float, paid: float) -> str:
    # A zero-value invoice (free sample, price correction) carries no debt at all.
    if total <= 0.01:
        return "PAID"
    if paid <= 0.0001:
        return "CREDIT"
    if paid + 0.0001 >= total:
        return "PAID"
    return "PARTIAL"


class InvoiceItemIn(BaseModel):
    finished_product_id: Optional[int] = None
    batch_id: Optional[int] = None
    description: Optional[str] = None
    # وحدة السطر: KG للكيلو (الافتراضي)، أو قطعة/لتر/متر للأصناف المعدودة.
    # الكمية تبقى في `qty_kg` كعمود واحد — ما يتغيّر هو **العنوان** الذي يُطبع فوقها.
    unit: str = "KG"
    qty_kg: float = Field(..., gt=0)
    unit_price: float = Field(..., ge=0)
    # خصم على السطر (مبلغ ثابت) يُخصم قبل الضريبة
    discount: float = Field(default=0.0, ge=0)


class InvoiceIn(BaseModel):
    customer_id: int
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    payment_terms: str = "CASH"  # CASH | CREDIT | PARTIAL
    discount: float = 0.0
    # ضريبة القيمة المضافة: النسبة تُدخل هنا، والمبلغ يُحسب آلياً
    tax_rate: Optional[float] = Field(default=None, ge=0, le=100)
    paid_now: float = 0.0
    payment_method: str = "CASH"
    notes: Optional[str] = None
    items: list[InvoiceItemIn] = Field(..., min_length=1)


class WorkOrderInvoiceLineIn(BaseModel):
    """One batch (or part of a batch) leaving the mill on this invoice."""

    finished_product_id: int
    qty_kg: float = Field(..., gt=0)
    unit_price: float = Field(..., ge=0)
    discount: float = 0.0


class WorkOrderInvoiceIn(BaseModel):
    customer_id: int
    work_order_id: Optional[int] = None
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    payment_terms: str = "CASH"  # CASH (paid now) | PARTIAL | CREDIT
    paid_now: float = 0.0
    payment_method: str = "CASH"
    tax_rate: Optional[float] = Field(default=None, ge=0, le=100)
    discount: float = 0.0
    notes: Optional[str] = None
    lines: list[WorkOrderInvoiceLineIn] = Field(..., min_length=1)


def _parse_paid_at(raw: Optional[str]) -> Optional[datetime]:
    """تاريخ التحصيل — يُقرأ بقاعدة موحّدة مع بقية المستندات."""
    try:
        return parse_document_datetime(raw, "تاريخ التحصيل")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class PaymentIn(BaseModel):
    amount: float = Field(..., gt=0)
    method: str = "CASH"  # CASH | BANK | CHEQUE
    reference: Optional[str] = None
    notes: Optional[str] = None
    # 2.10.8 — تاريخ التحصيل الفعلي (يوم استلام النقد، قد يسبق الإدخال).
    # كان الحقل يُرسَل ويُهمَل بصمت، فتُسجَّل كل دفعة بتاريخ **لحظة الإدخال**.
    paid_at: Optional[str] = None
    paid_date: Optional[str] = None


class ReturnItemIn(BaseModel):
    finished_product_id: Optional[int] = None
    description: str
    qty_kg: float = Field(..., gt=0)
    unit_price: float = 0.0


class ReturnIn(BaseModel):
    customer_id: int
    invoice_id: Optional[int] = None
    return_date: Optional[str] = None
    reason: Optional[str] = None
    restock: bool = True
    items: list[ReturnItemIn] = Field(..., min_length=1)


# --------------------------------------------------------------------------- #
# Invoices
# --------------------------------------------------------------------------- #
@router.get("/sales/profitability")
def sales_profitability_report(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    customer_id: Optional[int] = None,
    limit: int = 200,
    _ctx: AuthContext = Depends(require_any_perm("report.financial", "sales.manage", "recipe.cost")),
    session: Session = Depends(get_db),
):
    """ربحية كل فاتورة بتكلفة الإنتاج المجمّدة وقت البيع — تاريخ لا يتغيّر بتغيّر الأسعار."""
    from pluto_scada.services.costing_service import sales_profitability

    return sales_profitability(
        session,
        date_from=date_from,
        date_to=date_to,
        customer_id=customer_id,
        limit=limit,
    )


@router.get("/sales-invoices")
def list_invoices(
    customer_id: Optional[int] = None,
    status: Optional[str] = None,
    offset: int = 0,
    limit: int = 200,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
):
    stmt = select(SalesInvoice)
    if customer_id:
        stmt = stmt.where(SalesInvoice.customer_id == customer_id)
    if status:
        stmt = stmt.where(SalesInvoice.status == status)
    rows = session.scalars(
        stmt.order_by(SalesInvoice.id.desc()).offset(max(0, offset)).limit(max(1, min(limit, 500)))
    ).all()
    return [
        {
            "id": i.id,
            "invoice_number": i.invoice_number,
            "customer_id": i.customer_id,
            "customer_name": i.customer.name if i.customer else "—",
            "invoice_date": i.invoice_date,
            "due_date": i.due_date,
            "payment_terms": i.payment_terms,
            "total": round(i.total, 2),
            "paid_amount": round(i.paid_amount, 2),
            "remaining": round(i.total - i.paid_amount, 2),
            "status": i.status,
            "overdue": bool(i.due_date and i.status != "PAID" and i.due_date < _today()),
            "created_by": i.created_by,
        }
        for i in rows
    ]


@router.get("/sales-invoices/sellable-work-orders")
def sellable_work_orders(
    customer_id: Optional[int] = None,
    _ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
):
    """Work orders that still have finished product left to sell, with their batches.

    The operator picks "الطلب بتاع العميل فلان — 43 طن متبقي" instead of an internal
    order id, exactly like a paper delivery note.
    """
    stmt = select(WorkOrder).where(WorkOrder.status.notin_(("CANCELLED",)))
    if customer_id:
        stmt = stmt.where(WorkOrder.customer_id == customer_id)
    orders = session.scalars(stmt.order_by(WorkOrder.id.desc())).all()
    if not orders:
        return []

    lots = session.scalars(
        select(FinishedProduct).where(FinishedProduct.work_order_id.in_([o.id for o in orders]))
    ).all()
    sold = invoiced_kg_by_lot(session, [p.id for p in lots])
    lots_by_order: dict[int, list[FinishedProduct]] = {}
    for lot in lots:
        lots_by_order.setdefault(int(lot.work_order_id or 0), []).append(lot)

    out = []
    for wo in orders:
        wo_lots = sorted(lots_by_order.get(wo.id, []), key=lambda x: x.id)
        lot_rows = []
        available_total = 0.0
        for lot in wo_lots:
            produced = float(lot.quantity_kg or 0.0)
            lot_sold = round(sold.get(lot.id, 0.0), 3)
            available = round(max(0.0, produced - lot_sold), 3)
            available_total += available
            lot_rows.append(
                {
                    "finished_product_id": lot.id,
                    "batch_number": lot.batch.batch_number if lot.batch else lot.product_code,
                    "batch_id": lot.batch_id,
                    "production_date": lot.production_date,
                    "produced_kg": round(produced, 2),
                    "sold_kg": lot_sold,
                    "available_kg": available,
                    "unit_cost_per_kg": round(float(lot.unit_cost_per_kg or 0.0), 4),
                }
            )
        if available_total <= 0.001:
            continue
        out.append(
            {
                "work_order_id": wo.id,
                "order_number": wo.order_number,
                "customer_id": wo.customer_id,
                "customer_name": wo.customer.name if wo.customer else "",
                "recipe_id": wo.recipe_id,
                "recipe_name": wo.recipe.name if wo.recipe else "",
                "order_date": wo.created_at.strftime("%Y-%m-%d") if wo.created_at else "",
                "total_required_kg": round(float(wo.total_required_kg or 0.0), 2),
                "produced_kg": round(float(wo.actual_produced_kg or 0.0), 2),
                "delivered_kg": round(float(wo.delivered_kg or 0.0), 2),
                "remaining_kg": round(available_total, 2),
                "status": wo.status,
                "lots": lot_rows,
            }
        )
    return out


@router.post("/sales-invoices/from-work-order")
def create_invoice_from_work_order(
    req: WorkOrderInvoiceIn,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
):
    """Invoice N batches/tonnes out of a work order, then leave the rest sellable."""
    customer = session.get(Customer, req.customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="العميل غير موجود")

    wo = session.get(WorkOrder, req.work_order_id) if req.work_order_id else None
    if req.work_order_id and wo is None:
        raise HTTPException(status_code=404, detail="أمر التشغيل غير موجود")
    if wo is not None and wo.customer_id != customer.id:
        raise HTTPException(
            status_code=400,
            detail=(
                f"أمر التشغيل {wo.order_number} مسجّل للعميل "
                f"{wo.customer.name if wo.customer else 'بدون عميل'} — لا يمكن فوترته على عميل آخر"
            ),
        )

    items: list[InvoiceItemIn] = []
    for line in req.lines:
        lot = session.get(FinishedProduct, line.finished_product_id)
        if lot is None:
            raise HTTPException(status_code=404, detail="الباتشة/المنتج التام غير موجود")
        if wo is not None and lot.work_order_id not in (None, wo.id):
            raise HTTPException(
                status_code=400,
                detail=f"الباتشة {lot.batch.batch_number if lot.batch else lot.product_code} لا تنتمي لأمر التشغيل {wo.order_number}",
            )
        batch_label = lot.batch.batch_number if lot.batch else lot.product_code
        wo_label = wo.order_number if wo else (lot.work_order.order_number if lot.work_order else "")
        items.append(
            InvoiceItemIn(
                finished_product_id=lot.id,
                batch_id=lot.batch_id,
                qty_kg=line.qty_kg,
                unit_price=line.unit_price,
                discount=line.discount,
                description=f"{lot.recipe.name if lot.recipe else 'منتج تام'} — باتشة {batch_label}"
                + (f" — أمر {wo_label}" if wo_label else ""),
            )
        )
    if not items:
        raise HTTPException(status_code=400, detail="أضف بنداً واحداً على الأقل للفاتورة")

    return create_invoice(
        InvoiceIn(
            customer_id=req.customer_id,
            invoice_date=req.invoice_date,
            due_date=req.due_date,
            payment_terms=req.payment_terms,
            discount=req.discount,
            tax_rate=req.tax_rate,
            paid_now=req.paid_now,
            payment_method=req.payment_method,
            notes=req.notes,
            items=items,
        ),
        ctx,
        session,
        None,
    )


@router.post("/sales-invoices")
def create_invoice(
    req: InvoiceIn,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    if idempotency_key:
        replay = get_cached_response(session, "sales_invoice", idempotency_key)
        if replay is not None:
            return replay

    customer = session.get(Customer, req.customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="العميل غير موجود")

    if customer.account_status == "CLOSED":
        raise HTTPException(status_code=400, detail="حساب العميل مغلق — لا يمكن إصدار فاتورة عليه")
    if customer.account_status == "ON_HOLD":
        raise HTTPException(status_code=400, detail="حساب العميل موقوف مؤقتاً (ON_HOLD) — راجع المحاسب")

    invoice_date = _doc_date(req.invoice_date, "تاريخ الفاتورة")
    period_service.assert_open_http(session, invoice_date)

    # 2.10.7 — الاستحقاق يُشتق من شروط العميل لا يبقى فارغاً.
    #
    # كان `payment_terms_days` يُحفظ على العميل ولا يُستخدم أبداً: فاتورة آجلة لعميل
    # شروطه 30 يوماً تُسجَّل بـ due_date = NULL، وكل تقرير «متأخرات» يعتمد على
    # due_date فلا يراها أبداً — الذمة تبقى بلا استحقاق إلى الأبد.
    terms = req.payment_terms if req.payment_terms in ("CASH", "CREDIT", "PARTIAL") else "CASH"
    if req.due_date:
        due_date = _doc_date(req.due_date, "تاريخ الاستحقاق", allow_future=True)
    elif terms in ("CREDIT", "PARTIAL"):
        days = int(getattr(customer, "payment_terms_days", 0) or 0)
        due_date = (
            (date.fromisoformat(invoice_date) + timedelta(days=days)).isoformat()
            if days > 0
            else None
        )
    else:
        due_date = invoice_date  # نقدي: الاستحقاق تاريخ الفاتورة نفسه

    invoice = SalesInvoice(
        invoice_number=_next_number(session, "INV", SalesInvoice),
        site_id=_site_id(session),
        customer_id=customer.id,
        invoice_date=invoice_date,
        due_date=due_date,
        payment_terms=terms,
        discount=max(0.0, req.discount),
        notes=req.notes,
        created_by=ctx.username,
    )
    session.add(invoice)
    session.flush()

    subtotal = 0.0
    # Selling is measured in kilograms, not by a Boolean flag: a customer may take part
    # of a batch today and the rest later, so each line is checked against what is left.
    lot_ids = [it.finished_product_id for it in req.items if it.finished_product_id]
    sold_map = invoiced_kg_by_lot(session, [int(i) for i in lot_ids])
    pending: dict[int, float] = {}
    touched_lots: list[FinishedProduct] = []
    for it in req.items:
        fp = session.get(FinishedProduct, it.finished_product_id) if it.finished_product_id else None
        if fp is not None:
            produced = float(fp.quantity_kg or 0.0)
            already = sold_map.get(fp.id, 0.0) + pending.get(fp.id, 0.0)
            available = round(produced - already, 3)
            if float(it.qty_kg) > available + 0.001:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"الكمية المطلوبة ({it.qty_kg:g} كجم) أكبر من المتاح للبيع من الدفعة "
                        f"{fp.batch.batch_number if fp.batch else fp.product_code} — "
                        f"المتاح {max(0.0, available):g} كجم من أصل {produced:g} كجم"
                    ),
                )
            pending[fp.id] = pending.get(fp.id, 0.0) + float(it.qty_kg)
            touched_lots.append(fp)
        batch = session.get(ProductionBatch, it.batch_id) if it.batch_id else None
        desc = it.description or (f"منتج {fp.product_code}" if fp else (batch.batch_number if batch else "منتج تام"))
        line_gross = money_utils.mul(it.qty_kg, it.unit_price)
        line_discount = money_utils.money(min(money_utils.dec(it.discount or 0.0), money_utils.dec(line_gross)))
        line_total = money_utils.sub(line_gross, line_discount)
        subtotal = money_utils.total([subtotal, line_total])
        # تكلفة الإنتاج تُجمَّد على سطر الفاتورة وقت البيع: أي تحديث أسعار لاحق
        # لا يغيّر ربحية هذه الفاتورة ولا الفواتير السابقة.
        unit_cost = 0.0
        if fp is not None:
            unit_cost = float(fp.unit_cost_per_kg or 0.0)
            if unit_cost <= 0 and float(fp.quantity_kg or 0.0) > 0:
                unit_cost = round(float(fp.cost_total or 0.0) / float(fp.quantity_kg), 4)
        cost_line = money_utils.mul(it.qty_kg, unit_cost) if unit_cost > 0 else 0.0
        session.add(
            SalesInvoiceItem(
                invoice_id=invoice.id,
                finished_product_id=fp.id if fp else None,
                batch_id=batch.id if batch else None,
                description=desc,
                qty_kg=it.qty_kg,
                # وحدة معروفة فقط: ما عداها يُعدّ كجماً بدل أن يُطبع نص حر على الفاتورة.
                unit=(it.unit or "KG").strip() or "KG",
                unit_price=it.unit_price,
                discount=line_discount,
                total=line_total,
                unit_cost_snapshot=round(unit_cost, 4),
                cost_total=cost_line,
            )
        )
        if fp is not None:
            remaining_after = round(
                float(fp.quantity_kg or 0.0) - sold_map.get(fp.id, 0.0) - pending.get(fp.id, 0.0), 3
            )
            fp.sales_status = "INVOICED" if remaining_after <= 0.001 else "PARTIAL"
            fp.customer_id = customer.id

    net = money_utils.sub(subtotal, invoice.discount)
    if net < 0:
        raise HTTPException(status_code=400, detail="الخصم أكبر من إجمالي الفاتورة")

    # Credit limit: the deferred remainder may not push the account past its ceiling.
    credit_limit = float(customer.credit_limit or 0.0)
    if credit_limit > 0 and req.payment_terms in ("CREDIT", "PARTIAL"):
        open_balance = float(
            session.scalar(
                select(func.coalesce(func.sum(SalesInvoice.total - SalesInvoice.paid_amount), 0.0)).where(
                    SalesInvoice.customer_id == customer.id,
                    SalesInvoice.status.in_(("CREDIT", "PARTIAL")),
                )
            )
            or 0.0
        )
        new_remainder = round(net - max(0.0, req.paid_now), 2)
        if new_remainder > 0 and open_balance + new_remainder > credit_limit + 0.01:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"تجاوز الحد الائتماني للعميل: المستحق الحالي {open_balance:.2f} + المتبقي الجديد "
                    f"{new_remainder:.2f} > الحد {credit_limit:.2f} — حصّل جزءاً من الرصيد أو ارفع الحد"
                ),
            )
    vat_rate = req.tax_rate if req.tax_rate is not None else _default_vat_rate(session)
    tax_amount = money_utils.rate(net, vat_rate or 0.0)
    total = money_utils.total([net, tax_amount])
    invoice.subtotal = round(subtotal, 2)
    invoice.tax_rate = round(float(vat_rate or 0.0), 2)
    invoice.tax_amount = tax_amount
    invoice.total = total

    if req.paid_now > total + 0.01:
        raise HTTPException(
            status_code=400,
            detail=(
                f"المبلغ المدفوع ({req.paid_now:.2f}) أكبر من إجمالي الفاتورة ({total:.2f}) — "
                "سجّل الزيادة كدفعة مقدمة على الحساب أو صحّح المبلغ"
            ),
        )
    paid = round(max(0.0, req.paid_now), 2)
    payment_method = req.payment_method if req.payment_method in ("CASH", "BANK", "CHEQUE") else "CASH"
    if paid > 0:
        session.add(
            SalesPayment(
                invoice_id=invoice.id,
                amount=round(paid, 2),
                method=payment_method,
                paid_at=local_now(),
                received_by=ctx.username,
                notes="دفعة مع إصدار الفاتورة",
            )
        )
    invoice.paid_amount = round(paid, 2)
    invoice.status = _invoice_status(total, paid)

    # ---- double-entry: receivable / revenue / VAT, then cost of sales ----
    ledger.post_sales_invoice(
        session,
        invoice_id=invoice.id,
        invoice_number=invoice.invoice_number,
        invoice_date=invoice_date,
        net_amount=net,
        tax_amount=tax_amount,
        total=total,
        username=ctx.username,
    )
    if paid > 0:
        ledger.post_customer_payment(
            session,
            invoice_id=invoice.id,
            invoice_number=invoice.invoice_number,
            amount=paid,
            method=payment_method,
            paid_date=invoice_date,
            username=ctx.username,
        )
    # تكلفة المبيعات من السطور المحفوظة (مجموع cost_total المجمّد) — لا من قراءة حيّة
    saved_cost_rows = session.scalars(
        select(SalesInvoiceItem.cost_total).where(SalesInvoiceItem.invoice_id == invoice.id)
    ).all()
    cogs = money_utils.total(float(row or 0.0) for row in saved_cost_rows)
    ledger.post_cost_of_sales(
        session,
        invoice_id=invoice.id,
        invoice_number=invoice.invoice_number,
        invoice_date=invoice_date,
        cost=cogs,
        username=ctx.username,
    )

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CREATE_SALES_INVOICE",
        entity_type="SalesInvoice",
        entity_id=invoice.invoice_number,
        new_value={"customer": customer.name, "total": total, "paid": paid, "status": invoice.status},
    )
    response_payload = {
        "ok": True,
        "id": invoice.id,
        "invoice_number": invoice.invoice_number,
        "subtotal": invoice.subtotal,
        "discount": invoice.discount,
        "tax_rate": invoice.tax_rate,
        "tax_amount": invoice.tax_amount,
        "total": total,
        "cost_of_sales": cogs,
        "paid_amount": paid,
        "status": invoice.status,
    }
    if idempotency_key:
        store_response(session, "sales_invoice", idempotency_key, response_payload)
    return response_payload


@router.get("/sales-invoices/{invoice_id}")
def get_invoice(
    invoice_id: int,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
):
    i = session.get(SalesInvoice, invoice_id)
    if i is None:
        raise HTTPException(status_code=404, detail="الفاتورة غير موجودة")
    items = session.scalars(select(SalesInvoiceItem).where(SalesInvoiceItem.invoice_id == i.id)).all()
    pays = session.scalars(
        select(SalesPayment).where(SalesPayment.invoice_id == i.id).order_by(SalesPayment.id)
    ).all()
    returns = session.scalars(select(SalesReturn).where(SalesReturn.invoice_id == i.id)).all()
    return {
        "id": i.id,
        "invoice_number": i.invoice_number,
        "customer_id": i.customer_id,
        "customer_name": i.customer.name if i.customer else "—",
        "invoice_date": i.invoice_date,
        "due_date": i.due_date,
        "payment_terms": i.payment_terms,
        "subtotal": i.subtotal,
        "discount": i.discount,
        "total": i.total,
        "paid_amount": i.paid_amount,
        "remaining": round(i.total - i.paid_amount, 2),
        "status": i.status,
        "notes": i.notes,
        "created_by": i.created_by,
        "items": [
            {
                "id": x.id,
                "finished_product_id": x.finished_product_id,
                "description": x.description,
                "qty_kg": x.qty_kg,
                "unit_price": x.unit_price,
                "total": x.total,
            }
            for x in items
        ],
        "payments": [
            {
                "id": p.id,
                "amount": p.amount,
                "method": p.method,
                "reference": p.reference,
                "paid_at": p.paid_at.strftime("%Y-%m-%d %H:%M"),
                "received_by": p.received_by,
            }
            for p in pays
        ],
        "returns": [
            {
                "id": r.id,
                "return_number": r.return_number,
                "total_amount": r.total_amount,
                "return_date": r.return_date,
                "restock": r.restock,
            }
            for r in returns
        ],
    }


@router.get("/sales-invoices/{invoice_id}/payments")
def list_invoice_payments(
    invoice_id: int,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
):
    """سجل دفعات الفاتورة — لكل دفعة رقمها وطريقتها ومرجعها حتى تُطبع كسند تحصيل."""
    inv = session.get(SalesInvoice, invoice_id)
    if inv is None:
        raise HTTPException(status_code=404, detail="الفاتورة غير موجودة")
    rows = session.scalars(
        select(SalesPayment).where(SalesPayment.invoice_id == invoice_id).order_by(SalesPayment.id)
    ).all()
    return [
        {
            "id": p.id,
            "amount": p.amount,
            "method": p.method,
            "reference": p.reference,
            "paid_at": p.paid_at.strftime("%Y-%m-%d %H:%M"),
            "received_by": p.received_by,
            "notes": p.notes,
        }
        for p in rows
    ]


@router.post("/sales-invoices/{invoice_id}/payments")
def record_payment(
    invoice_id: int,
    req: PaymentIn,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    if idempotency_key:
        replay = get_cached_response(session, "sales_payment", idempotency_key)
        if replay is not None:
            return replay
    i = session.get(SalesInvoice, invoice_id)
    if i is None:
        raise HTTPException(status_code=404, detail="الفاتورة غير موجودة")
    if i.status == "CANCELLED":
        raise HTTPException(status_code=400, detail="الفاتورة ملغاة")
    period_service.assert_open_http(session, local_today())
    remaining = round(i.total - i.paid_amount, 2)
    if req.amount > remaining + 0.01:
        raise HTTPException(
            status_code=400,
            detail=f"قيمة الدفعة ({req.amount:.2f}) أكبر من المتبقي على الفاتورة ({remaining:.2f})",
        )
    # التاريخ المُدخل يُحترم: معامل صريح أو نص مقبول، وإلا وقت الإدخال.
    paid_at_dt = _parse_paid_at(req.paid_at or req.paid_date) or local_now()
    payment = SalesPayment(
        invoice_id=i.id,
        amount=round(req.amount, 2),
        method=req.method if req.method in ("CASH", "BANK", "CHEQUE") else "CASH",
        reference=req.reference,
        paid_at=paid_at_dt,
        received_by=ctx.username,
        notes=req.notes,
    )
    session.add(payment)
    session.flush()
    i.paid_amount = round(i.paid_amount + req.amount, 2)
    i.status = _invoice_status(i.total, i.paid_amount)
    ledger.post_customer_payment(
        session,
        invoice_id=i.id,
        invoice_number=i.invoice_number,
        amount=round(req.amount, 2),
        method=req.method,
        paid_date=paid_at_dt.date().isoformat(),
        username=ctx.username,
    )
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="RECORD_SALES_PAYMENT",
        entity_type="SalesInvoice",
        entity_id=i.invoice_number,
        new_value={"amount": req.amount, "paid_total": i.paid_amount, "status": i.status},
    )
    payload = {
        "ok": True,
        "payment_id": payment.id,
        "paid_amount": i.paid_amount,
        "remaining": round(i.total - i.paid_amount, 2),
        "status": i.status,
    }
    if idempotency_key:
        store_response(session, "sales_payment", idempotency_key, payload)
    return payload


# --------------------------------------------------------------------------- #
# Returns
# --------------------------------------------------------------------------- #
def _remaining_returnable(session: Session, invoice_id: int) -> dict[int | None, float]:
    """Manual lines share the None bucket; linked lots cannot be substituted for one another."""
    sold = dict(session.execute(select(SalesInvoiceItem.finished_product_id, func.sum(SalesInvoiceItem.qty_kg))
        .where(SalesInvoiceItem.invoice_id == invoice_id).group_by(SalesInvoiceItem.finished_product_id)).all())
    returned = session.execute(select(SalesReturnItem.finished_product_id, func.sum(SalesReturnItem.qty_kg))
        .join(SalesReturn, SalesReturn.id == SalesReturnItem.return_id)
        .where(SalesReturn.invoice_id == invoice_id, SalesReturn.status != "CANCELLED")
        .group_by(SalesReturnItem.finished_product_id))
    for lot_id, qty in returned:
        sold[lot_id] = sold.get(lot_id, 0.0) - float(qty)
    return sold


def _refresh_sale_status(session: Session, lot_ids: set[int]) -> None:
    session.flush()
    sold = invoiced_kg_by_lot(session, list(lot_ids))
    for lot_id in lot_ids:
        lot = session.get(FinishedProduct, lot_id)
        if lot:
            net = sold.get(lot_id, 0.0)
            if net > lot.quantity_kg + 0.001:
                raise HTTPException(400, "الكمية المرتجعة بيعت بالفعل — عالج المستند اللاحق أولاً")
            lot.sales_status = "IN_STOCK" if net <= 0.001 else ("INVOICED" if net >= lot.quantity_kg - 0.001 else "PARTIAL")


def _return_line_unit(session: Session, invoice, finished_product_id) -> str:
    """وحدة سطر المرتجع من الفاتورة الأصلية (KG إن لم تُعرف).

    تُقرأ بـSELECT مباشر لا بالعلاقة: الاعتماد على `invoice.items` يعتمد على
    تحميلها في الجلسة، وقد لا تكون محمَّلة فيسقط الورق إلى «كجم» بصمت.
    """
    if invoice is None or finished_product_id is None:
        return "KG"
    unit = session.execute(
        select(SalesInvoiceItem.unit)
        .where(
            SalesInvoiceItem.invoice_id == invoice.id,
            SalesInvoiceItem.finished_product_id == finished_product_id,
        )
        .limit(1)
    ).scalar()
    return (unit or "KG").strip() or "KG"


@router.post("/sales-returns")
def create_return(
    req: ReturnIn,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
):
    customer = session.get(Customer, req.customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail="العميل غير موجود")
    invoice = session.get(SalesInvoice, req.invoice_id) if req.invoice_id else None

    if req.invoice_id is not None:
        if invoice is None or invoice.customer_id != customer.id or invoice.status == "CANCELLED":
            raise HTTPException(400, "فاتورة البيع الأصلية ليست فاتورة سارية لهذا العميل")
        remaining = _remaining_returnable(session, invoice.id)
        for item in req.items:
            key = item.finished_product_id
            remaining[key] = remaining.get(key, 0.0) - item.qty_kg
            if remaining[key] < -0.001:
                raise HTTPException(400, "كمية المرتجع تتجاوز المتاح من بنود الفاتورة الأصلية")

    return_date = _doc_date(req.return_date, "تاريخ المرتجع")
    period_service.assert_open_http(session, return_date)
    ret = SalesReturn(
        return_number=_next_number(session, "RET", SalesReturn),
        invoice_id=invoice.id if invoice else None,
        customer_id=customer.id,
        return_date=return_date,
        reason=req.reason,
        restock=bool(req.restock),
        created_by=ctx.username,
    )
    session.add(ret)
    session.flush()

    total_amount = 0.0
    total_qty = 0.0
    for it in req.items:
        line_total = money_utils.mul(it.qty_kg, it.unit_price)
        total_amount = money_utils.total([total_amount, line_total])
        total_qty += it.qty_kg
        fp = session.get(FinishedProduct, it.finished_product_id) if it.finished_product_id else None
        if fp is not None and req.restock:
            fp.sales_status = "IN_STOCK"
        elif fp is not None:
            fp.sales_status = "RETURNED"
        session.add(
            SalesReturnItem(
                return_id=ret.id,
                finished_product_id=fp.id if fp else None,
                description=it.description,
                qty_kg=it.qty_kg,
                # الوحدة ترث وحدة السطر الأصلي: مرتجع 12 قطعة فلتر ليس 12 كجماً
                unit=_return_line_unit(session, invoice, fp.id if fp else None),
                unit_price=it.unit_price,
                total=line_total,
            )
        )

    if invoice:
        _refresh_sale_status(session, {it.finished_product_id for it in req.items if it.finished_product_id})
    ret.total_amount = round(total_amount, 2)
    ret.total_qty_kg = round(total_qty, 2)

    # VAT reversal is proportional to the original invoice rate (0 when no tax was charged)
    vat_rate = float(invoice.tax_rate or 0.0) if invoice is not None else 0.0
    net_amount, tax_amount = money_utils.vat_split(total_amount, vat_rate)
    restock_cost = 0.0
    for it in req.items:
        if it.finished_product_id and req.restock:
            fp_r = session.get(FinishedProduct, it.finished_product_id)
            if fp_r is not None:
                restock_cost += float(it.qty_kg) * float(fp_r.unit_cost_per_kg or 0.0)
    ledger.post_sales_return(
        session,
        return_id=ret.id,
        return_number=ret.return_number,
        return_date=ret.return_date,
        net_amount=net_amount,
        tax_amount=tax_amount,
        restock_cost=round(restock_cost, 2),
        username=ctx.username,
    )
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CREATE_SALES_RETURN",
        entity_type="SalesReturn",
        entity_id=ret.return_number,
        new_value={"customer": customer.name, "amount": ret.total_amount, "restock": ret.restock},
    )
    return {
        "ok": True,
        "id": ret.id,
        "return_number": ret.return_number,
        "total_amount": ret.total_amount,
        "restock": ret.restock,
        "message_ar": "تم تسجيل المرتجع" + (" وإرجاعه للمخزن" if ret.restock else " بدون إرجاع للمخزن"),
    }


@router.post("/sales-returns/{return_id}/cancel")
def cancel_return(
    return_id: int,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
    reason: Optional[str] = Body(default=None, embed=True, max_length=200),
):
    """Cancel a credit note with reversing entries — history is never deleted."""
    ret = session.get(SalesReturn, return_id)
    if ret is None:
        raise HTTPException(status_code=404, detail="المرتجع غير موجود")
    if ret.status == "CANCELLED":
        raise HTTPException(status_code=400, detail="المرتجع ملغى بالفعل")
    period_service.assert_open_http(session, ret.return_date)

    reversed_numbers = []
    for entry in session.scalars(
        select(JournalEntry).where(
            JournalEntry.source_id == ret.id,
            JournalEntry.source_type.in_(("SALES_RETURN", "SALES_RETURN_STOCK")),
        )
    ).all():
        rev = ledger.reverse_entry(
            session, entry, reason=reason or f"إلغاء المرتجع {ret.return_number}", username=ctx.username
        )
        if rev is not None:
            reversed_numbers.append(rev.entry_number)

    affected_lots = set(session.scalars(select(SalesReturnItem.finished_product_id)
        .where(SalesReturnItem.return_id == ret.id, SalesReturnItem.finished_product_id.is_not(None))))
    old_status = ret.status
    ret.status = "CANCELLED"
    _refresh_sale_status(session, affected_lots)

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CANCEL_SALES_RETURN",
        entity_type="SalesReturn",
        entity_id=ret.return_number,
        old_value={"status": old_status, "total_amount": ret.total_amount},
        new_value={"status": "CANCELLED", "reason": reason, "reversing_entries": reversed_numbers},
    )
    return {
        "ok": True,
        "id": ret.id,
        "return_number": ret.return_number,
        "status": ret.status,
        "reversing_entries": reversed_numbers,
        "message_ar": "أُلغي المرتجع بقيد عكسي — لم يُحذف أي مستند",
    }


@router.get("/sales-returns")
def list_returns(
    customer_id: Optional[int] = None,
    offset: int = 0,
    limit: int = 100,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
):
    stmt = select(SalesReturn)
    if customer_id:
        stmt = stmt.where(SalesReturn.customer_id == customer_id)
    rows = session.scalars(
        stmt.order_by(SalesReturn.id.desc()).offset(max(0, offset)).limit(max(1, min(limit, 300)))
    ).all()
    return [
        {
            "id": r.id,
            "return_number": r.return_number,
            "customer_id": r.customer_id,
            "customer_name": session.get(Customer, r.customer_id).name if r.customer_id else "—",
            "invoice_id": r.invoice_id,
            "return_date": r.return_date,
            "total_amount": r.total_amount,
            "total_qty_kg": r.total_qty_kg,
            "restock": r.restock,
            "reason": r.reason,
            "status": r.status,
            "created_by": r.created_by,
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# Customer statement & accounting overview
# --------------------------------------------------------------------------- #
@router.get("/customers/{customer_id}/statement")
def customer_statement(
    customer_id: int,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
):
    c = session.get(Customer, customer_id)
    if c is None:
        raise HTTPException(status_code=404, detail="العميل غير موجود")
    invoices = session.scalars(
        select(SalesInvoice).where(SalesInvoice.customer_id == c.id).order_by(SalesInvoice.id)
    ).all()
    returns = session.scalars(
        select(SalesReturn).where(SalesReturn.customer_id == c.id).order_by(SalesReturn.id)
    ).all()

    live_invoices = [i for i in invoices if i.status != "CANCELLED"]
    live_returns = [r for r in returns if r.status != "CANCELLED"]

    invoiced = round(sum(i.total for i in live_invoices), 2)
    collected = round(sum(i.paid_amount for i in live_invoices), 2)
    returned = round(sum(r.total_amount for r in live_returns), 2)
    balance = round(invoiced - collected - returned, 2)

    # Four overdue buckets plus «لم يحلّ بعد», and the plant-local date (never UTC).
    ages = {"not_due": 0.0, "0-30": 0.0, "31-60": 0.0, "61-90": 0.0, "90+": 0.0}
    today = date.fromisoformat(local_today())
    for i in live_invoices:
        remaining = i.total - i.paid_amount
        if remaining <= 0.01:
            continue
        try:
            base = datetime.strptime(i.due_date or i.invoice_date, "%Y-%m-%d").date()
        except ValueError:
            base = today
        days = (today - base).days
        if days < 0:
            ages["not_due"] += remaining
        elif days <= 30:
            ages["0-30"] += remaining
        elif days <= 60:
            ages["31-60"] += remaining
        elif days <= 90:
            ages["61-90"] += remaining
        else:
            ages["90+"] += remaining

    return {
        "customer_id": c.id,
        "customer_name": c.name,
        "phone": c.phone,
        "invoiced_total": invoiced,
        "collected_total": collected,
        "returns_total": returned,
        "balance": balance,
        "credit_limit": float(c.credit_limit or 0.0),
        "credit_available": round(max(0.0, float(c.credit_limit or 0.0) - balance), 2) if float(c.credit_limit or 0.0) > 0 else None,
        "aging": {k: round(v, 2) for k, v in ages.items()},
        "invoices": [
            {
                "id": i.id,
                "invoice_number": i.invoice_number,
                "invoice_date": i.invoice_date,
                "total": i.total,
                "paid_amount": i.paid_amount,
                "remaining": round(i.total - i.paid_amount, 2),
                "status": i.status,
            }
            for i in invoices
        ],
        "returns": [
            {"id": r.id, "return_number": r.return_number, "return_date": r.return_date, "total_amount": r.total_amount}
            for r in returns
        ],
    }


@router.post("/sales-invoices/{invoice_id}/cancel")
def cancel_invoice(
    invoice_id: int,
    ctx: AuthContext = Depends(require_perm("sales.manage")),
    session: Session = Depends(get_db),
    reason: Optional[str] = Body(default=None, embed=True, max_length=200),
):
    """Cancel an invoice that has no collected money: a reversing entry instead of deletion."""
    i = session.get(SalesInvoice, invoice_id)
    if i is None:
        raise HTTPException(status_code=404, detail="الفاتورة غير موجودة")
    if i.status == "CANCELLED":
        raise HTTPException(status_code=400, detail="الفاتورة ملغاة بالفعل")
    if round(i.paid_amount or 0.0, 2) > 0.01:
        raise HTTPException(
            status_code=400,
            detail=(
                "لا يمكن إلغاء فاتورة عليها دفعات محصّلة — سجّل مرتجعاً كاملاً بدلاً منها "
                "لأن المال دخل الخزينة فعلاً"
            ),
        )
    if session.scalar(select(SalesReturn.id).where(SalesReturn.invoice_id == i.id, SalesReturn.status != "CANCELLED").limit(1)):
        raise HTTPException(400, "ألغِ المرتجع المرتبط أولاً حتى لا ينعكس الرصيد مرتين")
    period_service.assert_open_http(session, i.invoice_date)

    entries = session.scalars(
        select(JournalEntry)
        .where(JournalEntry.source_id == i.id, JournalEntry.source_type.in_(("SALES_INVOICE", "COGS")))
        .order_by(JournalEntry.id)
    ).all()
    reversed_numbers = []
    for entry in entries:
        rev = ledger.reverse_entry(
            session, entry, reason=reason or f"إلغاء الفاتورة {i.invoice_number}", username=ctx.username
        )
        if rev is not None:
            reversed_numbers.append(rev.entry_number)

    affected_lots = set(session.scalars(select(SalesInvoiceItem.finished_product_id)
        .where(SalesInvoiceItem.invoice_id == i.id, SalesInvoiceItem.finished_product_id.is_not(None))))
    old_status = i.status
    i.status = "CANCELLED"
    _refresh_sale_status(session, affected_lots)

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="CANCEL_SALES_INVOICE",
        entity_type="SalesInvoice",
        entity_id=i.invoice_number,
        old_value={"status": old_status, "total": i.total},
        new_value={"status": "CANCELLED", "reason": reason, "reversing_entries": reversed_numbers},
    )
    return {
        "ok": True,
        "id": i.id,
        "invoice_number": i.invoice_number,
        "status": i.status,
        "reversing_entries": reversed_numbers,
        "message_ar": "أُلغيت الفاتورة بقيد عكسي — لم يُحذف أي مستند من التاريخ المحاسبي",
    }


@router.get("/accounting/stock-overview")
def stock_overview(
    ctx: AuthContext = Depends(require_any_perm("recipe.cost", "report.financial", "sales.manage")),
    session: Session = Depends(get_db),
):
    """The «open the system and see it» view: raw material, produced-not-sold, sales totals."""
    mats = session.scalars(select(Material).where(Material.is_active.is_(True))).all()
    stocks = session.scalars(select(RawMaterialStock).where(RawMaterialStock.is_simulated.is_(False))).all()
    stock_by_mat: dict[int, float] = {}
    for st in stocks:
        stock_by_mat[st.material_id] = stock_by_mat.get(st.material_id, 0.0) + st.current_qty_kg

    raw_rows = []
    for m in mats:
        qty = round(stock_by_mat.get(m.id, 0.0), 3)
        price = m.avg_cost_per_kg or 0.0
        raw_rows.append(
            {
                "id": m.id,
                "code": m.code,
                "name": m.name,
                "kind": "OIL" if m.is_oil_liquid else ("MANUAL_ADDITIVE" if m.is_manual_micro else "BASE"),
                "qty": qty,
                "unit": m.unit,
                "price": price,
                "value": round(qty * price, 2),
                "low": qty <= (m.min_stock_kg or 0),
            }
        )

    produced = session.scalars(
        select(FinishedProduct).where(
            FinishedProduct.is_simulated.is_(False), FinishedProduct.sales_status == "IN_STOCK"
        )
    ).all()
    not_sold = [
        {
            "id": p.id,
            "product_code": p.product_code,
            "recipe": p.recipe.name if p.recipe else "—",
            "batch_id": p.batch_id,
            "customer": p.customer.name if p.customer else None,
            "production_date": p.production_date,
            "qty_kg": p.quantity_kg,
            "delivery_status": p.delivery_status,
        }
        for p in produced
    ]

    live = SalesInvoice.status != "CANCELLED"
    invoiced = session.scalar(select(func.coalesce(func.sum(SalesInvoice.total), 0.0)).where(live)) or 0.0
    collected = session.scalar(select(func.coalesce(func.sum(SalesInvoice.paid_amount), 0.0)).where(live)) or 0.0
    returned = session.scalar(
        select(func.coalesce(func.sum(SalesReturn.total_amount), 0.0))
        .join(SalesInvoice, SalesInvoice.id == SalesReturn.invoice_id, isouter=True)
        .where((SalesReturn.invoice_id.is_(None)) | (SalesInvoice.status != "CANCELLED"))
    ) or 0.0

    return {
        "raw_materials": raw_rows,
        "raw_totals": {
            "BASE": round(sum(r["value"] for r in raw_rows if r["kind"] == "BASE"), 2),
            "MANUAL_ADDITIVE": round(sum(r["value"] for r in raw_rows if r["kind"] == "MANUAL_ADDITIVE"), 2),
            "OIL": round(sum(r["value"] for r in raw_rows if r["kind"] == "OIL"), 2),
        },
        "produced_not_sold": not_sold,
        "produced_not_sold_kg": round(sum(p["qty_kg"] for p in not_sold), 2),
        "sales": {
            "invoiced_total": round(invoiced, 2),
            "collected_total": round(collected, 2),
            "returns_total": round(returned, 2),
            "outstanding": round(invoiced - collected - returned, 2),
        },
    }


@router.get("/accounting/batch-trace/{batch_id}")
def batch_trace(
    batch_id: int,
    ctx: AuthContext = Depends(require_any_perm("recipe.cost", "report.production", "report.financial")),
    session: Session = Depends(get_db),
):
    """Full batch identity: customer, recipe, operator, shift, work order + additive breakdown."""
    from pluto_scada.db.models import BatchConsumption, Operator, Shift, WorkOrder

    b = session.get(ProductionBatch, batch_id)
    if b is None:
        raise HTTPException(status_code=404, detail="الباتشة غير موجودة")

    cons = session.scalars(select(BatchConsumption).where(BatchConsumption.batch_id == b.id)).all()
    components = []
    for c in cons:
        components.append(
            {
                "material": c.material.name if c.material else "—",
                "dosing_type": c.dosing_type or "AUTO_HOPPER",
                "planned_kg": c.planned_qty_kg,
                "actual_kg": c.actual_qty_kg,
                "unit_cost": c.unit_cost_per_kg,
                "total_cost": c.total_cost,
            }
        )
    manual = [c for c in components if c["dosing_type"] == "MANUAL_ADD"]
    wo = session.get(WorkOrder, b.work_order_id) if b.work_order_id else None
    shift = session.get(Shift, b.shift_id) if b.shift_id else None
    op = session.get(Operator, b.operator_id) if b.operator_id else None
    recipe = session.get(Recipe, b.recipe_id) if b.recipe_id else None

    return {
        "batch_number": b.batch_number,
        "production_date": b.production_date,
        "status": b.status,
        "customer": session.get(Customer, b.customer_id).name if b.customer_id else None,
        "recipe_code": recipe.code if recipe else None,
        "recipe_name": recipe.name if recipe else None,
        "product": recipe.name if recipe else None,
        "work_order": wo.order_number if wo else None,
        "work_order_issued_by": wo.created_by if wo else None,
        "shift": shift.name_ar if shift else None,
        "operator": b.operator_name or (op.name if op else None),
        "target_kg": b.target_weight_kg,
        "actual_kg": b.actual_output_weight_kg,
        "oil_kg": b.oil_quantity_kg,
        "components": components,
        "manual_additives": manual,
        "manual_additives_kg": round(sum(c["actual_kg"] for c in manual), 3),
        "total_cost": round(sum(c["total_cost"] for c in components), 2),
    }