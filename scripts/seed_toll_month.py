"""زرع شهر كامل من بيانات التصنيع لدى الغير — كل السيناريوهات، أرقام حقيقية في الداتابيز.

الفكرة: كل رقم في الشاشة يجب أن يكون له مستند في الداتابيز يمكن فتحه وتعديله، ولا شيء يُحسب
في الواجهة. هذا السكربت يكتب **بيانات فعلية** عبر خدمات النظام نفسها (لا إدخال مباشر في
الجداول)، لذلك تمرّ بنفس القيود والقيود المحاسبية التي يمرّ بها المستخدم.

    python scripts/seed_toll_month.py [--days 30] [--purge]

بيانات الزرع موسومة بـ `SEED_TOLL` في ملاحظات/سجلات المستندات، ويحذفها
`python scripts/seed_toll_month.py --purge` كاملة (أوامر، إيصالات، فواتير، …).
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from pluto_scada.db.engine import db_session  # noqa: E402
from pluto_scada.db.models import (  # noqa: E402
    Customer,
    CustomerFinishedDelivery,
    CustomerFinishedGoods,
    CustomerMaterial,
    CustomerMaterialIssue,
    CustomerMaterialReceipt,
    Material,
    RawMaterialReceipt,
    SalesInvoice,
    Supplier,
    TollCollection,
    TollFeeInvoice,
    TollFeePayment,
    TollMaterialSupply,
    TollWorkOrder,
)
from pluto_scada.services import toll_service  # noqa: E402
from pluto_scada.services.code_generator import ensure_unique_code  # noqa: E402
from pluto_scada.services.recipe_service import create_recipe  # noqa: E402

TAG = "SEED_TOLL"
DAY = timedelta(days=1)


def _existing(session, model, **filters):
    return session.scalar(select(model).filter_by(**filters))


def _material(session, code_hint: str, name: str, cost: float) -> Material:
    from pluto_scada.db.models import MaterialCategory

    mat = session.scalar(select(Material).where(Material.name == name))
    if mat is not None:
        return mat
    cat = session.scalar(select(MaterialCategory).limit(1))
    mat = Material(
        code=ensure_unique_code(session, Material, "code", None, "MAT", width=4),
        name=name,
        category_id=cat.id if cat else None,
        unit="كجم",
        min_stock_kg=2000.0,
        avg_cost_per_kg=cost,
        is_active=True,
    )
    session.add(mat)
    session.flush()
    return mat


def seed(days: int) -> None:
    with db_session() as session:
        start = (datetime.now() - timedelta(days=days)).replace(hour=7, minute=30, second=0, microsecond=0)

        # ------------------------------------------------------------------ #
        # 1) خامات المصنع (تُشترى من موردين = مخزون المصنع)
        # ------------------------------------------------------------------ #
        soy = _material(session, "SOY", "صويا مقطوع 46% — موسم 2026", 24.50)
        maize = _material(session, "MAZ", "ذرة صفراء — موسم 2026", 14.20)
        bran = _material(session, "BRN", "نخالة قمح", 9.80)

        supplier = session.scalar(select(Supplier).where(Supplier.name == "شركة الدلتا لتجارة الحبوب"))
        if supplier is None:
            supplier = Supplier(
                code=ensure_unique_code(session, Supplier, "code", None, "SUP", width=4),
                name="شركة الدلتا لتجارة الحبوب",
                phone="0403334455",
                is_active=True,
            )
            session.add(supplier)
            session.flush()

        # ------------------------------------------------------------------ #
        # 2) عملاء تصنيع لدى الغير
        # ------------------------------------------------------------------ #
        customers = {}
        for name, ctype in (
            ("مزرعة النيل للدواجن", "TOLL"),
            ("شركة الأمل للإنتاج الحيواني", "TOLL"),
            # عميل أمانته صغيرة عن طلبه — سيناريو «تغطية العجز من مخزون المصنع»
            ("مصنع الوادي للأعلاف", "TOLL"),
        ):
            c = session.scalar(select(Customer).where(Customer.name == name))
            if c is None:
                c = Customer(
                    code=ensure_unique_code(session, Customer, "code", None, "CUS", width=4),
                    name=name,
                    customer_type=ctype,
                    phone="01001234567" if "النيل" in name else "01112345678",
                    account_status="ACTIVE",
                    credit_limit=500_000.0,
                    payment_terms_days=30,
                )
                session.add(c)
                session.flush()
            customers[name] = c
        nile = customers["مزرعة النيل للدواجن"]
        amal = customers["شركة الأمل للإنتاج الحيواني"]
        wadi = customers["مصنع الوادي للأعلاف"]

        # ------------------------------------------------------------------ #
        # 3) أذون استلام أمانة — بموازين وسيارات وأسعار معلنة (وبعضها بلا سعر)
        # ------------------------------------------------------------------ #
        receipt_plan = [
            # (عميل, خامة, يوم, قائم, فارغ, سعر, سيارة, سائق)
            (nile, soy, 1, 24_180, 12_180, 24.10, "4821 أ ب ج", "سيد الشرقاوي"),
            (nile, soy, 6, 18_460, 6_460, 24.35, "9137 ر ن ق", "محمد عبد الله"),
            (nile, maize, 8, 15_240, 5_240, 14.10, "4821 أ ب ج", "سيد الشرقاوي"),
            (amal, soy, 4, 30_320, 15_320, 24.00, "7742 م ن ر", "أحمد الجندي"),
            (amal, soy, 12, 12_780, 2_780, None, "1188 ب ج ح", "طارق سعيد"),
            (amal, bran, 10, 6_040, 1_040, 9.75, "1188 ب ج ح", "طارق سعيد"),
            (amal, maize, 9, 22_350, 2_350, 14.05, "7742 م ن ر", "أحمد الجندي"),
            (nile, soy, 18, 21_500, 9_500, 24.60, "5540 أ ب ج", "سيد الشرقاوي"),
            (nile, bran, 11, 9_260, 1_260, 9.70, "5540 أ ب ج", "سيد الشرقاوي"),
            (nile, maize, 16, 18_400, 4_400, 14.25, "9137 ر ن ق", "محمد عبد الله"),
            # عميل الأمانة الصغيرة: 2 طن صويا فقط
            (wadi, soy, 5, 3_200, 1_200, 24.20, "3311 و أ ع", "حسن عابد"),
        ]
        for cust, mat, day, gross, tare, price, vehicle, driver in receipt_plan:
            when = start + day * DAY
            toll_service.receive(
                session,
                customer_id=cust.id,
                material_id=mat.id,
                qty_kg=gross - tare,
                received_at=when.strftime("%Y-%m-%d"),
                vehicle_number=vehicle,
                driver_name=driver,
                gross_weight_kg=gross,
                tare_weight_kg=tare,
                unit_price_per_kg=price,
                note=TAG,
                username="seed",
            )

        # ------------------------------------------------------------------ #
        # 4) استلامات مورد لمخزون المصنع (لتغطية العجز وللمبيعات)
        # ------------------------------------------------------------------ #
        from pluto_scada.services.inventory_service import create_raw_material_receipt

        for mat, day, gross, tare, price in (
            (soy, 2, 32_000, 12_000, 24.40),
            (maize, 3, 26_000, 6_000, 14.15),
            (bran, 3, 17_000, 5_000, 9.85),
        ):
            create_raw_material_receipt(
                session,
                supplier_id=supplier.id,
                material_id=mat.id,
                gross_weight_kg=gross,
                tare_weight_kg=tare,
                unit_price_per_kg=price,
                vehicle_number="9921 ن ت ص",
                driver_name="محمود فتحي",
                supplier_invoice=f"INV-{mat.code}-{day}",
                warehouse_location="مخزن الخامات الرئيسي",
                notes=TAG,
                username="seed",
                user_role="system_admin",
            )

        # ------------------------------------------------------------------ #
        # 5) تركيبات قياسية معتمدة (السجل الوحيد للتركيبات)
        # ------------------------------------------------------------------ #
        from pluto_scada.db.models import Recipe

        recipes = {}
        for name, mat_mix in (
            ("تركيبة بادي 23% بروتين — أمانة", [(soy, 62.0), (maize, 30.0), (bran, 8.0)]),
            ("تركيبة نامي 21% بروتين — أمانة", [(soy, 55.0), (maize, 37.0), (bran, 8.0)]),
        ):
            rec = session.scalar(select(Recipe).where(Recipe.name == name))
            if rec is None:
                rec = create_recipe(
                    session,
                    code=None,
                    name=name,
                    description=TAG,
                    batch_size_kg=1000.0,
                    mix_time_s=180,
                    oil_enabled=False,
                    oil_delay_s=0,
                    oil_duration_s=0,
                    manual_add_enabled=False,
                    items=[{"material_id": m.id, "percentage": pct} for m, pct in mat_mix],
                    username="seed",
                    user_role="system_admin",
                )
            recipes[name] = rec.id

        # ------------------------------------------------------------------ #
        # 6) أوامر التصنيع — كل سيناريو: منتج كامل، عجز مغطى، عجز متوقف، بلا إنتاج
        # ------------------------------------------------------------------ #
        order_plan = [
            # (عميل, تركيبة, كجم مطلوب, أجر/كجم, يوم, سياسة)
            (nile, "تركيبة بادي 23% بروتين — أمانة", 5_000, 0.85, 5, "CUSTOMER_ONLY"),
            (nile, "تركيبة بادي 23% بروتين — أمانة", 8_000, 0.85, 13, "PLANT_COVERS"),
            (amal, "تركيبة نامي 21% بروتين — أمانة", 12_000, 0.90, 7, "CUSTOMER_ONLY"),
            (amal, "تركيبة نامي 21% بروتين — أمانة", 6_000, 0.90, 15, "PLANT_COVERS"),
            (nile, "تركيبة نامي 21% بروتين — أمانة", 4_000, 0.80, 22, "CUSTOMER_ONLY"),
            # 8 أطنان وأمانته 2 طن صويا فقط → المصنع يغطي الفرق ويُسجَّل بسعره (غير مفوتر بعد)
            (wadi, "تركيبة بادي 23% بروتين — أمانة", 8_000, 0.88, 17, "PLANT_COVERS"),
        ]
        created_orders = []
        for cust, recipe_name, qty, fee, day, policy in order_plan:
            when = (start + day * DAY).strftime("%Y-%m-%d")
            order = toll_service.create_work_order(
                session,
                customer_id=cust.id,
                recipe_id=recipes[recipe_name],
                qty_required_kg=qty,
                fee_per_kg=fee,
                coverage_policy=policy,
                note=TAG,
                username="seed",
            )
            if hasattr(order, "released_at"):
                order.released_at = datetime.strptime(when, "%Y-%m-%d")
            session.flush()
            created_orders.append(order)

        # إنتاج فعلي لكل أمر — الاستهلاك من التركيبة نفسها (±2% واقعي)
        stop_idx = 4  # أمر يبقى بلا إنتاج عمداً (RELEASED) لاختبار الشاشات
        for idx, order in enumerate(created_orders):
            if idx == stop_idx:
                continue
            if idx == 3:  # السيناريو الرابع: سياسة تغطية مع عجز فعلي كبير
                produced = float(order.qty_required_kg)
                items = _planned_items(session, order)
            else:
                produced = round(float(order.qty_required_kg) * 0.995, 3)
                items = _planned_items(session, order, scale=0.998)
            try:
                tol  = toll_service.produce(  # noqa: F841
                    session,
                    work_order_id=order.id,
                    produced_kg=produced,
                    actual_items=items,
                    batch_ref=f"B-{(start + timedelta(days=5 + idx * 4)).strftime('%Y%m%d')}-{idx + 1:02d}",
                    username="seed",
                )
            except ValueError as exc:
                print(f"  ! إنتاج {order.order_number} لم يُسجَّل: {exc}")

        # ------------------------------------------------------------------ #
        # 6ب) إرجاع تواريخ الإنتاج إلى الشهر الماضي — كل حركة على يومها الحقيقي
        #     (الخدمة تسجّل «الآن» كما في التشغيل الحقيقي؛ الزرع يوثّق الشهر بأثره)
        # ------------------------------------------------------------------ #
        for idx, order in enumerate(created_orders):
            if idx == 4:
                continue
            stamp = (start + timedelta(days=5 + idx * 4, hours=3)).replace(minute=15, second=0, microsecond=0)
            for issue in session.scalars(
                select(CustomerMaterialIssue).where(CustomerMaterialIssue.toll_work_order_id == order.id)
            ).all():
                issue.issued_at = stamp
            for sup in session.scalars(
                select(TollMaterialSupply).where(TollMaterialSupply.toll_work_order_id == order.id)
            ).all():
                sup.supplied_at = stamp
            order.produced_at = stamp
            order.released_at = stamp - timedelta(days=1)
            for fg in session.scalars(
                select(CustomerFinishedGoods).where(CustomerFinishedGoods.toll_work_order_id == order.id)
            ).all():
                fg.produced_at = stamp
        session.flush()

        # ------------------------------------------------------------------ #
        # 7) تسليم جزء من المنتج التام للعميل (ملكية العميل تنتقل بالاستلام)
        # ------------------------------------------------------------------ #
        for fg in session.scalars(select(CustomerFinishedGoods)).all():
            if fg.qty_remaining_kg >= 1_000:
                res = toll_service.deliver_finished(
                    session,
                    finished_id=fg.id,
                    qty_kg=round(fg.qty_remaining_kg * 0.6, 3),
                    delivered_at=(fg.produced_at + timedelta(days=3)).replace(hour=9, minute=40),
                    note=TAG,
                    username="seed",
                )

        # ------------------------------------------------------------------ #
        # 8) أجرة تصنيع واحدة لكل عميل (لا فاتورة لكل خامة/باتشة)
        # ------------------------------------------------------------------ #
        for cust in (nile, amal):
            produced = sum(
                float(o.qty_produced_kg)
                for o in session.scalars(select(TollWorkOrder).where(TollWorkOrder.customer_id == cust.id)).all()
            )
            if produced <= 0:
                continue
            invoiced = sum(
                float(i.qty_kg)
                for i in session.scalars(
                    select(TollFeeInvoice).where(TollFeeInvoice.customer_id == cust.id, TollFeeInvoice.kind == "FEE")
                ).all()
            )
            qty = round(produced - invoiced, 3)
            if qty <= 0:
                continue
            # الأجرة الموزونة من أوامر العميل نفسها — لا سعر مخترع ولا صفر
            orders_of = session.scalars(
                select(TollWorkOrder).where(TollWorkOrder.customer_id == cust.id)
            ).all()
            weighted = sum(float(o.qty_produced_kg) * float(o.fee_per_kg) for o in orders_of)
            avg_fee = round(weighted / produced, 4) if produced > 0 else 0.0
            if avg_fee <= 0:
                continue
            toll_service.create_fee_invoice(
                session,
                customer_id=cust.id,
                work_order_id=None,
                qty_kg=qty,
                fee_per_kg=avg_fee,
                tax_rate=14.0,
                invoice_date=(start + 27 * DAY).strftime("%Y-%m-%d"),
                note=TAG,
                username="seed",
            )

        # ------------------------------------------------------------------ #
        # 9) فاتورة خامة **مجمّعة** واحدة لكل عميل (لا فاتورة لكل سحب)
        # ------------------------------------------------------------------ #
        for cust in (nile, amal):
            try:
                toll_service.invoice_material_supplies(session, customer_id=cust.id, username="seed")
            except ValueError:
                pass
        # عميل الوادي يبقى «غير مفوتر» عمداً — لتجربة زر «فاتورة خامة مجمّعة» بنفسك

        # ------------------------------------------------------------------ #
        # 10) تحصيلات جزئية
        # ------------------------------------------------------------------ #
        for cust, amount, method, day in ((nile, 25_000.0, "BANK", 20), (amal, 15_000.0, "CASH", 24)):
            toll_service.collect(
                session,
                customer_id=cust.id,
                amount=amount,
                method=method,
                collected_at=(start + day * DAY).strftime("%Y-%m-%d"),
                reference=f"TRF-{cust.code}-{day}",
                note=TAG,
                username="seed",
            )

        session.flush()
        print("✔ تم زرع شهر بيانات: خامات · أذون أمانة بموازين · أوامر · إنتاج · عجز · تسليم · فواتير · تحصيل")


def _planned_items(session, order: TollWorkOrder, scale: float = 1.0) -> list[dict]:
    """الاستهلاك الفعلي لكل مادة من متطلبات الأمر (كما يقرأه المشغّل على الميزان)."""
    from pluto_scada.db.models import CustomerRecipe

    rec = session.get(CustomerRecipe, order.customer_recipe_id)
    total = float(order.qty_required_kg)
    batch = float(getattr(rec, "batch_size_kg", 1000.0) or 1000.0)
    factor = total / batch * scale
    return [
        {"material_id": item.material.material_id, "qty_kg": round(float(item.qty_per_batch_kg) * factor, 3)}
        for item in rec.items
        if item.material is not None
    ]


def purge() -> None:
    """حذف كل ما زرعه هذا السكربت — بترتيب يحترم المفاتيح الأجنبية."""
    with db_session() as session:
        orders = session.scalars(
            select(TollWorkOrder).where(TollWorkOrder.note == TAG)
        ).all()
        order_ids = [o.id for o in orders]
        print(f"حذف {len(order_ids)} أمر تصنيع…")
        for model in (CustomerMaterialIssue, TollMaterialSupply):
            for row in session.scalars(select(model)).all():
                if getattr(row, "toll_work_order_id", None) in order_ids:
                    session.delete(row)
        session.flush()
        for row in session.scalars(select(CustomerFinishedGoods)).all():
            if row.toll_work_order_id in order_ids:
                for d in list(row.deliveries):
                    session.delete(d)
                session.flush()
                session.delete(row)
        session.flush()

        # فواتير ودفعات وتحصيلات الزرع — بما فيها «فاتورة الخامة المجمّعة» المرتبطة بأوامر الزرع
        linked_invoice_ids = set()
        for sup in session.scalars(select(TollMaterialSupply)).all():
            if sup.invoice_id and sup.toll_work_order_id in order_ids:
                linked_invoice_ids.add(sup.invoice_id)
        invoices = session.scalars(select(TollFeeInvoice).where(TollFeeInvoice.note == TAG)).all()
        invoices = list(invoices) + [
            i for i in session.scalars(select(TollFeeInvoice)).all()
            if i.id in linked_invoice_ids and i not in invoices
        ]
        for inv in invoices:
            for pay in session.scalars(select(TollFeePayment).where(TollFeePayment.invoice_id == inv.id)).all():
                session.delete(pay)
            session.delete(inv)
        session.flush()
        for col in session.scalars(select(TollCollection).where(TollCollection.note == TAG)).all():
            session.delete(col)
        session.flush()

        for order in orders:
            session.delete(order)
        session.flush()

        for r in session.scalars(select(CustomerMaterialReceipt).where(CustomerMaterialReceipt.note == TAG)).all():
            session.delete(r)
        session.flush()
        for r in session.scalars(select(RawMaterialReceipt).where(RawMaterialReceipt.notes == TAG)).all():
            session.delete(r)
        session.flush()
        # التركيبات القياسية تُبقى عمداً: هي السجل المعتمد، وحذفها يهدم إصداراتها وأوامرها.
        print("✔ تم الحذف (التركيبات القياسية باقية — عطّلها من الشاشة إن أردت)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--purge", action="store_true")
    args = parser.parse_args()
    if args.purge:
        purge()
    else:
        seed(args.days)


if __name__ == "__main__":
    main()
