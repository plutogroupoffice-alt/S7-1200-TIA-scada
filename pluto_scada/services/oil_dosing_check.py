"""2.11.5 — تشخيص حقن الزيت: «هل عرفت الساسكادا أن التركيبة فيها زيت؟ وهل سيتدفق فعلاً؟»

**العطل كما وصفه المشغّل**

> «طرمبة الزيت لم تتعرف على أن في مكوّن زيت في الباتشة أو التركيبة، ولم تقم بإضافة
> الزيت في موعده المحدد وكميته المطلوبة.»

هذه شكوى تتكرر على الخط، وحين تُفحص على الجهاز تتبيّن واحدة من خمسة أسباب مختلفة
تماماً، ولكل سبب إصلاح مختلف. المشكلة الحقيقية أن **الساسكادا كانت صامتة**: تكتب
`CFG_OIL_EN = 0` أو `OIL_DUR_SP = 0` ولا تقول للمشغّل لماذا، فيرى الخط يعمل ويظن
أن الطلمبة «لم تتعرف» على الزيت.

**السبب الخامس — وهو الأخطر — لا علاقة له بوحدة التحكم إطلاقاً**

خامة زيت في التركيبة لكن بطاقة الصنف في المخزن **غير معلَّمة**
«زيت/سائل»، فيصنّفها النظام خامة صومعة (تُوزن على الميزان) أو إضافة يدوية (تنتظر
المشغّل عند الميزان). في الحالتين لا يصل إلى وحدة التحكم أي أمر ضخ، ولا يُنبَّه أحد.
لذلك يفحص هذا الملف **تصنيف كل سطر في التركيبة** لا الأرقام فقط، ويسمّي الخامة
المشتبه بها بالاسم ويقول كيف تُصحَّح.

**قاعدة هذا الملف**

تشخيص فقط: لا يكتب شيئاً على وحدة التحكم. الإصلاح زر منفصل يمرّ على المسار
المُدقَّق `execute_write` ويُسجَّل في سجل التدقيق (انظر `POST /api/plc/oil-dosing/apply`).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.services.oil_service import oil_plan_from_recipe, oil_settings

VERDICT_OK = "OK"
VERDICT_WARN = "WARN"
VERDICT_BLOCKED = "BLOCKED"

# مفاتيح الفحوص — الواجهة تعرض أول فحص فاشل فقط، فلا تُغرق المشغّل بقائمة
CHECK_NO_OIL = "NO_OIL"
CHECK_MISCLASSIFIED = "MISCLASSIFIED"
CHECK_NOT_DISPATCHED = "NOT_DISPATCHED"
CHECK_PLC_CFG_OFF = "PLC_CFG_OFF"
CHECK_DUR_ZERO = "DUR_ZERO"
CHECK_DELAY_OUT_OF_RANGE = "DELAY_OUT_OF_RANGE"
CHECK_PUMP_FAULT = "PUMP_FAULT"
CHECK_NO_CALIBRATION = "NO_CALIBRATION"


def _looks_like_oil(material: Any) -> bool:
    """مؤشر مساعد لا حكم: اسم عربي/إنجليزي يدل على زيت، أو وحدة لتر.

    لا يُستخدم لتغيير التصنيف — التصنيف مسؤولية بطاقة الصنف — بل لتنبيه المشغّل
    إلى أن خامة تبدو زيتاً وهي مصنّفة خامة صومعة أو إضافة يدوية.
    """
    name = str(getattr(material, "name", "") or "")
    unit = str(getattr(material, "unit", "") or "").upper()
    lowered = name.lower()
    return (
        "زيت" in name
        or "شحم" in name
        or "oil" in lowered
        or "liquid" in lowered
        or unit in ("LITER", "LITRE", "L", "لتر")
    )


def recipe_oil_items(session: Session, *, recipe_version_id: int, batch_size_kg: float) -> list[dict[str, Any]]:
    """سطور التركيبة مع تصنيفها الفعلي كما تراه الساسكادا الآن.

    التصنيف يأتي من `dosing_bucket` في `oil_service` — أي من **بطاقة الصنف أولاً**،
    وهي القاعدة التي أُقرّت في 2.11.2. عرضها هنا يجعل سبب «لا زيت» مرئياً بدل تخمينه.
    """
    from pluto_scada.db.models import RecipeItem
    from pluto_scada.services.oil_service import dosing_bucket

    batch = max(0.0, float(batch_size_kg or 0.0))
    rows = session.scalars(
        select(RecipeItem).where(RecipeItem.recipe_version_id == int(recipe_version_id))
    ).all()
    out: list[dict[str, Any]] = []
    for it in rows:
        mat = getattr(it, "material", None)
        bucket = dosing_bucket(it)
        kg = round(batch * (float(it.percentage or 0.0) / 100.0), 3)
        out.append(
            {
                "material_id": int(it.material_id),
                "code": str(getattr(mat, "code", "") or ""),
                "name": str(getattr(mat, "name", "") or ""),
                "unit": str(getattr(mat, "unit", "") or ""),
                "percentage": float(it.percentage or 0.0),
                "kg_per_batch": kg,
                "bucket": bucket,
                # بطاقة الصنف تقول زيت/سائل لكن السطر ليس مُصنَّفاً كزيت ⇒ التناقض
                "flagged_oil_card": bool(getattr(mat, "is_oil_liquid", False)),
                "looks_like_oil": _looks_like_oil(mat),
            }
        )
    return out


def diagnose_oil_dosing(
    session: Session,
    *,
    values: dict[str, Any] | None,
    recipe_version_id: int | None,
    batch_size_kg: float,
    work_order_active: bool,
    order_mix_time_s: int | None = None,
    order_oil_delay_s: int | None = None,
) -> dict[str, Any]:
    """تشخيص كامل: من التركيبة إلى الفولت على الطلمبة، بلا أي افتراض.

    ``values`` هي لقطة الوسوم الحية. غيابها (خط غير متصل) يُعطي تشخيصاً من قاعدة
    البيانات فقط مع ملاحظة صريحة أن الوسوم غير مقروءة — لا نُخفي عدم المعرفة.

    ``order_oil_delay_s`` هو التأخير المحفوظ على أمر التشغيل — وهو ما يُكتب فعلاً في
    ``OIL_DLY_SP``؛ إعداد المعايرة وحده قد يختلف عنه في الأوامر القديمة.

    ``order_mix_time_s`` احتياطي مقصود: إن لم تكن ``MIX_TIME_SP`` مقروءة من وحدة
    التحكم بعد (خط مفصول أو قراءة أولى)، يُستخدم زمن الخلط المحفوظ على أمر التشغيل
    بدل صفر. بدون هذا الاحتياطي يبدو كل تأخير «صالحاً» أمام زمن خلط صفري، فلا
    يُكتشف الإعداد الذي يرفضه البرنامج بـ``ALM_BAD_SP``.
    """
    val = values or {}
    live = bool(val)
    cfg = oil_settings(session)
    mix_sp_for_plan = int(val.get("MIX_TIME_SP") or order_mix_time_s or 0)

    plan: dict[str, Any] = {}
    items: list[dict[str, Any]] = []
    if recipe_version_id:
        try:
            plan = oil_plan_from_recipe(
                session,
                recipe_version_id=int(recipe_version_id),
                batch_size_kg=float(batch_size_kg or 0.0),
                mix_time_s=mix_sp_for_plan,
            )
            items = recipe_oil_items(
                session, recipe_version_id=int(recipe_version_id), batch_size_kg=batch_size_kg
            )
        except Exception as exc:  # pragma: no cover - تشخيص لا يُسقط الشاشة
            plan = {}
            items = []
            _note = str(exc)

    oil_items = [i for i in items if i["bucket"] == "oil"]
    suspected = [i for i in items if i["bucket"] != "oil" and i["looks_like_oil"]]
    oil_kg = float(plan.get("oil_kg") or 0.0)
    liters = float(plan.get("oil_liters") or 0.0)
    dur = int(plan.get("oil_duration_s") or 0)
    # التأخير المحفوظ على أمر التشغيل هو ما يُكتب فعلاً في `OIL_DLY_SP`
    # (`dispatch_writes` يقرأه من الأمر، لا من إعداد المعايرة) — لذلك هو مصدر الحكم
    # على «هل هذا التأخير صالح أمام زمن الخلط؟».
    dly = int(order_oil_delay_s if order_oil_delay_s is not None else (plan.get("oil_delay_s") or 0))
    expected_on = oil_kg > 0 and liters > 0

    checks: list[dict[str, Any]] = []

    def add(key: str, ok: bool, title_ar: str, detail_ar: str, *, blocked: bool = True) -> None:
        checks.append({"key": key, "ok": ok, "blocked": (not ok) and blocked, "title_ar": title_ar, "detail_ar": detail_ar})

    # ---- 1) هل التركيبة نفسها تحتوي زيتاً معروفاً؟ ----
    if not items:
        add(
            CHECK_NO_OIL,
            False,
            "لا سطور تركيبة مقروءة",
            "لا يوجد إصدار تركيبة مرتبط بأمر التشغيل النشط — لا يمكن الحكم على الزيت. "
            "حمّل أمر تشغيل معتمداً أولاً.",
        )
    elif not oil_items:
        hint = ""
        if suspected:
            names = "، ".join(f"{i['name']} ({i['kg_per_batch']} كجم)" for i in suspected)
            hint = (
                f" الخامات التالية تبدو زيوتاً لكنها ليست مصنّفة «زيت/سائل» في بطاقة الصنف: {names}. "
                "صحّح تصنيفها من شاشة الأصناف، أو انقر «معالجة تصنيف الزيت» أدناه."
            )
        add(
            CHECK_NO_OIL,
            False,
            "التركيبة لا تحتوي زيتاً معروفاً للنظام",
            "لا يوجد أي سطر مصنّف «زيت/سائل» في إصدار التركيبة، لذلك لن تُكتب أي أوامر ضخ — "
            "وهذا هو سبب عدم عمل الطلمبة." + hint,
        )
    else:
        add(
            CHECK_NO_OIL,
            True,
            "التركيبة تحتوي زيتاً",
            f"{len(oil_items)} سطر زيت بمجموع {oil_kg:.3f} كجم ≈ {liters:.3f} لتر في الباتشة.",
        )

    # ---- 2) هل المعايرة تسمح بتحويل اللترات إلى ثوانٍ؟ ----
    if expected_on:
        add(
            CHECK_NO_CALIBRATION,
            bool(cfg["calibrated"]) and dur > 0,
            "معايرة طلمبة الزيت",
            (
                f"المعدل {cfg['oil_pump_lps']:.3f} لتر/ثانية ⇒ مدة الضخ {dur} ثانية، "
                f"تبدأ بعد {dly} ثانية من بدء الخلط."
                if dur > 0
                else "معدل الطلمبة غير معايَر (0 لتر/ثانية) — لا يمكن تحويل اللترات إلى زمن ضخ. "
                "أدخل معدل الطلمبة من «معايرة طلمبة الزيت»."
            ),
        )

    # ---- 3) هل أُرسل الأمر إلى وحدة التحكم أصلاً؟ ----
    if not work_order_active:
        add(
            CHECK_NOT_DISPATCHED,
            False,
            "لا أمر تشغيل محمّل على الخط",
            "لا يوجد أمر تشغيل نشط، لذلك لا تُكتب أوامر الزيت في وحدة التحكم حتى لو كانت التركيبة تحتوي زيتاً.",
        )
    if live:
        plc_cfg = bool(val.get("CFG_OIL_EN"))
        plc_dur = int(val.get("OIL_DUR_SP") or 0)
        plc_dly = int(val.get("OIL_DLY_SP") or 0)
        mix_sp = int(val.get("MIX_TIME_SP") or 0)

        if expected_on and work_order_active:
            add(
                CHECK_PLC_CFG_OFF,
                plc_cfg,
                "مفتاح الزيت في وحدة التحكم",
                "مفتاح الزيت مفعّل في وحدة التحكم — البرنامج سينفّذ الضخ داخل الخلط."
                if plc_cfg
                else "مفتاح الزيت (CFG_OIL_EN) مطفأ في وحدة التحكم بينما أمر التشغيل يحمل زيتاً — "
                "البرنامج لن يضخ أي قطرة. اضغط «تطبيق إعدادات الزيت» لإعادة كتابته من أمر التشغيل.",
            )
            add(
                CHECK_DUR_ZERO,
                plc_dur > 0,
                "مدة الضخ في وحدة التحكم",
                f"مدة الضخ {plc_dur} ثانية."
                if plc_dur > 0
                else "مدة الضخ (OIL_DUR_SP) = 0 في وحدة التحكم — لا زمن ضخ إطلاقاً. "
                "اضغط «تطبيق إعدادات الزيت» لكتابتها من أمر التشغيل.",
            )
            delay_ok = 0 <= plc_dly < max(1, mix_sp)
            add(
                CHECK_DELAY_OUT_OF_RANGE,
                delay_ok,
                "توقيت بدء الضخ",
                (
                    f"يبدأ الضخ بعد {plc_dly} ثانية من بدء الخلط وزمن الخلط {mix_sp} ثانية."
                    + (
                        f" ملاحظة: إعداد المعايرة {int(plan.get('oil_delay_raw') or 0)} ثانية أطول من زمن "
                        f"الخلط، لذلك قُصّ إلى {int(plan.get('oil_delay_s') or 0)} ثانية عند حفظ أمر التشغيل — "
                        "صحّح إعداد المعايرة عند أول فرصة."
                        if plan.get("oil_delay_clamped")
                        else ""
                    )
                    if delay_ok
                    else f"تأخير بدء الضخ ({plc_dly} ث) خارج المدى أمام زمن خلط {mix_sp} ث — "
                    "البرنامج يرفض الإعداد ويُعلن ALM_BAD_SP. اضغط «تطبيق إعدادات الزيت» لتصحيحه."
                ),
            )
            add(
                CHECK_PUMP_FAULT,
                not bool(val.get("FLT_OV_OIL")),
                "حماية الطلمبة",
                "لا يوجد أوفرلود على طلمبة الزيت."
                if not bool(val.get("FLT_OV_OIL"))
                else "أوفرلود طلمبة الزيت (FLT_OV_OIL) نشط — البرنامج يوقف الضخ ويجمّد زمن الخلط "
                "حتى إصلاح الحماية. افحص الطلمبة والكابل قبل أي إعادة تشغيل.",
            )

    failed = [c for c in checks if not c["ok"]]
    blocking = [c for c in failed if c["blocked"]]
    if not failed:
        verdict = VERDICT_OK
    elif blocking:
        verdict = VERDICT_BLOCKED
    else:
        verdict = VERDICT_WARN

    if verdict == VERDICT_OK:
        summary = (
            f"الزيت مضبوط: {liters:.2f} لتر ≈ {dur} ثانية ضخ، تبدأ بعد {dly} ثانية من الخلط."
            if expected_on
            else "لا زيت في هذه التركيبة — لا حاجة لضخ، وهذا سلوك صحيح."
        )
        next_step = "لا حاجة لأي إجراء."
    else:
        first = failed[0]
        summary = f"{first['title_ar']}: {first['detail_ar']}"
        next_step = _next_step_for(first["key"])

    return {
        "verdict": verdict,
        "summary_ar": summary,
        "next_step_ar": next_step,
        "can_apply": bool(work_order_active and expected_on and verdict != VERDICT_OK),
        "checks": checks,
        "recipe": {
            "oil_enabled": expected_on,
            "oil_kg": oil_kg,
            "oil_liters": liters,
            "oil_duration_s": dur,
            "oil_delay_s": dly,
            "oil_pump_lps": float(cfg["oil_pump_lps"]),
            "calibrated": bool(cfg["calibrated"]),
            "items": items,
            "suspected_oil_items": suspected,
        },
        "plc": (
            {
                k: val.get(k)
                for k in (
                    "CFG_OIL_EN",
                    "OIL_DLY_SP",
                    "OIL_DUR_SP",
                    "OIL_ELAP_S",
                    "OIL_REM_S",
                    "OIL_DONE_BCH",
                    "OIL_WAIT_DLY",
                    "OIL_ACT_RUN",
                    "AU_OIL_PMP",
                    "Q_OIL_PMP",
                    "FLT_OV_OIL",
                    "MIX_STEP",
                    "MIX_HAS_BCH",
                )
            }
            if live
            else None
        ),
        "live": live,
    }


def _next_step_for(key: str) -> str:
    return {
        CHECK_NO_OIL: "افتح بطاقة الخامات وعلّم خامة الزيت بخاصية «زيت/سائل»، ثم أعد إصدار التركيبة أو احفظ إصداراً جديداً.",
        CHECK_NO_CALIBRATION: "من «معايرة طلمبة الزيت» أدخل معدل الضخ باللتر/ثانية من شهادة المعايرة ثم أعد إرسال أمر التشغيل.",
        CHECK_NOT_DISPATCHED: "أرسل أمر التشغيل إلى وحدة التحكم — أوامر الزيت تُكتب مع الإرسال.",
        CHECK_PLC_CFG_OFF: "اضغط «تطبيق إعدادات الزيت» ليُعاد كتابة مفتاح الزيت ومدة الضخ من أمر التشغيل بقراءة تأكيد.",
        CHECK_DUR_ZERO: "اضغط «تطبيق إعدادات الزيت» لكتابة مدة الضخ المحسوبة من التركيبة والمعايرة.",
        CHECK_DELAY_OUT_OF_RANGE: "اضغط «تطبيق إعدادات الزيت» — التأخير يُقصّ تلقائياً ليكون أقل من زمن الخلط.",
        CHECK_PUMP_FAULT: "أصلح أوفرلود الطلمبة ثم أقرّ الإنذار، ثم أعد إرسال أمر التشغيل من جديد.",
    }.get(key, "راجع الفحص الفاشل أعلاه.")


def resolve_oil_write_delay(*, stored_delay_s: int, mix_time_s: int) -> tuple[int, bool]:
    """التأخير الذي يمكن كتابته فعلاً على وحدة التحكم، وهل احتاج قصّاً.

    البرنامج يشترط ``OIL_DLY_SP < MIX_TIME_SP`` وإلا أعلن ``ALM_BAD_SP`` (شبكة 135)
    **ورفض الدورة كاملة** — لا الضخ فقط. لذلك القصّ هنا صريح ومسجَّل، ولا يحدث
    بصمت داخل حساب الخطة (كما كان سابقاً) حتى لا تظهر الأوامر الخاطئة «سليمة».
    """
    dly = max(0, int(stored_delay_s or 0))
    sp = int(mix_time_s or 0)
    if sp > 0 and dly >= sp:
        return max(0, sp - 1), True
    return dly, False
