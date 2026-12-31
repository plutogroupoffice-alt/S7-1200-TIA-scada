"""MES Endpoints: Customers, Suppliers, Recipes & Calculator, Work Orders, Batches, Alarms & Equipment."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field, StrictInt
from pluto_scada.services import silo_plan, flight, s7_review_settings as review
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.services.oee_service import _hm
from pluto_scada.plc.siemens_s7_manager import s7
from pluto_scada.timeutil import local_now
from pluto_scada.api.deps import AuthContext, get_current_user, get_db, require_any_perm, require_perm
from pluto_scada.db.models import (
    AlarmHistory,
    BatchManualAddition,
    Customer,
    Equipment,
    EventHistory,
    FinishedProduct,
    FinishedProductStock,
    Material,
    ProductionBatch,
    RawMaterialReceipt,
    RawMaterialStock,
    Recipe,
    RecipeVersion,
    SalesInvoice,
    Supplier,
    WorkOrder,
)
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.services import party_service
from pluto_scada.services.inventory_service import consume_for_completed_batch, post_manual_additions
from pluto_scada.services.production_service import (
    create_work_order,
    transition_work_order_status,
    validate_and_dispatch_work_order_to_plc,
    work_order_sheet,
)
from pluto_scada.services.recipe_service import (
    calculate_formula_requirements,
    create_recipe,
    delete_recipe,
    manual_additive_plan,
    recipe_breakdown,
    update_recipe_new_version,
)

router = APIRouter(prefix="/api", tags=["MES, Recipes, Work Orders & Historian"])


class CustomerIn(BaseModel):
    code: Optional[str] = None  # يُولَّد تلقائياً (CUS-0001)
    name: str
    contact_person: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    tax_info: Optional[str] = None
    account_status: str = "ACTIVE"
    # 0 = بلا حد ائتماني؛ أي قيمة تمنع الفواتير الآجلة التي تتجاوزها
    credit_limit: float = 0.0
    notes: Optional[str] = None
    # نوع التعامل: RETAIL قطاعي · WHOLESALE جملة · TOLL تصنيع لدى الغير · BOTH جملة وتصنيع
    customer_type: str = "RETAIL"
    payment_terms_days: int = 0
    # تأكيد صريح من المستخدم بعد عرض الأطراف المشابهة — بدونه يُرفض التكرار
    force_duplicate: bool = False


class SupplierIn(BaseModel):
    code: Optional[str] = None  # يُولَّد تلقائياً (SUP-0001)
    name: str
    contact_person: Optional[str] = None
    phone: Optional[str] = None
    address: Optional[str] = None
    tax_info: Optional[str] = None
    notes: Optional[str] = None
    # تأكيد صريح بعد كشف الطرف المشابه — بدونه يُرفض التكرار
    force_duplicate: bool = False


class RecipeItemIn(BaseModel):
    material_id: int
    percentage: Optional[float] = None
    cost_per_kg: Optional[float] = None
    dosing_type: Optional[str] = None
    # سطر الإضافة اليدوية يُدخل بالكيلوجرام وتُحسب نسبته تلقائياً
    is_manual: Optional[bool] = None
    added_kg: Optional[float] = None


class RecipeCreateIn(BaseModel):
    code: Optional[str] = None  # لا يُكتب يدوياً — السيستم يولّد RCP-0001
    name: str
    description: Optional[str] = None
    batch_size_kg: float = 500.0
    mix_time_s: int = 120
    oil_enabled: bool = False
    oil_delay_s: int = 20
    oil_duration_s: int = 15
    manual_add_enabled: bool = False
    # بند التصنيع (طحن/خلط/عمالة/طاقة) لكل طن — يضاف لتكلفة الخامات
    manufacturing_cost_per_ton: float = 0.0
    # سياسة تسعير الخامات لهذا الإصدار — فارغ/None = اتبع إعداد النظام العام
    pricing_policy: Optional[str] = None
    status: str = "APPROVED"
    version_notes: Optional[str] = None
    items: list[RecipeItemIn] = Field(..., min_length=1)


class FormulaCalcIn(BaseModel):
    recipe_id: int
    version_no: Optional[int] = None
    batch_size_kg: Optional[float] = None
    custom_tons: float = 10.0
    include_simulated: bool = False


class WorkOrderCreateIn(BaseModel):
    customer_id: int
    technician_name: Optional[str] = None
    recipe_id: int
    total_required_kg: float
    batch_size_kg: Optional[float] = None
    oil_enabled: Optional[bool] = None
    # (قديمة) كانت تُدخَل يدوياً — الآن الزيت يُشتق من مكوّنات التركيبة نفسها
    oil_quantity: Optional[float] = None
    oil_unit: Optional[str] = "L"
    # الصومعة رقم إداري اختياري فقط — لا يظهر للمستخدم في نموذج إصدار الأمر
    silo_no: Optional[int] = 1
    oil_delay_s: Optional[int] = None
    oil_duration_s: Optional[int] = None
    mix_time_s: Optional[int] = None
    manual_add_enabled: Optional[bool] = None
    enforce_stock_check: bool = True
    status: str = "APPROVED"
    notes: Optional[str] = None
    is_simulated: bool = False


class WorkOrderStatusIn(BaseModel):
    status: str


class ManualAdditionLineIn(BaseModel):
    material_id: int
    actual_kg: float = Field(..., ge=0)
    notes: Optional[str] = None


class ManualAdditionsIn(BaseModel):
    """The operator's data entry for the manual-additive pause — one row per material."""
    lines: list[ManualAdditionLineIn] = Field(..., min_length=1)
    verified_delta_kg: Optional[float] = None
    operator_name: Optional[str] = None


class AlarmAckIn(BaseModel):
    resolution_notes: Optional[str] = None


class EquipmentMaintIn(BaseModel):
    """2.10.18 — الصيانة الوقائية تُضبط بالدقيقة (وتبقى الساعات مقبولة للتوافق)."""

    maintenance_interval_hours: Optional[float] = None
    maintenance_interval_minutes: Optional[float] = None
    reset_last_maintenance: bool = False
    notes: Optional[str] = None


# ---- Customers ----
@router.get("/customers")
def list_customers(
    _ctx: AuthContext = Depends(
        require_any_perm("customer.manage", "sales.manage", "party.view", "toll.invoice", "report.financial")
    ),
    session: Session = Depends(get_db),
):
    rows = session.scalars(select(Customer).order_by(Customer.id.desc())).all()
    return [
        {
            "id": c.id,
            "code": c.code,
            "name": c.name,
            "contact_person": c.contact_person,
            "phone": c.phone,
            "address": c.address,
            "tax_info": c.tax_info,
            "account_status": c.account_status,
            "credit_limit": float(c.credit_limit or 0.0),
            "notes": c.notes,
            "customer_type": getattr(c, "customer_type", "RETAIL"),
            "payment_terms_days": int(getattr(c, "payment_terms_days", 0) or 0),
        }
        for c in rows
    ]


@router.post("/customers")
def add_customer(
    req: CustomerIn,
    ctx: AuthContext = Depends(require_perm("customer.manage")),
    session: Session = Depends(get_db),
):
    dup = session.scalar(
        select(Customer.id).where(func.lower(func.trim(Customer.name)) == req.name.strip().lower())
    )
    if dup is not None:
        raise HTTPException(status_code=400, detail=f"يوجد عميل مسجل بنفس الاسم ({req.name.strip()})")
    # رقم هاتف أو رقم ضريبي مستخدم = نفس الطرف غالباً: يُمنع التكرار إلا بتأكيد صريح
    # من ملف الطرف (شاشة العملاء والموردين) بعد عرض الملفات المتشابهة.
    if not getattr(req, "force_duplicate", False):
        similar = party_service.find_duplicates(
            session, "customer", req.name, req.phone, req.tax_info
        )
        blocking = [d for d in similar if "هاتف" in d.get("reasons_ar", "") or "ضريبي" in d.get("reasons_ar", "")]
        if blocking:
            b = blocking[0]
            raise HTTPException(
                status_code=409,
                detail=(
                    f"يوجد طرف مسجل بنفس بيانات التواصل ({b['code']} — {b['name']}) — "
                    "افتح ملفه بدل إنشاء ملف جديد"
                ),
            )
    # الكود يصدره النظام فقط — أي كود يرسله العميل يُتجاهل
    code = next_serial_code(session, Customer, "code", "CUS", width=4)
    c = Customer(
        code=code,
        name=req.name.strip(),
        contact_person=req.contact_person,
        phone=req.phone,
        address=req.address,
        tax_info=req.tax_info,
        account_status=req.account_status,
        credit_limit=max(0.0, float(req.credit_limit or 0.0)),
        notes=req.notes,
        customer_type=(getattr(req, "customer_type", None) or "RETAIL"),
        payment_terms_days=int(getattr(req, "payment_terms_days", 0) or 0),
    )
    session.add(c)
    session.flush()
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="CREATE_CUSTOMER", entity_type="Customer", entity_id=c.code)
    return {"ok": True, "id": c.id, "code": c.code}


@router.put("/customers/{cid}")
def edit_customer(
    cid: int,
    req: CustomerIn,
    ctx: AuthContext = Depends(require_perm("customer.manage")),
    session: Session = Depends(get_db),
):
    c = session.get(Customer, cid)
    if c is None:
        raise HTTPException(status_code=404, detail="العميل غير موجود")
    dup = session.scalar(
        select(Customer.id).where(
            func.lower(func.trim(Customer.name)) == req.name.strip().lower(), Customer.id != c.id
        )
    )
    if dup is not None:
        raise HTTPException(status_code=400, detail=f"يوجد عميل آخر بنفس الاسم ({req.name.strip()})")
    c.name = req.name.strip()
    c.contact_person = req.contact_person
    c.phone = req.phone
    c.address = req.address
    c.tax_info = req.tax_info
    c.account_status = req.account_status
    c.credit_limit = max(0.0, float(req.credit_limit or 0.0))
    c.notes = req.notes
    c.customer_type = getattr(req, "customer_type", None) or getattr(c, "customer_type", "RETAIL")
    c.payment_terms_days = int(getattr(req, "payment_terms_days", getattr(c, "payment_terms_days", 0)) or 0)
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="UPDATE_CUSTOMER", entity_type="Customer", entity_id=c.code)
    return {"ok": True}


@router.delete("/customers/{cid}")
def delete_customer(
    cid: int,
    ctx: AuthContext = Depends(require_perm("customer.manage")),
    session: Session = Depends(get_db),
):
    """Delete a customer that has no financial or production history yet."""
    c = session.get(Customer, cid)
    if c is None:
        raise HTTPException(status_code=404, detail="العميل غير موجود")
    invoices = session.scalar(select(func.count()).select_from(SalesInvoice).where(SalesInvoice.customer_id == cid)) or 0
    orders = session.scalar(select(func.count()).select_from(WorkOrder).where(WorkOrder.customer_id == cid)) or 0
    if invoices or orders:
        raise HTTPException(
            status_code=400,
            detail=(
                f"لا يمكن حذف العميل {c.name}: له {invoices} فاتورة و{orders} أمر تشغيل مرتبط. "
                "أوقف حسابه (موقوف/مغلق) بدلاً من حذفه حفاظاً على سلامة السجلات المالية."
            ),
        )
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="DELETE_CUSTOMER",
              entity_type="Customer", entity_id=c.code, old_value={"name": c.name})
    session.delete(c)
    return {"ok": True, "message_ar": f"تم حذف العميل {c.name}"}


# ---- Suppliers ----
@router.get("/suppliers")
def list_suppliers(
    _ctx: AuthContext = Depends(
        require_any_perm("customer.manage", "party.view", "purchase.view", "spare.parts")
    ),
    session: Session = Depends(get_db),
):
    rows = session.scalars(select(Supplier).order_by(Supplier.id.desc())).all()
    return [
        {
            "id": s.id,
            "code": s.code,
            "name": s.name,
            "contact_person": s.contact_person,
            "phone": s.phone,
            "address": s.address,
            "tax_info": s.tax_info,
            "notes": s.notes,
        }
        for s in rows
    ]


@router.post("/suppliers")
def add_supplier(
    req: SupplierIn,
    ctx: AuthContext = Depends(require_perm("customer.manage")),
    session: Session = Depends(get_db),
):
    if not getattr(req, "force_duplicate", False):
        similar = party_service.find_duplicates(
            session, "supplier", req.name, req.phone, req.tax_info
        )
        blocking = [d for d in similar if "هاتف" in d.get("reasons_ar", "") or "ضريبي" in d.get("reasons_ar", "")]
        if blocking:
            b = blocking[0]
            raise HTTPException(
                status_code=409,
                detail=(
                    f"يوجد مورد مسجل بنفس بيانات التواصل ({b['code']} — {b['name']}) — "
                    "افتح ملفه بدل إنشاء ملف جديد"
                ),
            )
    code = next_serial_code(session, Supplier, "code", "SUP", width=4)
    sup = Supplier(
        code=code,
        name=req.name.strip(),
        contact_person=req.contact_person,
        phone=req.phone,
        address=req.address,
        tax_info=req.tax_info,
        notes=req.notes,
    )
    session.add(sup)
    session.flush()
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="CREATE_SUPPLIER", entity_type="Supplier", entity_id=sup.code)
    return {"ok": True, "id": sup.id, "code": sup.code}


@router.put("/suppliers/{sid}")
def update_supplier(
    sid: int,
    req: SupplierIn,
    ctx: AuthContext = Depends(require_perm("customer.manage")),
    session: Session = Depends(get_db),
):
    """تعديل بطاقة المورد — الاسم والتواصل والبيانات الضريبية بلا مساس بالحركات."""
    sup = session.get(Supplier, sid)
    if sup is None:
        raise HTTPException(status_code=404, detail="المورد غير موجود")
    old = {"name": sup.name, "phone": sup.phone, "contact_person": sup.contact_person}
    sup.name = req.name.strip()
    sup.contact_person = req.contact_person
    sup.phone = req.phone
    sup.address = req.address
    sup.tax_info = req.tax_info
    if req.notes is not None:
        sup.notes = req.notes
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="UPDATE_SUPPLIER",
              entity_type="Supplier", entity_id=sup.code, old_value=old,
              new_value={"name": sup.name, "phone": sup.phone, "contact_person": sup.contact_person})
    session.flush()
    return {"ok": True, "message_ar": f"تم تعديل بيانات المورد {sup.name}"}


@router.delete("/suppliers/{sid}")
def delete_supplier(
    sid: int,
    ctx: AuthContext = Depends(require_perm("customer.manage")),
    session: Session = Depends(get_db),
):
    """Delete a supplier that has no receipts recorded against it."""
    sup = session.get(Supplier, sid)
    if sup is None:
        raise HTTPException(status_code=404, detail="المورد غير موجود")
    receipts = session.scalar(
        select(func.count()).select_from(RawMaterialReceipt).where(RawMaterialReceipt.supplier_id == sid)
    ) or 0
    if receipts:
        raise HTTPException(
            status_code=400,
            detail=f"لا يمكن حذف المورد {sup.name}: له {receipts} إذن استلام مسجّل — أوقفه بدلاً من حذفه.",
        )
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="DELETE_SUPPLIER",
              entity_type="Supplier", entity_id=sup.code, old_value={"name": sup.name})
    session.delete(sup)
    return {"ok": True, "message_ar": f"تم حذف المورد {sup.name}"}


# ---- Recipes & Smart Calculator ----
@router.get("/recipes")
def list_recipes(
    ctx: AuthContext = Depends(
        require_any_perm("recipe.view", "inventory.manage", "workorder.view", "sales.manage")
    ),
    session: Session = Depends(get_db),
):
    """Recipe register.

    Holders of ``recipe.view`` receive the full formula. Warehouse / dispatch roles that
    only need to name a recipe on a delivery or a work order receive identity fields only
    (no percentages, no material lines, no costs) — least privilege without breaking the flow.
    """
    can_cost = "recipe.cost" in ctx.permissions
    recs = session.scalars(select(Recipe).order_by(Recipe.id.desc())).all()
    if "recipe.view" not in ctx.permissions:
        return [
            {
                "id": r.id,
                "code": r.code,
                "name": r.name,
                "status": r.status,
                "current_version_no": r.current_version_no,
                "default_batch_size_kg": r.default_batch_size_kg,
                "versions": [],
                "items": [],
            }
            for r in recs
        ]
    out: list[dict[str, Any]] = []
    for r in recs:
        cur_ver = next((v for v in r.versions if v.version_no == r.current_version_no), (r.versions[0] if r.versions else None))
        out.append(
            {
                "id": r.id,
                "code": r.code,
                "name": r.name,
                "description": r.description,
                "current_version_no": r.current_version_no,
                "status": r.status,
                "default_batch_size_kg": r.default_batch_size_kg,
                "default_mix_time_s": r.default_mix_time_s,
                "oil_enabled": r.oil_enabled,
                "oil_delay_s": r.oil_delay_s,
                "oil_duration_s": r.oil_duration_s,
                "manual_add_enabled": r.manual_add_enabled,
                "manufacturing_cost_per_ton": (
                    float(r.manufacturing_cost_per_ton or 0.0) if can_cost else None
                ),
                "pricing_policy": (getattr(cur_ver, "pricing_policy", "") or "") if can_cost else None,
                "approved_by": r.approved_by,
                "created_at": r.created_at.strftime("%Y-%m-%d"),
                "versions": [
                    {
                        "id": v.id,
                        "version_no": v.version_no,
                        "notes": v.notes,
                        "pricing_policy": getattr(v, "pricing_policy", "") or "",
                        "created_at": v.created_at.strftime("%Y-%m-%d %H:%M"),
                        "items": [
                            {
                                "material_id": it.material_id,
                                "material_code": it.material.code if it.material else "",
                                "material_name": it.material.name if it.material else "",
                                "percentage": it.percentage,
                                "qty_per_ton_kg": it.qty_per_ton_kg,
                                "target_qty_per_batch_kg": it.target_qty_per_batch_kg,
                                "unit_cost": it.unit_cost_snapshot if can_cost else None,
                                "dosing_type": it.dosing_type,
                            }
                            for it in v.items
                        ],
                    }
                    for v in r.versions
                ],
                "items": [
                    {
                        "material_id": it.material_id,
                        "material_code": it.material.code if it.material else "",
                        "material_name": it.material.name if it.material else "",
                        "percentage": it.percentage,
                        "qty_per_ton_kg": it.qty_per_ton_kg,
                        "target_qty_per_batch_kg": it.target_qty_per_batch_kg,
                        "unit_cost": it.unit_cost_snapshot if can_cost else None,
                        "dosing_type": it.dosing_type,
                    }
                    for it in (cur_ver.items if cur_ver else [])
                ],
            }
        )
    return out


@router.post("/recipes")
def add_recipe(
    req: RecipeCreateIn,
    ctx: AuthContext = Depends(require_perm("recipe.manage")),
    session: Session = Depends(get_db),
):
    try:
        rec = create_recipe(
            session,
            code=req.code,
            name=req.name,
            description=req.description,
            batch_size_kg=req.batch_size_kg,
            mix_time_s=req.mix_time_s,
            oil_enabled=req.oil_enabled,
            oil_delay_s=req.oil_delay_s,
            oil_duration_s=req.oil_duration_s,
            manual_add_enabled=req.manual_add_enabled,
            status=req.status,
            items=[i.model_dump() for i in req.items],
            legacy_kinco=not s7.profile.enabled,
            username=ctx.username,
            user_role=ctx.role_code,
            manufacturing_cost_per_ton=req.manufacturing_cost_per_ton,
            pricing_policy=req.pricing_policy,
        )
        return {"ok": True, "id": rec.id, "code": rec.code, "version_no": rec.current_version_no}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/recipes/{recipe_id}")
def update_recipe(
    recipe_id: int,
    req: RecipeCreateIn,
    ctx: AuthContext = Depends(require_perm("recipe.manage")),
    session: Session = Depends(get_db),
):
    try:
        rec = update_recipe_new_version(
            session,
            recipe_id=recipe_id,
            name=req.name,
            description=req.description,
            batch_size_kg=req.batch_size_kg,
            mix_time_s=req.mix_time_s,
            oil_enabled=req.oil_enabled,
            oil_delay_s=req.oil_delay_s,
            oil_duration_s=req.oil_duration_s,
            manual_add_enabled=req.manual_add_enabled,
            status=req.status,
            version_notes=req.version_notes,
            items=[i.model_dump() for i in req.items],
            legacy_kinco=not s7.profile.enabled,
            username=ctx.username,
            user_role=ctx.role_code,
            manufacturing_cost_per_ton=req.manufacturing_cost_per_ton,
            pricing_policy=req.pricing_policy,
        )
        return {"ok": True, "id": rec.id, "new_version_no": rec.current_version_no}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/recipes/{recipe_id}")
def remove_recipe(
    recipe_id: int,
    ctx: AuthContext = Depends(require_perm("recipe.manage")),
    session: Session = Depends(get_db),
):
    """Delete a formula that was never used; archive it when history depends on it."""
    try:
        return delete_recipe(session, recipe_id=recipe_id, username=ctx.username, user_role=ctx.role_code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/recipes/{recipe_id}/breakdown")
def get_recipe_breakdown(
    recipe_id: int,
    version_no: Optional[int] = None,
    _ctx: AuthContext = Depends(require_perm("recipe.view")),
    session: Session = Depends(get_db),
):
    """Recipe split into hopper materials, manual additives and oil — with kg per batch."""
    try:
        return recipe_breakdown(session, recipe_id, version_no)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/recipes/calculate")
def run_formula_calculator(
    req: FormulaCalcIn,
    ctx: AuthContext = Depends(require_perm("recipe.view")),
    session: Session = Depends(get_db),
):
    try:
        res = calculate_formula_requirements(
            session,
            recipe_id=req.recipe_id,
            version_no=req.version_no,
            batch_size_kg=req.batch_size_kg,
            custom_tons=req.custom_tons,
            is_simulated=req.include_simulated,
        )
        if "recipe.cost" not in ctx.permissions:
            res["cost_per_ton"] = None
            res["cost_per_batch"] = None
            res["cost_10_batches"] = None
            res["cost_100_batches"] = None
            res["total_order_material_cost"] = None
            for key in (
                "materials_cost_per_ton",
                "materials_cost_per_batch",
                "manufacturing_cost_per_ton",
                "manufacturing_cost_per_batch",
                "total_cost_per_ton",
                "total_cost_per_batch",
                "cost_per_kg",
                "order_manufacturing_cost",
                "order_total_cost",
            ):
                res[key] = None
            for it in res["items"]:
                it["unit_cost_per_kg"] = None
                it["cost_per_ton"] = None
                it["cost_1_batch"] = None
                it["cost_order"] = None
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


class ManufacturingCostIn(BaseModel):
    cost_per_ton: float = Field(..., ge=0)


@router.get("/recipes/{recipe_id}/cost")
def get_recipe_cost_sheet(
    recipe_id: int,
    version_no: Optional[int] = None,
    batch_size_kg: Optional[float] = None,
    custom_tons: float = 1.0,
    include_simulated: bool = False,
    ctx: AuthContext = Depends(require_perm("recipe.view")),
    session: Session = Depends(get_db),
):
    """كشف تكلفة التركيبة: خامات + بند تصنيع = تكلفة الطن، وسطر تفصيلي لكل خامة.

    الأرقام بأسعار الخامات الحالية — أي أنها تسعير أمر تشغيل جديد، لا مراجعة تكلفة أمر قديم.
    """
    from pluto_scada.services.costing_service import recipe_cost_sheet

    try:
        sheet = recipe_cost_sheet(
            session,
            recipe_id=recipe_id,
            version_no=version_no,
            batch_size_kg=batch_size_kg,
            custom_tons=custom_tons,
            is_simulated=include_simulated,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    if "recipe.cost" not in ctx.permissions:
        sheet["materials_cost_per_ton"] = None
        sheet["manufacturing_cost_per_ton"] = None
        sheet["total_cost_per_ton"] = None
        sheet["cost_per_kg"] = None
        sheet["materials_cost_per_batch"] = None
        sheet["manufacturing_cost_per_batch"] = None
        sheet["total_cost_per_batch"] = None
        sheet["order_materials_cost"] = None
        sheet["order_manufacturing_cost"] = None
        sheet["order_total_cost"] = None
        for line in sheet["lines"]:
            line["unit_cost_per_kg"] = None
            line["cost_per_ton"] = None
            line["cost_per_batch"] = None
            line["cost_order"] = None
    return sheet


@router.put("/recipes/{recipe_id}/manufacturing-cost")
def set_recipe_manufacturing_cost(
    recipe_id: int,
    req: ManufacturingCostIn,
    ctx: AuthContext = Depends(require_perm("recipe.cost")),
    session: Session = Depends(get_db),
):
    """ضبط بند التصنيع (ج.م/طن) — يُضاف لتكلفة الخامات في تسعير التركيبة."""
    from pluto_scada.services.costing_service import set_manufacturing_cost

    try:
        return set_manufacturing_cost(
            session,
            recipe_id=recipe_id,
            cost_per_ton=req.cost_per_ton,
            username=ctx.username,
            user_role=ctx.role_code,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/work-orders/{wo_id}/cost")
def get_work_order_cost(
    wo_id: int,
    ctx: AuthContext = Depends(require_any_perm("recipe.cost", "workorder.view")),
    session: Session = Depends(get_db),
):
    """تكلفة أمر التشغيل المجمّدة وقت الإصدار + الفرق لو صدر اليوم (للمقارنة)."""
    from pluto_scada.services.costing_service import work_order_cost_sheet

    try:
        sheet = work_order_cost_sheet(session, wo_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    if "recipe.cost" not in ctx.permissions:
        sheet["frozen"] = None
        sheet["current_prices"] = None
        sheet["cost_per_ton"] = None
        sheet["cost_per_kg"] = None
        sheet["variance_per_ton"] = None
    return sheet


class SiloMapIn(BaseModel):
    ids: list[StrictInt | None]


def require_s7_line():
    if not s7.profile.enabled:
        raise HTTPException(409, 'هذه الإعدادات لخط Siemens فقط')


@router.get('/s7/advanced')
def s7_advanced(session: Session = Depends(get_db), _ctx: AuthContext = Depends(require_perm('scada.view'))):
    require_s7_line()
    return dict(groups=review.OPERATOR_SETTINGS_GROUPS, editable=sorted(review.FIELDS),
                values=silo_plan.read(session, review.KEY, {}))


@router.put('/s7/advanced')
def save_s7_advanced(values: dict[str, Any], session: Session = Depends(get_db),
                     ctx: AuthContext = Depends(require_perm('plc.configure'))):
    require_s7_line()
    try:
        review.validate(values)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    old = silo_plan.read(session, review.KEY, {})
    silo_plan.store(session, review.KEY, values, ctx.username)
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action='S7_ADVANCED_REVIEW',
              entity_type='SystemSetting', entity_id=review.KEY, old_value=old, new_value=values)
    return {'ok': True}


@router.get('/s7/flight/{slot}')
def flight_profile(slot: int, session: Session = Depends(get_db),
                   _ctx: AuthContext = Depends(require_perm('scada.view'))):
    require_s7_line()
    if not 1 <= slot <= 10:
        raise HTTPException(422, 'رقم الخزان غير صالح')
    mid = silo_plan.slots(session)[slot-1]
    return {'material': mid, 'name': session.scalar(select(Material.name).where(Material.id == mid)),
            'state': silo_plan.read(session, f's7_flight_{slot}_{mid}') if mid else None}


@router.post('/s7/flight/{action}')
def change_flight(action: str, body: flight.Settings | flight.Dose | flight.Record,
                  session: Session = Depends(get_db), ctx: AuthContext = Depends(require_perm('plc.configure'))):
    require_s7_line()
    ids = silo_plan.slots(session)
    if ids[body.bin-1] != body.material:
        raise HTTPException(409, 'تغيّر ربط الخزان — أعد تحميل الإعدادات')
    key = f's7_flight_{body.bin}_{body.material}'
    try:
        silo_plan.validate(session, ids)
        old = silo_plan.read(session, key)
        if action == 'settings' and isinstance(body, flight.Settings):
            if old and dict(old['config'], enabled=body.enabled) == body.model_dump():
                state = dict(old, config=body.model_dump())
            else:
                state = flight.fresh(body, old['sequence'] if old else 0)
        elif action == 'reset' and type(body) is flight.Record and old:
            state = flight.fresh(flight.Settings(**old['config']), old['sequence'])
        elif action == 'review' and isinstance(body, flight.Dose) and old:
            state = flight.learn(old, body)
        else:
            raise ValueError('راجع بيانات التعلم واحفظ إعدادات الخزان أولاً')
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    silo_plan.store(session, key, state, ctx.username)
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action='FLIGHT_'+action.upper(),
              entity_type='SystemSetting', entity_id=key,
              new_value={k:v for k,v in state.items() if k!='last'})
    return state


@router.get('/s7/silos')
def silo_config(session: Session = Depends(get_db), _ctx: AuthContext = Depends(require_perm('workorder.manage'))):
    require_s7_line()
    return {'ids': silo_plan.slots(session), 'materials': [dict(m) for m in silo_plan.materials(session)]}


@router.put('/s7/silos')
def save_silos(body: SiloMapIn, session: Session = Depends(get_db),
               ctx: AuthContext = Depends(require_perm('workorder.manage'))):
    require_s7_line()
    try:
        silo_plan.validate(session, body.ids)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    old = silo_plan.slots(session)
    if old != body.ids:
        silo_plan.set_slots(session, body.ids, ctx.username)
        silo_plan.store(session, silo_plan.ACTIVE, None, ctx.username)
        log_audit(session, username=ctx.username, user_role=ctx.role_code, action='S7_SILO_MAP',
                  entity_type='SystemSetting', entity_id=silo_plan.MAP, old_value=old, new_value=body.ids)
    return {'ok': True}


@router.get('/s7/line-order')
def line_order(session: Session = Depends(get_db), _ctx: AuthContext = Depends(require_perm('scada.view'))):
    require_s7_line()
    return silo_plan.display(session, runtime_instance.active_work_order_id)


@router.get('/s7/order-preview/{wo_id}')
def preview_line_order(wo_id: int, session: Session = Depends(get_db),
                       _ctx: AuthContext = Depends(require_any_perm('workorder.dispatch', 'workorder.manage'))):
    require_s7_line()
    data = silo_plan.display(session, wo_id, preview=True)
    if not data:
        raise HTTPException(409, 'الأمر غير متاح للتفعيل')
    return data


# ---- Work Orders ----
@router.get("/work-orders")
def list_work_orders(
    include_simulated: bool = False,
    include_toll: bool = False,
    _ctx: AuthContext = Depends(require_perm("workorder.view")),
    session: Session = Depends(get_db),
):
    """أوامر التشغيل في قائمة واحدة: أوامر المصنع، ومعها — عند الطلب — أوامر التصنيع لدى الغير.

    كل سطر يحمل ``source`` (PLANT / TOLL) و``is_toll`` حتى يرى المشغّل فوراً لمن هذا الأمر
    وأي خامات سيستهلك، دون أن يخلط بين ما يملكه المصنع وما يملكه العميل.
    """
    from pluto_scada.db.models import TollWorkOrder

    rows = session.scalars(
        select(WorkOrder).where(WorkOrder.is_simulated == include_simulated).order_by(WorkOrder.id.desc())
    ).all()
    plant_rows = [
        {
            "id": w.id,
            "order_number": w.order_number,
            "customer_id": w.customer_id,
            "customer_name": w.customer.name if w.customer else "",
            "recipe_id": w.recipe_id,
            "recipe_name": w.recipe.name if w.recipe else "",
            "recipe_version_no": w.recipe_version.version_no if w.recipe_version else 1,
            "total_required_kg": w.total_required_kg,
            "batch_size_kg": w.batch_size_kg,
            "planned_batches": w.planned_batches,
            "completed_batches": w.completed_batches,
            "actual_produced_kg": w.actual_produced_kg,
            "delivered_kg": w.delivered_kg,
            "progress_pct": round((w.completed_batches / max(1, w.planned_batches)) * 100.0, 1),
            "oil_enabled": w.oil_enabled,
            "oil_delay_s": w.oil_delay_s,
            "oil_duration_s": w.oil_duration_s,
            "oil_liters": getattr(w, "oil_liters", 0.0),
            "raw_weight_kg": getattr(w, "raw_weight_kg", 0.0),
            "manual_add_kg": getattr(w, "manual_add_kg", 0.0),
            "silo_no": getattr(w, "silo_no", 1),
            "mix_time_s": w.mix_time_s,
            "status": w.status,
            "coverage_policy": getattr(w, "coverage_policy", "CHECK_STOCK") or "CHECK_STOCK",
            "plc_dispatched": w.plc_dispatched,
            "is_simulated": w.is_simulated,
            "created_at": w.created_at.strftime("%Y-%m-%d %H:%M"),
            "source": "PLANT",
            "source_ar": "للمصنع",
            "is_toll": False,
            "dispatchable": True,
        }
        for w in rows
    ]
    if not include_toll:
        return plant_rows

    # نطاق الصلاحية: مشغّل الخط يرى فقط أوامر التصنيع المفتوحة (التي جاءت له)،
    # ولا يرى أوامر بقية العملاء المكتملة أو المغلقة. المحاسب والمشرف يرون الكل.
    sees_all_toll = bool({"toll.view", "toll.manage"} & set(_ctx.permissions))
    toll_query = select(TollWorkOrder)
    if not sees_all_toll:
        toll_query = toll_query.where(TollWorkOrder.status.in_(("RELEASED", "PRODUCED")))

    toll_rows = []
    for w in session.scalars(toll_query.order_by(TollWorkOrder.id.desc())).all():
        toll_rows.append(
            {
                "id": w.id,
                "order_number": w.order_number,
                "customer_id": w.customer_id,
                "customer_name": w.customer.name if w.customer else "",
                "recipe_id": w.customer_recipe_id,
                "recipe_name": w.recipe.name if w.recipe else "",
                "recipe_version_no": 1,
                "total_required_kg": w.qty_required_kg,
                "batch_size_kg": (w.recipe.batch_size_kg if w.recipe else 0.0),
                "planned_batches": (
                    int(math.ceil(float(w.qty_required_kg) / float(w.recipe.batch_size_kg)))
                    if w.recipe and float(w.recipe.batch_size_kg or 0) > 0
                    else None
                ),
                "completed_batches": 0,
                "actual_produced_kg": w.qty_produced_kg,
                "delivered_kg": 0.0,
                "progress_pct": round(
                    min(100.0, (float(w.qty_produced_kg or 0.0) / max(1e-9, float(w.qty_required_kg))) * 100.0), 1
                ),
                "oil_enabled": bool(getattr(w.recipe, "oil_enabled", False)) if w.recipe else False,
                # ما لا ينطبق على تصنيع الغير يُرسل null — لا صفر يوهم بأن هناك قيمة مقيسة
                "oil_delay_s": None,
                "oil_duration_s": None,
                "oil_liters": None,
                "raw_weight_kg": None,
                "manual_add_kg": None,
                "silo_no": None,
                "mix_time_s": (getattr(w.recipe, "mix_time_s", None) if w.recipe else None),
                "status": w.status,
                "coverage_policy": getattr(w, "coverage_policy", "CUSTOMER_ONLY") or "CUSTOMER_ONLY",
                "plc_dispatched": False,
                "is_simulated": False,
                "created_at": w.released_at.strftime("%Y-%m-%d %H:%M"),
                "source": "TOLL",
                "source_ar": "تصنيع لدى الغير",
                "is_toll": True,
                "dispatchable": False,
            }
        )
    return toll_rows + plant_rows


class UnifiedProduceIn(BaseModel):
    """تسجيل إنتاج أي أمر من الشاشة نفسها — والمحرّك يختار مالك الخامة من نطاق الأمر."""

    produced_kg: Optional[float] = None
    batch_ref: Optional[str] = None
    actual_items: list[dict[str, Any]] = []
    # يُترك فارغاً ليُحترم القرار المحفوظ على الأمر (coverage_policy)
    shortfall_policy: Optional[str] = None
    plant_price_per_kg: Optional[float] = None
    plant_supply_tax_rate: float = 0.0


@router.get("/work-orders/{order_ref}/production")
def production_sheet_for_order(
    order_ref: str,
    _ctx: AuthContext = Depends(require_any_perm("workorder.view", "workorder.manage", "toll.view", "toll.execute")),
    session: Session = Depends(get_db),
):
    """ورقة إنتاج أي أمر: نفس الشكل للنوعين، والاختلاف في **مالك الخامة** لا في الشاشة."""
    from pluto_scada.db.models import CustomerMaterial, ProductionBatch, TollWorkOrder, WorkOrder
    from pluto_scada.services import toll_service

    ref = str(order_ref).strip().upper()
    plant = session.get(WorkOrder, int(ref)) if ref.isdigit() else None
    toll = None
    if plant is None:
        plant = session.scalar(select(WorkOrder).where(WorkOrder.order_number == ref))
    if plant is None:
        toll = session.scalar(select(TollWorkOrder).where(TollWorkOrder.order_number == ref))
    if plant is None and toll is None:
        raise HTTPException(status_code=404, detail="أمر الشغل غير موجود")

    if plant is not None:
        batches = session.scalars(
            select(ProductionBatch).where(ProductionBatch.work_order_id == plant.id).order_by(ProductionBatch.id.desc()).limit(30)
        ).all()

        # 2.10.15 — أمر المصنع كان يخرج بـ `requirement: []` دائماً، فيُفتح «ورقة
        # الإنتاج» على شاشة تبدو فارغة: لا مكوّنات ولا استهلاك ولا مخزون. الورقة
        # التي تُطبع على الخط تحمل المكوّنات (اقتُطعت من هنا خطأً)، والورقة التي
        # تُفتح على الشاشة لا تحمل شيئاً — نفس الأمر ونفس التركيبة.
        requirement = []
        if plant.recipe is not None:
            batches_count = float(plant.total_required_kg or 0.0) / max(
                1e-9, float(plant.recipe.default_batch_size_kg or 1000.0)
            )
            version = None
            if getattr(plant, "recipe_version_id", None):
                version = session.get(RecipeVersion, plant.recipe_version_id)
            if version is None:
                version = session.scalars(
                    select(RecipeVersion)
                    .where(RecipeVersion.recipe_id == plant.recipe_id)
                    .order_by(RecipeVersion.version_no.desc())
                    .limit(1)
                ).first()
            for item in (version.items if version is not None else []):
                mat = item.material
                if mat is None:
                    continue
                need = round(float(item.target_qty_per_batch_kg or item.qty_per_ton_kg or 0.0) * batches_count, 3)
                stock = session.scalar(
                    select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
                        RawMaterialStock.material_id == mat.id
                    )
                )
                requirement.append(
                    {
                        "material_id": mat.id,
                        "material_name": mat.name,
                        "theoretical_kg": need,
                        # لأمر المصنع: «الرصيد المتاح» هو مخزون المصنع، لا أمانة عميل
                        "trust_balance_kg": round(float(stock or 0.0), 3),
                        "has_account": True,
                        "dosing_type": item.dosing_type,
                    }
                )

        return {
            "scope": "PLANT",
            "owner": "PLANT",
            "owner_ar": "مخزون المصنع",
            "order_number": plant.order_number,
            "customer_name": plant.customer.name if plant.customer else "",
            "recipe_name": plant.recipe.name if plant.recipe else "",
            "qty_required_kg": round(float(plant.total_required_kg or 0.0), 3),
            "qty_produced_kg": round(float(plant.actual_produced_kg or 0.0), 3),
            "coverage_policy": getattr(plant, "coverage_policy", "CHECK_STOCK"),
            "recorded_from_line": True,
            "manual_entry": False,
            "requirement": requirement,
            "batches": [
                {
                    "batch_number": b.batch_number,
                    "status": b.status,
                    "target_kg": b.target_weight_kg,
                    "actual_kg": b.actual_output_weight_kg,
                    "started_at": b.started_at.strftime("%Y-%m-%d %H:%M") if b.started_at else None,
                }
                for b in batches
            ],
        }

    requirement = toll_service._requirement(session, toll.recipe, float(toll.qty_required_kg))  # noqa: SLF001
    items = []
    for row in requirement:
        mid = row.get("material_id")
        acct = None
        if mid:
            acct = session.scalar(
                select(CustomerMaterial).where(
                    CustomerMaterial.customer_id == toll.customer_id, CustomerMaterial.material_id == mid
                )
            )
        items.append(
            {
                "material_id": mid,
                "material_name": row.get("name"),
                "theoretical_kg": row.get("theoretical_kg"),
                "trust_balance_kg": row.get("balance_kg"),
                "has_account": acct is not None,
            }
        )
    return {
        "scope": "TOLL",
        "owner": "CUSTOMER",
        "owner_ar": "أمانة العميل",
        "order_number": toll.order_number,
        "customer_name": toll.customer.name if toll.customer else "",
        "recipe_name": toll.recipe.name if toll.recipe else "",
        "qty_required_kg": round(float(toll.qty_required_kg or 0.0), 3),
        "qty_produced_kg": round(float(toll.qty_produced_kg or 0.0), 3),
        "coverage_policy": getattr(toll, "coverage_policy", "CUSTOMER_ONLY"),
        "fee_per_kg": toll.fee_per_kg,
        "recorded_from_line": False,
        "manual_entry": True,
        "status": toll.status,
        "requirement": items,
        "batches": [],
    }


@router.post("/work-orders/{order_ref}/produce")
def produce_any_work_order(
    order_ref: str,
    req: UnifiedProduceIn,
    ctx: AuthContext = Depends(require_any_perm("workorder.manage", "toll.manage", "toll.execute")),
    session: Session = Depends(get_db),
):
    """**نقطة إنتاج واحدة** لكل أمر — للمصنع أو لحساب الغير.

    الفرق الحقيقي بين النوعين ليس الشاشة بل **مالك الخامة**:
    - أمر المصنع: الباتشات تُسجَّل من الخط نفسه (historian) وتُخصم من مخزون المصنع؛ فالتسجيل
      اليدوي هنا مرفوض برسالة تشرح ذلك بدل صفر كاذب.
    - أمر الغير: تُسجَّل الكمية والاستهلاك الفعلي، وتُخصم من أمانة العميل، والزائد يُحسم بالسياسة
      المحفوظة على الأمر (توقف أو تغطية المصنع بفاتورة خامة).
    """
    from pluto_scada.db.models import TollWorkOrder, WorkOrder
    from pluto_scada.services import toll_service

    ref = str(order_ref).strip().upper()
    # البادئة تحسم النطاق (WO- للمصنع · TWO- للغير)؛ والرقم وحده يعني أمر المصنع افتراضاً.
    plant = None
    toll = None
    if ref.isdigit():
        plant = session.get(WorkOrder, int(ref))
    if plant is None and toll is None:
        plant = session.scalar(select(WorkOrder).where(WorkOrder.order_number == ref))
        toll = session.scalar(select(TollWorkOrder).where(TollWorkOrder.order_number == ref)) if plant is None else None
    if plant is None and toll is None:
        raise HTTPException(status_code=404, detail="أمر الشغل غير موجود")

    if plant is not None:
        from pluto_scada.db.models import ProductionBatch

        batches = session.scalars(
            select(ProductionBatch)
            .where(ProductionBatch.work_order_id == plant.id)
            .order_by(ProductionBatch.id.desc())
            .limit(50)
        ).all()
        # 2.10.16 — `ok: True` على طلب مرفوض.
        #
        # كان المسار يرد 200 مع `ok: True` ثم يقول في الرسالة «لا يُقبل إدخال
        # يدوي هنا». واجهة تُقرأ فيها الحالة من `ok` تُعلن للمستخدم أن الإنتاج
        # سُجّل — ولا شيء سُجّل: الباتشات صفر والمخزون كما هو والقيود لا شيء.
        # الصواب: الرفض يُعلَن صراحةً كي لا تُخفي الشاشة حقيقة أن لا شيء حُفظ.
        return {
            "ok": False,
            "applied": False,
            "rejected": True,
            "scope": "PLANT",
            "owner": "PLANT",
            "owner_ar": "مخزون المصنع",
            "order_number": plant.order_number,
            "recorded_from_line": True,
            "batches": [
                {
                    "id": b.id,
                    "batch_number": b.batch_number,
                    "target_kg": b.target_weight_kg,
                    "actual_kg": b.actual_output_weight_kg,
                    "status": b.status,
                    "started_at": b.started_at.strftime("%Y-%m-%d %H:%M") if b.started_at else None,
                }
                for b in batches
            ],
            "message_ar": (
                "إنتاج أمر المصنع يُسجَّل من خط الإنتاج نفسه (كل باتشة تُخصم من مخزون المصنع فور "
                "إقفالها). لا يُقبل إدخال يدوي هنا — راجع سجل الباتشات أدناه."
            ),
        }

    try:
        res = toll_service.produce(
            session,
            work_order_id=toll.id,
            produced_kg=req.produced_kg,
            actual_items=req.actual_items or None,
            shortfall_policy=req.shortfall_policy,
            plant_price_per_kg=req.plant_price_per_kg,
            plant_supply_tax_rate=req.plant_supply_tax_rate,
            batch_ref=req.batch_ref,
            username=ctx.username,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "scope": "TOLL", "owner": "CUSTOMER", "owner_ar": "أمانة العميل", **res}


@router.get("/work-orders/preview")
def preview_work_order_split(
    recipe_id: int,
    batch_size_kg: float | None = None,
    mix_time_s: int | None = None,
    _ctx: AuthContext = Depends(require_perm("workorder.manage")),
    session: Session = Depends(get_db),
):
    """
    معاينة الأوزان التي سيُصدر بها أمر الشغل **قبل** إصداره:

    * وزن الميزان (WEIGHT_SP) = خامات الصوامع فقط.
    * مجموع الإضافات اليدوية (بوابة التحقق).
    * الزيت باللتر وثواني الضخ — مشتقة من التركيبة وليس إدخالاً يدوياً.
    """
    from pluto_scada.db.models import Recipe
    from pluto_scada.services.oil_service import oil_plan_from_recipe

    rec = session.get(Recipe, recipe_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="التركيبة غير موجودة")
    ver = session.scalar(
        select(RecipeVersion).where(
            RecipeVersion.recipe_id == rec.id,
            RecipeVersion.version_no == rec.current_version_no,
        )
    )
    if ver is None:
        raise HTTPException(status_code=404, detail="إصدار التركيبة غير موجود")
    batch = float(batch_size_kg or ver.batch_size_kg)
    mix = int(mix_time_s or ver.mix_time_s)
    plan = oil_plan_from_recipe(
        session, recipe_version_id=ver.id, batch_size_kg=batch, mix_time_s=mix
    )
    return {
        "recipe_id": rec.id,
        "recipe_version_no": ver.version_no,
        "batch_size_kg": round(batch, 2),
        "mix_time_s": mix,
        **plan,
        "weight_setpoint_kg": plan["silo_kg"],
        "manual_add_expected_kg": plan["manual_kg"],
        "message_ar": (
            f"وزن الميزان {plan['silo_kg']:.2f} كجم + إضافات يدوية {plan['manual_kg']:.2f} كجم"
            + (
                f" + زيت {plan['oil_liters']:.2f} لتر ({plan['oil_duration_s']} ثانية بعد "
                f"{plan['oil_delay_s']} ثانية من الخلط)"
                if plan["oil_liters"] > 0
                else " (بدون زيت)"
            )
        ),
    }


@router.post("/work-orders")
def add_work_order(
    req: WorkOrderCreateIn,
    ctx: AuthContext = Depends(require_perm("workorder.manage")),
    session: Session = Depends(get_db),
):
    try:
        wo = create_work_order(
            session,
            customer_id=req.customer_id,
            recipe_id=req.recipe_id,
            total_required_kg=req.total_required_kg,
            batch_size_kg=req.batch_size_kg,
            oil_enabled=req.oil_enabled,
            oil_delay_s=req.oil_delay_s,
            oil_duration_s=req.oil_duration_s,
            silo_no=req.silo_no,
            mix_time_s=req.mix_time_s,
            manual_add_enabled=req.manual_add_enabled,
            enforce_stock_check=req.enforce_stock_check,
            status=req.status,
            notes=req.notes,
            technician_name=req.technician_name,
            username=ctx.username,
            user_role=ctx.role_code,
            is_simulated=req.is_simulated,
        )
        return {
            "ok": True,
            "id": wo.id,
            "order_number": wo.order_number,
            "planned_batches": wo.planned_batches,
            "technician_name": wo.technician_name,
            "silo_no": wo.silo_no,
            "raw_weight_kg": wo.raw_weight_kg,
            "manual_add_kg": wo.manual_add_kg,
            "oil_liters": wo.oil_liters,
            "oil_duration_s": wo.oil_duration_s,
            "oil_delay_s": wo.oil_delay_s,
            "message_ar": f"تم إصدار أمر التشغيل {wo.order_number} لعدد {wo.planned_batches} باتشة",
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.put("/work-orders/{wo_id}")
def edit_work_order(
    wo_id: int,
    payload: dict = Body(default_factory=dict),
    force: bool = False,
    ctx: AuthContext = Depends(require_perm("workorder.manage")),
    session: Session = Depends(get_db),
):
    """تعديل أمر تشغيل بصلاحية إصداره — ما دام لم يُحمَّل على الخط ولم يُنتج باتشة."""
    try:
        from pluto_scada.services.production_service import update_work_order

        wo = update_work_order(
            session,
            work_order_id=wo_id,
            changes=dict(payload or {}),
            username=ctx.username,
            user_role=ctx.role_code,
            force=force,
            admin_override="user.manage" in ctx.permissions,
        )
        return {
            "ok": True,
            "id": wo.id,
            "order_number": wo.order_number,
            "planned_batches": wo.planned_batches,
            "total_required_kg": wo.total_required_kg,
            "message_ar": f"تم تعديل أمر التشغيل {wo.order_number}",
        }
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/work-orders/{wo_id}")
def remove_work_order(
    wo_id: int,
    force: bool = False,
    ctx: AuthContext = Depends(require_perm("workorder.manage")),
    session: Session = Depends(get_db),
):
    """حذف أمر تشغيل لم يبدأ تنفيذه — وإفراج حجوزات خاماته."""
    try:
        from pluto_scada.services.production_service import delete_work_order

        return delete_work_order(
            session,
            work_order_id=wo_id,
            username=ctx.username,
            user_role=ctx.role_code,
            force=force,
            admin_override="user.manage" in ctx.permissions,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/work-orders/{wo_id}/status")
def change_wo_status(
    wo_id: int,
    req: WorkOrderStatusIn,
    ctx: AuthContext = Depends(require_perm("workorder.manage")),
    session: Session = Depends(get_db),
):
    try:
        wo = transition_work_order_status(
            session, work_order_id=wo_id, new_status=req.status.upper(), username=ctx.username, user_role=ctx.role_code
        )
        return {"ok": True, "status": wo.status}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/work-orders/{wo_id}/dispatch")
async def dispatch_wo_to_plc(
    wo_id: int,
    force_redispatch: bool = False,
    ctx: AuthContext = Depends(require_perm("workorder.dispatch")),
    session: Session = Depends(get_db),
):
    try:
        if s7.profile.enabled:
            raise HTTPException(409, 'استخدم تفعيل على الشاشة — إرسال هذا الأمر خاص بخط Kinco')
        return await validate_and_dispatch_work_order_to_plc(
            session,
            work_order_id=wo_id,
            runtime=runtime_instance,
            username=ctx.username,
            user_role=ctx.role_code,
            force_redispatch=force_redispatch,
        )
    except (ValueError, RuntimeError, PermissionError, ConnectionError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/work-orders-active")
def get_active_work_order(
    _ctx: AuthContext = Depends(require_any_perm("workorder.view", "batch.view", "scada.view")),
    session: Session = Depends(get_db),
):
    """The order the line is currently working under — restored after any restart."""
    wo_id = runtime_instance.active_work_order_id
    if not wo_id:
        return {"active": False, "work_order": None, "reason_ar": "لا يوجد أمر تشغيل محمّل على الخط حالياً"}
    try:
        sheet = work_order_sheet(session, wo_id)
    except ValueError:
        return {"active": False, "work_order": None, "reason_ar": "أمر التشغيل المحمّل لم يعد موجوداً"}
    return {"active": True, "work_order": sheet}


@router.get("/work-orders/{wo_id}")
def get_work_order(
    wo_id: int,
    _ctx: AuthContext = Depends(require_any_perm("workorder.view", "batch.view")),
    session: Session = Depends(get_db),
):
    """Full work-order sheet: customer, recipe breakdown (hoppers + additives + oil),
    technician, issuer and every batch produced under this number."""
    try:
        return work_order_sheet(session, wo_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/work-orders/{wo_id}/activate")
def activate_work_order(
    wo_id: int,
    ctx: AuthContext = Depends(require_any_perm("workorder.dispatch", "workorder.manage")),
    session: Session = Depends(get_db),
    reviewed: dict | None = None,
):
    """Make this the line's active order. Persisted, so a power cut cannot forget it."""
    wo = session.get(WorkOrder, wo_id)
    if wo is None:
        raise HTTPException(status_code=404, detail="أمر التشغيل غير موجود")
    if wo.status in ("COMPLETED", "CANCELLED"):
        raise HTTPException(status_code=400, detail="لا يمكن تفعيل أمر تشغيل مكتمل أو ملغى")
    siemens = s7.profile.enabled
    if siemens:
        if wo.completed_batches >= wo.planned_batches:
            raise HTTPException(409, 'لا توجد باتشات متبقية لهذا الأمر')
        if reviewed and reviewed != silo_plan.display(session, wo.id, preview=True):
            raise HTTPException(409, 'تغيّرت بيانات الأمر أو الصوامع — أعد المعاينة')
        try:
            snapshot = silo_plan.plan(session, wo)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        silo_plan.store(session, silo_plan.ACTIVE, snapshot, ctx.username)
        silo_plan.store(session, 'active_work_order_id', wo.id, ctx.username)
    else:
        runtime_instance.set_active_work_order(wo.id)
    if wo.status in ("DRAFT", "APPROVED", "WAITING"):
        wo.status = "RUNNING"
        if not wo.actual_start_at:
            wo.actual_start_at = local_now()
    log_audit(
        session, username=ctx.username, user_role=ctx.role_code,
        action="ACTIVATE_WORK_ORDER_ON_LINE", entity_type="WorkOrder", entity_id=wo.order_number,
    )
    if siemens:
        session.commit()
        runtime_instance.active_work_order_id = wo_id
    return {"ok": True, "order_number": wo.order_number, "message_ar": f"أمر التشغيل {wo.order_number} أصبح الأمر النشط على الخط"}


@router.get("/current-batch")
def get_current_batch(
    _ctx: AuthContext = Depends(require_any_perm("scada.view", "batch.view")),
    session: Session = Depends(get_db),
):
    """The batch the line is working on right now (survives restarts via the historian)."""
    b = session.scalar(
        select(ProductionBatch)
        .where(ProductionBatch.status.in_(("WEIGHING", "MIXING")), ProductionBatch.is_simulated.is_(False))
        .order_by(ProductionBatch.id.desc())
    )
    if b is None:
        return {
            "active": False,
            "batch": None,
            "reason_ar": "لا توجد باتشة جارية على الخط حالياً",
            # حالة وقفة الإضافة اليدوية تُرسل حتى بلا باتشة: الشاشة تعرض «لا انتظار»
            # بدل فراغ، والوزن المرصود لا يُخترع.
            "manual_add": runtime_instance.get_manual_add_public_state(),
        }
    return {
        "active": True,
        "batch": {
            "id": b.id,
            "batch_number": b.batch_number,
            "status": b.status,
            "target_weight_kg": b.target_weight_kg,
            "work_order_number": b.work_order.order_number if b.work_order else None,
            "recipe_name": b.recipe.name if b.recipe else None,
            "operator_name": b.operator_name,
        },
    }


@router.get("/batches/{batch_id}/manual-additions")
def list_manual_additions(
    batch_id: int,
    _ctx: AuthContext = Depends(require_any_perm("batch.view", "scada.view", "report.production")),
    session: Session = Depends(get_db),
):
    """Planned vs actually-weighed manual additives for one batch."""
    b = session.get(ProductionBatch, batch_id)
    if b is None:
        raise HTTPException(status_code=404, detail="الباتشة غير موجودة")
    planned = manual_additive_plan(session, recipe_version_id=b.recipe_version_id, batch_size_kg=b.target_weight_kg)
    rows = session.scalars(
        select(BatchManualAddition).where(BatchManualAddition.batch_id == b.id).order_by(BatchManualAddition.id)
    ).all()
    return {
        "batch_id": b.id,
        "batch_number": b.batch_number,
        "manual_add_enabled": bool(b.recipe.manual_add_enabled) if b.recipe else False,
        "planned": planned,
        "recorded": [
            {
                "id": r.id,
                "material_id": r.material_id,
                "material_name": r.material_name,
                "planned_kg": r.planned_kg,
                "actual_kg": r.actual_kg,
                "deviation_kg": r.deviation_kg,
                "verified_delta_kg": r.verified_delta_kg,
                "operator_name": r.operator_name,
                "recorded_at": r.recorded_at.strftime("%Y-%m-%d %H:%M:%S"),
                "notes": r.notes,
            }
            for r in rows
        ],
        "recorded_total_kg": round(sum(r.actual_kg for r in rows), 3),
        "planned_total_kg": round(sum(p["planned_kg"] for p in planned), 3),
    }


@router.post("/batches/{batch_id}/manual-additions")
def save_manual_additions(
    batch_id: int,
    req: ManualAdditionsIn,
    ctx: AuthContext = Depends(require_any_perm("scada.control", "workorder.dispatch", "workorder.manage")),
    session: Session = Depends(get_db),
):
    """Persist the operator's manual-additive weighing, one row per material."""
    b = session.get(ProductionBatch, batch_id)
    if b is None:
        raise HTTPException(status_code=404, detail="الباتشة غير موجودة")

    planned_map = {
        p["material_id"]: p["planned_kg"]
        for p in manual_additive_plan(session, recipe_version_id=b.recipe_version_id, batch_size_kg=b.target_weight_kg)
    }
    saved = []
    for line in req.lines:
        mat = session.get(Material, line.material_id)
        if mat is None:
            raise HTTPException(status_code=404, detail=f"الخامة رقم {line.material_id} غير موجودة")
        planned = float(planned_map.get(line.material_id, 0.0))
        row = session.scalar(
            select(BatchManualAddition).where(
                BatchManualAddition.batch_id == b.id, BatchManualAddition.material_id == mat.id
            )
        )
        if row is None:
            row = BatchManualAddition(
                batch_id=b.id,
                work_order_id=b.work_order_id,
                recipe_version_id=b.recipe_version_id,
                material_id=mat.id,
                material_name=mat.name,
                planned_kg=planned,
            )
            session.add(row)
        else:
            row.planned_kg = planned or row.planned_kg
        row.actual_kg = round(float(line.actual_kg), 3)
        row.deviation_kg = round(row.actual_kg - row.planned_kg, 3)
        row.verified_delta_kg = req.verified_delta_kg
        row.operator_name = req.operator_name or b.operator_name or ctx.username
        row.notes = line.notes
        row.recorded_at = local_now()
        saved.append({"material_id": mat.id, "material_name": mat.name, "actual_kg": row.actual_kg})

    # If the batch already closed and its consumption was posted, the lines entered now
    # still have to leave the warehouse — post them immediately (once per line).
    stock_note = None
    if b.inventory_posted:
        posted = post_manual_additions(session, b)
        if posted["posted_lines"]:
            stock_note = f" وتم خصم {posted['total_kg']} كجم من أرصدة الخامات"

    log_audit(
        session, username=ctx.username, user_role=ctx.role_code,
        action="RECORD_MANUAL_ADDITIONS", entity_type="ProductionBatch", entity_id=b.batch_number,
        new_value={"lines": saved, "verified_delta_kg": req.verified_delta_kg},
    )
    total = round(sum(r["actual_kg"] for r in saved), 3)
    return {
        "ok": True,
        "batch_number": b.batch_number,
        "lines_saved": len(saved),
        "total_actual_kg": total,
        "message_ar": (
            f"تم تسجيل {len(saved)} سطر إضافة يدوية بإجمالي {total} كجم على الباتشة {b.batch_number}"
            + (stock_note or "")
        ),
    }


class WeightCorrectionIn(BaseModel):
    weight_kg: float = Field(..., gt=0, le=5000)
    reason: str = Field(..., min_length=3, max_length=300)


@router.post("/batches/{batch_id}/weight-correction")
def correct_batch_weight(
    batch_id: int,
    req: WeightCorrectionIn,
    ctx: AuthContext = Depends(require_perm("workorder.manage")),
    session: Session = Depends(get_db),
):
    """Supervisor correction for a batch that closed without a real scale reading.

    The historian never invents a weight, so a batch whose scale frame was lost stays at
    zero and is flagged ``WEIGHT_MISSING``. This endpoint records the measured weight,
    clears the flag, re-balances the finished-product quantity / work-order totals and
    posts the inventory consumption that was held back.
    """
    b = session.get(ProductionBatch, batch_id)
    if b is None:
        raise HTTPException(status_code=404, detail="الباتشة غير موجودة")
    if b.status != "COMPLETED":
        raise HTTPException(status_code=400, detail="لا يمكن تصحيح وزن باتشة غير مكتملة")

    old_kg = round(float(b.actual_output_weight_kg or 0.0), 3)
    new_kg = round(float(req.weight_kg), 3)
    delta = round(new_kg - old_kg, 3)
    b.actual_output_weight_kg = new_kg
    # إزالة أوسمة الوزن فقط (WEIGHT_* / COUNTER_GAP) — أوسمة الجودة الأخرى مثل
    # NEGATIVE_STOCK_CONSUMPTION تبقى مسجّلة ولا تُمحى بمراجعة الوزن.
    keep_flags = [
        p for p in str(b.data_quality_flag or "").split(",")
        if p.strip() and not (p.strip().startswith("WEIGHT_") or p.strip() == "COUNTER_GAP")
    ]
    b.data_quality_flag = ",".join(keep_flags) if keep_flags else None
    note = f"[تصحيح وزن {local_now():%Y-%m-%d %H:%M} بواسطة {ctx.username}: {old_kg:g} ← {new_kg:g} كجم — {req.reason}]"
    b.notes = ((b.notes + " ") if b.notes else "") + note

    if b.work_order_id:
        wo = session.get(WorkOrder, b.work_order_id)
        if wo is not None:
            wo.actual_produced_kg = round(float(wo.actual_produced_kg or 0.0) + delta, 3)

    fp = session.scalar(select(FinishedProduct).where(FinishedProduct.batch_id == b.id))
    if fp is not None:
        fp.quantity_kg = new_kg
        fstk = session.scalar(
            select(FinishedProductStock).where(
                FinishedProductStock.recipe_id == fp.recipe_id,
                FinishedProductStock.is_simulated.is_(fp.is_simulated),
            )
        )
        if fstk is not None:
            fstk.available_qty_kg = round(max(0.0, fstk.available_qty_kg + delta), 3)
            fstk.total_produced_kg = round(max(0.0, fstk.total_produced_kg + delta), 3)

    posted = consume_for_completed_batch(session, b) if not b.inventory_posted else {"posted": False}

    session.add(
        EventHistory(
            event_code="BATCH_WEIGHT_CORRECTED",
            event_category="BATCH",
            message_ar=f"تصحيح وزن الباتشة {b.batch_number}: {old_kg:g} ← {new_kg:g} كجم — {req.reason}",
            source=ctx.username,
            severity="WARNING",
            is_simulated=bool(b.is_simulated),
        )
    )
    log_audit(
        session, username=ctx.username, user_role=ctx.role_code,
        action="CORRECT_BATCH_WEIGHT", entity_type="ProductionBatch", entity_id=b.batch_number,
        old_value={"weight_kg": old_kg}, new_value={"weight_kg": new_kg, "reason": req.reason},
    )
    return {
        "ok": True,
        "batch_number": b.batch_number,
        "weight_kg": new_kg,
        "delta_kg": delta,
        "inventory_posted": bool(b.inventory_posted),
        "inventory_result": posted,
        "message_ar": (
            f"تم تصحيح وزن الباتشة {b.batch_number} إلى {new_kg:g} كجم"
            + (" وترحيل استهلاك المخزن" if posted.get("posted") else "")
        ),
    }


# ---- Batch Historian ----
@router.get("/batches")
def list_batches(
    include_simulated: bool = False,
    customer_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    limit: int = 200,
    _ctx: AuthContext = Depends(require_perm("batch.view")),
    session: Session = Depends(get_db),
):
    q = select(ProductionBatch).where(ProductionBatch.is_simulated == include_simulated)
    if customer_id:
        q = q.where(ProductionBatch.customer_id == customer_id)
    if work_order_id:
        q = q.where(ProductionBatch.work_order_id == work_order_id)
    rows = session.scalars(q.order_by(ProductionBatch.id.desc()).limit(min(500, limit))).all()
    return [
        {
            "id": b.id,
            "batch_number": b.batch_number,
            "plc_batch_counter": b.plc_batch_counter,
            "production_date": b.production_date,
            "started_at": b.started_at.strftime("%H:%M:%S") if b.started_at else None,
            "ended_at": b.ended_at.strftime("%H:%M:%S") if b.ended_at else None,
            "duration_s": b.duration_s,
            "status": b.status,
            "customer_name": b.customer.name if b.customer else "-",
            "work_order_number": b.work_order.order_number if b.work_order else "-",
            "recipe_name": b.recipe.name if b.recipe else "-",
            "target_weight_kg": b.target_weight_kg,
            "actual_output_weight_kg": b.actual_output_weight_kg,
            "weight_error_kg": b.weights.weight_error_kg if b.weights else 0.0,
            "accuracy_pct": b.weights.accuracy_pct if b.weights else 100.0,
            "oil_enabled": b.oil_enabled,
            "actual_oil_duration_s": b.actual_oil_duration_s,
            "oil_quantity_kg": b.oil_quantity_kg,
            "actual_mix_time_s": b.actual_mix_time_s,
            "operator_name": b.operator_name,
            "data_source": b.data_source,
            "is_simulated": b.is_simulated,
            "data_quality_flag": b.data_quality_flag,
            "inventory_posted": bool(b.inventory_posted),
            "dispatch_token": b.dispatch_token,
        }
        for b in rows
    ]


@router.get("/batches/{batch_id}")
def get_batch_details(
    batch_id: int,
    _ctx: AuthContext = Depends(require_perm("batch.view")),
    session: Session = Depends(get_db),
):
    b = session.get(ProductionBatch, batch_id)
    if b is None:
        raise HTTPException(status_code=404, detail="الباتشة غير موجودة")
    w = b.weights
    return {
        "id": b.id,
        "batch_uid": b.batch_uid,
        "batch_number": b.batch_number,
        "plc_batch_counter": b.plc_batch_counter,
        "production_line": b.production_line,
        "production_date": b.production_date,
        "started_at": b.started_at.strftime("%Y-%m-%d %H:%M:%S") if b.started_at else None,
        "ended_at": b.ended_at.strftime("%Y-%m-%d %H:%M:%S") if b.ended_at else None,
        "duration_s": b.duration_s,
        "status": b.status,
        "operator_name": b.operator_name,
        "shift": b.shift.name_ar if b.shift else "-",
        "customer": b.customer.name if b.customer else "-",
        "work_order": b.work_order.order_number if b.work_order else "-",
        "recipe": b.recipe.name if b.recipe else "-",
        "target_weight_kg": b.target_weight_kg,
        "actual_output_weight_kg": b.actual_output_weight_kg,
        "oil_enabled": b.oil_enabled,
        "oil_delay_sp_s": b.oil_delay_sp_s,
        "oil_duration_sp_s": b.oil_duration_sp_s,
        "actual_oil_duration_s": b.actual_oil_duration_s,
        "oil_quantity_kg": b.oil_quantity_kg,
        "mix_time_sp_s": b.mix_time_sp_s,
        "actual_mix_time_s": b.actual_mix_time_s,
        "data_source": b.data_source,
        "is_simulated": b.is_simulated,
        "data_quality_flag": b.data_quality_flag,
        "inventory_posted": bool(b.inventory_posted),
        "dispatch_token": b.dispatch_token,
        "dispatch_context": b.dispatch_context_json,
        "weights": {
            "weight_sp_kg": w.weight_sp_kg,
            "effective_sp_kg": w.effective_sp_kg,
            "cutoff_wt_kg": w.cutoff_wt_kg,
            "stop_snap_wt_kg": w.stop_snap_wt_kg,
            "settled_1_wt_kg": w.settled_1_wt_kg,
            "actual_net_wt_kg": w.actual_net_wt_kg,
            "manual_added_wt_kg": w.manual_added_wt_kg,
            "total_discharged_wt_kg": w.total_discharged_wt_kg,
            "measured_inflight_wt_kg": w.measured_inflight_wt_kg,
            "jog_pulses_count": w.jog_pulses_count,
            "scale_zero_ok": w.scale_zero_ok,
            "scale_stable": w.scale_stable,
            "weight_error_kg": w.weight_error_kg,
            "weight_error_g": w.weight_error_g,
            "accuracy_pct": w.accuracy_pct,
        } if w else None,
        "events": [
            {
                "event_code": e.event_code,
                "event_name_ar": e.event_name_ar,
                "plc_step_value": e.plc_step_value,
                "weight_snapshot_kg": e.weight_snapshot_kg,
                "event_time": e.event_time.strftime("%Y-%m-%d %H:%M:%S"),
                "details": e.details,
            }
            for e in b.events
        ],
        "consumptions": [
            {
                "material_name": c.material.name if c.material else "",
                "planned_qty_kg": c.planned_qty_kg,
                "actual_qty_kg": c.actual_qty_kg,
                "dosing_type": c.dosing_type or "AUTO_HOPPER",
                "unit_cost_per_kg": c.unit_cost_per_kg,
                "total_cost": c.total_cost,
            }
            for c in b.consumptions
        ],
        "work_order_id": b.work_order_id,
        "work_order_number": b.work_order.order_number if b.work_order else None,
        "technician_name": b.work_order.technician_name if b.work_order else None,
        "recipe_code": b.recipe.code if b.recipe else None,
        "manual_additions": [
            {
                "material_name": r.material_name,
                "planned_kg": r.planned_kg,
                "actual_kg": r.actual_kg,
                "deviation_kg": r.deviation_kg,
                "verified_delta_kg": r.verified_delta_kg,
                "operator_name": r.operator_name,
                "recorded_at": r.recorded_at.strftime("%Y-%m-%d %H:%M:%S"),
            }
            for r in session.scalars(
                select(BatchManualAddition)
                .where(BatchManualAddition.batch_id == b.id)
                .order_by(BatchManualAddition.id)
            ).all()
        ],
    }


# ---- Alarms & Events ----
@router.get("/alarms")
def list_alarms(
    active_only: bool = False,
    include_simulated: bool = False,
    _ctx: AuthContext = Depends(require_any_perm("alarm.view", "scada.view")),
    session: Session = Depends(get_db),
):
    q = select(AlarmHistory).where(AlarmHistory.is_simulated == include_simulated)
    if active_only:
        q = q.where(AlarmHistory.is_active.is_(True))
    rows = session.scalars(q.order_by(AlarmHistory.id.desc()).limit(250)).all()
    return [
        {
            "id": a.id,
            "alarm_code": a.alarm_code,
            "category": a.category,
            "description_ar": a.description_ar,
            "severity": a.severity,
            "is_active": a.is_active,
            "started_at": a.started_at.strftime("%Y-%m-%d %H:%M:%S"),
            "ended_at": a.ended_at.strftime("%Y-%m-%d %H:%M:%S") if a.ended_at else None,
            "acknowledged": a.acknowledged,
            "acknowledged_by": a.acknowledged_by,
            "acknowledged_at": a.acknowledged_at.strftime("%Y-%m-%d %H:%M:%S") if a.acknowledged_at else None,
            "resolution_notes": a.resolution_notes,
        }
        for a in rows
    ]


@router.post("/alarms/{alarm_id}/ack")
def acknowledge_alarm(
    alarm_id: int,
    req: AlarmAckIn,
    ctx: AuthContext = Depends(require_perm("alarm.ack")),
    session: Session = Depends(get_db),
):
    """
    Acknowledge alarm record & log operator resolution notes.
    Strictly does NOT clear active fault or restart any equipment!
    """
    alm = session.get(AlarmHistory, alarm_id)
    if alm is None:
        raise HTTPException(status_code=404, detail="الإنذار غير موجود")
    if alm.alarm_code == "FLT_ESTOP":
        raise HTTPException(status_code=400, detail="إنذار زر الطوارئ شرط تشغيل للوحة — لا يُقرّ ولا يُكتم؛ يلزم تحرير الزر لعودة الدخل سليمًا")
    alm.acknowledged = True
    alm.acknowledged_by = ctx.full_name or ctx.username
    alm.acknowledged_at = local_now()
    if req.resolution_notes:
        alm.resolution_notes = req.resolution_notes.strip()

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="ACKNOWLEDGE_ALARM",
        entity_type="AlarmHistory",
        entity_id=alm.alarm_code,
        new_value={"notes": alm.resolution_notes, "still_active": alm.is_active},
    )
    return {"ok": True, "acknowledged": True, "is_active": alm.is_active}


@router.get("/events")
def list_events(
    include_simulated: bool = False,
    _ctx: AuthContext = Depends(require_any_perm("alarm.view", "scada.view")),
    session: Session = Depends(get_db),
):
    rows = session.scalars(
        select(EventHistory).where(EventHistory.is_simulated == include_simulated).order_by(EventHistory.id.desc()).limit(250)
    ).all()
    return [
        {
            "id": e.id,
            "event_code": e.event_code,
            "event_category": e.event_category,
            "message_ar": e.message_ar,
            "source": e.source,
            "severity": e.severity,
            "created_at": e.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        }
        for e in rows
    ]


# ---- Equipment ----
@router.get("/equipment")
def list_equipment(
    include_simulated: bool = False,
    _ctx: AuthContext = Depends(require_any_perm("equipment.manage", "scada.view")),
    session: Session = Depends(get_db),
):
    vals = runtime_instance.get_public_state().get("values", {})
    rows = session.scalars(select(Equipment).order_by(Equipment.id)).all()
    return [
        {
            "id": e.id,
            "code": e.code,
            "name_ar": e.name_ar,
            "name_en": e.name_en,
            "equipment_type": e.equipment_type,
            "running": bool(vals.get(e.plc_run_tag, False)) if (e.plc_run_tag and e.plc_run_tag in vals) else None,
            "fault": bool(vals.get(e.plc_fault_tag, False)) if (e.plc_fault_tag and e.plc_fault_tag in vals) else None,
            "interlock_ok": bool(vals.get(e.plc_interlock_tag, True)) if (e.plc_interlock_tag and e.plc_interlock_tag in vals) else None,
            # عدّاد التشغيل بالثانية داخلياً، ويُعرض **ساعة:دقيقة:ثانية** (2.10.18).
            # لماذا الثانية: بوابة تُفتح 8 ثوانٍ ومضخة زيت 40 ثانية؛ تقريبها لدقائق يُظهر
            # 0:00 بعد دورة كاملة فتصير الجدولة الوقائية رقماً كاذباً.
            "operating_seconds": int(
                e.operating_seconds_sim if include_simulated else e.operating_seconds_live
            ),
            "operating_hours": round(
                (e.operating_seconds_sim if include_simulated else e.operating_seconds_live) / 3600.0, 3
            ),
            "operating_hm": _hm(int(e.operating_seconds_sim if include_simulated else e.operating_seconds_live)),
            "operating_minutes": round(
                (e.operating_seconds_sim if include_simulated else e.operating_seconds_live) / 60.0, 1
            ),
            "seconds_since_maintenance": max(
                0,
                int(
                    (e.operating_seconds_sim if include_simulated else e.operating_seconds_live)
                    - int(e.operating_seconds_at_last_maintenance or 0)
                ),
            ),
            "hm_since_maintenance": _hm(
                max(
                    0,
                    int(
                        (e.operating_seconds_sim if include_simulated else e.operating_seconds_live)
                        - int(e.operating_seconds_at_last_maintenance or 0)
                    ),
                )
            ),
            "hm_remaining": _hm(
                int(float(e.maintenance_interval_hours or 0.0) * 3600)
                - max(
                    0,
                    int(
                        (e.operating_seconds_sim if include_simulated else e.operating_seconds_live)
                        - int(e.operating_seconds_at_last_maintenance or 0)
                    ),
                )
            ),
            "maintenance_due_in_minutes": round(
                (
                    float(e.maintenance_interval_hours or 0.0) * 3600
                    - max(
                        0,
                        int(
                            (e.operating_seconds_sim if include_simulated else e.operating_seconds_live)
                            - int(e.operating_seconds_at_last_maintenance or 0)
                        ),
                    )
                )
                / 60.0,
                1,
            ),
            "maintenance_interval_hours": e.maintenance_interval_hours,
            # 2.10.18 — الدقائق تُعطى رقماً صريحاً لا نصاً فقط: واجهات الجدولة
            # (وشاشة البحث عن المعدة الأخطر) تحتاج رقماً تقارن به، لا "3:20".
            "maintenance_interval_minutes": round(float(e.maintenance_interval_hours or 0.0) * 60.0, 1),
            "operating_minutes_total": round(
                (e.operating_seconds_sim if include_simulated else e.operating_seconds_live) / 60.0, 1
            ),
            "minutes_since_maintenance": round(
                max(
                    0,
                    int(
                        (e.operating_seconds_sim if include_simulated else e.operating_seconds_live)
                        - int(e.operating_seconds_at_last_maintenance or 0)
                    ),
                )
                / 60.0,
                1,
            ),
            # عدّاد بلا وسم تشغيل مقروء لا يُقرأ من الـ PLC: نُعلن مصدر القياس صراحةً
            # (وسم تشغيل حقيقي / دورة الخط) بدل «0:00» كاذبة بلا تفسير.
            "hours_source": e.plc_run_tag if (e.plc_run_tag and e.plc_run_tag in vals) else "LINE_CYCLE",
            "last_maintenance_at": e.last_maintenance_at.strftime("%Y-%m-%d") if e.last_maintenance_at else None,
            "notes": e.notes,
        }
        for e in rows
    ]


@router.put("/equipment/{eq_id}")
def update_equipment(
    eq_id: int,
    req: EquipmentMaintIn,
    ctx: AuthContext = Depends(require_perm("equipment.manage")),
    session: Session = Depends(get_db),
):
    eq = session.get(Equipment, eq_id)
    if eq is None:
        raise HTTPException(status_code=404, detail="المعدة غير موجودة")
    # حد أدنى دقيقة واحدة: كان `max(1.0, ...)` يمنع أي قيمة أقل من ساعة،
    # فلا يمكن جدولة صيانة معدات تُشغَّل بالدقيقة (طلب 2.10.18).
    if req.maintenance_interval_minutes is not None:
        eq.maintenance_interval_hours = max(1.0 / 60.0, float(req.maintenance_interval_minutes) / 60.0)
    elif req.maintenance_interval_hours is not None:
        eq.maintenance_interval_hours = max(1.0 / 60.0, float(req.maintenance_interval_hours))
    if req.reset_last_maintenance:
        # Signing a maintenance off restarts the runtime clock from the live hour-meter,
        # otherwise a 500-hour interval can never be measured honestly.
        from pluto_scada.services.oee_service import reset_pm_baseline

        reset_pm_baseline(session, eq)
    if req.notes is not None:
        eq.notes = req.notes
    log_audit(session, username=ctx.username, user_role=ctx.role_code, action="UPDATE_EQUIPMENT_MAINT", entity_type="Equipment", entity_id=eq.code)
    return {"ok": True}
