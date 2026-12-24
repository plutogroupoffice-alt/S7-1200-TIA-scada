"""
Two-Stage Automatic Pipeline Batch Historian:
Tracks parallel Scale Hopper Stage (AUTO_STEP) and Mixer/Oil/Discharge Stage (MIX_STEP)
directly from verified PLC states with power-loss recovery and strict anti-duplication.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import local_now
from pluto_scada.db.models import (
    BatchEvent,
    BatchWeight,
    Operator,
    ProductionBatch,
    Shift,
    SystemSetting,
    User,
    WorkOrder,
)
from pluto_scada.services.code_generator import next_serial_code
from pluto_scada.services.inventory_service import consume_for_completed_batch


def next_batch_number(session: Session, *, prefix: str, now: datetime) -> str:
    """Day sequence derived from the highest number actually used — never reuses a gap."""
    day_prefix = f"{prefix}-{now.strftime('%y%m%d')}-"
    existing = session.scalars(
        select(ProductionBatch.batch_number).where(ProductionBatch.batch_number.like(f"{day_prefix}%"))
    ).all()
    day_seq = 0
    for num in existing:
        tail = str(num or "").rsplit("-", 1)[-1]
        if tail.isdigit():
            day_seq = max(day_seq, int(tail))
    day_seq += 1
    b_num = f"{day_prefix}{day_seq:04d}"
    while session.scalar(select(ProductionBatch.id).where(ProductionBatch.batch_number == b_num)) is not None:
        day_seq += 1
        b_num = f"{day_prefix}{day_seq:04d}"
    return b_num


class BatchHistorian:
    """
    Captures every real or simulated batch lifecycle automatically without manual operator entry.
    Maintains separate pipelines for PLC_LIVE vs SIMULATION so simulated batches never mix with live data.
    """

    def __init__(self) -> None:
        self._state: dict[str, dict[str, Any]] = {
            "PLC_LIVE": self._empty_pipe(),
            "SIMULATION": self._empty_pipe(),
        }

    @staticmethod
    def _empty_pipe() -> dict[str, Any]:
        return {
            "initialized": False,
            "prev_auto_step": 0,
            "prev_mix_step": 0,
            "prev_batch_count": None,
            "hopper_batch_id": None,
            "mixer_batch_id": None,
            "peak_mix_s": 0,
            "peak_oil_s": 0,
            "oil_dosing_logged": False,
        }

    def recover_open_batches(self, session: Session) -> None:
        """Reload any in-progress WEIGHING / MIXING batches after PC restart or power loss."""
        for scope, is_sim in (("PLC_LIVE", False), ("SIMULATION", True)):
            p = self._state[scope]
            w_batch = session.scalar(
                select(ProductionBatch)
                .where(ProductionBatch.status == "WEIGHING", ProductionBatch.is_simulated == is_sim)
                .order_by(ProductionBatch.id.desc())
            )
            m_batch = session.scalar(
                select(ProductionBatch)
                .where(ProductionBatch.status == "MIXING", ProductionBatch.is_simulated == is_sim)
                .order_by(ProductionBatch.id.desc())
            )
            if w_batch:
                p["hopper_batch_id"] = w_batch.id
            if m_batch:
                p["mixer_batch_id"] = m_batch.id
                p["peak_mix_s"] = m_batch.actual_mix_time_s or 0
                p["peak_oil_s"] = m_batch.actual_oil_duration_s or 0

    def _resolve_shift_and_operator(self, session: Session, now: datetime) -> tuple[int | None, int | None, str]:
        hr = now.hour
        shifts = session.scalars(select(Shift).where(Shift.is_active.is_(True))).all()
        chosen_shift_id = None
        for sh in shifts:
            if sh.start_hour < sh.end_hour:
                if sh.start_hour <= hr < sh.end_hour:
                    chosen_shift_id = sh.id
                    break
            else:
                if hr >= sh.start_hour or hr < sh.end_hour:
                    chosen_shift_id = sh.id
                    break
        # Attribute the batch to the person who is actually logged in at the line:
        # the last user who issued a control command (recorded by plc_routes).
        op = None
        active_uid = None
        try:
            row = session.scalar(select(SystemSetting).where(SystemSetting.key == "line_operator_user_id"))
            if row is not None and str(row.value or "").strip().isdigit():
                active_uid = int(str(row.value).strip())
        except Exception:
            active_uid = None

        if active_uid is not None:
            op = session.scalar(select(Operator).where(Operator.user_id == active_uid))
            if op is None:
                user = session.get(User, active_uid)
                if user is not None:
                    op = Operator(
                        code=next_serial_code(session, Operator, "code", "OP", width=4),
                        name=user.full_name or user.username,
                        shift_id=chosen_shift_id,
                        user_id=user.id,
                    )
                    session.add(op)
                    session.flush()

        if op is None:
            op = session.scalar(select(Operator).where(Operator.is_active.is_(True)).order_by(Operator.id))
        return chosen_shift_id, (op.id if op else None), (op.name if op else "مشغّل الوردية")

    def _get_oil_calibration(self, session: Session) -> tuple[bool, float]:
        settings = {r.key: r.value for r in session.scalars(select(SystemSetting)).all()}
        doc = str(settings.get("oil_calibration_documented", "false")).lower() in ("true", "1", "yes")
        try:
            fac = float(settings.get("oil_calibration_kg_per_sec", "0.0") or 0.0)
        except ValueError:
            fac = 0.0
        return (doc and fac > 0.0), fac

    def _add_event(
        self,
        session: Session,
        batch_id: int,
        code: str,
        name_ar: str,
        tag: str,
        step_val: int | None,
        wt_kg: float | None,
        details: str | None = None,
    ) -> None:
        # Idempotent milestone check per batch
        exists = session.scalar(
            select(BatchEvent.id).where(BatchEvent.batch_id == batch_id, BatchEvent.event_code == code).limit(1)
        )
        if exists is None:
            session.add(
                BatchEvent(
                    batch_id=batch_id,
                    event_code=code,
                    event_name_ar=name_ar,
                    plc_trigger_tag=tag,
                    plc_step_value=step_val,
                    weight_snapshot_kg=wt_kg,
                    details=details,
                )
            )

    def process_frame(
        self,
        session: Session,
        *,
        values: dict[str, Any],
        is_simulated: bool,
        active_work_order_id: int | None = None,
        active_operator_name: str | None = None,
    ) -> dict[str, Any]:
        scope = "SIMULATION" if is_simulated else "PLC_LIVE"
        p = self._state[scope]
        now = local_now()

        auto_step = int(values.get("AUTO_STEP", 0))
        mix_step = int(values.get("MIX_STEP", 0))
        batch_cnt = int(values.get("BATCH_COUNT", 0))
        act_wt = float(values.get("ACT_WEIGHT", 0.0))

        if not p["initialized"]:
            p["prev_auto_step"] = auto_step
            p["prev_mix_step"] = mix_step
            p["prev_batch_count"] = batch_cnt
            p["initialized"] = True
            return self._summary(p)

        # ---- STAGE 1: WEIGHING HOPPER PIPELINE (AUTO_STEP) ----
        # 1 & 2: Batch Started & Weighing Started (AUTO_STEP enters 9 or 10)
        if auto_step in (9, 10) and p["hopper_batch_id"] is None and bool(values.get("SYS_RUN")):
            b = self._create_new_batch(
                session,
                values=values,
                is_simulated=is_simulated,
                scope=scope,
                now=now,
                active_work_order_id=active_work_order_id,
                active_operator_name=active_operator_name,
            )
            p["hopper_batch_id"] = b.id
            self._add_event(session, b.id, "BATCH_STARTED", "بدء دورة باتشة جديدة وتصفير الميزان", "AUTO_STEP", auto_step, act_wt)

        hb_id = p["hopper_batch_id"]
        if hb_id is not None:
            if auto_step == 10:
                self._add_event(session, hb_id, "WEIGHING_STARTED", "بدء رفع الخامة إلى حلة الميزان", "Q_SAQ_MEZ", 10, act_wt)
            elif auto_step == 20:
                self._add_event(
                    session, hb_id, "TARGET_REACHED", "الوصول لنقطة فصل الساقية وبداية التهدئة", "CUTOFF_WT", 20,
                    float(values.get("STOP_SNAP_WT", act_wt)),
                )
            elif auto_step in (28, 30, 35):
                self._add_event(
                    session, hb_id, "WEIGHING_COMPLETED", "اكتمال واستقرار وزن الخامة بالميزان", "FINAL_BCH_WT", auto_step,
                    float(values.get("FINAL_BCH_WT", act_wt)),
                )
                self._upsert_batch_weights(session, hb_id, values)
            elif auto_step in (40, 45):
                # Snapshot final hopper weights BEFORE parallel loop overwrites %VD212..236!
                self._upsert_batch_weights(session, hb_id, values)
                self._add_event(
                    session, hb_id, "DISCHARGE_STARTED", "فتح بوابة الميزان وإنزال الشحنة للخلاط", "Q_GATE_MEZ", auto_step,
                    float(values.get("POST_ADD_WT", values.get("FINAL_BCH_WT", act_wt))),
                )
                # Handoff from Hopper Slot -> Mixer Slot when Mixer receives the batch!
                if (mix_step == 50 or bool(values.get("MIX_HAS_BCH"))) and p["mixer_batch_id"] is None:
                    hb = session.get(ProductionBatch, hb_id)
                    if hb:
                        hb.status = "MIXING"
                    p["mixer_batch_id"] = hb_id
                    p["hopper_batch_id"] = None
                    p["peak_mix_s"] = 0
                    p["peak_oil_s"] = 0
                    p["oil_dosing_logged"] = False

        # Fallback: If PLC started mixing a batch that was already in hopper before SCADA connected
        if mix_step == 50 and p["mixer_batch_id"] is None:
            if p["hopper_batch_id"] is not None:
                hb = session.get(ProductionBatch, p["hopper_batch_id"])
                if hb:
                    self._upsert_batch_weights(session, hb.id, values)
                    hb.status = "MIXING"
                p["mixer_batch_id"] = p["hopper_batch_id"]
                p["hopper_batch_id"] = None
            else:
                mb = self._create_new_batch(
                    session,
                    values=values,
                    is_simulated=is_simulated,
                    scope=scope,
                    now=now,
                    active_work_order_id=active_work_order_id,
                    active_operator_name=active_operator_name,
                    initial_status="MIXING",
                )
                self._upsert_batch_weights(session, mb.id, values)
                p["mixer_batch_id"] = mb.id
            p["peak_mix_s"] = 0
            p["peak_oil_s"] = 0
            p["oil_dosing_logged"] = False

        # ---- STAGE 2: MIXER, OIL DOSING & PNEUMATIC DISCHARGE PIPELINE (MIX_STEP) ----
        mb_id = p["mixer_batch_id"]
        if mb_id is not None:
            mb = session.get(ProductionBatch, mb_id)
            if mb is not None:
                if mix_step == 50:
                    self._add_event(session, mb.id, "MIXING_STARTED", "بدء مرحلة الخلط الأوتوماتيكي بالخلاط", "MIX_STEP", 50, mb.actual_output_weight_kg)
                    cur_mix_s = int(values.get("MIX_ELAP_S", 0))
                    cur_oil_s = int(values.get("OIL_ELAP_S", 0))
                    p["peak_mix_s"] = max(p["peak_mix_s"], cur_mix_s)
                    p["peak_oil_s"] = max(p["peak_oil_s"], cur_oil_s)
                    mb.actual_mix_time_s = p["peak_mix_s"]
                    mb.actual_oil_duration_s = p["peak_oil_s"]

                    if (bool(values.get("OIL_ACT_RUN")) or bool(values.get("Q_OIL_PMP"))) and not p["oil_dosing_logged"]:
                        p["oil_dosing_logged"] = True
                        self._add_event(
                            session, mb.id, "OIL_DOSING", "بدء تشغيل مضخة الزيت وضخ الجرعة الموقوتة بالخلاط",
                            "Q_OIL_PMP", 50, None, f"مدة الضخ المضبوطة: {mb.oil_duration_sp_s} ثانية",
                        )

                elif mix_step in (70, 75, 78, 80):
                    # Capture exact peak mix & oil durations before PLC resets OIL_ELAP_S at 70->75!
                    mb.actual_mix_time_s = max(p["peak_mix_s"], int(values.get("MIX_ELAP_S", 0)), mb.mix_time_sp_s if mix_step >= 70 else 0)
                    if mb.oil_enabled:
                        mb.actual_oil_duration_s = max(p["peak_oil_s"], int(values.get("OIL_ELAP_S", 0)))
                    self._add_event(
                        session, mb.id, "MIXING_COMPLETED", "انتهاء الخلط وفتح بوابة الخلاط النيوماتيك للتفريغ",
                        "Q_GATE_MIX", mix_step, mb.actual_output_weight_kg,
                    )

        # ---- STAGE 3: CONFIRMED BATCH COMPLETION (BATCH_COUNT INCREMENT) ----
        prev_cnt = p["prev_batch_count"]
        if prev_cnt is not None and batch_cnt > prev_cnt:
            # إشارة اكتمال واحدة = سجل باتشة واحد بالضبط. إذا قفز العداد بأكثر من 1
            # (فقدان فريمات وسط دورة) نُنشئ سجلاً لكل قيمة فاتت بدل ابتلاعها —
            # حارس التكرار داخل _finalize_completed_batch يمنع أي ازدواج.
            for missed_cnt in range(prev_cnt + 1, batch_cnt + 1):
                self._finalize_completed_batch(
                    session,
                    pipe=p,
                    values=values,
                    plc_batch_counter=missed_cnt,
                    is_simulated=is_simulated,
                    scope=scope,
                    now=now,
                    active_work_order_id=active_work_order_id,
                    active_operator_name=active_operator_name,
                    counter_gap=(missed_cnt < batch_cnt),
                )

        # ---- STAGE 4: ABORT & POWER-LOSS / RESET DETECTION ----
        if bool(values.get("MAN_CLR_DN")) and p["mixer_batch_id"] is not None:
            ab = session.get(ProductionBatch, p["mixer_batch_id"])
            if ab and ab.status != "COMPLETED":
                ab.status = "ABORTED"
                ab.ended_at = now
                ab.duration_s = max(1, int((now - ab.started_at).total_seconds()))
                self._add_event(
                    session, ab.id, "BATCH_ABORTED", "إلغاء وتفريغ يدوي للباتشة قبل اكتمال الدورة الأوتوماتيكية",
                    "MAN_CLR_DN", mix_step, ab.actual_output_weight_kg,
                )
            p["mixer_batch_id"] = None

        # If PLC returned to complete Idle (SYS_RUN=0, AUTO_STEP=0, MIX_STEP=0) after power loss / E-Stop reset
        # while an incomplete batch was still open, mark it INCOMPLETE_POWER_LOSS so it never hangs or corrupts counts
        if (not bool(values.get("SYS_RUN"))) and auto_step == 0 and mix_step == 0:
            for slot_key in ("hopper_batch_id", "mixer_batch_id"):
                open_id = p[slot_key]
                if open_id is not None:
                    ib = session.get(ProductionBatch, open_id)
                    if ib and ib.status in ("WEIGHING", "MIXING"):
                        ib.status = "INCOMPLETE_POWER_LOSS"
                        ib.ended_at = now
                        ib.duration_s = max(1, int((now - ib.started_at).total_seconds()))
                        self._add_event(
                            session, ib.id, "BATCH_POWER_LOSS",
                            "توقف غير مكتمل للباتشة (انقطاع تيار أو إعادة تهيئة الخط للوضع الخامل)",
                            "SYS_RUN", 0, ib.actual_output_weight_kg,
                        )
                    p[slot_key] = None

        p["prev_auto_step"] = auto_step
        p["prev_mix_step"] = mix_step
        p["prev_batch_count"] = batch_cnt
        session.flush()
        return self._summary(p)

    def _create_new_batch(
        self,
        session: Session,
        *,
        values: dict[str, Any],
        is_simulated: bool,
        scope: str,
        now: datetime,
        active_work_order_id: int | None,
        active_operator_name: str | None,
        initial_status: str = "WEIGHING",
    ) -> ProductionBatch:
        sh_id, op_id, op_default = self._resolve_shift_and_operator(session, now)
        wo = session.get(WorkOrder, active_work_order_id) if active_work_order_id else None
        # أمر تشغيل «صالح للربط» على هذا الخط: موجود، بنفس نطاق المحاكاة، وحالته تسمح
        # بالإنتاج (قيد التنفيذ/متوقف مؤقت/مكتمل جزئياً). أمر أُرسل فعلاً للـ PLC أو يعمل.
        def _linkable(w: WorkOrder | None) -> bool:
            return (
                w is not None
                and bool(w.is_simulated) == is_simulated
                and w.status in ("RUNNING", "PAUSED")
            )

        if not _linkable(wo):
            # Auto-link to the most recent RUNNING work order in same scope if any —
            # على خط الـ PLC الحقيقي لا نربط إلا أمراً أُرسل فعلاً للـ PLC (plc_dispatched)
            # حتى لا تلتصق باتشة عابرة بأمر لم يصل للخط بعد.
            stmt = select(WorkOrder).where(
                WorkOrder.status == "RUNNING",
                WorkOrder.is_simulated == is_simulated,
            )
            if not is_simulated:
                stmt = stmt.where(WorkOrder.plc_dispatched.is_(True))
            wo = session.scalar(stmt.order_by(WorkOrder.id.desc()))

        prefix = "SIM-BCH" if is_simulated else "BCH"
        seq_ts = now.strftime("%Y%m%d-%H%M%S")
        uid = f"{scope}-{seq_ts}-{secrets.token_hex(3).upper()}"
        b_num = next_batch_number(session, prefix=prefix, now=now)

        wt_sp = float(values.get("WEIGHT_SP", 0.0))
        oil_en = bool(values.get("CFG_OIL_EN", False))

        b = ProductionBatch(
            batch_uid=uid,
            batch_number=b_num,
            production_line="LINE-1",
            production_date=now.strftime("%Y-%m-%d"),
            started_at=now,
            status=initial_status,
            shift_id=sh_id,
            operator_id=op_id,
            operator_name=active_operator_name or op_default,
            customer_id=wo.customer_id if wo else None,
            work_order_id=wo.id if wo else None,
            recipe_id=wo.recipe_id if wo else None,
            recipe_version_id=wo.recipe_version_id if wo else None,
            target_weight_kg=wt_sp,
            actual_output_weight_kg=0.0,
            oil_enabled=oil_en,
            oil_delay_sp_s=int(values.get("OIL_DLY_SP", 0)) if oil_en else 0,
            oil_duration_sp_s=int(values.get("OIL_DUR_SP", 0)) if oil_en else 0,
            mix_time_sp_s=int(values.get("MIX_TIME_SP", 0)),
            data_source=scope,
            is_simulated=is_simulated,
            sampled_at=now,
            # تتبع الإرسال: الرمز والسياق المجمّد لحظة تحميل الأمر على الـ PLC
            dispatch_token=getattr(wo, "plc_dispatch_token", None) if wo else None,
            dispatch_context_json=getattr(wo, "plc_dispatch_context", None) if wo else None,
        )
        session.add(b)
        session.flush()
        return b

    def _upsert_batch_weights(self, session: Session, batch_id: int, values: dict[str, Any]) -> None:
        b = session.get(ProductionBatch, batch_id)
        if b is None:
            return
        # The session runs with autoflush off, so a BatchWeight inserted earlier in the same
        # frame would be invisible to the lookup below and the second upsert would violate
        # uq(batch_id). Flush the pending row first.
        session.flush()

        wt_sp = float(values.get("WEIGHT_SP", b.target_weight_kg or 0.0))
        eff_sp = float(values.get("EFF_SP_WT", wt_sp))
        cutoff = float(values.get("CUTOFF_WT", 0.0))
        snap = float(values.get("STOP_SNAP_WT", 0.0))
        stl1 = float(values.get("SETTLED_1_WT", 0.0))
        net_wt = float(values.get("FINAL_BCH_WT", 0.0)) or float(values.get("ACT_WEIGHT", 0.0))
        man_add = float(values.get("MANUAL_ADD_W", 0.0))
        tot_wt = float(values.get("POST_ADD_WT", 0.0)) or round(net_wt + man_add, 2)
        infl = float(values.get("MEAS_INFL_WT", 0.0))
        jogs = int(values.get("JOG_CNT_ACT", 0))

        target_ref = eff_sp if eff_sp > 0 else wt_sp
        err_kg = round(net_wt - target_ref, 3)
        err_g = round(err_kg * 1000.0, 1)
        acc_pct = round((net_wt / target_ref) * 100.0, 2) if target_ref > 0 else 100.0

        b.target_weight_kg = wt_sp
        b.actual_output_weight_kg = tot_wt if tot_wt > 0 else net_wt

        bw = session.scalar(select(BatchWeight).where(BatchWeight.batch_id == batch_id))
        if bw is None:
            bw = BatchWeight(
                batch_id=batch_id,
                weight_sp_kg=wt_sp,
                effective_sp_kg=eff_sp,
                cutoff_wt_kg=cutoff,
                stop_snap_wt_kg=snap,
                settled_1_wt_kg=stl1,
                actual_net_wt_kg=net_wt,
                manual_added_wt_kg=man_add,
                total_discharged_wt_kg=b.actual_output_weight_kg,
                measured_inflight_wt_kg=infl,
                jog_pulses_count=jogs,
                scale_zero_ok=bool(values.get("BCH_ZERO_OK", True)),
                scale_stable=bool(values.get("WT_IS_STABLE", True)),
                weight_error_kg=err_kg,
                weight_error_g=err_g,
                accuracy_pct=acc_pct,
            )
            session.add(bw)
        else:
            bw.weight_sp_kg = wt_sp
            bw.effective_sp_kg = eff_sp
            bw.cutoff_wt_kg = cutoff
            bw.stop_snap_wt_kg = snap
            bw.settled_1_wt_kg = stl1
            if net_wt > 0:
                bw.actual_net_wt_kg = net_wt
            bw.manual_added_wt_kg = man_add
            if tot_wt > 0:
                bw.total_discharged_wt_kg = tot_wt
            bw.measured_inflight_wt_kg = infl
            bw.jog_pulses_count = jogs
            bw.weight_error_kg = err_kg
            bw.weight_error_g = err_g
            bw.accuracy_pct = acc_pct
            # scale_zero_ok / scale_stable لا تُحدَّث هنا عمداً: قيمتهما الموثوقة
            # هي لحظة استقرار الوزن في مرحلة الوزن (أول التقاط)، والوزن أثناء
            # التفريغ متحرك بطبيعته فكان سيُوسم كل باتشة كـ"غير موثوقة" زوراً.

    def _finalize_completed_batch(
        self,
        session: Session,
        *,
        pipe: dict[str, Any],
        values: dict[str, Any],
        plc_batch_counter: int,
        is_simulated: bool,
        scope: str,
        now: datetime,
        active_work_order_id: int | None,
        active_operator_name: str | None,
        counter_gap: bool = False,
    ) -> ProductionBatch | None:
        # Strict Anti-Duplication Guard: check if this exact plc_batch_counter on today's date in this scope already completed
        dup = session.scalar(
            select(ProductionBatch).where(
                ProductionBatch.is_simulated == is_simulated,
                ProductionBatch.production_date == now.strftime("%Y-%m-%d"),
                ProductionBatch.plc_batch_counter == plc_batch_counter,
                ProductionBatch.status == "COMPLETED",
            )
        )
        if dup is not None:
            pipe["mixer_batch_id"] = None
            return None

        mb = session.get(ProductionBatch, pipe["mixer_batch_id"]) if pipe["mixer_batch_id"] else None
        # مفتاح ثانٍ لمنع التكرار: إن كانت الباتشة المحلولة نفسها قد أُقفلت بنفس رقم
        # عداد الـ PLC فلا يُنشأ سجل ثانٍ لها مهما تغيّرت حالة الأنبوب.
        if mb is not None and mb.status == "COMPLETED" and mb.plc_batch_counter == plc_batch_counter:
            pipe["mixer_batch_id"] = None
            return None
        if mb is None:
            mb = self._create_new_batch(
                session,
                values=values,
                is_simulated=is_simulated,
                scope=scope,
                now=now,
                active_work_order_id=active_work_order_id,
                active_operator_name=active_operator_name,
                initial_status="MIXING",
            )
            self._upsert_batch_weights(session, mb.id, values)

        if mb.actual_output_weight_kg <= 0:
            self._upsert_batch_weights(session, mb.id, values)
            if mb.actual_output_weight_kg <= 0:
                measured = float(values.get("FINAL_BCH_WT", 0.0) or 0.0)
                if measured > 0:
                    mb.actual_output_weight_kg = round(measured, 3)
                else:
                    # Zero fabricated data: a missing scale reading is recorded as missing,
                    # never replaced by the setpoint. Inventory is not posted for this batch
                    # until a supervisor corrects the weight.
                    mb.actual_output_weight_kg = 0.0
                    mb.data_quality_flag = "WEIGHT_MISSING"
                    self._add_event(
                        session, mb.id, "WEIGHT_MISSING",
                        "اكتملت الباتشة دون قراءة وزن فعلية من الميزان — "
                        "لم يُرحَّل استهلاك المخزن، ويلزم تصحيح الوزن من المشرف",
                        "FINAL_BCH_WT", 0, 0.0,
                    )

        if counter_gap:
            # هذه الباتشة الوسطى اكتملت فعلاً على الـ PLC لكن فريماتها ضاعت مع قفزة
            # العداد — لا يوجد وزن حقيقي لها. تُصفَّر ولا يُرحَّل مخزونها حتى يصحّح
            # المشرف، بدل ترحيل وزن باتشة أخرى كأنها لها (بيانات مُختلقة).
            mb.actual_output_weight_kg = 0.0
            flags = [x for x in str(mb.data_quality_flag or "").split(",") if x]
            for fl in ("WEIGHT_MISSING", "COUNTER_GAP"):
                if fl not in flags:
                    flags.append(fl)
            mb.data_quality_flag = ",".join(flags)
            self._add_event(
                session, mb.id, "COUNTER_GAP",
                "قفز عداد الباتشات — فُقدت فريمات هذه الباتشة الوسطى، سُجّلت بلا وزن "
                "فعلي وتنتظر تصحيح المشرف",
                "BATCH_COUNT", plc_batch_counter, 0.0,
            )

        # مفتاح جودة ثالث: قراءة وزن غير موثوقة (ميزان غير مصفّر أو إشارة غير مستقرة
        # لحظة الالتقاط). الوزن يُحفظ كما قُرئ لكنه يُوسم ويُجمَّد ترحيل المخزن حتى
        # يراجعه المشرف — القيمة قد تكون قريبة من الحقيقية لكنها غير مضمونة.
        if mb.actual_output_weight_kg > 0:
            bw_row = session.scalar(select(BatchWeight).where(BatchWeight.batch_id == mb.id))
            if bw_row is not None and (not bw_row.scale_zero_ok or not bw_row.scale_stable):
                flags = [x for x in str(mb.data_quality_flag or "").split(",") if x]
                if "WEIGHT_UNRELIABLE" not in flags:
                    flags.append("WEIGHT_UNRELIABLE")
                    mb.data_quality_flag = ",".join(flags)
                    self._add_event(
                        session, mb.id, "WEIGHT_UNRELIABLE",
                        "اكتملت الباتشة بقراءة وزن غير موثوقة من الميزان "
                        f"(zero_ok={bw_row.scale_zero_ok}, stable={bw_row.scale_stable}) — "
                        "تُجمَّد ترحيل المخزن لحين مراجعة المشرف",
                        "FINAL_BCH_WT", 0, mb.actual_output_weight_kg,
                    )

        mb.plc_batch_counter = plc_batch_counter
        mb.ended_at = now
        mb.duration_s = max(1, int((now - mb.started_at).total_seconds()))
        mb.actual_mix_time_s = max(pipe["peak_mix_s"], mb.actual_mix_time_s, mb.mix_time_sp_s)
        if mb.oil_enabled:
            mb.actual_oil_duration_s = max(pipe["peak_oil_s"], mb.actual_oil_duration_s, mb.oil_duration_sp_s)
            cal_ok, cal_factor = self._get_oil_calibration(session)
            if cal_ok:
                mb.oil_calibration_factor = cal_factor
                mb.oil_quantity_kg = round(mb.actual_oil_duration_s * cal_factor, 3)
            else:
                mb.oil_calibration_factor = None
                mb.oil_quantity_kg = None

        mb.status = "COMPLETED"
        mb.sampled_at = now

        self._add_event(
            session, mb.id, "BATCH_COMPLETED",
            f"اكتمال تفريغ الباتشة بنجاح واعتمادها برقم عداد {plc_batch_counter}",
            "BATCH_COUNT", plc_batch_counter, mb.actual_output_weight_kg,
        )

        # Update linked Work Order actual counters
        if mb.work_order_id:
            wo = session.get(WorkOrder, mb.work_order_id)
            if wo:
                wo.completed_batches = int(wo.completed_batches) + 1
                wo.actual_produced_kg = round(float(wo.actual_produced_kg) + mb.actual_output_weight_kg, 3)
                if wo.completed_batches >= wo.planned_batches:
                    wo.status = "COMPLETED"
                    wo.actual_finish_at = now

        # Deduct Raw Materials & Credit Finished Product Inventory automatically
        consume_for_completed_batch(session, mb)

        pipe["mixer_batch_id"] = None
        pipe["peak_mix_s"] = 0
        pipe["peak_oil_s"] = 0
        pipe["oil_dosing_logged"] = False
        return mb

    def close_mixer_batch_manually(
        self,
        session: Session,
        *,
        values: dict[str, Any],
        is_simulated: bool = False,
        reason_ar: str,
        now: datetime | None = None,
    ) -> ProductionBatch | None:
        """2.11.4 — إقفال الباتشة التي فُرِّغت باستكمال/تفريغ يدوي.

        الحالة: دورتها لم تكتمل في السكونس (توقف الخط)، لكن **منتجها خرج فعلاً**
        عبر البوابة. تركها `MIXING` إلى الأبد يعني أن أمر التشغيل لا يتقدّم أبداً
        وأن الشحنة تُمحى من السجل بعد إعادة التشغيل.

        لذلك تُقفل هنا بوسم `MANUAL_COMPLETED`، وتُحدَّث عدادات أمر التشغيل
        والوزن الفعلي كما في الإقفال الآلي — لكن **بلا ترحيل مخزون تلقائي**:
        ترحيل الخامات يحتاج قراءة وزن موثوقة، ويراها المشرف.
        """
        scope = "SIMULATION" if is_simulated else "PLC_LIVE"
        pipe = self._state[scope]
        bid = pipe.get("mixer_batch_id")
        if bid is None:
            return None
        mb = session.get(ProductionBatch, bid)
        if mb is None:
            pipe["mixer_batch_id"] = None
            return None
        ts = now or local_now()

        if mb.status != "COMPLETED":
            if mb.actual_output_weight_kg <= 0:
                measured = float(values.get("FINAL_BCH_WT", 0.0) or 0.0)
                mb.actual_output_weight_kg = round(measured, 3) if measured > 0 else 0.0
                if mb.actual_output_weight_kg <= 0:
                    flags = [x for x in str(mb.data_quality_flag or "").split(",") if x]
                    if "WEIGHT_MISSING" not in flags:
                        flags.append("WEIGHT_MISSING")
                        mb.data_quality_flag = ",".join(flags)
            mb.ended_at = ts
            mb.duration_s = max(1, int((ts - mb.started_at).total_seconds()))
            mb.actual_mix_time_s = max(pipe.get("peak_mix_s", 0), mb.actual_mix_time_s or 0)
            mb.status = "COMPLETED"
            mb.sampled_at = ts
            self._add_event(
                session,
                mb.id,
                "BATCH_MANUALLY_COMPLETED",
                reason_ar,
                "SW_GATE_MIX",
                int(values.get("MIX_STEP") or 0),
                mb.actual_output_weight_kg,
            )
            if mb.work_order_id:
                wo = session.get(WorkOrder, mb.work_order_id)
                if wo is not None:
                    wo.completed_batches = int(wo.completed_batches) + 1
                    wo.actual_produced_kg = round(
                        float(wo.actual_produced_kg) + mb.actual_output_weight_kg, 3
                    )
                    if wo.completed_batches >= wo.planned_batches:
                        wo.status = "COMPLETED"
                        wo.actual_finish_at = ts

        pipe["mixer_batch_id"] = None
        pipe["hopper_batch_id"] = None
        pipe["peak_mix_s"] = 0
        pipe["peak_oil_s"] = 0
        pipe["oil_dosing_logged"] = False
        session.flush()
        return mb

    @staticmethod
    def _summary(p: dict[str, Any]) -> dict[str, Any]:
        return {
            "hopper_batch_id": p["hopper_batch_id"],
            "mixer_batch_id": p["mixer_batch_id"],
            "peak_mix_s": p["peak_mix_s"],
            "peak_oil_s": p["peak_oil_s"],
        }