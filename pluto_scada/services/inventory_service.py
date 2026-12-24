"""Raw Material & Finished Product Inventory Engine with Immutable Reversal-Only Ledger."""

from __future__ import annotations

import json

import secrets
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    BatchConsumption,
    BatchManualAddition,
    DeliveryItem,
    DeliveryOrder,
    FinishedProduct,
    FinishedProductStock,
    InventoryTransaction,
    Material,
    ProductionBatch,
    RawMaterialReceipt,
    RawMaterialStock,
    RecipeItem,
    SalesInvoice,
    SalesInvoiceItem,
    SalesReturn,
    SalesReturnItem,
    WorkOrder,
    JournalEntry,
    FinishedProductMovement,
    EventHistory,
    MaterialPriceHistory,
    Recipe,
    RecipeVersion,
    utcnow,
)
from pluto_scada.services import ledger_service as ledger
from pluto_scada.timeutil import local_now
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.services.site_service import default_site_id as site_default_id


def _gen_code(session: Session, prefix: str, model, column: str) -> str:
    """Sequential, system-issued document number (RCV-00001 / TXN-00042 / DLV-00003 …)."""
    return next_serial_code(session, model, column, prefix, width=5)


def get_or_create_raw_stock(
    session: Session,
    material_id: int,
    warehouse_location: str = "مخزن الخامات الرئيسي",
    is_simulated: bool = False,
) -> RawMaterialStock:
    stk = session.scalar(
        select(RawMaterialStock).where(
            RawMaterialStock.material_id == material_id,
            RawMaterialStock.warehouse_location == warehouse_location,
            RawMaterialStock.is_simulated == is_simulated,
        )
    )
    if stk is None:
        mat = session.get(Material, material_id)
        if mat is None:
            raise ValueError(f"الخامة رقم {material_id} غير موجودة")
        stk = RawMaterialStock(
            material_id=material_id,
            warehouse_location=warehouse_location,
            current_qty_kg=0.0,
            avg_cost_per_kg=mat.avg_cost_per_kg,
            is_simulated=is_simulated,
        )
        session.add(stk)
        session.flush()
    return stk


def get_or_create_finished_stock(
    session: Session,
    recipe_id: int,
    warehouse_location: str = "مخزن المنتج التام",
    is_simulated: bool = False,
) -> FinishedProductStock:
    fstk = session.scalar(
        select(FinishedProductStock).where(
            FinishedProductStock.recipe_id == recipe_id,
            FinishedProductStock.warehouse_location == warehouse_location,
            FinishedProductStock.is_simulated == is_simulated,
        )
    )
    if fstk is None:
        fstk = FinishedProductStock(
            recipe_id=recipe_id,
            warehouse_location=warehouse_location,
            available_qty_kg=0.0,
            total_produced_kg=0.0,
            total_delivered_kg=0.0,
            is_simulated=is_simulated,
        )
        session.add(fstk)
        session.flush()
    return fstk


def compare_receipt_price(
    session: Session,
    *,
    material_id: int,
    unit_price_per_kg: float,
    gross_weight_kg: float = 0.0,
    tare_weight_kg: float = 0.0,
) -> dict[str, Any]:
    """يقارن سعر الإذن بالسعر المرجعي للخامة قبل الحفظ — لعرض الفرق على المحاسب.

    الأسعار الثلاثة منفصلة: سعر الإذن (receipt_price) يُحفظ في الإذن نفسه،
    والسعر المرجعي (reference_price = materials.avg_cost_per_kg) هو ما تُسعَّر به
    التركيبات الجديدة، وتكلفة الباتشة المجمّدة (frozen_cost) لا تتأثر إطلاقاً.
    """
    mat = session.get(Material, material_id)
    if mat is None:
        raise ValueError("الخامة غير موجودة")
    ref = float(mat.avg_cost_per_kg or 0.0)
    price = float(unit_price_per_kg or 0.0)
    net = round(float(gross_weight_kg or 0.0) - float(tare_weight_kg or 0.0), 3)
    diff_abs = round(price - ref, 4)
    diff_pct = round((price - ref) / ref * 100.0, 2) if ref > 0 and price > 0 else 0.0
    # تكلفة المخزون الحالية (متوسط مرجّح) — لتقدير السعر المرجعي الجديد لو اختار التحديث
    stocks = session.scalars(
        select(RawMaterialStock).where(RawMaterialStock.material_id == mat.id)
    ).all()
    stock_qty = sum(max(0.0, float(s.current_qty_kg or 0.0)) for s in stocks)
    stock_val = sum(
        max(0.0, float(s.current_qty_kg or 0.0)) * float(s.avg_cost_per_kg or 0.0) for s in stocks
    )
    projected = (
        round((stock_val + max(0.0, net) * price) / (stock_qty + max(0.0, net)), 4)
        if (stock_qty + max(0.0, net)) > 0 and price > 0
        else ref
    )
    # أثر على التركيبات: عدد التركيبات النشطة التي تحتوي الخامة
    recipes_using = int(
        session.scalar(
            select(func.count(func.distinct(Recipe.id)))
            .join(RecipeVersion, RecipeVersion.recipe_id == Recipe.id)
            .join(RecipeItem, RecipeItem.recipe_version_id == RecipeVersion.id)
            .where(RecipeItem.material_id == mat.id, Recipe.status != "ARCHIVED")
        )
        or 0
    )
    return {
        "material_id": mat.id,
        "material_code": mat.code,
        "material_name": mat.name,
        "reference_price_per_kg": round(ref, 4),
        "receipt_price_per_kg": round(price, 4),
        "diff_per_kg": diff_abs,
        "diff_pct": diff_pct,
        "net_weight_kg": net,
        "price_differs": bool(ref > 0 and price > 0 and abs(diff_abs) > 0.0001),
        "projected_reference_price": projected,
        "recipes_using_material": recipes_using,
        "impact_ar": (
            f"الخامة مستخدمة في {recipes_using} تركيبة — تحديث السعر المرجعي يغيّر تسعير "
            "أوامر التشغيل الجديدة فقط، ولا يمسّ الأوامر المجمّدة أو الباتشات أو الفواتير"
        ),
    }


def _parse_received_at(value: str | datetime | None) -> datetime | None:
    """يحوّل تاريخ الاستلام المُدخل إلى datetime، أو None ليأخذ الافتراضي (الآن).

    يقبل `YYYY-MM-DD` و`YYYY-MM-DD HH:MM` و`YYYY-MM-DDTHH:MM`؛ أي نص غير صالح
    يُرفض صراحةً بدل أن يُسجَّل بصمت على تاريخ اليوم.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    txt = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(txt[: len(datetime.now().strftime(fmt))], fmt)
        except ValueError:
            continue
    raise ValueError(f"تاريخ استلام غير صالح: {value} — استخدم YYYY-MM-DD")


def create_raw_material_receipt(
    session: Session,
    *,
    supplier_id: int,
    material_id: int,
    gross_weight_kg: float,
    tare_weight_kg: float,
    unit_price_per_kg: float,
    vehicle_number: str | None = None,
    driver_name: str | None = None,
    supplier_invoice: str | None = None,
    warehouse_location: str = "مخزن الخامات الرئيسي",
    notes: str | None = None,
    username: str = "warehouse",
    user_role: str = "warehouse",
    is_simulated: bool = False,
    purchase_order_id: int | None = None,
    purchase_order_item_id: int | None = None,
    # قرار المحاسب بعد مقارنة سعر الإذن بالسعر المرجعي:
    #   None  → السلوك القديم (تحديث تلقائي) — يُستخدم في مسارات أوامر الشراء
    #   False → يُحفظ الإذن بسعره الفعلي ويبقى السعر المرجعي كما هو
    #   True  → يُحفظ الإذن ويُحدَّث السعر المرجعي (متوسط مرجّح) مع سجل أسعار
    update_reference_price: bool | None = None,
    received_at: str | None = None,
) -> RawMaterialReceipt:
    """إذن استلام خامة: يزيد المخزون ويحدّث المتوسط المرجّح.

    2.10.6 — `received_at` صار معاملاً صريحاً.

    كان الحقل يُترك فارغاً فيأخذ وقت **إدخال** الإذن (الآن)، لا وقت **استلام**
    الشحنة. الأثر ليس تجميلياً: بيانات سنة كاملة كُتبت في لحظة واحدة، فصارت كل
    الاستلامات بتاريخ واحد، وتقرير المخزون الشهري يقول «لا استلام في يناير» بينما
    الإنتاج في يناير استهلك 15 ألف كجم — أي مخزون سالب في كشف الحركة.
    """
    net_wt = round(float(gross_weight_kg) - float(tare_weight_kg), 3)
    if net_wt <= 0:
        raise ValueError("الوزن الصافي يجب أن يكون أكبر من صفر (الوزن القائم أكبر من الفارغ)")
    if unit_price_per_kg < 0:
        raise ValueError("سعر الوحدة لا يمكن أن يكون سالباً")

    mat = session.get(Material, material_id)
    if mat is None:
        raise ValueError("الخامة غير موجودة")

    stk = get_or_create_raw_stock(session, material_id, warehouse_location, is_simulated=is_simulated)
    old_qty = max(0.0, stk.current_qty_kg)
    old_cost = stk.avg_cost_per_kg
    total_val = round(net_wt * float(unit_price_per_kg), 2)

    new_qty = round(stk.current_qty_kg + net_wt, 3)
    if (old_qty + net_wt) > 0 and unit_price_per_kg > 0:
        new_avg = round(((old_qty * old_cost) + total_val) / (old_qty + net_wt), 4)
    else:
        new_avg = old_cost

    rcpt = RawMaterialReceipt(
        receipt_number=_gen_code(session, "RCV", RawMaterialReceipt, "receipt_number"),
        supplier_id=supplier_id,
        material_id=material_id,
        vehicle_number=vehicle_number,
        driver_name=driver_name,
        supplier_invoice=supplier_invoice,
        gross_weight_kg=round(float(gross_weight_kg), 3),
        tare_weight_kg=round(float(tare_weight_kg), 3),
        net_weight_kg=net_wt,
        unit_price_per_kg=float(unit_price_per_kg),
        total_value=total_val,
        warehouse_location=warehouse_location,
        status="APPROVED",
        site_id=site_default_id(session),
        purchase_order_id=purchase_order_id,
        purchase_order_item_id=purchase_order_item_id,
        created_by=username,
        is_simulated=is_simulated,
        notes=notes,
        received_at=_parse_received_at(received_at),
    )
    session.add(rcpt)
    session.flush()

    stk.current_qty_kg = new_qty
    stk.avg_cost_per_kg = new_avg
    # السعر المرجعي (ما تُسعَّر به التركيبات) قرار محاسبي لا تلقائي:
    # «حفظ بدون تحديث» يبقي materials.avg_cost_per_kg كما هو بينما يبقى متوسط
    # تكلفة المخزون (stk.avg_cost_per_kg) محدَّثاً لتقييم الرصيد — سعران منفصلان.
    reference_updated = False
    if not is_simulated and new_avg > 0 and update_reference_price is not False:
        old_ref = float(mat.avg_cost_per_kg or 0.0)
        mat.avg_cost_per_kg = new_avg
        reference_updated = abs(new_avg - old_ref) > 1e-9
        if reference_updated:
            session.add(
                MaterialPriceHistory(
                    material_id=material_id,
                    old_price_per_kg=round(old_ref, 4),
                    new_price_per_kg=round(new_avg, 4),
                    change_pct=round((new_avg - old_ref) / old_ref * 100.0, 2) if old_ref > 0 else 0.0,
                    source="RECEIPT",
                    note=f"تحديث السعر المرجعي من إذن الاستلام {rcpt.receipt_number}"
                    + (f" — {notes}" if notes else ""),
                    changed_by=username,
                    changed_at=utcnow(),
                )
            )

    txn = InventoryTransaction(
        txn_number=_gen_code(session, "TXN", InventoryTransaction, "txn_number"),
        txn_type="RECEIPT",
        material_id=material_id,
        warehouse_location=warehouse_location,
        qty_change_kg=net_wt,
        balance_after_kg=new_qty,
        unit_cost_per_kg=float(unit_price_per_kg),
        total_value=total_val,
        reference_type="RECEIPT",
        reference_id=rcpt.id,
        is_simulated=is_simulated,
        performed_by=username,
        reason=f"إذن استلام خامات رقم {rcpt.receipt_number}",
    )
    session.add(txn)

    # Lot traceability: every delivery becomes its own lot with an expiry date derived
    # from the material's shelf life (0 = no expiry tracking for minerals/bags).
    try:
        from pluto_scada.services.lot_service import create_lot_for_receipt

        create_lot_for_receipt(session, receipt=rcpt, material=mat, username=username)
    except Exception as exc:  # a lot failure must never lose the physical receipt
        import logging

        logging.getLogger("pluto.lots").warning(
            "receipt %s stored but its lot was not created: %s", rcpt.receipt_number, exc
        )

    # double-entry: inventory (and recoverable VAT) against the supplier payable.
    # إذن استلام محاكاة لا يمسّ الدفتر الحقيقي: بيانات العرض/الاختبار تبقى خارج GL.
    if not is_simulated:
        try:
            from pluto_scada.services import ledger_service as ledger

            ledger.post_goods_receipt(
                session,
                receipt_id=rcpt.id,
                receipt_number=rcpt.receipt_number,
                receipt_date=str(rcpt.received_at)[:10],
                value=total_val,
                tax_amount=0.0,
                username=username,
            )
        except Exception as exc:  # a posting failure must not lose the physical receipt
            import logging

            logging.getLogger("pluto.ledger").warning(
                "goods receipt %s posted physically but not to the ledger: %s", rcpt.receipt_number, exc
            )

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="RAW_MATERIAL_RECEIPT",
        entity_type="RawMaterialReceipt",
        entity_id=rcpt.receipt_number,
        old_value={"qty_kg": old_qty, "avg_cost": old_cost},
        new_value={
            "net_weight_kg": net_wt,
            "balance_after_kg": new_qty,
            "avg_cost": new_avg,
            "receipt_price_per_kg": float(unit_price_per_kg),
            "reference_price_updated": reference_updated,
        },
    )
    return rcpt


def post_manual_additions(session: Session, batch: ProductionBatch) -> dict[str, Any]:
    """Deduct every manual-additive line of a batch from the raw-material balance.

    The weighing hopper only knows one aggregate weight, so these kilograms used to stay
    on the books forever: stock overstated and the true cost per ton understated. Each
    line is posted exactly once (``inventory_posted``) and can be posted later when the
    operator enters it after the batch already closed.
    """
    rows = session.scalars(
        select(BatchManualAddition).where(
            BatchManualAddition.batch_id == batch.id,
            BatchManualAddition.inventory_posted.is_(False),
        )
    ).all()
    # 2.10.18 — الفعلي هو ما يخصم، والانحراف يُعلَن ولا يُبتلع:
    #   * نقص عن المخطط  → kg أقل تخرج من المخزن، وفرق سالب يُسجَّل (MANUAL_ADD_SHORT).
    #   * زيادة عن المخطط → kg الزائدة **تخرج من المخزن أيضاً** (البضاعة دخلت الخلاط
    #     فعلاً) وتُقيَّد كاستهلاك إضافي في تقرير الانحراف (MANUAL_ADD_OVER) — لا
    #     تُترك في الأرصدة كخامة وهمية ولا تُحمَّل على سعر التركيبة.
    # الغرض أن ترى المحاسبة نفس الرقم الذي رآه المشغّل على الميزان.
    posted: list[dict[str, Any]] = []
    deviations: list[dict[str, Any]] = []
    total_kg = 0.0
    total_cost = 0.0
    total_planned_kg = 0.0
    for row in rows:
        kg = round(float(row.actual_kg or 0.0), 3)
        if kg <= 0:
            continue
        mat = session.get(Material, row.material_id)
        if mat is None:
            continue
        loc = mat.storage_location or "مخزن الخامات الرئيسي"
        stk = get_or_create_raw_stock(session, mat.id, loc, is_simulated=bool(batch.is_simulated))
        unit_cost = stk.avg_cost_per_kg or mat.avg_cost_per_kg or 0.0
        new_bal = round(stk.current_qty_kg - kg, 3)
        stk.current_qty_kg = new_bal
        _flag_negative_stock(session, batch, mat, new_bal, loc)
        cost = round(kg * unit_cost, 2)

        txn = InventoryTransaction(
            txn_number=_gen_code(session, "CON", InventoryTransaction, "txn_number"),
            txn_type="BATCH_MANUAL_ADD_CONSUMPTION",
            material_id=mat.id,
            warehouse_location=loc,
            qty_change_kg=-kg,
            balance_after_kg=new_bal,
            unit_cost_per_kg=unit_cost,
            total_value=-cost,
            reference_type="BATCH",
            reference_id=batch.id,
            is_simulated=bool(batch.is_simulated),
            performed_by=row.operator_name or batch.operator_name or "MANUAL_ADDITION",
            reason=(
                f"استهلاك إضافة يدوية ({mat.name}) لباتشة رقم {batch.batch_number} — "
                f"خطة {row.planned_kg:g} كجم / فعلي {kg:g} كجم"
            ),
        )
        session.add(txn)
        session.flush()
        row.inventory_posted = True
        row.inventory_txn_id = txn.id
        total_kg += kg
        total_cost += cost
        planned_kg = round(float(row.planned_kg or 0.0), 3)
        total_planned_kg += planned_kg
        diff = round(kg - planned_kg, 3)
        if abs(diff) > 0.0005:
            deviations.append(
                {
                    "material": mat.name,
                    "material_id": mat.id,
                    "planned_kg": planned_kg,
                    "actual_kg": kg,
                    "deviation_kg": diff,
                    "kind": "OVER" if diff > 0 else "SHORT",
                }
            )
        posted.append({"material": mat.name, "kg": kg, "cost": cost})

    if posted:
        log_audit(
            session,
            username="system",
            user_role=None,
            action="MANUAL_ADDITIONS_STOCK_POSTED",
            entity_type="ProductionBatch",
            entity_id=batch.batch_number,
            new_value={
                "lines": len(posted),
                "total_kg": round(total_kg, 3),
                "total_cost": round(total_cost, 2),
                "planned_kg": round(total_planned_kg, 3),
                "deviation_kg": round(total_kg - total_planned_kg, 3),
                "deviations": deviations,
            },
            source="INVENTORY_AUTOMATION",
        )
        # 2.10.18 — الانحراف يُكتب في سجل الأحداث أيضاً: من يفتح «الأحداث» يرى
        # «زيادة إضافات» أو «نقص إضافات» بالكيلو والسبب، لا مجرد رقم مخزون تغيّر.
        _record_manual_add_deviation_event(
            session,
            batch=batch,
            posted_kg=total_kg,
            planned_kg=total_planned_kg,
            deviations=deviations,
        )
    return {
        "posted_lines": len(posted),
        "total_kg": round(total_kg, 3),
        "total_cost": round(total_cost, 2),
        "planned_kg": round(total_planned_kg, 3),
        "deviation_kg": round(total_kg - total_planned_kg, 3),
        "deviations": deviations,
    }


def _record_manual_add_deviation_event(
    session: Session,
    *,
    batch: ProductionBatch,
    posted_kg: float,
    planned_kg: float,
    deviations: list[dict[str, Any]],
) -> None:
    """يسجّل فرق الإضافات اليدوية حدثاً مقروءاً + إنذاراً عند الزيادة المفرطة."""
    if not deviations:
        return
    from pluto_scada.db.models import EventHistory

    diff = round(posted_kg - planned_kg, 3)
    over = [d for d in deviations if d["kind"] == "OVER"]
    short = [d for d in deviations if d["kind"] == "SHORT"]
    parts = []
    if over:
        parts.append("زيادة: " + "، ".join(f"{d['material']} +{d['deviation_kg']:g}" for d in over))
    if short:
        parts.append("نقص: " + "، ".join(f"{d['material']} {d['deviation_kg']:g}" for d in short))
    session.add(
        EventHistory(
            event_code="MANUAL_ADD_DEVIATION",
            event_category="PRODUCTION",
            message_ar=(
                f"انحراف إضافات يدوية في باتشة {batch.batch_number}: "
                f"مخطّط {planned_kg:g} كجم / فعلي {posted_kg:g} كجم (فرق {diff:+g} كجم). "
                + " | ".join(parts)
            ),
            source="INVENTORY_AUTOMATION",
            severity="WARNING" if diff > 0 else "INFO",
            is_simulated=bool(batch.is_simulated),
        )
    )


def _flag_negative_stock(session: Session, batch: ProductionBatch, material: Material, balance: float, loc: str) -> None:
    """Consumption is physical: it cannot be blocked, but it must never pass unrecorded.

    The batch is flagged, the reason goes to the operations journal and the audit trail, so
    the negative balance is visible on the dashboard instead of silently corrupting costing.
    """
    if balance >= -1e-9:
        return
    flag = "NEGATIVE_STOCK_CONSUMPTION"
    parts = [p for p in str(batch.data_quality_flag or "").split(",") if p]
    if flag not in parts:
        parts.append(flag)
    batch.data_quality_flag = ",".join(parts)
    session.add(
        EventHistory(
            event_code=flag,
            event_category="INVENTORY",
            message_ar=(
                f"استهلاك خامة {material.name} في الباتشة {batch.batch_number} تجاوز الرصيد المتاح "
                f"({loc}) — الرصيد بعد الخصم {balance:g} كجم. راجع الجرد أو إذن استلام مفقود."
            ),
            source="SYSTEM",
            severity="WARNING",
            is_simulated=bool(batch.is_simulated),
        )
    )
    log_audit(
        session,
        username="system",
        user_role="system",
        action="NEGATIVE_STOCK_CONSUMPTION",
        entity_type="ProductionBatch",
        entity_id=batch.batch_number,
        new_value={"material": material.name, "balance_kg": balance, "location": loc},
    )


def consume_for_completed_batch(session: Session, batch: ProductionBatch) -> dict[str, Any]:
    """
    Deduct actual raw materials and credit finished product ONLY for a verified COMPLETED batch.
    Strictly idempotent via batch.inventory_posted flag.
    """
    if batch.status != "COMPLETED":
        return {"posted": False, "reason": "Batch not in COMPLETED state"}
    if batch.inventory_posted:
        return {"posted": False, "reason": "Inventory already posted for this batch"}
    # تجميد جودة البيانات: أي وسم WEIGHT_* (وزن مفقود / قراءة غير موثوقة / فجوة عداد)
    # يوقف ترحيل المخزن حتى يصحّح المشرف الوزن أو يعتمد القراءة — لا خصم تلقائي
    # ببيانات مشكوك فيها. الأوسمة الأخرى (مثل NEGATIVE_STOCK_CONSUMPTION) لا تمنع الترحيل.
    dq_parts = {p.strip() for p in str(batch.data_quality_flag or "").split(",") if p.strip()}
    held_flags = sorted(f for f in dq_parts if f.startswith("WEIGHT_") or f == "COUNTER_GAP")
    if held_flags:
        return {
            "posted": False,
            "reason": "جودة بيانات الباتشة غير معتمدة (" + ", ".join(held_flags) + ") — يلزم تصحيح/اعتماد المشرف قبل ترحيل المخزن",
        }
    if batch.actual_output_weight_kg <= 0:
        return {"posted": False, "reason": "وزن الباتشة الفعلي غير مُسجَّل — لا يُرحَّل استهلاك بوزن مفترض"}

    is_sim = bool(batch.is_simulated)
    consumed_items: list[dict[str, Any]] = []

    # أسعار أمر التشغيل المجمّدة لحظة إصداره — الباتشة تُكلَّف بها مهما تغيّرت الأسعار بعدها.
    frozen_prices: dict[int, float] = {}
    wo = session.get(WorkOrder, batch.work_order_id) if batch.work_order_id else None
    if wo is not None:
        from pluto_scada.services.costing_service import frozen_material_prices

        frozen_prices = frozen_material_prices(wo)
        # 2.10.16 — كان هنا قراءة `manufacturing_cost_per_ton` من اللقطة
        # المجمّدة ثم **لا تُستخدم أبداً**: تكلفة التحويل تُحمَّل على قائمة
        # الدخل لحظة صرفها (انظر fg_cost أدناه)، فإضافتها لتكلفة المنتج التام
        # تحتسبها مرتين. القراءة حُذفت بدل ترك متغيّر يوهم بأنها محسوبة.

    if batch.recipe_version_id:
        r_items = session.scalars(
            select(RecipeItem).where(RecipeItem.recipe_version_id == batch.recipe_version_id)
        ).all()

        for item in r_items:
            mat = session.get(Material, item.material_id)
            if mat is None:
                continue
            planned_kg = round(batch.target_weight_kg * (item.percentage / 100.0), 3)
            # If this item is dosed by the Oil Pump and a documented oil quantity was measured, use exact oil kg
            if item.dosing_type == "OIL_PUMP" and batch.oil_quantity_kg is not None and batch.oil_quantity_kg > 0:
                actual_kg = round(batch.oil_quantity_kg, 3)
            else:
                actual_kg = round(batch.actual_output_weight_kg * (item.percentage / 100.0), 3)

            if actual_kg <= 0:
                continue

            loc = mat.storage_location or "مخزن الخامات الرئيسي"
            stk = get_or_create_raw_stock(session, mat.id, loc, is_simulated=is_sim)
            unit_cost = (
                frozen_prices.get(mat.id)
                or stk.avg_cost_per_kg
                or mat.avg_cost_per_kg
                or item.unit_cost_snapshot
                or 0.0
            )
            new_bal = round(stk.current_qty_kg - actual_kg, 3)
            stk.current_qty_kg = new_bal
            _flag_negative_stock(session, batch, mat, new_bal, loc)
            cost_total = round(actual_kg * unit_cost, 2)

            txn = InventoryTransaction(
                txn_number=_gen_code(session, "CON", InventoryTransaction, "txn_number"),
                txn_type="BATCH_CONSUMPTION",
                material_id=mat.id,
                warehouse_location=loc,
                qty_change_kg=-actual_kg,
                balance_after_kg=new_bal,
                unit_cost_per_kg=unit_cost,
                total_value=-cost_total,
                reference_type="BATCH",
                reference_id=batch.id,
                is_simulated=is_sim,
                performed_by=batch.operator_name or "PLC_HISTORIAN",
                reason=f"استهلاك فعلي لباتشة إنتاج موثقة رقم {batch.batch_number}",
            )
            session.add(txn)
            session.flush()

            bc = BatchConsumption(
                batch_id=batch.id,
                material_id=mat.id,
                planned_qty_kg=planned_kg,
                actual_qty_kg=actual_kg,
                unit_cost_per_kg=unit_cost,
                total_cost=cost_total,
                inventory_txn_id=txn.id,
                dosing_type=item.dosing_type,
            )
            session.add(bc)
            session.flush()

            # Consume the kilograms from the soonest-expiring usable lots (FEFO), so a bag
            # can never expire in the corner while a fresh pallet is opened in front of it.
            try:
                from pluto_scada.services.lot_service import consume_lots_fefo

                lots = consume_lots_fefo(
                    session, material_id=mat.id, qty_kg=actual_kg, warehouse_location=loc
                )
                if lots["consumed"]:
                    bc.lot_breakdown = ",".join(
                        f"{c['lot_number']}:{c['qty_kg']}" for c in lots["consumed"]
                    )[:255]
            except Exception as exc:
                import logging

                logging.getLogger("pluto.lots").warning(
                    "batch %s consumed %.3f kg of %s without lot allocation: %s",
                    batch.batch_number, actual_kg, mat.name, exc,
                )
            consumed_items.append({"material": mat.name, "actual_kg": actual_kg, "cost": cost_total})

    # Manual additives are physical kilograms too: deduct them from their own silos/bags.
    manual = post_manual_additions(session, batch)

    # Credit Finished Product Inventory if linked to a Recipe
    if batch.recipe_id:
        wh = "مخزن المنتج التام"
        materials_cost = round(sum(float(item["cost"]) for item in consumed_items), 2)
        # المنتج التام يُقيَّم بتكلفة خاماته الفعلية. تكلفة التحويل (عمالة/كهرباء/صيانة) تُحمَّل
        # على قائمة الدخل لحظة صرفها، فإضافتها هنا كانت تحتسبها مرتين — مرة كمصروف ومرة داخل
        # تكلفة المبيعات. `manufacturing_cost_per_ton` يبقى للتسعير وعرض تكلفة الطن.
        fg_cost = materials_cost
        qty = round(batch.actual_output_weight_kg, 3)
        fp = FinishedProduct(
            product_code=f"FP-{batch.batch_number}",
            recipe_id=batch.recipe_id,
            batch_id=batch.id,
            work_order_id=batch.work_order_id,
            customer_id=batch.customer_id,
            production_date=batch.production_date,
            quantity_kg=qty,
            cost_total=fg_cost,
            unit_cost_per_kg=round(fg_cost / qty, 4) if qty > 0 else 0.0,
            warehouse_location=wh,
            delivery_status="IN_STOCK",
            is_simulated=is_sim,
        )
        session.add(fp)
        if not is_sim:
            # باتشة محاكاة: الرصيد والحالة يُسجَّلان، والدفتر الحقيقي لا يتلوّث.
            try:
                from pluto_scada.services import ledger_service as ledger

                ledger.post_batch_cost(
                    session,
                    batch_id=batch.id,
                    batch_number=batch.batch_number,
                    entry_date=batch.production_date,
                    cost=fg_cost,
                )
            except Exception as exc:
                import logging

                logging.getLogger("pluto.ledger").warning(
                    "batch %s completed but its cost was not posted to the ledger: %s",
                    batch.batch_number, exc,
                )

        fstk = get_or_create_finished_stock(session, batch.recipe_id, wh, is_simulated=is_sim)
        fstk.available_qty_kg = round(fstk.available_qty_kg + batch.actual_output_weight_kg, 3)
        fstk.total_produced_kg = round(fstk.total_produced_kg + batch.actual_output_weight_kg, 3)

    batch.inventory_posted = True
    try:
        from pluto_scada.services.mrp_service import consume_reservations_for_completed_batch

        consume_reservations_for_completed_batch(session, batch)
    except Exception:
        import logging

        logging.getLogger("pluto.mrp").warning("reservations not consumed for batch %s", batch.batch_number)
    return {"posted": True, "consumed_items": consumed_items, "manual_additions": manual}


def reverse_inventory_transaction(
    session: Session,
    *,
    txn_id: int,
    reason: str,
    username: str,
    user_role: str,
) -> InventoryTransaction:
    """
    Reverse an approved inventory transaction via a documented counter-entry.
    Never deletes historical financial/inventory records!
    """
    if not reason or len(reason.strip()) < 3:
        raise ValueError("يجب كتابة سبب موثق لعملية القيد العكسي")

    orig = session.get(InventoryTransaction, txn_id)
    if orig is None:
        raise ValueError("الحركة المخزنية غير موجودة")
    if orig.is_reversed:
        raise ValueError("تم عمل قيد عكسي لهذه الحركة مسبقاً")
    if orig.txn_type == "REVERSAL":
        raise ValueError("لا يمكن عكس حركة عكسية مباشرة")

    stk = get_or_create_raw_stock(session, orig.material_id, orig.warehouse_location, is_simulated=orig.is_simulated)
    rev_delta = round(-orig.qty_change_kg, 3)
    new_bal = round(stk.current_qty_kg + rev_delta, 3)
    stk.current_qty_kg = new_bal
    orig.is_reversed = True

    if orig.reference_type == "RECEIPT" and orig.reference_id:
        rcpt = session.get(RawMaterialReceipt, orig.reference_id)
        if rcpt:
            rcpt.status = "REVERSED"
            # The supplier no longer owes us goods: reverse the payable entry as well, so
            # stock and accounts payable can never drift apart.
            try:
                from pluto_scada.services import ledger_service as ledger

                for entry in session.scalars(
                    select(JournalEntry).where(
                        JournalEntry.source_type == "GOODS_RECEIPT",
                        JournalEntry.source_id == rcpt.id,
                    )
                ).all():
                    ledger.reverse_entry(
                        session, entry, reason=f"عكس إذن الاستلام {rcpt.receipt_number}", username=username
                    )
            except Exception as exc:
                import logging

                logging.getLogger("pluto.ledger").warning(
                    "receipt %s reversed physically but not in the ledger: %s", orig.reference_id, exc
                )

    rev_txn = InventoryTransaction(
        txn_number=_gen_code(session, "REV", InventoryTransaction, "txn_number"),
        txn_type="REVERSAL",
        material_id=orig.material_id,
        warehouse_location=orig.warehouse_location,
        qty_change_kg=rev_delta,
        balance_after_kg=new_bal,
        unit_cost_per_kg=orig.unit_cost_per_kg,
        total_value=round(-orig.total_value, 2),
        reference_type=orig.reference_type,
        reference_id=orig.reference_id,
        reversal_of_id=orig.id,
        is_simulated=orig.is_simulated,
        performed_by=username,
        reason=f"قيد عكسي للحركة {orig.txn_number}: {reason.strip()}",
    )
    session.add(rev_txn)
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="INVENTORY_REVERSAL",
        entity_type="InventoryTransaction",
        entity_id=orig.txn_number,
        old_value={"qty_change_kg": orig.qty_change_kg},
        new_value={"reversal_txn": rev_txn.txn_number, "balance_after_kg": new_bal, "reason": reason},
    )
    return rev_txn


def record_stock_adjustment_or_count(
    session: Session,
    *,
    material_id: int,
    warehouse_location: str,
    mode: str,  # ADJUSTMENT | PHYSICAL_COUNT
    qty_value_kg: float,
    reason: str,
    username: str,
    user_role: str,
    is_simulated: bool = False,
    txn_date: Optional[str] = None,
) -> InventoryTransaction:
    if not reason or len(reason.strip()) < 3:
        raise ValueError("يجب ذكر سبب التسوية أو محضر الجرد الفعلي")

    # تاريخ المستند الفعلي: محضر جرد 30 سبتمبر لا يُسجَّل في تاريخ إدخاله.
    txn_dt = None
    if txn_date:
        from pluto_scada.timeutil import parse_document_datetime

        try:
            txn_dt = parse_document_datetime(txn_date, "تاريخ التسوية")
        except ValueError as exc:
            raise ValueError(str(exc)) from exc
    stk = get_or_create_raw_stock(session, material_id, warehouse_location, is_simulated=is_simulated)
    old_bal = stk.current_qty_kg
    if mode == "PHYSICAL_COUNT":
        if qty_value_kg < 0:
            raise ValueError("رصيد الجرد الفعلي لا يمكن أن يكون سالباً")
        delta = round(float(qty_value_kg) - old_bal, 3)
        new_bal = round(float(qty_value_kg), 3)
    else:
        delta = round(float(qty_value_kg), 3)
        new_bal = round(old_bal + delta, 3)
        if new_bal < 0:
            raise ValueError("لا يمكن أن يؤدي التعديل إلى رصيد سالب")

    stk.current_qty_kg = new_bal
    txn = InventoryTransaction(
        txn_number=_gen_code(session, "INV" if mode == "PHYSICAL_COUNT" else "ADJ", InventoryTransaction, "txn_number"),
        txn_type=mode,
        material_id=material_id,
        warehouse_location=warehouse_location,
        qty_change_kg=delta,
        balance_after_kg=new_bal,
        unit_cost_per_kg=stk.avg_cost_per_kg,
        total_value=round(delta * stk.avg_cost_per_kg, 2),
        reference_type=mode,
        is_simulated=is_simulated,
        performed_by=username,
        reason=reason.strip(),
    )
    if txn_dt is not None:
        txn.created_at = txn_dt
    session.add(txn)
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action=f"STOCK_{mode}",
        entity_type="RawMaterialStock",
        entity_id=f"{material_id}:{warehouse_location}",
        old_value={"balance_kg": old_bal},
        new_value={"delta_kg": delta, "balance_kg": new_bal, "reason": reason},
    )

    # 2.10.6 — كل تغيير في كمية المخزون يجب أن يظهر في دفتر الأستاذ.
    #
    # كان هذا الموضع يغيّر رصيد المخزون **دون أي قيد**، فانفصلت الأصول عن الدفاتر:
    # رصيد المخزون الافتتاحي (615,110.00) وفروق الجرد الفعلي (−75,351.01) لم تُقيَّد
    # يوماً، فصار مخزون جدول الخامات 11,586,880.43 مقابل 11,047,161.70 في حساب 1200 —
    # فرق 539,718.73 جنيهاً لا يُفسَّر، وميزان المراجعة يُوازن وهو يحمل أصلاً ناقصاً.
    #
    # القيد: زيادة المخزون تُقابَل بأرباح محتجزة (تصحيح افتتاحي في بداية النشاط)،
    # والعجز يُحمَّل على حساب فروق المخزون 5910. لا يُحمَّل على تكلفة المبيعات لأن
    # الفرق قد يكون سرقة أو تلفاً أو خطأ وزن — ولكلٍّ مسؤوليته. ولا على 5900 لأنه
    # مخصّص لعجز النقدية (أمين الخزينة)، والمخزون مسؤولية أمين المخزن.
    value = float(txn.total_value or 0.0)
    if abs(value) >= 0.01:
        qty_txt = f"{delta:,.3f} كجم"
        what = "جرد فعلي" if mode == "PHYSICAL_COUNT" else "تسوية مخزون"
        entry = ledger.post_entry(
            session,
            entry_date=str(txn.created_at or local_now())[:10],
            description=f"{what} — {qty_txt} ({reason.strip()[:80]})",
            lines=(
                [(ledger.RAW_INVENTORY, value, 0.0), (ledger.RETAINED_EARNINGS, 0.0, value)]
                if value > 0
                else [(ledger.INVENTORY_VARIANCE, -value, 0.0), (ledger.RAW_INVENTORY, 0.0, -value)]
            ),
            source_type="INVENTORY_ADJUSTMENT",
            source_id=txn.id,
            reference=txn.txn_number,
            username=username,
        )
        txn.reference_id = entry.id if entry else None
        session.flush()

    return txn


def create_delivery_order(
    session: Session,
    *,
    customer_id: int,
    recipe_id: int,
    delivered_qty_kg: float,
    work_order_id: int | None = None,
    sales_invoice_id: int | None = None,
    warehouse_location: str = "مخزن المنتج التام",
    vehicle_number: str | None = None,
    driver_name: str | None = None,
    notes: str | None = None,
    username: str = "warehouse",
    user_role: str = "warehouse",
    is_simulated: bool = False,
) -> DeliveryOrder:
    qty = round(float(delivered_qty_kg), 3)
    if qty <= 0:
        raise ValueError("الكمية المسلّمة يجب أن تكون أكبر من صفر")

    fstk = get_or_create_finished_stock(session, recipe_id, warehouse_location, is_simulated=is_simulated)
    if qty > round(fstk.available_qty_kg + 1e-6, 3):
        raise ValueError(
            f"الكمية المطلوبة للتسليم ({qty} كجم) تتجاوز الرصيد المتاح بمخزن المنتج التام ({fstk.available_qty_kg} كجم)"
        )

    rem_order_kg: float | None = None
    if work_order_id is not None:
        wo = session.get(WorkOrder, work_order_id)
        if wo is None:
            raise ValueError("أمر التشغيل المحدد غير موجود")
        if wo.recipe_id != recipe_id or wo.customer_id not in (None, customer_id):
            raise ValueError("أمر التشغيل لا يخص هذا العميل والمنتج")
        max_deliverable = round(max(wo.actual_produced_kg, wo.total_required_kg) - wo.delivered_kg, 3)
        allowed_produced = round(wo.actual_produced_kg - wo.delivered_kg, 3)
        if qty > allowed_produced + 1e-6:
            raise ValueError(
                f"الكمية المسلمة ({qty} كجم) تتجاوز الإنتاج الفعلي المتاح للتسليم في الطلبية ({allowed_produced} كجم)"
            )
        if qty > max_deliverable + 1e-6:
            raise ValueError("الكمية تتجاوز المتبقي في الطلبية")
        wo.delivered_kg = round(wo.delivered_kg + qty, 3)
        rem_order_kg = round(max(0.0, wo.total_required_kg - wo.delivered_kg), 3)

    running = fstk.available_qty_kg
    fstk.available_qty_kg = round(running - qty, 3)
    fstk.total_delivered_kg = round(fstk.total_delivered_kg + qty, 3)

    d_ord = DeliveryOrder(
        delivery_number=_gen_code(session, "DLV", DeliveryOrder, "delivery_number"),
        site_id=site_default_id(session),
        customer_id=customer_id,
        work_order_id=work_order_id,
        vehicle_number=vehicle_number,
        driver_name=driver_name,
        total_delivered_kg=qty,
        remaining_order_kg=rem_order_kg,
        sales_invoice_id=sales_invoice_id,
        status="APPROVED",
        created_by=username,
        is_simulated=is_simulated,
        notes=notes,
    )
    session.add(d_ord)
    session.flush()

    session.add(
        DeliveryItem(
            delivery_order_id=d_ord.id,
            recipe_id=recipe_id,
            warehouse_location=warehouse_location,
            delivered_qty_kg=qty,
        )
    )

    # Finished goods get their own movement ledger: every delivered kilogram is traced to
    # the batch it came from, the delivery note and (when present) the invoice.
    remaining = qty
    lots = session.scalars(
        select(FinishedProduct)
        .where(
            FinishedProduct.recipe_id == recipe_id,
            FinishedProduct.is_simulated == is_simulated,
            FinishedProduct.warehouse_location == warehouse_location,
            *([FinishedProduct.work_order_id == work_order_id] if work_order_id else []),
            # PARTIAL = part of the lot already invoiced but still in the warehouse: it
            # remains deliverable, which is exactly what this allocation is about.
            FinishedProduct.sales_status.in_(("IN_STOCK", "INVOICED", "PARTIAL")),
        )
        .order_by(FinishedProduct.production_date, FinishedProduct.id)
    ).all()
    for lot in lots:
        if remaining <= 1e-6:
            break
        issued_so_far = float(
            session.scalar(
                select(func.coalesce(func.sum(FinishedProductMovement.qty_change_kg), 0.0)).where(
                    FinishedProductMovement.finished_product_id == lot.id,
                    FinishedProductMovement.movement_type.in_(("FG_ISSUE", "FG_RETURN")),
                )
            )
            or 0.0
        )
        available = round(float(lot.quantity_kg or 0.0) + issued_so_far, 3)
        if available <= 1e-6:
            continue
        take = round(min(remaining, available), 3)
        session.add(
            FinishedProductMovement(
                movement_number=_gen_code(session, "FGM", FinishedProductMovement, "movement_number"),
                finished_product_id=lot.id,
                recipe_id=recipe_id,
                warehouse_location=warehouse_location,
                movement_type="FG_ISSUE",
                qty_change_kg=-take,
                balance_after_kg=round(running - take, 3),
                delivery_id=d_ord.id,
                invoice_id=sales_invoice_id,
                is_simulated=is_simulated,
                performed_by=username,
                reason=f"صرف بموجب إذن التسليم {d_ord.delivery_number}",
            )
        )
        running = round(running - take, 3)
        remaining = round(remaining - take, 3)
        lot.delivery_status = "DELIVERED" if available - take <= 1e-6 else "PARTIAL"

    if remaining > 1e-6:
        # Legacy stock without per-batch lots still needs a traceable line.
        session.add(
            FinishedProductMovement(
                movement_number=_gen_code(session, "FGM", FinishedProductMovement, "movement_number"),
                finished_product_id=None,
                recipe_id=recipe_id,
                warehouse_location=warehouse_location,
                movement_type="FG_ISSUE",
                qty_change_kg=-remaining,
                balance_after_kg=round(running - remaining, 3),
                delivery_id=d_ord.id,
                invoice_id=sales_invoice_id,
                is_simulated=is_simulated,
                performed_by=username,
                reason=f"صرف رصيد مجمّع (بلا دفعات مسجلة) — إذن {d_ord.delivery_number}",
            )
        )
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CREATE_DELIVERY_ORDER",
        entity_type="DeliveryOrder",
        entity_id=d_ord.delivery_number,
        new_value={"customer_id": customer_id, "recipe_id": recipe_id, "delivered_qty_kg": qty},
    )
    return d_ord


def cancel_delivery_order(
    session: Session,
    *,
    delivery_id: int,
    reason: str,
    username: str,
    user_role: str,
) -> DeliveryOrder:
    """Cancel a delivery note: give the product back to the yard and free the order balance."""
    if not reason or len(reason.strip()) < 3:
        raise ValueError("يجب كتابة سبب موثق لإلغاء إذن التسليم")

    d = session.get(DeliveryOrder, delivery_id)
    if d is None:
        raise ValueError("إذن التسليم غير موجود")
    if d.status == "CANCELLED":
        raise ValueError("إذن التسليم ملغى بالفعل")

    item = d.items[0] if d.items else None
    if item is None:
        raise ValueError("إذن التسليم بلا بنود — لا يمكن إلغاؤه آلياً")

    fstk = get_or_create_finished_stock(session, item.recipe_id, item.warehouse_location, is_simulated=d.is_simulated)
    running = fstk.available_qty_kg
    fstk.available_qty_kg = round(running + float(item.delivered_qty_kg or 0.0), 3)
    fstk.total_delivered_kg = round(max(0.0, fstk.total_delivered_kg - float(item.delivered_qty_kg or 0.0)), 3)

    # Mirror the issue rows so the finished-goods ledger balances exactly.
    for mv in session.scalars(
        select(FinishedProductMovement).where(
            FinishedProductMovement.delivery_id == d.id, FinishedProductMovement.movement_type == "FG_ISSUE"
        ).order_by(FinishedProductMovement.id)
    ).all():
        running = round(running - mv.qty_change_kg, 3)
        session.add(
            FinishedProductMovement(
                movement_number=_gen_code(session, "FGM", FinishedProductMovement, "movement_number"),
                finished_product_id=mv.finished_product_id,
                recipe_id=mv.recipe_id,
                warehouse_location=mv.warehouse_location,
                movement_type="FG_RETURN",
                qty_change_kg=round(-mv.qty_change_kg, 3),
                balance_after_kg=running,
                delivery_id=d.id,
                invoice_id=mv.invoice_id,
                is_simulated=d.is_simulated,
                performed_by=username,
                reason=f"إلغاء إذن التسليم {d.delivery_number}: {reason.strip()}",
            )
        )
        lot = session.get(FinishedProduct, mv.finished_product_id) if mv.finished_product_id else None
        if lot is not None:
            session.flush()
            net = -float(session.scalar(select(func.sum(FinishedProductMovement.qty_change_kg)).where(
                FinishedProductMovement.finished_product_id == lot.id,
                FinishedProductMovement.movement_type.in_(("FG_ISSUE", "FG_RETURN")))) or 0)
            lot.delivery_status = "IN_STOCK" if net <= 0.001 else ("DELIVERED" if net >= lot.quantity_kg - 0.001 else "PARTIAL")

    if d.work_order_id:
        wo = session.get(WorkOrder, d.work_order_id)
        if wo is not None:
            wo.delivered_kg = round(max(0.0, wo.delivered_kg - float(d.total_delivered_kg or 0.0)), 3)

    d.status = "CANCELLED"
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CANCEL_DELIVERY_ORDER",
        entity_type="DeliveryOrder",
        entity_id=d.delivery_number,
        old_value={"total_delivered_kg": d.total_delivered_kg},
        new_value={"status": "CANCELLED", "reason": reason, "returned_to_stock_kg": item.delivered_qty_kg},
    )
    return d


def invoiced_kg_by_lot(session: Session, fp_ids: list[int]) -> dict[int, float]:
    """Net unavailable-for-sale kg: live invoices less linked, restocked credit notes.

    Physical deliveries use their own movement ledger. A damaged/unlinked return
    is not evidence of additional sellable stock.
    """
    if not fp_ids:
        return {}
    rows = session.execute(
        select(SalesInvoiceItem.finished_product_id, func.coalesce(func.sum(SalesInvoiceItem.qty_kg), 0.0))
        .join(SalesInvoice, SalesInvoice.id == SalesInvoiceItem.invoice_id)
        .where(SalesInvoiceItem.finished_product_id.in_(fp_ids), SalesInvoice.status != "CANCELLED")
        .group_by(SalesInvoiceItem.finished_product_id)
    ).all()
    sold = {int(fp_id): float(qty or 0.0) for fp_id, qty in rows}
    returned = session.execute(
        select(SalesReturnItem.finished_product_id, func.sum(SalesReturnItem.qty_kg))
        .join(SalesReturn, SalesReturn.id == SalesReturnItem.return_id)
        .join(SalesInvoice, SalesInvoice.id == SalesReturn.invoice_id)
        .where(SalesReturnItem.finished_product_id.in_(fp_ids), SalesReturn.restock.is_(True),
               SalesReturn.status != "CANCELLED", SalesInvoice.status != "CANCELLED")
        .group_by(SalesReturnItem.finished_product_id)
    )
    for fp_id, qty in returned:
        sold[fp_id] = max(0.0, sold.get(fp_id, 0.0) - float(qty))
    return sold
