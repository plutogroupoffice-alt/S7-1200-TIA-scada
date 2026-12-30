"""Central Async Industrial SCADA Runtime Orchestrator, Data Quality Monitor & WebSocket Broadcast Hub."""

from __future__ import annotations

import asyncio
from asyncio import sleep as _renewal_sleep
from contextlib import suppress
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket
from sqlalchemy import select

from pluto_scada.plc.siemens_s7_manager import KEY, RENEWAL_TICK, Profile, s7
from pluto_scada.db.engine import db_session
from pluto_scada.db.models import AlarmHistory, EventHistory, PLCConfiguration, SystemSetting, WorkOrder
from pluto_scada.plc.driver import ConnectionParams, KincoModbusDriver, label_of
from pluto_scada.plc.tag_catalog import AUTO_STEP_LABELS_AR, MIX_STEP_LABELS_AR
from pluto_scada.runtime.alarm_manager import AlarmAndEquipmentTracker
from pluto_scada.runtime.historian import BatchHistorian
from pluto_scada.services.audit_service import log_audit
from pluto_scada.runtime.logging_config import get_logger
from pluto_scada.timeutil import local_now

_logger = get_logger("runtime")
from pluto_scada.services.backup_service import create_database_backup


class ScadaRuntime:
    """
    Production Industrial SCADA Runtime:
    Polls the real Kinco PLC over Ethernet (Modbus TCP / RTU-over-TCP) in 7 atomic PDUs,
    enforces Read-Only safety gate until hardware echo verification passes, tracks Data Quality
    (LIVE, STALE, CACHED, DISCONNECTED), drives the Automatic Batch Historian & Alarm Engine,
    and streams real-time telemetry to connected Control Room WebSockets.
    """

    def __init__(self) -> None:
        self.driver = KincoModbusDriver()
        self.historian = BatchHistorian()
        self.alarm_tracker = AlarmAndEquipmentTracker()

        self.operating_mode: str = "READ_ONLY"  # READ_ONLY | CONTROL_ENABLED
        self.active_work_order_id: int | None = None
        self.active_operator_name: str | None = None

        self._cached_values: dict[str, Any] = {}
        self._active_alarms: list[dict[str, Any]] = []
        self._pipeline_info: dict[str, Any] = {}
        self._trend_buffer: deque[dict[str, Any]] = deque(maxlen=60)
        self._last_trend_sample: float = 0.0
        self._last_fresh_monotonic: float | None = None
        self._last_sampled_iso: str | None = None
        self._stale_threshold_ms: int = 3000

        self._ws_clients: set[WebSocket] = set()
        self._consecutive_poll_failures: int = 0
        # سبب آخر تغيير تلقائي لوضع التشغيل (يُعرض للمشغل في شريط الحالة)
        self._mode_reason: str = "STARTUP"
        self._mode_reason_ar: str = "بدء تشغيل النظام"
        self._last_link_state: bool | None = None
        # آخر محاولة لفحص الكتابة الآمنة التلقائي (throttle حتى لا نُرهق وحدة التحكم)
        self._last_auto_verify_ts: float = 0.0
        self._auto_verify_attempts: int = 0
        self._configured_cached: bool = False
        self._configured_checked_at: float = 0.0
        self._manual_add_min_kg: float = 0.5
        # وزن الإضافات اليدوية المطلوب لأمر الشغل النشط + التسامح المقبول (± كجم)
        self._manual_add_expected_kg: float = 0.0
        self._manual_add_tolerance_kg: float = 2.0
        self._manual_add_baseline_kg: float | None = None
        self._manual_add_armed: bool = False
        # نتيجة آخر وقفة إضافة يدوية (للعرض والمراجعة): VERIFIED | UNVERIFIED | None
        self._manual_add_last_result: str | None = None
        self._manual_add_last_detail: dict[str, Any] | None = None
        self._poll_task: asyncio.Task | None = None
        self._backup_task: asyncio.Task | None = None
        self._s7_task: asyncio.Task | None = None
        self._running: bool = False

    def load_config_from_db(self) -> dict[str, Any]:
        with db_session() as s:
            cfg = s.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
            st_row = s.scalar(select(SystemSetting).where(SystemSetting.key == "stale_data_threshold_ms"))
            if st_row:
                try:
                    self._stale_threshold_ms = max(1000, int(st_row.value))
                except ValueError:
                    pass
            st_ma = s.scalar(select(SystemSetting).where(SystemSetting.key == "manual_add_min_kg"))
            if st_ma:
                try:
                    self._manual_add_min_kg = max(0.0, float(st_ma.value))
                except ValueError:
                    pass
            st_tol = s.scalar(select(SystemSetting).where(SystemSetting.key == "manual_add_tolerance_kg"))
            if st_tol:
                try:
                    self._manual_add_tolerance_kg = max(0.0, float(st_tol.value))
                except ValueError:
                    pass
            if cfg is None:
                return {}

            mode = cfg.operating_mode if cfg.operating_mode in ("READ_ONLY", "CONTROL_ENABLED") else "READ_ONLY"
            if mode == "CONTROL_ENABLED" and not cfg.safe_write_verified:
                mode = "READ_ONLY"
                cfg.operating_mode = "READ_ONLY"
                cfg.read_only_enforced = True

            params = ConnectionParams(
                ip_address=cfg.ip_address,
                tcp_port=cfg.tcp_port,
                unit_id=cfg.unit_id,
                protocol=cfg.protocol,
                timeout_ms=cfg.timeout_ms,
                poll_interval_ms=cfg.poll_interval_ms,
                vw_holding_base=cfg.vw_holding_base,
                m_coil_base=cfg.m_coil_base,
                q_coil_base=cfg.q_coil_base,
                i_input_base=cfg.i_input_base,
                word_order_32bit=cfg.word_order_32bit,
                safe_test_vw_offset=cfg.safe_test_vw_offset,
                read_only_enforced=(mode == "READ_ONLY") or bool(cfg.read_only_enforced),
                safe_write_verified=bool(cfg.safe_write_verified),
                auto_reconnect=cfg.auto_reconnect,
            )
            self.driver.update_params(params)
            self.operating_mode = mode
            self.historian.recover_open_batches(s)
            self._restore_active_work_order(s)
            return {
                "ip_address": cfg.ip_address,
                "tcp_port": cfg.tcp_port,
                "operating_mode": mode,
                "initial_setup_completed": cfg.initial_setup_completed,
            }

    # ------------------------------------------------------------------ #
    # «آخر أمر تشغيل» يظل هو النشط بعد انقطاع الكهرباء أو إعادة تشغيل الجهاز
    # ------------------------------------------------------------------ #
    def _restore_active_work_order(self, session: Any) -> None:
        """Reload the line's active work order from the database after any restart."""
        row = session.scalar(select(SystemSetting).where(SystemSetting.key == "active_work_order_id"))
        wo = None
        if row and str(row.value or "").strip().isdigit():
            wo = session.get(WorkOrder, int(str(row.value).strip()))
        if wo is None or wo.status in ("COMPLETED", "CANCELLED"):
            # fall back to the most recent order that is still running on the line
            wo = session.scalar(
                select(WorkOrder)
                .where(WorkOrder.status.in_(("RUNNING", "PAUSED")), WorkOrder.is_simulated.is_(False))
                .order_by(WorkOrder.id.desc())
            )
        if wo is not None:
            self.active_work_order_id = wo.id
            # keep the persisted pointer aligned with what the line is really running
            if row is None:
                session.add(SystemSetting(key="active_work_order_id", value=str(wo.id), description_ar="أمر التشغيل النشط على الخط"))
            else:
                row.value = str(wo.id)

    def _persist_active_work_order(self, wo_id: int | None) -> None:
        with db_session() as s:
            row = s.scalar(select(SystemSetting).where(SystemSetting.key == "active_work_order_id"))
            if row is None:
                s.add(
                    SystemSetting(
                        key="active_work_order_id",
                        value="" if wo_id is None else str(wo_id),
                        description_ar="أمر التشغيل النشط على الخط (للاستئناف بعد إعادة التشغيل)",
                    )
                )
            else:
                row.value = "" if wo_id is None else str(wo_id)

    def set_active_work_order(self, wo_id: int | None) -> None:
        """Remember the active order in memory *and* in the database (survives power loss)."""
        self.active_work_order_id = wo_id
        try:
            self._persist_active_work_order(wo_id)
        except Exception:  # never let bookkeeping break a production command
            pass

    async def start(self) -> None:
        if self._running:
            return
        self.load_config_from_db()
        with db_session() as db:
            raw = db.scalar(select(SystemSetting.value).where(SystemSetting.key == KEY))
            s7.profile = Profile.model_validate_json(raw) if raw else Profile()
            s7.block_modbus = s7.profile.enabled
        s7.closing = False
        self._running = True
        self._s7_task = asyncio.create_task(self._s7_renewal_loop())
        self._poll_task = asyncio.create_task(self._poll_loop())
        self._backup_task = asyncio.create_task(self._auto_backup_loop())

    async def stop(self) -> None:
        self._running = False
        s7.closing = True
        if self._poll_task:
            self._poll_task.cancel()
        if self._backup_task:
            self._backup_task.cancel()
        if self._s7_task:
            self._s7_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._s7_task
            self._s7_task = None
        async with s7.lock:
            await s7.run(s7.close, 'Runtime stopped')
        await self.driver.disconnect()

    async def _s7_renewal_loop(self) -> None:
        while self._running:
            await s7.maintain_line()
            await _renewal_sleep(RENEWAL_TICK)

    async def _auto_backup_loop(self) -> None:
        while self._running:
            await asyncio.sleep(3600)
            try:
                await asyncio.to_thread(self._run_scheduled_backup)
            except Exception:
                _logger.exception("scheduled automatic backup failed")
            try:
                await asyncio.to_thread(self._run_scheduled_retention)
            except Exception:
                _logger.exception("scheduled archive/retention run failed")

    def _run_scheduled_backup(self) -> None:
        with db_session() as s:
            en = s.scalar(select(SystemSetting).where(SystemSetting.key == "auto_backup_enabled"))
            enabled = en and en.value.lower() == "true"
        if enabled:
            create_database_backup(label="scheduled_auto")

    def _run_scheduled_retention(self) -> None:
        """Monthly maintenance: archive old operational history and prune old backup files.

        Runs at most once every 30 days, only when `retention_auto_enabled` is true, and never
        touches the ledger, the audit trail or any commercial document.
        """
        from pluto_scada.services.retention_service import (
            DEFAULT_KEEP_BACKUPS,
            prune_backups,
            purge_operational_history,
        )

        with db_session() as s:
            rows = {r.key: r.value for r in s.scalars(select(SystemSetting)).all()}
            if str(rows.get("retention_auto_enabled", "false")).lower() not in ("true", "1", "yes"):
                return
            last = str(rows.get("retention_last_run", "") or "").strip()
            now = local_now()
            if last:
                try:
                    from datetime import datetime as _dt

                    if (now - _dt.fromisoformat(last)).days < 30:
                        return
                except ValueError:
                    pass
            result = purge_operational_history(s, dry_run=False, username="system", user_role="system")
            keep = DEFAULT_KEEP_BACKUPS
            try:
                keep = int(str(rows.get("backup_keep_files", DEFAULT_KEEP_BACKUPS)) or DEFAULT_KEEP_BACKUPS)
            except ValueError:
                keep = DEFAULT_KEEP_BACKUPS
            pruned = prune_backups(keep)
            marker = s.scalar(select(SystemSetting).where(SystemSetting.key == "retention_last_run"))
            stamp = now.strftime("%Y-%m-%d %H:%M:%S")
            if marker is None:
                s.add(SystemSetting(key="retention_last_run", value=stamp, value_type="STR", updated_by="system"))
            else:
                marker.value = stamp
                marker.updated_by = "system"
        _logger.info(
            "scheduled retention: archived=%s purged=%s files_pruned=%s",
            result.get("archive"),
            result.get("purged"),
            len(pruned.get("removed", [])),
        )

    async def _poll_loop(self) -> None:
        last_t = time.monotonic()
        while self._running:
            if s7.block_modbus:
                await asyncio.sleep(0.25)
                continue
            now_m = time.monotonic()
            dt = max(0.05, now_m - last_t)
            last_t = now_m
            interval_s = max(0.15, self.driver.params.poll_interval_ms / 1000.0)
            # Exponential-ish backoff while the controller is unreachable so an offline
            # installation never floods the network with connect attempts.
            if not self.driver.metrics.connected:
                interval_s = min(5.0, 1.0 + 0.75 * self._consecutive_poll_failures)

            try:
                # The controller endpoint changes rarely: read it once every 30 seconds instead
                # of opening an extra session on every poll cycle.
                configured = self._configured_cached
                if now_m - self._configured_checked_at > 30.0:
                    with db_session() as s:
                        cfg = s.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
                        # Poll as soon as a controller address is configured — a saved IP IS the
                        # commissioning act. Never gate live telemetry behind an extra wizard flag.
                        configured = bool(cfg and (cfg.ip_address or "").strip())
                    self._configured_cached = configured
                    self._configured_checked_at = now_m

                if configured:
                    try:
                        snap = await self.driver.poll_all_tags()
                        self._consecutive_poll_failures = 0
                        self._cached_values = snap["values"]
                        self._update_manual_add_tracking(self._cached_values)
                        self._last_fresh_monotonic = time.monotonic()
                        self._last_sampled_iso = snap["sampled_at"]

                        if (now_m - self._last_trend_sample) >= 1.0:
                            self._last_trend_sample = now_m
                            self._trend_buffer.append(
                                {
                                    "t": datetime.now(timezone.utc).strftime("%H:%M:%S"),
                                    "wt": round(float(self._cached_values.get("ACT_WEIGHT", 0.0)), 2),
                                    "sp": round(float(self._cached_values.get("WEIGHT_SP", 0.0)), 2),
                                    "cut": round(float(self._cached_values.get("CUTOFF_WT", 0.0)), 2),
                                }
                            )

                        with db_session() as s:
                            self._active_alarms = self.alarm_tracker.process_poll(
                                s, values=self._cached_values, is_simulated=False, dt_seconds=dt
                            )
                            self._pipeline_info = self.historian.process_frame(
                                s,
                                values=self._cached_values,
                                is_simulated=False,
                                active_work_order_id=self.active_work_order_id,
                                active_operator_name=self.active_operator_name,
                            )
                    except Exception as poll_exc:
                        self._consecutive_poll_failures += 1
                        with db_session() as s:
                            self.alarm_tracker.record_comm_failure(s, str(poll_exc))
            except Exception:
                _logger.exception("PLC poll cycle failed")

            await self._auto_follow_link_mode()
            await self._broadcast_state()
            await asyncio.sleep(interval_s)

    # ------------------------------------------------------------------ #
    # وضع التشغيل يتبع حالة الاتصال تلقائياً (تحكم ↔ مراقبة)
    # ------------------------------------------------------------------ #
    def _link_is_live(self) -> bool:
        return bool(self.driver.metrics.connected) and self.compute_data_quality() == "LIVE"

    async def _ensure_safe_write_verified(self) -> bool:
        """فحص الكتابة الآمنة تلقائياً بعد الاتصال، ثم تفعيل وضع التحكم.

        سبب وجودها: كان التحكم يبقى على «مراقبة فقط» حتى يضغط الأدمن زر الفحص في شاشة
        إعدادات PLC. الآن أول اتصال ناجح بالوحدة يُجري الفحص مرة واحدة (كتابة قيمة عشوائية
        على سجل ذاكرة حر وإرجاع قيمته الأصلية)، ويُسجَّل الحدث باسم النظام، ثم يتحول
        الوضع إلى ``CONTROL_ENABLED`` تلقائياً. الفحص يُعاد كل ٦٠ ثانية عند فشله، ولا
        يُنفَّذ إطلاقاً على اتصال ميت.
        """
        if self.driver.params.safe_write_verified:
            return True
        if not self.driver.has_live_socket():
            return False
        now_m = time.monotonic()
        if now_m - self._last_auto_verify_ts < 60.0:
            return False
        self._last_auto_verify_ts = now_m
        self._auto_verify_attempts += 1

        from pluto_scada.db.models import PLCConfiguration
        from pluto_scada.services.audit_service import log_audit

        try:
            res = await self.driver.verify_safe_non_critical_write()
        except Exception:
            _logger.exception("auto safe-write verification failed")
            return False

        if not res.get("ok"):
            self._mode_reason = "AUTO_VERIFY_FAILED"
            self._mode_reason_ar = (
                "الخط متصل — تعذّر فحص الكتابة الآمنة تلقائياً: "
                + str(res.get("error") or "سجل الذاكرة الحر غير متاح")
            )
            return False

        try:
            with db_session() as s:
                cfg = s.scalar(
                    select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1)
                )
                if cfg is None:
                    return False
                cfg.safe_write_verified = True
                cfg.safe_write_verified_at = datetime.now()
                cfg.operating_mode = "CONTROL_ENABLED"
                cfg.read_only_enforced = False
                log_audit(
                    s,
                    username="system",
                    user_role="AUTO",
                    action="PLC_SAFE_WRITE_VERIFIED_AUTO",
                    entity_type="PLCConfiguration",
                    entity_id=cfg.id,
                    new_value={
                        "mode": "CONTROL_ENABLED",
                        "tested_plc_address": res.get("tested_plc_address"),
                        "attempts": self._auto_verify_attempts,
                    },
                )
                s.commit()
        except Exception:
            _logger.exception("auto safe-write: could not persist verification")
            return False

        self.load_config_from_db()
        self._mode_reason = "AUTO_VERIFY_OK"
        self._mode_reason_ar = "تم اجتياز فحص الكتابة الآمنة تلقائياً بعد الاتصال — وضع التحكم مفعّل"
        _logger.info("auto safe-write verified (%s) → CONTROL_ENABLED", res.get("tested_plc_address"))
        return True

    async def _auto_follow_link_mode(self) -> None:
        """
        «متصل = تحكم كامل، منقطع = مراقبة» — بدون تدخل المشغّل.

        * اتصال حي مع وحدة تحكم سبق اجتياز فحص الكتابة الآمنة → CONTROL_ENABLED تلقائياً.
        * أي انقطاع (فصل كابل، سقوط شبكة، توقف الوحدة) → READ_ONLY فوراً + حدث/إنذار،
          فلا يمكن إرسال أي أمر تشغيل على قراءة قديمة.
        * إن لم يكن فحص الكتابة الآمنة قد تم بعد، يبقى النظام على المراقبة حتى يُنفَّذ
          الفحص مرة واحدة من شاشة إعدادات PLC (شرط أمان لا يمكن تجاوزه).
        """
        live = self._link_is_live()
        if self._last_link_state is live:
            # الحالة لم تتغيّر: نُعيد محاولة الفحص التلقائي دورياً حتى ينجح (بلا تدخل بشري)
            if live:
                await self._ensure_safe_write_verified()
            return
        previous_link = self._last_link_state
        self._last_link_state = live

        # متصل ⇒ نُجري فحص الكتابة الآمنة بأنفسنا ثم نفعّل التحكم — لا انتظار لتدخل الأدمن
        if live:
            await self._ensure_safe_write_verified()

        from pluto_scada.db.models import PLCConfiguration, SystemSetting  # noqa: F401  (محلي لتفادي الدورات)
        from pluto_scada.services.audit_service import log_audit

        try:
            with db_session() as s:
                cfg = s.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
                if cfg is None:
                    return
                if live:
                    if not cfg.safe_write_verified:
                        if previous_link is None:
                            return
                        if self.operating_mode != "READ_ONLY":
                            self.operating_mode = "READ_ONLY"
                        self._mode_reason = "LINK_ONLINE_WRITES_UNVERIFIED"
                        self._mode_reason_ar = (
                            "الخط متصل بوحدة التحكم — جارٍ اجتياز فحص الكتابة الآمنة تلقائياً لتفعيل التحكم"
                        )
                        return
                    desired, reason, reason_ar = (
                        "CONTROL_ENABLED",
                        "LINK_ONLINE",
                        "الخط متصل بوحدة التحكم — تم تفعيل وضع التحكم الكامل تلقائياً",
                    )
                else:
                    desired, reason, reason_ar = (
                        "READ_ONLY",
                        "LINK_LOST",
                        "انقطع الاتصال بوحدة التحكم — تحويل تلقائي إلى وضع المراقبة (قراءة فقط)",
                    )

                if cfg.operating_mode != desired:
                    old = cfg.operating_mode
                    cfg.operating_mode = desired
                    cfg.read_only_enforced = desired == "READ_ONLY"
                    log_audit(
                        s,
                        username="system",
                        user_role="AUTO",
                        action="AUTO_OPERATING_MODE",
                        entity_type="PLCConfiguration",
                        entity_id=cfg.id,
                        old_value=old,
                        new_value={"mode": desired, "reason": reason},
                    )
                    s.commit()
                    self._mode_reason = reason
                    self._mode_reason_ar = reason_ar
                    self.load_config_from_db()
                elif self._mode_reason != reason:
                    self._mode_reason = reason
                    self._mode_reason_ar = reason_ar
        except Exception:
            _logger.exception("auto mode follow failed")

    # ------------------------------------------------------------------ #
    # Manual addition verification (تأكيد الإضافة اليدوية)
    # ------------------------------------------------------------------ #
    def _update_manual_add_tracking(self, values: dict[str, Any]) -> None:
        """
        Remember the scale weight at the exact moment the PLC starts waiting for a manual
        addition, so a later "تمت الإضافة" confirmation can be verified against reality.
        """
        waiting = bool(values.get("WAIT_ADD_LMP"))
        if waiting and not self._manual_add_armed:
            self._manual_add_armed = True
            self._manual_add_baseline_kg = float(values.get("ACT_WEIGHT") or 0.0)
            # وزن الإضافات المطلوب يُقرأ من إصدار التركيبة المثبَّت على أمر الشغل النشط
            self._manual_add_expected_kg = self._expected_manual_kg()
        elif self._manual_add_armed and not waiting:
            # خرجت الوحدة من حالة انتظار الإضافة: إما بتأكيد من شاشة الأسكادا (تحقّق مسبق)
            # أو بضغط الزر الخارجي على اللوحة. في الحالتين نتحقق من الوزن الفعلي ونسجّل النتيجة،
            # فإذا تجاوزت الإضافة حدّ التسامح تُسجَّل «إضافة غير مُتحقَّق منها» للإنذار والمراجعة.
            st = self._manual_add_state()
            verified = bool(st["satisfied"])
            self._manual_add_last_result = "VERIFIED" if verified else "UNVERIFIED"
            self._manual_add_last_detail = {
                "expected_kg": st.get("expected_kg"),
                "added_kg": st.get("added_kg"),
                "tolerance_kg": st.get("tolerance_kg"),
                "verdict_ar": st.get("verdict_ar"),
            }
            self._record_manual_add_audit(verified=verified, detail=self._manual_add_last_detail)
            self._manual_add_armed = False
            self._manual_add_baseline_kg = None
            self._manual_add_expected_kg = 0.0
        elif not values.get("SYS_RUN"):
            # Line stopped / cycle aborted -> forget the pending manual addition
            self._manual_add_armed = False
            self._manual_add_baseline_kg = None
            self._manual_add_expected_kg = 0.0

    def _expected_manual_kg(self) -> float:
        """
        مجموع أوزان الإضافات اليدوية في تركيبة أمر الشغل النشط (كجم/باتشة).

        يستخدم نفس تصنيف الخامات المستخدم في الإرسال إلى الـ PLC (بطاقة الصنف أولاً ثم
        نوع الجرعة)، فلا تُحسب خامة الزيت ضمن الإضافات اليدوية أبداً.
        """
        wo_id = self.active_work_order_id
        if not wo_id:
            return 0.0
        try:
            from pluto_scada.db.models import WorkOrder
            from pluto_scada.services.oil_service import recipe_batch_split

            with db_session() as s:
                wo = s.get(WorkOrder, int(wo_id))
                if wo is None:
                    return 0.0
                split = recipe_batch_split(
                    s, recipe_version_id=wo.recipe_version_id, batch_size_kg=float(wo.batch_size_kg or 0.0)
                )
                # خامة مربوطة بخزان تنسيب (TK1..TK10) تُوزن عبر خزانها آليًا ولا تُنتظر يدويًا،
                # حتى لو كانت بطاقتها موسومة «إضافة دقيقة» — فلا تُحسب ضمن توقّع الإضافة اليدوية.
                from pluto_scada.services import silo_plan
                from pluto_scada.services.oil_service import dosing_bucket
                assigned = {i for i in silo_plan.slots(s) if i is not None}
                extra = sum(float(wo.batch_size_kg or 0.0) * float(it.percentage or 0.0) / 100.0
                            for it in wo.recipe_version.items
                            if it.material_id in assigned and dosing_bucket(it) == 'manual')
                return round(max(0.0, float(split["manual_kg"]) - extra), 3)
        except Exception:
            _logger.exception("expected manual kg lookup failed")
            return 0.0

    def _record_manual_add_audit(self, *, verified: bool, detail: dict[str, Any] | None) -> None:
        """تسجيل نتيجة وقفة الإضافة اليدوية (تحقّق/عدم تحقّق) في سجل المراجعة وسجل الأحداث."""
        try:
            from pluto_scada.db.models import EventHistory
            from pluto_scada.services.audit_service import log_audit

            with db_session() as s:
                log_audit(
                    s,
                    username="system",
                    user_role="PLC_MONITOR",
                    action="MANUAL_ADD_VERIFIED" if verified else "MANUAL_ADD_UNVERIFIED",
                    entity_type="WorkOrder",
                    entity_id=str(self.active_work_order_id or ""),
                    new_value=detail or {},
                    source="PLC_DISPATCH_LAYER",
                )
                if not verified:
                    # 2.10.18 — كانت النتيجة تُكتب حدثاً فقط، فلا تظهر على شاشة
                    # المشغّل ضمن «الإنذارات». تُسجّل الآن إنذاراً حقيقياً في
                    # `alarm_history` (فئة WEIGHT_DEVIATION) يحمل كوداً واضحاً:
                    #   MADD_OVER  — إضافات أكثر من المسموح (الوزن الزائد دخل الخلاط)
                    #   MADD_SHORT — إضافات أقل من المطلوب (باتشة ناقصة)
                    # الإنذار يبقى نشطاً حتى يُقرّ، ويُسجَّل الوزن المرصود والمطلوب
                    # والفرق في نصه، لأن المحاسبة والمخزون سيُساءلان عن نفس الرقم.
                    d = detail or {}
                    try:
                        added_kg = float(d.get("added_kg") or 0.0)
                        expected_kg = float(d.get("expected_kg") or 0.0)
                    except (TypeError, ValueError):
                        added_kg, expected_kg = 0.0, 0.0
                    is_over = added_kg > expected_kg
                    code = "MADD_OVER" if is_over else "MADD_SHORT"
                    s.add(
                        AlarmHistory(
                            alarm_code=code,
                            category="WEIGHT_DEVIATION",
                            description_ar=(
                                ("إضافات يدوية أكثر من المسموح: " if is_over else "إضافات يدوية أقل من المطلوب: ")
                                + f"المرصود {added_kg:g} كجم / المطلوب {expected_kg:g} كجم "
                                + f"(فرق {added_kg - expected_kg:+g} كجم، التسامح ± {float(d.get('tolerance_kg') or 0):g}). "
                                + "الوزن الزائد يُخصم من المخزون ويُقيَّد كاستهلاك إضافي في تقرير الانحراف."
                            ),
                            source_tag="MANUAL_ADD",
                            severity="WARNING" if is_over else "HIGH",
                            is_active=True,
                            started_at=local_now(),
                            is_simulated=False,
                        )
                    )
                    s.add(
                        EventHistory(
                            event_code="MADD_UNVERIFIED",
                            event_category="PLC",
                            message_ar=(
                                "إضافة يدوية غير مطابقة: "
                                + str((detail or {}).get("verdict_ar") or "الوزن المرصود خارج التسامح")
                            ),
                            source="SCADA_RUNTIME",
                            severity="WARNING",
                            is_simulated=False,
                        )
                    )
                s.commit()
        except Exception:
            _logger.exception("manual add audit failed")

    def _manual_add_state(self) -> dict[str, Any]:
        vals = self._cached_values
        waiting = bool(vals.get("WAIT_ADD_LMP"))
        current = float(vals.get("ACT_WEIGHT") or 0.0) if vals else None
        baseline = self._manual_add_baseline_kg
        added = round(current - baseline, 2) if (current is not None and baseline is not None) else None
        expected = round(float(self._manual_add_expected_kg or 0.0), 3)
        tol = float(self._manual_add_tolerance_kg)
        diff = round(added - expected, 3) if (added is not None and expected > 0) else None
        if expected > 0:
            matched = bool(added is not None and abs(added - expected) <= tol)
            verdict_ar = (
                f"مطابق: أُضيف {added:.2f} كجم من أصل {expected:.2f} كجم (± {tol:.2f})"
                if matched
                else (
                    "لا يوجد رصد لوزن من الميزان بعد"
                    if added is None
                    else (
                        f"غير مطابق: المرصود {added:.2f} كجم والمطلوب {expected:.2f} كجم "
                        f"(فرق {diff:+.2f} كجم، التسامح ± {tol:.2f})"
                    )
                )
            )
        else:
            matched = bool(added is not None and added >= self._manual_add_min_kg)
            verdict_ar = (
                f"أُضيف {added:.2f} كجم (النظام لم يجد وزناً مخطّطاً للإضافات في التركيبة)"
                if added is not None
                else "لا يوجد رصد لوزن من الميزان بعد"
            )
        return {
            "waiting": waiting,
            "baseline_kg": round(baseline, 2) if baseline is not None else None,
            "current_kg": round(current, 2) if current is not None else None,
            "added_kg": added,
            "expected_kg": expected,
            "tolerance_kg": round(tol, 3),
            "difference_kg": diff,
            "min_kg": self._manual_add_min_kg,
            "satisfied": matched,
            "verdict_ar": verdict_ar,
        }

    def get_manual_add_public_state(self) -> dict[str, Any] | None:
        """حالة وقفة الإضافة اليدوية كما تعرضها الشاشة (2.10.18).

        تُرسل حتى خارج وضع LIVE: «لا انتظار» حقيقة، والوزن المرصود لا يُخترع،
        لكن المشغّل يحتاج أن يرى **ماذا يتوقعه النظام** وكم أضاف فعلاً وهو يقف
        عند الميزان — لا بعد انتهاء الدورة.
        """
        try:
            st = self._manual_add_state()
        except Exception:
            return None
        # 2.11.2 — الوزن اليدوي المتوقع **من التركيبة نفسها** حتى قبل أن تُفتح الوقفة.
        # كانت الشاشة تعرض المتوقع فقط إذا كانت الذاكرة قد «سلّحت» عند دخول الوقفة،
        # فالمشغّل لا يرى الرقم قبلها. وهنا يظهر الفرق الحقيقي: تركيبة فيها زيت لا
        # إضافات ⇒ المتوقع صفر، فيتضح أن ما يطلبه الـ PLC ليس إضافة يدوية.
        try:
            st["expected_recipe_kg"] = round(float(self._expected_manual_kg()), 3)
        except Exception:
            st["expected_recipe_kg"] = None
        if not st.get("waiting") and not self._manual_add_last_result:
            return st
        st["last_result"] = self._manual_add_last_result
        st["last_detail"] = self._manual_add_last_detail
        return st

    def compute_data_quality(self) -> str:
        """Return explicit industrial link quality: LIVE | STALE | CACHED | DISCONNECTED."""
        if not self.driver.metrics.connected or self._last_fresh_monotonic is None:
            return "CACHED" if self._cached_values else "DISCONNECTED"
        age_ms = (time.monotonic() - self._last_fresh_monotonic) * 1000.0
        if age_ms > self._stale_threshold_ms:
            return "STALE"
        return "LIVE"

    def get_public_state(self) -> dict[str, Any]:
        dq = self.compute_data_quality()
        # Zero fake data policy: unless the link is LIVE the plant values are withheld
        # entirely so the workstation renders "---" instead of any stale/default number.
        vals = dict(self._cached_values) if dq == "LIVE" else {}
        a_step = int(vals.get("AUTO_STEP") or 0) if vals else 0
        m_step = int(vals.get("MIX_STEP") or 0) if vals else 0
        age_ms = (
            round((time.monotonic() - self._last_fresh_monotonic) * 1000.0, 0)
            if self._last_fresh_monotonic is not None
            else None
        )
        m = self.driver.metrics
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "operating_mode": self.operating_mode,
            "mode_reason": self._mode_reason,
            "mode_reason_ar": self._mode_reason_ar,
            "mode_auto": True,
            "data_quality": dq,
            "is_stale": dq in ("STALE", "CACHED", "DISCONNECTED"),
            "data_age_ms": age_ms,
            "sampled_at": self._last_sampled_iso,
            "connected": m.connected,
            "read_only_enforced": self.driver.params.read_only_enforced,
            "safe_write_verified": self.driver.params.safe_write_verified,
            "plc": {
                "ip_address": self.driver.params.ip_address,
                "tcp_port": self.driver.params.tcp_port,
                "unit_id": self.driver.params.unit_id,
                "protocol": self.driver.params.protocol,
                "latency_ms": m.last_latency_ms,
                "avg_latency_ms": m.avg_latency_ms,
                "total_polls": m.total_polls,
                "failed_polls": m.failed_polls,
                "reconnect_count": m.reconnect_count,
                "last_error": m.last_error,
            },
            "auto_step_label": (AUTO_STEP_LABELS_AR.get(a_step, f"خطوة {a_step}") if vals else "—"),
            "mix_step_label": (MIX_STEP_LABELS_AR.get(m_step, f"مرحلة خلط {m_step}") if vals else "—"),
            "active_work_order_id": self.active_work_order_id,
            "manual_add": self._manual_add_state() if vals else None,
            "manual_add_last_result": self._manual_add_last_result,
            "manual_add_last_detail": self._manual_add_last_detail,
            "pipeline": self._pipeline_info,
            "active_alarms": self._active_alarms,
            "live_trend": list(self._trend_buffer) if vals else [],
            "values": vals,
            # 2.10.3 — السرينة الثانية %Q1.0: قد تكون غير موجودة على وحدة تحكم قديمة أو مشروع
            # لم يُحمَّل عليه الخرج بعد. نُعلنها صراحةً حتى تعرض الشاشة «غير مقروءة» لا «مطفأة».
            "unavailable_outputs": self._unavailable_outputs(),
        }

    def _unavailable_outputs(self) -> list[str]:
        missing = getattr(self.driver, "_last_optional_missing", None) or []
        return ["Q_SIREN_2"] if "q2" in missing else []

    async def execute_write(
        self,
        *,
        symbol: str,
        value: Any,
        username: str,
        user_role: str,
        command_token: str | None = None,
    ) -> dict[str, Any]:
        if self.operating_mode != "CONTROL_ENABLED":
            raise PermissionError("النظام في وضع المراقبة الآمنة (READ_ONLY) — يلزم تفعيل وضع التحكم الحي أولاً")
        if self.compute_data_quality() != "LIVE":
            raise ConnectionError(
                "الخط غير متصل بوحدة التحكم الآن — لا يمكن إرسال أي أمر تشغيل بدون قراءة حية مؤكدة"
            )
        if symbol == "RESUME_BTN":
            st = self._manual_add_state()
            # 2.11.6 — البوابة الثانية لزر الاستكمال — وهي التي كانت تُسقط الضغطة بصمت.
            #
            # البرنامج يأمر بهذا الأمر في الخطوة 30 (`AUTO_STEP == 30`) لا بلمبة
            # `WAIT_ADD_LMP`؛ واللمبة تُمسح بالإيقاف وتبديل الوضع والطوارئ. فكانت
            # الضغطة تُرفض مع أن الدورة تنتظرها فعلاً، فيرى المشغّل زراً «لا يعمل».
            # نُبقي الشرط الصحيح (لا استئناف لدورة لا تنتظر) ونضيف مساره الحقيقي.
            at_step_30 = int(self._cached_values.get("AUTO_STEP") or 0) == 30
            if not st["waiting"] and not at_step_30:
                raise RuntimeError(
                    "وحدة التحكم ليست في خطوة انتظار الإضافة اليدوية (الخطوة 30) الآن — "
                    "أمر الاستئناف غير مطلوب"
                )
            if st.get("expected_kg"):
                if not st["satisfied"]:
                    raise RuntimeError(
                        "الإضافة اليدوية لم تُعتمد: " + str(st.get("verdict_ar") or "") +
                        " — يجب أن يطابق الوزن المرصود وزن الإضافات المطلوب في التركيبة داخل التسامح المسموح، "
                        "ولا تُفتح بوابة الميزان قبل ذلك"
                    )
            elif st["added_kg"] is None or st["added_kg"] < st["min_kg"]:
                raise RuntimeError(
                    "لم يتم رصد زيادة فعلية في وزن الميزان: "
                    f"الزيادة الحالية {st['added_kg'] if st['added_kg'] is not None else 0:.2f} كجم "
                    f"والحد الأدنى المطلوب {st['min_kg']:.2f} كجم — "
                    "أضف الخامة يدوياً إلى الحلة أولاً ثم أعد التأكيد (بوابة الميزان لن تُفتح قبل التحقق من الوزن)"
                )

        old_val = self._cached_values.get(symbol)
        res = await self.driver.write_tag(
            symbol,
            value,
            command_token=command_token,
            current_snapshot=self._cached_values,
        )
        if symbol == "RESUME_BTN":
            self._manual_add_armed = False
            self._manual_add_baseline_kg = None

        with db_session() as s:
            log_audit(
                s,
                username=username,
                user_role=user_role,
                action=f"PLC_WRITE_{symbol}",
                entity_type="PLCTag",
                entity_id=symbol,
                old_value=old_val,
                new_value=value,
                source="SCADA_PLC_LIVE",
            )
            s.add(
                EventHistory(
                    event_code="PLC_COMMAND_EXECUTED",
                    event_category="COMMAND",
                    message_ar=f"تم تنفيذ أمر تشغيلي: {label_of(symbol)} — بواسطة {username}",
                    source=username,
                    severity="INFO",
                    is_simulated=False,
                )
            )
        await self._broadcast_state()
        return res

    async def register_ws(self, ws: WebSocket, subprotocol: str | None = None) -> None:
        if subprotocol:
            await ws.accept(subprotocol=subprotocol)
        else:
            await ws.accept()
        self._ws_clients.add(ws)
        try:
            await ws.send_json(self.get_public_state())
        except Exception:
            self._ws_clients.discard(ws)

    def unregister_ws(self, ws: WebSocket) -> None:
        self._ws_clients.discard(ws)

    async def _broadcast_state(self) -> None:
        if not self._ws_clients:
            return
        payload = self.get_public_state()
        clients = list(self._ws_clients)

        async def _push(ws: WebSocket) -> bool:
            try:
                # A stalled control-room browser must never delay the next PLC read.
                await asyncio.wait_for(ws.send_json(payload), timeout=1.0)
                return True
            except Exception:
                return False

        results = await asyncio.gather(*(_push(ws) for ws in clients), return_exceptions=True)
        for ws, ok in zip(clients, results):
            if ok is not True:
                self._ws_clients.discard(ws)


runtime_instance = ScadaRuntime()
