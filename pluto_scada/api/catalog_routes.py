"""مسارات الكتالوج المركزي وأمر الشغل الموحّد.

شاشة واحدة تُصدر كل أمر شغل: **للمصنع** أو **لدى الغير**، من **نفس كتالوج
التركيبات** و**نفس كتالوج الخامات**، وبقرار تغطية صريح محسوب قبل الحفظ.
هذه المسارات قراءة فقط + نقطة إنشاء واحدة، ولا تمسّ أي محاسبة قائمة:
أمر المصنع يُنشأ بنفس خدمة ``production_service``، وأمر الغير بنفس خدمة
``toll_service`` — الفرق أن القرار (من يغطي الخامات) صار جزءاً من الأمر.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.services import catalog_service, toll_service
from pluto_scada.services.production_service import create_work_order

router = APIRouter(prefix="/api/catalog", tags=["catalog"])

CATALOG_READ = require_any_perm(
    "workorder.view", "workorder.manage", "recipe.view", "toll.view", "toll.execute", "inventory.view"
)


@router.get("/recipes")
def list_catalog_recipes(
    scope: Literal["ALL", "PLANT", "TOLL"] = "ALL",
    customer_id: Optional[int] = None,
    _ctx: AuthContext = Depends(CATALOG_READ),
    session: Session = Depends(get_db),
):
    """كتالوج التركيبات الواحد — كل تركيبة معلَّمة بنطاقها ومن تملكها."""
    return catalog_service.catalog_recipes(session, scope=scope, customer_id=customer_id)


@router.get("/materials")
def list_catalog_materials(
    customer_id: Optional[int] = None,
    _ctx: AuthContext = Depends(CATALOG_READ),
    session: Session = Depends(get_db),
):
    """كتالوج الخامات الواحد: رصيد المصنع + أمانة العميل على نفس السطر."""
    return catalog_service.material_catalog(session, customer_id=customer_id)


@router.get("/stock")
def stock_overview(
    _ctx: AuthContext = Depends(require_any_perm("inventory.view", "workorder.view", "toll.view")),
    session: Session = Depends(get_db),
):
    """لوحة سريعة: كم في مخزون المصنع وكم أمانات عند العملاء لكل خامة."""
    rows = catalog_service.material_catalog(session)
    plant_total = round(sum(float(row["plant_stock_kg"] or 0.0) for row in rows), 3)
    trust_total = round(
        sum(
            float(balance["balance_kg"] or 0.0)
            for row in rows
            for balance in [{"balance_kg": 0.0}]
        ),
        3,
    )
    # الأمانات تُجمع من حسابات العملاء مباشرة (مصدر الحقيقة هو toll_service.balances)
    from pluto_scada.services import toll_service

    for acct in toll_service.balances(session):
        trust_total = round(trust_total + float(acct.get("balance_kg") or 0.0), 3)
    low = [row for row in rows if float(row["min_stock_kg"] or 0.0) > float(row["plant_stock_kg"] or 0.0)]
    return {
        "materials": len(rows),
        "plant_stock_kg": plant_total,
        "trust_total_kg": trust_total,
        "below_min_materials": len(low),
        "rows": rows,
    }


@router.get("/coverage")
def coverage_preview(
    scope: Literal["PLANT", "TOLL"],
    qty_kg: float = Query(..., gt=0),
    policy: Optional[str] = None,
    recipe_id: Optional[int] = None,
    customer_recipe_id: Optional[int] = None,
    customer_id: Optional[int] = None,
    batch_size_kg: Optional[float] = None,
    _ctx: AuthContext = Depends(CATALOG_READ),
    session: Session = Depends(get_db),
):
    """حساب التغطية قبل الإصدار: مطلوب / متاح / عجز / من يغطي / هل يجوز الإصدار."""
    try:
        return catalog_service.coverage(
            session,
            scope=scope,
            qty_kg=qty_kg,
            policy=policy,
            recipe_id=recipe_id,
            customer_recipe_id=customer_recipe_id,
            customer_id=customer_id,
            batch_size_kg=batch_size_kg,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/trace")
def trace_material(
    material_id: int,
    customer_id: Optional[int] = None,
    limit: int = Query(120, ge=1, le=500),
    offset: int = Query(0, ge=0),
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    owner: Optional[Literal["PLANT", "CUSTOMER"]] = None,
    _ctx: AuthContext = Depends(require_any_perm("inventory.view", "workorder.view", "toll.view")),
    session: Session = Depends(get_db),
):
    """تتبّع خامة واحدة: كل حركة في مخزون المصنع وكل أمانة/صرف عند العملاء."""
    try:
        return catalog_service.trace_material(session, material_id, customer_id=customer_id, limit=limit, offset=offset,
                                              date_from=date_from, date_to=date_to, owner=owner)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


class UnifiedWorkOrderIn(BaseModel):
    """طلب واحد لكل أمر شغل — النطاق هو أول قرار، والتغطية هي ثانيه."""

    scope: Literal["PLANT", "TOLL"]
    customer_id: int
    recipe_id: int = Field(..., description="معرّف التركيبة في نطاقها: Recipe أو CustomerRecipe")
    qty_kg: float = Field(..., gt=0)
    batch_size_kg: Optional[float] = None
    coverage_policy: Optional[str] = None
    technician_name: Optional[str] = None
    notes: Optional[str] = None
    fee_per_kg: Optional[float] = None
    confirm_shortfall: bool = Field(
        False,
        description="يُرسل true إذا رأى المستخدم جدول التغطية ووافق على النقص (سياسة التوقف)",
    )


@router.post("/work-orders")
def create_unified_work_order(
    req: UnifiedWorkOrderIn,
    ctx: AuthContext = Depends(
        require_any_perm("workorder.manage", "toll.manage")
    ),
    session: Session = Depends(get_db),
):
    """إنشاء أمر شغل واحد بنفس الشاشة، مع احترام سياسة التغطية المختارة."""
    if req.scope == "TOLL" and "toll.manage" not in ctx.permissions and "toll.execute" not in ctx.permissions:
        raise HTTPException(status_code=403, detail="إنشاء أمر تصنيع لدى الغير يحتاج صلاحية التصنيع لدى الغير")
    if req.scope == "PLANT" and "workorder.manage" not in ctx.permissions:
        raise HTTPException(status_code=403, detail="إصدار أمر مصنع يحتاج صلاحية إدارة أوامر التشغيل")

    try:
        catalog_service.resolve_recipe_scope(session, req.scope, req.recipe_id, req.customer_id)
        policy = req.coverage_policy or (
            catalog_service.PLANT_CHECK_STOCK
            if req.scope == "PLANT"
            else catalog_service.TOLL_CUSTOMER_ONLY
        )
        # 2.0.0: التركيبة القياسية تُخدم النطاقين. ولا يُقبل معرّف تركيبة عميل يدوية جديدة.
        cover = catalog_service.coverage(
            session,
            scope=req.scope,
            qty_kg=req.qty_kg,
            policy=policy,
            recipe_id=req.recipe_id,
            customer_id=req.customer_id,
            batch_size_kg=req.batch_size_kg,
        )
        if cover["verdict"] == "BLOCKED":
            raise HTTPException(
                status_code=400,
                detail=(
                    "الخامات لا تغطي الكمية المطلوبة والخط سيتوقف في منتصف الوردية: "
                    f"عجز {cover['totals']['shortfall_kg']:,.3f} كجم في "
                    f"{cover['totals']['lines_short']} خامة. اختر سياسة «التوقف عند النفاد» أو وفّر الخامات."
                ),
            )

        if req.scope == "PLANT":
            wo = create_work_order(
                session,
                customer_id=req.customer_id,
                recipe_id=req.recipe_id,
                total_required_kg=req.qty_kg,
                batch_size_kg=req.batch_size_kg,
                enforce_stock_check=(policy == catalog_service.PLANT_CHECK_STOCK),
                notes=req.notes,
                technician_name=req.technician_name,
                status="APPROVED",
                username=ctx.username,
                user_role=ctx.role_code,
            )
            try:
                wo.coverage_policy = policy
            except Exception:  # عمود قديم؟ لا يُفشل العملية
                pass
            session.flush()
            return {
                "ok": True,
                "scope": "PLANT",
                "id": wo.id,
                "order_number": wo.order_number,
                "planned_batches": wo.planned_batches,
                "coverage": cover,
                "message_ar": f"تم إصدار أمر المصنع {wo.order_number} لعدد {wo.planned_batches} باتشة",
            }

        from pluto_scada.db.models import CustomerRecipe, Recipe

        is_standard = session.get(Recipe, req.recipe_id) is not None
        toll_wo = toll_service.create_work_order(
            session,
            customer_id=req.customer_id,
            recipe_id=req.recipe_id if is_standard else None,
            customer_recipe_id=None if is_standard else req.recipe_id,
            qty_required_kg=req.qty_kg,
            fee_per_kg=req.fee_per_kg,
            note=req.notes,
            username=ctx.username,
            coverage_policy=policy,
        )
        return {
            "ok": True,
            "scope": "TOLL",
            "id": toll_wo.id,
            "order_number": toll_wo.order_number,
            "coverage": cover,
            "message_ar": f"تم إصدار أمر التصنيع لدى الغير {toll_wo.order_number}",
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/policies")
def coverage_policies(_ctx: AuthContext = Depends(CATALOG_READ)):
    """سياسات التغطية بنصوصها العربية — تُعرض في الشاشة بدل أرقام غامضة."""
    return [
        {
            "scope": "PLANT",
            "key": catalog_service.PLANT_CHECK_STOCK,
            "label_ar": catalog_service.POLICY_LABELS_AR[catalog_service.PLANT_CHECK_STOCK],
            "effect_ar": "لا يُصدر الأمر إذا كان المخزون لا يكفي — لا مفاجآت على الخط.",
        },
        {
            "scope": "PLANT",
            "key": catalog_service.PLANT_STOP_AT_STOCK_END,
            "label_ar": catalog_service.POLICY_LABELS_AR[catalog_service.PLANT_STOP_AT_STOCK_END],
            "effect_ar": "يصدر ويبدأ فوراً، ويتوقف الخط عند نفاد أول خامة (لا استهلاك وهمي).",
        },
        {
            "scope": "TOLL",
            "key": catalog_service.TOLL_CUSTOMER_ONLY,
            "label_ar": catalog_service.POLICY_LABELS_AR[catalog_service.TOLL_CUSTOMER_ONLY],
            "effect_ar": "لا تُصرف أي خامة من مخزون المصنع للعميل — الأمانة فقط.",
        },
        {
            "scope": "TOLL",
            "key": catalog_service.TOLL_PLANT_COVERS,
            "label_ar": catalog_service.POLICY_LABELS_AR[catalog_service.TOLL_PLANT_COVERS],
            "effect_ar": "يُسحب العجز من مخزون المصنع ويُسجَّل مستحقاً على العميل بفاتورة خامة.",
        },
    ]
