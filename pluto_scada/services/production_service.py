"""Customer, Supplier, Work Order Lifecycle & Independent Validated PLC Dispatch Layer."""

from __future__ import annotations

import json
import logging
import math
import secrets
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import local_now
from pluto_scada.db.models import Customer, Recipe, RecipeVersion, WorkOrder
from pluto_scada.plc.tag_catalog import SETPOINT_LIMITS
from pluto_scada.services.audit_service import log_audit
from pluto_scada.db.models import utcnow

from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.services.recipe_service import calculate_formula_requirements, recipe_breakdown

_logger = logging.getLogger("pluto.oil")


def _site_default_id(session: Session):
    from pluto_scada.services.site_service import default_site_id

    return default_site_id(session)


def _gen_wo_number(session: Session) -> str:
    """Sequential plant-wide work-order number, e.g. WO-2026-0007 — never typed by hand."""
    return next_serial_code(session, WorkOrder, "order_number", "WO", width=4, with_year=True)


def create_work_order(
    session: Session,
    *,
    customer_id: int,
    recipe_id: int,
    total_required_kg: float,
    batch_size_kg: float | None = None,
    oil_enabled: bool | None = None,
    oil_delay_s: int | None = None,
    oil_duration_s: int | None = None,
    oil_quantity: float | None = None,
    oil_unit: str | None = None,
    silo_no: int | None = None,
    mix_time_s: int | None = None,
    manual_add_enabled: bool | None = None,
    enforce_stock_check: bool = True,
    planned_start_at: datetime | None = None,
    planned_finish_at: datetime | None = None,
    notes: str | None = None,
    technician_name: str | None = None,
    status: str = "APPROVED",
    username: str = "manager",
    user_role: str = "manager",
    is_simulated: bool = False,
) -> WorkOrder:
    cust = session.get(Customer, customer_id)
    if cust is None:
        raise ValueError("العميل المحدد غير موجود")
    if cust.account_status == "CLOSED":
        raise ValueError("حساب العميل مغلق — لا يمكن إنشاء أمر تشغيل جديد")

    rec = session.get(Recipe, recipe_id)
    if rec is None:
        raise ValueError("التركيبة المحددة غير موجودة")
    if rec.status != "APPROVED":
        raise ValueError("يجب أن تكون التركيبة في حالة معتمدة (APPROVED) لإنشاء أمر تشغيل")

    ver = session.scalar(
        select(RecipeVersion).where(
            RecipeVersion.recipe_id == rec.id,
            RecipeVersion.version_no == rec.current_version_no,
        )
    )
    if ver is None:
        raise ValueError("إصدار التركيبة غير موجود")

    req_kg = round(float(total_required_kg), 2)
    if req_kg <= 0:
        raise ValueError("إجمالي الكمية المطلوبة يجب أن يكون أكبر من صفر")

    b_size = round(float(batch_size_kg or ver.batch_size_kg), 2)
    w_lo, w_hi = SETPOINT_LIMITS["WEIGHT_SP"]
    if b_size < w_lo or b_size > w_hi:
        raise ValueError(f"حجم الباتشة ({b_size} كجم) خارج حدود الميزان المسموحة [{w_lo}..{w_hi} كجم]")

    planned_batches = max(1, int(math.ceil(req_kg / b_size)))
    eff_total_kg = round(planned_batches * b_size, 2)

    if enforce_stock_check and status in ("APPROVED", "WAITING", "RUNNING"):
        calc = calculate_formula_requirements(
            session,
            recipe_id=rec.id,
            version_no=ver.version_no,
            batch_size_kg=b_size,
            custom_tons=eff_total_kg / 1000.0,
            is_simulated=is_simulated,
        )
        if not calc["stock_sufficient_for_order"]:
            shortages = [
                f"{it['material_name']} (عجز {it['shortage_kg']} كجم)"
                for it in calc["items"]
                if not it["stock_sufficient"]
            ]
            raise ValueError("رصيد المخزون غير كافٍ لتنفيذ أمر التشغيل: " + "، ".join(shortages))

    m_time = ver.mix_time_s if mix_time_s is None else int(mix_time_s)
    man_add = ver.manual_add_enabled if manual_add_enabled is None else bool(manual_add_enabled)

    # ---- الزيت والأوزان تُشتق من التركيبة نفسها: لا إدخال من أمر الشغل ولا من المشغّل ----
    # وجود خامة زيت/سائل في المكوّنات = يوجد ضخ زيت، واللترات = وزن الزيت في الباتشة ÷ الكثافة،
    # والثواني = اللترات ÷ معدل الطلمبة المعاير. وزن الميزان (WEIGHT_SP) = خامات الصوامع فقط،
    # لأن الإضافات اليدوية تُضاف بعد توقف الساقية، والزيت يُضخ في الخلاط.
    from pluto_scada.services.oil_service import oil_plan_from_recipe

    plan = oil_plan_from_recipe(
        session, recipe_version_id=ver.id, batch_size_kg=b_size, mix_time_s=m_time
    )
    oil_en = bool(plan["oil_enabled"]) if oil_enabled is None else bool(oil_enabled)
    oil_liters = float(plan["oil_liters"] or 0.0)
    raw_weight_kg = round(float(plan["silo_kg"] or 0.0), 2)
    manual_kg = round(float(plan["manual_kg"] or 0.0), 2)
    # 2.11.2 — لا بوابة إضافة يدوية بلا إضافات يدوية: الزيت يُضخ في الخلاط ولا يمر
    # على الميزان، فلو حُسب ضمن المتوقع لانتظرت الوقفة وزناً لن يصل أبداً. أوامر
    # قديمة أُنشئت قبل هذا الإصلاح يُصحَّح وسمها هنا عند الإصدار.
    if manual_kg <= 0:
        man_add = False
    if oil_en and oil_liters > 0 and not plan["calibrated"]:
        raise ValueError(
            "التركيبة تحتوي زيوتاً/سوائل ولم تُعاير طلمبة الزيت بعد — "
            "أدخل معدل الطلمبة (لتر/ثانية) من شاشة «معايرة طلمبة الزيت» أولاً"
        )
    o_dly = int(ver.oil_delay_s)
    o_dur = int(ver.oil_duration_s)
    if oil_en:
        o_dly = int(plan["oil_delay_s"])
        o_dur = int(plan["oil_duration_s"]) if oil_liters > 0 else int(oil_duration_s or ver.oil_duration_s)
        if o_dur <= 0:
            o_dur = int(ver.oil_duration_s or 15)
    if raw_weight_kg <= 0:
        raise ValueError(
            "التركيبة لا تحتوي أي خامة تُوزَّن من الصومعة — أضف خامة صومعة واحدة على الأقل "
            "حتى يكون لوزن الميزان معنى (الإضافات اليدوية والزيت تُضاف بعد الوزن)"
        )
    if oil_en and (o_dur <= 0 or o_dly < 0 or o_dly >= m_time):
        raise ValueError("إعدادات ضخ الزيت غير صالحة: يجب أن تكون مدة الضخ > 0 وزمن التأخير أقل من زمن الخلط")

    wo = WorkOrder(
        site_id=_site_default_id(session),
        order_number=_gen_wo_number(session),
        customer_id=cust.id,
        recipe_id=rec.id,
        recipe_version_id=ver.id,
        total_required_kg=eff_total_kg,
        batch_size_kg=b_size,
        planned_batches=planned_batches,
        completed_batches=0,
        actual_produced_kg=0.0,
        delivered_kg=0.0,
        oil_enabled=oil_en,
        oil_delay_s=o_dly,
        oil_duration_s=o_dur,
        oil_liters=oil_liters,
        raw_weight_kg=raw_weight_kg,
        manual_add_kg=manual_kg,
        silo_no=max(1, int(silo_no or 1)),
        mix_time_s=m_time,
        manual_add_enabled=man_add,
        status=status,
        planned_start_at=planned_start_at,
        planned_finish_at=planned_finish_at,
        is_simulated=is_simulated,
        notes=notes,
        technician_name=(technician_name or "").strip() or None,
        issued_by_role=user_role,
        created_by=username,
        approved_by=username if status != "DRAFT" else None,
    )
    # ---- تجميد تكلفة الأمر لحظة إصداره: أي تغيير سعر خامات بعد الآن يخصّ الأوامر الجديدة فقط ----
    from pluto_scada.services.costing_service import work_order_cost_snapshot

    snapshot = work_order_cost_snapshot(
        session,
        recipe_id=rec.id,
        version_no=ver.version_no,
        batch_size_kg=b_size,
        planned_batches=planned_batches,
    )
    wo.cost_snapshot_json = json.dumps(snapshot, ensure_ascii=False)
    wo.cost_snapshot_at = utcnow()
    # سياسة التسعير التي حُسمت لحظة الإصدار تُجمَّد مع التكلفة — الأمر لا يتبع تغييرات لاحقة
    wo.pricing_policy = str(snapshot.get("pricing_policy") or "")
    wo.cost_per_kg = float(snapshot["cost_per_kg"] or 0.0)
    wo.cost_per_ton = float(snapshot["total_cost_per_ton"] or 0.0)

    session.add(wo)
    session.flush()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="CREATE_WORK_ORDER",
        entity_type="WorkOrder",
        entity_id=wo.order_number,
        new_value={
            "customer": cust.name,
            "recipe": rec.code,
            "version": ver.version_no,
            "batch_size_kg": b_size,
            "planned_batches": planned_batches,
            "total_required_kg": eff_total_kg,
            "technician": wo.technician_name,
            "issued_by_role": user_role,
            "raw_weight_kg": wo.raw_weight_kg,
            "manual_add_kg": wo.manual_add_kg,
            "oil_liters": wo.oil_liters,
            "oil_duration_s": wo.oil_duration_s,
            "cost_per_ton": wo.cost_per_ton,
            "manufacturing_cost_per_ton": snapshot["manufacturing_cost_per_ton"],
        },
    )
    return wo


def transition_work_order_status(
    session: Session,
    *,
    work_order_id: int,
    new_status: str,
    username: str,
    user_role: str,
) -> WorkOrder:
    allowed = {"DRAFT", "APPROVED", "WAITING", "RUNNING", "PAUSED", "COMPLETED", "CANCELLED"}
    if new_status not in allowed:
        raise ValueError(f"حالة أمر التشغيل غير صالحة: {new_status}")
    wo = session.get(WorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر التشغيل غير موجود")
    old_st = wo.status
    if old_st == new_status:
        return wo
    allowed_from: dict[str, set[str]] = {
        "DRAFT": {"APPROVED", "CANCELLED"},
        "APPROVED": {"DRAFT", "WAITING", "RUNNING", "CANCELLED"},
        "WAITING": {"APPROVED", "RUNNING", "CANCELLED"},
        "RUNNING": {"PAUSED", "COMPLETED", "CANCELLED"},
        "PAUSED": {"RUNNING", "COMPLETED", "CANCELLED"},
        "COMPLETED": set(),
        "CANCELLED": set(),
    }
    if new_status not in allowed_from.get(old_st, set()):
        raise ValueError(
            f"انتقال الحالة ({old_st} ← {new_status}) غير مسموح: "
            "أمر التشغيل المكتمل أو الملغى نهائي ولا يُعاد فتحه، والانتقالات تتبع مسار "
            "مسودة ← معتمد ← قيد التنفيذ ← (إيقاف مؤقت) ← مكتمل."
        )

    wo.status = new_status
    if new_status == "APPROVED" and not wo.approved_by:
        wo.approved_by = username
    if new_status == "COMPLETED" and not wo.actual_finish_at:
        wo.actual_finish_at = local_now()

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="WORK_ORDER_STATUS_CHANGE",
        entity_type="WorkOrder",
        entity_id=wo.order_number,
        old_value=old_st,
        new_value=new_status,
    )
    return wo


def sync_work_order_dosing(session: Session, wo: WorkOrder) -> dict[str, Any]:
    """
    إعادة اشتقاق كل الجرعات من إصدار التركيبة وحفظها على أمر الشغل.

    تُنفَّذ قبل كل إرسال إلى وحدة التحكم وعند فتح ورقة الأمر، فتصحّح تلقائياً أي أمر قديم
    أُنشئ قبل تصنيف الزيت/الإضافات في بطاقة الأصناف — بلا حاجة لإعادة إصداره.
    """
    from pluto_scada.services.oil_service import oil_plan_from_recipe

    ver_id = wo.recipe_version_id
    if not ver_id:
        return {}
    plan = oil_plan_from_recipe(
        session,
        recipe_version_id=ver_id,
        batch_size_kg=float(wo.batch_size_kg or 0.0),
        mix_time_s=int(wo.mix_time_s or 0),
    )
    changed = (
        abs(float(wo.raw_weight_kg or 0.0) - float(plan["silo_kg"])) > 0.0005
        or abs(float(wo.manual_add_kg or 0.0) - float(plan["manual_kg"])) > 0.0005
        or abs(float(wo.oil_liters or 0.0) - float(plan["oil_liters"])) > 0.0005
        or bool(wo.oil_enabled) != bool(plan["oil_enabled"])
        or int(wo.oil_duration_s or 0) != int(plan["oil_duration_s"] or 0)
        or int(wo.oil_delay_s or 0) != int(plan["oil_delay_s"] or 0)
    )
    if changed:
        wo.raw_weight_kg = round(float(plan["silo_kg"]), 3)
        wo.manual_add_kg = round(float(plan["manual_kg"]), 3)
        wo.oil_liters = float(plan["oil_liters"])
        wo.oil_enabled = bool(plan["oil_enabled"])
        wo.oil_duration_s = int(plan["oil_duration_s"] or 0)
        wo.oil_delay_s = int(plan["oil_delay_s"] or 0)
    return plan


def dispatch_writes(session: Session, wo: WorkOrder, *, remaining_batches: int) -> list[tuple[str, Any]]:
    """
    القيم التي يُكتبها أمر الشغل داخل وحدة التحكم — مصدر واحد للحقيقة.

    * ``WEIGHT_SP`` = **وزن الميزان المطلوب = خامات الصوامع فقط** (مثال: ذرة 500 كجم)،
      وليس وزن الباتشة الكامل، لأن الإضافات اليدوية تُضاف بعد توقف الساقية والزيت يُضخ في الخلاط.
    * ``OIL_DUR_SP`` = ثواني ضخ الزيت المحسوبة من التركيبة (لترات ÷ معدل الطلمبة المعاير).
    * ``OIL_DLY_SP`` = تأخير بدء الرش بعد بدء الخلط من إعدادات المعايرة.
    * ``CFG_OIL_EN`` = وجود زيت/سائل في التركيبة نفسه.
    """
    raw = float(wo.raw_weight_kg or 0.0)
    manual = float(getattr(wo, "manual_add_kg", 0.0) or 0.0)
    try:
        # المصدر الأول والأخير: إصدار التركيبة (يصحّح أي تصنيف تغيّر بعد إصدار الأمر)
        plan = sync_work_order_dosing(session, wo)
        if plan:
            raw = float(plan["silo_kg"])
            manual = float(plan["manual_kg"])
    except Exception:
        if raw <= 0:
            raw = max(0.0, float(wo.batch_size_kg) - manual)
    raw = round(max(0.0, raw), 3)
    writes: list[tuple[str, Any]] = [
        ("WEIGHT_SP", raw),
        ("REQ_BATCH_SP", int(remaining_batches)),
        ("CFG_SGL_BCH", True),
        ("MIX_TIME_SP", int(wo.mix_time_s)),
        ("CFG_OIL_EN", bool(wo.oil_enabled) and float(wo.oil_liters or 0.0) > 0),
    ]
    if wo.oil_enabled and float(wo.oil_liters or 0.0) > 0:
        writes.append(("OIL_DLY_SP", max(0, int(wo.oil_delay_s))))
        writes.append(("OIL_DUR_SP", max(1, int(wo.oil_duration_s))))
    # 2.11.2 — التشخيص الذي كان غائباً: «الأسكادا لم ترسل أمر الزيت» أشهر شكوى على
    # الخط، وسببها في الشاشة لا في الـ PLC. نُسجّل سبب عدم الكتابة صراحةً في السجل
    # بدل صمت يُفسَّر كعطل. الأسباب الثلاثة الواقعية:
    #   • لا خامة زيت/سائل في التركيبة ⇒ `oil_kg` = 0 ⇒ لا لترات ولا مدة.
    #   • طولبة غير معايَرة (لتر/ثانية = 0) ⇒ `seconds_for_liters` ترفع خطأً عند
    #     الإصدار، لكن أمراً قديماً محفوظاً بمدة 0 لا يُكتب.
    #   • جرعة تساوي صفر ثانية بعد التقريب.
    try:
        if not bool(wo.oil_enabled):
            _logger.info(
                "OIL SKIP %s: لا خامة زيت/سائل في التركيبة — لا ضخ ولا وقت انتظار",
                wo.order_number,
            )
        elif float(wo.oil_liters or 0.0) <= 0:
            _logger.info("OIL SKIP %s: الوزن المُشتق للزيت صفر ⇒ لا لترات", wo.order_number)
        elif int(wo.oil_duration_s or 0) <= 0:
            _logger.warning(
                "OIL SKIP %s: مدة الضخ المحسوبة صفر (لترات=%.3f) — راجع معايرة الطلمبة",
                wo.order_number,
                float(wo.oil_liters or 0.0),
            )
    except Exception:  # pragma: no cover - تشخيص لا يعطّل الإرسال
        pass
    return writes


async def validate_and_dispatch_work_order_to_plc(
    session: Session,
    *,
    work_order_id: int,
    runtime: Any,
    username: str,
    user_role: str,
    force_redispatch: bool = False,
) -> dict[str, Any]:
    """
    Independent PLC Validation & Handshake Dispatch Layer:
    1. Checks WO status, Recipe 100% integrity & Setpoint Limits
    2. Checks anti-duplicate dispatch guard
    3. Checks PLC connection & line idle readiness (SYS_RUN == False, no active faults)
    4. Writes setpoints, resets order batch counter, verifies read-back, and logs result
    """
    wo = session.get(WorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر التشغيل غير موجود")
    if wo.status in ("DRAFT", "CANCELLED", "COMPLETED"):
        raise ValueError(f"لا يمكن إرسال أمر تشغيل بحالة {wo.status} إلى الـ PLC — اعتمد الأمر أولاً")
    if wo.plc_dispatched and not force_redispatch:
        raise RuntimeError(f"تم إرسال أمر التشغيل {wo.order_number} مسبقاً إلى الـ PLC — تم منع الإرسال المكرر")

    ver = session.get(RecipeVersion, wo.recipe_version_id)
    if ver is None or abs(ver.total_percentage - 100.0) > 0.05:
        raise ValueError("تركيبة أمر التشغيل غير مكتملة النسب (100%)")

    if runtime.operating_mode != "CONTROL_ENABLED":
        raise PermissionError("النظام في وضع المراقبة فقط (READ_ONLY) — فعّل وضع التحكم الحي بعد فحص الاتصال أولاً")

    state = runtime.get_public_state()
    if state["data_quality"] != "LIVE":
        raise ConnectionError("الاتصال بالـ PLC غير نشط أو القراءات متقادمة — تحقق من اتصال الشبكة بالـ PLC قبل تحميل الأمر")

    vals = state["values"]
    if vals.get("SYS_RUN"):
        raise RuntimeError("الخط في حالة تشغيل حالياً (SYS_RUN=1) — أوقف الخط أولاً قبل تحميل طلبية جديدة")
    if vals.get("MIX_HAS_BCH") or vals.get("DUMP_IN_PROG"):
        # 2.11.3 — الرفض صحيح لكنه كان طريقاً مسدوداً: المشغّل لا يعرف كيف يفرّغ.
        # النص الآن يقول الطريق بالحرف، ووحدة التحكم هي من يحرّر الذاكرة (لا الساسكادا).
        raise RuntimeError(
            "توجد شحنة عالقة داخل الخلاط — لا تُمسح الذاكرة برمجياً لأن الشحنة مادية. "
            "أفرغها من «تفريغ الشحنة العالقة»: إيقاف الخط ← الوضع يدوي ← تشغيل الساقية والبريمة "
            "وفتح بوابة التفريغ 5 ثوانٍ على الأقل ثم إغلاقها، وعندها تُعلن وحدة التحكم الفراغ "
            "وتُقبل الطلبية الجديدة. الطلبية القديمة لا تُستأنف."
        )
    if vals.get("ANY_OV_FLT") or vals.get("FLT_ESTOP"):
        raise RuntimeError("يوجد عطل طوارئ أو أوفرلود نشط باللوحة — أصلح العطل أولاً")

    remaining_batches = max(1, int(wo.planned_batches - wo.completed_batches))

    # مزامنة الجرعات مع التركيبة قبل الكتابة (زيت/إضافات/وزن ميزان)
    sync_work_order_dosing(session, wo)

    # Execute verified writes with read-back confirmation
    writes = dispatch_writes(session, wo, remaining_batches=remaining_batches)
    results = []
    for sym, val in writes:
        res = await runtime.execute_write(
            symbol=sym,
            value=val,
            username=username,
            user_role=user_role,
            command_token=f"WO-{wo.id}-{sym}-{secrets.token_hex(3)}",
        )
        if not res.get("confirmed", True):
            raise RuntimeError(f"فشل تأكيد قراءة القيمة المرسلة على السجل {sym} في الـ PLC")
        results.append(res)

    # Reset PLC order done counter (%M72.2 RST_DONE_BTN) so PLC executes exact remaining_batches
    await runtime.execute_write(
        symbol="RST_DONE_BTN",
        value=True,
        username=username,
        user_role=user_role,
        command_token=f"WO-{wo.id}-RSTDONE-{secrets.token_hex(3)}",
    )

    now = local_now()
    wo.plc_dispatched = True
    wo.plc_dispatched_at = now
    wo.plc_dispatch_token = secrets.token_hex(8)
    # تجميد سياق الإرسال على أمر الشغل: كل باتشة تُنتج لاحقاً تُنسخ هذا السياق
    # (الرمز + الوقت + الباتشات المتبقية + القيم المكتوبة على الـ PLC) فتبقى سلسلة
    # الأمر ← الإرسال ← الباتشة قابلة للتدقيق حتى لو تعدّدت الأوامر على الخط.
    wo.plc_dispatch_context = json.dumps(
        {
            "dispatch_token": wo.plc_dispatch_token,
            "dispatched_at": now.isoformat(),
            "dispatched_by": username,
            "remaining_batches": remaining_batches,
            "batch_size_kg": wo.batch_size_kg,
            "plc_writes": {sym: val for sym, val in writes} | {"RST_DONE_BTN": True},
        },
        ensure_ascii=False,
    )
    wo.status = "RUNNING"
    if not wo.actual_start_at:
        wo.actual_start_at = now

    # Bind active work order inside runtime historian context
    runtime.set_active_work_order(wo.id)

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="DISPATCH_WORK_ORDER_TO_PLC",
        entity_type="WorkOrder",
        entity_id=wo.order_number,
        new_value={
            "batch_size_kg": wo.batch_size_kg,
            "remaining_batches": remaining_batches,
            "mix_time_s": wo.mix_time_s,
            "oil_enabled": wo.oil_enabled,
            "oil_delay_s": wo.oil_delay_s,
            "oil_duration_s": wo.oil_duration_s,
            "confirmed_tags": len(results),
        },
        source="PLC_DISPATCH_LAYER",
    )
    return {
        "ok": True,
        "order_number": wo.order_number,
        "status": wo.status,
        "dispatched_batches": remaining_batches,
        "batch_size_kg": wo.batch_size_kg,
        "confirmed_writes": results,
    }


def work_order_sheet(session: Session, work_order_id: int) -> dict[str, Any]:
    """Everything the line needs to know about one work order, in one payload:

    customer, recipe identity, the full component breakdown (hoppers, manual additives,
    oil), the technician, the issuer and every batch already produced under this number.
    """
    from pluto_scada.db.models import ProductionBatch

    wo = session.get(WorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر التشغيل غير موجود")

    try:
        sync_work_order_dosing(session, wo)
    except Exception:
        pass  # ورقة الأمر تُعرض حتى لو تعذّر الاشتقاق — لا تُخفي بيانات تاريخية

    breakdown: dict[str, Any] | None = None
    if wo.recipe_id:
        try:
            breakdown = recipe_breakdown(session, wo.recipe_id, wo.recipe_version.version_no if wo.recipe_version else None)
        except ValueError:
            breakdown = None

    batches = session.scalars(
        select(ProductionBatch)
        .where(ProductionBatch.work_order_id == wo.id)
        .order_by(ProductionBatch.id)
    ).all()

    return {
        "id": wo.id,
        "order_number": wo.order_number,
        "status": wo.status,
        "customer_id": wo.customer_id,
        "customer_name": wo.customer.name if wo.customer else "—",
        "recipe_id": wo.recipe_id,
        "recipe_code": wo.recipe.code if wo.recipe else "—",
        "recipe_name": wo.recipe.name if wo.recipe else "—",
        "recipe_version_no": wo.recipe_version.version_no if wo.recipe_version else None,
        "batch_size_kg": wo.batch_size_kg,
        "planned_batches": wo.planned_batches,
        "completed_batches": wo.completed_batches,
        "total_required_kg": wo.total_required_kg,
        "actual_produced_kg": wo.actual_produced_kg,
        "delivered_kg": wo.delivered_kg,
        "technician_name": wo.technician_name,
        "issued_by": wo.created_by,
        "issued_by_role": wo.issued_by_role,
        "approved_by": wo.approved_by,
        "created_at": wo.created_at.strftime("%Y-%m-%d %H:%M") if wo.created_at else None,
        "planned_start_at": wo.planned_start_at.strftime("%Y-%m-%d %H:%M") if wo.planned_start_at else None,
        "actual_start_at": wo.actual_start_at.strftime("%Y-%m-%d %H:%M") if wo.actual_start_at else None,
        "notes": wo.notes,
        "mix_time_s": wo.mix_time_s,
        "oil_enabled": wo.oil_enabled,
        "oil_delay_s": wo.oil_delay_s,
        "oil_duration_s": wo.oil_duration_s,
        "oil_liters": wo.oil_liters,
        "raw_weight_kg": wo.raw_weight_kg,
        "manual_add_kg": wo.manual_add_kg,
        "silo_no": wo.silo_no,
        "manual_add_enabled": wo.manual_add_enabled,
        "breakdown": breakdown,
        "batches": [
            {
                "id": b.id,
                "batch_number": b.batch_number,
                "production_date": b.production_date,
                "status": b.status,
                "operator_name": b.operator_name,
                "target_weight_kg": b.target_weight_kg,
                "actual_output_weight_kg": b.actual_output_weight_kg,
            }
            for b in batches
        ],
    }

# ===========================================================================
# تعديل وحذف أمر التشغيل — ما دام لم يدخل حيّز التنفيذ الفعلي
# ===========================================================================
WO_EDITABLE_STATUSES = {"DRAFT", "APPROVED", "WAITING"}
WO_EDITABLE_FIELDS = {
    "customer_id",
    "recipe_id",
    "total_required_kg",
    "batch_size_kg",
    "oil_enabled",
    "oil_delay_s",
    "oil_duration_s",
    "mix_time_s",
    "manual_add_enabled",
    "planned_start_at",
    "planned_finish_at",
    "notes",
    "technician_name",
}


def work_order_lock_reason(session: Session, wo: WorkOrder) -> str | None:
    """سبب قفل أمر التشغيل — None يعني أنه ما زال قابلاً للتعديل والحذف."""
    from pluto_scada.db.models import ProductionBatch

    if wo.status in ("RUNNING", "PAUSED", "COMPLETED"):
        return (
            f"أمر التشغيل {wo.order_number} في حالة {wo.status}: "
            "دخل حيّز التنفيذ على الخط ولا يُعدَّل ولا يُحذف"
        )
    if wo.plc_dispatched or wo.actual_start_at:
        return f"أمر التشغيل {wo.order_number} تم تحميله على وحدة التحكم — مقفول بعد التحميل"
    if (wo.completed_batches or 0) > 0:
        return f"أمر التشغيل {wo.order_number} أنتج {wo.completed_batches} باتشة فعلياً — مقفول"
    exists = session.scalar(select(ProductionBatch.id).where(ProductionBatch.work_order_id == wo.id).limit(1))
    if exists:
        return f"يوجد باتشات مسجّلة على أمر التشغيل {wo.order_number} — مقفول"
    return None


def update_work_order(
    session: Session,
    *,
    work_order_id: int,
    changes: dict[str, Any],
    username: str,
    user_role: str,
    force: bool = False,
    admin_override: bool = False,
) -> WorkOrder:
    """تعديل أمر تشغيل بصلاحية الإصدار نفسها، ما دام لم يبدأ تنفيذه.

    ``admin_override`` = المستخدم يملك ``user.manage`` (مدير النظام): يستطيع تجاوز قفل
    «بدأ التنفيذ» بـ ``force`` صريح. وهذا قرار **صلاحية** لا اسم دور قديم.
    """
    wo = session.get(WorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر التشغيل غير موجود")
    reason = work_order_lock_reason(session, wo)
    if reason and not (admin_override and force):
        raise PermissionError(reason)

    before: dict[str, Any] = {}
    applied: dict[str, Any] = {}
    for field_name in list(changes.keys()):
        if field_name not in WO_EDITABLE_FIELDS:
            continue
        raw = changes[field_name]
        old = getattr(wo, field_name, None)
        if field_name in ("total_required_kg", "batch_size_kg"):
            if raw in (None, ""):
                continue
            val = round(float(raw), 2)
            if val <= 0:
                raise ValueError("الكمية وحجم الباتشة يجب أن يكونا أكبر من صفر")
            if field_name == "batch_size_kg":
                lo, hi = SETPOINT_LIMITS["WEIGHT_SP"]
                if not (lo <= val <= hi):
                    raise ValueError(f"حجم الباتشة ({val} كجم) خارج حدود الميزان [{lo}..{hi}]")
        elif field_name in ("oil_enabled", "manual_add_enabled"):
            val = bool(raw)
        elif field_name in ("oil_delay_s", "oil_duration_s", "mix_time_s"):
            val = int(raw)
        elif field_name in ("customer_id", "recipe_id"):
            val = int(raw)
            if field_name == "recipe_id":
                rec = session.get(Recipe, val)
                if rec is None or rec.status != "APPROVED":
                    raise ValueError("التركيبة يجب أن تكون موجودة ومعتمدة")
        elif field_name in ("planned_start_at", "planned_finish_at"):
            val = None if not raw else datetime.fromisoformat(str(raw).replace("Z", "").replace("T", " "))
        else:
            val = raw
        if val == old:
            continue
        before[field_name] = str(old)
        setattr(wo, field_name, val)
        applied[field_name] = str(val)

    if not applied:
        return wo

    if "total_required_kg" in applied or "batch_size_kg" in applied:
        wo.planned_batches = max(1, int(math.ceil(float(wo.total_required_kg) / float(wo.batch_size_kg))))

    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="WORK_ORDER_EDIT",
        entity_type="WorkOrder",
        entity_id=wo.order_number,
        old_value=before,
        new_value=applied,
    )
    session.flush()
    return wo


def delete_work_order(
    session: Session,
    *,
    work_order_id: int,
    username: str,
    user_role: str,
    force: bool = False,
    admin_override: bool = False,
) -> dict[str, Any]:
    """حذف أمر تشغيل ما دام لم يبدأ تنفيذه — مع إفراج حجوزات الخامات الخاصة به."""
    from pluto_scada.db.models import StockReservation

    wo = session.get(WorkOrder, work_order_id)
    if wo is None:
        raise ValueError("أمر التشغيل غير موجود")
    reason = work_order_lock_reason(session, wo)
    if reason and not (admin_override and force):
        raise PermissionError(reason)

    reservations = session.scalars(
        select(StockReservation).where(StockReservation.work_order_id == wo.id)
    ).all()
    released_kg = 0.0
    for r in reservations:
        released_kg += float(r.qty_kg or 0)
        session.delete(r)

    order_number = wo.order_number
    snapshot = {
        "order_number": order_number,
        "status": wo.status,
        "customer_id": wo.customer_id,
        "recipe_id": wo.recipe_id,
        "total_required_kg": wo.total_required_kg,
        "released_reservations_kg": released_kg,
    }
    session.delete(wo)
    log_audit(
        session,
        username=username,
        user_role=user_role,
        action="WORK_ORDER_DELETE",
        entity_type="WorkOrder",
        entity_id=order_number,
        old_value=snapshot,
        new_value={"forced": bool(reason)},
    )
    session.flush()
    return {
        "ok": True,
        "order_number": order_number,
        "released_reservations_kg": released_kg,
        "message_ar": f"تم حذف أمر التشغيل {order_number} وإفراج {released_kg:,.1f} كجم من الحجوزات",
    }
