"""Recipe & Formula Management with Immutable Versioning and Smart Formula Calculator."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    BatchConsumption,
    Material,
    ProductionBatch,
    RawMaterialStock,
    Recipe,
    RecipeItem,
    RecipeVersion,
    WorkOrder,
)
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.services.costing_service import PRICING_POLICIES


def _normalize_pricing_policy(policy: str | None) -> str:
    """يُعيد قيمة سياسة تسعير صالحة أو '' (اتبع إعداد النظام) — يرفض أي قيمة أخرى."""
    val = (policy or "").strip().upper()
    if val and val not in PRICING_POLICIES:
        raise ValueError(f"سياسة تسعير غير معروفة: {policy} — المسموح: {', '.join(PRICING_POLICIES)}")
    return val


def _validate_and_prepare_items(
    session: Session, items: list[dict[str, Any]], batch_size_kg: float, *, legacy_kinco: bool = False
) -> tuple[float, list[dict[str, Any]]]:
    if not items:
        raise ValueError("يجب أن تحتوي التركيبة على خامة واحدة على الأقل")
    if batch_size_kg <= 0:
        raise ValueError("حجم الباتشة الافتراضي يجب أن يكون أكبر من صفر")

    # A manual additive is weighed in kilograms, not typed as a percentage. When the
    # caller supplies kg we derive the exact percentage from the batch size, so the
    # formula still balances to 100.00% and the kg are preserved to the gram.
    normalized: list[dict[str, Any]] = []
    for raw in items:
        row = dict(raw)
        if row.get("percentage") in (None, "", 0) and row.get("added_kg") not in (None, ""):
            row["percentage"] = round(float(row["added_kg"]) / float(batch_size_kg) * 100.0, 6)
        elif row.get("added_kg") not in (None, "") and row.get("is_manual"):
            row["percentage"] = round(float(row["added_kg"]) / float(batch_size_kg) * 100.0, 6)
        if row.get("percentage") in (None, ""):
            raise ValueError("كل سطر في التركيبة يحتاج نسبة مئوية أو وزناً بالكيلوجرام")
        normalized.append(row)
    items = normalized

    total_pct = round(sum(float(i["percentage"]) for i in items), 4)
    if abs(total_pct - 100.0) > 0.02:
        raise ValueError(
            f"مجموع مكونات التركيبة يجب أن يساوي 100% تماماً (المجموع الحالي: {total_pct}%) — "
            "راجع أوزان الإضافات اليدوية وحجم الباتشة"
        )

    seen_mats: set[int] = set()
    prepared: list[dict[str, Any]] = []
    for raw in items:
        mid = int(raw["material_id"])
        if mid in seen_mats:
            raise ValueError("لا يمكن تكرار نفس الخامة مرتين في نفس إصدار التركيبة")
        seen_mats.add(mid)
        pct = float(raw["percentage"])
        if pct <= 0 or pct > 100:
            raise ValueError("نسبة كل خامة يجب أن تكون أكبر من 0% وحتى 100%")
        mat = session.get(Material, mid)
        if mat is None:
            raise ValueError(f"الخامة رقم {mid} غير موجودة بقاعدة البيانات")

        # الزيت يسبق أي تصنيف آخر: خامة معلَّمة «زيت/سائل» في بطاقة الأصناف تُضخ بالمضخة دائماً،
        # حتى لو وُسم سطرها خطأً كإضافة يدوية. بعدها الإضافات الدقيقة، ثم خامات الصوامع.
        explicit = (raw.get("dosing_type") or "").upper()
        if mat.is_oil_liquid:
            # 2.11.2 — بطاقة الصنف «زيت/سائل» تسبق أي وسم محفوظ على السطر.
            #
            # كان الوسم المحفوظ (MANUAL_ADD) يفوز، فتُحفظ خامة زيت كإضافة يدوية
            # إذا وُسمت كذلك قبل تعليم بطاقتها «سائل» — أو من نموذج لا يقرأ
            # `is_oil_liquid` عند تحميل التركيبة للتعديل. النتيجة في المصنع:
            # الأسكادا تنتظر وزن إضافات يشمل الزيت عند الميزان، بينما الزيت يُضخ
            # في الخلاط ولا يمر على الميزان أصلاً — فتتوقف وقفة إضافة يدوية أبدية
            # ويُحسب الزيت ضمن «ما أضافه المشغّل يدوياً» وهو لم يلمسه.
            dosing = "OIL_PUMP"
        elif explicit in ("AUTO_HOPPER", "MANUAL_ADD", "OIL_PUMP"):
            dosing = explicit            # اختيار المستخدم في سطر التركيبة له الأولوية
        elif raw.get("is_manual") or mat.is_manual_micro:
            dosing = "MANUAL_ADD"
        else:
            dosing = "AUTO_HOPPER"
        if dosing not in ("AUTO_HOPPER", "MANUAL_ADD", "OIL_PUMP"):
            dosing = "AUTO_HOPPER"
        cost_kg = float(raw.get("cost_per_kg", mat.avg_cost_per_kg) or 0.0)
        prepared.append(
            {
                "material_id": mid,
                "percentage": round(pct, 6),
                "qty_per_ton_kg": round(pct * 10.0, 6),
                "target_qty_per_batch_kg": round(batch_size_kg * (pct / 100.0), 6),
                "unit_cost_snapshot": cost_kg,
                "supplier_id": raw.get("supplier_id") or mat.supplier_id,
                "dosing_type": dosing,
            }
        )

    # Count effective dosing groups after card overrides, for both create and versioning.
    for kind, label in (("AUTO_HOPPER", "خامات الخزانات"), ("MANUAL_ADD", "الإضافات اليدوية")):
        count = sum(item["dosing_type"] == kind for item in prepared)
        # Older Kinco clients also save a single hopper without a manual pause.
        if legacy_kinco and kind == "MANUAL_ADD" and not count and sum(
            item["dosing_type"] == "AUTO_HOPPER" for item in prepared
        ) == 1:
            continue
        if not 1 <= count <= 10:
            raise ValueError(f"عدد {label} يجب أن يكون من 1 إلى 10 لكل تركيبة (الحالي: {count})")

    return total_pct, prepared


def create_recipe(
    session: Session,
    *,
    code: str | None,
    name: str,
    description: str | None,
    batch_size_kg: float,
    mix_time_s: int,
    oil_enabled: bool,
    oil_delay_s: int,
    oil_duration_s: int,
    manual_add_enabled: bool,
    status: str = "APPROVED",
    items: list[dict[str, Any]],
    username: str,
    user_role: str,
    manufacturing_cost_per_ton: float = 0.0,
    pricing_policy: str | None = None,
    legacy_kinco: bool = False,
) -> Recipe:
    total_pct, prepared = _validate_and_prepare_items(session, items, batch_size_kg, legacy_kinco=legacy_kinco)

    # وجود أي سطر زيت/سائل في التركيبة يفعّل ضخ الزيت تلقائياً — حتى لو لم يُرسل الطلب ذلك
    has_oil_items = any(str(i.get("dosing_type") or "").upper() == "OIL_PUMP" for i in prepared)
    # 2.11.2 — بوابة الإضافة اليدوية تُفتح لسببها فقط: وجود إضافات تُوزن بالكيلوجرام.
    # الزيت ليس إضافة يدوية، فتركيبة «خام + زيت» يجب ألا توقف الخط عند الميزان
    # لتأكيد وزن إضافات لا وجود لها.
    has_manual_items = any(str(i.get("dosing_type") or "").upper() == "MANUAL_ADD" for i in prepared)
    manual_add_enabled = bool(manual_add_enabled) and has_manual_items
    oil_enabled = bool(oil_enabled) or has_oil_items
    if oil_enabled and oil_delay_s >= mix_time_s:
        raise ValueError("زمن تأخير بدء ضخ الزيت يجب أن يكون أقل من إجمالي زمن الخلط")

    final_code = next_serial_code(session, Recipe, "code", "RCP", width=4)
    rec = Recipe(
        code=final_code,
        name=name.strip(),
        description=description,
        current_version_no=1,
        status=status,
        default_batch_size_kg=float(batch_size_kg),
        default_mix_time_s=int(mix_time_s),
        oil_enabled=bool(oil_enabled),
        oil_delay_s=int(oil_delay_s),
        oil_duration_s=int(oil_duration_s),
        manual_add_enabled=bool(manual_add_enabled),
        manufacturing_cost_per_ton=max(0.0, float(manufacturing_cost_per_ton or 0.0)),
        created_by=username,
        approved_by=username if status == "APPROVED" else None,
    )
    session.add(rec)
    session.flush()

    ver = RecipeVersion(
        recipe_id=rec.id,
        version_no=1,
        status=status,
        notes="الإصدار التأسيسي الأول للتركيبة",
        total_percentage=total_pct,
        batch_size_kg=float(batch_size_kg),
        mix_time_s=int(mix_time_s),
        oil_enabled=bool(oil_enabled),
        oil_delay_s=int(oil_delay_s),
        oil_duration_s=int(oil_duration_s),
        manual_add_enabled=bool(manual_add_enabled),
        manufacturing_cost_per_ton=max(0.0, float(manufacturing_cost_per_ton or 0.0)),
        pricing_policy=_normalize_pricing_policy(pricing_policy),
        approved_by=username if status == "APPROVED" else None,
    )
    session.add(ver)
    session.flush()

    for p in prepared:
        session.add(RecipeItem(recipe_version_id=ver.id, **p))

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CREATE_RECIPE",
        entity_type="Recipe",
        entity_id=rec.code,
        new_value={"name": rec.name, "version": 1, "items_count": len(prepared)},
    )
    return rec


def update_recipe_new_version(
    session: Session,
    *,
    recipe_id: int,
    name: str | None = None,
    description: str | None = None,
    batch_size_kg: float,
    mix_time_s: int,
    oil_enabled: bool,
    oil_delay_s: int,
    oil_duration_s: int,
    manual_add_enabled: bool,
    status: str = "APPROVED",
    version_notes: str | None = None,
    items: list[dict[str, Any]],
    username: str,
    user_role: str,
    manufacturing_cost_per_ton: float | None = None,
    pricing_policy: str | None = None,
    legacy_kinco: bool = False,
) -> Recipe:
    """
    Update recipe by creating a brand-new immutable RecipeVersion (version_no + 1).
    Historical batches bound to older RecipeVersion rows remain 100% untouched!
    """
    rec = session.get(Recipe, recipe_id)
    if rec is None:
        raise ValueError("التركيبة المطلوبة غير موجودة")
    total_pct, prepared = _validate_and_prepare_items(session, items, batch_size_kg, legacy_kinco=legacy_kinco)
    has_oil_items = any(str(i.get("dosing_type") or "").upper() == "OIL_PUMP" for i in prepared)
    # 2.11.2 — نفس قاعدة الإصدار التأسيسي: لا بوابة إضافة يدوية بلا إضافات يدوية (الزيت ليس منها)
    has_manual_items = any(str(i.get("dosing_type") or "").upper() == "MANUAL_ADD" for i in prepared)
    manual_add_enabled = bool(manual_add_enabled) and has_manual_items
    oil_enabled = bool(oil_enabled) or has_oil_items
    if oil_enabled and oil_delay_s >= mix_time_s:
        raise ValueError("زمن تأخير بدء ضخ الزيت يجب أن يكون أقل من زمن الخلط")

    old_ver = rec.current_version_no
    new_ver_no = old_ver + 1

    # سياسة التسعير: إن لم تُرسل صراحةً تُورَّث من الإصدار الحالي (وإلا اتبع إعداد النظام)
    if pricing_policy is None:
        cur_ver = session.scalar(
            select(RecipeVersion).where(
                RecipeVersion.recipe_id == rec.id, RecipeVersion.version_no == old_ver
            )
        )
        pricing_policy = getattr(cur_ver, "pricing_policy", "") or ""
    policy_val = _normalize_pricing_policy(pricing_policy)

    if name:
        rec.name = name.strip()
    if description is not None:
        rec.description = description
    rec.current_version_no = new_ver_no
    rec.status = status
    rec.default_batch_size_kg = float(batch_size_kg)
    rec.default_mix_time_s = int(mix_time_s)
    rec.oil_enabled = bool(oil_enabled)
    rec.oil_delay_s = int(oil_delay_s)
    rec.oil_duration_s = int(oil_duration_s)
    rec.manual_add_enabled = bool(manual_add_enabled)
    if manufacturing_cost_per_ton is not None:
        rec.manufacturing_cost_per_ton = max(0.0, float(manufacturing_cost_per_ton))
    if status == "APPROVED":
        rec.approved_by = username

    ver = RecipeVersion(
        recipe_id=rec.id,
        version_no=new_ver_no,
        status=status,
        notes=version_notes or f"تحديث التركيبة — الإصدار رقم {new_ver_no}",
        total_percentage=total_pct,
        batch_size_kg=float(batch_size_kg),
        mix_time_s=int(mix_time_s),
        oil_enabled=bool(oil_enabled),
        oil_delay_s=int(oil_delay_s),
        oil_duration_s=int(oil_duration_s),
        manual_add_enabled=bool(manual_add_enabled),
        manufacturing_cost_per_ton=float(rec.manufacturing_cost_per_ton or 0.0),
        pricing_policy=policy_val,
        approved_by=username if status == "APPROVED" else None,
    )
    session.add(ver)
    session.flush()

    for p in prepared:
        session.add(RecipeItem(recipe_version_id=ver.id, **p))

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="UPDATE_RECIPE_VERSION",
        entity_type="Recipe",
        entity_id=rec.code,
        old_value={"version": old_ver},
        new_value={"version": new_ver_no, "items_count": len(prepared)},
    )
    return rec


def calculate_formula_requirements(
    session: Session,
    *,
    recipe_id: int,
    version_no: int | None = None,
    batch_size_kg: float | None = None,
    custom_tons: float = 10.0,
    is_simulated: bool = False,
) -> dict[str, Any]:
    """
    Smart Formula Calculator:
    Computes exact material breakdown & costs for 1 batch, 10 batches, 100 batches,
    and a target order in Tons, compared directly against current warehouse stock!
    """
    rec = session.get(Recipe, recipe_id)
    if rec is None:
        raise ValueError("التركيبة غير موجودة")

    target_vno = version_no or rec.current_version_no
    ver = session.scalar(
        select(RecipeVersion).where(
            RecipeVersion.recipe_id == recipe_id,
            RecipeVersion.version_no == target_vno,
        )
    )
    if ver is None:
        raise ValueError("إصدار التركيبة غير موجود")

    b_size = float(batch_size_kg or ver.batch_size_kg)
    order_kg = round(float(custom_tons) * 1000.0, 3)
    batches_for_order = round(order_kg / b_size, 2) if b_size > 0 else 0

    breakdown: list[dict[str, Any]] = []
    cost_per_ton = 0.0
    cost_per_batch = 0.0
    cost_order_total = 0.0
    all_sufficient_for_order = True

    for it in ver.items:
        mat = it.material
        avail = float(
            session.scalar(
                select(func.coalesce(func.sum(RawMaterialStock.current_qty_kg), 0.0)).where(
                    RawMaterialStock.material_id == mat.id,
                    RawMaterialStock.is_simulated == is_simulated,
                )
            )
            or 0.0
        )
        unit_cost = mat.avg_cost_per_kg if mat.avg_cost_per_kg > 0 else it.unit_cost_snapshot

        q_1b = round(b_size * (it.percentage / 100.0), 3)
        q_10b = round(q_1b * 10.0, 3)
        q_100b = round(q_1b * 100.0, 3)
        q_ton = round(1000.0 * (it.percentage / 100.0), 3)
        q_order = round(order_kg * (it.percentage / 100.0), 3)

        c_ton = round(q_ton * unit_cost, 2)
        c_1b = round(q_1b * unit_cost, 2)
        c_order = round(q_order * unit_cost, 2)

        cost_per_ton += c_ton
        cost_per_batch += c_1b
        cost_order_total += c_order

        shortage = round(max(0.0, q_order - avail), 3)
        sufficient = shortage <= 0.0
        if not sufficient:
            all_sufficient_for_order = False

        breakdown.append(
            {
                "material_id": mat.id,
                "material_code": mat.code,
                "material_name": mat.name,
                "dosing_type": it.dosing_type,
                "percentage": it.percentage,
                "unit_cost_per_kg": round(unit_cost, 4),
                "qty_per_ton_kg": q_ton,
                "qty_1_batch_kg": q_1b,
                "qty_10_batches_kg": q_10b,
                "qty_100_batches_kg": q_100b,
                "qty_order_kg": q_order,
                "cost_per_ton": c_ton,
                "cost_1_batch": c_1b,
                "cost_order": c_order,
                "available_stock_kg": round(avail, 3),
                "shortage_kg": shortage,
                "stock_sufficient": sufficient,
            }
        )

    # بند التصنيع (طحن/خلط/عمالة/طاقة) يُضاف كسطر مستقل في تسعير التركيبة
    manufacturing_per_ton = round(
        float(ver.manufacturing_cost_per_ton or rec.manufacturing_cost_per_ton or 0.0), 2
    )
    manufacturing_per_batch = round(manufacturing_per_ton * b_size / 1000.0, 2)
    manufacturing_for_order = round(manufacturing_per_ton * order_kg / 1000.0, 2)

    return {
        "recipe_id": rec.id,
        "recipe_code": rec.code,
        "recipe_name": rec.name,
        "version_no": ver.version_no,
        "batch_size_kg": b_size,
        "materials_cost_per_ton": round(cost_per_ton, 2),
        "materials_cost_per_batch": round(cost_per_batch, 2),
        "manufacturing_cost_per_ton": manufacturing_per_ton,
        "manufacturing_cost_per_batch": manufacturing_per_batch,
        "total_cost_per_ton": round(cost_per_ton + manufacturing_per_ton, 2),
        "total_cost_per_batch": round(cost_per_batch + manufacturing_per_batch, 2),
        "cost_per_kg": round((cost_per_ton + manufacturing_per_ton) / 1000.0, 4),
        "order_manufacturing_cost": manufacturing_for_order,
        "order_total_cost": round(cost_order_total + manufacturing_for_order, 2),
        "custom_tons": float(custom_tons),
        "custom_order_kg": order_kg,
        "estimated_batches_for_order": batches_for_order,
        "cost_per_ton": round(cost_per_ton, 2),
        "cost_per_batch": round(cost_per_batch, 2),
        "cost_10_batches": round(cost_per_batch * 10.0, 2),
        "cost_100_batches": round(cost_per_batch * 100.0, 2),
        "total_order_material_cost": round(cost_order_total, 2),
        "stock_sufficient_for_order": all_sufficient_for_order,
        "items": breakdown,
    }


def recipe_breakdown(session: Session, recipe_id: int, version_no: int | None = None) -> dict[str, Any]:
    """Full component breakdown split by dosing method (used by the work-order sheet)."""
    rec = session.get(Recipe, recipe_id)
    if rec is None:
        raise ValueError("التركيبة غير موجودة")
    v_no = version_no or rec.current_version_no
    ver = session.scalar(
        select(RecipeVersion).where(RecipeVersion.recipe_id == rec.id, RecipeVersion.version_no == v_no)
    )
    if ver is None:
        raise ValueError("إصدار التركيبة غير موجود")

    base: list[dict[str, Any]] = []
    manual: list[dict[str, Any]] = []
    oil: list[dict[str, Any]] = []
    for it in ver.items:
        row = {
            "material_id": it.material_id,
            "material_code": it.material.code if it.material else "",
            "material_name": it.material.name if it.material else "",
            "percentage": it.percentage,
            "kg_per_batch": it.target_qty_per_batch_kg,
            "kg_per_ton": it.qty_per_ton_kg,
            "unit_cost": it.unit_cost_snapshot,
            "line_cost": round(it.target_qty_per_batch_kg * it.unit_cost_snapshot, 3),
            "dosing_type": it.dosing_type or "AUTO_HOPPER",
        }
        from pluto_scada.services.oil_service import dosing_bucket

        bucket = dosing_bucket(it)
        row["dosing_type"] = {"oil": "OIL_PUMP", "manual": "MANUAL_ADD"}.get(bucket, "AUTO_HOPPER")
        if bucket == "manual":
            manual.append(row)
        elif bucket == "oil":
            oil.append(row)
        else:
            base.append(row)

    return {
        "recipe_id": rec.id,
        "recipe_code": rec.code,
        "recipe_name": rec.name,
        "version_no": ver.version_no,
        "batch_size_kg": ver.batch_size_kg,
        "mix_time_s": ver.mix_time_s,
        "oil_enabled": ver.oil_enabled,
        "oil_delay_s": ver.oil_delay_s,
        "oil_duration_s": ver.oil_duration_s,
        "manual_add_enabled": ver.manual_add_enabled,
        "total_percentage": ver.total_percentage,
        "base_materials": base,
        "manual_additives": manual,
        "oil_materials": oil,
        "manual_additives_kg": round(sum(m["kg_per_batch"] for m in manual), 3),
        "batch_cost": round(sum(r["line_cost"] for r in base + manual + oil), 2),
    }


def delete_recipe(session: Session, *, recipe_id: int, username: str, user_role: str) -> dict[str, Any]:
    """Delete an unused formula. A formula already used by a work order or a batch is
    archived instead of deleted so historical traceability is never broken."""
    rec = session.get(Recipe, recipe_id)
    if rec is None:
        raise ValueError("التركيبة غير موجودة")

    used_wo = session.scalar(select(func.count(WorkOrder.id)).where(WorkOrder.recipe_id == rec.id)) or 0
    used_batch = session.scalar(
        select(func.count(ProductionBatch.id)).where(ProductionBatch.recipe_id == rec.id)
    ) or 0
    if used_wo or used_batch:
        rec.status = "ARCHIVED"
        log_audit(
            session, username=username, user_role=user_role,
            action="ARCHIVE_RECIPE", entity_type="Recipe", entity_id=rec.code,
            new_value={"work_orders": used_wo, "batches": used_batch},
        )
        return {
            "ok": True,
            "archived": True,
            "message_ar": (
                f"التركيبة مرتبطة بـ {used_wo} أمر تشغيل و{used_batch} باتشة — "
                "تم أرشفتها بدلاً من الحذف حفاظاً على التتبع التاريخي"
            ),
        }

    from sqlalchemy import delete as sa_delete

    version_ids = list(
        session.scalars(select(RecipeVersion.id).where(RecipeVersion.recipe_id == rec.id)).all()
    )
    if version_ids:
        session.execute(sa_delete(RecipeItem).where(RecipeItem.recipe_version_id.in_(version_ids)))
        session.execute(sa_delete(RecipeVersion).where(RecipeVersion.id.in_(version_ids)))
    code = rec.code
    session.execute(sa_delete(Recipe).where(Recipe.id == rec.id))
    session.flush()
    log_audit(
        session, username=username, user_role=user_role,
        action="DELETE_RECIPE", entity_type="Recipe", entity_id=code,
    )
    return {"ok": True, "archived": False, "message_ar": f"تم حذف التركيبة {code} نهائياً"}


def manual_additive_plan(
    session: Session, *, recipe_version_id: int | None, batch_size_kg: float
) -> list[dict[str, Any]]:
    """Planned manual-additive lines for one batch (used by the operator's data entry)."""
    if not recipe_version_id:
        return []
    ver = session.get(RecipeVersion, recipe_version_id)
    if ver is None:
        return []
    scale = (batch_size_kg / ver.batch_size_kg) if ver.batch_size_kg else 1.0
    from pluto_scada.services.oil_service import dosing_bucket

    out = []
    for it in ver.items:
        if dosing_bucket(it) != "manual":
            continue
        out.append(
            {
                "material_id": it.material_id,
                "material_name": it.material.name if it.material else "",
                "planned_kg": round(it.target_qty_per_batch_kg * scale, 3),
            }
        )
    return out
