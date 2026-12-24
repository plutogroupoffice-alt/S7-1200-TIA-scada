# -*- coding: utf-8 -*-
"""تسعير تركيبات الأعلاف وتجميد التكلفة.

القواعد الثلاثة التي تحكم هذا الملف:

1. **تكلفة الطن = خامات + بند تصنيع.** كل خامة في التركيبة تساهم بنسبتها × سعر الكيلو،
   ويُضاف بند التصنيع (طحن/خلط/عمالة/طاقة) كسطر مستقل لكل طن — لا يُخلط بنسب الخامات.
2. **السعر الجديد يسري على ما لم يصدر له أمر تشغيل.** سعر الخامة يتغيّر من شاشة الخامات،
   فيتغيّر تسعير أي أمر تشغيل جديد فقط.
3. **ما أُصدر أو أُنتج أو بِيع لا يتغيّر أبداً.** أمر التشغيل يجمّد نسخة أسعاره لحظة إنشائه،
   والباتشة تستهلك بأسعار الأمر المجمّدة، وسطر الفاتورة يحفظ تكلفة الإنتاج وقت البيع.
   فلا تحديث سعر لاحق يمسّ ربحية بيع سابق.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    BatchConsumption,
    FinishedProduct,
    Material,
    MaterialPriceHistory,
    RawMaterialReceipt,
    RawMaterialStock,
    Recipe,
    RecipeItem,
    RecipeVersion,
    SalesInvoice,
    SalesInvoiceItem,
    SystemSetting,
    WorkOrder,
    utcnow,
)
from pluto_scada.services.audit_service import log_audit

MANUFACTURING_LABEL = "بند التصنيع (طحن وخلط وعمالة وطاقة)"

# --------------------------------------------------------------------------- #
# سياسات تسعير الخامات — ثلاثة أسعار منفصلة تماماً:
#   receipt_price   → سعر الإذن الفعلي (RawMaterialReceipt.unit_price_per_kg)
#   reference_price → سعر الخامة المرجعي (Material.avg_cost_per_kg) الذي تُسعَّر به التركيبات
#   frozen_cost     → السعر المجمّد في أمر التشغيل لحظة إصداره (cost_snapshot_json)
# --------------------------------------------------------------------------- #
PRICING_POLICIES = ("REFERENCE", "HIGHEST", "AVERAGE", "MANUAL")
PRICING_POLICY_LABELS_AR = {
    "REFERENCE": "السعر المرجعي للخامة",
    "HIGHEST": "أعلى سعر معتمد",
    "AVERAGE": "المتوسط المرجّح للمخزون",
    "MANUAL": "سعر يدوي لكل سطر تركيبة",
}


def get_pricing_policy(session: Session) -> str:
    """سياسة التسعير العامة من إعدادات النظام — الافتراضي REFERENCE (السلوك الحالي)."""
    row = session.scalar(select(SystemSetting).where(SystemSetting.key == "pricing_policy"))
    val = (row.value if row else "").strip().upper()
    return val if val in PRICING_POLICIES else "REFERENCE"


def version_pricing_policy(version: Optional[RecipeVersion]) -> str:
    """سياسة مخزّنة على إصدار التركيبة — فارغة تعني «اتبع إعداد النظام»."""
    if version is None:
        return ""
    val = (getattr(version, "pricing_policy", "") or "").strip().upper()
    return val if val in PRICING_POLICIES else ""


def resolve_pricing_policy(
    session: Session, version: Optional[RecipeVersion] = None, override: Optional[str] = None
) -> str:
    """الأولوية: اختيار صريح ← سياسة إصدار التركيبة ← إعداد النظام العام."""
    if override:
        val = override.strip().upper()
        if val in PRICING_POLICIES:
            return val
    return version_pricing_policy(version) or get_pricing_policy(session)


def resolve_material_price(
    session: Session,
    material: Material,
    recipe_item: Optional[RecipeItem] = None,
    policy: str = "REFERENCE",
) -> float:
    """سعر الكيلو المستخدم في تسعير سطر تركيبة وفق سياسة التسعير المعتمدة."""
    policy = (policy or "REFERENCE").upper()
    ref = float(material.avg_cost_per_kg or 0.0)
    if policy == "MANUAL":
        # السعر اليدوي هو اللقطة المخزّنة على سطر التركيبة نفسها
        snap = float(getattr(recipe_item, "unit_cost_snapshot", 0.0) or 0.0)
        return snap if snap > 0 else ref
    if policy == "AVERAGE":
        # المتوسط المرجّح = متوسط تكلفة مخزون الخامة الفعلي عبر كل المواقع
        rows = session.scalars(
            select(RawMaterialStock).where(RawMaterialStock.material_id == material.id)
        ).all()
        qty = sum(max(0.0, float(r.current_qty_kg or 0.0)) for r in rows)
        if qty > 0:
            value = sum(
                max(0.0, float(r.current_qty_kg or 0.0)) * float(r.avg_cost_per_kg or 0.0)
                for r in rows
            )
            avg = value / qty
            if avg > 0:
                return round(avg, 4)
        return ref
    if policy == "HIGHEST":
        # أعلى سعر معتمد = الأعلى بين السعر المرجعي وأعلى سعر إذن استلام معتمد للخامة
        best = ref
        top = session.scalar(
            select(func.max(RawMaterialReceipt.unit_price_per_kg)).where(
                RawMaterialReceipt.material_id == material.id,
                RawMaterialReceipt.status == "APPROVED",
                RawMaterialReceipt.unit_price_per_kg > 0,
            )
        )
        if top is not None:
            best = max(best, float(top))
        return round(best, 4)
    return ref


# --------------------------------------------------------------------------- #
# أدوات داخلية
# --------------------------------------------------------------------------- #
def _recipe_version(session: Session, recipe_id: int, version_no: Optional[int]) -> tuple[Recipe, RecipeVersion]:
    rec = session.get(Recipe, recipe_id)
    if rec is None:
        raise ValueError("التركيبة غير موجودة")
    v_no = version_no or rec.current_version_no
    ver = session.scalar(
        select(RecipeVersion).where(
            RecipeVersion.recipe_id == rec.id, RecipeVersion.version_no == v_no
        )
    )
    if ver is None:
        raise ValueError("إصدار التركيبة غير موجود")
    return rec, ver


def _available_kg(session: Session, material_id: int, is_simulated: bool) -> float:
    return float(
        session.scalar(
            select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
                RawMaterialStock.material_id == material_id,
                RawMaterialStock.is_simulated == is_simulated,
            )
        )
        or 0.0
    )


def _last_price_update(session: Session, material_id: int):
    return session.scalar(
        select(MaterialPriceHistory.changed_at)
        .where(MaterialPriceHistory.material_id == material_id)
        .order_by(MaterialPriceHistory.changed_at.desc(), MaterialPriceHistory.id.desc())
        .limit(1)
    )


# --------------------------------------------------------------------------- #
# 1) كشف تكلفة التركيبة
# --------------------------------------------------------------------------- #
def recipe_cost_sheet(
    session: Session,
    *,
    recipe_id: int,
    version_no: Optional[int] = None,
    batch_size_kg: Optional[float] = None,
    custom_tons: float = 1.0,
    is_simulated: bool = False,
    with_stock: bool = True,
    pricing_policy: Optional[str] = None,
) -> dict[str, Any]:
    """كشف تكلفة التركيبة: سطر لكل خامة + سطر بند التصنيع + الإجمالي للطن والباتشة.

    كل الأرقام محسوبة بأسعار الخامات **الحالية** — أي أنها تصلح لتسعير أمر تشغيل جديد،
    لا لمراجعة تكلفة أمر قديم (المجمّدة في ``work_order_cost_sheet``).
    """
    rec, ver = _recipe_version(session, recipe_id, version_no)
    b_size = float(batch_size_kg or ver.batch_size_kg or rec.default_batch_size_kg or 500.0)
    order_kg = round(float(custom_tons) * 1000.0, 3)
    # سياسة التسعير: إصدار التركيبة قد يحمل اختياره الخاص، وإلا إعداد النظام العام
    policy = resolve_pricing_policy(session, ver, pricing_policy)

    manufacturing_per_ton = float(
        ver.manufacturing_cost_per_ton or rec.manufacturing_cost_per_ton or 0.0
    )

    lines: list[dict[str, Any]] = []
    materials_per_ton = 0.0
    materials_per_batch = 0.0
    order_materials = 0.0
    all_sufficient = True
    unpriced = 0
    oldest_update = None

    for it in ver.items:
        mat = it.material or session.get(Material, it.material_id)
        if mat is None:
            continue
        unit_cost = resolve_material_price(session, mat, it, policy)
        if unit_cost <= 0:
            unit_cost = float(it.unit_cost_snapshot or 0.0)
        if unit_cost <= 0:
            unpriced += 1
        qty_ton = round(1000.0 * (it.percentage / 100.0), 3)
        qty_batch = round(b_size * (it.percentage / 100.0), 3)
        qty_order = round(order_kg * (it.percentage / 100.0), 3)
        # 2.10.6 — لا تُقرَّب حسبة السطر قبل الجمع.
        #
        # تقريب كل بند إلى قرشين ثم جمع البنود يجعل «تكلفة الطن» تختلف عن مجموع
        # (النسبة × سعر الكيلو) بفارق يتراكم مع عدد البنود — قياساً: −0.01 جنيهاً للطن
        # على تركيبة 7 بنود، أي −26 جنيهاً شهرياً على 100 طن/يوم تُحمَّل على المخزون
        # وتكلفة المبيعات بلا سبب. نجمع بدقة كاملة ونقرّب الناتج النهائي وحده.
        cost_ton = qty_ton * unit_cost
        cost_batch = qty_batch * unit_cost
        cost_order = qty_order * unit_cost
        materials_per_ton += cost_ton
        materials_per_batch += cost_batch
        order_materials += cost_order

        avail = _available_kg(session, mat.id, is_simulated) if with_stock else 0.0
        shortage = round(max(0.0, qty_order - avail), 3)
        if shortage > 0:
            all_sufficient = False
        updated_at = _last_price_update(session, mat.id)
        if updated_at is not None and (oldest_update is None or updated_at < oldest_update):
            oldest_update = updated_at

        lines.append(
            {
                "source": "MATERIAL",
                "material_id": mat.id,
                "material_code": mat.code,
                "material_name": mat.name,
                "percentage": it.percentage,
                "dosing_type": it.dosing_type,
                "unit_cost_per_kg": round(unit_cost, 4),
                "price_updated_at": updated_at.strftime("%Y-%m-%d %H:%M") if updated_at else None,
                "qty_per_ton_kg": qty_ton,
                "qty_per_batch_kg": qty_batch,
                "qty_order_kg": qty_order,
                "cost_per_ton": cost_ton,
                "cost_per_batch": cost_batch,
                "cost_order": cost_order,
                "available_stock_kg": round(avail, 3),
                "shortage_kg": shortage,
                "stock_sufficient": shortage <= 0.0,
            }
        )

    cost_batch_mfg = round(manufacturing_per_ton * b_size / 1000.0, 2)
    cost_order_mfg = round(manufacturing_per_ton * order_kg / 1000.0, 2)
    total_per_ton = round(materials_per_ton + manufacturing_per_ton, 2)
    total_per_batch = round(materials_per_batch + cost_batch_mfg, 2)

    return {
        "recipe_id": rec.id,
        "recipe_code": rec.code,
        "recipe_name": rec.name,
        "version_no": ver.version_no,
        "pricing_policy": policy,
        "batch_size_kg": b_size,
        "total_percentage": ver.total_percentage,
        "materials_cost_per_ton": round(materials_per_ton, 2),
        "manufacturing_cost_per_ton": round(manufacturing_per_ton, 2),
        "total_cost_per_ton": total_per_ton,
        "materials_cost_per_batch": round(materials_per_batch, 2),
        "manufacturing_cost_per_batch": cost_batch_mfg,
        "total_cost_per_batch": total_per_batch,
        "cost_per_kg": round(total_per_ton / 1000.0, 4),
        "custom_tons": float(custom_tons),
        "custom_order_kg": order_kg,
        "order_materials_cost": round(order_materials, 2),
        "order_manufacturing_cost": cost_order_mfg,
        "order_total_cost": round(order_materials + cost_order_mfg, 2),
        "stock_sufficient_for_order": all_sufficient,
        "materials_without_price": unpriced,
        "oldest_price_update": oldest_update.strftime("%Y-%m-%d %H:%M") if oldest_update else None,
        "lines": lines
        + [
            {
                "source": "MANUFACTURING",
                "material_id": None,
                "material_code": "MFG",
                "material_name": MANUFACTURING_LABEL,
                "percentage": None,
                "unit_cost_per_kg": round(manufacturing_per_ton / 1000.0, 4),
                "price_updated_at": None,
                "qty_per_ton_kg": 1000.0,
                "qty_per_batch_kg": b_size,
                "qty_order_kg": order_kg,
                "cost_per_ton": round(manufacturing_per_ton, 2),
                "cost_per_batch": cost_batch_mfg,
                "cost_order": cost_order_mfg,
                "available_stock_kg": None,
                "shortage_kg": 0.0,
                "stock_sufficient": True,
            }
        ],
    }


# --------------------------------------------------------------------------- #
# 2) تجميد التكلفة على أمر التشغيل
# --------------------------------------------------------------------------- #
def work_order_cost_snapshot(
    session: Session,
    *,
    recipe_id: int,
    version_no: Optional[int],
    batch_size_kg: float,
    planned_batches: int,
) -> dict[str, Any]:
    """نسخة أسعار تُحفظ داخل أمر التشغيل لحظة إنشائه — هي تكلفته للأبد."""
    sheet = recipe_cost_sheet(
        session,
        recipe_id=recipe_id,
        version_no=version_no,
        batch_size_kg=batch_size_kg,
        custom_tons=max(1, int(planned_batches)) * float(batch_size_kg) / 1000.0,
        with_stock=False,
    )
    total_kg = round(max(1, int(planned_batches)) * float(batch_size_kg), 3)
    materials_cost = round(sum(line["cost_per_batch"] for line in sheet["lines"] if line["source"] == "MATERIAL"), 2)
    manufacturing_total = round(float(sheet["manufacturing_cost_per_ton"]) * total_kg / 1000.0, 2)
    return {
        "taken_at": utcnow().strftime("%Y-%m-%d %H:%M:%S"),
        "pricing_policy": sheet.get("pricing_policy") or "REFERENCE",
        "recipe_id": sheet["recipe_id"],
        "recipe_code": sheet["recipe_code"],
        "recipe_name": sheet["recipe_name"],
        "version_no": sheet["version_no"],
        "batch_size_kg": float(batch_size_kg),
        "planned_batches": int(planned_batches),
        "total_kg": total_kg,
        "materials_cost_per_ton": sheet["materials_cost_per_ton"],
        "manufacturing_cost_per_ton": sheet["manufacturing_cost_per_ton"],
        "total_cost_per_ton": sheet["total_cost_per_ton"],
        "cost_per_kg": sheet["cost_per_kg"],
        "materials_cost_per_batch": sheet["materials_cost_per_batch"],
        "manufacturing_cost_per_batch": sheet["manufacturing_cost_per_batch"],
        "materials": [
            {
                "material_id": line["material_id"],
                "material_code": line["material_code"],
                "material_name": line["material_name"],
                "percentage": line["percentage"],
                "unit_cost_per_kg": line["unit_cost_per_kg"],
            }
            for line in sheet["lines"]
            if line["source"] == "MATERIAL"
        ],
        "materials_cost_total": materials_cost,
        "manufacturing_cost_total": manufacturing_total,
        "total_cost": round(materials_cost + manufacturing_total, 2),
    }


def _parse_snapshot(wo: WorkOrder) -> Optional[dict[str, Any]]:
    if not wo.cost_snapshot_json:
        return None
    try:
        return json.loads(wo.cost_snapshot_json)
    except (TypeError, ValueError):
        return None


def frozen_material_prices(wo: WorkOrder) -> dict[int, float]:
    """أسعار الخامات المجمّدة في أمر التشغيل — تُستهلك بها الباتشات."""
    snap = _parse_snapshot(wo)
    if not snap:
        return {}
    out: dict[int, float] = {}
    for row in snap.get("materials", []):
        try:
            out[int(row["material_id"])] = float(row["unit_cost_per_kg"] or 0.0)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def work_order_cost_sheet(session: Session, work_order_id: int) -> dict[str, Any]:
    """تكلفة أمر التشغيل المجمّدة + تكلفته لو صدر الآن بأسعار اليوم (للمقارنة فقط)."""
    wo = session.get(WorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر التشغيل غير موجود")
    frozen = _parse_snapshot(wo)
    current = None
    try:
        current = recipe_cost_sheet(
            session,
            recipe_id=wo.recipe_id,
            version_no=wo.recipe_version.version_no if wo.recipe_version else None,
            batch_size_kg=wo.batch_size_kg,
            custom_tons=max(1, int(wo.planned_batches)) * float(wo.batch_size_kg) / 1000.0,
            with_stock=False,
        )
    except ValueError:
        current = None
    variance_ton = None
    if frozen and current:
        variance_ton = round(float(current["total_cost_per_ton"]) - float(frozen.get("total_cost_per_ton", 0.0)), 2)
    return {
        "work_order_id": wo.id,
        "order_number": wo.order_number,
        "status": wo.status,
        "total_required_kg": wo.total_required_kg,
        "batch_size_kg": wo.batch_size_kg,
        "planned_batches": wo.planned_batches,
        "frozen_at": wo.cost_snapshot_at.strftime("%Y-%m-%d %H:%M") if wo.cost_snapshot_at else None,
        "cost_per_ton": wo.cost_per_ton,
        "cost_per_kg": wo.cost_per_kg,
        "frozen": frozen,
        "current_prices": current,
        "variance_per_ton": variance_ton,
        "note_ar": (
            "تكلفة الأمر ثابتة منذ لحظة إصداره — تغيّر أسعار الخامات بعدها يخصّ الأوامر الجديدة فقط"
            if frozen
            else "هذا الأمر أُصدر قبل تشغيل نظام تجميد التكلفة — تكلفته تُحسب بأسعار اليوم"
        ),
    }


# --------------------------------------------------------------------------- #
# 3) تحديث سعر خامة + سجله + بيان أثره
# --------------------------------------------------------------------------- #
def update_material_price(
    session: Session,
    *,
    material_id: int,
    new_price_per_kg: float,
    username: str,
    user_role: str,
    note: Optional[str] = None,
    source: str = "MANUAL",
) -> dict[str, Any]:
    """يحدّث سعر كيلو الخامة ويسجّل من غيّره وامتى، ويبيّن ماذا سيتأثر وماذا لن يتأثر."""
    mat = session.get(Material, material_id)
    if mat is None:
        raise ValueError("الخامة غير موجودة")
    new_price = float(new_price_per_kg)
    if new_price < 0:
        raise ValueError("السعر لا يمكن أن يكون سالباً")
    old_price = float(mat.avg_cost_per_kg or 0.0)
    now = utcnow()
    pct = round(((new_price - old_price) / old_price * 100.0), 2) if old_price > 0 else 0.0

    mat.avg_cost_per_kg = new_price
    for stk in session.scalars(
        select(RawMaterialStock).where(RawMaterialStock.material_id == material_id)
    ).all():
        stk.avg_cost_per_kg = new_price

    entry = MaterialPriceHistory(
        material_id=material_id,
        old_price_per_kg=old_price,
        new_price_per_kg=new_price,
        change_pct=pct,
        source=source,
        note=note,
        changed_by=username,
        changed_at=now,
    )
    session.add(entry)
    session.flush()

    # أوامر تشغيل صادرة (مجمّدة) تحتوي هذه الخامة — لا تتأثر
    locked_orders = 0
    for wo in session.scalars(
        select(WorkOrder).where(WorkOrder.cost_snapshot_json.is_not(None))
    ).all():
        if material_id in frozen_material_prices(wo):
            locked_orders += 1
    produced_batches = int(
        session.scalar(
            select(func.count(BatchConsumption.id)).where(
                BatchConsumption.material_id == material_id
            )
        )
        or 0
    )
    frozen_sales = int(
        session.scalar(
            select(func.count(func.distinct(SalesInvoiceItem.invoice_id)))
            .join(SalesInvoice, SalesInvoice.id == SalesInvoiceItem.invoice_id)
            .where(SalesInvoiceItem.cost_total > 0)
        )
        or 0
    )

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="UPDATE_MATERIAL_PRICE",
        entity_type="Material",
        entity_id=mat.code,
        old_value={"price_per_kg": old_price},
        new_value={
            "price_per_kg": new_price,
            "change_pct": pct,
            "note": note,
            "locked_work_orders": locked_orders,
        },
    )

    return {
        "ok": True,
        "material_id": mat.id,
        "material_code": mat.code,
        "material_name": mat.name,
        "old_price_per_kg": round(old_price, 4),
        "new_price_per_kg": round(new_price, 4),
        "change_pct": pct,
        "changed_at": now.strftime("%Y-%m-%d %H:%M"),
        "impact": {
            "future_work_orders": "تُسعَّر بالسعر الجديد",
            "locked_work_orders": locked_orders,
            "produced_batches": produced_batches,
            "invoices_with_frozen_cost": frozen_sales,
        },
        "message_ar": (
            f"تم تحديث سعر «{mat.name}» من {old_price:,.2f} إلى {new_price:,.2f} ج.م/كجم. "
            f"الأوامر الجديدة هتتسعّر بالسعر الجديد؛ "
            f"{locked_orders} أمر تشغيل صادر و{produced_batches} استهلاك باتشة و{frozen_sales} فاتورة بيع "
            f"محفوظين بتكلفتهم القديمة ومش هيتأثروا."
        ),
    }


def price_history(session: Session, material_id: int, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(MaterialPriceHistory)
        .where(MaterialPriceHistory.material_id == material_id)
        .order_by(MaterialPriceHistory.changed_at.desc(), MaterialPriceHistory.id.desc()).offset(max(0, offset))
        .limit(max(1, min(200, limit)))
    ).all()
    return [
        {
            "id": r.id,
            "old_price_per_kg": round(r.old_price_per_kg, 4),
            "new_price_per_kg": round(r.new_price_per_kg, 4),
            "change_pct": r.change_pct,
            "source": r.source,
            "note": r.note,
            "changed_by": r.changed_by,
            "changed_at": r.changed_at.strftime("%Y-%m-%d %H:%M") if r.changed_at else None,
        }
        for r in rows
    ]


# --------------------------------------------------------------------------- #
# 4) بند التصنيع
# --------------------------------------------------------------------------- #
def set_manufacturing_cost(
    session: Session, *, recipe_id: int, cost_per_ton: float, username: str, user_role: str
) -> dict[str, Any]:
    """يضبط بند التصنيع (ج.م/طن) على التركيبة وإصدارها الحالي."""
    rec, ver = _recipe_version(session, recipe_id, None)
    new_cost = round(float(cost_per_ton), 2)
    if new_cost < 0:
        raise ValueError("بند التصنيع لا يمكن أن يكون سالباً")
    old = float(ver.manufacturing_cost_per_ton or rec.manufacturing_cost_per_ton or 0.0)
    rec.manufacturing_cost_per_ton = new_cost
    ver.manufacturing_cost_per_ton = new_cost
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="UPDATE_MANUFACTURING_COST",
        entity_type="Recipe",
        entity_id=rec.code,
        old_value={"manufacturing_cost_per_ton": old},
        new_value={"manufacturing_cost_per_ton": new_cost},
    )
    return {
        "ok": True,
        "recipe_id": rec.id,
        "recipe_code": rec.code,
        "manufacturing_cost_per_ton": new_cost,
        "old_manufacturing_cost_per_ton": old,
        "message_ar": (
            f"بند التصنيع للتركيبة «{rec.name}» أصبح {new_cost:,.2f} ج.م/طن — "
            "يسري على أوامر التشغيل الجديدة، والأوامر الصادرة تحتفظ بتكلفتها"
        ),
    }


# --------------------------------------------------------------------------- #
# 5) ربحية البيع (بتكلفة مجمّدة)
# --------------------------------------------------------------------------- #
def sales_profitability(
    session: Session,
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    customer_id: Optional[int] = None,
    limit: int = 200,
) -> dict[str, Any]:
    """ربحية كل فاتورة بتكلفة الإنتاج المسجّلة وقت البيع — تاريخ لا يتغيّر."""
    stmt = select(SalesInvoice).where(SalesInvoice.status != "CANCELLED")
    if date_from:
        stmt = stmt.where(SalesInvoice.invoice_date >= date_from)
    if date_to:
        stmt = stmt.where(SalesInvoice.invoice_date <= date_to)
    if customer_id:
        stmt = stmt.where(SalesInvoice.customer_id == customer_id)
    invoices = session.scalars(
        stmt.order_by(SalesInvoice.invoice_date.desc(), SalesInvoice.id.desc()).limit(max(1, min(500, limit)))
    ).all()

    rows: list[dict[str, Any]] = []
    revenue_total = 0.0
    cost_total = 0.0
    for inv in invoices:
        items = session.scalars(
            select(SalesInvoiceItem).where(SalesInvoiceItem.invoice_id == inv.id)
        ).all()
        revenue = round(sum(float(i.total or 0.0) for i in items), 2)
        cost = round(sum(float(i.cost_total or 0.0) for i in items), 2)
        if cost <= 0:
            # بيع بلا تكلفة مسجّلة (منتج غير مربوط بدفعة) — يظهر بلا ربح مُدّعى
            cost_source = "MISSING"
        else:
            cost_source = "FROZEN"
        gross = round(revenue - cost, 2)
        rows.append(
            {
                "invoice_id": inv.id,
                "invoice_number": inv.invoice_number,
                "invoice_date": inv.invoice_date,
                "customer_name": inv.customer.name if inv.customer else "—",
                "revenue": revenue,
                "cost": cost,
                "gross_profit": gross,
                "margin_pct": round(gross / revenue * 100.0, 2) if revenue > 0 else None,
                "cost_source": cost_source,
                "profit_per_ton": round(gross / (sum(float(i.qty_kg or 0.0) for i in items) / 1000.0), 2)
                if sum(float(i.qty_kg or 0.0) for i in items) > 0
                else None,
            }
        )
        revenue_total += revenue
        cost_total += cost

    gross_total = round(revenue_total - cost_total, 2)
    return {
        "invoice_count": len(rows),
        "revenue_total": round(revenue_total, 2),
        "cost_total": round(cost_total, 2),
        "gross_profit_total": gross_total,
        "margin_pct": round(gross_total / revenue_total * 100.0, 2) if revenue_total > 0 else None,
        "note_ar": (
            "التكلفة هنا هي تكلفة الإنتاج المحفوظة على سطر الفاتورة وقت البيع — "
            "أي تحديث لأسعار الخامات بعد البيع لا يغيّر ربحية هذه الفواتير"
        ),
        "invoices": rows,
    }


# --------------------------------------------------------------------------- #
# 6) تقييم مخزون المنتج التام: قيمة دفترية مجمّدة مقابل قيمة سوقية اليوم
# --------------------------------------------------------------------------- #
def finished_goods_valuation(
    session: Session,
    *,
    include_simulated: bool = False,
) -> dict[str, Any]:
    """يقيّم ما تبقّى في مخزن المنتج التام بطريقتين مختلفتين عمداً:

    - **القيمة الدفترية (book):** الكمية المتبقية × ``unit_cost_per_kg`` المجمّد على
      الدفعة لحظة إنتاجها من استهلاك الخامات الفعلي — رقم تاريخي لا يتغيّر أبداً
      مهما تغيّرت أسعار الخامات لاحقاً.
    - **القيمة السوقية (market):** الكمية المتبقية × تكلفة خامات التركيبة **بأسعار
      اليوم**. نفس أساس الدفترية (خامات فقط) حتى يكون الفرق نقيّاً = أثر تغيّر
      الأسعار؛ بند التصنيع لا يدخل تكلفة المخزون لأنه يُصرف مصروفاً عند التسليم.

    القيمة السوقية استرشادية لتحليل الربحية — لا تُستبدل بالدفترية في أي قيد.
    """
    from pluto_scada.services.inventory_service import invoiced_kg_by_lot

    fps = session.scalars(
        select(FinishedProduct)
        .where(
            FinishedProduct.is_simulated == include_simulated,
            FinishedProduct.sales_status.in_(("IN_STOCK", "PARTIAL", "INVOICED")),
        )
        .order_by(FinishedProduct.id)
    ).all()
    sold = invoiced_kg_by_lot(session, [f.id for f in fps])

    # تكلفة خامات اليوم لكل تركيبة — تُحسب مرة واحدة لكل تركيبة لا لكل دفعة
    market_cache: dict[int, Optional[float]] = {}

    def _market_unit_cost(recipe_id: int) -> Optional[float]:
        if recipe_id in market_cache:
            return market_cache[recipe_id]
        val: Optional[float] = None
        try:
            sheet = recipe_cost_sheet(session, recipe_id=recipe_id, with_stock=False)
            # مواد فقط (materials_cost_per_ton ÷ 1000 = ج.م/كجم) — نفس أساس الدفترية
            val = round(float(sheet.get("materials_cost_per_ton") or 0.0) / 1000.0, 4)
        except ValueError:
            val = None
        market_cache[recipe_id] = val
        return val

    lots: list[dict[str, Any]] = []
    recipe_totals: dict[int, dict[str, Any]] = {}
    t_remaining = t_book = t_market = 0.0
    for f in fps:
        remaining = round(max(0.0, float(f.quantity_kg or 0.0) - sold.get(f.id, 0.0)), 3)
        if remaining <= 0.0:
            continue
        book_unit = round(float(f.unit_cost_per_kg or 0.0), 4)
        book_val = round(remaining * book_unit, 2)
        market_unit = _market_unit_cost(f.recipe_id)
        market_val = round(remaining * market_unit, 2) if market_unit is not None else None
        variance = round(market_val - book_val, 2) if market_val is not None else None

        lots.append(
            {
                "finished_product_id": f.id,
                "product_code": f.product_code,
                "batch_number": f.batch.batch_number if f.batch else None,
                "work_order_number": f.work_order.order_number if f.work_order else None,
                "recipe_id": f.recipe_id,
                "recipe_name": f.recipe.name if f.recipe else "-",
                "production_date": f.production_date,
                "quantity_kg": round(float(f.quantity_kg or 0.0), 3),
                "sold_kg": round(sold.get(f.id, 0.0), 3),
                "remaining_kg": remaining,
                "book_unit_cost": book_unit,
                "book_value": book_val,
                "market_unit_cost": market_unit,
                "market_value": market_val,
                "variance": variance,
                "variance_pct": round(variance / book_val * 100.0, 2)
                if (variance is not None and book_val > 0)
                else None,
            }
        )

        t_remaining += remaining
        t_book += book_val
        if market_val is not None:
            t_market += market_val

        agg = recipe_totals.setdefault(
            f.recipe_id,
            {
                "recipe_id": f.recipe_id,
                "recipe_name": f.recipe.name if f.recipe else "-",
                "lots_count": 0,
                "remaining_kg": 0.0,
                "book_value": 0.0,
                "market_value": 0.0,
            },
        )
        agg["lots_count"] += 1
        agg["remaining_kg"] = round(agg["remaining_kg"] + remaining, 3)
        agg["book_value"] = round(agg["book_value"] + book_val, 2)
        if market_val is not None:
            agg["market_value"] = round(agg["market_value"] + market_val, 2)

    return {
        "lots": lots,
        "recipes": sorted(recipe_totals.values(), key=lambda r: r["book_value"], reverse=True),
        "totals": {
            "items_count": len(lots),
            "remaining_kg": round(t_remaining, 3),
            "book_value": round(t_book, 2),
            "market_value": round(t_market, 2) if any(lot["market_value"] is not None for lot in lots) else None,
            "variance": round(t_market - t_book, 2)
            if any(lot["market_value"] is not None for lot in lots)
            else None,
        },
        "note_ar": (
            "القيمة الدفترية = تكلفة الخامات الفعلية المجمّدة على الدفعة وقت إنتاجها ولا تتغيّر أبداً. "
            "القيمة السوقية = نفس الكمية مُقيَّمة بخامات التركيبة بأسعار اليوم — استرشادية لتحليل الربحية فقط"
        ),
    }
