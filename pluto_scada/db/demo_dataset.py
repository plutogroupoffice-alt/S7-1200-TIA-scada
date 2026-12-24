"""سنة كاملة من بيانات مصنع أعلاف حقيقي — تُزرع داخل قاعدة البيانات نفسها، بلا أصفار ولا أرقام مزخرفة.

**الفكرة:** عند تثبيت هذه النسخة، تفتح النظام فتجد سنة كاملة من العمل جاهزة: موردين، عملاء، خامات،
تركيبات، أوامر شراء، استلامات ميزان، أوامر تشغيل، باتشات إنتاج، فواتير بيع وتحصيلات، تصنيع لدى الغير
بأمانات وعجز وتسليم وأجرة، رواتب ومصروفات، توقفات معدات وOEE، قطع غيار… كل مستند بتاريخه الحقيقي،
وكل رقم له مستند يمكن فتحه.

**القواعد التي لا تُخترق هنا:**
1. لا كتابة مباشرة في جداول الحركات: كل مستند يُنشأ عبر خدمة النظام نفسها
   (`inventory_service`, `procurement_service`, `production_service`, `toll_service`,
   `expense_service`, `oee_service`, ومسار الفاتورة نفسه) فيمرّ بنفس القيود المحاسبية والرقابية.
2. لا أرقام عشوائية بلا معنى: الكميات على وزن شاحنات واقعي (18–32 طن)، الأسعار متحركة مع الوقت،
   الأوزان تحمل تشتتاً طبيعياً ±1%، وبعض المستندات تُترك عمداً «مفتوحة» لتجربة شاشات المتابعة.
3. كل ما يزرعه هذا الملف موسوم `DEMO-YEAR`، ويحذفه `purge()` كاملاً.
4. لا يزرع مرتين: يكتب بصمة في `system_settings` ويقف عندها.

**الاستخدام:**
    python scripts/seed_demo_year.py            # يزرع سنة (365 يوماً) وينطلق تلقائياً عند أول تشغيل
    python scripts/seed_demo_year.py --purge    # يمسح كل بيانات العرض
    PLUTO_DEMO_DATA=0 python run_pluto_scada.py # نسخة بلا بيانات عرض (ما تريده بعد التجارب)
"""
from __future__ import annotations

import logging
import os
import pathlib
import random
import shutil
import sqlite3
import time
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

TAG = "DEMO-YEAR"
MARKER_KEY = "demo_dataset_version"
DATASET_VERSION = "2.3.1-year-1"
SEED_USER = "demo_seed"
SEED_ROLE = "admin"

# بذرة ثابتة: نفس الأرقام في كل تركيب — يسهّل المقارنة والشروحات، ويبقى التشتت طبيعياً.
_RNG = random.Random(20260101)

DAY = timedelta(days=1)
_LOGGER = logging.getLogger("pluto.demo")

# قاعدة عرض مُعدّة مسبقاً تُشحن **داخل حزمة التثبيت** (يبنيها scripts/build_demo_seed.py في CI).
# وجودها يعني: أول فتح للتطبيق يجد السنة كاملة فوراً بلا انتظار زرع 45 ثانية.
SEED_TEMPLATE_NAME = "demo_year.db"
SEED_BUILT_ON_KEY = "demo_template_built_on"
# لو الحزمة قديمة (تُثبَّت بعد شهور من بنائها) نرفض القالب ونزرع حياً حتى لا تعرض
# الشاشات «هذا الشهر» أصفاراً ولا تظهر مستندات بتاريخ مستقبلي.
SEED_TEMPLATE_MAX_AGE_DAYS = 40


# --------------------------------------------------------------------------------------
# تفعيل/تعطيل
# --------------------------------------------------------------------------------------
def demo_enabled() -> bool:
    """نسخة العرض بزرع تلقائي، ما لم يُطلَب غير ذلك صراحةً."""
    return os.environ.get("PLUTO_DEMO_DATA", "1").strip().lower() not in ("0", "false", "no", "off")


def seed_template_path() -> Optional[pathlib.Path]:
    """مسار قاعدة العرض المُعدّة مسبقاً — من الحزمة أو من متغيّر بيئة صريح."""
    override = os.environ.get("PLUTO_SEED_FILE", "").strip()
    if override:
        candidate = pathlib.Path(override).expanduser()
        return candidate if candidate.is_file() else None

    from pluto_scada import config

    candidate = config.BASE_DIR / "db" / "seed" / SEED_TEMPLATE_NAME
    return candidate if candidate.is_file() else None


def seed_template_built_on(template: pathlib.Path) -> Optional[date]:
    """تاريخ بناء القالب، مقروءاً من القاعدة نفسها (بلا فتحها للتطبيق)."""
    try:
        con = sqlite3.connect(f"file:{template}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        row = con.execute(
            "SELECT value FROM system_settings WHERE key = ?", (SEED_BUILT_ON_KEY,)
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    if not row or not row[0]:
        return None
    try:
        return date.fromisoformat(str(row[0])[:10])
    except ValueError:
        return None


def install_seed_template(*, log=_LOGGER.info) -> Optional[pathlib.Path]:
    """2.10.13 — معطّلة: لا تُنسخ قاعدة عرض جاهزة على تثبيت جديد.

    كانت تنسخ `demo_year.db` فوق قاعدة التثبيت قبل فتح أي اتصال، فلا يمر
    التأسيس على الكتالوج النظيف إطلاقاً، ويبدأ المصنع بسنة من فواتير ورواتب
    وتوقفات معدات مُختلقة موسومة DEMO-YEAR. التثبيت الجديد الآن يُنشئ قاعدته
    بنفسه (كتالوج + أرصدة مقيَّدة) في `bootstrap_database`.

    تبقى الدالة موجودة لأنها واجهة عامة (اختبارات/سكربتات)، وتعود `None`.
    """
    return None


def _install_seed_template_legacy(*, log=_LOGGER.info) -> Optional[pathlib.Path]:
    """التنفيذ القديم — محفوظ للمرجعية فقط، ولا يُستدعى من أي مسار تنفيذ."""
    if not demo_enabled():
        return None
    if os.environ.get("PLUTO_SKIP_SEED_TEMPLATE", "").strip().lower() in ("1", "true", "yes", "on"):
        return None  # طلب صريح بقاعدة فارغة (purge أو بناء قالب جديد)

    from pluto_scada import config

    target = config.DB_PATH
    if target.exists() and target.stat().st_size > 0:
        return None  # تثبيت قائم: لا نلمس بياناته أبداً
    template = seed_template_path()
    if template is None:
        return None

    built = seed_template_built_on(template)
    if built is None:
        log("قالب بيانات العرض بلا تاريخ بناء معتمد — سيُزرع حياً بدلاً منه")
        return None
    from pluto_scada.timeutil import local_today_date

    age = (local_today_date() - built).days
    if age > SEED_TEMPLATE_MAX_AGE_DAYS:
        log(
            "قالب بيانات العرض أقدم من %s يوماً (بُني %s) — سيُزرع حياً حتى تكون الأرقام حديثة",
            SEED_TEMPLATE_MAX_AGE_DAYS, built.isoformat(),
        )
        return None

    target.parent.mkdir(parents=True, exist_ok=True)
    # أي بقايا من قاعدة سابقة (ملف فارغ أو WAL يتيم) تُزال قبل النسخ، وإلا قرأ SQLite خليطاً.
    for suffix in ("-wal", "-shm"):
        leftover = pathlib.Path(str(target) + suffix)
        if leftover.exists():
            leftover.unlink()
    shutil.copyfile(template, target)
    try:
        shutil.copystat(template, target)
    except OSError:
        pass
    log(
        "✔ بيانات المصنع (سنة كاملة) جاهزة من أول فتح — نسخة مُعدّة مسبقاً بتاريخ %s (%.1f ميجا)",
        built.isoformat(), target.stat().st_size / 1_048_576,
    )
    return target


def already_seeded(session: Session) -> bool:
    from pluto_scada.db.models import SystemSetting

    row = session.scalar(select(SystemSetting).where(SystemSetting.key == MARKER_KEY))
    return bool(row and (row.value or "").strip())


def mark_seeded(session: Session, summary: dict[str, Any]) -> None:
    from pluto_scada.db.models import SystemSetting
    from pluto_scada.timeutil import local_now

    row = session.scalar(select(SystemSetting).where(SystemSetting.key == MARKER_KEY))
    if row is None:
        row = SystemSetting(key=MARKER_KEY, value=DATASET_VERSION, value_type="text",
                            description_ar="إصدار بيانات العرض المزروعة — امسحها من شاشة الإعدادات")
        session.add(row)
    row.value = DATASET_VERSION
    row.updated_by = SEED_USER
    row.updated_at = local_now()
    from pluto_scada.db.models import SystemSetting as _S  # noqa: F401

    detail = session.scalar(select(SystemSetting).where(SystemSetting.key == "demo_dataset_summary"))
    text_value = ", ".join(f"{k}={v}" for k, v in summary.items())
    if detail is None:
        session.add(
            SystemSetting(
                key="demo_dataset_summary",
                value=text_value[:900],
                value_type="text",
                description_ar="ملخص ما زُرع من بيانات العرض",
            )
        )
    else:
        detail.value = text_value[:900]


# --------------------------------------------------------------------------------------
# عناصر أساسية
# --------------------------------------------------------------------------------------
def _loc(mat) -> str:
    """مخزن الخامة كما هو مُعرَّف في بطاقتها — لا نخترع مخزناً ثانياً فينقسم الرصيد."""
    return (getattr(mat, "storage_location", None) or "مخزن الخامات الرئيسي").strip()


def _code(session: Session, model, prefix: str, width: int = 4) -> str:
    from pluto_scada.services.code_generator import ensure_unique_code

    return ensure_unique_code(session, model, "code", None, prefix, width=width)


def _material(session: Session, *, name: str, cost: float, category_id: int | None,
              unit: str = "KG", is_oil: bool = False, is_manual: bool = False,
              min_stock: float = 0.0) -> Any:
    from pluto_scada.db.models import Material

    mat = session.scalar(select(Material).where(Material.name == name))
    if mat is not None:
        return mat
    mat = Material(
        code=_code(session, Material, "MAT", 4),
        name=name,
        category_id=category_id,
        unit=unit,
        avg_cost_per_kg=cost,
        min_stock_kg=min_stock,
        is_oil_liquid=is_oil,
        is_manual_micro=is_manual,
        is_active=True,
    )
    session.add(mat)
    session.flush()
    return mat


def _supplier(session: Session, name: str, phone: str, *, terms: int = 30) -> Any:
    from pluto_scada.db.models import Supplier

    sup = session.scalar(select(Supplier).where(Supplier.name == name))
    if sup is not None:
        return sup
    sup = Supplier(
        code=_code(session, Supplier, "SUP", 4),
        name=name,
        phone=phone,
        address="كفر الشيخ — مصر",
        notes=f"{TAG} · شروط سداد {terms} يوماً",
        is_active=True,
    )
    session.add(sup)
    session.flush()
    return sup


def _customer(session: Session, name: str, phone: str, *, ctype: str, credit: float,
              terms: int = 30) -> Any:
    from pluto_scada.db.models import Customer

    cust = session.scalar(select(Customer).where(Customer.name == name))
    if cust is not None:
        return cust
    cust = Customer(
        code=_code(session, Customer, "CUS", 4),
        name=name,
        phone=phone,
        customer_type=ctype,
        account_status="ACTIVE",
        credit_limit=credit,
        payment_terms_days=terms,
        tax_info=f"5{_RNG.randint(100000000, 999999999)}",
        address="مصر",
        notes=TAG,
    )
    session.add(cust)
    session.flush()
    return cust


def _employee(session: Session, name: str, job: str, gross: float, *, hire_days_ago: int) -> Any:
    from pluto_scada.db.models import Employee
    from pluto_scada.timeutil import local_now

    emp = session.scalar(select(Employee).where(Employee.name_ar == name))
    if emp is not None:
        return emp
    emp = Employee(
        code=_code(session, Employee, "EMP", 4),
        name_ar=name,
        job_title=job,
        basic_salary=gross,
        allowances=0.0,
        insurance_deduction=round(gross * 0.11, 2),
        hired_on=(local_now() - timedelta(days=hire_days_ago)).date().isoformat(),
        is_active=True,
        notes=TAG,
    )
    session.add(emp)
    session.flush()
    return emp


def _spare_part(session: Session, name: str, code_hint: str, qty: float, price: float) -> Any:
    from pluto_scada.db.models import SparePart, SparePartCategory

    part = session.scalar(select(SparePart).where(SparePart.name_ar == name))
    if part is not None:
        return part
    cat = session.scalar(select(SparePartCategory).limit(1))
    part = SparePart(
        code=code_hint,
        name_ar=name,
        category_id=cat.id if cat else None,
        quantity_on_hand=qty,
        unit_price=price,
        min_qty=2,
        location="مخزن قطع الغيار",
        notes=TAG,
    )
    session.add(part)
    session.flush()
    return part


# --------------------------------------------------------------------------------------
# الزرع
# --------------------------------------------------------------------------------------
def seed_year(session: Session, *, days: int = 365, log=print,
              force: bool = False) -> dict[str, Any]:
    """يزرع سنة كاملة حتى تاريخ اليوم. يُرجع ملخص الأعداد الفعلية.

    لا يزرع مرتين: إن وُجدت بصمة الزرع في القاعدة يتوقف فوراً — إلا لو طلبت `force=True`
    صراحةً (وبعد `purge()`). هذا ما يمنع تركيباً فيه بيانات جاهزة من أن تُضاف إليه سنة ثانية.
    """
    if not force and already_seeded(session):
        log("بيانات العرض موجودة بالفعل — لن تُزرع مرة ثانية.")
        return {}
    from pluto_scada.db.models import (
        CustomerFinishedGoods,
        CustomerMaterialIssue,
        FinishedProduct,
        MaterialCategory,
        ProductionBatch,
        Recipe,
        SparePart,
        TollWorkOrder,
        WorkOrder,
    )
    from pluto_scada.security import PERMISSIONS  # noqa: F401  (يضمن تحميل registries)
    from pluto_scada.services import expense_service, inventory_service, oee_service
    from pluto_scada.services import procurement_service
    from pluto_scada.services import production_service, toll_service
    from pluto_scada.services.recipe_service import create_recipe
    from pluto_scada.timeutil import local_now

    summary: dict[str, Any] = {}
    today = local_now().replace(hour=8, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=days)

    # ------------------------------------------------------------------ 1) البيان الأساسي
    log("· البيان الأساسي: موردون، عملاء، خامات، تركيبات")
    categories = session.scalars(select(MaterialCategory)).all()
    cat_raw = categories[0].id if categories else None

    suppliers = {
        "grain": _supplier(session, "شركة الدلتا لتجارة الحبوب", "0403334455"),
        "protein": _supplier(session, "مصنع النيل لكسب الصويا", "01001234567"),
        "additives": _supplier(session, "الشرق للأعلاف والإضافات", "01223456789"),
        "premix": _supplier(session, "فارمكس للبريمكس والأملاح", "01555667788"),
        "oil": _supplier(session, "زيوت الوادي", "0402223344"),
        "bags": _supplier(session, "بلاستيك السادات للتعبئة", "0483334455"),
    }

    customers = {}  # name → object
    for name, phone, ctype, credit, terms in (
        ("مزرعة النيل للدواجن", "01001112233", "TOLL", 3_000_000, 30),
        ("شركة الأمل للإنتاج الحيواني", "01002223344", "TOLL", 4_000_000, 30),
        ("مصنع الوادي للأعلاف", "01113334455", "TOLL", 2_000_000, 45),
        ("مزارع الأمانة للدواجن", "01224445566", "TOLL", 2_500_000, 30),
        ("مزارع الدلتا الحديثة", "01035556677", "FACTORY", 2_000_000, 30),
        ("شركة الصفا للتجارة", "01146667788", "FACTORY", 2_500_000, 45),
        ("مزرعة أبو زيد", "01257778899", "FACTORY", 1_200_000, 15),
        ("مؤسسة الفلاح للأعلاف", "01068889900", "FACTORY", 2_000_000, 30),
        ("مزارع كفر الشيخ للدواجن", "01179990011", "FACTORY", 1_500_000, 30),
        ("شركة إنتاج البيض الذهبي", "01281112233", "FACTORY", 1_800_000, 30),
        ("مزرعة الفردوس", "01092223344", "FACTORY", 1_000_000, 15),
        ("تجارة الأعلاف — المنصورة", "01103334455", "FACTORY", 1_500_000, 30),
    ):
        customers[name] = _customer(session, name, phone, ctype=ctype, credit=credit, terms=terms)

    # نستخدم كتالوج البداية نفسه (demo_seed.py) — لا خامات مكرّرة بأسماء متشابهة
    mats = {
        "maize": _material(session, name="ذرة صفراء", cost=13.50, category_id=cat_raw, min_stock=60_000),
        "soy46": _material(session, name="كسب فول صويا 46%", cost=24.00, category_id=cat_raw, min_stock=40_000),
        "sun": _material(session, name="كسب عباد شمس 36%", cost=17.50, category_id=cat_raw, min_stock=15_000),
        "gluten": _material(session, name="جلوتين ذرة 60%", cost=33.00, category_id=cat_raw, min_stock=8_000),
        "bran": _material(session, name="ردة / نخالة قمح", cost=9.00, category_id=cat_raw, min_stock=20_000),
        "lime": _material(session, name="حجر جيري (كربونات كالسيوم)", cost=1.80, category_id=cat_raw,
                          min_stock=30_000, is_manual=True),
        "dical": _material(session, name="فوسفات ثنائي الكالسيوم DCP", cost=8.50, category_id=cat_raw,
                           min_stock=5_000, is_manual=True),
        "salt": _material(session, name="ملح طعام", cost=1.20, category_id=cat_raw, min_stock=4_000,
                          is_manual=True),
        "bicarb": _material(session, name="بيكربونات صوديوم", cost=6.00, category_id=cat_raw, min_stock=1_000,
                            is_manual=True),
        "meth": _material(session, name="ميثيونين 99%", cost=78.00, category_id=cat_raw, min_stock=1_200,
                          is_manual=True),
        "lysine": _material(session, name="لايسين 98.5%", cost=62.00, category_id=cat_raw, min_stock=1_500,
                            is_manual=True),
        "threo": _material(session, name="ثريونين 98%", cost=70.00, category_id=cat_raw, min_stock=900,
                           is_manual=True),
        "premix": _material(session, name="بريمكس فيتامينات", cost=95.00, category_id=cat_raw, min_stock=2_000,
                            is_manual=True),
        "minerals": _material(session, name="مركب معادن نادرة", cost=45.00, category_id=cat_raw,
                              min_stock=1_500, is_manual=True),
        "toxin": _material(session, name="مضاد سموم فطرية", cost=30.00, category_id=cat_raw, min_stock=1_000,
                           is_manual=True),
        "oil": _material(session, name="زيت صويا خام", cost=42.00, category_id=cat_raw, min_stock=6_000,
                         is_oil=True),
    }

    # ------------------------------------------------------------------ 2) تركيبات معتمدة
    def _balance(mix, filler, target: float = 100.0):
        """موازنة التركيبة إلى 100% بالضبط على حساب الخامة المالئة — شرط النظام نفسه."""
        others = sum(pct for mat, pct in mix if mat is not filler)
        return [(mat, pct) for mat, pct in mix if mat is not filler] + [
            (filler, round(target - others, 2))
        ]

    micro = [
        (mats["premix"], 0.30), (mats["minerals"], 0.15), (mats["meth"], 0.30),
        (mats["lysine"], 0.25), (mats["threo"], 0.05), (mats["toxin"], 0.15), (mats["bicarb"], 0.30),
    ]
    recipe_plan = (
        ("بادئ تسمين 23% بروتين",
         [(mats["soy46"], 30.5), (mats["gluten"], 5.0), (mats["bran"], 12.0), (mats["lime"], 1.5),
          (mats["dical"], 1.6), (mats["salt"], 0.4), (mats["oil"], 2.5)]),
        ("نامي 21% بروتين",
         [(mats["soy46"], 24.0), (mats["gluten"], 3.0), (mats["bran"], 16.0), (mats["lime"], 2.2),
          (mats["dical"], 1.5), (mats["salt"], 0.4), (mats["oil"], 1.8)]),
        ("بياض 18% بروتين",
         [(mats["soy46"], 18.0), (mats["sun"], 4.0), (mats["bran"], 12.0), (mats["lime"], 8.5),
          (mats["dical"], 2.0), (mats["salt"], 0.4), (mats["oil"], 1.2)]),
        ("تسمين نهائي 14% بروتين",
         [(mats["soy46"], 10.0), (mats["sun"], 6.0), (mats["bran"], 20.0), (mats["lime"], 6.5),
          (mats["dical"], 1.2), (mats["salt"], 0.4), (mats["oil"], 0.9)]),
        ("بادي بط 20% بروتين",
         [(mats["soy46"], 26.0), (mats["gluten"], 4.5), (mats["bran"], 10.0), (mats["lime"], 2.0),
          (mats["dical"], 1.8), (mats["salt"], 0.4), (mats["oil"], 2.0)]),
    )
    recipes: dict[str, int] = {}
    for name, mix in recipe_plan:
        existing = session.scalar(select(Recipe).where(Recipe.name == name))
        if existing is not None:
            recipes[name] = existing.id
            continue
        balanced = _balance(list(mix) + list(micro), mats["maize"])
        rec = create_recipe(
            session,
            code=None,
            name=name,
            description=TAG,
            batch_size_kg=1_000.0,
            mix_time_s=150,
            oil_enabled=True,
            oil_delay_s=20,
            oil_duration_s=18,
            manual_add_enabled=True,
            items=[{"material_id": m.id, "percentage": pct} for m, pct in balanced],
            username=SEED_USER,
            user_role=SEED_ROLE,
        )
        recipes[name] = rec.id
    recipe_names = list(recipes)

    # موظفون وقطع غيار (للمرتبات والتشغيل)
    for name, job, gross, hired in (
        ("أحمد محمود السيد", "مدير إنتاج", 18_000, 1400),
        ("مصطفى كامل", "مشرف وردية", 11_500, 1100),
        ("سيد عبد الرحمن", "مشغّل خط", 8_200, 900),
        ("إبراهيم فتحي", "مشغّل خط", 8_200, 760),
        ("ياسر الشرقاوي", "فني كهرباء", 10_400, 1300),
        ("عمرو حسن", "فني ميكانيكا", 10_100, 980),
        ("هدى عبد الله", "محاسبة", 12_000, 1500),
        ("كريم منصور", "أمين مخزن", 7_900, 700),
    ):
        _employee(session, name, job, gross, hire_days_ago=hired)
    for name, code_hint, qty, price in (
        ("سير ناقل عرض 60 سم", "SP-1001", 8, 4200),
        ("بليّة رولمان SKF 6208", "SP-1002", 24, 380),
        ("محرك خلاط 30 كيلووات", "SP-1003", 2, 46000),
        ("حساس وزن خلية تحميل", "SP-1004", 6, 7900),
        ("سكينة مكبس أعلاف", "SP-1005", 30, 950),
        ("شاشة غربال 3 مم", "SP-1006", 12, 640),
    ):
        _spare_part(session, name, code_hint, qty, price)

    session.flush()
    log(f"· {len(customers)} عميل · {len(suppliers)} مورد · {len(mats)} خامة · {len(recipes)} تركيبة")

    # ------------------------------------------------------------------ 2ب) رأس المال الافتتاحي
    # مصنع بلا رصيد افتتاحي يدفع رواتب وشراء من صندوق فارغ — فيظهر النقد سالباً، وهذا ليس
    # «بيانات عرض ناقصة» بل قيد ناقص. نسجّل رأس المال مرة واحدة قبل أي حركة.
    from pluto_scada.services import ledger_service as _ledger

    _ledger.ensure_chart(session)
    if session.scalar(
        select(func.count()).select_from(_ledger.JournalEntry).where(
            _ledger.JournalEntry.source_type == "OPENING_BALANCE"
        )
    ) == 0:
        _ledger.post_entry(
            session,
            entry_date=(start - timedelta(days=1)).strftime("%Y-%m-%d"),
            description=f"رأس المال المدفوع وأرصدة افتتاحية — بداية نشاط المصنع ({TAG})",
            # رأس مال عامل لمصنع أعلاف بمبيعات ~2.7 مليون شهرياً — رقم مُعلن لا مُختلق
            lines=[("1010", 40_000_000.0, 0.0), ("1000", 1_200_000.0, 0.0),
                   ("3000", 0.0, 41_200_000.0)],
            source_type="OPENING_BALANCE",
            reference=TAG,
            username=SEED_USER,
        )
        session.flush()

    # ------------------------------------------------------------------ 3) الشهور
    months = max(1, round(days / 30.0))
    counts = {"receipts": 0, "purchase_orders": 0, "work_orders": 0, "batches": 0,
              "sales_invoices": 0, "payments": 0, "toll_orders": 0, "toll_deliveries": 0,
              "expenses": 0, "payrolls": 0, "downtime": 0}

    # شهور ميلادية كاملة (لا شرائح 30 يوماً) حتى تُقرأ التقارير الشهرية كما هي في الواقع
    # من أول الشهر الحالي رجوعاً `months` شهراً — الشهر الجاري يُزرع جزئياً حتى تاريخ اليوم
    # حتى تفتح الشاشات «هذا الشهر» فتجد أرقاماً لا أصفاراً.
    month_starts: list[datetime] = []
    cursor = today.replace(day=1, hour=8)
    for _ in range(months):
        month_starts.append(cursor)
        cursor = (cursor.replace(day=1) - timedelta(days=1)).replace(day=1, hour=8)
    month_starts.reverse()

    def _not_yet(day: int) -> bool:
        """هل التاريخ المطلوب ما زال في المستقبل؟ (الشهر الجاري يُقتطع عند اليوم)"""
        return (month_start + timedelta(days=day)) > today

    price_drift = {"maize": 0.0, "soy46": 0.0, "oil": 0.0}
    for m_idx, month_start in enumerate(month_starts):
        month_label = month_start.strftime("%Y-%m")
        drift = 1.0 + (m_idx * 0.011)  # تضخم واقعي تدريجي على مدار السنة
        price_drift["maize"] = round(13.90 * drift, 2)
        price_drift["soy46"] = round(26.40 * (1 + m_idx * 0.009), 2)
        price_drift["oil"] = round(44.00 * (1 + m_idx * 0.013), 2)

        # --- 3.1 استلامات خام من الموردين على الميزان (شاحنات 18–32 طن)
        # كميات الشراء تُحسب من الاستهلاك الفعلي المتوقع (٣ أوامر × ~30 طن = 90 طن علف شهرياً)
        # + هامش 12%، لا أرقام جزافية: مخزون يتضخم أو مورد يُدان له بلا مقابل = بيانات كاذبة.
        receipt_plan = (
            ("grain", "maize", 38_000, price_drift["maize"]),
            ("grain", "bran", 13_000, 9.00 * drift),
            ("grain", "lime", 4_000, 1.80 * drift),
            ("protein", "soy46", 24_000, price_drift["soy46"]),
            ("protein", "sun", 3_000, 17.50 * drift),
            ("protein", "gluten", 3_000, 33.00 * drift),
            ("additives", "dical", 1_600, 8.50 * drift),
            ("oil", "oil", 1_700, price_drift["oil"]),
            ("premix", "premix", 320, 95.00 * drift),
            ("premix", "minerals", 160, 45.00 * drift),
            ("premix", "toxin", 160, 30.00 * drift),
            ("premix", "meth", 320, 78.00 * drift),
            ("premix", "lysine", 270, 62.00 * drift),
            ("premix", "threo", 60, 70.00 * drift),
            ("additives", "salt", 450, 1.20 * drift),
            ("additives", "bicarb", 330, 6.00 * drift),
        )
        for s_key, m_key, qty, price in receipt_plan:
            qty = qty * (1 + _RNG.uniform(-0.04, 0.10))   # تفاوت شاحنات طبيعي
            off = _RNG.randint(1, 6)
            if _not_yet(off):
                continue
            day = month_start + timedelta(days=off, hours=_RNG.randint(7, 15))
            gross = round(qty * _RNG.uniform(1.02, 1.06), 2)
            tare = round(gross - qty, 2)
            try:
                inventory_service.create_raw_material_receipt(
                    session,
                    supplier_id=suppliers[s_key].id,
                    material_id=mats[m_key].id,
                    gross_weight_kg=gross,
                    tare_weight_kg=tare,
                    unit_price_per_kg=round(price, 2),
                    vehicle_number=_vehicle(),
                    driver_name=_driver(),
                    supplier_invoice=f"SI-{month_label.replace('-', '')}-{m_key.upper()}",
                    warehouse_location=_loc(mats[m_key]),
                    notes=TAG,
                    username="warehouse",
                    user_role="warehouse",
                    # 2.10.6 — تاريخ الشحنة الفعلي. بلا هذا كان الإذن يأخذ وقت الإدخال،
                    # فتُكتب سنة كاملة من الاستلامات بتاريخ واحد ويصير كل تقرير شهري
                    # يقول «لا استلام» بينما الإنتاج يستهلك.
                    received_at=day.strftime("%Y-%m-%d %H:%M"),
                )
                counts["receipts"] += 1
            except ValueError as exc:  # تعارض رقم فاتورة المورد لنفس الشهر — نكمل
                log(f"  ! استلام {m_key} {month_label}: {exc}")

        # --- 3.2 أوامر شراء + فاتورة مورد معتمدة (دورة المشتريات كاملة كل شهرين)
        if m_idx % 2 == 0 and not _not_yet(8):
            try:
                po = procurement_service.create_purchase_order(
                    session,
                    supplier_id=suppliers["grain"].id,
                    items=[
                        {"material_id": mats["maize"].id, "qty_kg": 60_000, "unit_price": price_drift["maize"]},
                        {"material_id": mats["bran"].id, "qty_kg": 20_000, "unit_price": round(9.30 * drift, 2)},
                    ],
                    tax_rate=14.0,
                    expected_date=(month_start + timedelta(days=8)).date().isoformat(),
                    notes=TAG,
                    username=SEED_USER,
                    user_role=SEED_ROLE,
                    approve_now=True,
                )
                counts["purchase_orders"] += 1
                po.order_date = month_start + timedelta(days=1, hours=9)
                received = 0
                for it in po.items:
                    mat_row = session.get(_MaterialModel(), it.material_id)
                    got = procurement_service.receive_order_items(
                        session, po_id=po.id,
                        lines=[{"item_id": it.id,
                                "gross_weight_kg": float(it.qty_kg) * 1.04,
                                "tare_weight_kg": float(it.qty_kg) * 0.04,
                                "unit_price": float(it.unit_price)}],
                        vehicle_number=_vehicle(), driver_name=_driver(),
                        supplier_invoice=f"POINV-{po.po_number}-{it.id}",
                        warehouse_location=_loc(mat_row),
                        username="warehouse", user_role="warehouse",
                    )
                    received += len(got)
                counts["receipts"] += received
                inv = procurement_service.create_supplier_invoice(
                    session,
                    supplier_id=suppliers["grain"].id,
                    invoice_number=f"SUP-{po.po_number}",
                    po_id=po.id,
                    invoice_date=(month_start + timedelta(days=5)).date().isoformat(),
                    tax_rate=14.0,
                    items=[{"po_item_id": it.id, "material_id": it.material_id,
                            "qty_kg": float(it.qty_kg), "unit_price": float(it.unit_price)}
                           for it in po.items],
                    username="accountant", user_role="accountant",
                )
                procurement_service.approve_supplier_invoice(
                    session, invoice_id=inv.id, username="accountant", user_role="accountant"
                )
            except (ValueError, Exception) as exc:  # noqa: BLE001 — بيانات عرض لا تُسقط الزرع
                log(f"  ! دورة شراء {month_label}: {exc}")

        # --- 3.3 أوامر تشغيل مصنع + باتشات إنتاج حقيقية
        factory_customers = [customers["مزارع الدلتا الحديثة"], customers["شركة الصفا للتجارة"],
                             customers["مزارع كفر الشيخ للدواجن"], customers["شركة إنتاج البيض الذهبي"]]
        for w_i in range(3):
            if _not_yet(3 + w_i * 8):
                continue
            cust = factory_customers[(m_idx + w_i) % len(factory_customers)]
            rname = recipe_names[(m_idx + w_i) % len(recipe_names)]
            total_kg = float(_RNG.choice((20_000, 25_000, 30_000, 40_000)))
            try:
                wo = production_service.create_work_order(
                    session,
                    customer_id=cust.id,
                    recipe_id=recipes[rname],
                    total_required_kg=total_kg,
                    status="APPROVED",
                    planned_start_at=_fit(month_start + timedelta(days=3 + w_i * 8, hours=8), today),
                    technician_name=_tech(),
                    notes=TAG,
                    username="manager",
                    user_role="manager",
                )
                counts["work_orders"] += 1
                wo.planned_start_at = month_start + timedelta(days=3 + w_i * 8, hours=8)
                # باتشات: 2–3 طن لكل باتشة، وحتى اكتمال الأمر
                produced_total = 0.0
                b_idx = 0
                while produced_total < total_kg - 500 and b_idx < 20:
                    batch_kg = round(min(4_200.0 * _RNG.uniform(0.95, 1.02), total_kg - produced_total), 1)
                    when = (month_start + timedelta(days=3 + w_i * 8 + b_idx, hours=8,
                                                    minutes=_RNG.randint(0, 50)))
                    if when > today:
                        break  # لا باتشة بتاريخ مستقبلي — الأمر يبقى مفتوحاً حتى اليوم
                    batch = _make_batch(session, wo, batch_kg, when, b_idx, inventory_service,
                                        ProductionBatch)
                    if batch is None:
                        break
                    counts["batches"] += 1
                    produced_total += batch_kg
                    b_idx += 1
                wo.actual_produced_kg = round(produced_total, 3)
                wo.completed_batches = b_idx
                wo.status = "COMPLETED" if produced_total >= total_kg - 500 else "RUNNING"
                if wo.status == "COMPLETED":
                    wo.finished_at = (month_start + timedelta(days=6 + w_i * 8)).replace(hour=17)
                session.flush()
            except ValueError as exc:
                log(f"  ! أمر تشغيل {month_label}: {exc}")

        # --- 3.4 فواتير بيع من المنتج التام المتاح + تحصيلات
        fresh_lots = [] if _not_yet(7) else _unsold_lots(session, month_start, FinishedProduct)
        for lot in fresh_lots[:12]:
            if float(lot.quantity_kg or 0) < 800:
                continue
            buyer = _RNG.choice([customers["مزرعة أبو زيد"], customers["مؤسسة الفلاح للأعلاف"],
                                 customers["مزارع الدلتا الحديثة"], customers["مزرعة الفردوس"],
                                 customers["تجارة الأعلاف — المنصورة"], customers["شركة الصفا للتجارة"]])
            qty = round(float(lot.quantity_kg) * _RNG.uniform(0.35, 0.8), 1)
            price = round(_feed_price(session, lot.recipe_id), 2)
            try:
                invoice = _create_sales_invoice(
                    session, customer=buyer, lot=lot, qty=qty, unit_price=price,
                    when=(month_start + timedelta(days=7, hours=11)),
                    paid_ratio=_RNG.choice((0.0, 0.25, 0.5, 1.0)),
                )
                if invoice is not None:
                    counts["sales_invoices"] += 1
                    if invoice.get("paid"):
                        counts["payments"] += 1
                    # الأعلاف تُشحن: 7 فواتير من كل 8 لها إذن تسليم (والباقي «جاهز للتحميل»).
                    if _RNG.random() < 0.875 and _deliver_invoice(
                        session, invoice=invoice, lot=lot, qty=qty,
                        inventory_service=inventory_service, log=log,
                    ):
                        counts["deliveries"] = counts.get("deliveries", 0) + 1
            except Exception as exc:  # noqa: BLE001 — حد ائتماني أو ضريبة أو رصيد: نتجاوز ونكمل
                log(f"  ! فاتورة بيع {month_label}: {exc}")

        # --- 3.5 تصنيع لدى الغير: أمانة ← إنتاج ← تسليم ← أجرة وتحصيل
        toll_customers = [customers["مزرعة النيل للدواجن"], customers["شركة الأمل للإنتاج الحيواني"],
                          customers["مصنع الوادي للأعاف"] if False else customers["مصنع الوادي للأعلاف"],
                          customers["مزارع الأمانة للدواجن"]]
        for t_i, tcust in enumerate(toll_customers):
            if _not_yet(9):
                continue
            if (m_idx + t_i) % 2:  # كل عميل مرة كل شهرين — إيقاع واقعي
                continue
            try:
                counts["toll_orders"] += _toll_cycle(
                    session, session_toll=toll_service, customer=tcust, mats=mats,
                    month_start=month_start, m_idx=m_idx, counts=counts, toll_work_order=TollWorkOrder,
                    customer_material_issue=CustomerMaterialIssue,
                    customer_finished_goods=CustomerFinishedGoods,
                    recipe_id=recipes[recipe_names[(m_idx + t_i) % len(recipe_names)]],
                )
            except ValueError as exc:
                log(f"  ! تصنيع لدى الغير {month_label}: {exc}")

        # --- 3.6 رواتب ومصروفات شهرية
        try:
            if _not_yet(27):
                raise ValueError("الشهر الجاري لم يُقفل بعد — لا مسير رواتب قبل نهايته")
            res = expense_service.run_payroll(
                session, period_month=month_label, username="accountant", user_role="accountant",
                payment_method="BANK",
            )
            counts["payrolls"] += len(res.get("created", []))
            counts["expenses"] += len(res.get("created", []))
        except ValueError as exc:
            log(f"  ! رواتب {month_label}: {exc}")

        for cat_code, amount, beneficiary in (
            ("UTILITIES", 46_000 * (1 + m_idx * 0.02), "شركة الكهرباء — كفر الشيخ"),
            ("EXTERNAL_MAINTENANCE", 18_500 * (1 + m_idx * 0.01), "ورشة النور لصيانة الخطوط"),
            ("TRANSPORT", 22_000, "نقل داخلي ومشتريات"),
        ):
            try:
                cat = session.scalar(select(expense_service.ExpenseCategory).where(
                    expense_service.ExpenseCategory.code == cat_code))
                if cat is None:
                    continue
                exp_day = min(_RNG.randint(8, 22), max(1, (today - month_start).days))
                expense_service.create_expense(
                    session, category_id=cat.id, amount=round(amount, 2),
                    expense_date=(month_start + timedelta(days=exp_day)).date().isoformat(),
                    payment_method="BANK" if cat_code == "UTILITIES" else "CASH",
                    beneficiary=beneficiary, description=f"{TAG} · {month_label}",
                    username="accountant", user_role="accountant",
                )
                counts["expenses"] += 1
            except ValueError as exc:
                log(f"  ! مصروف {cat_code} {month_label}: {exc}")

        # --- 3.5ب مرتجع بيع ربع سنوي (سبب مكتوب + إعادة للمخزن)
        if m_idx % 3 == 2 and not _not_yet(18):
            try:
                _quarterly_return(session, month_start, m_idx, counts)
            except Exception as exc:  # noqa: BLE001
                log(f"  ! مرتجع {month_label}: {exc}")

        # --- 3.6ب سداد جزء من مستحقات الموردين (نقدية/بنك) — رصيد المورد يُقرأ من مستنداته
        if not _not_yet(25):
            try:
                from pluto_scada.api import accounting_routes as ar

                ctx_acc = _ctx("accountant", "accountant", "محاسبة", {"sales.manage"})
                sup_row = _supplier_outstanding(session, suppliers["grain"].id)
                if sup_row > 0:
                    # سداد جزء من المستحق شهرياً — لا تصفية كاملة تُفرّغ البنك ولا تراكم أبدي
                    amount = round(sup_row * 0.45, 2)
                    ar.create_supplier_payment(
                        ar.SupplierPaymentIn(supplier_id=suppliers["grain"].id, amount=amount,
                                             method="BANK", reference=f"TRF-SUP-{month_label}",
                                             notes=TAG),
                        ctx_acc, session,
                    )
                    counts["supplier_payments"] = counts.get("supplier_payments", 0) + 1
            except Exception as exc:  # noqa: BLE001
                log(f"  ! سداد مورد {month_label}: {exc}")

        # --- 3.6ج صرف قطعة غيار من المخزن = مصروف صيانة بقيمتها (مستند حقيقي)
        if m_idx % 3 == 0 and not _not_yet(12):
            try:
                _issue_spare_part(session, month_start, m_idx, expense_service, log)
                counts["spare_issues"] = counts.get("spare_issues", 0) + 1
            except Exception as exc:  # noqa: BLE001
                log(f"  ! صرف قطعة غيار {month_label}: {exc}")

        # --- 3.6د جرد فعلي ربع سنوي لخامة رئيسية (محضر جرد بسبب مكتوب)
        if m_idx % 3 == 1 and not _not_yet(20):
            try:
                from pluto_scada.db.models import RawMaterialStock

                stock = session.scalar(
                    select(RawMaterialStock).where(RawMaterialStock.material_id == mats["maize"].id)
                )
                if stock is not None and float(stock.current_qty_kg) > 5_000:
                    counted = round(float(stock.current_qty_kg) * _RNG.uniform(0.985, 1.0), 1)
                    inventory_service.record_stock_adjustment_or_count(
                        session,
                        material_id=mats["maize"].id,
                        warehouse_location=_loc(mats["maize"]),
                        mode="PHYSICAL_COUNT",
                        qty_value_kg=counted,
                        reason=f"جرد فعلي ربع سنوي — {month_label} (فرق ميزان {TAG})",
                        username="warehouse",
                        user_role="warehouse",
                    )
                    counts["stock_counts"] = counts.get("stock_counts", 0) + 1
            except Exception as exc:  # noqa: BLE001
                log(f"  ! جرد {month_label}: {exc}")

        # --- 3.7 توقفات معدات (تُغذّي OEE بأرقام حقيقية)
        for _ in range(2):
            off = min(_RNG.randint(2, 26), max(1, (today - month_start).days))
            day = month_start + timedelta(days=off, hours=_RNG.randint(8, 18))
            try:
                oee_service.record_downtime(
                    session,
                    reason=_RNG.choice(["توقف تغذية الصوامع", "تغيير شاشة الغربال",
                                        "انقطاع كهرباء قصير", "صيانة سكاكين المكبس",
                                        "انسداد خط التعبئة"]),
                    category=_RNG.choice(["UNPLANNED", "UNPLANNED", "PLANNED", "SETUP", "MATERIAL"]),
                    started_at=day.strftime("%Y-%m-%d %H:%M"),
                    minutes=float(_RNG.choice((15, 25, 40, 55, 75, 90))),
                    notes=TAG,
                    username="operator", user_role="operator",
                )
                counts["downtime"] += 1
            except ValueError as exc:
                log(f"  ! توقف {month_label}: {exc}")

        session.flush()
        log(f"✓ {month_label}: {counts['batches']} باتشة · {counts['sales_invoices']} فاتورة بيع · "
            f"{counts['receipts']} استلام · {counts['toll_orders']} أمر أمانة · {counts['expenses']} مصروف")

    # ------------------------------------------------------------------ 4) البصمة
    counts["recipe_count"] = len(recipes)
    counts["materials"] = len(mats)
    counts["customers"] = len(customers)
    counts["suppliers"] = len(suppliers)
    mark_seeded(session, counts)
    session.flush()
    log("✔ سنة كاملة من البيانات جاهزة: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    return counts


# --------------------------------------------------------------------------------------
# مساعدات الزارع
# --------------------------------------------------------------------------------------
def month_idx_tag(when: datetime) -> str:
    return when.strftime("%Y%m")


def _fit(when: datetime, today: datetime) -> datetime:
    """لا مستند بتاريخ مستقبلي: الشهر الجاري يُقتطع عند اليوم."""
    return min(when, today)


def _vehicle() -> str:
    letters = "أبجدشرقص"
    return f"{_RNG.randint(1000, 9999)} {_RNG.choice(letters)} {_RNG.choice(letters)} {_RNG.choice(letters)}"


def _driver() -> str:
    return _RNG.choice(["سيد الشرقاوي", "محمد عبد الله", "أحمد الجندي", "طارق سعيد", "حسن عابد",
                        "محمود فتحي", "عبد الرحمن صابر", "خالد الديب"])


def _tech() -> str:
    return _RNG.choice(["مصطفى كامل", "سيد عبد الرحمن", "إبراهيم فتحي"])


def _make_batch(session: Session, wo, batch_kg: float, when: datetime, idx: int,
                inventory_service, ProductionBatch) -> Any:
    """باتشة مكتملة بوزن ميزان فعلي — الاستهلاك والمنتج التام والقيد يُرحّلون عبر الخدمة."""
    from pluto_scada.db.models import RecipeVersion

    rv = session.scalar(select(RecipeVersion).where(RecipeVersion.recipe_id == wo.recipe_id)
                        .order_by(RecipeVersion.id.desc()))
    # رقم الباتشة يجب أن يكون فريداً: منه يُشتق كود المنتج التام، وأي تكرار يوقف الزرع.
    for _ in range(50):
        batch_number = f"BCH-{when:%y%m%d}-{_RNG.randint(1000, 9999)}"
        if session.scalar(select(func.count()).select_from(ProductionBatch)
                          .where(ProductionBatch.batch_number == batch_number)) == 0:
            break
    else:  # pragma: no cover — احتمال 50 تصادماً متتالياً صفر عملياً
        batch_number = f"BCH-{when:%y%m%d}-{int(time.time() * 1000) % 100000}"

    batch = ProductionBatch(
        batch_uid=f"{TAG}-{wo.order_number}-{idx + 1:02d}",
        batch_number=batch_number,
        production_line="LINE-1",
        production_date=when.strftime("%Y-%m-%d"),
        started_at=when,
        ended_at=when + timedelta(minutes=_RNG.randint(9, 14)),
        duration_s=_RNG.randint(540, 840),
        status="COMPLETED",
        operator_id=None,
        operator_name=_RNG.choice(["سيد عبد الرحمن", "إبراهيم فتحي"]),
        customer_id=wo.customer_id,
        work_order_id=wo.id,
        recipe_id=wo.recipe_id,
        recipe_version_id=rv.id if rv else None,
        target_weight_kg=batch_kg,
        actual_output_weight_kg=round(batch_kg * _RNG.uniform(0.994, 1.004), 1),
        oil_enabled=bool(wo.oil_enabled),
        mix_time_sp_s=150,
        actual_mix_time_s=150,
        data_source="PLC_LIVE",
        is_simulated=False,
        notes=TAG,
    )
    session.add(batch)
    session.flush()
    inventory_service.consume_for_completed_batch(session, batch)
    session.flush()
    return batch


def _unsold_lots(session: Session, month_start: datetime, FinishedProduct) -> list[Any]:
    """دفعات منتج تام أُنتجت في هذا الشهر ولم تُبع كاملة — البيع من المتاح فقط."""
    from sqlalchemy import func as _f

    from pluto_scada.db.models import SalesInvoiceItem

    rows = session.scalars(
        select(FinishedProduct)
        .where(FinishedProduct.production_date >= month_start.strftime("%Y-%m-%d"),
               FinishedProduct.production_date < (month_start + timedelta(days=30)).strftime("%Y-%m-%d"),
               FinishedProduct.is_simulated.is_(False))
        .order_by(FinishedProduct.id)
    ).all()
    out = []
    for fp in rows:
        sold = session.scalar(
            select(_f.coalesce(_f.sum(SalesInvoiceItem.qty_kg), 0.0))
            .where(SalesInvoiceItem.finished_product_id == fp.id)
        ) or 0.0
        if float(fp.quantity_kg or 0) - float(sold) > 500:
            out.append(fp)
    return out


def _feed_price(session: Session, recipe_id: Optional[int]) -> float:
    """سعر بيع الطن من تكلفة الدفعة الفعلية + هامش — لا سعر مخترع."""
    if not recipe_id:
        return 15_000.0
    from pluto_scada.db.models import FinishedProduct

    fp = session.scalar(
        select(FinishedProduct).where(FinishedProduct.recipe_id == recipe_id)
        .order_by(FinishedProduct.id.desc())
    )
    if fp is None or float(fp.unit_cost_per_kg or 0) <= 0:
        return 15_000.0
    return round(float(fp.unit_cost_per_kg) * 1.12, 4)


def _create_sales_invoice(session: Session, *, customer, lot, qty: float, unit_price: float,
                          when: datetime, paid_ratio: float) -> dict[str, Any] | None:
    """فاتورة بيع عبر مسار البيع نفسه (نفس التحقق ونفس القيد)، ثم تسجيل التحصيل الجزئي."""
    from pluto_scada.api import sales_routes as sr
    from pluto_scada.security import PERMISSIONS  # noqa: F401

    ctx = _ctx("accountant", "accountant", "محاسبة", {"sales.manage", "sales.view", "customer.manage"})
    req = sr.InvoiceIn(
        customer_id=customer.id,
        invoice_date=when.strftime("%Y-%m-%d"),
        payment_terms="CREDIT",
        tax_rate=14.0,
        notes=TAG,
        items=[sr.InvoiceItemIn(finished_product_id=lot.id, qty_kg=qty, unit_price=unit_price)],
    )
    invoice = sr.create_invoice(req, ctx, session, idempotency_key=None)
    inv_id = int(invoice["id"]) if isinstance(invoice, dict) else int(invoice.id)
    from pluto_scada.db.models import SalesInvoice

    inv = session.get(SalesInvoice, inv_id)
    if inv is not None:
        inv.invoice_date = when.strftime("%Y-%m-%d")
    paid = False
    if paid_ratio > 0 and inv is not None:
        amount = round(float(inv.total) * paid_ratio, 2)
        if amount > 0:
            sr.record_payment(
                inv.id,
                sr.PaymentIn(amount=amount, method="BANK", reference=f"TRF-{inv.invoice_number}",
                             notes=TAG),
                ctx,
                session,
                idempotency_key=None,
            )
            paid = True
    return {"id": inv_id, "paid": paid, "invoice_date": when.strftime("%Y-%m-%d"),
            "vehicle": _vehicle(), "driver": _driver(), "delivered": False}


def _deliver_invoice(session: Session, *, invoice: dict[str, Any], lot, qty: float,
                     inventory_service, log=print) -> bool:
    """تُسجّل إذن تسليم للفاتورة عبر خدمة المخازن — فينخفض رصيد المنتج التام ويتكوّن سجل حركة.

    بدون هذه الخطوة تبقى الفاتورة «مباعة» والمنتج «موجوداً» في الوقت نفسه، وهو ما لا يقع في مصنع:
    الأعلاف تُشحن بالشاحنة لحظة البيع.
    """
    try:
        inventory_service.create_delivery_order(
            session,
            customer_id=int(lot.customer_id) if lot.customer_id else 0,
            recipe_id=int(lot.recipe_id),
            delivered_qty_kg=float(qty),
            work_order_id=int(lot.work_order_id) if lot.work_order_id else None,
            sales_invoice_id=int(invoice["id"]),
            vehicle_number=invoice["vehicle"],
            driver_name=invoice["driver"],
            notes=f"{TAG} — تسليم فاتورة",
            username="warehouse",
            user_role="warehouse",
        )
        invoice["delivered"] = True
        return True
    except Exception as exc:  # noqa: BLE001 — رصيد غير كافٍ أو أمر مقفول: نتجاوز ونكمل
        log(f"  ! تسليم فاتورة: {exc}")
        return False


def _ctx(username: str, role_code: str, full_name: str, perms: Iterable[str]):
    from pluto_scada.api.deps import AuthContext

    return AuthContext(
        user_id=0, username=username, full_name=full_name, role_code=role_code,
        role_name_ar=role_code, permissions=set(perms),
    )


def _clamp_day(month_start: datetime, day: int) -> str:
    """تاريخ داخل الشهر لا يتجاوز «اليوم» المحلي — يمنع مستندات مستقبلية."""
    from pluto_scada.timeutil import local_now as _n

    stamp = month_start + timedelta(days=day)
    return min(stamp, _n()).strftime("%Y-%m-%d")


def _toll_cycle(session: Session, *, session_toll, customer, mats, month_start: datetime,
                m_idx: int, counts: dict, toll_work_order, customer_material_issue,
                customer_finished_goods, recipe_id: int) -> int:
    """دورة تصنيع لدى الغير كاملة: أمانة ← أمر ← إنتاج ← تسليم ← أجرة ← تحصيل."""
    total_need = float(_RNG.choice((6_000, 8_000, 10_000, 12_000)))
    policy = _RNG.choice(("CUSTOMER_ONLY", "PLANT_COVERS"))
    order = session_toll.create_work_order(
        session,
        customer_id=customer.id,
        recipe_id=int(recipe_id),          # الأمر يُثبّت نسخة مرجعية من التركيبة القياسية
        qty_required_kg=total_need,
        fee_per_kg=round(_RNG.uniform(0.80, 0.95), 2),
        coverage_policy=policy,
        note=TAG,
        username=SEED_USER,
    )
    session.flush()

    # الأمانة تُستلَم بعد الأمر، وبكميات **مشتقّة من التركيبة نفسها** لا من أرقام مُقدَّرة:
    # CUSTOMER_ONLY ⇒ العميل يغطي كل الخامات، PLANT_COVERS ⇒ يغطي 85% ويُسجَّل العجز بسعره.
    need_items = _toll_items(session, order)
    # العميل يُحضر خامته بكميات تزيد على احتياج الأمر (تخزين مقدّم) — فلا يتوقف الخط أبداً
    # بسبب نقص أمانة، وهذا هو الواقع: الشاحنة تُفرَّغ مرة والأمر يُنتج على مدى أيام.
    cover = 1.30
    for s_i, item in enumerate(need_items):
        qty = round(float(item["qty_kg"]) * cover, 3)
        if qty <= 0:
            continue
        mat = session.get(_MaterialModel(), item["material_id"])
        if mat is None:
            continue
        gross = round(qty + 12_000, 1)
        session_toll.receive(
            session,
            customer_id=customer.id,
            material_id=mat.id,
            qty_kg=qty,
            received_at=(month_start + timedelta(days=2 + s_i % 4)).strftime("%Y-%m-%d"),
            vehicle_number=_vehicle(),
            driver_name=_driver(),
            gross_weight_kg=gross,
            tare_weight_kg=12_000.0,
            unit_price_per_kg=round(float(mat.avg_cost_per_kg or 0) * _RNG.uniform(0.99, 1.02), 2),
            note=TAG,
            username=SEED_USER,
        )

    produced = round(total_need * _RNG.uniform(0.985, 1.0), 1)
    try:
        session_toll.produce(
            session,
            work_order_id=order.id,
            produced_kg=produced,
            actual_items=_toll_items(session, order),
            batch_ref=f"TB-{month_start:%Y%m}-{customer.id}-{m_idx}",
            username=SEED_USER,
        )
    except ValueError as first_error:
        # محاولة ثانية واقعية: العميل أحضر باقي خامته (استلام إضافي) ثم يُعاد الإنتاج
        try:
            for item in _toll_items(session, order):
                qty = round(float(item["qty_kg"]) * 0.06, 3)
                if qty <= 0:
                    continue
                mat = session.get(_MaterialModel(), item["material_id"])
                if mat is None:
                    continue
                session_toll.receive(
                    session, customer_id=customer.id, material_id=mat.id, qty_kg=qty,
                    received_at=(month_start + timedelta(days=4)).strftime("%Y-%m-%d"),
                    gross_weight_kg=round(qty + 12_000, 1), tare_weight_kg=12_000.0,
                    unit_price_per_kg=round(float(mat.avg_cost_per_kg or 0), 2),
                    note=f"{TAG} · استكمال أمانة", username=SEED_USER,
                )
            session_toll.produce(
                session, work_order_id=order.id, produced_kg=produced,
                actual_items=_toll_items(session, order),
                batch_ref=f"TB-{month_start:%Y%m}-{customer.id}-{m_idx}b", username=SEED_USER,
            )
        except ValueError as exc:
            _LOGGER.warning("دورة أمانة %s لم تُنتج: %s | %s", customer.name, first_error, exc)

    from pluto_scada.timeutil import local_now as _now

    stamp = min(month_start + timedelta(days=8, hours=10), _now())
    for issue in session.scalars(
        select(customer_material_issue).where(customer_material_issue.toll_work_order_id == order.id)
    ).all():
        issue.issued_at = stamp
    order.produced_at = stamp
    order.released_at = stamp - timedelta(days=1)
    for fg in session.scalars(
        select(customer_finished_goods).where(customer_finished_goods.toll_work_order_id == order.id)
    ).all():
        fg.produced_at = stamp
    session.flush()

    delivered = 0
    for fg in session.scalars(
        select(customer_finished_goods).where(customer_finished_goods.toll_work_order_id == order.id)
    ).all():
        if float(fg.qty_remaining_kg or 0) >= 1_000:
            session_toll.deliver_finished(
                session,
                finished_id=fg.id,
                qty_kg=round(float(fg.qty_remaining_kg) * 0.7, 1),
                delivered_at=stamp + timedelta(days=3),
                note=TAG,
                username=SEED_USER,
            )
            delivered += 1

    # أجرة على المُنتج فعلاً — بمتوسط أجر الأمر نفسه (لا سعر مخترع)
    try:
        fee = session_toll.create_fee_invoice(
            session,
            customer_id=customer.id,
            work_order_id=order.id,
            qty_kg=produced,
            fee_per_kg=float(order.fee_per_kg),
            tax_rate=14.0,
            # 2.10.18 — سقف ساعة المصنع: الشهر الجاري يُقطع عند اليوم، فلا تُسجَّل
            # فاتورة أجرة بتاريخ مستقبلي (يوم 20 قد يكون لسه جه).
            invoice_date=_clamp_day(month_start, 20),
            note=TAG,
            username=SEED_USER,
        )
        # تحصيل جزئي على الأجرة (نقدية/بنك) حتى لا ينتفخ رصيد العملاء بلا مقابل
        fee_total = float(getattr(fee, "total", 0.0) or 0.0)
        if fee_total > 0:
            session_toll.collect(
                session,
                customer_id=customer.id,
                amount=round(fee_total * 0.65, 2),
                method="BANK",
                collected_at=min(month_start + timedelta(days=24), _now()).strftime("%Y-%m-%d"),
                reference=f"TRF-TOLL-{customer.id}-{month_idx_tag(month_start)}",
                note=TAG,
                username=SEED_USER,
            )
    except ValueError:
        pass
    if delivered:
        counts["toll_deliveries"] += delivered
    return 1


def _quarterly_return(session: Session, month_start: datetime, m_idx: int, counts: dict) -> None:
    """مرتجع بيع حقيقي على فاتورة قائمة — يُخصم من رصيد العميل ويعود للمخزن."""
    from pluto_scada.api import sales_routes as sr
    from pluto_scada.db.models import SalesInvoice

    invoice = session.scalar(
        select(SalesInvoice).where(SalesInvoice.status.in_(("PAID", "PARTIAL")))
        .order_by(SalesInvoice.id.desc()).limit(1)
    )
    if invoice is None:
        return
    from pluto_scada.db.models import SalesInvoiceItem

    line = session.scalar(
        select(SalesInvoiceItem).where(SalesInvoiceItem.invoice_id == invoice.id).order_by(SalesInvoiceItem.id)
    )
    if line is None:
        return
    if line.finished_product_id is None or float(line.qty_kg or 0) < 400:
        return
    qty = round(float(line.qty_kg) * 0.05, 1)
    if qty <= 0:
        return
    ctx = _ctx("accountant", "accountant", "محاسبة", {"sales.manage"})
    sr.create_return(
        sr.ReturnIn(
            customer_id=invoice.customer_id,
            invoice_id=invoice.id,
            return_date=(month_start + timedelta(days=18)).strftime("%Y-%m-%d"),
            reason=f"شكوى جودة — تحبّب زائد في العلف ({TAG})",
            restock=True,
            items=[
                sr.ReturnItemIn(
                    finished_product_id=line.finished_product_id,
                    description=f"مرتجع من {invoice.invoice_number}",
                    qty_kg=qty,
                    unit_price=float(line.unit_price),
                )
            ],
        ),
        ctx,
        session,
    )
    counts["sales_returns"] = counts.get("sales_returns", 0) + 1


def _supplier_outstanding(session: Session, supplier_id: int) -> float:
    """رصيد المورد المستحق = قيمة ما استُلم − ما سُدّد — يُقرأ من المستندات لا من رقم مُدخل."""
    from sqlalchemy import func as _f

    from pluto_scada.db.models import RawMaterialReceipt, SupplierPayment

    received = session.scalar(
        select(
            _f.coalesce(
                _f.sum(RawMaterialReceipt.net_weight_kg * RawMaterialReceipt.unit_price_per_kg), 0.0
            )
        ).where(RawMaterialReceipt.supplier_id == supplier_id)
    ) or 0.0
    paid = session.scalar(
        select(_f.coalesce(_f.sum(SupplierPayment.amount), 0.0)).where(
            SupplierPayment.supplier_id == supplier_id
        )
    ) or 0.0
    return round(float(received) - float(paid), 2)


def _issue_spare_part(session: Session, month_start: datetime, m_idx: int, expense_service, log) -> None:
    """صرف قطعة غيار فعلية من المخزن — تخرج من الرصيد وتُقيَّد مصروف صيانة بقيمتها."""
    from pluto_scada.db.models import SparePart, SparePartMovement
    from pluto_scada.timeutil import local_now

    parts = session.scalars(select(SparePart).where(SparePart.quantity_on_hand > 0)).all()
    part = parts[m_idx % len(parts)] if parts else None
    if part is None or float(part.quantity_on_hand or 0) <= 0:
        return
    qty = 1.0
    new_balance = round(float(part.quantity_on_hand) - qty, 3)
    movement = SparePartMovement(
        part_id=part.id,
        txn_type="ISSUE",
        qty_change=-qty,
        balance_after=new_balance,
        unit_price=float(part.unit_price or 0),
        reference_type="MAINTENANCE",
        performed_by="operator",
        created_at=(month_start + timedelta(days=12)).replace(hour=10),
        notes=TAG,
    )
    session.add(movement)
    part.quantity_on_hand = float(part.quantity_on_hand) - qty
    session.flush()
    expense_service.post_spare_part_issue(session, movement, username="operator", part_name=part.name_ar)


# --------------------------------------------------------------------------------------
# التنظيف
# --------------------------------------------------------------------------------------
def _MaterialModel():
    from pluto_scada.db.models import Material

    return Material


def _toll_items(session: Session, order) -> list[dict]:
    """الاستهلاك الفعلي من متطلبات أمر الأمانة (نسخة التركيبة المثبّتة على الأمر)."""
    from pluto_scada.db.models import CustomerRecipe

    rec = session.get(CustomerRecipe, order.customer_recipe_id)
    if rec is None:
        return []
    batch_kg = float(getattr(rec, "batch_size_kg", 1000.0) or 1000.0)
    factor = float(order.qty_required_kg) / batch_kg
    out = []
    for item in rec.items:
        if item.material is None:
            continue
        qty = round(float(item.qty_per_batch_kg) * factor * _RNG.uniform(0.995, 1.005), 3)
        out.append({"material_id": item.material.material_id, "qty_kg": qty})
    return out


def purge(session: Session | None = None, *, log=print, keep_backup: bool = True) -> dict[str, Any]:
    """إزالة بيانات العرض **بالكامل**: تُنقل قاعدة البيانات الحالية إلى نسخة أرشيفية ثم تُعاد
    تركيب قاعدة فارغة نظيفة (أدوار، مستخدمون، تصنيفات، إعدادات فقط).

    لماذا حذف الملف بدل حذف الصفوف صفاً صفاً؟ لأن بيانات سنة كاملة متشابكة (قيود، مخزون،
    مستندات، أمانات، مرتجعات…). أي حذف ناقص يترك قيوداً بلا مستند أو مخزوناً بلا حركة — وهذا
    أسوأ من عدم الحذف. النسخة الأرشيفية تحفظ كل شيء، والقاعدة الجديدة تبدأ نظيفة فعلاً.
    """
    import shutil

    from pluto_scada import config
    from pluto_scada.db import engine as db_engine
    from pluto_scada.db.bootstrap import bootstrap_database

    db_file = config.DB_PATH
    written: dict[str, Any] = {"archived": None, "fresh_db": str(db_file)}
    if session is not None:
        session.close()

    if db_file.exists():
        if keep_backup:
            from pluto_scada.timeutil import local_now

            archived = db_file.with_name(f"{db_file.stem}.demo-{local_now():%Y%m%d-%H%M%S}.db")
            db_engine.engine.dispose()
            shutil.copy2(db_file, archived)
            written["archived"] = str(archived)
        db_engine.engine.dispose()
        for suffix in ("", "-wal", "-shm"):
            candidate = pathlib.Path(str(db_file) + suffix)
            if candidate.exists():
                candidate.unlink()
        db_engine.reconfigure_engine(db_file)

    # قاعدة نظيفة تعني نظيفة: لا نُعيد نسخ قالب العرض بعد المسح.
    _prev = os.environ.get("PLUTO_SKIP_SEED_TEMPLATE")
    os.environ["PLUTO_SKIP_SEED_TEMPLATE"] = "1"
    try:
        bootstrap_database()
    finally:
        if _prev is None:
            os.environ.pop("PLUTO_SKIP_SEED_TEMPLATE", None)
        else:
            os.environ["PLUTO_SKIP_SEED_TEMPLATE"] = _prev
    log("✔ تم مسح بيانات العرض وإعادة تركيب قاعدة نظيفة" +
        (f" (نسخة أرشيفية: {written['archived']})" if written["archived"] else ""))
    return written


# --------------------------------------------------------------------------------------
# نقطة الدخول
# --------------------------------------------------------------------------------------
_SEED_THREAD: Optional[Any] = None


def purge_untraceable_data(session: Session, *, log=_LOGGER.info) -> dict[str, int]:
    """2.10.13 — حذف المستندات التي لا يقابلها مستند حقيقي، مع الحفاظ على الكتالوج.

    تُشغَّل مرّة واحدة على قاعدة قائمة (تثبيت سابق زرع «سنة عرض»): تُزيل كل صف
    موسوم `DEMO-YEAR` صراحةً، **وأيضاً** أي صف يشير إلى وسم لا وجود له — مثل
    فاتورة بيع على عميل «مزرعة الأمل» غير موجود، أو سند على مورد مُختلق.

    ما **لا** يُمسّ: الخامات والتركيبات وقطع الغيار والمستخدمون والأدوار
    والتصنيفات والإعدادات — أي الكتالوج وبنية التشغيل. ولا يُحذف أي صف له أثر
    محاسبي حقيقي (قيد مرتبط بمستند حقيقي يبقى).

    القاعدة التي تحكم الدالة: كل رقم يُطبع على ورقة يجب أن يكون له مستند
    يستطيع المستخدم فتحه والتحقق منه. ما لا مستند له ليس «بيانات تجريبية»،
    بل بيانات مُختلقة.
    """
    from pluto_scada.db.models import (
        Customer,
        JournalEntry,
        PurchaseOrder,
        SalesInvoice,
        SalesPayment,
        SalesReturn,
        Supplier,
        SupplierInvoice,
        SupplierPayment,
    )

    removed: dict[str, int] = {}
    blocked: dict[str, int] = {}

    def _posted_ids(source_types: tuple[str, ...], ids: list[int]) -> set[int]:
        """المستندات التي لها قيد مُرحَّل — لا تُحذف: الدفتر مُحصَّن (append-only)."""
        if not ids:
            return set()
        rows = session.scalars(
            select(JournalEntry.source_id).where(
                JournalEntry.source_type.in_(source_types), JournalEntry.source_id.in_(ids)
            )
        ).all()
        return {int(r) for r in rows if r is not None}

    INVOICE_TYPES = ("SALES_INVOICE", "CUSTOMER_PAYMENT", "SALES_RETURN")
    ORDER_TYPES = ("PURCHASE_ORDER", "PURCHASE_RECEIPT", "SUPPLIER_INVOICE", "SUPPLIER_PAYMENT")

    def _delete_safe(model, ids: list[int], label: str, source_types: tuple[str, ...]) -> None:
        """يحذف غير المُرحَّل فقط، ويُبلّغ عمّا لا يمكن حذفه بلا كسر الدفاتر."""
        posted = _posted_ids(source_types, ids)
        deletable = [i for i in ids if i not in posted]
        if posted:
            blocked[label] = len(posted)
        if not deletable:
            return
        session.query(model).filter(model.id.in_(deletable)).delete(synchronize_session=False)
        removed[label] = len(deletable)

    # 1) صفوف موسومة صراحةً أنها بيانات عرض
    _delete_safe(
        SalesInvoice,
        list(session.scalars(select(SalesInvoice.id).where(SalesInvoice.notes.like("%DEMO-YEAR%"))).all()),
        "sales_invoices",
        INVOICE_TYPES,
    )
    _delete_safe(
        PurchaseOrder,
        list(session.scalars(select(PurchaseOrder.id).where(PurchaseOrder.notes.like("%DEMO-YEAR%"))).all()),
        "purchase_orders",
        ORDER_TYPES,
    )

    # 2) أطراف مُختلقة: تُنظَّف مستنداتها غير المُرحَّلة أولاً ثم تُحذف هي.
    demo_customers = list(session.scalars(select(Customer.id).where(Customer.notes.like("%DEMO-YEAR%"))).all())
    if demo_customers:
        invoices = list(
            session.scalars(select(SalesInvoice.id).where(SalesInvoice.customer_id.in_(demo_customers))).all()
        )
        _delete_safe(SalesInvoice, invoices, "invoices_of_demo_customer", INVOICE_TYPES)
        remaining = list(
            session.scalars(select(SalesInvoice.id).where(SalesInvoice.customer_id.in_(demo_customers))).all()
        )
        if remaining:
            blocked["customers"] = len(demo_customers)
        else:
            session.query(Customer).filter(Customer.id.in_(demo_customers)).delete(synchronize_session=False)
            removed["customers"] = len(demo_customers)

    demo_suppliers = list(session.scalars(select(Supplier.id).where(Supplier.notes.like("%DEMO-YEAR%"))).all())
    if demo_suppliers:
        orders = list(
            session.scalars(select(PurchaseOrder.id).where(PurchaseOrder.supplier_id.in_(demo_suppliers))).all()
        )
        _delete_safe(PurchaseOrder, orders, "orders_of_demo_supplier", ORDER_TYPES)
        remaining = list(
            session.scalars(select(PurchaseOrder.id).where(PurchaseOrder.supplier_id.in_(demo_suppliers))).all()
        )
        if remaining:
            blocked["suppliers"] = len(demo_suppliers)
        else:
            session.query(Supplier).filter(Supplier.id.in_(demo_suppliers)).delete(synchronize_session=False)
            removed["suppliers"] = len(demo_suppliers)

    session.flush()
    if removed:
        log("✔ حُذفت المستندات التي لا مستند حقيقي لها: %s", removed)
    if blocked:
        # لا يُكسر الدفتر أبداً: مستند مُرحَّل يُصحَّح بقيد عكسي أو بمسح كامل
        # مؤرشف (`seed_demo_year.py --purge`)، لا بحذف صامت.
        log(
            "⚠ مستندات مُختلقة مُرحَّلة لم تُحذف (الدفتر مُحصَّن ضد الحذف): %s — "
            "استخدم الحذف الكامل المؤرشف أو قيداً عكسياً",
            blocked,
        )
    if not removed and not blocked:
        log("✔ لا بيانات مُختلقة — القاعدة نظيفة")
    return {"removed": removed, "blocked_posted": blocked}


def start_demo_seed_in_background(days: int = 365) -> Optional[Any]:
    """يشغّل الزرع في خيط مستقل حتى لا ينتظر المستخدم دقيقة عند أول تشغيل."""
    import threading

    global _SEED_THREAD
    if not demo_enabled():
        return None
    if _SEED_THREAD is not None and _SEED_THREAD.is_alive():
        return _SEED_THREAD

    from pluto_scada.db.engine import db_session

    # فحص سريع قبل تشغيل الخيط: لا نُشغّل شيئاً على تركيب فيه عمل حقيقي أو سبق زرعه
    with db_session() as session:
        if already_seeded(session):
            return None
        from pluto_scada.db.models import WorkOrder

        if session.scalar(select(func.count()).select_from(WorkOrder)):
            return None

    def _run() -> None:
        try:
            with db_session() as session:
                if already_seeded(session):
                    return
                _LOGGER.info("زرع بيانات العرض (سنة كاملة) بدأ في الخلفية…")
                seed_year(session, days=days, log=_LOGGER.info)
                _LOGGER.info("بيانات العرض جاهزة.")
        except Exception as exc:  # noqa: BLE001
            _LOGGER.error("تعذّر زرع بيانات العرض: %s", exc)

    _SEED_THREAD = threading.Thread(target=_run, name="pluto-demo-seed", daemon=True)
    _SEED_THREAD.start()
    return _SEED_THREAD


def ensure_demo_dataset(days: int = 365, *, log=print) -> Optional[dict[str, Any]]:
    """نقطة الدخول من التثبيت: تزرع مرة واحدة فقط، وتُترك صامتة لو مُنعت أو سبق زرعها."""
    if not demo_enabled():
        return None

    from pluto_scada.db.engine import db_session

    with db_session() as session:
        if already_seeded(session):
            return None
        from pluto_scada.db.models import WorkOrder

        if session.scalar(select(func.count()).select_from(WorkOrder)):
            return None  # تركيب فيه عمل حقيقي لا تُضاف إليه بيانات عرض
        log("⇢ زرع سنة بيانات تجريبية (مرة واحدة عند أول تشغيل)…")
        return seed_year(session, days=days, log=log)
