"""Toll manufacturing API — ownership balances on the plant's single material master.

Scope split (deliberate, because the shop floor must not read the customers' books):

* ``toll.execute`` — the machine operator: his own released orders and what they need,
  nothing about balances, prices, invoices or other customers.
* ``toll.view``    — supervisors, warehouse, accounting: balances, variance, statements.
* ``toll.manage``  — customer material receipts, recipes and work orders (warehouse acts).
* ``toll.invoice`` — fee/material invoices and collections (money acts).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.db.models import (
    Customer,
    CustomerMaterial,
    CustomerMaterialIssue,
    CustomerMaterialReceipt,
    CustomerRecipe,
    Material,
    RawMaterialStock,
    TollCollection,
    TollFeeInvoice,
    TollWorkOrder,
)
from pluto_scada.services import toll_service

router = APIRouter(prefix="/api", tags=["toll-manufacturing"])

TOLL_READ = require_any_perm("toll.view", "toll.manage")
TOLL_WRITE = require_perm("toll.manage")
# الفوترة والتحصيل مالٌ لا مخزون: صلاحية مستقلة حتى لا يُصدر فاتورة من يستلم الخامة.
TOLL_BILL = require_perm("toll.invoice")
TOLL_RUN = require_any_perm("toll.manage", "toll.execute")


# --------------------------------------------------------------------------- #
# Request models
# --------------------------------------------------------------------------- #
class RecipeItemIn(BaseModel):
    material_id: int
    qty_per_batch_kg: float = Field(..., gt=0)


class CustomerRecipeIn(BaseModel):
    customer_id: int
    name: str
    batch_size_kg: float = Field(..., gt=0)
    fee_per_ton: float = Field(default=0.0, ge=0)
    note: Optional[str] = None
    items: list[RecipeItemIn] = Field(..., min_length=1)


class ReceiptIn(BaseModel):
    customer_id: int
    material_id: int
    qty_kg: float = Field(..., gt=0)
    received_at: Optional[str] = None
    vehicle_number: Optional[str] = None
    driver_name: Optional[str] = None
    note: Optional[str] = None


class WorkOrderIn(BaseModel):
    customer_id: int
    # 2.0.0: التركيبة تأتي من سجل التركيبات القياسية (recipe_id). وcustomer_recipe_id باقٍ
    # للتوافق مع أي عميل خارجي يتعامل مع النسخ المرجعية المحفوظة.
    recipe_id: Optional[int] = None
    customer_recipe_id: Optional[int] = None
    qty_required_kg: float = Field(..., gt=0)
    fee_per_kg: Optional[float] = None
    note: Optional[str] = None


class IssueIn(BaseModel):
    material_id: int
    qty_kg: float = Field(..., ge=0)


class ProduceIn(BaseModel):
    produced_kg: Optional[float] = None
    batch_ref: Optional[str] = None
    # None = احترم القرار المحفوظ على أمر الشغل (coverage_policy) بدل فرض «التوقف» على كل أمر
    shortfall_policy: Optional[str] = None
    plant_price_per_kg: Optional[float] = None
    plant_supply_tax_rate: float = 0.0
    actual_items: list[IssueIn] = []


class FeeInvoiceIn(BaseModel):
    customer_id: int
    toll_work_order_id: Optional[int] = None
    qty_kg: float = Field(..., gt=0)
    fee_per_kg: Optional[float] = None
    tax_rate: float = 0.0
    invoice_date: Optional[str] = None


class CollectionIn(BaseModel):
    amount: float = Field(..., gt=0)
    method: str = "CASH"
    collected_at: Optional[str] = None
    reference: Optional[str] = None
    note: Optional[str] = None
    invoice_id: Optional[int] = None
    attachment: Optional[str] = None  # data URL (base64) لصورة إشعار التحويل
    attachment_name: Optional[str] = None


# --------------------------------------------------------------------------- #
# Overview / master data
# --------------------------------------------------------------------------- #
@router.get("/toll/overview")
def toll_overview(
    _ctx: AuthContext = Depends(TOLL_READ), session: Session = Depends(get_db)
):
    return toll_service.overview(session)


@router.get("/toll/customers")
def toll_customers(
    include_all: bool = True,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    """العملاء من السجل الرئيسي (TABLE واحدة) مع وسم من له حساب تصنيع لدى الغير."""
    rows = session.scalars(select(Customer).order_by(Customer.name)).all()
    toll_ids = {
        cid
        for cid in session.scalars(select(CustomerMaterial.customer_id).distinct()).all()
        if cid
    }
    out = []
    for c in rows:
        is_toll = c.id in toll_ids or getattr(c, "customer_type", "") == "TOLL"
        if not include_all and not is_toll:
            continue
        out.append(
            {
                "id": c.id,
                "code": c.code,
                "name": c.name,
                "phone": c.phone,
                "address": c.address,
                "contact_person": c.contact_person,
                "customer_type": getattr(c, "customer_type", "RETAIL"),
                "is_toll": is_toll,
            }
        )
    return out


@router.get("/toll/plant-materials")
def plant_materials(
    _ctx: AuthContext = Depends(TOLL_READ), session: Session = Depends(get_db)
):
    """خامات المصنع نفسها (لا جدول ثانٍ): تُختار منها خامة العميل منها أو من مخزوننا."""
    rows = session.scalars(select(Material).where(Material.is_active.is_(True)).order_by(Material.name)).all()
    stock: dict[int, float] = {}
    for stk in session.scalars(
        select(RawMaterialStock).where(RawMaterialStock.is_simulated.is_(False))
    ).all():
        stock[stk.material_id] = round(stock.get(stk.material_id, 0.0) + float(stk.current_qty_kg or 0.0), 3)
    return [
        {
            "id": m.id,
            "code": m.code,
            "name": m.name,
            "unit": m.unit,
            "storage_location": m.storage_location,
            "avg_cost_per_kg": float(m.avg_cost_per_kg or 0.0),
            "plant_stock_kg": stock.get(m.id, 0.0),
        }
        for m in rows
    ]


@router.get("/toll/materials")
def ownership_accounts(
    customer_id: Optional[int] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    return toll_service.balances(session, customer_id)


# --------------------------------------------------------------------------- #
# Receipts
# --------------------------------------------------------------------------- #
@router.post("/toll/receipts")
def receive_customer_material(
    req: ReceiptIn,
    ctx: AuthContext = Depends(TOLL_WRITE),
    session: Session = Depends(get_db),
):
    try:
        rcpt = toll_service.receive(
            session,
            customer_id=req.customer_id,
            material_id=req.material_id,
            qty_kg=req.qty_kg,
            received_at=req.received_at,
            vehicle_number=req.vehicle_number,
            driver_name=req.driver_name,
            note=req.note,
            username=ctx.username,
        )
        return {
            "ok": True,
            "id": rcpt.id,
            "receipt_number": rcpt.receipt_number,
            "qty_kg": rcpt.qty_kg,
            "balance_kg": toll_service.material_balance(session, rcpt.customer_material_id),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/toll/receipts")
def list_receipts(
    customer_id: Optional[int] = None,
    limit: int = 200,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    stmt = (
        select(CustomerMaterialReceipt, CustomerMaterial)
        .join(CustomerMaterial, CustomerMaterial.id == CustomerMaterialReceipt.customer_material_id)
        .order_by(CustomerMaterialReceipt.id.desc())
        .limit(max(1, min(500, limit)))
    )
    if customer_id:
        stmt = stmt.where(CustomerMaterial.customer_id == customer_id)
    return [
        {
            "id": r.id,
            "receipt_number": r.receipt_number,
            "material": m.name,
            "material_code": m.code,
            "customer_name": m.customer.name if m.customer else "",
            "qty_kg": round(r.qty_kg, 3),
            "received_at": r.received_at.strftime("%Y-%m-%d"),
            "vehicle_number": r.vehicle_number,
            "driver_name": r.driver_name,
        }
        for r, m in session.execute(stmt).all()
    ]


@router.get("/toll/balances")
def customer_balances(
    customer_id: Optional[int] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    return toll_service.balances(session, customer_id)


# --------------------------------------------------------------------------- #
# Recipes
# --------------------------------------------------------------------------- #
@router.get("/toll/recipes")
def list_recipes(
    customer_id: Optional[int] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    stmt = select(CustomerRecipe).order_by(CustomerRecipe.id.desc())
    if customer_id:
        stmt = stmt.where(CustomerRecipe.customer_id == customer_id)
    rows = session.scalars(stmt).all()
    return [
        {
            "id": r.id,
            "code": r.code,
            "name": r.name,
            "customer_id": r.customer_id,
            "customer_name": r.customer.name if r.customer else "",
            "batch_size_kg": r.batch_size_kg,
            "fee_per_ton": r.fee_per_ton,
            "fee_per_kg": round(float(r.fee_per_ton or 0.0) / 1000.0, 4),
            "items": [
                {
                    "material_id": it.material.material_id if it.material else None,
                    "material": it.material.name if it.material else "",
                    "material_code": it.material.code if it.material else "",
                    "qty_per_batch_kg": it.qty_per_batch_kg,
                }
                for it in r.items
            ],
        }
        for r in rows
    ]


@router.post("/toll/recipes", deprecated=True)
def add_recipe(
    req: CustomerRecipeIn,
    ctx: AuthContext = Depends(TOLL_WRITE),
    session: Session = Depends(get_db),
):
    """أُغلق بعد 2.0.0: لا تُدخل تركيبة عميل يدوياً.

    السجل الوحيد للتركيبات هو «سجل التركيبات القياسية المعتمدة وإصداراته» (F3)، وأمر التصنيع
    لدى الغير يأخذ نسخة مرجعية منه تلقائياً وقت الإصدار. المسار باقٍ للتوافق فقط ويرشد للمكان الصحيح.
    """
    raise HTTPException(
        status_code=410,
        detail=(
            "لم يبقَ إدخال تركيبات هنا. اعتمد التركيبة في «سجل التركيبات القياسية» (شاشة التركيبات F3) "
            "ثم أصدر أمر الشغل من مُركِّب أمر الشغل الموحّد — يأخذ النظام نسخته المرجعية تلقائياً."
        ),
    )
    try:
        recipe = toll_service.create_recipe(
            session,
            customer_id=req.customer_id,
            name=req.name,
            batch_size_kg=req.batch_size_kg,
            fee_per_ton=req.fee_per_ton,
            items=[it.model_dump() for it in req.items],
            note=req.note,
            username=ctx.username,
        )
        return {
            "ok": True,
            "id": recipe.id,
            "code": recipe.code,
            "name": recipe.name,
            "fee_per_kg": round(float(recipe.fee_per_ton or 0.0) / 1000.0, 4),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- #
# Work orders
# --------------------------------------------------------------------------- #
def _wo_row(wo: TollWorkOrder, with_money: bool = True) -> dict:
    row = {
        "id": wo.id,
        "order_number": wo.order_number,
        "customer_id": wo.customer_id,
        "customer_name": wo.customer.name if wo.customer else "",
        "recipe_id": wo.customer_recipe_id,
        "recipe_name": wo.recipe.name if wo.recipe else "",
        "qty_required_kg": round(wo.qty_required_kg, 2),
        "qty_produced_kg": round(wo.qty_produced_kg, 2),
        "status": wo.status,
        "coverage_policy": getattr(wo, "coverage_policy", "CUSTOMER_ONLY") or "CUSTOMER_ONLY",
        "released_at": wo.released_at.strftime("%Y-%m-%d"),
        "produced_at": wo.produced_at.strftime("%Y-%m-%d") if wo.produced_at else None,
    }
    if with_money:
        row["fee_per_kg"] = wo.fee_per_kg
        row["fee_value"] = round(float(wo.qty_produced_kg or 0.0) * float(wo.fee_per_kg or 0.0), 2)
    return row


@router.get("/toll/work-orders")
def list_work_orders(
    customer_id: Optional[int] = None,
    limit: int = 100,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    stmt = select(TollWorkOrder).order_by(TollWorkOrder.id.desc()).limit(max(1, min(300, limit)))
    if customer_id:
        stmt = stmt.where(TollWorkOrder.customer_id == customer_id)
    return [_wo_row(wo) for wo in session.scalars(stmt).all()]


@router.get("/toll/my-orders")
def my_orders(
    _ctx: AuthContext = Depends(TOLL_RUN),
    session: Session = Depends(get_db),
):
    """شاشة المشغّل: أوامر التصنيع المفتوحة فقط — بلا أسعار ولا حسابات عملاء."""
    rows = session.scalars(
        select(TollWorkOrder)
        .where(TollWorkOrder.status.in_(("RELEASED", "PRODUCED")))
        .order_by(TollWorkOrder.id.desc())
        .limit(50)
    ).all()
    out = []
    for wo in rows:
        requirement = toll_service._requirement(session, wo.recipe, float(wo.qty_required_kg))  # noqa: SLF001
        out.append(
            {
                "id": wo.id,
                "order_number": wo.order_number,
                "customer_name": wo.customer.name if wo.customer else "",
                "recipe_name": wo.recipe.name if wo.recipe else "",
                "qty_required_kg": round(wo.qty_required_kg, 2),
                "qty_produced_kg": round(wo.qty_produced_kg, 2),
                "status": wo.status,
                "released_at": wo.released_at.strftime("%Y-%m-%d"),
                "requirement": [
                    {"material": r["name"], "theoretical_kg": r["theoretical_kg"]} for r in requirement
                ],
            }
        )
    return out


@router.post("/toll/work-orders")
def add_work_order(
    req: WorkOrderIn,
    ctx: AuthContext = Depends(TOLL_WRITE),
    session: Session = Depends(get_db),
):
    try:
        if not req.recipe_id and not req.customer_recipe_id:
            raise ValueError("اختر تركيبة من سجل التركيبات القياسية المعتمدة")
        wo = toll_service.create_work_order(
            session,
            customer_id=req.customer_id,
            recipe_id=req.recipe_id,
            customer_recipe_id=req.customer_recipe_id,
            qty_required_kg=req.qty_required_kg,
            fee_per_kg=req.fee_per_kg,
            note=req.note,
            username=ctx.username,
        )
        return {"ok": True, "id": wo.id, "order_number": wo.order_number, "fee_per_kg": wo.fee_per_kg}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/toll/work-orders/{work_order_id}/produce")
def produce_work_order(
    work_order_id: int,
    req: ProduceIn,
    ctx: AuthContext = Depends(TOLL_RUN),
    session: Session = Depends(get_db),
):
    try:
        res = toll_service.produce(
            session,
            work_order_id=work_order_id,
            produced_kg=req.produced_kg,
            actual_items=[it.model_dump() for it in req.actual_items] or None,
            shortfall_policy=req.shortfall_policy,
            plant_price_per_kg=req.plant_price_per_kg,
            plant_supply_tax_rate=req.plant_supply_tax_rate,
            batch_ref=req.batch_ref,
            username=ctx.username,
        )
        return {"ok": True, **res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/toll/work-orders/{work_order_id}/issues")
def work_order_issues(
    work_order_id: int,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    rows = session.scalars(
        select(CustomerMaterialIssue)
        .where(CustomerMaterialIssue.toll_work_order_id == work_order_id)
        .order_by(CustomerMaterialIssue.id)
    ).all()
    return [
        {
            "id": r.id,
            "material": r.material.name if r.material else "",
            "batch_ref": r.batch_ref,
            "theoretical_kg": round(r.qty_theoretical_kg, 3),
            "actual_kg": round(r.qty_actual_kg, 3),
            "diff_kg": round(r.qty_actual_kg - r.qty_theoretical_kg, 3),
            "issued_at": r.issued_at.strftime("%Y-%m-%d"),
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# Variance
# --------------------------------------------------------------------------- #
@router.get("/toll/variance")
def variance_report(
    customer_id: Optional[int] = None,
    material_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    return toll_service.variance(
        session,
        customer_id=customer_id,
        material_id=material_id,
        work_order_id=work_order_id,
        date_from=date_from,
        date_to=date_to,
    )


# --------------------------------------------------------------------------- #
# Single-material statement (2.1.0) — كشف خامة واحدة
# --------------------------------------------------------------------------- #
@router.get("/toll/customers/{customer_id}/material-statement")
def customer_material_statement(
    customer_id: int,
    material_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    """كشف خامة واحدة: توريدات بموازينها وسياراتها · مسحوبات بباتشاتها · تغطية المصنع بسعرها."""
    try:
        return toll_service.material_statement(
            session, customer_id=customer_id, material_id=material_id, date_from=date_from, date_to=date_to
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/toll/customers/{customer_id}/material-statement.csv")
def customer_material_statement_csv(
    customer_id: int,
    material_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    """نفس الكشف كـ CSV — للتصدير والمراجعة على Excel."""
    import csv
    import io

    data = toll_service.material_statement(
        session, customer_id=customer_id, material_id=material_id, date_from=date_from, date_to=date_to
    )
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["التاريخ", "الوقت", "الحركة", "المستند", "كجم", "قائم", "فارغ", "سيارة", "سائق", "سعر/كجم", "القيمة", "الرصيد بعد"])
    for m in data["movements"]:
        w.writerow([
            m.get("date"), m.get("at"), m.get("kind_ar"), m.get("document"),
            m.get("qty_kg"), m.get("gross_weight_kg") or "", m.get("tare_weight_kg") or "",
            m.get("vehicle_number") or "", m.get("driver_name") or "",
            m.get("unit_price_per_kg") if m.get("unit_price_per_kg") is not None else "",
            m.get("value") if m.get("value") is not None else "",
            m.get("running_kg"),
        ])
    t = data["totals"]
    w.writerow([])
    w.writerow(["إجمالي التوريد كجم", t["received_kg"], "طن", t["received_ton"]])
    w.writerow(["إجمالي المسحوب كجم", t["issued_kg"], "طن", t["issued_ton"]])
    w.writerow(["تغطية المصنع كجم", t["plant_supplied_kg"], "طن", t["plant_supplied_ton"]])
    w.writerow(["الرصيد كجم", t["closing_kg"], "طن", t["closing_ton"]])
    csv_text = "\ufeff" + buf.getvalue()
    filename = f"material-statement-{data['material']['code']}-{customer_id}.csv"
    return StreamingResponse(
        iter([csv_text]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


class MaterialInvoiceIn(BaseModel):
    material_id: Optional[int] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    tax_rate: float = 0.0


@router.post("/toll/customers/{customer_id}/material-invoices")
def consolidate_material_invoice(
    customer_id: int,
    payload: MaterialInvoiceIn,
    ctx: AuthContext = Depends(require_any_perm("toll.invoice", "sales.manage")),
    session: Session = Depends(get_db),
):
    """فاتورة خامة **واحدة** تجمع كل السحوبات غير المفوترة — لا فاتورة لكل خامة أو باتشة."""
    try:
        return toll_service.invoice_material_supplies(
            session,
            customer_id=customer_id,
            material_id=payload.material_id,
            date_from=payload.date_from,
            date_to=payload.date_to,
            tax_rate=payload.tax_rate,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/toll/unbilled-supplies")
def list_unbilled_supplies(
    customer_id: int,
    material_id: Optional[int] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    rows = toll_service.unbilled_supplies(session, customer_id=customer_id, material_id=material_id)
    return {
        "count": len(rows),
        "qty_kg": round(sum(r["qty_kg"] for r in rows), 3),
        "value": round(sum(r["total_value"] for r in rows), 2),
        "items": rows,
    }


# --------------------------------------------------------------------------- #
# Finished product ownership — منتج تام مملوك للعميل
# --------------------------------------------------------------------------- #
class FinishedDeliveryIn(BaseModel):
    qty_kg: float
    delivered_at: Optional[str] = None
    note: Optional[str] = None


@router.get("/toll/finished-goods")
def list_finished_goods(
    customer_id: Optional[int] = None,
    only_remaining: bool = True,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    """كل رقم إنتاج يحمل مالكه: منتج المصنع في مخزونه، ومنتج العميل هنا كأمانة."""
    rows = toll_service.finished_goods(session, customer_id=customer_id, only_remaining=only_remaining)
    return {
        "owner": "CUSTOMER",
        "owner_ar": "أمانة العميل",
        "count": len(rows),
        "total_remaining_kg": round(sum(r["qty_remaining_kg"] for r in rows), 3),
        "items": rows,
    }


@router.post("/toll/finished-goods/{finished_id}/deliver")
def deliver_finished_goods(
    finished_id: int,
    payload: FinishedDeliveryIn,
    ctx: AuthContext = Depends(require_any_perm("toll.manage", "toll.execute", "inventory.manage")),
    session: Session = Depends(get_db),
):
    when = None
    if payload.delivered_at:
        try:
            when = datetime.strptime(payload.delivered_at, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="تاريخ التسليم يجب أن يكون بصيغة YYYY-MM-DD")
    try:
        return toll_service.deliver_finished(
            session,
            finished_id=finished_id,
            qty_kg=payload.qty_kg,
            delivered_at=when,
            note=payload.note,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------- #
# Invoices & collections
# --------------------------------------------------------------------------- #
@router.get("/toll/invoices")
def list_fee_invoices(
    customer_id: Optional[int] = None,
    kind: Optional[str] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    stmt = select(TollFeeInvoice).order_by(TollFeeInvoice.id.desc()).limit(300)
    if customer_id:
        stmt = stmt.where(TollFeeInvoice.customer_id == customer_id)
    if kind:
        stmt = stmt.where(TollFeeInvoice.kind == kind.upper())
    rows = session.scalars(stmt).all()
    return [
        {
            "id": i.id,
            "invoice_number": i.invoice_number,
            "customer_id": i.customer_id,
            "customer_name": i.customer.name if i.customer else "",
            "invoice_date": i.invoice_date,
            "kind": i.kind,
            "kind_ar": "خامة" if i.kind == "MATERIAL" else "أجرة تصنيع",
            "qty_kg": round(i.qty_kg, 2),
            "fee_per_kg": i.fee_per_kg,
            "total": round(i.total, 2),
            "paid_amount": round(i.paid_amount, 2),
            "remaining": round(i.total - i.paid_amount, 2),
            "status": i.status,
            "note": i.note,
        }
        for i in rows
    ]


@router.post("/toll/invoices")
def add_fee_invoice(
    req: FeeInvoiceIn,
    ctx: AuthContext = Depends(TOLL_BILL),
    session: Session = Depends(get_db),
):
    try:
        inv = toll_service.create_fee_invoice(
            session,
            customer_id=req.customer_id,
            work_order_id=req.toll_work_order_id,
            qty_kg=req.qty_kg,
            fee_per_kg=req.fee_per_kg,
            tax_rate=req.tax_rate,
            invoice_date=req.invoice_date,
            username=ctx.username,
        )
        return {
            "ok": True,
            "id": inv.id,
            "invoice_number": inv.invoice_number,
            "total": inv.total,
            "status": inv.status,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/toll/customers/{customer_id}/collections")
def collect_from_customer(
    customer_id: int,
    req: CollectionIn,
    ctx: AuthContext = Depends(TOLL_BILL),
    session: Session = Depends(get_db),
):
    try:
        return toll_service.collect(
            session,
            customer_id=customer_id,
            amount=req.amount,
            method=req.method,
            collected_at=req.collected_at,
            reference=req.reference,
            note=req.note,
            invoice_id=req.invoice_id,
            attachment=req.attachment,
            attachment_name=req.attachment_name,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/toll/invoices/{invoice_id}/payments")
def pay_fee_invoice(
    invoice_id: int,
    req: CollectionIn,
    ctx: AuthContext = Depends(TOLL_BILL),
    session: Session = Depends(get_db),
):
    try:
        return toll_service.pay_fee_invoice(
            session,
            invoice_id=invoice_id,
            amount=req.amount,
            method=req.method,
            reference=req.reference,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/toll/collections")
def list_collections(
    customer_id: Optional[int] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    stmt = select(TollCollection).order_by(TollCollection.id.desc()).limit(200)
    if customer_id:
        stmt = stmt.where(TollCollection.customer_id == customer_id)
    return [
        {
            "id": c.id,
            "collection_number": c.collection_number,
            "customer_name": c.customer.name if c.customer else "",
            "collected_at": c.collected_at.strftime("%Y-%m-%d"),
            "amount": round(c.amount, 2),
            "allocated_amount": round(c.allocated_amount, 2),
            "method": c.method,
            "reference": c.reference,
            "has_attachment": bool(c.attachment_path),
        }
        for c in session.scalars(stmt).all()
    ]


@router.get("/toll/collections/{collection_id}/attachment")
def collection_attachment(
    collection_id: int,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    c = session.get(TollCollection, collection_id)
    if c is None or not c.attachment_path:
        raise HTTPException(status_code=404, detail="لا يوجد إشعار مرفق بهذا التحصيل")
    return FileResponse(c.attachment_path, filename=c.attachment_name or "transfer")


@router.get("/toll/customers/{customer_id}/statement")
def customer_statement(
    customer_id: int,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    try:
        return toll_service.statement(session, customer_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# --------------------------------------------------------------------------- #
# Unified customer balance & post-production reconciliation (Phase 7)
# --------------------------------------------------------------------------- #
@router.get("/toll/customer-balances")
def unified_customer_balances(
    customer_id: Optional[int] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    """رصيد موحّد لكل عميل تصنيع: أجور + خامات مغطاة + أمانات + منتج تام + مستحق."""
    return toll_service.unified_balances(session, customer_id)


@router.get("/toll/reconciliation")
def toll_reconciliation(
    customer_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(TOLL_READ),
    session: Session = Depends(get_db),
):
    """تسوية ما بعد التصنيع: متوقع بالتركيبة مقابل المستهلك فعلياً + فروقات."""
    from pluto_scada.services.customer_consumption import reconciliation

    if date_from and date_to and date_to < date_from:
        raise HTTPException(status_code=400, detail="نهاية الفترة تسبق بدايتها")
    return reconciliation(
        session,
        customer_id=customer_id,
        work_order_id=work_order_id,
        date_from=date_from,
        date_to=date_to,
    )


# --------------------------------------------------------------------------- #
# Customer 360 — كل حركات العميل في شاشة واحدة
# --------------------------------------------------------------------------- #
@router.get("/customers/{customer_id}/360")
def customer_360(
    customer_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    _ctx: AuthContext = Depends(
        require_any_perm("customer.manage", "sales.manage", "toll.view", "toll.manage")
    ),
    session: Session = Depends(get_db),
):
    """ملف العميل الكامل: توريداته، مسحوباته، مشترياته، مدفوعاته، مديونيته وأرصدة خاماته.

    يعمل لعميل التصنيع وللعميل العادي في الشاشة نفسها؛ كل حركة تحمل نوعها ومصدرها، فيرى
    المحاسب رصيد الأمانة ورصيد الفواتير والتحصيلات معاً بدل ثلاثة تقارير منفصلة.
    """
    from pluto_scada.db.models import SalesInvoice, SalesPayment, TollMaterialSupply

    cust = session.get(Customer, customer_id)
    if cust is None:
        raise HTTPException(status_code=404, detail="العميل غير موجود")

    def _in_range(d: str) -> bool:
        if date_from and d < date_from:
            return False
        if date_to and d > date_to:
            return False
        return True

    movements: list[dict[str, Any]] = []

    # 1) توريدات خامات العميل (أمانة)
    for rcpt, acct in session.execute(
        select(CustomerMaterialReceipt, CustomerMaterial)
        .join(CustomerMaterial, CustomerMaterial.id == CustomerMaterialReceipt.customer_material_id)
        .where(CustomerMaterial.customer_id == customer_id)
        .order_by(CustomerMaterialReceipt.id)
    ).all():
        d = rcpt.received_at.strftime("%Y-%m-%d")
        if not _in_range(d):
            continue
        movements.append(
            {
                "date": d,
                "kind": "MATERIAL_IN",
                "kind_ar": "توريد خامة العميل",
                "reference": rcpt.receipt_number,
                "description": acct.name,
                "qty_kg": round(rcpt.qty_kg, 3),
                "vehicle_number": rcpt.vehicle_number,
                "driver_name": rcpt.driver_name,
                "amount": 0.0,
            }
        )

    # 2) استهلاك خامته في أوامر شغله
    for issue, wo in session.execute(
        select(CustomerMaterialIssue, TollWorkOrder)
        .join(TollWorkOrder, TollWorkOrder.id == CustomerMaterialIssue.toll_work_order_id)
        .where(TollWorkOrder.customer_id == customer_id)
        .order_by(CustomerMaterialIssue.id)
    ).all():
        d = issue.issued_at.strftime("%Y-%m-%d")
        if not _in_range(d):
            continue
        acct = session.get(CustomerMaterial, issue.customer_material_id)
        movements.append(
            {
                "date": d,
                "kind": "MATERIAL_OUT",
                "kind_ar": "صرف لخامته (أمر تصنيع)",
                "reference": wo.order_number,
                "description": acct.name if acct else "",
                "qty_kg": round(issue.qty_actual_kg, 3),
                "theoretical_kg": round(issue.qty_theoretical_kg, 3),
                "batch_ref": issue.batch_ref,
                "amount": 0.0,
            }
        )

    # 3) خامات سُحبت من مخزون المصنع لصالحه
    for sup, wo in session.execute(
        select(TollMaterialSupply, TollWorkOrder)
        .outerjoin(TollWorkOrder, TollWorkOrder.id == TollMaterialSupply.toll_work_order_id)
        .where(TollWorkOrder.customer_id == customer_id)
        .order_by(TollMaterialSupply.id)
    ).all():
        d = sup.supplied_at.strftime("%Y-%m-%d")
        if not _in_range(d):
            continue
        mat = session.get(Material, sup.material_id)
        movements.append(
            {
                "date": d,
                "kind": "PLANT_SUPPLY",
                "kind_ar": "سحب من مخزون المصنع",
                "reference": wo.order_number if wo else "",
                "description": mat.name if mat else "",
                "qty_kg": round(sup.qty_kg, 3),
                "unit_price": sup.unit_price_per_kg,
                # السحب نفسه لا يحمل مبلغاً مستحقاً: قيمته تُفوتر في سطر فاتورة الخامة
                # حتى لا يقرأ المحاسب نفس الجنيه مرتين في الكشف.
                "amount": None,
                "cost_basis": round(sup.total_value, 2),
                "note": "قيمتها في فاتورة الخامة",
            }
        )

    # 4) فواتير الأجرة والخامات
    toll_invoices = session.scalars(
        select(TollFeeInvoice).where(TollFeeInvoice.customer_id == customer_id).order_by(TollFeeInvoice.id)
    ).all()
    for inv in toll_invoices:
        if inv.status == "CANCELLED" or not _in_range(inv.invoice_date):
            continue
        movements.append(
            {
                "date": inv.invoice_date,
                "kind": "TOLL_INVOICE",
                "kind_ar": "فاتورة " + ("خامة" if inv.kind == "MATERIAL" else "أجرة تصنيع"),
                "reference": inv.invoice_number,
                "description": inv.note or f"{inv.qty_kg:,.3f} كجم",
                "qty_kg": round(inv.qty_kg, 3),
                "amount": round(inv.total, 2),
                "paid_amount": round(inv.paid_amount, 2),
                "status": inv.status,
            }
        )

    # 5) تحصيلات التصنيع
    for col in session.scalars(
        select(TollCollection).where(TollCollection.customer_id == customer_id).order_by(TollCollection.id)
    ).all():
        d = col.collected_at.strftime("%Y-%m-%d")
        if not _in_range(d):
            continue
        movements.append(
            {
                "date": d,
                "kind": "COLLECTION",
                "kind_ar": "تحصيل تصنيع",
                "reference": col.collection_number,
                "description": f"{col.method}" + (f" · {col.reference}" if col.reference else ""),
                "amount": -round(col.amount, 2),
                "has_attachment": bool(col.attachment_path),
            }
        )

    # 6) فواتير البيع العادية وتحصيلها (للعميل غير التصنيعي أو المختلط)
    sales = session.scalars(
        select(SalesInvoice).where(SalesInvoice.customer_id == customer_id).order_by(SalesInvoice.id)
    ).all()
    for inv in sales:
        if inv.status == "CANCELLED" or not _in_range(inv.invoice_date):
            continue
        movements.append(
            {
                "date": inv.invoice_date,
                "kind": "SALES_INVOICE",
                "kind_ar": "فاتورة بيع",
                "reference": inv.invoice_number,
                "description": f"{inv.payment_terms}",
                "amount": round(inv.total, 2),
                "paid_amount": round(inv.paid_amount, 2),
                "status": inv.status,
            }
        )
        for pay in session.scalars(
            select(SalesPayment).where(SalesPayment.invoice_id == inv.id).order_by(SalesPayment.id)
        ).all():
            d = pay.paid_at.strftime("%Y-%m-%d")
            if not _in_range(d):
                continue
            movements.append(
                {
                    "date": d,
                    "kind": "SALES_PAYMENT",
                    "kind_ar": "تحصيل بيع",
                    "reference": inv.invoice_number,
                    "description": pay.method + (f" · {pay.reference}" if pay.reference else ""),
                    "amount": -round(pay.amount, 2),
                }
            )

    movements.sort(key=lambda m: (m["date"], m["kind"]))

    toll_open = sum(
        float(i.total) - float(i.paid_amount) for i in toll_invoices if i.status not in ("CANCELLED", "PAID")
    )
    sales_open = sum(
        float(i.total) - float(i.paid_amount) for i in sales if i.status not in ("CANCELLED", "PAID")
    )
    toll_accounts = toll_service.balances(session, customer_id)
    material_debt = round(sum(-a["balance_kg"] for a in toll_accounts if a["balance_kg"] < 0), 3)
    material_credit = round(sum(a["balance_kg"] for a in toll_accounts if a["balance_kg"] > 0), 3)

    return {
        "customer": {
            "id": cust.id,
            "code": cust.code,
            "name": cust.name,
            "phone": cust.phone,
            "address": cust.address,
            "contact_person": cust.contact_person,
            "customer_type": getattr(cust, "customer_type", "RETAIL"),
            "credit_limit": float(cust.credit_limit or 0.0),
            "payment_terms_days": int(getattr(cust, "payment_terms_days", 0) or 0),
            "account_status": cust.account_status,
        },
        "summary": {
            "supplied_kg": round(sum(m["qty_kg"] for m in movements if m["kind"] == "MATERIAL_IN"), 3),
            "consumed_kg": round(sum(m["qty_kg"] for m in movements if m["kind"] == "MATERIAL_OUT"), 3),
            "plant_supplied_kg": round(sum(m["qty_kg"] for m in movements if m["kind"] == "PLANT_SUPPLY"), 3),
            "toll_invoiced": round(sum(float(i.total) for i in toll_invoices if i.status != "CANCELLED"), 2),
            "sales_invoiced": round(sum(float(i.total) for i in sales if i.status != "CANCELLED"), 2),
            "collected": round(
                sum(float(i.paid_amount) for i in toll_invoices if i.status != "CANCELLED")
                + sum(float(i.paid_amount) for i in sales if i.status != "CANCELLED"),
                2,
            ),
            "outstanding": round(toll_open + sales_open, 2),
            "material_balance_kg": round(material_credit - material_debt, 3),
            "material_debt_kg": material_debt,
            "material_credit_kg": material_credit,
            "credit_available": (
                round(float(cust.credit_limit) - (toll_open + sales_open), 2)
                if float(cust.credit_limit or 0.0) > 0
                else None
            ),
        },
        "materials": toll_accounts,
        "movements": movements,
        "generated_at": toll_service.local_now().strftime("%Y-%m-%d %H:%M"),
    }
