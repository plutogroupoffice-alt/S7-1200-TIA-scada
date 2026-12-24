"""الكتالوج المركزي — مصدر واحد للتركيبات والخامات لكل أمر شغل.

**المشكلة التي حلّها هذا الملف:** كان النظام يعمل بعالَمين منفصلين تماماً:

* عالم المصنع: ``Recipe`` + ``RecipeVersion`` + ``RecipeItem`` وخامات ``Material`` ومخزونها.
* عالم التصنيع لدى الغير: ``CustomerRecipe`` + ``CustomerRecipeItem`` + ``CustomerMaterial``
  وحسابات أمانة منفصلة، بشاشة أخرى لها نماذجها الخاصة.

فصار المستخدم يرى تركيبتين لنفس المنتج، وقائمتين للخامات، ولا يعرف قبل الإصدار هل
الخامات تكفي أم لا، ولا من يغطي العجز. هذا الملف يجمعها في **قراءة واحدة موحّدة**
(``catalog_recipes`` / ``material_catalog`` / ``coverage`` / ``trace_material``)
مع الحفاظ على المحاسبة كما هي: أمر المصنع يستهلك مخزون المصنع، وأمر الغير يستهلك
أمانة العميل (أو مخزون المصنع عند اختيار التغطية) — لأن كل ريال يجب أن يبقى في مكانه.

القرار الوحيد الذي يُطلب من المستخدم لحظة الإنشاء: **من يغطي الخامات؟**
``CHECK_STOCK`` / ``STOP_AT_STOCK_END`` لأوامر المصنع، و``CUSTOMER_ONLY`` /
``PLANT_COVERS`` لأوامر الغير — ويُحفظ على الأمر نفسه (``coverage_policy``).
"""

from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import func, literal, select, union_all
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    Customer,
    CustomerMaterial,
    CustomerMaterialIssue,
    CustomerMaterialReceipt,
    CustomerRecipe,
    InventoryTransaction,
    Material,
    RawMaterialStock,
    Recipe,
    RecipeVersion,
    WorkOrder,
)
from pluto_scada.services import toll_service

# --------------------------------------------------------------------------- #
# سياسات التغطية
# --------------------------------------------------------------------------- #
#: أمر مصنع: لا يصدر إلا بعد التأكد أن مخزوننا يغطي كل سطر
PLANT_CHECK_STOCK = "CHECK_STOCK"
#: أمر مصنع: يصدر ويبدأ، ويتوقف الخط عند نفاد أول خامة (بلا مفاجآت في منتصف الوردية)
PLANT_STOP_AT_STOCK_END = "STOP_AT_STOCK_END"
#: أمر غير: أمانة العميل فقط، ويتوقف عند نفادها
TOLL_CUSTOMER_ONLY = "CUSTOMER_ONLY"
#: أمر غير: المصنع يغطي العجز من مخزونه ويُفوتر للعميل كخامة
TOLL_PLANT_COVERS = "PLANT_COVERS"

PLANT_POLICIES = {PLANT_CHECK_STOCK, PLANT_STOP_AT_STOCK_END}
TOLL_POLICIES = {TOLL_CUSTOMER_ONLY, TOLL_PLANT_COVERS}

POLICY_LABELS_AR: dict[str, str] = {
    PLANT_CHECK_STOCK: "تحقق من كفاية مخزون المصنع قبل الإصدار",
    PLANT_STOP_AT_STOCK_END: "اسمح بالإصدار — ويتوقف الخط عند نفاد أي خامة",
    TOLL_CUSTOMER_ONLY: "أمانة العميل فقط — يتوقف عند نفادها",
    TOLL_PLANT_COVERS: "المصنع يغطي العجز ويُفوتر للعميل كخامة",
}


def _round(value: Any, digits: int = 3) -> float:
    try:
        return round(float(value or 0.0), digits)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------- #
# المخزون
# --------------------------------------------------------------------------- #
def plant_stock_map(session: Session) -> dict[int, float]:
    """رصيد المصنع لكل خامة (كجم) من جدول المخزون الحقيقي فقط."""
    stock: dict[int, float] = {}
    for row in session.scalars(select(RawMaterialStock).where(RawMaterialStock.is_simulated.is_(False))).all():
        stock[row.material_id] = _round(stock.get(row.material_id, 0.0) + float(row.current_qty_kg or 0.0), 6)
    return stock


def customer_balance_map(session: Session, customer_id: int) -> dict[int, dict[str, Any]]:
    """أمانة عميل واحد لكل خامة: ``{material_id: {account_id, balance_kg, ...}}``."""
    out: dict[int, dict[str, Any]] = {}
    accounts = session.scalars(
        select(CustomerMaterial).where(
            CustomerMaterial.customer_id == customer_id,
            CustomerMaterial.material_id.isnot(None),
        )
    ).all()
    for acct in accounts:
        out[int(acct.material_id)] = {
            "account_id": acct.id,
            "balance_kg": _round(toll_service.material_balance(session, acct.id)),
            "account_code": acct.code,
        }
    return out


# --------------------------------------------------------------------------- #
# التركيبات — كتالوج واحد
# --------------------------------------------------------------------------- #
def plant_recipes(session: Session) -> list[dict[str, Any]]:
    stock = plant_stock_map(session)
    rows = session.scalars(select(Recipe).order_by(Recipe.name)).all()
    out: list[dict[str, Any]] = []
    for rec in rows:
        ver = session.scalar(
            select(RecipeVersion).where(
                RecipeVersion.recipe_id == rec.id, RecipeVersion.version_no == rec.current_version_no
            )
        )
        if ver is None:
            continue
        items = []
        for it in ver.items:
            mat = it.material
            items.append(
                {
                    "material_id": it.material_id,
                    "material_code": mat.code if mat else "",
                    "material_name": mat.name if mat else "",
                    "qty_per_batch_kg": _round(it.target_qty_per_batch_kg),
                    "percentage": _round(it.percentage, 2),
                    "dosing_type": it.dosing_type,
                    "plant_stock_kg": _round(stock.get(it.material_id, 0.0)),
                }
            )
        out.append(
            {
                "scope": "PLANT",
                "id": rec.id,
                "code": rec.code,
                "name": rec.name,
                "status": rec.status,
                "version_no": ver.version_no,
                "batch_size_kg": _round(ver.batch_size_kg or rec.default_batch_size_kg),
                "mix_time_s": int(ver.mix_time_s or rec.default_mix_time_s),
                "oil_enabled": bool(ver.oil_enabled),
                "fee_per_ton": _round(rec.manufacturing_cost_per_ton, 2),
                "customer_id": None,
                "customer_name": "",
                "items": items,
            }
        )
    return out


def toll_recipes(session: Session, customer_id: Optional[int] = None) -> list[dict[str, Any]]:
    stmt = select(CustomerRecipe).where(CustomerRecipe.is_active.is_(True)).order_by(CustomerRecipe.name)
    if customer_id:
        stmt = stmt.where(CustomerRecipe.customer_id == customer_id)
    balances = customer_balance_map(session, customer_id) if customer_id else {}
    stock = plant_stock_map(session)
    out: list[dict[str, Any]] = []
    for rec in session.scalars(stmt).all():
        items = []
        for it in rec.items:
            mat = it.material
            mid = int(mat.material_id) if mat and mat.material_id else None
            items.append(
                {
                    "material_id": mid,
                    "customer_material_id": it.customer_material_id,
                    "material_code": (mat.code if mat else "") or (it.material.code if it.material else ""),
                    "material_name": (mat.name if mat else "") or (it.material.name if it.material else ""),
                    "qty_per_batch_kg": _round(it.qty_per_batch_kg),
                    "percentage": None,
                    "dosing_type": "AUTO_HOPPER",
                    "plant_stock_kg": _round(stock.get(mid, 0.0)) if mid else 0.0,
                    "customer_balance_kg": _round((balances.get(mid) or {}).get("balance_kg", 0.0)) if mid else 0.0,
                }
            )
        out.append(
            {
                "scope": "TOLL",
                "id": rec.id,
                "code": rec.code,
                "name": rec.name,
                "status": "APPROVED" if rec.is_active else "ARCHIVED",
                "version_no": 1,
                "batch_size_kg": _round(rec.batch_size_kg),
                "mix_time_s": 0,
                "oil_enabled": False,
                "fee_per_ton": _round(rec.fee_per_ton, 2),
                "customer_id": rec.customer_id,
                "customer_name": rec.customer.name if rec.customer else "",
                "items": items,
            }
        )
    return out


def catalog_recipes(
    session: Session, scope: str = "ALL", customer_id: Optional[int] = None
) -> dict[str, Any]:
    """التركيبات في قائمة واحدة: كل تركيبة معلَّمة بنطاقها (للمصنع / لدى الغير)."""
    scope = (scope or "ALL").upper()
    plant = plant_recipes(session) if scope in ("ALL", "PLANT") else []
    toll = toll_recipes(session, customer_id) if scope in ("ALL", "TOLL") else []
    return {
        "scope": scope,
        "plant": plant,
        "toll": toll,
        "counts": {"plant": len(plant), "toll": len(toll), "total": len(plant) + len(toll)},
    }


# --------------------------------------------------------------------------- #
# الخامات — كتالوج واحد يبيّن مِلكية كل رصيد
# --------------------------------------------------------------------------- #
def material_catalog(session: Session, customer_id: Optional[int] = None) -> list[dict[str, Any]]:
    """كل خامة مرة واحدة، ومعها: رصيد المصنع + أمانة العميل (لو حُدِّد عميل)."""
    stock = plant_stock_map(session)
    balances = customer_balance_map(session, customer_id) if customer_id else {}
    accounts_all = session.scalars(
        select(CustomerMaterial).where(CustomerMaterial.material_id.isnot(None))
    ).all()
    owners: dict[int, list[dict[str, Any]]] = {}
    for acct in accounts_all:
        owners.setdefault(int(acct.material_id), []).append(
            {
                "customer_id": acct.customer_id,
                "customer_name": acct.customer.name if acct.customer else "",
                "account_id": acct.id,
                "account_code": acct.code,
            }
        )

    # أرصدة كل حساب أمانة على حدة — لا إجمالي مبهم: المستخدم يرى «عند من» و«كم».
    per_customer: dict[int, list[dict[str, Any]]] = {}
    for acct in accounts_all:
        if acct.material_id is None:
            continue
        per_customer.setdefault(int(acct.material_id), []).append(
            {
                "customer_id": acct.customer_id,
                "customer_name": acct.customer.name if acct.customer else "",
                "balance_kg": _round(toll_service.material_balance(session, acct.id)),
            }
        )
    reserved = reserved_open_kg(session)

    out: list[dict[str, Any]] = []
    for mat in session.scalars(select(Material).where(Material.is_active.is_(True)).order_by(Material.name)).all():
        bal = balances.get(mat.id, {})
        owners_rows = [row for row in per_customer.get(mat.id, []) if abs(row["balance_kg"]) > 0.0001]
        trust_total = _round(sum(row["balance_kg"] for row in per_customer.get(mat.id, [])))
        out.append(
            {
                "material_id": mat.id,
                "code": mat.code,
                "name": mat.name,
                "spec": getattr(mat, "spec", None),
                "unit": mat.unit,
                "category_name": mat.category.name_ar if getattr(mat, "category", None) else "",
                "plant_stock_kg": _round(stock.get(mat.id, 0.0)),
                "min_stock_kg": _round(mat.min_stock_kg),
                "avg_cost_per_kg": _round(mat.avg_cost_per_kg, 4),
                "is_oil_liquid": bool(mat.is_oil_liquid),
                "is_manual_micro": bool(mat.is_manual_micro),
                "storage_location": mat.storage_location,
                "customer_balance_kg": _round(bal.get("balance_kg", 0.0)) if customer_id else None,
                "customer_account_id": bal.get("account_id"),
                "held_by_customers": owners.get(mat.id, []),
                # ملكية صريحة: ما يملكه المصنع، وما يملكه العملاء أمانة، وما هو محجوز على أوامر مفتوحة
                "customer_balances": sorted(owners_rows, key=lambda row: -row["balance_kg"]),
                "trust_total_kg": trust_total,
                "open_orders_kg": _round(reserved.get(int(mat.id), 0.0)),
                "is_low_stock": bool(
                    float(mat.min_stock_kg or 0.0) > float(stock.get(mat.id, 0.0))
                ),
            }
        )
    return out


def reserved_open_kg(session: Session) -> dict[int, float]:
    """الكمية المحجوزة على أوامر المصنع المفتوحة، لكل خامة (المتبقي فقط)."""
    out: dict[int, float] = {}
    orders = session.scalars(
        select(WorkOrder).where(WorkOrder.status.notin_(("COMPLETED", "CANCELLED")))
    ).all()
    for order in orders:
        recipe = session.get(Recipe, order.recipe_id)
        if recipe is None:
            continue
        remaining = max(0.0, float(order.total_required_kg or 0.0) - float(order.actual_produced_kg or 0.0))
        batch = float(order.batch_size_kg or 0.0)
        if remaining <= 0 or batch <= 0:
            continue
        factor = remaining / batch
        version = session.get(RecipeVersion, order.recipe_version_id)
        items = version.items if version is not None else []
        for item in items:
            if item.material_id is None:
                continue
            per_batch = float(
                item.target_qty_per_batch_kg or 0.0
            ) or float(item.percentage or 0.0) * float(batch) / 100.0
            out[int(item.material_id)] = out.get(int(item.material_id), 0.0) + per_batch * factor
    return out


# --------------------------------------------------------------------------- #
# التغطية — الجواب على السؤال قبل الإصدار
# --------------------------------------------------------------------------- #
def coverage(
    session: Session,
    *,
    scope: str,
    qty_kg: float,
    policy: Optional[str] = None,
    recipe_id: Optional[int] = None,
    customer_recipe_id: Optional[int] = None,
    customer_id: Optional[int] = None,
    batch_size_kg: Optional[float] = None,
) -> dict[str, Any]:
    """يحسب لكل سطر: المطلوب / المتاح عند المصدر / العجز / من يغطي، وحكم نهائي.

    ``verdict``: ``OK`` (الكل مغطى) · ``SHORTFALL`` (نقص مغطى بقرار صريح) ·
    ``BLOCKED`` (نقص لا يجوز معه الإصدار).
    """
    scope = (scope or "PLANT").upper()
    qty = float(qty_kg or 0.0)
    if qty <= 0:
        raise ValueError("الكمية المطلوبة يجب أن تكون أكبر من صفر")

    lines: list[dict[str, Any]] = []
    if scope == "PLANT":
        policy = (policy or PLANT_CHECK_STOCK).upper()
        if policy not in PLANT_POLICIES:
            raise ValueError("سياسة تغطية غير معروفة لأمر المصنع")
        rec = session.get(Recipe, int(recipe_id or 0))
        if rec is None:
            raise ValueError("التركيبة غير موجودة")
        ver = session.scalar(
            select(RecipeVersion).where(
                RecipeVersion.recipe_id == rec.id, RecipeVersion.version_no == rec.current_version_no
            )
        )
        if ver is None:
            raise ValueError("لا يوجد إصدار معتمد لهذه التركيبة")
        batch = float(batch_size_kg or ver.batch_size_kg or rec.default_batch_size_kg or 500.0)
        batches = qty / max(1e-9, batch)
        stock = plant_stock_map(session)
        for it in ver.items:
            need = _round(it.target_qty_per_batch_kg * batches)
            available = _round(stock.get(it.material_id, 0.0))
            shortfall = _round(max(0.0, need - available))
            lines.append(
                {
                    "material_id": it.material_id,
                    "material_code": it.material.code if it.material else "",
                    "material_name": it.material.name if it.material else "",
                    "dosing_type": it.dosing_type,
                    "required_kg": need,
                    "source": "PLANT",
                    "plant_stock_kg": available,
                    "customer_balance_kg": None,
                    "covered_kg": _round(min(need, available)),
                    "shortfall_kg": shortfall,
                    "after_kg": _round(max(0.0, available - need)),
                    "status": "OK" if shortfall <= 0.001 else "SHORTFALL",
                }
            )
        total_short = _round(sum(line["shortfall_kg"] for line in lines))
        verdict = "OK" if total_short <= 0.001 else (
            "SHORTFALL" if policy == PLANT_STOP_AT_STOCK_END else "BLOCKED"
        )
        source_label = "مخزون المصنع"
    elif scope == "TOLL":
        policy = (policy or TOLL_CUSTOMER_ONLY).upper()
        if policy not in TOLL_POLICIES:
            raise ValueError("سياسة تغطية غير معروفة لأمر التصنيع لدى الغير")
        stock = plant_stock_map(session)
        # المسار المعتمد: التركيبة القياسية (سجل واحد للجميع). ويبقى دعم النسخة القديمة
        # لأوامر سابقة حُفظت بتركيبة عميل يدوية قبل 2.0.0.
        std = session.get(Recipe, int(recipe_id)) if recipe_id else None
        if std is not None:
            if std.status != "APPROVED":
                raise ValueError("التركيبة غير معتمدة — اعتمدها من سجل التركيبات أولاً")
            ver = session.scalar(
                select(RecipeVersion).where(
                    RecipeVersion.recipe_id == std.id,
                    RecipeVersion.version_no == std.current_version_no,
                )
            )
            if ver is None:
                raise ValueError("لا يوجد إصدار معتمد لهذه التركيبة")
            batch = float(batch_size_kg or ver.batch_size_kg or std.default_batch_size_kg or 500.0)
            batches = qty / max(1e-9, batch)
            balances = customer_balance_map(session, int(customer_id)) if customer_id else {}
            for it in ver.items:
                mid = int(it.material_id) if it.material_id else None
                mat = it.material
                need = _round(float(it.target_qty_per_batch_kg or 0.0) * batches)
                acct_row = balances.get(mid) or {}
                trust = _round(acct_row.get("balance_kg", 0.0))
                plant_av = _round(stock.get(mid, 0.0)) if mid else 0.0
                from_trust = _round(min(need, max(0.0, trust)))
                deficit = _round(max(0.0, need - max(0.0, trust)))
                from_plant = _round(min(deficit, plant_av)) if policy == TOLL_PLANT_COVERS else 0.0
                remaining = _round(deficit - from_plant)
                lines.append(
                    {
                        "material_id": mid,
                        "customer_material_id": acct_row.get("account_id"),
                        "has_trust_account": acct_row.get("account_id") is not None,
                        "material_code": mat.code if mat else "",
                        "material_name": mat.name if mat else "",
                        "dosing_type": it.dosing_type,
                        "required_kg": need,
                        "source": "CUSTOMER",
                        "plant_stock_kg": plant_av,
                        "customer_balance_kg": trust,
                        "covered_kg": _round(from_trust + from_plant),
                        "covered_from_customer_kg": from_trust,
                        "covered_from_plant_kg": from_plant,
                        "shortfall_kg": remaining,
                        "after_kg": _round(max(0.0, trust - need)),
                        "status": "OK" if remaining <= 0.001 else "SHORTFALL",
                    }
                )
            total_short = _round(sum(line["shortfall_kg"] for line in lines))
            verdict = "OK" if total_short <= 0.001 else (
                "SHORTFALL" if policy == TOLL_PLANT_COVERS else "BLOCKED"
            )
            source_label = "أمانة العميل" + (
                " + مخزون المصنع عند العجز" if policy == TOLL_PLANT_COVERS else ""
            )
            return {
                "scope": scope,
                "policy": policy,
                "policy_label": POLICY_LABELS_AR.get(policy, policy),
                "qty_kg": _round(qty),
                "batch_size_kg": _round(batch),
                "batches": round(batches, 3),
                "recipe_code": std.code,
                "recipe_name": std.name,
                "recipe_version_no": ver.version_no,
                "source_label": source_label,
                "lines": lines,
                "totals": {
                    "required_kg": _round(sum(line["required_kg"] for line in lines)),
                    "covered_kg": _round(sum(line["covered_kg"] for line in lines)),
                    "shortfall_kg": total_short,
                    "lines_total": len(lines),
                    "lines_short": sum(1 for line in lines if line["status"] != "OK"),
                },
                "verdict": verdict,
            }
        rec = session.get(CustomerRecipe, int(customer_recipe_id or 0))
        if rec is None:
            raise ValueError("اختر تركيبة من سجل التركيبات القياسية المعتمدة")
        if customer_id and int(customer_id) != int(rec.customer_id):
            raise ValueError("التركيبة المختارة لا تنتمي لهذا العميل")
        batch = float(batch_size_kg or rec.batch_size_kg or 1000.0)
        batches = qty / max(1e-9, batch)
        for it in rec.items:
            acct = it.material
            mid = int(acct.material_id) if acct and acct.material_id else None
            mat = session.get(Material, mid) if mid else None
            need = _round(it.qty_per_batch_kg * batches)
            trust = _round(toll_service.material_balance(session, it.customer_material_id))
            plant_av = _round(stock.get(mid, 0.0)) if mid else 0.0
            from_trust = _round(min(need, max(0.0, trust)))
            deficit = _round(max(0.0, need - max(0.0, trust)))
            from_plant = _round(min(deficit, plant_av)) if policy == TOLL_PLANT_COVERS else 0.0
            remaining = _round(deficit - from_plant)
            lines.append(
                {
                    "material_id": mid,
                    "customer_material_id": it.customer_material_id,
                    "material_code": mat.code if mat else (acct.code if acct else ""),
                    "material_name": mat.name if mat else (acct.name if acct else ""),
                    "dosing_type": "AUTO_HOPPER",
                    "required_kg": need,
                    "source": "CUSTOMER",
                    "plant_stock_kg": plant_av,
                    "customer_balance_kg": trust,
                    "covered_kg": _round(from_trust + from_plant),
                    "covered_from_customer_kg": from_trust,
                    "covered_from_plant_kg": from_plant,
                    "shortfall_kg": remaining,
                    "after_kg": _round(max(0.0, trust - need)),
                    "status": "OK" if remaining <= 0.001 else "SHORTFALL",
                }
            )
        total_short = _round(sum(line["shortfall_kg"] for line in lines))
        verdict = "OK" if total_short <= 0.001 else (
            "SHORTFALL" if policy == TOLL_PLANT_COVERS else "BLOCKED"
        )
        source_label = "أمانة العميل" + (" + مخزون المصنع عند العجز" if policy == TOLL_PLANT_COVERS else "")
    else:
        raise ValueError("نطاق أمر الشغل غير معروف — للمصنع أم لدى الغير؟")

    return {
        "scope": scope,
        "policy": policy,
        "policy_label": POLICY_LABELS_AR.get(policy, policy),
        "qty_kg": _round(qty),
        "batch_size_kg": _round(batch),
        "batches": round(batches, 3),
        "source_label": source_label,
        "lines": lines,
        "totals": {
            "required_kg": _round(sum(line["required_kg"] for line in lines)),
            "covered_kg": _round(sum(line["covered_kg"] for line in lines)),
            "shortfall_kg": _round(sum(line["shortfall_kg"] for line in lines)),
            "lines_total": len(lines),
            "lines_short": sum(1 for line in lines if line["status"] != "OK"),
        },
        "verdict": verdict,
    }


# --------------------------------------------------------------------------- #
# تتبّع أي خامة — من الاستلام إلى الباتشة أو إلى العميل
# --------------------------------------------------------------------------- #
def trace_material(
    session: Session, material_id: int, customer_id: Optional[int] = None, limit: int = 120,
    offset: int = 0, date_from=None, date_to=None, owner: Optional[str] = None,
) -> dict[str, Any]:
    """A single chronological register. Filter before paginating, not within the latest 120 events."""
    mat = session.get(Material, material_id)
    if mat is None:
        raise ValueError("الخامة غير موجودة")
    t, r, i, cm = InventoryTransaction, CustomerMaterialReceipt, CustomerMaterialIssue, CustomerMaterial
    plant = select(t.id.label("id"), literal("PLANT").label("owner"), literal("مخزون المصنع").label("owner_name"),
                   t.created_at.label("at"), t.txn_type.label("kind"), t.txn_number.label("ref"),
                   t.qty_change_kg.label("qty_kg"), t.balance_after_kg.label("balance_kg"), t.performed_by.label("by"),
                   t.reason.label("note"), t.reference_id.label("reference_id"), t.is_reversed.label("is_reversed"),
                   t.reversal_of_id.label("reversal_of_id")).where(t.material_id == material_id, t.is_simulated.is_(False))
    receipts = select(r.id, literal("CUSTOMER"), Customer.name, r.received_at, literal("CUSTOMER_RECEIPT"),
                      r.receipt_number, r.qty_kg, literal(None), r.created_by, func.coalesce(r.note, r.vehicle_number),
                      r.id, literal(False), literal(None)).select_from(r).join(cm).join(Customer).where(cm.material_id == material_id)
    issues = select(i.id, literal("CUSTOMER"), Customer.name, i.issued_at, literal("CUSTOMER_ISSUE"), i.batch_ref,
                    -i.qty_actual_kg, literal(None), i.created_by, literal("صرف على أمر تصنيع لدى الغير"),
                    i.toll_work_order_id, literal(False), literal(None)).select_from(i).join(cm).join(Customer).where(cm.material_id == material_id)
    if customer_id is not None:
        receipts = receipts.where(cm.customer_id == customer_id)
        issues = issues.where(cm.customer_id == customer_id)
    events = union_all(plant, receipts, issues).subquery()
    stmt = select(events)
    if owner:
        stmt = stmt.where(events.c.owner == owner)
    if date_from:
        stmt = stmt.where(func.date(events.c.at) >= str(date_from))
    if date_to:
        stmt = stmt.where(func.date(events.c.at) <= str(date_to))
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    movements = []
    for entry in session.execute(stmt.order_by(events.c.at.desc(), events.c.owner, events.c.kind, events.c.id.desc())
                                 .offset(offset).limit(limit)).mappings():
        m = dict(entry)
        m.update(at=m["at"].strftime("%Y-%m-%d %H:%M:%S"), qty_kg=_round(m["qty_kg"]),
                 row_key=f"{m['owner']}:{m['kind']}:{m['id']}")
        movements.append(m)
    account_ids = select(cm.id).where(cm.material_id == material_id)
    if customer_id is not None:
        account_ids = account_ids.where(cm.customer_id == customer_id)
    trust_total = sum(toll_service.material_balance(session, aid) for aid in session.scalars(account_ids))
    stock = plant_stock_map(session)
    return {
        "material": {
            "id": mat.id,
            "code": mat.code,
            "name": mat.name,
            "unit": mat.unit,
            "spec": getattr(mat, "spec", None),
            "plant_stock_kg": _round(stock.get(mat.id, 0.0)),
            "customer_balance_kg": _round(trust_total),
        },
        "movements": movements,
        "counts": {"total": total, "shown": len(movements)},
    }


def resolve_recipe_scope(
    session: Session, scope: str, recipe_id: int, customer_id: Optional[int] = None
) -> dict[str, Any]:
    """يتأكد أن التركيبة تنتمي للنطاق المطلوب وللعميل المطلوب — قبل أي إنشاء."""
    if scope == "PLANT":
        rec = session.get(Recipe, recipe_id)
        if rec is None:
            raise ValueError("التركيبة غير موجودة")
        if rec.status != "APPROVED":
            raise ValueError("التركيبة غير معتمدة — اعتمدها أولاً ثم أصدر الأمر")
        return {"scope": "PLANT", "recipe": rec}
    std = session.get(Recipe, recipe_id)
    if std is not None:
        # 2.0.0: التركيبة القياسية هي المصدر الوحيد — تُستخدم لأوامر المصنع ولأوامر الغير
        if std.status != "APPROVED":
            raise ValueError("التركيبة غير معتمدة — اعتمدها من سجل التركيبات أولاً")
        return {"scope": "TOLL", "recipe": std, "standard": True}
    rec = session.get(CustomerRecipe, recipe_id)
    if rec is None:
        raise ValueError("التركيبة غير موجودة في سجل التركيبات القياسية")
    if customer_id and int(customer_id) != int(rec.customer_id):
        raise ValueError("التركيبة المختارة لا تنتمي للعميل المختار")
    if not rec.is_active:
        raise ValueError("التركيبة موقوفة")
    return {"scope": "TOLL", "recipe": rec, "standard": False}


def plant_orders_open_for(session: Session, customer_id: int) -> int:
    """عدد أوامر المصنع المفتوحة لعميل — يُعرض تحذيراً عند تكرار أمر بنفس التركيبة."""
    return int(
        session.scalar(
            select(func.count(WorkOrder.id)).where(
                WorkOrder.customer_id == customer_id,
                WorkOrder.status.notin_(("COMPLETED", "CANCELLED")),
            )
        )
        or 0
    )
