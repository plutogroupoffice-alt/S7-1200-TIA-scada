"""Toll manufacturing — the customer brings the raw material, we sell the work.

Design rule #1 (learned the hard way): **there is only one material master**.

Soya is soya. It lives in ``materials`` once, with one code, one stock balance and one
cost. What toll manufacturing adds is *ownership of a balance*: the same material can be
held as the mill's own stock **and** as a trust balance for a toll customer. A
``CustomerMaterial`` row is therefore not a new material at all — it is an
"account/ownership" record that points at a plant material and says "these kilograms
belong to this customer". Receipts, issues and balances hang off that account.

Rule #2: **shortage is a business decision, not an error.**

When a customer's trust balance cannot cover his order, the mill chooses — per order —
either to stop, or to feed the line from the plant's own stock. In the second case the
drawn kilograms leave the plant warehouse, are recorded as a ``TollMaterialSupply`` and
are invoiced to the customer as **material**, separately from the manufacturing fee. His
trust balance is allowed to go negative: a negative balance is precisely "the customer
owes us soya".

Rule #3: the fee is a property of the **recipe** (per tonne), not of the operator's mood.
"""

from __future__ import annotations

import base64
import binascii
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada import config
from pluto_scada.db.models import (
    Customer,
    CustomerFinishedDelivery,
    CustomerFinishedGoods,
    CustomerMaterial,
    CustomerMaterialIssue,
    CustomerMaterialReceipt,
    CustomerRecipe,
    CustomerRecipeItem,
    InventoryTransaction,
    Material,
    RawMaterialStock,
    Recipe,
    RecipeVersion,
    TollCollection,
    TollFeeInvoice,
    TollFeePayment,
    TollMaterialSupply,
    TollWorkOrder,
)
from pluto_scada.services import ledger_service as ledger
from pluto_scada.services import money as money_utils
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.timeutil import local_now, local_today

FEE_REVENUE = "4020"  # إيراد تصنيع لدى الغير
MATERIAL_SALES = "4030"  # بيع خامات (خامة المصنع المسحوبة على عميل التصنيع)
ATTACH_DIR = Path(config.DATA_DIR) / "toll_attachments"

SHORTFALL_STOP = "STOP"
SHORTFALL_PLANT = "PLANT_SUPPLY"


# --------------------------------------------------------------------------- #
# Small guards
# --------------------------------------------------------------------------- #
def _ensure_toll_accounts(session: Session) -> None:
    from pluto_scada.db.models import Account

    for code, name_ar, name_en in (
        (FEE_REVENUE, "إيراد تصنيع لدى الغير", "Toll manufacturing revenue"),
        (MATERIAL_SALES, "بيع خامات لعميل تصنيع", "Raw material sold to toll customer"),
    ):
        if session.scalar(select(Account).where(Account.code == code)) is None:
            session.add(Account(code=code, name_ar=name_ar, name_en=name_en, account_type="REVENUE"))
    session.flush()


def _customer(session: Session, customer_id: int) -> Customer:
    cust = session.get(Customer, customer_id)
    if cust is None:
        raise ValueError("العميل غير موجود")
    return cust


def _material(session: Session, material_id: int) -> Material:
    mat = session.get(Material, material_id)
    if mat is None:
        raise ValueError("الخامة غير موجودة في جدول خامات المصنع")
    return mat


def _plant_stock(session: Session, material: Material) -> RawMaterialStock:
    loc = material.storage_location or "مخزن الخامات الرئيسي"
    stk = session.scalar(
        select(RawMaterialStock).where(
            RawMaterialStock.material_id == material.id,
            RawMaterialStock.warehouse_location == loc,
            RawMaterialStock.is_simulated.is_(False),
        )
    )
    if stk is None:
        stk = RawMaterialStock(
            material_id=material.id,
            warehouse_location=loc,
            current_qty_kg=0.0,
            avg_cost_per_kg=float(material.avg_cost_per_kg or 0.0),
        )
        session.add(stk)
        session.flush()
    return stk


# --------------------------------------------------------------------------- #
# Ownership accounts: (customer, plant material) → trust balance
# --------------------------------------------------------------------------- #
def account_for(
    session: Session, *, customer_id: int, material_id: int, create: bool = False, username: str = "system"
) -> Optional[CustomerMaterial]:
    acct = session.scalar(
        select(CustomerMaterial).where(
            CustomerMaterial.customer_id == customer_id,
            CustomerMaterial.material_id == material_id,
        )
    )
    if acct is not None or not create:
        return acct
    mat = _material(session, material_id)
    _customer(session, customer_id)
    acct = CustomerMaterial(
        customer_id=customer_id,
        material_id=mat.id,
        code=next_serial_code(session, CustomerMaterial, "code", "TA", width=4),
        name=mat.name,
        spec=None,
        unit=mat.unit or "KG",
        created_by=username,
    )
    session.add(acct)
    session.flush()
    customer = session.get(Customer, customer_id)
    if customer is not None and customer.customer_type == "RETAIL":
        customer.customer_type = "TOLL"
    log_audit(
        session,
        username=username,
        user_role="",
        action="OPEN_TOLL_MATERIAL_ACCOUNT",
        entity_type="CustomerMaterial",
        entity_id=acct.code,
        new_value={"customer": customer.name if customer else customer_id, "material": mat.name},
    )
    return acct


def material_balance(session: Session, account_id: int, until: Optional[str] = None) -> float:
    received_q = select(func.coalesce(func.sum(CustomerMaterialReceipt.qty_kg), 0.0)).where(
        CustomerMaterialReceipt.customer_material_id == account_id
    )
    if until:
        received_q = received_q.where(func.date(CustomerMaterialReceipt.received_at) <= until)
    received = float(session.scalar(received_q) or 0.0)
    issued_q = select(func.coalesce(func.sum(CustomerMaterialIssue.qty_actual_kg), 0.0)).where(
        CustomerMaterialIssue.customer_material_id == account_id
    )
    if until:
        issued_q = issued_q.where(func.date(CustomerMaterialIssue.issued_at) <= until)
    issued = float(session.scalar(issued_q) or 0.0)
    return round(received - issued, 3)


def balances(session: Session, customer_id: Optional[int] = None) -> list[dict[str, Any]]:
    stmt = select(CustomerMaterial).where(CustomerMaterial.material_id.isnot(None))
    if customer_id:
        stmt = stmt.where(CustomerMaterial.customer_id == customer_id)
    rows = session.scalars(stmt.order_by(CustomerMaterial.customer_id, CustomerMaterial.code)).all()
    out = []
    for acct in rows:
        mat = session.get(Material, acct.material_id)
        bal = material_balance(session, acct.id)
        received = float(
            session.scalar(
                select(func.coalesce(func.sum(CustomerMaterialReceipt.qty_kg), 0.0)).where(
                    CustomerMaterialReceipt.customer_material_id == acct.id
                )
            )
            or 0.0
        )
        supplied = float(
            session.scalar(
                select(func.coalesce(func.sum(TollMaterialSupply.qty_kg), 0.0)).where(
                    TollMaterialSupply.customer_material_id == acct.id
                )
            )
            or 0.0
        )
        out.append(
            {
                "id": acct.id,
                "customer_id": acct.customer_id,
                "customer_name": acct.customer.name if acct.customer else "",
                "material_id": acct.material_id,
                "code": acct.code,
                "material_code": mat.code if mat else "",
                "name": mat.name if mat else acct.name,
                "spec": (mat.spec if hasattr(mat, "spec") else None) or acct.spec,
                "unit": acct.unit,
                "received_kg": round(received, 3),
                "issued_kg": round(received - bal, 3),
                "balance_kg": bal,
                "plant_supplied_kg": round(supplied, 3),
                "plant_stock_kg": round(float(_plant_stock(session, mat).current_qty_kg), 3) if mat else 0.0,
            }
        )
    return out


# --------------------------------------------------------------------------- #
# Recipes (fee lives here)
# --------------------------------------------------------------------------- #
def create_recipe(
    session: Session,
    *,
    customer_id: int,
    name: str,
    batch_size_kg: float,
    items: Iterable[dict[str, Any]],
    fee_per_ton: float = 0.0,
    note: Optional[str] = None,
    username: str = "system",
) -> CustomerRecipe:
    _customer(session, customer_id)
    name = (name or "").strip()
    if not name:
        raise ValueError("اسم تركيبة العميل مطلوب")
    if float(batch_size_kg) <= 0:
        raise ValueError("حجم الباتشة يجب أن يكون أكبر من صفر")
    rows = list(items)
    if not rows:
        raise ValueError("أضف مكوّناً واحداً على الأقل من خامات المصنع")

    total = 0.0
    for it in rows:
        mat = _material(session, int(it["material_id"]))
        qty = float(it["qty_per_batch_kg"])
        if qty <= 0:
            raise ValueError(f"كمية الخامة {mat.name} في التركيبة يجب أن تكون أكبر من صفر")
        total += qty
    if total > float(batch_size_kg) + 0.001:
        raise ValueError(
            f"مجموع مكوّنات التركيبة ({total:g} كجم) أكبر من حجم الباتشة ({float(batch_size_kg):g} كجم)"
        )

    recipe = CustomerRecipe(
        customer_id=customer_id,
        code=next_serial_code(session, CustomerRecipe, "code", "TR", width=4),
        name=name,
        batch_size_kg=float(batch_size_kg),
        fee_per_ton=max(0.0, float(fee_per_ton or 0.0)),
        note=note,
        created_by=username,
    )
    session.add(recipe)
    session.flush()
    for it in rows:
        acct = account_for(
            session, customer_id=customer_id, material_id=int(it["material_id"]), create=True, username=username
        )
        session.add(
            CustomerRecipeItem(
                customer_recipe_id=recipe.id,
                customer_material_id=acct.id,
                qty_per_batch_kg=float(it["qty_per_batch_kg"]),
            )
        )
    session.flush()
    log_audit(
        session,
        username=username,
        user_role="",
        action="CREATE_TOLL_RECIPE",
        entity_type="CustomerRecipe",
        entity_id=recipe.code,
        new_value={"fee_per_ton": recipe.fee_per_ton, "items": len(rows)},
    )
    return recipe


# --------------------------------------------------------------------------- #
# Receipts
# --------------------------------------------------------------------------- #
def receive(
    session: Session,
    *,
    customer_id: int,
    material_id: int,
    qty_kg: float,
    received_at: Optional[str] = None,
    vehicle_number: Optional[str] = None,
    driver_name: Optional[str] = None,
    note: Optional[str] = None,
    gross_weight_kg: Optional[float] = None,
    tare_weight_kg: Optional[float] = None,
    unit_price_per_kg: Optional[float] = None,
    username: str = "system",
) -> CustomerMaterialReceipt:
    acct = account_for(session, customer_id=customer_id, material_id=material_id, create=True, username=username)
    qty = float(qty_kg)
    if qty <= 0:
        raise ValueError("كمية الاستلام يجب أن تكون أكبر من صفر")
    when = local_now()
    if received_at:
        try:
            when = datetime.strptime(received_at[:10], "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("تاريخ الاستلام غير صحيح") from exc
    rcpt = CustomerMaterialReceipt(
        receipt_number=next_serial_code(
            session, CustomerMaterialReceipt, "receipt_number", "TMR", width=5, with_year=True
        ),
        customer_material_id=acct.id,
        qty_kg=round(qty, 3),
        received_at=when,
        vehicle_number=vehicle_number,
        driver_name=driver_name,
        gross_weight_kg=gross_weight_kg,
        tare_weight_kg=tare_weight_kg,
        unit_price_per_kg=unit_price_per_kg if unit_price_per_kg not in (None, "") else None,
        note=note,
        created_by=username,
    )
    session.add(rcpt)
    session.flush()
    log_audit(
        session,
        username=username,
        user_role="",
        action="RECEIVE_TOLL_MATERIAL",
        entity_type="CustomerMaterialReceipt",
        entity_id=rcpt.receipt_number,
        new_value={
            "customer": acct.customer.name if acct.customer else acct.customer_id,
            "material": acct.name,
            "qty_kg": rcpt.qty_kg,
            "balance_after": material_balance(session, acct.id),
        },
    )
    return rcpt


# --------------------------------------------------------------------------- #
# Work orders
# --------------------------------------------------------------------------- #
def _requirement(session: Session, recipe: CustomerRecipe, qty_kg: float) -> list[dict[str, Any]]:
    batches = float(qty_kg) / max(1e-9, float(recipe.batch_size_kg))
    out = []
    for item in recipe.items:
        acct = session.get(CustomerMaterial, item.customer_material_id)
        if acct is None:
            continue
        need = round(float(item.qty_per_batch_kg) * batches, 3)
        out.append(
            {
                "account_id": acct.id,
                "material_id": acct.material_id,
                "name": acct.name,
                "theoretical_kg": need,
                "balance_kg": material_balance(session, acct.id),
            }
        )
    return out


def snapshot_standard_recipe(
    session: Session,
    *,
    customer_id: int,
    recipe_id: int,
    username: str = "system",
) -> CustomerRecipe:
    """ينسخ إصدار التركيبة القياسية المعتمدة إلى نسخة مرجعية مربوطة بالعميل.

    لماذا نسخة وليس ربطاً مباشراً؟ لأن أمر الشغل يجب أن يبقى قابلاً للتفسير بعد أن تتغير
    التركيبة القياسية غداً: النسب التي أُنتج بها الأمر لا تُعاد كتابتها أبداً. النسخة تُنشأ
    تلقائياً — المستخدم لا يدخل تركيبة عميل ولا يراها ككتالوج، والكتالوج الوحيد للتركيبات
    هو «سجل التركيبات القياسية المعتمدة».
    """
    rec = session.get(Recipe, int(recipe_id))
    if rec is None:
        raise ValueError("التركيبة غير موجودة في سجل التركيبات القياسية")
    if rec.status != "APPROVED":
        raise ValueError("التركيبة غير معتمدة — اعتمدها من سجل التركيبات أولاً")
    ver = session.scalar(
        select(RecipeVersion).where(
            RecipeVersion.recipe_id == rec.id, RecipeVersion.version_no == rec.current_version_no
        )
    )
    if ver is None:
        raise ValueError("لا يوجد إصدار معتمد لهذه التركيبة")
    _customer(session, customer_id)

    snap = CustomerRecipe(
        customer_id=customer_id,
        code=next_serial_code(session, CustomerRecipe, "code", "TR", width=4),
        name=f"{rec.name} — {rec.code} إصدار {ver.version_no}",
        batch_size_kg=round(float(ver.batch_size_kg or rec.default_batch_size_kg or 1000.0), 3),
        fee_per_ton=0.0,
        note=f"نسخة مرجعية تلقائية من التركيبة القياسية {rec.code} إصدار {ver.version_no}",
        is_active=True,
        created_by=username,
    )
    try:
        snap.source_recipe_id = rec.id
        snap.source_version_no = ver.version_no
    except Exception:  # قاعدة قديمة لم يُشغَّل عليها الترحيل بعد
        pass
    session.add(snap)
    session.flush()

    for item in ver.items:
        if item.material_id is None:
            continue
        acct = account_for(session, customer_id=customer_id, material_id=int(item.material_id), create=True, username=username)
        if acct is None:
            continue
        qty = float(item.target_qty_per_batch_kg or 0.0) or (
            float(item.percentage or 0.0) * float(snap.batch_size_kg) / 100.0
        )
        session.add(
            CustomerRecipeItem(
                customer_recipe_id=snap.id,
                customer_material_id=acct.id,
                qty_per_batch_kg=round(qty, 4),
            )
        )
    session.flush()
    return snap


def last_fee_per_kg(session: Session, customer_id: int) -> Optional[float]:
    """آخر أجر تصنيع متعاقد عليه مع العميل — اقتراحاً في الشاشة، لا إلزاماً."""
    row = session.scalar(
        select(TollWorkOrder)
        .where(TollWorkOrder.customer_id == customer_id, TollWorkOrder.fee_per_kg > 0)
        .order_by(TollWorkOrder.id.desc())
    )
    return round(float(row.fee_per_kg), 4) if row is not None else None


def create_work_order(
    session: Session,
    *,
    customer_id: int,
    qty_required_kg: float,
    customer_recipe_id: Optional[int] = None,
    recipe_id: Optional[int] = None,
    qty: Optional[float] = None,
    fee_per_kg: Optional[float] = None,
    note: Optional[str] = None,
    username: str = "system",
    coverage_policy: str = SHORTFALL_STOP,
) -> TollWorkOrder:
    """أمر تصنيع لدى الغير من **التركيبة القياسية** (``recipe_id``) أو من نسخة قديمة محفوظة.

    المسار المعتمد بعد 2.0.0 هو ``recipe_id``: نأخذ إصدار التركيبة القياسية المعتمدة ونُثبّته
    نسخةً مرجعية على الأمر، فلا يوجد كتالوج تركيبات ثانٍ يُدخل يدوياً.
    """
    _customer(session, customer_id)
    if qty is not None and qty_required_kg in (None, 0):
        qty_required_kg = qty
    if recipe_id:
        recipe = snapshot_standard_recipe(
            session, customer_id=customer_id, recipe_id=int(recipe_id), username=username
        )
    else:
        recipe = session.get(CustomerRecipe, int(customer_recipe_id or 0))
        if recipe is None:
            raise ValueError("التركيبة غير موجودة — اختر تركيبة من سجل التركيبات القياسية")
        if int(recipe.customer_id) != int(customer_id):
            raise ValueError("التركيبة المختارة لا تنتمي لهذا العميل")
    qty = float(qty_required_kg or 0.0)
    if qty <= 0:
        raise ValueError("الكمية المطلوبة يجب أن تكون أكبر من صفر")

    # الأجر: ما يكتبه المستخدم على الأمر > ما دُفع لهذا العميل في آخر أمر > سعر النسخة القديمة
    if fee_per_kg not in (None, ""):
        per_kg = round(float(fee_per_kg), 4)
    elif float(recipe.fee_per_ton or 0.0) > 0:
        per_kg = round(float(recipe.fee_per_ton) / 1000.0, 4)
    else:
        per_kg = round(float(last_fee_per_kg(session, customer_id) or 0.0), 4)
    wo = TollWorkOrder(
        order_number=next_serial_code(session, TollWorkOrder, "order_number", "TWO", width=5, with_year=True),
        customer_id=customer_id,
        customer_recipe_id=recipe.id,
        qty_required_kg=round(qty, 3),
        fee_per_kg=per_kg,
        status="RELEASED",
        note=note,
        created_by=username,
    )
    # قرار التغطية يُحفظ على الأمر نفسه: لا يُترك لتقدير المشغّل لحظة الإنتاج
    try:
        wo.coverage_policy = (coverage_policy or SHORTFALL_STOP).upper()
    except Exception:
        pass
    session.add(wo)
    session.flush()
    log_audit(
        session,
        username=username,
        user_role="",
        action="CREATE_TOLL_WORK_ORDER",
        entity_type="TollWorkOrder",
        entity_id=wo.order_number,
        new_value={"customer_id": customer_id, "qty_kg": wo.qty_required_kg, "fee_per_kg": per_kg},
    )
    return wo


def _draw_plant_stock(
    session: Session, *, material: Material, qty_kg: float, reference: str, username: str
) -> tuple[InventoryTransaction, float]:
    """Take kilograms out of the plant's own warehouse for a toll customer."""
    stk = _plant_stock(session, material)
    available = float(stk.current_qty_kg or 0.0)
    if qty_kg > available + 0.001:
        raise ValueError(
            f"مخزون المصنع من {material.name} لا يكفي: متاح {available:,.3f} كجم والمطلوب {qty_kg:,.3f} كجم"
        )
    unit_cost = float(stk.avg_cost_per_kg or material.avg_cost_per_kg or 0.0)
    new_bal = round(available - qty_kg, 3)
    stk.current_qty_kg = new_bal
    txn = InventoryTransaction(
        txn_number=f"TLS-{uuid.uuid4().hex[:10].upper()}",
        txn_type="TOLL_SUPPLY",
        material_id=material.id,
        warehouse_location=material.storage_location or "مخزن الخامات الرئيسي",
        qty_change_kg=-round(qty_kg, 3),
        balance_after_kg=new_bal,
        unit_cost_per_kg=unit_cost,
        total_value=-round(qty_kg * unit_cost, 2),
        reference_type="TOLL",
        reference_id=None,
        performed_by=username,
        reason=f"تغطية عجز خامة عميل تصنيع — {reference}",
    )
    session.add(txn)
    session.flush()
    try:
        from pluto_scada.services.lot_service import consume_lots_fefo

        consume_lots_fefo(
            session,
            material_id=material.id,
            qty_kg=qty_kg,
            warehouse_location=material.storage_location or "مخزن الخامات الرئيسي",
        )
    except Exception:  # اللوطات اختيارية — لا تُفشل عملية تشغيل حقيقية بسببها
        pass
    return txn, unit_cost


def produce(
    session: Session,
    *,
    work_order_id: int,
    produced_kg: Optional[float] = None,
    actual_items: Optional[Iterable[dict[str, Any]]] = None,
    shortfall_policy: Optional[str] = None,
    plant_price_per_kg: Optional[float] = None,
    plant_supply_tax_rate: float = 0.0,
    batch_ref: Optional[str] = None,
    username: str = "system",
) -> dict[str, Any]:
    """Record production. ``actual_items`` are ``{material_id, qty_kg}`` of the **plant master**.

    If the customer's trust balance cannot cover what the line actually consumed, the
    order-level ``shortfall_policy`` decides: stop (default) or feed from plant stock and
    invoice the difference to the customer as material.
    """
    wo = session.get(TollWorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر شغل العميل غير موجود")
    if wo.status == "CANCELLED":
        raise ValueError("أمر الشغل ملغى")
    if wo.status in ("PRODUCED", "CLOSED") and not actual_items:
        raise ValueError("أمر الشغل مُنتَج بالفعل — سجّل استهلاكاً فعلياً أو أنشئ أمراً جديداً")

    theory = {r["material_id"]: r for r in _requirement(session, wo.recipe, float(wo.qty_required_kg))}
    used: dict[int, float] = {}
    if actual_items:
        for it in actual_items:
            mid = int(it["material_id"])
            used[mid] = round(float(it["qty_kg"]), 3)
    else:
        used = {mid: r["theoretical_kg"] for mid, r in theory.items()}

    # الأولوية: ما يمرّره الطلب > القرار المحفوظ على أمر الشغل > التوقف الآمن.
    # الشاشة تحفظ القرار بمفردات واضحة (CUSTOMER_ONLY / PLANT_COVERS) ويُترجم هنا
    # إلى مفردات خدمة التصنيع (STOP / PLANT_SUPPLY) حتى لا يتكرر نفس المعنى بمصطلحين.
    policy = (shortfall_policy or getattr(wo, "coverage_policy", None) or SHORTFALL_STOP).upper()
    policy = {"CUSTOMER_ONLY": SHORTFALL_STOP, "PLANT_COVERS": SHORTFALL_PLANT}.get(policy, policy)
    if policy not in (SHORTFALL_STOP, SHORTFALL_PLANT):
        raise ValueError("سياسة العجز غير معروفة")

    supplies: list[TollMaterialSupply] = []
    for material_id, qty in used.items():
        mat = _material(session, material_id)
        acct = account_for(session, customer_id=wo.customer_id, material_id=material_id, create=False)
        if acct is None:
            raise ValueError(
                f"لا يوجد حساب أمانة للعميل على خامة {mat.name} — سجّل استلاماً له أولاً أو استخدم سياسة التغطية من المخزون"
            )
        available = material_balance(session, acct.id)
        deficit = round(max(0.0, qty - available), 3)
        if deficit > 0.001 and policy == SHORTFALL_STOP:
            raise ValueError(
                f"رصيد أمانة العميل من {mat.name} لا يكفي: متاح {available:,.3f} كجم والمطلوب {qty:,.3f} كجم "
                f"(عجز {deficit:,.3f} كجم). اختر تغطية العجز من مخزون المصنع، أو سجّل استلاماً جديداً."
            )
        # الأمانة المسجّلة هي ما خرج فعلاً من حساب العميل (قد يصبح سالباً = مستحق عليه)
        session.add(
            CustomerMaterialIssue(
                toll_work_order_id=wo.id,
                customer_material_id=acct.id,
                batch_ref=batch_ref,
                qty_theoretical_kg=theory.get(material_id, {}).get("theoretical_kg", 0.0),
                qty_actual_kg=qty,
                created_by=username,
            )
        )
        if deficit > 0.001:
            txn, plant_cost = _draw_plant_stock(
                session, material=mat, qty_kg=deficit, reference=wo.order_number, username=username
            )
            price = (
                round(float(plant_price_per_kg), 4)
                if plant_price_per_kg not in (None, "")
                else round(plant_cost, 4)
            )
            supplies.append(
                TollMaterialSupply(
                    toll_work_order_id=wo.id,
                    customer_material_id=acct.id,
                    material_id=mat.id,
                    qty_kg=deficit,
                    unit_price_per_kg=price,
                    total_value=money_utils.money(money_utils.mul(deficit, price)),
                    inventory_txn_id=txn.id,
                    note=f"تغطية عجز أمر {wo.order_number}",
                    created_by=username,
                )
            )
    for s_ in supplies:
        session.add(s_)
    session.flush()

    wo.qty_produced_kg = round(float(produced_kg if produced_kg is not None else wo.qty_required_kg), 3)
    wo.status = "PRODUCED"
    wo.produced_at = local_now()
    session.flush()
    # 2.0.0 — مالك المنتج التام: إنتاج الغير أمانة عميل، لا يزيد مخزون المصنع أبداً.
    finished = register_finished_output(session, wo=wo, produced_kg=wo.qty_produced_kg, username=username)

    # 2.1.0 — لا فاتورة تلقائية لكل خامة/باتشة. الخامات المورَّدة من المصنع تُقيَّد هنا بسعرها
    # الوقتـي وتظل «غير مفوترة» (invoice_id = None) حتى تُجمَّع في فاتورة واحدة بيد المستخدم
    # (invoice_material_supplies). كلمة «فاتورة» تبقى لفاتورة المبيعات وللفاتورة المجمّعة فقط.
    unbilled_value = money_utils.money(sum(float(s_.total_value) for s_ in supplies))

    log_audit(
        session,
        username=username,
        user_role="",
        action="PRODUCE_TOLL_WORK_ORDER",
        entity_type="TollWorkOrder",
        entity_id=wo.order_number,
        new_value={
            "produced_kg": wo.qty_produced_kg,
            "policy": policy,
            "plant_supplied_kg": round(sum(float(s_.qty_kg) for s_ in supplies), 3),
            "unbilled_material_value": unbilled_value,
        },
    )
    return {
        "order_number": wo.order_number,
        "produced_kg": wo.qty_produced_kg,
        "status": wo.status,
        "output_owner": "CUSTOMER",
        "output_owner_ar": "أمانة العميل — منتج تام لا يخص المصنع",
        "finished_goods_id": finished.id,
        "finished_goods_remaining_kg": finished.qty_remaining_kg,
        "shortfall_policy": policy,
        "plant_supplied_kg": round(sum(float(s_.qty_kg) for s_ in supplies), 3),
        "plant_supply_value": unbilled_value,
        "unbilled_material_value": unbilled_value,
        "material_invoice": None,
        "billing_note_ar": (
            "الخامات المورَّدة من المصنع قُيِّدت بسعرها ولم تُفوتر تلقائياً — تُجمَّع في فاتورة واحدة "
            "من كشف الخامة عند الحاجة."
        ),
    }


# --------------------------------------------------------------------------- #
# Material billing (2.1.0) — فاتورة واحدة عند الحاجة، لا فاتورة لكل خامة/باتشة
# --------------------------------------------------------------------------- #
def unbilled_supplies(
    session: Session,
    *,
    customer_id: int,
    material_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> list[dict[str, Any]]:
    stmt = (
        select(TollMaterialSupply, TollWorkOrder)
        .join(TollWorkOrder, TollWorkOrder.id == TollMaterialSupply.toll_work_order_id)
        .where(
            TollWorkOrder.customer_id == customer_id,
            TollMaterialSupply.invoice_id.is_(None),
        )
    )
    if material_id:
        stmt = stmt.where(TollMaterialSupply.material_id == material_id)
    if date_from:
        stmt = stmt.where(func.date(TollMaterialSupply.supplied_at) >= date_from)
    if date_to:
        stmt = stmt.where(func.date(TollMaterialSupply.supplied_at) <= date_to)
    rows = session.execute(stmt.order_by(TollMaterialSupply.supplied_at)).all()
    out = []
    for sup, wo in rows:
        mat = session.get(Material, sup.material_id)
        out.append(
            {
                "id": sup.id,
                "order_number": wo.order_number,
                "material_id": sup.material_id,
                "material": mat.name if mat else "",
                "code": mat.code if mat else "",
                "qty_kg": round(float(sup.qty_kg), 3),
                "unit_price_per_kg": round(float(sup.unit_price_per_kg), 4),
                "total_value": money_utils.money(sup.total_value),
                "supplied_at": sup.supplied_at.strftime("%Y-%m-%d %H:%M"),
            }
        )
    return out


def invoice_material_supplies(
    session: Session,
    *,
    customer_id: int,
    material_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    tax_rate: float = 0.0,
    username: str = "system",
) -> dict[str, Any]:
    """تُجمِّع كل خامة مورَّدة من المصنع وغير مفوترة في **فاتورة واحدة** للعميل.

    لا تُنشأ أي فاتورة تلقائياً عند الإنتاج: المستخدم يقرر متى وعلى أي فترة.
    """
    rows = unbilled_supplies(
        session, customer_id=customer_id, material_id=material_id, date_from=date_from, date_to=date_to
    )
    if not rows:
        raise ValueError("لا توجد خامات مورَّدة من المصنع غير مفوترة في هذه الفترة")
    total_qty = round(sum(r["qty_kg"] for r in rows), 3)
    total_value = money_utils.money(sum(r["total_value"] for r in rows))
    per_material: dict[str, float] = {}
    for r in rows:
        per_material[f"{r['code']} {r['material']}"] = round(
            per_material.get(f"{r['code']} {r['material']}", 0.0) + r["qty_kg"], 3
        )
    period = f"{rows[0]['supplied_at'][:10]} ← {rows[-1]['supplied_at'][:10]}"
    inv = _create_invoice(
        session,
        customer_id=customer_id,
        work_order_id=None,
        qty_kg=total_qty,
        unit_price=0.0,
        subtotal_override=total_value,
        tax_rate=tax_rate,
        kind="MATERIAL",
        note=f"خامات من مخزون المصنع لأوامر تصنيع لدى الغير — {period}",
        revenue_account=MATERIAL_SALES,
        lines_note=" · ".join(f"{k}: {v:,.3f} كجم" for k, v in per_material.items()),
        username=username,
    )
    for r in rows:
        sup = session.get(TollMaterialSupply, r["id"])
        if sup is not None:
            sup.invoice_id = inv.id
    session.flush()
    log_audit(
        session,
        username=username,
        user_role="",
        action="CREATE_TOLL_MATERIAL_INVOICE",
        entity_type="TollFeeInvoice",
        entity_id=inv.invoice_number,
        new_value={
            "kind": "MATERIAL",
            "supplies": len(rows),
            "qty_kg": total_qty,
            "subtotal": inv.subtotal,
            "total": inv.total,
            "period": period,
        },
    )
    return {
        "invoice_id": inv.id,
        "invoice_number": inv.invoice_number,
        "kind": "MATERIAL",
        "kind_ar": "فاتورة خامة مجمّعة",
        "supplies_count": len(rows),
        "qty_kg": total_qty,
        "subtotal": inv.subtotal,
        "tax_amount": inv.tax_amount,
        "total": inv.total,
        "period": period,
        "lines": rows,
        "message_ar": f"صدرت فاتورة خامة واحدة ({inv.invoice_number}) تجمع {len(rows)} سحباً من مخزون المصنع.",
    }


# --------------------------------------------------------------------------- #
# Single-material statement (2.1.0) — كشف خامة واحدة
# --------------------------------------------------------------------------- #
def material_statement(
    session: Session,
    *,
    customer_id: int,
    material_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict[str, Any]:
    """كشف خامة واحدة: توريدات (بموازينها وسياراتها) ← مسحوبات (بباتشاتها) ← تغطية المصنع.

    * حركة الرصيد = استلام (+) وصرف (−) فقط.
    * سحب المصنع تغطيةً للعجز يظهر كسطر مستقل بسعره الوقتـي **بلا تأثير على الرصيد** (وإلا ازداد مرتين).
    * التقييم بالجنيه لا يُخترع: قيمة الأمانة = مجموع (كمية × سعر معلن) فقط للأذون التي حملت سعراً،
      ويُعلَن للمستخدم عدد الأذون بلا سعر. قيمة التغطية = المبالغ الفعلية المسجّلة (مفوترة أو غير مفوترة).
    """
    cust = _customer(session, customer_id)
    mat = _material(session, material_id)
    acct = account_for(session, customer_id=customer_id, material_id=material_id, create=False)
    if acct is None:
        return {
            "customer": {"id": cust.id, "name": cust.name},
            "material": {"id": mat.id, "code": mat.code, "name": mat.name, "unit": mat.unit},
            "account": None,
            "period": {"from": date_from, "to": date_to},
            "opening_kg": 0.0,
            "lines": [],
            "totals": {
                "received_kg": 0.0,
                "issued_kg": 0.0,
                "plant_supplied_kg": 0.0,
                "closing_kg": 0.0,
                "received_ton": 0.0,
                "issued_ton": 0.0,
                "plant_supplied_ton": 0.0,
                "closing_ton": 0.0,
                "declared_received_value": 0.0,
                "unpriced_receipts": 0,
                "plant_supplied_value": 0.0,
                "plant_supplied_billed_value": 0.0,
                "plant_supplied_unbilled_value": 0.0,
                "trust_remaining_value": None,
                "valuation_note_ar": "لا يوجد حساب أمانة لهذه الخامة للعميل",
            },
            "movements": [],
            "note_ar": "العميل لم يورّد هذه الخامة بعد",
        }

    # ---- افتتاحي: كل ما قبل بداية الفترة ----
    opening = material_balance(session, acct.id, until=_day_before(date_from)) if date_from else 0.0

    receipts_q = select(CustomerMaterialReceipt).where(CustomerMaterialReceipt.customer_material_id == acct.id)
    issues_q = (
        select(CustomerMaterialIssue, TollWorkOrder)
        .join(TollWorkOrder, TollWorkOrder.id == CustomerMaterialIssue.toll_work_order_id)
        .where(CustomerMaterialIssue.customer_material_id == acct.id)
    )
    supplies_q = (
        select(TollMaterialSupply, TollWorkOrder)
        .join(TollWorkOrder, TollWorkOrder.id == TollMaterialSupply.toll_work_order_id)
        .where(TollWorkOrder.customer_id == customer_id, TollMaterialSupply.material_id == material_id)
    )
    if date_from:
        receipts_q = receipts_q.where(func.date(CustomerMaterialReceipt.received_at) >= date_from)
        issues_q = issues_q.where(func.date(CustomerMaterialIssue.issued_at) >= date_from)
        supplies_q = supplies_q.where(func.date(TollMaterialSupply.supplied_at) >= date_from)
    if date_to:
        receipts_q = receipts_q.where(func.date(CustomerMaterialReceipt.received_at) <= date_to)
        issues_q = issues_q.where(func.date(CustomerMaterialIssue.issued_at) <= date_to)
        supplies_q = supplies_q.where(func.date(TollMaterialSupply.supplied_at) <= date_to)

    movements: list[dict[str, Any]] = []
    received_kg = 0.0
    issued_kg = 0.0
    declared_value = 0.0
    unpriced = 0
    for r in session.scalars(receipts_q).all():
        qty = round(float(r.qty_kg), 3)
        price = float(r.unit_price_per_kg) if r.unit_price_per_kg is not None else None
        value = money_utils.money(money_utils.mul(qty, price)) if price is not None else None
        if price is not None:
            declared_value = money_utils.money(declared_value + (value or 0.0))
        else:
            unpriced += 1
        received_kg = round(received_kg + qty, 3)
        movements.append(
            {
                "row_key": f"receipt:{r.id}", "kind": "RECEIPT",
                "kind_ar": "توريد خامة",
                "date": r.received_at.strftime("%Y-%m-%d"),
                "at": r.received_at.strftime("%Y-%m-%d %H:%M"),
                "document": r.receipt_number,
                "qty_kg": qty,
                "signed_kg": qty,
                "gross_weight_kg": round(float(r.gross_weight_kg), 3) if r.gross_weight_kg is not None else None,
                "tare_weight_kg": round(float(r.tare_weight_kg), 3) if r.tare_weight_kg is not None else None,
                "vehicle_number": r.vehicle_number,
                "driver_name": r.driver_name,
                "unit_price_per_kg": round(price, 4) if price is not None else None,
                "value": value,
                "affects_balance": True,
                "note": r.note,
            }
        )

    for issue, wo in session.execute(issues_q).all():
        qty = round(float(issue.qty_actual_kg), 3)
        issued_kg = round(issued_kg + qty, 3)
        movements.append(
            {
                "row_key": f"issue:{issue.id}", "kind": "ISSUE",
                "kind_ar": "صرف على باتشة",
                "date": issue.issued_at.strftime("%Y-%m-%d"),
                "at": issue.issued_at.strftime("%Y-%m-%d %H:%M"),
                "document": issue.batch_ref or wo.order_number,
                "order_number": wo.order_number,
                "batch_ref": issue.batch_ref,
                "produced_kg": round(float(wo.qty_produced_kg or 0.0), 3),
                "required_kg": round(float(wo.qty_required_kg or 0.0), 3),
                "qty_kg": qty,
                "signed_kg": round(-qty, 3),
                "theoretical_kg": round(float(issue.qty_theoretical_kg), 3),
                "diff_kg": round(qty - float(issue.qty_theoretical_kg), 3),
                "affects_balance": True,
                "note": None,
            }
        )

    supplied_kg = 0.0
    supplied_value = 0.0
    supplied_billed = 0.0
    supplied_unbilled = 0.0
    invoices_seen: dict[int, str] = {}
    for sup, wo in session.execute(supplies_q).all():
        qty = round(float(sup.qty_kg), 3)
        value = money_utils.money(sup.total_value)
        supplied_kg = round(supplied_kg + qty, 3)
        supplied_value = money_utils.money(supplied_value + value)
        if sup.invoice_id:
            supplied_billed = money_utils.money(supplied_billed + value)
            inv = session.get(TollFeeInvoice, sup.invoice_id)
            if inv is not None:
                invoices_seen[inv.id] = inv.invoice_number
        else:
            supplied_unbilled = money_utils.money(supplied_unbilled + value)
        movements.append(
            {
                "row_key": f"supply:{sup.id}", "kind": "PLANT_SUPPLY",
                "kind_ar": "تغطية عجز من مخزون المصنع",
                "date": sup.supplied_at.strftime("%Y-%m-%d"),
                "at": sup.supplied_at.strftime("%Y-%m-%d %H:%M"),
                "document": wo.order_number,
                "order_number": wo.order_number,
                "qty_kg": qty,
                # لا يؤثر على الرصيد: الصرف سُجِّل بالفعل في سطر ISSUE، وهذه تفصيلته الملكية
                "signed_kg": 0.0,
                "unit_price_per_kg": round(float(sup.unit_price_per_kg), 4),
                "value": value,
                "invoice_number": invoices_seen.get(sup.invoice_id) if sup.invoice_id else None,
                "billed": bool(sup.invoice_id),
                "affects_balance": False,
                "note": sup.note,
            }
        )

    movements.sort(key=lambda m: (m["at"], 0 if m["kind"] == "RECEIPT" else 1))
    running = round(opening, 3)
    for m in movements:
        if m["affects_balance"]:
            running = round(running + float(m["signed_kg"]), 3)
        m["running_kg"] = running

    closing = round(opening + received_kg - issued_kg, 3)

    # ---- تقييم الرصيد: طريقة واحدة معلنة، بلا رقم مخترع ----
    # كل أذون العميل (تاريخه كله لا الفترة) بأسعارها المعلنة → متوسط مرجَّح × الرصيد.
    hist_receipts = session.scalars(
        select(CustomerMaterialReceipt).where(CustomerMaterialReceipt.customer_material_id == acct.id)
    ).all()
    hist_kg = sum(float(r.qty_kg) for r in hist_receipts)
    hist_unpriced = sum(1 for r in hist_receipts if r.unit_price_per_kg is None)
    hist_val = sum(float(r.qty_kg) * float(r.unit_price_per_kg or 0.0) for r in hist_receipts)
    declared_avg = round(hist_val / hist_kg, 4) if hist_kg > 0 else 0.0
    priced_remaining = (
        money_utils.money(money_utils.mul(closing, declared_avg))
        if hist_unpriced == 0 and declared_avg > 0 and closing > 0
        else None
    )
    return {
        "customer": {"id": cust.id, "name": cust.name},
        "material": {
            "id": mat.id,
            "code": mat.code,
            "name": mat.name,
            "unit": mat.unit,
            "plant_cost_per_kg": round(float(mat.avg_cost_per_kg or 0.0), 4),
        },
        "account": {"id": acct.id, "code": acct.code, "name": acct.name},
        "period": {"from": date_from, "to": date_to},
        "opening_kg": round(float(opening), 3),
        "opening_ton": round(float(opening) / 1000.0, 3),
        "lines": movements,
        "movements": movements,
        "totals": {
            "received_kg": received_kg,
            "issued_kg": issued_kg,
            "plant_supplied_kg": supplied_kg,
            "closing_kg": closing,
            "received_ton": round(received_kg / 1000.0, 3),
            "issued_ton": round(issued_kg / 1000.0, 3),
            "plant_supplied_ton": round(supplied_kg / 1000.0, 3),
            "closing_ton": round(closing / 1000.0, 3),
            "opening_ton": round(float(opening) / 1000.0, 3),
            "declared_received_value": declared_value,
            "unpriced_receipts": unpriced,
            "plant_supplied_value": supplied_value,
            "plant_supplied_billed_value": supplied_billed,
            "plant_supplied_unbilled_value": supplied_unbilled,
            "trust_remaining_value": priced_remaining,
            "declared_avg_price_per_kg": declared_avg if declared_avg > 0 else None,
            "plant_cost_estimate_value": money_utils.money(
                money_utils.mul(max(0.0, closing), float(mat.avg_cost_per_kg or 0.0))
            ),
            "valuation_note_ar": (
                f"قيمة أمانته = الرصيد × متوسط سعر أذونه المعلن ({declared_avg:,.4f} ج/كجم)."
                if priced_remaining is not None
                else (
                    "لا يوجد رصيد أمانة لتقييمه — الحساب سالب: عليه خامة مسحوبة من مخزون المصنع "
                    "مسجَّلة بسعرها الفعلي وقت السحب."
                    if closing <= 0
                    else (
                        f"{hist_unpriced + unpriced} إذن استلام بلا سعر معلن — لا تُخترع له قيمة؛ "
                        "التقدير المعروض بمتوسط تكلفة المصنع الحالي ومكتوب عليه «تقديري»."
                    )
                )
            ),
        },
        "movements_count": {
            "receipts": sum(1 for m in movements if m["kind"] == "RECEIPT"),
            "issues": sum(1 for m in movements if m["kind"] == "ISSUE"),
            "plant_supplies": sum(1 for m in movements if m["kind"] == "PLANT_SUPPLY"),
        },
        "billing": {
            "unbilled_kg": round(sum(float(m["qty_kg"]) for m in movements if m["kind"] == "PLANT_SUPPLY" and not m["billed"]), 3),
            "unbilled_value": supplied_unbilled,
            "invoices": sorted(set(invoices_seen.values())),
        },
    }


def _day_before(day: str) -> str:
    from datetime import timedelta

    try:
        return (datetime.strptime(day[:10], "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    except ValueError:
        return day


# --------------------------------------------------------------------------- #
# Finished product ownership (2.0.0)
# --------------------------------------------------------------------------- #
def register_finished_output(
    session: Session, *, wo: TollWorkOrder, produced_kg: float, username: str = "system"
) -> CustomerFinishedGoods:
    """يُثبت كمية المنتج التام الناتجة عن أمر تصنيع لدى الغير كأمانة عميل.

    لا يلمس مخزون المنتج التام للمصنع: مالك هذا المنتج هو العميل حتى تسليمه.
    """
    item = session.scalar(
        select(CustomerFinishedGoods).where(CustomerFinishedGoods.toll_work_order_id == wo.id)
    )
    product_name = wo.recipe.name if wo.recipe else f"منتج أمر {wo.order_number}"
    qty = round(float(produced_kg or 0.0), 3)
    if item is None:
        item = CustomerFinishedGoods(
            toll_work_order_id=wo.id,
            customer_id=wo.customer_id,
            product_name=product_name,
            owner="CUSTOMER",
            qty_produced_kg=qty,
            produced_at=wo.produced_at or local_now(),
            note=f"منتج أمر {wo.order_number}",
            created_by=username,
        )
        session.add(item)
    else:
        # إنتاج لاحق على نفس الأمر (إعادة تشغيل/تصحيح) يُضاف ولا يُستبدل
        item.qty_produced_kg = round(float(item.qty_produced_kg or 0.0) + qty, 3)
        item.produced_at = wo.produced_at or item.produced_at
    session.flush()
    return item


def backfill_finished_goods(session: Session, username: str = "system") -> int:
    """يُثبت ملكية إنتاج أوامر الغير التي أُنتجت قبل 2.0.0 (قبل وجود سجل الملكية).

    idempotent: لا يُنشئ سجلاً لأمر له سجل بالفعل، ولا يمسّ أوامر المصنع.
    """
    orders = session.scalars(
        select(TollWorkOrder).where(TollWorkOrder.status.in_(("PRODUCED", "CLOSED")))
    ).all()
    existing = {
        row
        for row in session.scalars(select(CustomerFinishedGoods.toll_work_order_id)).all()
    }
    created = 0
    for wo in orders:
        if wo.id in existing:
            continue
        if float(wo.qty_produced_kg or 0.0) <= 0:
            continue
        register_finished_output(session, wo=wo, produced_kg=wo.qty_produced_kg, username=username)
        created += 1
    if created:
        session.flush()
    return created


def finished_goods(
    session: Session, *, customer_id: Optional[int] = None, only_remaining: bool = False
) -> list[dict[str, Any]]:
    """أرصدة المنتج التام المملوك للعملاء — مالك صريح لكل رقم."""
    stmt = select(CustomerFinishedGoods)
    if customer_id:
        stmt = stmt.where(CustomerFinishedGoods.customer_id == customer_id)
    rows = session.scalars(stmt.order_by(CustomerFinishedGoods.id.desc())).all()
    out: list[dict[str, Any]] = []
    for item in rows:
        remaining = item.qty_remaining_kg
        if only_remaining and remaining <= 0.001:
            continue
        wo = session.get(TollWorkOrder, item.toll_work_order_id)
        out.append(
            {
                "id": item.id,
                "order_number": wo.order_number if wo else None,
                "recipe_id": wo.customer_recipe_id if wo else None,
                "customer_id": item.customer_id,
                "customer_name": item.customer.name if item.customer else "",
                "product_name": item.product_name,
                "owner": item.owner,
                "owner_ar": "أمانة العميل",
                "qty_produced_kg": round(float(item.qty_produced_kg or 0.0), 3),
                "qty_delivered_kg": round(float(item.qty_delivered_kg or 0.0), 3),
                "qty_remaining_kg": remaining,
                "produced_at": item.produced_at.strftime("%Y-%m-%d") if item.produced_at else None,
                "last_delivery_at": item.last_delivery_at.strftime("%Y-%m-%d")
                if item.last_delivery_at
                else None,
                "deliveries": [
                    {
                        "id": d.id,
                        "qty_kg": round(float(d.qty_kg), 3),
                        "delivered_at": d.delivered_at.strftime("%Y-%m-%d"),
                        "note": d.note,
                        "created_by": d.created_by,
                    }
                    for d in item.deliveries
                ],
            }
        )
    return out


def deliver_finished(
    session: Session,
    *,
    finished_id: int,
    qty_kg: float,
    delivered_at: Optional[datetime] = None,
    note: Optional[str] = None,
    username: str = "system",
) -> dict[str, Any]:
    """تسليم كمية من منتج تام مملوك لعميل — بلا فاتورة: الأجرة تُفوتر وحدها."""
    item = session.get(CustomerFinishedGoods, finished_id)
    if item is None:
        raise ValueError("سجل المنتج التام غير موجود")
    qty = round(float(qty_kg or 0.0), 3)
    if qty <= 0:
        raise ValueError("كمية التسليم يجب أن تكون أكبر من صفر")
    remaining = item.qty_remaining_kg
    if qty > remaining + 0.001:
        raise ValueError(
            f"كمية التسليم أكبر من المتبقي: متاح {remaining:,.3f} كجم والمطلوب {qty:,.3f} كجم"
        )
    when = delivered_at or local_now()
    session.add(
        CustomerFinishedDelivery(
            customer_finished_id=item.id,
            qty_kg=qty,
            delivered_at=when,
            note=note,
            created_by=username,
        )
    )
    item.qty_delivered_kg = round(float(item.qty_delivered_kg or 0.0) + qty, 3)
    item.last_delivery_at = when
    session.flush()
    wo = session.get(TollWorkOrder, item.toll_work_order_id)
    log_audit(
        session,
        username=username,
        user_role="",
        action="DELIVER_TOLL_FINISHED_GOODS",
        entity_type="CustomerFinishedGoods",
        entity_id=str(item.id),
        new_value={
            "order_number": wo.order_number if wo else None,
            "qty_kg": qty,
            "remaining_kg": item.qty_remaining_kg,
            "owner": "CUSTOMER",
        },
    )
    return {
        "id": item.id,
        "order_number": wo.order_number if wo else None,
        "delivered_kg": qty,
        "qty_delivered_kg": round(float(item.qty_delivered_kg or 0.0), 3),
        "qty_remaining_kg": item.qty_remaining_kg,
        "owner": "CUSTOMER",
        "owner_ar": "أمانة العميل",
        "message_ar": "سُجِّل التسليم — الكمية ما زالت ملك العميل (أمانة) ولم تدخل مخزون المصنع.",
    }


def finished_balance_kg(session: Session, customer_id: int) -> float:
    rows = finished_goods(session, customer_id=customer_id, only_remaining=True)
    return round(sum(float(r["qty_remaining_kg"]) for r in rows), 3)


# --------------------------------------------------------------------------- #
# Variance / drill-down
# --------------------------------------------------------------------------- #
def variance(
    session: Session,
    *,
    customer_id: Optional[int] = None,
    material_id: Optional[int] = None,
    work_order_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> dict[str, Any]:
    stmt = (
        select(CustomerMaterialIssue, TollWorkOrder, CustomerMaterial)
        .join(TollWorkOrder, TollWorkOrder.id == CustomerMaterialIssue.toll_work_order_id)
        .join(CustomerMaterial, CustomerMaterial.id == CustomerMaterialIssue.customer_material_id)
    )
    if customer_id:
        stmt = stmt.where(TollWorkOrder.customer_id == customer_id)
    if material_id:
        stmt = stmt.where(CustomerMaterial.material_id == material_id)
    if work_order_id:
        stmt = stmt.where(CustomerMaterialIssue.toll_work_order_id == work_order_id)
    if date_from:
        stmt = stmt.where(func.date(CustomerMaterialIssue.issued_at) >= date_from)
    if date_to:
        stmt = stmt.where(func.date(CustomerMaterialIssue.issued_at) <= date_to)

    rows = session.execute(stmt.order_by(CustomerMaterialIssue.id)).all()
    per_material: dict[int, dict[str, Any]] = {}
    details: list[dict[str, Any]] = []
    for issue, wo, acct in rows:
        mat = session.get(Material, acct.material_id) if acct.material_id else None
        key = mat.id if mat else acct.id
        diff = round(float(issue.qty_actual_kg) - float(issue.qty_theoretical_kg), 3)
        entry = per_material.setdefault(
            key,
            {
                "material_id": key,
                "material": mat.name if mat else acct.name,
                "code": mat.code if mat else acct.code,
                "unit": acct.unit,
                "theoretical_kg": 0.0,
                "actual_kg": 0.0,
                "orders": 0,
            },
        )
        entry["theoretical_kg"] = round(entry["theoretical_kg"] + float(issue.qty_theoretical_kg), 3)
        entry["actual_kg"] = round(entry["actual_kg"] + float(issue.qty_actual_kg), 3)
        entry["orders"] += 1
        details.append(
            {
                "work_order": wo.order_number,
                "produced_kg": round(float(wo.qty_produced_kg or 0.0), 2),
                "required_kg": round(float(wo.qty_required_kg or 0.0), 2),
                "material": mat.name if mat else acct.name,
                "batch_ref": issue.batch_ref,
                "issued_at": issue.issued_at.strftime("%Y-%m-%d"),
                "theoretical_kg": round(float(issue.qty_theoretical_kg), 3),
                "actual_kg": round(float(issue.qty_actual_kg), 3),
                "diff_kg": diff,
                "diff_pct": (
                    round(diff / float(issue.qty_theoretical_kg) * 100.0, 2)
                    if float(issue.qty_theoretical_kg)
                    else 0.0
                ),
            }
        )

    materials = []
    for entry in per_material.values():
        diff = round(entry["actual_kg"] - entry["theoretical_kg"], 3)
        entry["diff_kg"] = diff
        entry["diff_pct"] = (
            round(diff / entry["theoretical_kg"] * 100.0, 2) if entry["theoretical_kg"] else 0.0
        )
        entry["verdict"] = (
            "مطابق" if abs(entry["diff_pct"]) < 0.5 else ("زيادة استهلاك" if diff > 0 else "توفير في الاستهلاك")
        )
        materials.append(entry)

    return {
        "materials": sorted(materials, key=lambda x: x["code"]),
        "details": details,
        "total_theoretical_kg": round(sum(m["theoretical_kg"] for m in materials), 3),
        "total_actual_kg": round(sum(m["actual_kg"] for m in materials), 3),
        "generated_at": local_now().strftime("%Y-%m-%d %H:%M"),
    }


# --------------------------------------------------------------------------- #
# Invoices
# --------------------------------------------------------------------------- #
def _create_invoice(
    session: Session,
    *,
    customer_id: int,
    work_order_id: Optional[int],
    qty_kg: float,
    unit_price: float,
    tax_rate: float,
    kind: str,
    note: Optional[str],
    revenue_account: str,
    username: str,
    invoice_date: Optional[str] = None,
    subtotal_override: Optional[float] = None,
    lines_note: Optional[str] = None,
) -> TollFeeInvoice:
    _customer(session, customer_id)
    _ensure_toll_accounts(session)
    subtotal = (
        money_utils.money(subtotal_override)
        if subtotal_override is not None
        else money_utils.mul(float(qty_kg), float(unit_price))
    )
    tax_amount = money_utils.rate(subtotal, float(tax_rate or 0.0))
    total = money_utils.total([subtotal, tax_amount])
    prefix = "TMI" if kind == "MATERIAL" else "TFI"
    inv = TollFeeInvoice(
        invoice_number=next_serial_code(session, TollFeeInvoice, "invoice_number", prefix, width=5, with_year=True),
        customer_id=customer_id,
        toll_work_order_id=work_order_id,
        invoice_date=invoice_date or local_today(),
        qty_kg=round(float(qty_kg), 3),
        fee_per_kg=round(float(unit_price), 4),
        subtotal=round(subtotal, 2),
        tax_rate=round(float(tax_rate or 0.0), 2),
        tax_amount=round(tax_amount, 2),
        total=round(total, 2),
        status="CREDIT",
        kind=kind,
        note=note,
        created_by=username,
    )
    session.add(inv)
    session.flush()
    description = (
        f"بيع خامة تصنيع {inv.invoice_number}" if kind == "MATERIAL" else f"أجرة تصنيع {inv.invoice_number}"
    )
    entry = ledger.post_entry(
        session,
        entry_date=inv.invoice_date,
        description=description + (f" — {lines_note}" if lines_note else ""),
        lines=[(ledger.AR, total, 0.0), (revenue_account, 0.0, subtotal), (ledger.VAT_OUTPUT, 0.0, tax_amount)],
        source_type="TOLL_MATERIAL_INVOICE" if kind == "MATERIAL" else "TOLL_FEE_INVOICE",
        source_id=inv.id,
        reference=inv.invoice_number,
        username=username,
    )
    if entry is not None:
        inv.journal_entry_id = entry.id
    session.flush()
    log_audit(
        session,
        username=username,
        user_role="",
        action="CREATE_TOLL_MATERIAL_INVOICE" if kind == "MATERIAL" else "CREATE_TOLL_FEE_INVOICE",
        entity_type="TollFeeInvoice",
        entity_id=inv.invoice_number,
        new_value={"total": inv.total, "kind": kind, "qty_kg": inv.qty_kg, "unit_price": inv.fee_per_kg},
    )
    return inv


def create_fee_invoice(
    session: Session,
    *,
    customer_id: int,
    work_order_id: Optional[int],
    qty_kg: float,
    fee_per_kg: Optional[float] = None,
    tax_rate: float = 0.0,
    invoice_date: Optional[str] = None,
    note: Optional[str] = None,
    username: str = "system",
) -> TollFeeInvoice:
    _customer(session, customer_id)
    qty = float(qty_kg)
    if qty <= 0:
        raise ValueError("كمية الأجرة يجب أن تكون أكبر من صفر")
    wo = session.get(TollWorkOrder, work_order_id) if work_order_id else None
    if wo is not None and wo.customer_id != customer_id:
        raise ValueError("أمر الشغل لا يخص هذا العميل")
    price = float(fee_per_kg) if fee_per_kg not in (None, "") else float(wo.fee_per_kg if wo else 0.0)
    if price < 0:
        raise ValueError("سعر الكيلو لا يمكن أن يكون سالباً")
    if price == 0:
        # لا فاتورة بصفر: الصفر ليس سعراً، بل غياب سعر — يُطلب تحديده بدل تسجيل مستند بلا قيمة.
        raise ValueError(
            "أجرة الكيلو غير محددة — حدّد الأجرة على أمر الشغل أو اكتب سعر الكيلو قبل إصدار الفاتورة"
        )
    return _create_invoice(
        session,
        customer_id=customer_id,
        work_order_id=wo.id if wo else None,
        qty_kg=qty,
        unit_price=price,
        tax_rate=tax_rate,
        kind="FEE",
        note=note,
        revenue_account=FEE_REVENUE,
        invoice_date=invoice_date,
        username=username,
    )


# --------------------------------------------------------------------------- #
# Collections (with optional transfer-receipt image)
# --------------------------------------------------------------------------- #
def _store_attachment(data_url: Optional[str], filename: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    if not data_url:
        return None, None
    match = re.match(r"^data:(?P<mime>[\w/+.\-]+);base64,(?P<data>.+)$", data_url, re.S)
    payload = match.group("data") if match else data_url
    mime = match.group("mime") if match else "image/jpeg"
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "application/pdf": ".pdf"}.get(
        mime.lower(), ".jpg"
    )
    try:
        blob = base64.b64decode(payload, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("صورة الإشعار غير صالحة") from exc
    if len(blob) > 6 * 1024 * 1024:
        raise ValueError("حجم صورة الإشعار أكبر من 6 ميجابايت")
    ATTACH_DIR.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.\-]", "_", (filename or "transfer"))[:60]
    target = ATTACH_DIR / f"{uuid.uuid4().hex[:10]}_{safe}{'' if safe.endswith(ext) else ext}"
    target.write_bytes(blob)
    return target.name, str(target)


def collect(
    session: Session,
    *,
    customer_id: int,
    amount: float,
    method: str = "CASH",
    collected_at: Optional[str] = None,
    reference: Optional[str] = None,
    note: Optional[str] = None,
    attachment: Optional[str] = None,
    attachment_name: Optional[str] = None,
    invoice_id: Optional[int] = None,
    username: str = "system",
) -> dict[str, Any]:
    """Receive money from a toll customer without forcing the clerk to pick an invoice.

    The amount is applied to the oldest open invoice first (fee and material alike); any
    surplus stays as a credit on the collection, visible to the accountant, instead of
    being refused or silently dropped.
    """
    cust = _customer(session, customer_id)
    paid = money_utils.money(amount)
    if paid <= 0:
        raise ValueError("المبلغ يجب أن يكون أكبر من صفر")
    method = (method or "CASH").upper()
    if method not in ("CASH", "BANK", "CHEQUE"):
        raise ValueError("طريقة التحصيل غير معروفة")

    when = local_now()
    if collected_at:
        try:
            when = datetime.strptime(collected_at[:10], "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError("تاريخ التحصيل غير صحيح") from exc

    q = select(TollFeeInvoice).where(
        TollFeeInvoice.customer_id == customer_id, TollFeeInvoice.status != "CANCELLED"
    )
    if invoice_id:
        q = q.where(TollFeeInvoice.id == invoice_id)
    open_invoices = [
        i
        for i in session.scalars(q.order_by(TollFeeInvoice.invoice_date, TollFeeInvoice.id)).all()
        if float(i.total) - float(i.paid_amount) > 0.001
    ]

    if invoice_id is not None:
        if not open_invoices or open_invoices[0].id != invoice_id:
            raise ValueError("الفاتورة ليست فاتورة مفتوحة لهذا العميل")
        if paid > money_utils.sub(open_invoices[0].total, open_invoices[0].paid_amount):
            raise ValueError("المبلغ أكبر من متبقي الفاتورة — استخدم التحصيل على الحساب للرصيد الدائن")
    stored_name, stored_path = _store_attachment(attachment, attachment_name)

    collection = TollCollection(
        collection_number=next_serial_code(session, TollCollection, "collection_number", "TC", width=5, with_year=True),
        customer_id=customer_id,
        amount=paid,
        method=method,
        reference=reference,
        collected_at=when,
        note=note,
        attachment_name=stored_name,
        attachment_path=stored_path,
        created_by=username,
    )
    session.add(collection)
    session.flush()

    remaining = paid
    allocations: list[dict[str, Any]] = []
    for inv in open_invoices:
        if remaining <= 0.001:
            break
        due = money_utils.money(money_utils.dec(inv.total) - money_utils.dec(inv.paid_amount))
        take = min(due, remaining)
        payment = TollFeePayment(
            payment_number=next_serial_code(
                session, TollFeePayment, "payment_number", "TP", width=5, with_year=True
            ),
            invoice_id=inv.id,
            amount=money_utils.money(take),
            method=method,
            reference=reference,
            paid_at=when,
            paid_by=username,
            collection_id=collection.id,
        )
        session.add(payment)
        inv.paid_amount = money_utils.money(money_utils.dec(inv.paid_amount) + money_utils.dec(take))
        inv.status = "PAID" if float(inv.paid_amount) >= float(inv.total) - 0.01 else "PARTIAL"
        allocations.append({"invoice_number": inv.invoice_number, "amount": payment.amount, "kind": inv.kind})
        remaining = money_utils.money(money_utils.dec(remaining) - money_utils.dec(take))
    collection.allocated_amount = money_utils.money(money_utils.dec(paid) - money_utils.dec(remaining))
    session.flush()

    cash_account = ledger.CASH if method == "CASH" else ledger.BANK
    entry = ledger.post_entry(
        session,
        entry_date=when.strftime("%Y-%m-%d"),
        description=f"تحصيل من عميل تصنيع {cust.name} — {collection.collection_number}",
        lines=[(cash_account, paid, 0.0), (ledger.AR, 0.0, paid)],
        source_type="TOLL_COLLECTION",
        source_id=collection.id,
        reference=collection.collection_number,
        username=username,
    )
    if entry is not None:
        collection.journal_entry_id = entry.id
    session.flush()
    log_audit(
        session,
        username=username,
        user_role="",
        action="COLLECT_TOLL",
        entity_type="TollCollection",
        entity_id=collection.collection_number,
        new_value={
            "customer": cust.name,
            "amount": paid,
            "allocated": collection.allocated_amount,
            "attachment": stored_name,
        },
    )
    return {
        "ok": True,
        "id": collection.id,
        "collection_number": collection.collection_number,
        "amount": paid,
        "allocated_amount": collection.allocated_amount,
        "unallocated_credit": money_utils.money(money_utils.dec(paid) - money_utils.dec(collection.allocated_amount)),
        "allocations": allocations,
        "attachment_name": stored_name,
        "entry_number": entry.entry_number if entry else None,
        "collected_at": when.strftime("%Y-%m-%d"),
    }


def pay_fee_invoice(
    session: Session,
    *,
    invoice_id: int,
    amount: float,
    method: str = "CASH",
    reference: Optional[str] = None,
    username: str = "system",
) -> dict[str, Any]:
    inv = session.get(TollFeeInvoice, invoice_id)
    if inv is None:
        raise ValueError("الفاتورة غير موجودة")
    return collect(
        session,
        customer_id=inv.customer_id,
        amount=amount,
        method=method,
        reference=reference,
        invoice_id=invoice_id,
        username=username,
    )


# --------------------------------------------------------------------------- #
# Statements / overview
# --------------------------------------------------------------------------- #
def statement(session: Session, customer_id: int) -> dict[str, Any]:
    cust = _customer(session, customer_id)
    invoices = session.scalars(
        select(TollFeeInvoice).where(TollFeeInvoice.customer_id == customer_id).order_by(TollFeeInvoice.id.desc())
    ).all()
    orders = session.scalars(
        select(TollWorkOrder).where(TollWorkOrder.customer_id == customer_id).order_by(TollWorkOrder.id.desc())
    ).all()
    collections = session.scalars(
        select(TollCollection).where(TollCollection.customer_id == customer_id).order_by(TollCollection.id.desc())
    ).all()
    live = [i for i in invoices if i.status != "CANCELLED"]
    return {
        "customer": {
            "id": cust.id,
            "code": cust.code,
            "name": cust.name,
            "phone": cust.phone,
            "address": cust.address,
            "customer_type": getattr(cust, "customer_type", "RETAIL"),
        },
        "balances": balances(session, customer_id),
        "invoices": [
            {
                "id": i.id,
                "invoice_number": i.invoice_number,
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
            for i in invoices
        ],
        "orders": [
            {
                "id": wo.id,
                "order_number": wo.order_number,
                "recipe": wo.recipe.name if wo.recipe else "",
                "qty_required_kg": round(wo.qty_required_kg, 2),
                "qty_produced_kg": round(wo.qty_produced_kg, 2),
                "fee_per_kg": wo.fee_per_kg,
                "status": wo.status,
                "released_at": wo.released_at.strftime("%Y-%m-%d"),
            }
            for wo in orders
        ],
        "collections": [
            {
                "id": c.id,
                "collection_number": c.collection_number,
                "collected_at": c.collected_at.strftime("%Y-%m-%d"),
                "amount": round(c.amount, 2),
                "allocated_amount": round(c.allocated_amount, 2),
                "method": c.method,
                "reference": c.reference,
                "has_attachment": bool(c.attachment_path),
            }
            for c in collections
        ],
        "totals": {
            "invoiced": round(sum(float(i.total) for i in live), 2),
            "collected": round(sum(float(i.paid_amount) for i in live), 2),
            "outstanding": round(sum(float(i.total) - float(i.paid_amount) for i in live), 2),
            "material_supplied_value": round(
                sum(
                    float(s_.total_value)
                    for s_ in session.scalars(
                        select(TollMaterialSupply)
                        .join(TollWorkOrder, TollWorkOrder.id == TollMaterialSupply.toll_work_order_id)
                        .where(TollWorkOrder.customer_id == customer_id)
                    ).all()
                ),
                2,
            ),
        },
    }


def overview(session: Session) -> dict[str, Any]:
    accounts = balances(session)
    toll_customers = [c for c in session.scalars(select(Customer).order_by(Customer.name)).all() if c.id in {a["customer_id"] for a in accounts}]
    orders = session.scalars(select(TollWorkOrder).order_by(TollWorkOrder.id.desc()).limit(100)).all()
    invoices = session.scalars(select(TollFeeInvoice).order_by(TollFeeInvoice.id.desc()).limit(200)).all()
    live = [i for i in invoices if i.status != "CANCELLED"]
    return {
        "customers": [
            {
                "id": c.id,
                "name": c.name,
                "code": c.code,
                "materials_kg": round(sum(a["balance_kg"] for a in accounts if a["customer_id"] == c.id), 3),
                "debt_kg": round(sum(-a["balance_kg"] for a in accounts if a["customer_id"] == c.id and a["balance_kg"] < 0), 3),
            }
            for c in toll_customers
        ],
        "materials_on_hand_kg": round(sum(a["balance_kg"] for a in accounts), 3),
        "orders_open": sum(1 for o in orders if o.status == "RELEASED"),
        "produced_kg": round(sum(float(o.qty_produced_kg or 0.0) for o in orders), 2),
        "fee_invoiced": round(sum(float(i.total) for i in live if i.kind == "FEE"), 2),
        "material_invoiced": round(sum(float(i.total) for i in live if i.kind == "MATERIAL"), 2),
        "fee_collected": round(sum(float(i.paid_amount) for i in live), 2),
    }


# --------------------------------------------------------------------------- #
# Unified customer balance — كل مستحقات العميل في سطر واحد (المرحلة 7)
# --------------------------------------------------------------------------- #
def unified_balances(session: Session, customer_id: Optional[int] = None) -> list[dict[str, Any]]:
    """رصيد موحّد لكل عميل تصنيع: أجرة + خامات مغطاة + أمانات + منتج تام + المستحق.

    الأرقام من مصادرها الرسمية فقط:
      * أجور التصنيع: أوامر الشغل (كمية منتَجة × أجر الكيلو) والفواتير والتحصيلات.
      * خامات المصنع: TollMaterialSupply — المفوتر منها ما رُبط بفاتورة (invoice_id).
      * الأمانات: أرصدة CustomerMaterial (موجب = للعميل، سالب = مستحق عليه).
      * المنتج التام: CustomerFinishedGoods — منتج ومسلَّم ومتبقٍ.
    """
    # كل عميل له أثر تصنيع — لا نعرض عملاء التجزئة بلا أي حركة تصنيع.
    cust_ids: set[int] = set()
    cust_ids.update(
        cid for cid in session.scalars(select(CustomerMaterial.customer_id).distinct()).all() if cid
    )
    cust_ids.update(
        cid for cid in session.scalars(select(TollWorkOrder.customer_id).distinct()).all() if cid
    )
    cust_ids.update(
        cid for cid in session.scalars(select(TollFeeInvoice.customer_id).distinct()).all() if cid
    )
    cust_ids.update(
        cid
        for cid in session.scalars(
            select(TollWorkOrder.customer_id)
            .join(TollMaterialSupply, TollMaterialSupply.toll_work_order_id == TollWorkOrder.id)
            .distinct()
        ).all()
        if cid
    )
    cust_ids.update(
        cid for cid in session.scalars(select(CustomerFinishedGoods.customer_id).distinct()).all() if cid
    )
    if customer_id:
        cust_ids &= {customer_id}

    orders = session.scalars(select(TollWorkOrder).order_by(TollWorkOrder.id)).all()
    invoices = session.scalars(select(TollFeeInvoice).where(TollFeeInvoice.status != "CANCELLED")).all()
    supplies = session.scalars(select(TollMaterialSupply)).all()
    fg_rows = session.scalars(select(CustomerFinishedGoods)).all()

    out: list[dict[str, Any]] = []
    for cid in sorted(cust_ids):
        cust = session.get(Customer, cid)
        if cust is None:
            continue
        cust_orders = [o for o in orders if o.customer_id == cid and o.status != "CANCELLED"]
        fees_accrued = round(
            sum(float(o.qty_produced_kg or 0.0) * float(o.fee_per_kg or 0.0) for o in cust_orders), 2
        )
        cust_invoices = [i for i in invoices if i.customer_id == cid]
        fee_inv = [i for i in cust_invoices if i.kind == "FEE"]
        mat_inv = [i for i in cust_invoices if i.kind == "MATERIAL"]
        fee_out = round(sum(float(i.total) - float(i.paid_amount) for i in fee_inv), 2)
        mat_out = round(sum(float(i.total) - float(i.paid_amount) for i in mat_inv), 2)

        wo_ids = {o.id for o in cust_orders}
        cust_supplies = [s for s in supplies if s.toll_work_order_id in wo_ids]
        supply_kg = round(sum(float(s.qty_kg or 0.0) for s in cust_supplies), 3)
        supply_val = round(sum(float(s.total_value or 0.0) for s in cust_supplies), 2)
        unbilled = [s for s in cust_supplies if s.invoice_id is None]
        unbilled_kg = round(sum(float(s.qty_kg or 0.0) for s in unbilled), 3)
        unbilled_val = round(sum(float(s.total_value or 0.0) for s in unbilled), 2)

        trust = balances(session, cid)
        trust_net = round(sum(a["balance_kg"] for a in trust), 3)
        trust_debt = round(sum(-a["balance_kg"] for a in trust if a["balance_kg"] < 0), 3)
        trust_credit = round(sum(a["balance_kg"] for a in trust if a["balance_kg"] > 0), 3)

        cust_fg = [f for f in fg_rows if f.customer_id == cid]
        fg_produced = round(sum(float(f.qty_produced_kg or 0.0) for f in cust_fg), 3)
        fg_delivered = round(sum(float(f.qty_delivered_kg or 0.0) for f in cust_fg), 3)
        fg_remaining = round(sum(f.qty_remaining_kg for f in cust_fg), 3)

        outstanding = round(fee_out + mat_out, 2)
        out.append({
            "customer_id": cid,
            "customer_code": cust.code,
            "customer_name": cust.name,
            "customer_type": getattr(cust, "customer_type", "RETAIL"),
            # أجور التصنيع
            "open_orders": sum(1 for o in cust_orders if o.status in ("RELEASED", "PRODUCED")),
            "fees_accrued": fees_accrued,
            "fees_invoiced": round(sum(float(i.total) for i in fee_inv), 2),
            "fees_paid": round(sum(float(i.paid_amount) for i in fee_inv), 2),
            "fees_outstanding": fee_out,
            # خامات سحبها المصنع لتغطية العجز
            "plant_supplies_kg": supply_kg,
            "plant_supplies_value": supply_val,
            "plant_supplies_unbilled_kg": unbilled_kg,
            "plant_supplies_unbilled_value": unbilled_val,
            "materials_invoiced_outstanding": mat_out,
            # أرصدة أمانة الخامات ( KG ; سالب = على العميل خامات )
            "trust_materials": trust,
            "trust_balance_kg": trust_net,
            "trust_debt_kg": trust_debt,
            "trust_credit_kg": trust_credit,
            # المنتج التام المملوك للعميل
            "finished_produced_kg": fg_produced,
            "finished_delivered_kg": fg_delivered,
            "finished_remaining_kg": fg_remaining,
            # الإجمالي المستحق = فواتير الأجرة + فواتير الخامات غير المسددة
            "total_outstanding": outstanding,
        })
    return out
