"""Application runtime: active work-order persistence, Siemens lease renewal
loop, and scheduled backups/retention. Siemens S7-1200 is the only PLC backend."""

from __future__ import annotations

import asyncio
import time
from asyncio import sleep as _renewal_sleep
from contextlib import suppress
from typing import Any

from sqlalchemy import select

from pluto_scada.plc.siemens_s7_manager import KEY, RENEWAL_TICK, Profile, s7
from pluto_scada.db.engine import db_session
from pluto_scada.db.models import SystemSetting, WorkOrder
from pluto_scada.runtime.logging_config import get_logger
from pluto_scada.timeutil import local_now
from pluto_scada.runtime.batch_recorder import S7BatchRecorder
from pluto_scada.services.backup_service import create_database_backup

_logger = get_logger("runtime")


class ScadaRuntime:
    """Holds the active work order across restarts and drives the Siemens
    lease-renewal and scheduled-maintenance loops. Control permissives are
    decided by the PLC supervisor; this runtime never commands motion."""

    def __init__(self) -> None:
        self.operating_mode: str = "CONTROL_ENABLED"
        self.active_work_order_id: int | None = None
        self.active_operator_name: str | None = None
        self._s7_task: asyncio.Task | None = None
        self._backup_task: asyncio.Task | None = None
        self._running: bool = False
        self._settings_streamed_epoch: int = 0
        self._batch_recorder = S7BatchRecorder()

    def load_config_from_db(self) -> dict[str, Any]:
        with db_session() as s:
            self._restore_active_work_order(s)
            return {}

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
        self._backup_task = asyncio.create_task(self._auto_backup_loop())

    async def stop(self) -> None:
        self._running = False
        s7.closing = True
        if self._backup_task:
            self._backup_task.cancel()
        if self._s7_task:
            self._s7_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._s7_task
            self._s7_task = None
        async with s7.lock:
            await s7.run(s7.close, 'Runtime stopped')

    async def _s7_renewal_loop(self) -> None:
        while self._running:
            await s7.maintain_line()
            await self._maybe_stream_extension_settings()
            await self._record_s7_batches()
            await _renewal_sleep(RENEWAL_TICK)

    async def _maybe_stream_extension_settings(self) -> None:
        """Re-stream saved DTS1/DTS2/PRC1 blocks once per S7 connection epoch.

        DB_SCADA_CW start values are zero after a PLC restart or DB download,
        so without this the bridge would run on its site fallbacks until the
        next explicit save or dose start. Only operator-saved rows are pushed;
        unsaved SCADA defaults never overwrite the PLC fallback behavior.
        """
        epoch = getattr(s7, 'connect_epoch', 0)
        if not epoch or epoch == self._settings_streamed_epoch:
            return
        self._settings_streamed_epoch = epoch
        if not s7.profile.enabled:
            return
        from pluto_scada.services import dose_settings as dose_settings_svc
        from pluto_scada.services import process_settings as process_settings_svc
        deadline = time.monotonic() + 15
        try:
            with db_session() as db:
                dose_rows = dose_settings_svc.load(db)
                process_saved = process_settings_svc.load(db)
            if any(r.get('updated_at') for r in dose_rows):
                await s7.run(s7.write_dose_settings,
                             [r['medium_g'] for r in dose_rows], [r['slow_g'] for r in dose_rows],
                             [r['flight_g'] for r in dose_rows], [r['tolerance_g'] for r in dose_rows],
                             deadline)
                await s7.run(s7.write_dose_learn_settings,
                             [r['err_low_g'] for r in dose_rows], [r['err_high_g'] for r in dose_rows],
                             [r['corr_max_g'] for r in dose_rows], deadline)
            if process_saved.get('updated_at'):
                await s7.run(s7.write_process_settings, process_saved['dump_open_ms'],
                             process_saved['dump_close_ms'], process_saved['dump_cycles'], deadline)
        except Exception as exc:  # best-effort: PLC bridge fallbacks stay in effect
            _logger.warning('extension settings re-stream failed (epoch %s): %s', epoch, exc)

    async def _record_s7_batches(self) -> None:
        snap = s7.snapshot_cache.get(1) if s7.snapshot_cache else None
        monitor = snap.get('monitor') if isinstance(snap, dict) else None
        if not monitor or not self._batch_recorder.pending(monitor):
            return
        try:
            with db_session() as session:
                result = self._batch_recorder.process(
                    session, monitor, self.active_work_order_id, self.active_operator_name)
                session.commit()
            if result.get('recorded'):
                _logger.info('S7 batch recorded: %s', result['recorded'])
        except Exception as exc:  # recording must never break the renewal loop
            _logger.warning('S7 batch recording failed: %s', exc)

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

    def compute_data_quality(self) -> str:
        """Health-endpoint link state for the Siemens backend."""
        return "LIVE" if self._running else "DISCONNECTED"


runtime_instance = ScadaRuntime()
