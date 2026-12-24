"""بيانات تأسيس نظيفة لمصنع أعلاف — كتالوج فقط، بلا أسماء أو أرقام مُختلقة.

**قاعدة 2.10.13: لا يُزرع ما لا يملكه المصنع فعلاً.**

ما يُزرع (كلّه قابل للتعديل والحذف من الشاشات):
* 16 خامة/إضافة بأسماء وأكواد وتكاليف وأرصدة افتتاحية واقعية
* 3 تركيبات معتمدة (بادئ 23%، نامي 21%، بياض 18%) — كل واحدة = 1,000.000 كجم بالضبط
* 17 قطعة غيار بأرصدة افتتاحية مُقيَّدة في 1215

ما **لا** يُزرع بعد الآن:
* موردون وعملاء بأسماء وهمية («شركة النيل لتجارة الخامات»، «مزارع الدلتا»، أرقام
  هواتف مخترعة) — المصنع يضيف مورديه وعملائه الحقيقيين. جدولا `suppliers` و
  `customers` يبدآن فارغين، وكذلك `material.supplier_id`.
* أي فاتورة أو سند أو حركة مصنعية لم تحدث — انظر `demo_dataset.py`.

الزرع يحدث **مرة واحدة**: تُكتب بصمة `demo_seed_version` بعده، فما يحذفه المالك
يبقى محذوفاً بعد إعادة التشغيل.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import local_now
from pluto_scada.db.models import (
    InventoryTransaction,
    Material,
    MaterialCategory,
    RawMaterialStock,
    Recipe,
    RecipeItem,
    RecipeVersion,
    SparePart,
    SparePartCategory,
    SparePartMovement,
    SystemSetting,
)

from pluto_scada.services import ledger_service as _ledger

SEED_VERSION = "2"

# تاريخ القيد الافتتاحي: قبل أول حركة في أي بيانات — لا يقع داخل فترة تشغيل
OPENING_ENTRY_DATE = "2000-01-01"

# code, name, category, unit, min_stock, cost/kg, opening qty, flags
# الحبوب والبروتينات للخزانات، والإضافات الدقيقة يدوية والزيت مستقل.
MATERIALS: list[tuple] = [
    ("MAT-0001", "ذرة صفراء", "GRAINS", 2000, 13.50, 12000.0, False, False),
    ("MAT-0002", "كسب فول صويا 46%", "PROTEINS", 1500, 24.00, 8000.0, False, False),
    ("MAT-0003", "كسب عباد شمس 36%", "PROTEINS", 500, 17.50, 2500.0, False, False),
    ("MAT-0004", "جلوتين ذرة 60%", "PROTEINS", 300, 33.00, 1800.0, False, False),
    ("MAT-0005", "ردة / نخالة قمح", "GRAINS", 800, 9.00, 6000.0, False, False),
    ("MAT-0006", "حجر جيري (كربونات كالسيوم)", "MICRO", 400, 1.80, 1500.0, False, True),
    ("MAT-0007", "فوسفات ثنائي الكالسيوم DCP", "MICRO", 250, 8.50, 1200.0, False, True),
    ("MAT-0008", "ملح طعام", "MICRO", 150, 1.20, 500.0, False, True),
    ("MAT-0009", "بيكربونات صوديوم", "MICRO", 100, 6.00, 300.0, False, True),
    ("MAT-0010", "ميثيونين 99%", "MICRO", 60, 78.00, 220.0, False, True),
    ("MAT-0011", "لايسين 98.5%", "MICRO", 60, 62.00, 200.0, False, True),
    ("MAT-0012", "ثريونين 98%", "MICRO", 30, 70.00, 90.0, False, True),
    ("MAT-0013", "بريمكس فيتامينات", "MICRO", 40, 95.00, 120.0, False, True),
    ("MAT-0014", "مركب معادن نادرة", "MICRO", 30, 45.00, 100.0, False, True),
    ("MAT-0015", "مضاد سموم فطرية", "MICRO", 30, 30.00, 110.0, False, True),
    ("MAT-0016", "زيت صويا خام", "LIQUIDS", 200, 42.00, 800.0, True, False),
]

# Recipe: (code, name, note, {material_code: kg per 1000 kg batch})
# The corn line is computed as the remainder so the formula always totals exactly 1000 kg.
RECIPES: list[tuple] = [
    (
        "RCP-0001",
        "بادئ تسمين 23% بروتين",
        "علف بادئ للكتاكيت من عمر يوم إلى 14 يوم — إضافات يدوية 15 كجم على 1000 كجم",
        {
            "MAT-0002": 305.0, "MAT-0004": 50.0, "MAT-0005": 120.0,
            "MAT-0006": 15.0, "MAT-0007": 16.0, "MAT-0008": 4.0,
            "MAT-0016": 25.0,
            "MAT-0010": 3.0, "MAT-0011": 2.5, "MAT-0012": 0.5,
            "MAT-0013": 3.0, "MAT-0014": 1.5, "MAT-0015": 1.5, "MAT-0009": 3.0,
        },
        "MAT-0001",
    ),
    (
        "RCP-0002",
        "نامي 21% بروتين",
        "علف نامي للتسمين من 15 إلى 28 يوم",
        {
            "MAT-0002": 250.0, "MAT-0004": 30.0, "MAT-0005": 170.0,
            "MAT-0006": 20.0, "MAT-0007": 16.0, "MAT-0008": 4.0,
            "MAT-0016": 20.0,
            "MAT-0010": 2.2, "MAT-0011": 1.8, "MAT-0012": 0.3,
            "MAT-0013": 2.5, "MAT-0014": 1.2, "MAT-0015": 1.5, "MAT-0009": 2.0,
        },
        "MAT-0001",
    ),
    (
        "RCP-0003",
        "بياض 18% بروتين",
        "علف بياض لإنتاج البيض — كالسيوم مرتفع",
        {
            "MAT-0002": 170.0, "MAT-0005": 210.0,
            "MAT-0006": 75.0, "MAT-0007": 18.0, "MAT-0008": 4.0,
            "MAT-0016": 12.0,
            "MAT-0010": 1.4, "MAT-0011": 0.9, "MAT-0012": 0.2,
            "MAT-0013": 2.2, "MAT-0014": 1.0, "MAT-0015": 1.5, "MAT-0009": 1.5,
        },
        "MAT-0001",
    ),
]

# 2.10.13 — لا موردين ولا عملاء مُختلقين.
#
# كانت البذرة تُنشئ موردين («شركة النيل لتجارة الخامات» / «مصنع الدلتا للبريمكس»)
# وثلاثة عملاء بأسماء أشخاص وأرقام هواتف مخترعة، وتربط كل خامة بمورد. أي كشف
# حساب أو تقرير مبيعات على قاعدة جديدة كان يطبع أسماء لا وجود لها — وهذا تلاعب
# بالبيانات لا «بيانات تجريبية». المصنع يُدخل مورّديه وعملاءه الحقيقيين.

# code, name, category, unit, min qty, price, opening qty
SPARE_PARTS: list[tuple] = [
    ("رولمان بلي 6205 SKF", "MECH_BEARINGS", "قطعة", 4, 180.0, 6),
    ("رولمان بلي 6308 NSK", "MECH_BEARINGS", "قطعة", 2, 320.0, 4),
    ("رولمان دفعي 51108", "MECH_BEARINGS", "قطعة", 2, 260.0, 2),
    ("سير ناقل B-58", "MECH_BELTS", "قطعة", 2, 210.0, 3),
    ("سير مثلث A-42", "MECH_BELTS", "قطعة", 4, 95.0, 5),
    ("مسامير ربط M12×60", "MECH_BOLTS", "قطعة", 50, 3.5, 100),
    ("صامولة M12", "MECH_BOLTS", "قطعة", 50, 1.5, 150),
    ("وردة فلاتر M12", "MECH_BOLTS", "قطعة", 50, 0.75, 200),
    ("شحم ليثيوم EP2 (5 كجم)", "MECH_OILS", "عبوة", 2, 480.0, 4),
    ("زيت هيدروليك 68 (20 لتر)", "MECH_OILS", "عبوة", 2, 1250.0, 3),
    ("كونتاكتور 25A", "ELEC_CONTROL", "قطعة", 2, 540.0, 3),
    ("أوفرلود 18-25A", "ELEC_CONTROL", "قطعة", 1, 390.0, 2),
    ("ريلاي مساعد 24VDC", "ELEC_CONTROL", "قطعة", 3, 120.0, 5),
    ("حساس نهاية لتش (Limit Switch)", "ELEC_SENSORS", "قطعة", 4, 140.0, 6),
    ("حساس حثي M18", "ELEC_SENSORS", "قطعة", 2, 260.0, 3),
    ("كابل شيلد 4×1.5 (متر)", "ELEC_CABLES", "متر", 30, 28.0, 100),
    ("كشاف LED 100 وات", "ELEC_LIGHT", "قطعة", 2, 450.0, 4),
]


def _now() -> datetime:
    return local_now()


def seed_demo_data(session: Session) -> bool:
    """Seed the starter catalogue once. Returns True when rows were created."""
    if session.scalar(select(SystemSetting).where(SystemSetting.key == "demo_seed_version")):
        return False

    cats = {c.code: c for c in session.scalars(select(MaterialCategory)).all()}

    mat_map: dict[str, Material] = {}
    opening_value_total = 0.0
    for i, (code, name, cat, min_qty, cost, opening, is_oil, is_micro) in enumerate(MATERIALS):
        m = Material(
            code=code,
            name=name,
            category_id=cats[cat].id if cat in cats else None,
            unit="KG",
            min_stock_kg=float(min_qty),
            avg_cost_per_kg=float(cost),
            storage_location="صومعة الخامة" if code == "MAT-0001" else "مخزن الخامات والإضافات",
            supplier_id=None,  # لا مورد مُختلق — يُربط من شاشة الخامات بمورده الحقيقي
            is_oil_liquid=is_oil,
            is_manual_micro=is_micro,
            is_active=True,
        )
        session.add(m)
        session.flush()
        mat_map[code] = m

        stock = RawMaterialStock(
            material_id=m.id,
            warehouse_location=m.storage_location,
            current_qty_kg=float(opening),
            avg_cost_per_kg=float(cost),
            is_simulated=False,
        )
        session.add(stock)
        session.flush()
        session.add(
            InventoryTransaction(
                txn_number=f"OPEN-{code}",
                txn_type="ADJUSTMENT",
                material_id=m.id,
                warehouse_location=m.storage_location,
                qty_change_kg=float(opening),
                balance_after_kg=float(opening),
                unit_cost_per_kg=float(cost),
                total_value=round(opening * cost, 2),
                reference_type="OPENING_BALANCE",
                performed_by="system",
                reason="رصيد افتتاحي — قابل للتعديل من شاشة الجرد",
                is_simulated=False,
                # تاريخ الافتتاح لا تاريخ التأسيس: القيد في 2000-01-01، فلو حملت
                # كرت الصنف تاريخ اليوم لظهر «استلام» في ديسمبر مقابل قيد في
                # يناير 2000 — وهو التناقض نفسه الذي نطارده بين الجدول والدفتر.
                created_at=datetime.fromisoformat(OPENING_ENTRY_DATE),
            )
        )
        opening_value_total += round(float(opening) * float(cost), 2)

    # 2.10.6 — الأرصدة الافتتاحية للمخزون تُرسمل بقيد، لا تبقى خارج الدفاتر.
    #
    # كان هذا الموضع ينشئ مخزوناً بقيمة 615,110 جنيهاً بلا أي قيد: قاعدة جديدة تبدأ
    # بجدول مخزون ممتلئ ودفتر فارغ، فميزان المراجعة يقول «لا أصول» بينما الخامة موجودة
    # في الصومعة. أي تقرير مالي على قاعدة جديدة يكون خاطئاً من أول يوم.
    #
    # القيد: مدين 1200 مخزون الخامات / دائن 3000 رأس المال. رأس المال لا الأرباح
    # المحتجزة، لأنها مساهمة مالكين عند التأسيس لا نتاج أرباح.
    opening_value_total = round(opening_value_total, 2)
    if opening_value_total > 0:
        _ledger.post_entry(
            session,
            entry_date=OPENING_ENTRY_DATE,
            description="أرصدة افتتاحية — مخزون الخامات عند بداية النشاط",
            lines=[
                (_ledger.RAW_INVENTORY, opening_value_total, 0.0),
                (_ledger.CAPITAL, 0.0, opening_value_total),
            ],
            source_type="OPENING_BALANCE",
            source_id=0,
            reference="OPENING-STOCK",
            username="system",
        )

    # ---- formulas ----
    for code, name, note, components, corn_code in RECIPES:
        others = sum(kg for c, kg in components.items() if c != corn_code)
        corn_kg = round(1000.0 - others, 3)
        if corn_kg <= 0:
            raise RuntimeError(f"خطأ في بيانات التركيبة التجريبية {code}: وزن الذرة سالب")
        components = dict(components)
        components[corn_code] = corn_kg

        rec = Recipe(
            code=code,
            name=name,
            description=note,
            current_version_no=1,
            status="APPROVED",
            default_batch_size_kg=1000.0,
            default_mix_time_s=120,
            oil_enabled=True,
            oil_delay_s=30,
            oil_duration_s=20,
            manual_add_enabled=True,
            created_by="system",
            approved_by="system",
        )
        session.add(rec)
        session.flush()
        ver = RecipeVersion(
            recipe_id=rec.id,
            version_no=1,
            status="APPROVED",
            notes="الإصدار التأسيسي — بيانات تجريبية واقعية قابلة للتعديل",
            total_percentage=100.0,
            batch_size_kg=1000.0,
            mix_time_s=120,
            oil_enabled=True,
            oil_delay_s=30,
            oil_duration_s=20,
            manual_add_enabled=True,
            approved_by="system",
        )
        session.add(ver)
        session.flush()

        for mcode, kg in components.items():
            m = mat_map[mcode]
            pct = round(kg / 10.0, 4)
            dosing = "OIL_PUMP" if m.is_oil_liquid else ("MANUAL_ADD" if m.is_manual_micro else "AUTO_HOPPER")
            session.add(
                RecipeItem(
                    recipe_version_id=ver.id,
                    material_id=m.id,
                    percentage=pct,
                    qty_per_ton_kg=round(pct * 10.0, 3),
                    target_qty_per_batch_kg=round(kg, 3),
                    unit_cost_snapshot=float(m.avg_cost_per_kg),
                    supplier_id=m.supplier_id,
                    dosing_type=dosing,
                )
            )

    # ---- spare parts with an opening receipt ----
    #
    # رصيد قطع الغيار الافتتاحي كان يُدخَل في الجدول والحركة فقط بلا قيد:
    # 17 صنفاً × 600 وحدة = 19,600 جنيه مخزوناً حقيقياً مقابل **صفر** في حساب
    # 1215، فكانت الميزانية تُخفي أصلاً موجوداً، وأول صرف يخرج بـ 1215 سالباً.
    #
    # التقييد يحدث في مكان واحد: `reconcile_spare_parts` تُرحّل كل حركة
    # RECEIPT/ISSUE بلا قيد (وهي idempotent)، فتخرج حركات الافتتاح
    # 1215 مدين / أرباح محتجزة دائن بتاريخ 2000-01-01. لا يُضاف قيد إجمالي هنا
    # وإلا تضاعف الأصل.
    sp_cats = {c.code: c for c in session.scalars(select(SparePartCategory)).all()}
    for idx, (name, cat, unit, min_qty, price, qty) in enumerate(SPARE_PARTS, start=1):
        cat_obj = sp_cats.get(cat) or sp_cats.get("MECH_ACC")
        part = SparePart(
            code=f"SP-{idx:04d}",
            name_ar=name,
            category_id=cat_obj.id,
            unit=unit,
            unit_price=float(price),
            min_qty=float(min_qty),
            quantity_on_hand=float(qty),
            location="مخزن قطع الغيار",
            is_active=True,
        )
        session.add(part)
        session.flush()
        session.add(
            SparePartMovement(
                part_id=part.id,
                txn_type="RECEIPT",
                qty_change=float(qty),
                balance_after=float(qty),
                unit_price=float(price),
                reference_type="OPENING_BALANCE",
                performed_by="system",
                notes="رصيد افتتاحي افتراضي لقطع الغيار",
                # تاريخ الافتتاح لا تاريخ التأسيس: وإلا ظهر أصل 19,600 في شهر
                # الإدخال، ثم بيع/صرف الشهر يعطي مخزوناً سالباً في تاريخ سابق.
                created_at=datetime.fromisoformat(OPENING_ENTRY_DATE),
            )
        )

    # قيد رصيد قطع الغيار الافتتاحي: 1215 مخزون قطع الغيار / 3000 رأس المال.
    #
    # بدون هذا القيد: المخزن يحمل 17 صنفاً × 600 وحدة = 19,600.00 جنيه مقابل
    # **صفر** في 1215، فالفاتورة الأولى التي تصرف قطعة تجعل الأصل سالباً في
    # الميزانية. والطرف الدائن رأس المال لا الأرباح المحتجزة — مثل افتتاح
    # الخامات (1200/3000): مساهمة مالكين عند التأسيس لا نتاج ربح.
    #
    # ولماذا قيد واحد إجمالي هنا بينما الخامات صنفاً صنفاً؟ لأن الأرصدة الخام
    # تُستخرج من حركة مخزنية لكل خامة (OPEN-<code>)، أما قطع الغيار فمصدرها
    # الجدول وحده. والمهم أن المجموع مطابق: 19,600.00 = مجموع الجدول.
    spare_total = round(sum(float(sp[5]) * float(sp[4]) for sp in SPARE_PARTS), 2)
    if spare_total > 0:
        _ledger.post_entry(
            session,
            entry_date=OPENING_ENTRY_DATE,
            description="أرصدة افتتاحية — مخزون قطع الغيار",
            lines=[
                (_ledger.SPARE_PARTS_INVENTORY, spare_total, 0.0),
                (_ledger.CAPITAL, 0.0, spare_total),
            ],
            source_type="OPENING_BALANCE",
            source_id=0,
            reference="OPENING-SPARE-PARTS",
            username="system",
        )

    session.add(
        SystemSetting(
            key="demo_seed_version",
            value=SEED_VERSION,
            value_type="STRING",
            description_ar="وسم بيانات البداية التجريبية — بعد حذفها لا تُعاد تلقائياً",
            updated_by="system",
        )
    )
    session.flush()
    return True