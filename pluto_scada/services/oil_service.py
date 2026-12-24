"""
Oil dosing calibration — «معايرة طلمبة الزيت».

Why this module exists
----------------------
The operator must never invent the oil dose or the pump run time. The plant engineer
calibrates the pump **once** (liters per second) and sets the spray start delay after
mixing starts. From then on the work order only carries the requested liters, and the
system converts them to PLC seconds:  seconds = liters / (L per second).

Everything here is admin/engineering configuration (`system.settings`), by design
read-only for the line operator — he only sees «X لتر — سيستغرق Y ثانية».
"""

from __future__ import annotations

import math
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.db.models import SystemSetting

# مفاتيح الإعدادات ووصفها العربي وقيمها الافتراضية
OIL_SETTINGS: dict[str, tuple[str, str, str]] = {
    "oil_pump_lps": ("1.00", "FLOAT", "معدل طلمبة الزيت (لتر/ثانية) — من شهادة المعايرة"),
    "oil_start_delay_s": ("20", "INT", "تأخير بدء رش الزيت بعد بدء الخلط (ثانية)"),
    "oil_density_kg_l": ("0.92", "FLOAT", "كثافة الزيت كجم/لتر — لتحويل الوزن إلى لترات"),
    "manual_add_tolerance_kg": (
        "2.00",
        "FLOAT",
        "تسامح تحقق الإضافة اليدوية (± كجم) بين الوزن المرصود ووزن الإضافة المطلوب",
    ),
}


def _num(row: SystemSetting | None, default: float) -> float:
    if row is None or not str(row.value or "").strip():
        return default
    try:
        return float(str(row.value).strip())
    except ValueError:
        return default


def oil_settings(session: Session) -> dict[str, Any]:
    """اقرأ إعدادات طلمبة الزيت مع قيم افتراضية آمنة إن لم تُضبط بعد."""
    keys = list(OIL_SETTINGS)
    rows = {
        r.key: r
        for r in session.scalars(select(SystemSetting).where(SystemSetting.key.in_(keys))).all()
    }
    lps = _num(rows.get("oil_pump_lps"), float(OIL_SETTINGS["oil_pump_lps"][0]))
    delay = _num(rows.get("oil_start_delay_s"), float(OIL_SETTINGS["oil_start_delay_s"][0]))
    density = _num(rows.get("oil_density_kg_l"), float(OIL_SETTINGS["oil_density_kg_l"][0]))
    tol = _num(rows.get("manual_add_tolerance_kg"), float(OIL_SETTINGS["manual_add_tolerance_kg"][0]))
    return {
        "oil_pump_lps": round(max(0.0, lps), 4),
        "oil_start_delay_s": int(max(0, round(delay))),
        "oil_density_kg_l": round(density if density > 0 else 0.92, 4),
        "manual_add_tolerance_kg": round(max(0.0, tol), 3),
        "calibrated": bool(rows.get("oil_pump_lps")) and lps > 0,
        "updated_at": rows["oil_pump_lps"].updated_at.strftime("%Y-%m-%d %H:%M:%S")
        if rows.get("oil_pump_lps") and rows["oil_pump_lps"].updated_at
        else None,
        "updated_by": rows["oil_pump_lps"].updated_by if rows.get("oil_pump_lps") else None,
    }


def liters_from_quantity(quantity: float, unit: str, density_kg_l: float) -> float:
    """حوّل كمية الزيت إلى لترات — تُقبل الكمية بالكيلوجرام أو باللتر."""
    qty = max(0.0, float(quantity or 0.0))
    if (unit or "L").strip().upper() in ("KG", "كجم", "KGS"):
        den = density_kg_l if density_kg_l > 0 else 0.92
        return round(qty / den, 3)
    return round(qty, 3)


def seconds_for_liters(liters: float, lps: float) -> int:
    """
    زمن تشغيل الطلمبة بالثواني = اللترات ÷ معدل الطلمبة (لتر/ثانية)، مقرَّباً لأعلى.

    التقريب لأعلى مقصود: نقص ثانية في الضخ يعني كمية زيت أقل من المطلوب،
    أما الزيادة فتُقطع بإشارة إيقاف الطلمبة عند تمام المدة.
    """
    rate = float(lps or 0.0)
    if rate <= 0:
        raise ValueError(
            "معدل طلمبة الزيت غير معاير (0 لتر/ثانية) — عايِر الطلمبة من شاشة معايرة طلمبة الزيت أولاً"
        )
    liters = max(0.0, float(liters or 0.0))
    if liters <= 0:
        return 0
    return max(1, int(math.ceil(liters / rate)))


def resolve_oil_plan(
    session: Session,
    *,
    quantity: float | None,
    unit: str | None,
    fallback_duration_s: int,
    fallback_delay_s: int,
) -> dict[str, Any]:
    """
    خطّة الزيت لأمر تشغيل: لترات، مدة ضخ بالثواني (للوحدة)، وتأخير بدء الرش.

    * عند إدخال كمية (لتر أو كجم) → المدة تُحسب من معايرة الطلمبة.
    * عند عدم إدخال كمية (تركيبات قديمة) → يبقى السلوك السابق كما هو.
    * التأخير يأتي دائماً من إعدادات المهندس، وليس من إدخال المشغّل.
    """
    cfg = oil_settings(session)
    delay = int(cfg["oil_start_delay_s"] if cfg["calibrated"] else fallback_delay_s)
    if quantity is None or float(quantity) <= 0:
        return {
            "oil_liters": 0.0,
            "oil_duration_s": int(fallback_duration_s),
            "oil_delay_s": delay,
            "oil_pump_lps": cfg["oil_pump_lps"],
            "oil_calibrated": cfg["calibrated"],
            "computed": False,
        }
    liters = liters_from_quantity(float(quantity), unit or "L", float(cfg["oil_density_kg_l"]))
    seconds = seconds_for_liters(liters, float(cfg["oil_pump_lps"]))
    return {
        "oil_liters": liters,
        "oil_duration_s": seconds,
        "oil_delay_s": delay,
        "oil_pump_lps": cfg["oil_pump_lps"],
        "oil_calibrated": cfg["calibrated"],
        "computed": True,
    }


def oil_operator_line_ar(liters: float, seconds: int, delay_s: int) -> str:
    """الجملة التي يراها المشغّل فقط — بلا أي أرقام معايرة قابلة للتعديل."""
    if liters <= 0:
        return "لا يوجد ضخ زيت لهذا الأمر"
    return (
        f"الزيت: {liters:.2f} لتر — سيستغرق {seconds} ثانية، "
        f"يبدأ بعد {delay_s} ثانية من بدء الخلط"
    )


def dosing_bucket(item: Any) -> str:
    """
    تصنيف سطر التركيبة: ``silo`` | ``manual`` | ``oil``.

    الأولوية لبطاقة الزيت ثم لطريقة التنسيب الصريحة بالإصدار قبل تصنيف الإضافات الدقيقة. يُستخدم
    نوع الجرعات المحفوظ في إصدار التركيبة. السبب: المستخدم قد يعلّم الخامة كزيت في
    بطاقة الأصناف بعد إنشاء التركيبة، أو يُنشئ التركيبة من مسار لا يرسل نوع الجرعة —
    وفي الحالتين يجب أن يظهر الزيت والإضافات اليدوية صحيحين بلا إعادة إصدار التركيبة.
    """
    mat = getattr(item, "material", None)
    stored = (getattr(item, "dosing_type", "") or "").upper()
    if mat is not None and bool(getattr(mat, "is_oil_liquid", False)):
        return "oil"
    if stored == "OIL_PUMP":
        return "oil"
    if stored == "MANUAL_ADD":
        return "manual"
    # Old single-hopper imports sometimes stamped every row AUTO_HOPPER.
    # Never override a deliberate hopper assignment in a typed S7 version.
    if stored == "AUTO_HOPPER" and getattr(mat, "is_manual_micro", False):
        rows = getattr(getattr(item, "recipe_version", None), "items", ())
        if (rows and all(r.dosing_type == "AUTO_HOPPER" for r in rows)
                and sum(not r.material.is_manual_micro and not r.material.is_oil_liquid for r in rows) == 1):
            return "manual"
    if stored == "AUTO_HOPPER":
        return "silo"
    if mat is not None and bool(getattr(mat, "is_manual_micro", False)):
        return "manual"
    return "silo"


def recipe_batch_split(
    session: Session, *, recipe_version_id: int, batch_size_kg: float
) -> dict[str, float]:
    """
    تقسيم مكوّنات إصدار التركيبة على وزن باتشة معيّن إلى ثلاث مجموعات:

    * ``silo_kg``   — خامات الصوامع (AUTO_HOPPER): هذا هو **وزن الميزان** الذي يذهب للـ PLC؛
      الساقية ترفع حتى تصل إليه ثم تتوقف.
    * ``manual_kg`` — الإضافات اليدوية (MANUAL_ADD): تُضاف فوق وزن الميزان بعد التوقف،
      وهي أساس بوابة التحقق من واقعة الإضافة.
    * ``oil_kg``    — الزيوت والسوائل (OIL_PUMP): تُضخ بمضخة الزيت بعد بدء الخلط + زمن التأخير.

    المجموع الثلاثة = وزن الباتشة الكامل.
    """
    from pluto_scada.db.models import RecipeItem

    rows = session.scalars(
        select(RecipeItem).where(RecipeItem.recipe_version_id == int(recipe_version_id))
    ).all()
    batch = max(0.0, float(batch_size_kg or 0.0))
    out = {"silo_kg": 0.0, "manual_kg": 0.0, "oil_kg": 0.0, "total_kg": 0.0}
    for it in rows:
        qty = batch * (float(it.percentage or 0.0) / 100.0)
        out[dosing_bucket(it) + "_kg"] += qty
    out["total_kg"] = out["silo_kg"] + out["manual_kg"] + out["oil_kg"]
    for k in ("silo_kg", "manual_kg", "oil_kg", "total_kg"):
        out[k] = round(out[k], 3)
    return out


def oil_plan_from_recipe(
    session: Session,
    *,
    recipe_version_id: int,
    batch_size_kg: float,
    mix_time_s: int,
) -> dict[str, Any]:
    """
    خطة الزيت **المشتقة من التركيبة نفسها** (لا من إدخال المشغّل ولا من أمر الشغل):

    وجود أي خامة مصنّفة زيت/سائل في التركيبة = يوجد ضخ زيت، والكمية باللتر تُحسب من وزنها
    في الباتشة ÷ كثافة الزيت، والزمن = اللترات ÷ معدل الطلمبة المعاير.
    """
    split = recipe_batch_split(session, recipe_version_id=recipe_version_id, batch_size_kg=batch_size_kg)
    cfg = oil_settings(session)
    density = float(cfg["oil_density_kg_l"] or 0.92)
    liters = round(float(split["oil_kg"]) / density, 3) if split["oil_kg"] > 0 else 0.0
    seconds = 0
    if liters > 0:
        seconds = seconds_for_liters(liters, float(cfg["oil_pump_lps"]))
    # 2.11.5 — القصّ باقٍ لأنه شرط صلاحية أمر التشغيل، لكنه **لم يبقَ صامتاً**.
    #
    # البرنامج يرفض `OIL_DLY_SP ≥ MIX_TIME_SP` ويعلن `ALM_BAD_SP` (شبكة 135)، فإن
    # حُفظ الأمر بالإعداد الخام لفشل الإرسال كله. لذا يُقصّ هنا، ويُعاد معه
    # `oil_delay_raw` و`oil_delay_clamped` لكي يرى المشغّل أن إعداد المعايرة نفسه
    # لا يناسب هذا الزمن — بدل أن يظن أن التأخير حُفظ كما أدخله.
    delay_raw = int(cfg["oil_start_delay_s"])
    delay = delay_raw
    delay_clamped = False
    if delay >= int(mix_time_s or 0) > 0:
        delay = max(0, int(mix_time_s) - 1)
        delay_clamped = True
    return {
        "oil_enabled": liters > 0,
        "oil_kg": float(split["oil_kg"]),
        "oil_liters": liters,
        "oil_duration_s": seconds,
        "oil_delay_s": delay,
        "oil_delay_raw": delay_raw,
        "oil_delay_clamped": delay_clamped,
        "oil_pump_lps": float(cfg["oil_pump_lps"]),
        "oil_density_kg_l": density,
        "calibrated": bool(cfg["calibrated"]),
        "silo_kg": float(split["silo_kg"]),
        "manual_kg": float(split["manual_kg"]),
        "total_kg": float(split["total_kg"]),
    }
