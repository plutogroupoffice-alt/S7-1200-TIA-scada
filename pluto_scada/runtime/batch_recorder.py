"""S7 batch recorder: persist PLC-completed batches from the live snapshot.

Completion authority is the CHG1 supervisor's ORD1 ``OrderDoneBatches``
counter (mirrored into the snapshot as ``orderDone``); the finished batch's
weighed data comes from the DOS1 readback (``dose``) captured on the tick
just before the counter moved. Each completion creates one COMPLETED
ProductionBatch (+ BatchWeight + lifecycle events), advances the linked work
order counters, and posts inventory consumption + finished-product credit +
ledger cost through ``inventory_service.consume_for_completed_batch``.

This replaces the Kinco-era historian, which polled AUTO_STEP/MIX_STEP Modbus
registers and was removed with the Kinco backend. Idempotency across SCADA
restarts comes from a persisted watermark (SystemSetting) plus a
deterministic batch_uid per (epoch, counter); the epoch bumps whenever the
PLC counter resets (new order send or DB download).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.db.models import (
    BatchEvent,
    BatchWeight,
    Operator,
    ProductionBatch,
    Shift,
    SystemSetting,
    WorkOrder,
)
from pluto_scada.runtime.logging_config import get_logger
from pluto_scada.timeutil import local_now

_logger = get_logger("runtime")

_DONE_KEY = 's7_batch_last_done'
_EPOCH_KEY = 's7_batch_epoch'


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


class S7BatchRecorder:
    """Stateful per-tick processor; the caller owns the session/commit."""

    def __init__(self) -> None:
        self._watermark: int | None = None
        self._epoch = 0
        self._prev_dose: dict[str, Any] | None = None
        self._open_started: datetime | None = None
        self._open_wo_id: int | None = None

    # -- cheap gate for the renewal loop: True when a DB session is worthwhile
    def pending(self, monitor: dict[str, Any]) -> bool:
        done = monitor.get('orderDone')
        if done is None:
            return False
        return self._watermark is None or done != self._watermark

    def process(self, session: Session, monitor: dict[str, Any], active_wo_id: int | None,
                operator_name: str | None) -> dict[str, Any]:
        done = monitor.get('orderDone')
        if done is None:
            return {}
        dose = monitor.get('dose') or {}
        self._ensure_watermark(session, int(done))
        now = local_now()

        if dose and (dose.get('net_g', 0) > 0 or any(a > 0 for a in dose.get('actual_g') or [])):
            if self._open_started is None:
                self._open_started = now
                self._open_wo_id = active_wo_id

        if done < self._watermark:
            # PLC counter reset (new order sent or DB_SCADA_CW re-downloaded):
            # start a new epoch; never replay already-recorded counters.
            self._epoch += 1
            self._watermark = int(done)
            self._persist(session)
            self._open_started = None
            self._open_wo_id = None
            self._prev_dose = dose or None
            _logger.info('S7 batch counter reset detected; epoch=%s done=%s', self._epoch, done)
            return {'resync': True, 'epoch': self._epoch, 'done': int(done)}

        if done == self._watermark:
            self._prev_dose = dose or None
            return {}

        gap = int(done) - self._watermark - 1
        # The finished batch's DOS1 may sit on either side of the counter move.
        # Within one batch the net weight only grows and resets to zero when the
        # next dose initializes, so: current >= prev -> still the finishing batch;
        # current < prev -> the next batch already reset, prev holds the final.
        prev_net = (self._prev_dose or {}).get('net_g', 0) or 0
        cur_net = (dose or {}).get('net_g', 0) or 0
        if cur_net > 0 and cur_net >= prev_net:
            finished = dose
        elif prev_net > 0:
            finished = self._prev_dose
        else:
            finished = dose or {}
        result = self._record_completion(
            session, done=int(done), finished=finished or {}, gap=gap,
            active_wo_id=active_wo_id, operator_name=operator_name, now=now)
        self._watermark = int(done)
        self._persist(session)
        self._prev_dose = dose or None
        self._open_started = None
        self._open_wo_id = None
        return result

    # ------------------------------------------------------------------ #
    def _ensure_watermark(self, session: Session, done: int) -> None:
        if self._watermark is not None:
            return
        rows = {r.key: r.value for r in session.scalars(
            select(SystemSetting).where(SystemSetting.key.in_([_DONE_KEY, _EPOCH_KEY]))).all()}
        try:
            self._epoch = int(rows.get(_EPOCH_KEY) or 0)
        except (TypeError, ValueError):
            self._epoch = 0
        if _DONE_KEY in rows:
            try:
                self._watermark = int(rows[_DONE_KEY])
                return
            except (TypeError, ValueError):
                pass
        # First sight: adopt the PLC counter as the watermark WITHOUT backfilling —
        # DOS1 only holds the last batch and its order context is unknown.
        self._watermark = done
        self._persist(session)
        _logger.info('S7 batch recorder initialized at done=%s epoch=%s (no backfill)', done, self._epoch)

    def _persist(self, session: Session) -> None:
        for key, value in ((_DONE_KEY, str(self._watermark)), (_EPOCH_KEY, str(self._epoch))):
            row = session.scalar(select(SystemSetting).where(SystemSetting.key == key))
            if row is None:
                session.add(SystemSetting(key=key, value=value))
            else:
                row.value = value
        session.flush()

    @staticmethod
    def _linkable(wo: Optional[WorkOrder]) -> bool:
        return bool(wo is not None and not wo.is_simulated
                    and wo.status in ("RUNNING", "PAUSED") and wo.plc_dispatched)

    def _resolve_work_order(self, session: Session, preferred_id: int | None) -> Optional[WorkOrder]:
        if preferred_id:
            wo = session.get(WorkOrder, preferred_id)
            if self._linkable(wo):
                return wo
        return session.scalar(
            select(WorkOrder).where(
                WorkOrder.status == "RUNNING",
                WorkOrder.is_simulated.is_(False),
                WorkOrder.plc_dispatched.is_(True),
            ).order_by(WorkOrder.id.desc()))

    @staticmethod
    def _resolve_shift_id(session: Session, now: datetime) -> int | None:
        hr = now.hour
        for sh in session.scalars(select(Shift).where(Shift.is_active.is_(True))).all():
            if sh.start_hour < sh.end_hour:
                if sh.start_hour <= hr < sh.end_hour:
                    return sh.id
            elif hr >= sh.start_hour or hr < sh.end_hour:
                return sh.id
        return None

    @staticmethod
    def _add_event(session: Session, batch_id: int, code: str, name_ar: str, trigger: str,
                   step: int | None, weight_kg: float, details: str | None = None) -> None:
        session.add(BatchEvent(
            batch_id=batch_id, event_code=code, event_name_ar=name_ar,
            plc_trigger_tag=trigger, plc_step_value=step,
            weight_snapshot_kg=weight_kg, details=details))

    def _record_completion(self, session: Session, *, done: int, finished: dict[str, Any], gap: int,
                           active_wo_id: int | None, operator_name: str | None,
                           now: datetime) -> dict[str, Any]:
        wo = self._resolve_work_order(session, self._open_wo_id or active_wo_id)
        if wo is None:
            _logger.warning('S7 batch #%s completed on PLC but no dispatched work order '
                            'to link it to — not recorded', done)
            return {'skipped': 'no_linkable_work_order', 'done': done}

        uid = f"S7B-E{self._epoch}-D{done}"
        if session.scalar(select(ProductionBatch.id).where(ProductionBatch.batch_uid == uid)) is not None:
            return {'skipped': 'duplicate', 'done': done}

        target_kg = round(float(wo.raw_weight_kg or wo.batch_size_kg or 0.0), 3)
        actual_kg = round(float(finished.get('net_g', 0) or 0) / 1000.0, 3)
        flags: list[str] = []
        if actual_kg <= 0:
            actual_kg = 0.0
            flags.append("WEIGHT_MISSING")
        if gap > 0:
            flags.append("COUNTER_GAP")

        started_at = self._open_started or now
        shift_id = self._resolve_shift_id(session, now)
        op_name = operator_name
        if not op_name and shift_id is not None:
            op = session.scalar(select(Operator).where(
                Operator.is_active.is_(True), Operator.shift_id == shift_id).order_by(Operator.id))
            op_name = op.name if op else None

        batch = ProductionBatch(
            batch_uid=uid,
            batch_number=next_batch_number(session, prefix="BCH", now=now),
            plc_batch_counter=done,
            production_line="LINE-1",
            production_date=now.strftime("%Y-%m-%d"),
            started_at=started_at,
            ended_at=now,
            duration_s=max(0, int((now - started_at).total_seconds())),
            status="COMPLETED",
            shift_id=shift_id,
            operator_name=op_name,
            customer_id=wo.customer_id,
            work_order_id=wo.id,
            recipe_id=wo.recipe_id,
            recipe_version_id=wo.recipe_version_id,
            target_weight_kg=target_kg,
            actual_output_weight_kg=actual_kg,
            oil_enabled=bool(wo.oil_enabled),
            oil_delay_sp_s=int(wo.oil_delay_s or 0),
            oil_duration_sp_s=int(wo.oil_duration_s or 0),
            mix_time_sp_s=int(wo.mix_time_s or 0),
            data_quality_flag=",".join(flags) or None,
            dispatch_token=wo.plc_dispatch_token,
            dispatch_context_json=wo.plc_dispatch_context,
            data_source="PLC_LIVE",
            is_simulated=False,
            sampled_at=now,
        )
        session.add(batch)
        session.flush()

        session.add(BatchWeight(
            batch_id=batch.id,
            weight_sp_kg=target_kg,
            effective_sp_kg=target_kg,
            # DOS1 carries final settled actuals only (no per-bin cutoff or
            # stability flags), so the settled net stands in as cutoff and
            # the unknown stability flags stay False rather than fabricated.
            cutoff_wt_kg=actual_kg,
            actual_net_wt_kg=actual_kg,
            total_discharged_wt_kg=actual_kg,
            manual_added_wt_kg=0.0,
            jog_pulses_count=0,
            scale_zero_ok=False,
            scale_stable=False,
            weight_error_kg=round(actual_kg - target_kg, 3),
            weight_error_g=round(actual_kg * 1000.0 - target_kg * 1000.0, 3),
            accuracy_pct=round(actual_kg / target_kg * 100.0, 2) if target_kg > 0 else 0.0,
            captured_at=now,
        ))

        if self._open_started is not None:
            self._add_event(session, batch.id, "BATCH_STARTED", "بدء دورة باتشة جديدة",
                            "DOS1", None, 0.0)
        if "WEIGHT_MISSING" in flags:
            self._add_event(
                session, batch.id, "WEIGHT_MISSING",
                "اكتملت الباتشة دون قراءة وزن فعلية من الميزان — لم يُرحَّل استهلاك المخزن، "
                "ويلزم تصحيح الوزن من المشرف",
                "DOS1", done, 0.0)
        if "COUNTER_GAP" in flags:
            self._add_event(
                session, batch.id, "COUNTER_GAP",
                f"قفز عداد الباتشات بمقدار {gap + 1} — فاتت {gap} باتشة وسطى بلا تسجيل "
                "(أُعيد تشغيل SCADA أو انقطع الاتصال أثناءها)؛ تُرحَّل هذه الباتشة فقط "
                "بعد مراجعة المشرف",
                "ORD1", done, actual_kg)
        self._add_event(
            session, batch.id, "BATCH_COMPLETED",
            f"اكتمال الباتشة واعتمادها برقم عداد PLC ‏{done}",
            "ORD1", done, actual_kg, details=self._tank_trace(finished))

        wo.completed_batches = int(wo.completed_batches or 0) + 1
        wo.actual_produced_kg = round(float(wo.actual_produced_kg or 0.0) + actual_kg, 3)
        if wo.completed_batches >= int(wo.planned_batches or 0):
            wo.status = "COMPLETED"
            wo.actual_finish_at = now

        posted = False
        try:
            from pluto_scada.services.inventory_service import consume_for_completed_batch

            posted = bool(consume_for_completed_batch(session, batch).get("posted"))
        except Exception as exc:
            _logger.warning('batch %s recorded but inventory posting failed: %s',
                            batch.batch_number, exc)

        _logger.info('S7 batch recorded %s (order %s, counter %s, %.3f kg, gap=%s, posted=%s)',
                     batch.batch_number, wo.order_number, done, actual_kg, gap, posted)
        return {'recorded': batch.batch_number, 'batch_id': batch.id, 'done': done,
                'gap': gap, 'flags': flags, 'posted': posted}

    @staticmethod
    def _tank_trace(dose: dict[str, Any]) -> str | None:
        """Per-tank weighed deltas/errors/flights from the cumulative DOS1 actuals."""
        actual = dose.get('actual_g') or []
        errors = dose.get('error_g') or []
        learned = dose.get('learned_g') or []
        parts: list[str] = []
        prev = 0
        for idx in range(min(len(actual), 10)):
            cum = float(actual[idx] or 0)
            delta_kg = (cum - prev) / 1000.0
            prev = cum
            if delta_kg == 0 and not (idx < len(errors) and errors[idx]):
                continue
            err_kg = float(errors[idx] or 0) / 1000.0 if idx < len(errors) else 0.0
            flt_kg = float(learned[idx] or 0) / 1000.0 if idx < len(learned) else 0.0
            parts.append(f"TK{idx + 1}:+{delta_kg:.3f}kg err{err_kg:+.3f}kg flight={flt_kg:.3f}kg")
        return "; ".join(parts) or None
