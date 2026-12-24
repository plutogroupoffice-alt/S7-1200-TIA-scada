"""Inventory Endpoints: Raw Materials, Receipts, Stock Ledger, Reversals, Adjustments, Finished Goods & Deliveries."""

from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, true
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.timeutil import local_now
from pluto_scada.db.models import (
    BatchConsumption,
    DeliveryOrder,
    FinishedProduct,
    FinishedProductStock,
    InventoryTransaction,
    Material,
    MaterialCategory,
    RawMaterialReceipt,
    RawMaterialStock,
    ProductionBatch,
    RecipeItem,
    FinishedProductMovement,
    SalesInvoice,
    SalesInvoiceItem,
)
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.services.inventory_service import (
    invoiced_kg_by_lot,
    cancel_delivery_order,
    create_delivery_order,
    create_raw_material_receipt,
    get_or_create_raw_stock,
    record_stock_adjustment_or_count,
    reverse_inventory_transaction,
)

router = APIRouter(prefix="/api", tags=["Inventory & Warehouses"])


class MaterialIn(BaseModel):
    # الكود يُولَّد تلقائياً (MAT-0001) — لا يُكتب يدوياً
    code: Optional[str] = None
    name: str
    category_id: Optional[int] = None
    unit: str = "KG"
    min_stock_kg: float = 0.0
    avg_cost_per_kg: float = 0.0
    storage_location: str = "مخزن الخامات الرئيسي"
    supplier_id: Optional[int] = None
    shelf_life_days: int = 0
    is_oil_liquid: bool = False
    is_manual_micro: bool = False


class ReceiptDetails(BaseModel):
    """إذن استلام واحد لكل وارد — والمصدر هو ما يحدّد مالك الكيلوجرام.

    SUPPLIER: خامة مشتراة تُصبح مخزون المصنع (ومعها سعر الشراء والفاتورة).
    CUSTOMER: خامة تصل من عميل تصنيع وتبقى أمانة عنده (لا سعر شراء ولا مخزون ملكنا).
    """

    source: Literal["SUPPLIER", "CUSTOMER"] = "SUPPLIER"
    supplier_id: Optional[int] = None
    customer_id: Optional[int] = None
    gross_weight_kg: float = Field(gt=0, allow_inf_nan=False)
    tare_weight_kg: float = Field(default=0, ge=0, allow_inf_nan=False)
    unit_price_per_kg: float = Field(default=0, ge=0, allow_inf_nan=False)
    vehicle_number: Optional[str] = None
    driver_name: Optional[str] = None
    supplier_invoice: Optional[str] = None
    warehouse_location: str = "مخزن الخامات الرئيسي"
    notes: Optional[str] = None
    is_simulated: bool = False
    # 2.10.6 — تاريخ استلام الشحنة الفعلي (لا وقت إدخال الإذن).
    # تركه فارغاً يُسجّل الإذن بتاريخ اليوم، فتظهر شحنة مارس في ديسمبر.
    received_at: Optional[str] = None
    # قرار المحاسب بعد مقارنة سعر الإذن بالسعر المرجعي:
    #   True  → حفظ الإذن وتحديث السعر المرجعي (المتوسط المرجّح)
    #   False → حفظ الإذن بدون تحديث السعر المرجعي
    #   None  → السلوك القديم (تحديث تلقائي) — لأوامر الشراء والمسارات القديمة
    update_reference_price: Optional[bool] = None


class ReceiptIn(ReceiptDetails):
    material_id: int


class ReceiptPriceCheckIn(BaseModel):
    """معاينة فرق سعر الإذن عن السعر المرجعي قبل الحفظ — لا تحفظ شيئاً."""

    material_id: int
    unit_price_per_kg: float = Field(default=0, ge=0, allow_inf_nan=False)
    gross_weight_kg: float = Field(default=0, ge=0, allow_inf_nan=False)
    tare_weight_kg: float = Field(default=0, ge=0, allow_inf_nan=False)


class MaterialIntakeIn(BaseModel):
    material_id: Optional[int] = None
    new_material: Optional[MaterialIn] = None
    receipt: Optional[ReceiptDetails] = None
    po_item_id: Optional[int] = None
    quick_purchase: bool = False
    tax_rate: float = Field(default=0, ge=0, le=100)
    invoice_date: Optional[date] = None


class StockAdjustIn(BaseModel):
    material_id: int
    warehouse_location: str = "مخزن الخامات الرئيسي"
    mode: str = "ADJUSTMENT"  # ADJUSTMENT | PHYSICAL_COUNT
    qty_value_kg: float
    reason: str
    is_simulated: bool = False
    # 2.10.11 — تاريخ التسوية/الجرد الفعلي.
    #
    # جرد 30 سبتمبر يُدخَل في ديسمبر كان يُسجَّل في ديسمبر: تقرير سبتمبر يظهر
    # بمخزون لم يُجرَ عليه جرد، وديسمبر يحمل فرقاً يخص شهراً آخر. محضر الجرد
    # **مستند بتاريخ**، لا لحظة إدخال.
    txn_date: Optional[str] = None
    counted_at: Optional[str] = None


class ReversalIn(BaseModel):
    reason: str


class DeliveryIn(BaseModel):
    customer_id: int
    recipe_id: int
    delivered_qty_kg: float
    work_order_id: Optional[int] = None
    # ربط اختياري بالفاتورة الصادرة لهذه الكمية
    sales_invoice_id: Optional[int] = None
    warehouse_location: str = "مخزن المنتج التام"
    vehicle_number: Optional[str] = None
    driver_name: Optional[str] = None
    notes: Optional[str] = None
    is_simulated: bool = False


@router.get("/materials/categories")
def list_categories(
    _ctx: AuthContext = Depends(require_any_perm("inventory.view", "recipe.view", "scada.view")),
    session: Session = Depends(get_db),
):
    return [
        {"id": c.id, "code": c.code, "name_ar": c.name_ar, "name_en": c.name_en}
        for c in session.scalars(select(MaterialCategory).order_by(MaterialCategory.id)).all()
    ]


@router.get("/materials")
def list_materials(
    include_simulated: bool = False,
    ctx: AuthContext = Depends(require_any_perm("inventory.view", "recipe.view", "scada.view")),
    session: Session = Depends(get_db),
):
    # Prices are a financial figure: ONLY cost-accounting roles may receive them.
    can_cost = "recipe.cost" in ctx.permissions
    mats = session.scalars(select(Material).where(Material.is_active.is_(True)).order_by(Material.id)).all()
    out = []
    for m in mats:
        bal = float(
            session.scalar(
                select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
                    RawMaterialStock.material_id == m.id,
                    RawMaterialStock.is_simulated.is_(False) if not include_simulated else true(),
                )
            )
            or 0.0
        )
        out.append(
            {
                "id": m.id,
                "code": m.code,
                "name": m.name,
                "category_id": m.category_id,
                "shelf_life_days": m.shelf_life_days,
                "category_name": m.category.name_ar if m.category else "-",
                "unit": m.unit,
                "current_stock_kg": round(bal, 3),
                "min_stock_kg": m.min_stock_kg,
                "is_low_stock": m.min_stock_kg > 0 and bal <= m.min_stock_kg,
                "avg_cost_per_kg": round(m.avg_cost_per_kg, 4) if can_cost else None,
                "storage_location": m.storage_location,
                "supplier_id": m.supplier_id,
                "supplier_name": m.supplier.name if m.supplier else "-",
                "is_oil_liquid": m.is_oil_liquid,
                "is_manual_micro": m.is_manual_micro,
            }
        )
    return out


def _assert_material_name_free(session: Session, name: str, exclude_id: int | None = None) -> None:
    """Duplicate material names make stock, recipes and costing ambiguous — refuse them."""
    stmt = select(Material.id).where(func.lower(func.trim(Material.name)) == name.strip().lower())
    if exclude_id is not None:
        stmt = stmt.where(Material.id != exclude_id)
    if session.scalar(stmt) is not None:
        raise HTTPException(status_code=400, detail=f"يوجد صنف مسجل بنفس الاسم ({name.strip()}) — استخدم اسماً مميزاً")


@router.post("/materials")
def create_material(
    req: MaterialIn,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    _assert_material_name_free(session, req.name)
    # الكود يصدره النظام فقط (MAT-nnnn) — لا إدخال يدوي من أي مستخدم
    code = next_serial_code(session, Material, "code", "MAT", width=4)
    if req.avg_cost_per_kg > 0 and "recipe.cost" not in ctx.permissions:
        raise HTTPException(status_code=403, detail="ليس لديك صلاحية تحديد سعر تكلفة الخامة")

    m = Material(
        code=code,
        name=req.name.strip(),
        category_id=req.category_id,
        unit=req.unit.upper(),
        min_stock_kg=max(0.0, float(req.min_stock_kg)),
        avg_cost_per_kg=max(0.0, float(req.avg_cost_per_kg)),
        storage_location=req.storage_location.strip() or "مخزن الخامات الرئيسي",
        supplier_id=req.supplier_id,
        shelf_life_days=max(0, int(req.shelf_life_days or 0)),
        is_oil_liquid=req.is_oil_liquid,
        is_manual_micro=req.is_manual_micro,
    )
    session.add(m)
    session.flush()
    get_or_create_raw_stock(session, m.id, m.storage_location, is_simulated=False)
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="CREATE_MATERIAL", entity_type="Material", entity_id=m.code)
    return {
        "ok": True,
        "id": m.id,
        "code": m.code,
        # Echo what the warehouse clerk just entered, so the screen (and the audit trail)
        # can confirm the minimum-stock alarm threshold and the price actually stored.
        "name": m.name,
        "min_stock_kg": m.min_stock_kg,
        "avg_cost_per_kg": m.avg_cost_per_kg,
        "unit": m.unit,
        "storage_location": m.storage_location,
    }


@router.put("/materials/{mat_id}")
def update_material(
    mat_id: int,
    req: MaterialIn,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    """تعديل بيانات خامة — الكود لا يتغير أبداً حتى يبقى التتبع صحيحاً."""
    m = session.get(Material, mat_id)
    if m is None:
        raise HTTPException(status_code=404, detail="الخامة غير موجودة")
    _assert_material_name_free(session, req.name, exclude_id=m.id)
    if "avg_cost_per_kg" in req.model_fields_set and req.avg_cost_per_kg != m.avg_cost_per_kg and "recipe.cost" not in ctx.permissions:
        raise HTTPException(status_code=403, detail="ليس لديك صلاحية تعديل سعر تكلفة الخامة")
    old = {"name": m.name, "min_stock_kg": m.min_stock_kg, "avg_cost_per_kg": m.avg_cost_per_kg}
    m.name = req.name.strip()
    m.category_id = req.category_id
    m.unit = (req.unit or "KG").upper()
    m.min_stock_kg = max(0.0, float(req.min_stock_kg))
    # سعر الخامة يُحدَّث دائماً عبر مسار التسعير المسجّل، فيُكتب في سجل الأسعار:
    # من غيّره وامتى، وأي أوامر تشغيل جديدة ستتسعّر به (القديمة محفوظة بتكلفتها).
    price_changed = "avg_cost_per_kg" in req.model_fields_set and abs(float(req.avg_cost_per_kg) - float(m.avg_cost_per_kg)) > 1e-9
    if price_changed:
        from pluto_scada.services.costing_service import update_material_price

        update_material_price(
            session,
            material_id=m.id,
            new_price_per_kg=float(req.avg_cost_per_kg),
            username=ctx.username,
            user_role=ctx.role_code,
            note="تعديل من شاشة بيانات الخامة",
        )
    m.storage_location = req.storage_location.strip() or m.storage_location
    m.supplier_id = req.supplier_id
    if "shelf_life_days" in req.model_fields_set:
        m.shelf_life_days = max(0, req.shelf_life_days)
    m.is_oil_liquid = req.is_oil_liquid
    m.is_manual_micro = req.is_manual_micro
    log_audit(
        session, username=ctx.username, user_role=ctx.role_code,
        action="UPDATE_MATERIAL", entity_type="Material", entity_id=m.code,
        old_value=old, new_value={"name": m.name, "min_stock_kg": m.min_stock_kg, "avg_cost_per_kg": m.avg_cost_per_kg},
    )
    return {"ok": True, "code": m.code}


@router.delete("/materials/{mat_id}")
def delete_material(
    mat_id: int,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    """حذف خامة غير مستخدمة، أو أرشفتها إن دخلت في تركيبة أو باتشة سابقة."""
    m = session.get(Material, mat_id)
    if m is None:
        raise HTTPException(status_code=404, detail="الخامة غير موجودة")
    used_recipe = session.scalar(select(func.count(RecipeItem.id)).where(RecipeItem.material_id == m.id)) or 0
    used_batch = session.scalar(select(func.count(BatchConsumption.id)).where(BatchConsumption.material_id == m.id)) or 0
    balance = float(
        session.scalar(
            select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
                RawMaterialStock.material_id == m.id
            )
        )
        or 0.0
    )
    if balance > 0.001:
        raise HTTPException(
            status_code=400,
            detail=f"لا يمكن حذف «{m.name}» وبها رصيد {balance:.2f} كجم — صفّر الرصيد أو أرشفها أولاً",
        )
    if used_recipe or used_batch:
        m.is_active = False
        log_audit(
            session, username=ctx.username, user_role=ctx.role_code,
            action="ARCHIVE_MATERIAL", entity_type="Material", entity_id=m.code,
            new_value={"recipes": used_recipe, "batches": used_batch},
        )
        return {
            "ok": True,
            "archived": True,
            "message_ar": f"الخامة مستخدمة في {used_recipe} تركيبة و{used_batch} باتشة — تم أرشفتها بدلاً من الحذف",
        }
    for st in session.scalars(select(RawMaterialStock).where(RawMaterialStock.material_id == m.id)).all():
        session.delete(st)
    code = m.code
    session.delete(m)
    session.flush()
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="DELETE_MATERIAL", entity_type="Material", entity_id=code)
    return {"ok": True, "archived": False, "message_ar": f"تم حذف الخامة {code}"}


class PriceUpdateIn(BaseModel):
    price_per_kg: float
    note: Optional[str] = None


@router.put("/materials/{mat_id}/cost")
def update_material_cost(
    mat_id: int,
    cost_per_kg: float,
    note: Optional[str] = None,
    ctx: AuthContext = Depends(require_perm("recipe.cost")),
    session: Session = Depends(get_db),
):
    """تحديث سعر كيلو الخامة — يسري على أوامر التشغيل الجديدة فقط.

    الأوامر الصادرة والباتشات المنتجة وفواتير البيع السابقة محفوظة بتكلفتها،
    فلا يتغيّر تاريخ ربحية أي بيع قديم.
    """
    from pluto_scada.services.costing_service import update_material_price

    try:
        return update_material_price(
            session,
            material_id=mat_id,
            new_price_per_kg=cost_per_kg,
            username=ctx.username,
            user_role=ctx.role_code,
            note=note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/materials/{mat_id}/price")
def update_material_price_post(
    mat_id: int,
    req: PriceUpdateIn,
    ctx: AuthContext = Depends(require_perm("recipe.cost")),
    session: Session = Depends(get_db),
):
    """نفس التحديث بصيغة JSON (للواجهة) مع ملاحظة اختيارية."""
    from pluto_scada.services.costing_service import update_material_price

    try:
        return update_material_price(
            session,
            material_id=mat_id,
            new_price_per_kg=req.price_per_kg,
            username=ctx.username,
            user_role=ctx.role_code,
            note=req.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/materials/{mat_id}/price-history")
def get_material_price_history(
    mat_id: int,
    limit: int = 50,
    offset: int = 0,
    _ctx: AuthContext = Depends(require_any_perm("recipe.cost", "inventory.view")),
    session: Session = Depends(get_db),
):
    """سجل أسعار الخامة: من غيّره، امتى، ومن كام لكام."""
    from pluto_scada.services.costing_service import price_history

    m = session.get(Material, mat_id)
    if m is None:
        raise HTTPException(status_code=404, detail="الخامة غير موجودة")
    return {
        "material_id": m.id,
        "material_code": m.code,
        "material_name": m.name,
        "current_price_per_kg": round(float(m.avg_cost_per_kg or 0.0), 4),
        "history": price_history(session, mat_id, limit, offset),
    }


@router.get("/inventory/raw-stock")
def list_raw_stock(
    include_simulated: bool = False,
    ctx: AuthContext = Depends(require_perm("inventory.view")),
    session: Session = Depends(get_db),
):
    can_cost = "recipe.cost" in ctx.permissions
    rows = session.scalars(
        select(RawMaterialStock)
        .where(RawMaterialStock.is_simulated.is_(False) if not include_simulated else true())
        .order_by(RawMaterialStock.id)
    ).all()
    return [
        {
            "id": r.id,
            "material_id": r.material_id,
            "material_code": r.material.code if r.material else "",
            "material_name": r.material.name if r.material else "",
            "warehouse_location": r.warehouse_location,
            "current_qty_kg": round(r.current_qty_kg, 3),
            "min_stock_kg": r.material.min_stock_kg if r.material else 0.0,
            "avg_cost_per_kg": round(r.avg_cost_per_kg, 4) if can_cost else None,
            "valuation": round(max(0.0, r.current_qty_kg) * r.avg_cost_per_kg, 2) if can_cost else None,
            "is_low": bool(r.material and r.material.min_stock_kg > 0 and r.current_qty_kg <= r.material.min_stock_kg),
        }
        for r in rows
    ]


@router.get("/inventory/receipts")
def list_receipts(
    include_simulated: bool = False,
    offset: int = 0,
    limit: int = 200,
    _ctx: AuthContext = Depends(require_perm("inventory.view")),
    session: Session = Depends(get_db),
):
    rows = session.scalars(
        select(RawMaterialReceipt)
        .where(RawMaterialReceipt.is_simulated.is_(False) if not include_simulated else true())
        .order_by(RawMaterialReceipt.id.desc())
        .offset(max(0, offset))
        .limit(max(1, min(500, limit)))
    ).all()
    return [
        {
            "id": r.id,
            "receipt_number": r.receipt_number,
            "supplier_name": r.supplier.name if r.supplier else "",
            "material_name": r.material.name if r.material else "",
            "vehicle_number": r.vehicle_number,
            "driver_name": r.driver_name,
            "supplier_invoice": r.supplier_invoice,
            "gross_weight_kg": r.gross_weight_kg,
            "tare_weight_kg": r.tare_weight_kg,
            "net_weight_kg": r.net_weight_kg,
            "unit_price_per_kg": r.unit_price_per_kg,
            "total_value": r.total_value,
            "warehouse_location": r.warehouse_location,
            "status": r.status,
            "received_at": r.received_at.strftime("%Y-%m-%d %H:%M"),
        }
        for r in rows
    ]


@router.post("/inventory/receipts/price-check")
def receipt_price_check(
    req: ReceiptPriceCheckIn,
    _ctx: AuthContext = Depends(require_any_perm("inventory.view", "inventory.manage", "recipe.cost")),
    session: Session = Depends(get_db),
):
    """مقارنة سعر الإذن بالسعر المرجعي للخامة — تُستدعى قبل الحفظ لعرض الفرق."""
    from pluto_scada.services.inventory_service import compare_receipt_price

    try:
        return compare_receipt_price(
            session,
            material_id=req.material_id,
            unit_price_per_kg=req.unit_price_per_kg,
            gross_weight_kg=req.gross_weight_kg,
            tare_weight_kg=req.tare_weight_kg,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/inventory/receipts")
def add_receipt(
    req: ReceiptIn,
    ctx: AuthContext = Depends(require_any_perm("inventory.manage", "toll.manage", "toll.execute")),
    session: Session = Depends(get_db),
):
    """استلام خامة من مكان واحد: من مورد (مخزوننا) أو من عميل تصنيع (أمانته)."""
    net = round(float(req.gross_weight_kg or 0.0) - float(req.tare_weight_kg or 0.0), 3)
    if net <= 0:
        raise HTTPException(
            status_code=400,
            detail="الصافي المستلم يجب أن يكون أكبر من صفر — راجع قراءة الميزان (قائم أكبر من فارغ)",
        )
    if req.source == "CUSTOMER":
        from pluto_scada.services import toll_service
        from pluto_scada.db.models import CustomerMaterial

        if not req.customer_id:
            raise HTTPException(status_code=400, detail="اختر العميل صاحب الخامة")
        try:
            rcpt = toll_service.receive(
                session,
                customer_id=int(req.customer_id),
                material_id=req.material_id,
                qty_kg=net,
                vehicle_number=req.vehicle_number,
                driver_name=req.driver_name,
                note=req.notes,
                gross_weight_kg=req.gross_weight_kg,
                tare_weight_kg=req.tare_weight_kg,
                unit_price_per_kg=req.unit_price_per_kg or None,
                username=ctx.username,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        acct = session.get(CustomerMaterial, rcpt.customer_material_id)
        return {
            "ok": True,
            "source": "CUSTOMER",
            "owner": "CUSTOMER",
            "owner_ar": "أمانة عميل",
            "id": rcpt.id,
            "receipt_number": rcpt.receipt_number,
            "net_weight_kg": round(float(rcpt.qty_kg), 3),
            "gross_weight_kg": round(float(rcpt.gross_weight_kg), 3) if rcpt.gross_weight_kg is not None else None,
            "tare_weight_kg": round(float(rcpt.tare_weight_kg), 3) if rcpt.tare_weight_kg is not None else None,
            "unit_price_per_kg": float(rcpt.unit_price_per_kg) if rcpt.unit_price_per_kg is not None else None,
            "declared_value": round(float(rcpt.qty_kg) * float(rcpt.unit_price_per_kg), 2)
            if rcpt.unit_price_per_kg is not None
            else None,
            "balance_kg": round(float(toll_service.material_balance(session, acct.id)), 3) if acct else None,
            "message_ar": (
                f"استلام أمانة {rcpt.receipt_number} — {net:,.3f} كجم لصالح العميل"
                + (" (بسعر معلن)" if rcpt.unit_price_per_kg is not None else " (بلا سعر معلن)")
            ),
        }
    if "inventory.manage" not in ctx.permissions:
        raise HTTPException(403, "استلام مخزون المصنع يحتاج صلاحية المخازن")
    if not req.supplier_id:
        raise HTTPException(status_code=400, detail="اختر المورد صاحب الشحنة")
    # قرار تحديث السعر المرجعي قرار محاسبي — يتطلب صلاحية التكلفة
    if req.update_reference_price is not None and "recipe.cost" not in ctx.permissions:
        raise HTTPException(status_code=403, detail="قرار تحديث السعر المرجعي يحتاج صلاحية التكلفة")
    try:
        rcpt = create_raw_material_receipt(
            session,
            supplier_id=req.supplier_id,
            material_id=req.material_id,
            gross_weight_kg=req.gross_weight_kg,
            tare_weight_kg=req.tare_weight_kg,
            unit_price_per_kg=req.unit_price_per_kg,
            update_reference_price=req.update_reference_price,
            vehicle_number=req.vehicle_number,
            driver_name=req.driver_name,
            supplier_invoice=req.supplier_invoice,
            warehouse_location=req.warehouse_location,
            notes=req.notes,
            username=ctx.username,
            user_role=ctx.role_code,
            is_simulated=req.is_simulated,
            received_at=req.received_at,
        )
        return {
            "ok": True,
            "source": "SUPPLIER",
            "owner": "PLANT",
            "owner_ar": "مخزون المصنع",
            "id": rcpt.id,
            "receipt_number": rcpt.receipt_number,
            "net_weight_kg": rcpt.net_weight_kg,
            "message_ar": f"استلام مورد {rcpt.receipt_number} — {float(rcpt.net_weight_kg):,.3f} كجم لمخزون المصنع",
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/inventory/intake/customers")
def intake_customers(_ctx: AuthContext = Depends(require_any_perm("inventory.manage", "toll.manage", "toll.execute")),
                     session: Session = Depends(get_db)):
    """Owner selector for entrusted receipts; exposes no financial/customer account details."""
    from pluto_scada.db.models import Customer
    return [dict(r) for r in session.execute(select(Customer.id, Customer.code, Customer.name)
            .where(Customer.account_status != "CLOSED").order_by(Customer.name)).mappings()]


@router.post("/inventory/intake")
def material_intake(req: MaterialIntakeIn, ctx: AuthContext = Depends(require_any_perm(
                    "inventory.manage", "toll.manage", "toll.execute", "purchase.manage")),
                    session: Session = Depends(get_db)):
    """Single transaction: if posting the receipt fails, a newly created card rolls back too."""
    from pluto_scada.db.models import Customer, PurchaseOrder, PurchaseOrderItem, Supplier
    from pluto_scada.services import procurement_service as procurement

    if (req.material_id is None) == (req.new_material is None):
        raise HTTPException(400, "اختر خامة مسجّلة أو أدخل بطاقة خامة جديدة")
    r = req.receipt
    stock = "inventory.manage" in ctx.permissions
    if not stock and (req.new_material or not r or req.po_item_id or (r.source == "SUPPLIER" and not req.quick_purchase)):
        raise HTTPException(403, "بطاقات الخامات والاستلام لمخزون المصنع من اختصاص المخازن")
    if r and r.source == "CUSTOMER" and not (stock or {"toll.execute", "toll.manage"}.intersection(ctx.permissions)):
        raise HTTPException(403, "لا تملك صلاحية استلام أمانة")
    if not r and (req.material_id or req.po_item_id or req.quick_purchase):
        raise HTTPException(400, "بيانات الوارد مطلوبة")
    if r and r.source == "SUPPLIER" and (not r.supplier_id or session.get(Supplier, r.supplier_id) is None):
        raise HTTPException(400, "اختر مورداً مسجّلاً للشحنة")
    if r and r.source == "CUSTOMER" and (not r.customer_id or session.get(Customer, r.customer_id) is None):
        raise HTTPException(400, "اختر العميل صاحب الخامة")
    if r and r.source == "CUSTOMER" and (req.po_item_id or req.quick_purchase):
        raise HTTPException(400, "خامة العميل أمانة وليست مشتريات للمصنع")
    if req.quick_purchase and (req.po_item_id or "purchase.manage" not in ctx.permissions):
        raise HTTPException(400 if req.po_item_id else 403, "الشراء السريع يحتاج صلاحية شراء ولا يرتبط بأمر سابق")
    if req.new_material:
        if not req.new_material.name.strip():
            raise HTTPException(400, "اسم الخامة مطلوب")
        mid = create_material(req.new_material, ctx, session)["id"]
    else:
        mid = req.material_id
        mat = session.get(Material, mid)
        if not mat or not mat.is_active:
            raise HTTPException(404, "الخامة غير موجودة أو غير نشطة")
    result = {"ok": True, "material_id": mid}
    if not r:
        return {**result, "message_ar": "أُضيفت بطاقة الخامة"}
    if req.po_item_id or req.quick_purchase:
        if r.is_simulated:
            raise HTTPException(400, "لا يُرحّل استلام محاكاة إلى المشتريات")
        common = dict(vehicle_number=r.vehicle_number, driver_name=r.driver_name,
                      supplier_invoice=r.supplier_invoice, warehouse_location=r.warehouse_location,
                      username=ctx.username, user_role=ctx.role_code)
        try:
            if req.quick_purchase:
                return {**result, **procurement.one_step_purchase(session, supplier_id=r.supplier_id, material_id=mid,
                    gross_weight_kg=r.gross_weight_kg, tare_weight_kg=r.tare_weight_kg, unit_price=r.unit_price_per_kg,
                    tax_rate=req.tax_rate, invoice_date=str(req.invoice_date or ""), notes=r.notes, **common)}
            item = session.get(PurchaseOrderItem, req.po_item_id)
            po = session.get(PurchaseOrder, item.po_id) if item else None
            if not item or not po or item.material_id != mid or po.supplier_id != r.supplier_id:
                raise ValueError("بند الشراء لا يخص هذه الخامة وهذا المورد")
            receipt, = procurement.receive_order_items(session, po_id=po.id, lines=[dict(item_id=item.id,
                gross_weight_kg=r.gross_weight_kg, tare_weight_kg=r.tare_weight_kg, unit_price=r.unit_price_per_kg if "unit_price_per_kg" in r.model_fields_set else None)], notes=r.notes, **common)
            return {**result, "receipt_number": receipt.receipt_number, "message_ar": f"استلام على الأمر {po.po_number} — {receipt.receipt_number}"}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    return {**result, **add_receipt(ReceiptIn(material_id=mid, **r.model_dump()), ctx, session)}


@router.get("/inventory/transactions")
def list_transactions(
    include_simulated: bool = False,
    material_id: Optional[int] = None,
    offset: int = 0,
    limit: int = 300,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    _ctx: AuthContext = Depends(require_perm("inventory.view")),
    session: Session = Depends(get_db),
):
    q = select(InventoryTransaction).where(InventoryTransaction.is_simulated.is_(False) if not include_simulated else true())
    if material_id:
        q = q.where(InventoryTransaction.material_id == material_id)
    if date_from:
        q = q.where(func.date(InventoryTransaction.created_at) >= date_from.isoformat())
    if date_to:
        q = q.where(func.date(InventoryTransaction.created_at) <= date_to.isoformat())
    rows = session.scalars(
        q.order_by(InventoryTransaction.id.desc()).offset(max(0, offset)).limit(max(1, min(1000, limit)))
    ).all()
    return [
        {
            "id": t.id,
            "txn_number": t.txn_number,
            "reference_type": t.reference_type,
            "reference_id": t.reference_id,
            "txn_type": t.txn_type,
            "material_name": t.material.name if t.material else "",
            "warehouse_location": t.warehouse_location,
            "qty_change_kg": t.qty_change_kg,
            "balance_after_kg": t.balance_after_kg,
            "unit_cost_per_kg": t.unit_cost_per_kg,
            "total_value": t.total_value,
            "is_reversed": t.is_reversed,
            "reversal_of_id": t.reversal_of_id,
            "performed_by": t.performed_by,
            "reason": t.reason,
            "created_at": t.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        }
        for t in rows
    ]


@router.post("/inventory/transactions/{txn_id}/reverse")
def reverse_txn(
    txn_id: int,
    req: ReversalIn,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    try:
        rev = reverse_inventory_transaction(
            session, txn_id=txn_id, reason=req.reason, username=ctx.username, user_role=ctx.role_code
        )
        return {"ok": True, "reversal_txn_number": rev.txn_number, "balance_after_kg": rev.balance_after_kg}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/inventory/adjust")
def adjust_or_count_stock(
    req: StockAdjustIn,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    try:
        txn = record_stock_adjustment_or_count(
            session,
            material_id=req.material_id,
            warehouse_location=req.warehouse_location,
            mode=req.mode.upper(),
            qty_value_kg=req.qty_value_kg,
            reason=req.reason,
            username=ctx.username,
            user_role=ctx.role_code,
            is_simulated=req.is_simulated,
            txn_date=req.txn_date or req.counted_at,
        )
        return {
            "ok": True,
            "txn_number": txn.txn_number,
            "balance_after_kg": txn.balance_after_kg,
            "txn_date": str(txn.created_at)[:10],
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/inventory/finished-stock")
def list_finished_stock(
    include_simulated: bool = False,
    _ctx: AuthContext = Depends(require_perm("inventory.view")),
    session: Session = Depends(get_db),
):
    rows = session.scalars(
        select(FinishedProductStock).where(FinishedProductStock.is_simulated.is_(False) if not include_simulated else true())
    ).all()
    return [
        {
            "id": f.id,
            "recipe_id": f.recipe_id,
            "recipe_code": f.recipe.code if f.recipe else "",
            "recipe_name": f.recipe.name if f.recipe else "",
            "warehouse_location": f.warehouse_location,
            "available_qty_kg": round(f.available_qty_kg, 2),
            "total_produced_kg": round(f.total_produced_kg, 2),
            "total_delivered_kg": round(f.total_delivered_kg, 2),
        }
        for f in rows
    ]


class FinishedLotPatchIn(BaseModel):
    """تعديل بيان دفعة منتج تام — الموقع وحالة التسليم فقط.

    الإنشاء ليس من هنا: الدفعة تُنشأ من الإنتاج وحده، فلا يوجد مسار ثانٍ يُدخل منتجاً
    إلى المخزن بغير إنتاجه (منع تكرار ومنع رقمين لنفس الدفعة).
    """

    warehouse_location: Optional[str] = None
    delivery_status: Optional[str] = None


@router.patch("/inventory/finished-lots/{lot_id}")
def patch_finished_lot(
    lot_id: int,
    req: FinishedLotPatchIn,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    from pluto_scada.services.audit_service import log_audit

    lot = session.get(FinishedProduct, lot_id)
    if lot is None:
        raise HTTPException(status_code=404, detail="الدفعة غير موجودة")
    before = {"warehouse_location": lot.warehouse_location, "delivery_status": lot.delivery_status}
    if req.warehouse_location is not None:
        lot.warehouse_location = req.warehouse_location.strip()[:120]
    if req.delivery_status is not None:
        status = req.delivery_status.strip().upper()
        # القيم الفعلية في القاعدة: ما زال في المخزن · تسليم جزئي · مُسلَّم
        if status not in ("IN_STOCK", "PENDING", "PARTIAL", "DELIVERED"):
            raise HTTPException(
                status_code=400,
                detail="حالة تسليم غير معروفة (IN_STOCK | PARTIAL | DELIVERED)",
            )
        lot.delivery_status = status
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="PATCH_FINISHED_LOT",
        entity_type="FinishedProduct",
        entity_id=str(lot.id),
        old_value=before,
        new_value={"warehouse_location": lot.warehouse_location, "delivery_status": lot.delivery_status},
    )
    return {"ok": True, "id": lot.id, "warehouse_location": lot.warehouse_location, "delivery_status": lot.delivery_status}


@router.get("/inventory/finished-lots")
def list_finished_lots(
    include_simulated: bool = False,
    only_available: bool = False,
    work_order_id: Optional[int] = None,
    # 2.10.0 — فلاتر شاشة «المنتج النهائي» الواحدة: تركيبة · عميل · فترة · بحث · حالة بيع
    recipe_id: Optional[int] = None,
    customer_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    sales_status: Optional[str] = None,
    q: Optional[str] = None,
    _ctx: AuthContext = Depends(require_perm("inventory.view")),
    session: Session = Depends(get_db),
):
    stmt = select(FinishedProduct).where(FinishedProduct.is_simulated.is_(False) if not include_simulated else true())
    if work_order_id:
        stmt = stmt.where(FinishedProduct.work_order_id == work_order_id)
    if recipe_id:
        stmt = stmt.where(FinishedProduct.recipe_id == recipe_id)
    if customer_id:
        stmt = stmt.where(FinishedProduct.customer_id == customer_id)
    if date_from:
        stmt = stmt.where(FinishedProduct.production_date >= date_from)
    if date_to:
        stmt = stmt.where(FinishedProduct.production_date <= date_to)
    if sales_status:
        stmt = stmt.where(FinishedProduct.sales_status == sales_status.upper())
    if q:
        needle = f"%{q.strip()}%"
        stmt = stmt.where(or_(FinishedProduct.product_code.ilike(needle), FinishedProduct.warehouse_location.ilike(needle)))
    rows = session.scalars(stmt.order_by(FinishedProduct.id.desc())).all()
    sold = invoiced_kg_by_lot(session, [p.id for p in rows])
    # التكلفة أرقام مالية: تظهر فقط لأدوار تملك صلاحية التكلفة/المالية — أمين المخزن
    # يرى الكميات والحالات فقط.
    can_cost = bool({"report.financial", "recipe.cost", "sales.manage"} & set(_ctx.permissions))
    out = []
    for p in rows:
        sold_kg = round(sold.get(p.id, 0.0), 3)
        available = round(max(0.0, float(p.quantity_kg or 0.0) - sold_kg), 3)
        if only_available and available <= 0.001:
            continue
        out.append(
            {
                "id": p.id,
                "product_code": p.product_code,
                "batch_number": p.batch.batch_number if p.batch else None,
                "batch_id": p.batch_id,
                "work_order_id": p.work_order_id,
                "work_order_number": p.work_order.order_number if p.work_order else None,
                "recipe_id": p.recipe_id,
                "recipe_name": p.recipe.name if p.recipe else "",
                "customer_id": p.customer_id,
                "customer_name": p.customer.name if p.customer else None,
                "production_date": p.production_date,
                "quantity_kg": round(p.quantity_kg, 2),
                "sold_kg": sold_kg,
                "available_for_sale_kg": available,
                "warehouse_location": p.warehouse_location,
                "delivery_status": p.delivery_status,
                "sales_status": p.sales_status,
                # القيمة الدفترية المجمّدة على الدفعة — لا تتغيّر بتغيّر الأسعار أبداً
                "unit_cost_per_kg": round(float(p.unit_cost_per_kg or 0.0), 4) if can_cost else None,
                "cost_total": round(float(p.cost_total or 0.0), 2) if can_cost else None,
                "book_value_remaining": round(available * float(p.unit_cost_per_kg or 0.0), 2)
                if can_cost
                else None,
            }
        )
    return out


@router.get("/inventory/finished-valuation")
def finished_goods_valuation_endpoint(
    include_simulated: bool = False,
    ctx: AuthContext = Depends(require_any_perm("report.financial", "recipe.cost", "sales.manage")),
    session: Session = Depends(get_db),
):
    """تقييم مخزون المنتج التام: قيمة دفترية مجمّدة + قيمة سوقية بأسعار اليوم."""
    from pluto_scada.services.costing_service import finished_goods_valuation

    return finished_goods_valuation(session, include_simulated=include_simulated)


@router.get("/inventory/product-register")
def product_register(ctx: AuthContext = Depends(require_any_perm("inventory.view", "toll.view", "toll.manage")),
                     session: Session = Depends(get_db)):
    """Both owners in one table, without treating entrusted output as stock for sale."""
    from pluto_scada.services import toll_service
    rows = []
    if "inventory.view" in ctx.permissions:
        for lot in list_finished_lots(_ctx=ctx, session=session):
            rows.append({**lot, "row_key": f"plant:{lot['id']}", "owner": "PLANT", "owner_ar": "المصنع",
                         "order_key": f"plant:{lot['work_order_id']}" if lot['work_order_id'] else None,
                         "recipe_key": f"plant:{lot['recipe_id']}" if lot['recipe_id'] else None})
    if {"toll.view", "toll.manage"}.intersection(ctx.permissions):
        for lot in toll_service.finished_goods(session):
            rows.append(dict(id=lot["id"], row_key=f"customer:{lot['id']}", product_code=lot["product_name"],
                owner="CUSTOMER", owner_ar="أمانة عميل", work_order_number=lot["order_number"], order_key=f"toll:{lot['order_number']}",
                recipe_key=f"customer:{lot['recipe_id']}", recipe_name=lot["product_name"], customer_id=lot["customer_id"],
                customer_name=lot["customer_name"], production_date=lot["produced_at"], quantity_kg=lot["qty_produced_kg"],
                qty_remaining_kg=lot["qty_remaining_kg"], available_for_sale_kg=None, sold_kg=None,
                delivery_status="DELIVERED" if lot['qty_remaining_kg'] <= 0 else ("PARTIAL" if lot['qty_delivered_kg'] else "IN_STOCK")))
    return sorted(rows, key=lambda r: (str(r['production_date'] or ''), r['id']), reverse=True)


@router.post("/inventory/deliveries/{delivery_id}/cancel")
def cancel_delivery(
    delivery_id: int,
    req: ReversalIn,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    """Cancel a delivery note: the product returns to the yard and the order balance reopens."""
    try:
        d = cancel_delivery_order(
            session, delivery_id=delivery_id, reason=req.reason, username=ctx.username, user_role=ctx.role_code
        )
        return {
            "ok": True,
            "delivery_number": d.delivery_number,
            "status": d.status,
            "message_ar": "أُلغي إذن التسليم وأُعيدت الكمية إلى مخزن المنتج التام",
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/inventory/deliveries")
def list_deliveries(
    include_simulated: bool = False,
    offset: int = 0,
    limit: int = 200,
    _ctx: AuthContext = Depends(require_perm("inventory.view")),
    session: Session = Depends(get_db),
):
    rows = session.scalars(
        select(DeliveryOrder)
        .where(DeliveryOrder.is_simulated.is_(False) if not include_simulated else true())
        .order_by(DeliveryOrder.id.desc())
        .offset(max(0, offset))
        .limit(max(1, min(500, limit)))
    ).all()
    return [
        {
            "id": d.id,
            "delivery_number": d.delivery_number,
            "customer_id": d.customer_id,
            "customer_name": d.customer.name if d.customer else "",
            "work_order_number": d.work_order.order_number if d.work_order else "-",
            "total_delivered_kg": d.total_delivered_kg,
            "remaining_order_kg": d.remaining_order_kg,
            "vehicle_number": d.vehicle_number,
            "driver_name": d.driver_name,
            "delivery_date": d.delivery_date.strftime("%Y-%m-%d %H:%M"),
            "status": d.status,
            "created_by": d.created_by,
        }
        for d in rows
    ]


@router.post("/inventory/deliveries")
def add_delivery(
    req: DeliveryIn,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    try:
        d = create_delivery_order(
            session,
            customer_id=req.customer_id,
            recipe_id=req.recipe_id,
            delivered_qty_kg=req.delivered_qty_kg,
            work_order_id=req.work_order_id,
            sales_invoice_id=req.sales_invoice_id,
            warehouse_location=req.warehouse_location,
            vehicle_number=req.vehicle_number,
            driver_name=req.driver_name,
            notes=req.notes,
            username=ctx.username,
            user_role=ctx.role_code,
            is_simulated=req.is_simulated,
        )
        return {"ok": True, "id": d.id, "delivery_number": d.delivery_number}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/inventory/finished-movements")
def list_finished_movements(
    finished_product_id: Optional[int] = None,
    recipe_id: Optional[int] = None,
    delivery_id: Optional[int] = None,
    invoice_id: Optional[int] = None,
    offset: int = 0,
    limit: int = 300,
    _ctx: AuthContext = Depends(require_perm("inventory.view")),
    session: Session = Depends(get_db),
):
    """دفتر حركات المنتج التام: كل صرف مرتبط بالباتشة وإذن التسليم والفاتورة."""
    q = select(FinishedProductMovement)
    if finished_product_id is not None:
        q = q.where(FinishedProductMovement.finished_product_id == finished_product_id)
    if recipe_id:
        q = q.where(FinishedProductMovement.recipe_id == recipe_id)
    if delivery_id:
        q = q.where(FinishedProductMovement.delivery_id == delivery_id)
    if invoice_id:
        q = q.where(FinishedProductMovement.invoice_id == invoice_id)
    rows = session.scalars(
        q.order_by(FinishedProductMovement.id.desc()).offset(max(0, offset)).limit(max(1, min(1000, limit)))
    ).all()
    return [
        {
            "id": m.id,
            "movement_number": m.movement_number,
            "movement_type": m.movement_type,
            "product_code": m.finished_product.product_code if m.finished_product else None,
            "recipe_name": m.recipe.name if m.recipe else "",
            "warehouse_location": m.warehouse_location,
            "qty_change_kg": m.qty_change_kg,
            "balance_after_kg": m.balance_after_kg,
            "delivery_id": m.delivery_id,
            "invoice_id": m.invoice_id,
            "performed_by": m.performed_by,
            "reason": m.reason,
            "created_at": m.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        }
        for m in rows
    ]


@router.get("/inventory/negative-balances")
def list_negative_balances(
    _ctx: AuthContext = Depends(require_perm("inventory.view")),
    session: Session = Depends(get_db),
):
    """تقرير الأرصدة السالبة (خامات ومنتج تام) مع الحركة التي سبّبتها والباتشات الموسومة."""
    raw = session.scalars(
        select(RawMaterialStock)
        .where(RawMaterialStock.current_qty_kg < -1e-9)
        .order_by(RawMaterialStock.current_qty_kg)
    ).all()
    finished = session.scalars(
        select(FinishedProductStock)
        .where(FinishedProductStock.available_qty_kg < -1e-9)
        .order_by(FinishedProductStock.available_qty_kg)
    ).all()
    raw_rows = []
    for st in raw:
        last_txn = session.scalar(
            select(InventoryTransaction)
            .where(
                InventoryTransaction.material_id == st.material_id,
                InventoryTransaction.warehouse_location == st.warehouse_location,
            )
            .order_by(InventoryTransaction.id.desc())
        )
        raw_rows.append(
            {
                "material_id": st.material_id,
                "material_name": st.material.name if st.material else "",
                "warehouse_location": st.warehouse_location,
                "balance_kg": st.current_qty_kg,
                "last_txn": last_txn.txn_number if last_txn else None,
                "last_txn_reference": (
                    f"{last_txn.reference_type}-{last_txn.reference_id}"
                    if last_txn and last_txn.reference_type
                    else None
                ),
            }
        )
    flagged = session.scalars(
        select(ProductionBatch)
        .where(ProductionBatch.data_quality_flag.like("%NEGATIVE_STOCK_CONSUMPTION%"))
        .order_by(ProductionBatch.id.desc())
        .limit(50)
    ).all()
    return {
        "raw_materials": raw_rows,
        "finished_goods": [
            {
                "recipe_id": f.recipe_id,
                "recipe_name": f.recipe.name if f.recipe else "",
                "warehouse_location": f.warehouse_location,
                "available_qty_kg": f.available_qty_kg,
            }
            for f in finished
        ],
        "flagged_batches": [
            {"batch_number": b.batch_number, "production_date": b.production_date, "flag": b.data_quality_flag}
            for b in flagged
        ],
        "count": len(raw_rows) + len(finished),
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M:%S"),
    }
