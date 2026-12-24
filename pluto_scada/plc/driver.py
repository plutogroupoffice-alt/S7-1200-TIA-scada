"""Async Kinco K606-24DR Modbus TCP / RTU-over-TCP Driver with Read-Only Gate, Safe-Write Test & Diagnostics."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from pymodbus import FramerType
from .siemens_s7_manager import s7
from pymodbus.client import AsyncModbusTcpClient

from pluto_scada.config import DEFAULT_PLC_IP
from pluto_scada.plc.tag_catalog import (
    SETPOINT_LIMITS,
    WRITABLE_MOMENTARY_COILS,
    WRITABLE_SETPOINT_REGISTERS,
    WRITABLE_TOGGLE_COILS,
    TagSpec,
    decode_dint32,
    encode_dint32,
    format_scaled_value,
    load_verified_tag_specs,
    s16_to_u16,
    u16_to_s16,
)


# =============================================================================
# Operational Arabic Equipment / Command Labels
# Every operator-facing message is expressed in plant terminology only.
# Programmer symbols & hardware registers never leave this module.
# =============================================================================
EQUIPMENT_LABELS_AR: dict[str, str] = {
    "SW_MIXER": "الخلاط الرئيسي",
    "SW_SAQ_MEZ": "ساقية تغذية الميزان",
    "SW_SAQ_FIN": "ساقية المنتج النهائي",
    "SW_SC_MIX": "بريمة التفريغ السفلية",
    "SW_GATE_MEZ": "بوابة تفريغ الميزان",
    "SW_GATE_MIX": "بوابة تفريغ الخلاط",
    "SW_OIL_PMP": "مضخة ضخ الزيت",
    "ALM_L_MIX": "الحماية الحرارية لمحرك الخلاط",
    "ALM_L_SQMZ": "الحماية الحرارية لساقية الميزان",
    "ALM_L_SQFN": "الحماية الحرارية لساقية المنتج النهائي",
    "ALM_L_SCMX": "الحماية الحرارية لبريمة التفريغ",
    "ALM_L_OIL": "الحماية الحرارية لمضخة الزيت",
    "MAN_OK_MIX": "سماحية تشغيل الخلاط يدوياً",
    "MAN_OK_SQMZ": "سماحية تشغيل ساقية الميزان يدوياً",
    "MAN_OK_SQFN": "سماحية تشغيل ساقية المنتج النهائي يدوياً",
    "MAN_OK_SCMX": "سماحية تشغيل البريمة يدوياً",
    "MAN_OK_GATE": "سماحية فتح بوابة الميزان يدوياً",
    "MAN_OK_MXG": "سماحية فتح بوابة الخلاط يدوياً",
    "MAN_OK_OIL": "سماحية تشغيل مضخة الزيت يدوياً",
}

COMMAND_LABELS_AR: dict[str, str] = {
    "START_BTN": "أمر بدء التشغيل الأوتوماتيكي",
    "STOP_BTN": "أمر الإيقاف العام الفوري",
    "RESUME_BTN": "أمر استكمال الدورة بعد الإضافة اليدوية",
    "ACK_ALM_BTN": "أمر تأكيد الإنذارات",
    "MUTE_BTN": "أمر إسكات السرينة",
    "ZERO_SCL_BTN": "أمر تصفير حصلة الميزان",
    "RST_CNT_BTN": "أمر تصفير عدادات الباتشات",
    "RST_INFL_BTN": "أمر تصفير عدادات التغذية",
    "RST_DONE_BTN": "أمر تصفير عدادات الإنجاز",
    "AUTO_MODE": "مفتاح اختيار الوضع الأوتوماتيكي",
}

# Equipment symbol -> its thermal-overload fault symbol (interlock diagnostics)
EQUIPMENT_FAULT_SYMBOLS: dict[str, str] = {
    "SW_MIXER": "ALM_L_MIX",
    "SW_SAQ_MEZ": "ALM_L_SQMZ",
    "SW_SAQ_FIN": "ALM_L_SQFN",
    "SW_SC_MIX": "ALM_L_SCMX",
    "SW_OIL_PMP": "ALM_L_OIL",
}

# Equipment symbol -> manual-permission interlock symbol
EQUIPMENT_INTERLOCK_SYMBOLS: dict[str, str] = {
    "SW_MIXER": "MAN_OK_MIX",
    "SW_SAQ_MEZ": "MAN_OK_SQMZ",
    "SW_SAQ_FIN": "MAN_OK_SQFN",
    "SW_SC_MIX": "MAN_OK_SCMX",
    "SW_GATE_MEZ": "MAN_OK_GATE",
    "SW_GATE_MIX": "MAN_OK_MXG",
    "SW_OIL_PMP": "MAN_OK_OIL",
}

# Downstream equipment that must be already running before a manual start
MANUAL_SEQUENCE_ORDER: list[str] = ["SW_SAQ_FIN", "SW_SC_MIX", "SW_MIXER"]

MANUAL_SEQUENCE_RUNNING_FLAGS: dict[str, str] = {
    "SW_SAQ_FIN": "Q_SAQ_FIN",
    "SW_SC_MIX": "Q_SC_MIX",
    "SW_MIXER": "Q_MIXER",
}


def label_of(symbol: str) -> str:
    """Return the plant-operational Arabic name of a symbol (never the programmer code)."""
    return (
        COMMAND_LABELS_AR.get(symbol)
        or EQUIPMENT_LABELS_AR.get(symbol)
        or "عنصر تشغيلي على الخط"
    )


@dataclass
class ConnectionParams:
    ip_address: str = DEFAULT_PLC_IP
    tcp_port: int = 502
    unit_id: int = 1
    protocol: str = "MODBUS_TCP"  # MODBUS_TCP | MODBUS_RTU_OVER_TCP
    timeout_ms: int = 1500
    poll_interval_ms: int = 250
    vw_holding_base: int = 100
    m_coil_base: int = 320
    q_coil_base: int = 0
    i_input_base: int = 0
    word_order_32bit: str = "CDAB"
    safe_test_vw_offset: int = 600
    read_only_enforced: bool = True
    safe_write_verified: bool = False
    auto_reconnect: bool = True


@dataclass
class CommMetrics:
    connected: bool = False
    last_poll_ok_at: float | None = None
    last_latency_ms: float = 0.0
    avg_latency_ms: float = 0.0
    min_latency_ms: float = 0.0
    max_latency_ms: float = 0.0
    total_polls: int = 0
    failed_polls: int = 0
    reconnect_count: int = 0
    last_error: str | None = None
    error_log: deque = field(default_factory=lambda: deque(maxlen=150))


class KincoModbusDriver:
    """Thread-safe async Modbus TCP / RTU-over-TCP client for Kinco K606-24DR."""

    def __init__(self, params: ConnectionParams | None = None) -> None:
        self.params = params or ConnectionParams()
        self._client: AsyncModbusTcpClient | None = None
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self.metrics = CommMetrics()
        self._specs: dict[str, TagSpec] = {}
        self._executed_tokens: deque[tuple[str, float]] = deque(maxlen=256)
        self._last_cmd_by_tag: dict[str, float] = {}
        # كتل القراءة الاختيارية غير المتاحة على هذه الوحدة (منها "q2" = السرينة الثانية %Q1.0)
        self._last_optional_missing: list[str] = []
        self._rebuild_specs()

    def _get_lock(self) -> asyncio.Lock:
        """
        Loop-bound-safe mutex.

        The runtime driver is a process-wide singleton, but it may be driven from more than
        one event loop over its lifetime (HTTP request loops, background task loops, test
        harnesses). A single asyncio.Lock created at import time gets bound to the first
        loop that uses it and then raises "bound to a different event loop". Re-creating the
        lock when the running loop changes keeps the single-socket guarantee intact.
        """
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def _rebuild_specs(self) -> None:
        specs = load_verified_tag_specs(
            vw_base=self.params.vw_holding_base,
            m_base=self.params.m_coil_base,
            q_base=self.params.q_coil_base,
            i_base=self.params.i_input_base,
        )
        self._specs = {sp.symbol: sp for sp in specs}

    def update_params(self, params: ConnectionParams) -> None:
        self.params = params
        self._rebuild_specs()

    def _record_error(self, msg: str) -> None:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.metrics.last_error = msg
        self.metrics.error_log.appendleft({"time": now_iso, "error": msg, "ip": self.params.ip_address})

    async def connect(self) -> bool:
        async with self._get_lock():
            return await self._connect_unlocked()

    async def _connect_unlocked(self) -> bool:
        if s7.block_modbus:
            return False
        await self._close_unlocked()
        framer = (
            FramerType.RTU
            if self.params.protocol.upper() == "MODBUS_RTU_OVER_TCP"
            else FramerType.SOCKET
        )
        self._client = AsyncModbusTcpClient(
            host=self.params.ip_address,
            port=int(self.params.tcp_port),
            framer=framer,
            timeout=max(0.3, self.params.timeout_ms / 1000.0),
            retries=1,
        )
        try:
            ok = await self._client.connect()
            self.metrics.connected = bool(ok and self._client.connected)
            if not self.metrics.connected:
                self._record_error(f"تعذر فتح اتصال TCP مع {self.params.ip_address}:{self.params.tcp_port}")
            return self.metrics.connected
        except Exception as exc:
            self.metrics.connected = False
            self._record_error(f"استثناء اتصال PLC: {exc}")
            return False

    async def disconnect(self) -> None:
        async with self._get_lock():
            await self._close_unlocked()

    async def _close_unlocked(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
        self.metrics.connected = False

    async def test_connection_and_diagnostics(self) -> dict[str, Any]:
        """
        Read-Only Connection Discovery & Diagnostics (ZERO writes performed!).
        Verifies TCP socket, Unit ID response, Holding Registers, Coils, and Discrete Inputs.
        """
        async with self._get_lock():
            return await self._diagnostics_unlocked()

    async def probe_with_params(self, candidate: ConnectionParams) -> dict[str, Any]:
        """
        Diagnostic probe of CANDIDATE network settings (commissioning screen).

        Runs on the SAME single client/socket used by the runtime poll loop, under the same
        lock, then restores the production parameters. This is what eliminates the classic
        "second TCP socket on port 502" collision with the Kinco CPU (which allows only one
        Modbus client connection): we never open a competing connection.
        """
        async with self._get_lock():
            original = self.params
            self.update_params(candidate)
            try:
                return await self._diagnostics_unlocked()
            finally:
                await self._close_unlocked()
                self.update_params(original)

    async def _diagnostics_unlocked(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        ok = await self._connect_unlocked()
        if not ok or self._client is None:
            return {
                "ok": False,
                "ip": self.params.ip_address,
                "port": self.params.tcp_port,
                "unit_id": self.params.unit_id,
                "protocol": self.params.protocol,
                "error": self.metrics.last_error or "تعذر الاتصال بوحدة التحكم — راجع عنوان الشبكة والكابل",
            }
        try:
            uid = int(self.params.unit_id)
            # Read-only diagnostic probes
            di_res = await self._client.read_discrete_inputs(self.params.i_input_base, count=10, device_id=uid)
            if di_res.isError():
                raise RuntimeError(f"لم تستجب وحدة التحكم لقراءة مدخلات الأمان: {di_res}")
            q_res = await self._client.read_coils(self.params.q_coil_base, count=8, device_id=uid)
            if q_res.isError():
                raise RuntimeError(f"لم تستجب وحدة التحكم لقراءة مخارج التشغيل: {q_res}")
            hr_res = await self._client.read_holding_registers(
                self.params.vw_holding_base + 50, count=99, device_id=uid
            )
            if hr_res.isError():
                raise RuntimeError(f"لم تستجب وحدة التحكم لقراءة سجلات القياس: {hr_res}")

            dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            regs = hr_res.registers
            # %VD200 starts at index (200-100)//2 = 50 inside block V2
            act_wt_raw = decode_dint32(regs[50], regs[51], self.params.word_order_32bit)
            wt_sp_raw = decode_dint32(regs[0], regs[1], self.params.word_order_32bit)
            batch_cnt = u16_to_s16(regs[45])   # %VW190 -> (190-100)//2 = 45
            auto_step = u16_to_s16(regs[81])   # %VW262 -> (262-100)//2 = 81
            mix_step = u16_to_s16(regs[93])    # %VW286 -> (286-100)//2 = 93

            return {
                "ok": True,
                "read_only_discovery": True,
                "latency_ms": dt_ms,
                "ip": self.params.ip_address,
                "port": self.params.tcp_port,
                "unit_id": uid,
                "protocol": self.params.protocol,
                "word_order_32bit": self.params.word_order_32bit,
                "diagnostics": {
                    "estop_active": bool(di_res.bits[0]),
                    "outputs_energized_count": sum(1 for b in q_res.bits[:8] if b),
                    "live_weight_kg": round(act_wt_raw * 0.01, 2),
                    "weight_sp_kg": round(wt_sp_raw * 0.01, 2),
                    "plc_batch_count": batch_cnt,
                    "auto_step": auto_step,
                    "mix_step": mix_step,
                },
            }
        except Exception as exc:
            self._record_error(f"فشل الفحص التشخيصي لاتصال وحدة التحكم: {exc}")
            return {
                "ok": False,
                "ip": self.params.ip_address,
                "port": self.params.tcp_port,
                "unit_id": self.params.unit_id,
                "error": str(exc),
            }

    async def poll_all_tags(self) -> dict[str, Any]:
        """Read all 278 verified Kinco PLC tags in 8 minimal atomic Modbus PDUs."""
        async with self._get_lock():
            self.metrics.total_polls += 1
            t0 = time.perf_counter()

            if self._client is None or not self._client.connected:
                if not self.params.auto_reconnect:
                    self.metrics.failed_polls += 1
                    raise ConnectionError("PLC disconnected and auto-reconnect disabled")
                self.metrics.reconnect_count += 1
                ok = await self._connect_unlocked()
                if not ok or self._client is None:
                    self.metrics.failed_polls += 1
                    raise ConnectionError(self.metrics.last_error or "Reconnect failed")

            try:
                uid = int(self.params.unit_id)
                ib = self.params.i_input_base
                qb = self.params.q_coil_base
                mb = self.params.m_coil_base
                vb = self.params.vw_holding_base

                di_r = await self._client.read_discrete_inputs(ib, count=10, device_id=uid)
                # 2.10.3 — المخارج: الثمانية القديمة على %Q0.0..%Q0.7 تُقرأ دائماً، والسرينة
                # الثانية على %Q1.0 تُقرأ **اختيارياً**: وحدة تحكم بلا هذا الخرج (أو مشروع قديم
                # لم يُحمَّل عليه) يجب ألا تُسقط إطار القياس كله.
                q_r = await self._client.read_coils(qb, count=8, device_id=uid)
                # PyModbus max coils per FC01 is 2000; 720 coils covers %M10.0..%M99.7
                m1_r = await self._client.read_coils(mb + 80, count=720, device_id=uid)
                v2_r = await self._client.read_holding_registers(vb + 50, count=99, device_id=uid)

                for name, resp in (("DI", di_r), ("Q", q_r), ("M1", m1_r), ("V2", v2_r)):
                    if resp.isError():
                        raise RuntimeError(f"قطعت وحدة التحكم قراءة مجموعة بيانات الخط ({name}): {resp}")

                # --- Optional / auxiliary diagnostic blocks (compact CPU tolerant) ---
                # These map to spare %M / %VW ranges that do not exist on every K606 build.
                # A rejected address must never abort the whole plant telemetry frame.
                optional_missing: list[str] = []
                # السرينة الثانية %Q1.0: ملف واحد بعد خانة المخارج الثمانية (qb + 8).
                q2_r = await self._client.read_coils(qb + 8, count=1, device_id=uid)
                if q2_r.isError():
                    q2_r = None
                    optional_missing.append("q2")
                m2_r = await self._client.read_coils(mb + 5600, count=16, device_id=uid)
                if m2_r.isError():
                    m2_r = None
                    optional_missing.append("m2")
                v1_r = await self._client.read_holding_registers(vb + 25, count=1, device_id=uid)
                if v1_r.isError():
                    v1_r = None
                    optional_missing.append("v1")
                v3_r = await self._client.read_holding_registers(vb + 250, count=3, device_id=uid)
                if v3_r.isError():
                    v3_r = None
                    optional_missing.append("v3")

                dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                self._update_latency(dt_ms)
                self.metrics.connected = True
                self.metrics.last_poll_ok_at = time.time()

                values: dict[str, Any] = {}
                raw_values: dict[str, Any] = {}
                wo = self.params.word_order_32bit

                for sym, sp in self._specs.items():
                    if sp.area == "I":
                        idx = sp.byte_offset * 8 + sp.bit_offset
                        raw = bool(di_r.bits[idx])
                    elif sp.area == "Q":
                        idx = sp.byte_offset * 8 + sp.bit_offset
                        if idx < 8:
                            raw = bool(q_r.bits[idx])
                        elif idx == 8:
                            # %Q1.0 = السرينة الثانية (إن وُجدت على هذه الوحدة)
                            raw = bool(q2_r.bits[0]) if q2_r is not None else None
                        else:
                            raw = None
                    elif sp.area == "M":
                        bit_abs = sp.byte_offset * 8 + sp.bit_offset
                        if 80 <= bit_abs < 800:
                            raw = bool(m1_r.bits[bit_abs - 80])
                        elif 5600 <= bit_abs < 5616:
                            raw = bool(m2_r.bits[bit_abs - 5600]) if m2_r is not None else None
                        else:
                            raw = None
                    elif sp.area == "VW":
                        w_idx = sp.byte_offset // 2
                        if w_idx == 25:
                            raw = u16_to_s16(v1_r.registers[0]) if v1_r is not None else None
                        elif 50 <= w_idx < 149:
                            raw = u16_to_s16(v2_r.registers[w_idx - 50])
                        elif 250 <= w_idx < 253:
                            raw = u16_to_s16(v3_r.registers[w_idx - 250]) if v3_r is not None else None
                        else:
                            raw = None
                    elif sp.area == "VD":
                        w_idx = sp.byte_offset // 2
                        if not (50 <= w_idx < 148):
                            raw = None
                        else:
                            r0 = v2_r.registers[w_idx - 50]
                            r1 = v2_r.registers[w_idx - 49]
                            raw = decode_dint32(r0, r1, wo)
                    else:
                        raw = None

                    raw_values[sym] = raw
                    # Unavailable auxiliary register -> None so the HMI renders "---" (never a fake 0)
                    values[sym] = None if raw is None else format_scaled_value(raw, sp)

                # نُبقي آخر قائمة كتل غير متاحة على السائق، ليعلنها السكادا للشاشة
                # («غير مقروء» بدل «مطفأ») دون أن يُسقط إطار القياس.
                self._last_optional_missing = list(optional_missing)
                return {
                    "values": values,
                    "raw": raw_values,
                    "latency_ms": dt_ms,
                    "sampled_at": datetime.now(timezone.utc).isoformat(),
                    "data_source": "PLC_LIVE",
                    "is_simulated": False,
                    "auxiliary_blocks_unavailable": optional_missing,
                }
            except Exception as exc:
                self.metrics.failed_polls += 1
                self.metrics.connected = False
                self._record_error(f"خطأ قراءة دورية: {exc}")
                await self._close_unlocked()
                raise

    def _update_latency(self, dt_ms: float) -> None:
        m = self.metrics
        m.last_latency_ms = dt_ms
        ok_cnt = max(1, m.total_polls - m.failed_polls)
        if ok_cnt == 1 or m.avg_latency_ms <= 0:
            m.avg_latency_ms = dt_ms
            m.min_latency_ms = dt_ms
            m.max_latency_ms = dt_ms
        else:
            m.avg_latency_ms = round((m.avg_latency_ms * 0.85) + (dt_ms * 0.15), 2)
            m.min_latency_ms = min(m.min_latency_ms, dt_ms)
            m.max_latency_ms = max(m.max_latency_ms, dt_ms)

    # ------------------------------------------------------------------ #
    # Live link diagnostics (operator-facing connection health)
    # ------------------------------------------------------------------ #
    def live_connection_status(self) -> str:
        """Return ONLINE | DEGRADED | OFFLINE based on real socket + poll health."""
        m = self.metrics
        if not m.connected or self._client is None or not getattr(self._client, "connected", False):
            return "OFFLINE"
        if m.last_poll_ok_at is None:
            return "DEGRADED"
        age_s = time.time() - m.last_poll_ok_at
        if age_s > max(3.0, (self.params.poll_interval_ms / 1000.0) * 12):
            return "DEGRADED"
        return "ONLINE"

    def get_comm_diagnostics(self) -> dict[str, Any]:
        """Consolidated, operator-readable communication diagnostics (no raw programmer tags)."""
        m = self.metrics
        status = self.live_connection_status()
        total = max(1, m.total_polls)
        ok = max(0, m.total_polls - m.failed_polls)
        reliability = round((ok / total) * 100.0, 2) if m.total_polls else 0.0
        status_ar = {
            "ONLINE": "متصل بوحدة التحكم — تبادل بيانات حي",
            "DEGRADED": "الاتصال متقطع — جاري إعادة المزامنة",
            "OFFLINE": "غير متصل بوحدة التحكم",
        }[status]
        return {
            "status": status,
            "status_ar": status_ar,
            "connected": bool(m.connected),
            "controller_ip": self.params.ip_address,
            "controller_port": self.params.tcp_port,
            "link_type": "Ethernet / Modbus TCP"
            if self.params.protocol.upper() != "MODBUS_RTU_OVER_TCP"
            else "Ethernet / Modbus RTU-over-TCP",
            "last_successful_read": datetime.fromtimestamp(m.last_poll_ok_at, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            if m.last_poll_ok_at
            else None,
            "latency_ms": round(m.last_latency_ms, 2),
            "avg_latency_ms": round(m.avg_latency_ms, 2),
            "min_latency_ms": round(m.min_latency_ms, 2),
            "max_latency_ms": round(m.max_latency_ms, 2),
            "total_reads": m.total_polls,
            "failed_reads": m.failed_polls,
            "reliability_pct": reliability,
            "reconnect_count": m.reconnect_count,
            "last_error": m.last_error,
            "error_count": len(m.error_log),
            "poll_interval_ms": self.params.poll_interval_ms,
        }

    def clear_error_log(self) -> int:
        """Clear the operator communication log (does not touch PLC settings or audit trail)."""
        cleared = len(self.metrics.error_log)
        self.metrics.error_log.clear()
        self.metrics.last_error = None
        return cleared

    def has_live_socket(self) -> bool:
        """هل توجد جلسة Modbus مفتوحة فعلاً الآن؟

        تُستخدم قبل فحص الكتابة الآمنة التلقائي: لا نفتح اتصالاً جديداً من أجل الفحص،
        ولا نعتبر «متصل» مجرد علم في الحالة بلا مقبس حقيقي.
        """
        return bool(self._client is not None and self._client.connected)

    async def verify_safe_non_critical_write(self) -> dict[str, Any]:
        """
        Non-critical echo write/read-back test on a spare (unused) holding register before
        allowing operator/MES write access. Restores the original value afterward.

        Compact K606 builds do not always map the same spare-word range, so a small ordered
        candidate list is probed: the configured safe-test word first, then the documented
        spare words. A rejected address (IllegalAddress) falls through to the next candidate.
        """
        async with self._get_lock():
            if self._client is None or not self._client.connected:
                ok = await self._connect_unlocked()
                if not ok or self._client is None:
                    return {"ok": False, "error": self.metrics.last_error or "تعذر الاتصال بوحدة التحكم"}

            uid = int(self.params.unit_id)
            candidates: list[int] = [int(self.params.safe_test_vw_offset), 298]
            seen: set[int] = set()
            ordered: list[int] = []
            for off in candidates:
                if off not in seen:
                    seen.add(off)
                    ordered.append(off)

            last_err: str | None = None
            for word_off in ordered:
                reg_addr = self.params.vw_holding_base + (word_off // 2)
                nonce = 0x5A00 | (secrets.randbelow(250) + 1)
                try:
                    orig_r = await self._client.read_holding_registers(reg_addr, count=1, device_id=uid)
                    if orig_r.isError():
                        last_err = str(orig_r)
                        continue
                    orig_val = orig_r.registers[0]

                    wr = await self._client.write_registers(reg_addr, [nonce], device_id=uid)
                    if wr.isError():
                        last_err = str(wr)
                        continue

                    chk_r = await self._client.read_holding_registers(reg_addr, count=1, device_id=uid)
                    if chk_r.isError() or chk_r.registers[0] != nonce:
                        last_err = "قيمة القراءة المرتدة لا تطابق قيمة الاختبار المكتوبة"
                        # Best-effort restore before trying the next candidate
                        await self._client.write_registers(reg_addr, [orig_val], device_id=uid)
                        continue

                    # Restore original register value cleanly
                    await self._client.write_registers(reg_addr, [orig_val], device_id=uid)
                    self.params.safe_test_vw_offset = word_off
                    self.params.safe_write_verified = True
                    return {
                        "ok": True,
                        "tested_plc_address": f"%VW{word_off}",
                        "modbus_register": reg_addr,
                        "echo_nonce": hex(nonce),
                        "restored_original": orig_val,
                        "message_ar": "تم اجتياز فحص الكتابة الآمنة على سجل ذاكرة حرة غير حرج — يمكن الآن تفعيل وضع التحكم الحي",
                    }
                except Exception as exc:  # transport level error -> abort probing
                    self._record_error(f"فشل فحص الكتابة الآمنة: {exc}")
                    return {"ok": False, "error": f"فشل فحص الكتابة الآمنة على وحدة التحكم: {exc}"}

            self._record_error("فشل فحص الكتابة الآمنة: لم يتوفر سجل ذاكرة حرة قابل للكتابة على إصدار وحدة التحكم الحالي")
            return {
                "ok": False,
                "error": "لم يتوفر سجل ذاكرة حرة قابل للكتابة على وحدة التحكم الحالية — راجع إعدادات معايرة عنوان الفحص في شاشة الاتصال",
                "detail": last_err,
            }

    def _validate_write_permission(self, symbol: str, command_token: str | None) -> TagSpec:
        if self.params.read_only_enforced:
            raise PermissionError("النظام في وضع القراءة فقط (Read-Only Mode) — يلزم تفعيل وضع التحكم بعد فحص الكتابة الآمنة")
        if not self.params.safe_write_verified:
            raise PermissionError("يجب اجتياز اختبار الكتابة الآمنة على سجل غير حرج أولاً قبل الكتابة على الـ PLC")
        sp = self._specs.get(symbol)
        if sp is None:
            raise ValueError("العنصر المطلوب غير موثق في خريطة تشغيل الخط")
        if sp.access_mode != "RW":
            raise PermissionError(f"{label_of(symbol)} للقراءة فقط ولا يقبل أوامر كتابة")

        now = time.time()
        if command_token:
            for tok, ts in self._executed_tokens:
                if tok == command_token and (now - ts) < 120.0:
                    raise RuntimeError("تم رفض تكرار نفس الأمر (Duplicate Command Token Guard)")
            self._executed_tokens.append((command_token, now))

        # Debounce rapid duplicate start pulses within 500 ms
        if symbol in ("START_BTN", "STOP_BTN"):
            last_t = self._last_cmd_by_tag.get(symbol, 0.0)
            if (now - last_t) < 0.5:
                raise RuntimeError(
                    f"تم منع تكرار {label_of(symbol)} خلال أقل من نصف ثانية — انتظر لحظات ثم أعد المحاولة"
                )
        self._last_cmd_by_tag[symbol] = now
        return sp

    @staticmethod
    def _blocking_interlock(symbol: str, snapshot: dict[str, Any]) -> str | None:
        """
        Hard safety blocks derived from the latest live PLC snapshot.
        Only conditions that must never be overridden are enforced here.
        """
        eq = label_of(symbol)

        # 1) Emergency stop always has priority over any start command
        if snapshot.get("FLT_ESTOP") and symbol != "STOP_BTN":
            return "مفتاح الإيقاف الاضطراري (E-STOP) مضغوط — حرّر المفتاح باللوحة الكهربائية ثم أعد المحاولة"

        # 2) Thermal overload of the targeted equipment
        fault_sym = EQUIPMENT_FAULT_SYMBOLS.get(symbol)
        if fault_sym and snapshot.get(fault_sym):
            return (
                f"لا يمكن تشغيل {eq}: الحماية الحرارية (الأوفرلود) مفصولة — "
                "افحص الحمل الكهربائي وأعد ضبط القاطع باللوحة ثم اضغط ريسيت"
            )

        # 3) Automatic mode blocks all manual switches
        if symbol.startswith("SW_") and snapshot.get("AUTO_MODE"):
            return (
                f"لا يمكن تشغيل {eq} يدوياً أثناء وجود الخط في الوضع الأوتوماتيكي — "
                "أوقف الدورة الأوتوماتيكية وحوّل مفتاح الوضع إلى يدوي أولاً"
            )

        # 4) Conflicting counterpart command currently asserted
        if symbol == "START_BTN" and snapshot.get("STOP_BTN"):
            return "تعارض أوامر: أمر الإيقاف العام مُفعّل حالياً — لا يمكن إرسال أمر بدء التشغيل"

        return None

    @staticmethod
    def _interlock_advisories(symbol: str, snapshot: dict[str, Any]) -> list[str]:
        """
        Non-blocking operator advisories explaining likely PLC-side rejections
        (manual permission + sequential start order + gate interlocks).
        """
        eq = label_of(symbol)
        notes: list[str] = []

        il_sym = EQUIPMENT_INTERLOCK_SYMBOLS.get(symbol)
        if il_sym is not None and snapshot.get(il_sym) is False:
            notes.append(
                f"تنبيه: سماحية التشغيل اليدوي لـ {eq} غير متاحة الآن — تحقق من ترتيب تشغيل معدات الخط "
                "(ساقية المنتج النهائي ← البريمة ← الخلاط) وأن جميع الأبواب مغلقة"
            )

        if symbol in MANUAL_SEQUENCE_ORDER:
            idx = MANUAL_SEQUENCE_ORDER.index(symbol)
            for downstream in MANUAL_SEQUENCE_ORDER[idx + 1:]:
                run_sym = MANUAL_SEQUENCE_RUNNING_FLAGS.get(downstream)
                if run_sym and snapshot.get(run_sym) is False:
                    notes.append(
                        f"تنبيه: {label_of(downstream)} غير عامل — يُنصح ببدء التشغيل اليدوي من نهاية الخط إلى بدايته لمنع التكدس"
                    )

        if symbol == "SW_GATE_MEZ" and snapshot.get("Q_GATE_MIX") is True:
            notes.append("تنبيه: بوابة الخلاط مفتوحة — أغلقها قبل فتح بوابة الميزان")

        return notes

    async def write_tag(
        self,
        symbol: str,
        value: Any,
        *,
        pulse_ms: int = 280,
        command_token: str | None = None,
        current_snapshot: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validated, conflict-checked write to a documented RW PLC coil or setpoint register."""
        sp = self._validate_write_permission(symbol, command_token)

        advisories: list[str] = []
        # Conflict & interlock checks against the latest live snapshot
        if current_snapshot:
            blocked = self._blocking_interlock(symbol, current_snapshot)
            if blocked:
                raise RuntimeError(blocked)
            advisories = self._interlock_advisories(symbol, current_snapshot)

        if symbol in SETPOINT_LIMITS:
            lo, hi = SETPOINT_LIMITS[symbol]
            fval = float(value)
            if fval < lo or fval > hi:
                raise ValueError(
                    f"القيمة المدخلة ({fval:g}) لـ {label_of(symbol)} خارج الحدود الهندسية المسموحة [{lo:g} .. {hi:g}]"
                )

        async with self._get_lock():
            if self._client is None or not self._client.connected:
                # Never auto-fire START_BTN across an unexpected disconnect!
                if symbol == "START_BTN":
                    raise ConnectionError("انقطع الاتصال بوحدة التحكم — لن يُرسل أمر بدء التشغيل تلقائياً بعد الانقطاع حمايةً للخط")
                ok = await self._connect_unlocked()
                if not ok or self._client is None:
                    raise ConnectionError("تعذر الاتصال بوحدة التحكم لتنفيذ الأمر — راجع كابل الشبكة وحالة الوحدة")

            uid = int(self.params.unit_id)
            eq_label = label_of(symbol)

            if sp.symbol in WRITABLE_MOMENTARY_COILS:
                # Momentary command coil: guarantee a CLEAN RISING EDGE.
                # Self-resetting command coils in the PLC program trigger only on OFF->ON,
                # so a coil that is still asserted (left over from a previous pulse or a
                # PLC-side scan race) must be released first, otherwise the command is lost.
                cur = await self._client.read_coils(sp.modbus_address, count=1, device_id=uid)
                if not cur.isError() and bool(cur.bits[0]):
                    rel = await self._client.write_coil(sp.modbus_address, False, device_id=uid)
                    if rel.isError():
                        raise RuntimeError(
                            f"تعذر تحرير {eq_label} قبل إرسال الأمر — أعد المحاولة أو راجع اتصال وحدة التحكم"
                        )
                    await asyncio.sleep(0.06)

                w1 = await self._client.write_coil(sp.modbus_address, True, device_id=uid)
                if w1.isError():
                    raise RuntimeError(f"لم تستجب وحدة التحكم لأمر {eq_label} — راجع اتصال الشبكة وحالة الخط")
                await asyncio.sleep(max(0.15, pulse_ms / 1000.0))
                w0 = await self._client.write_coil(sp.modbus_address, False, device_id=uid)
                if w0.isError():
                    raise RuntimeError(f"تم إرسال أمر {eq_label} لكن تعذر إنهاء النبضة اللحظية — راجع اتصال وحدة التحكم")

                chk = await self._client.read_coils(sp.modbus_address, count=1, device_id=uid)
                confirmed = (not chk.isError()) and (bool(chk.bits[0]) is False)
                return {
                    "ok": True,
                    "symbol": symbol,
                    "label_ar": eq_label,
                    "plc_address": sp.plc_address,
                    "mode": "MOMENTARY_PULSE",
                    "confirmed": confirmed,
                    "advisories": advisories,
                    "message_ar": f"تم إرسال {eq_label} إلى وحدة التحكم",
                }

            if sp.symbol in WRITABLE_TOGGLE_COILS:
                bval = bool(value)
                wr = await self._client.write_coil(sp.modbus_address, bval, device_id=uid)
                if wr.isError():
                    raise RuntimeError(f"لم تستجب وحدة التحكم لتغيير {eq_label} — راجع اتصال الشبكة")
                chk = await self._client.read_coils(sp.modbus_address, count=1, device_id=uid)
                confirmed = (not chk.isError()) and (bool(chk.bits[0]) == bval)
                return {
                    "ok": True,
                    "symbol": symbol,
                    "label_ar": eq_label,
                    "plc_address": sp.plc_address,
                    "written": bval,
                    "confirmed": confirmed,
                    "advisories": advisories,
                    "message_ar": f"تم {'تفعيل' if bval else 'إلغاء'} {eq_label}",
                }

            if sp.symbol in WRITABLE_SETPOINT_REGISTERS:
                if sp.data_type == "DINT":
                    raw_i32 = int(round(float(value) / sp.scale_factor))
                    r0, r1 = encode_dint32(raw_i32, self.params.word_order_32bit)
                    wr = await self._client.write_registers(sp.modbus_address, [r0, r1], device_id=uid)
                    if wr.isError():
                        raise RuntimeError(f"لم تستجب وحدة التحكم لضبط {eq_label} — راجع اتصال الشبكة")
                    chk = await self._client.read_holding_registers(sp.modbus_address, count=2, device_id=uid)
                    rb_i32 = (
                        decode_dint32(chk.registers[0], chk.registers[1], self.params.word_order_32bit)
                        if not chk.isError()
                        else None
                    )
                    return {
                        "ok": True,
                        "symbol": symbol,
                        "label_ar": eq_label,
                        "plc_address": sp.plc_address,
                        "written_engineering": float(value),
                        "written_raw": raw_i32,
                        "confirmed": (rb_i32 == raw_i32),
                        "advisories": advisories,
                        "message_ar": f"تم ضبط {eq_label} على {float(value):g} بنجاح",
                    }
                else:
                    raw_i16 = int(round(float(value) / sp.scale_factor))
                    u16 = s16_to_u16(raw_i16)
                    wr = await self._client.write_registers(sp.modbus_address, [u16], device_id=uid)
                    if wr.isError():
                        raise RuntimeError(f"لم تستجب وحدة التحكم لضبط {eq_label} — راجع اتصال الشبكة")
                    chk = await self._client.read_holding_registers(sp.modbus_address, count=1, device_id=uid)
                    confirmed = (not chk.isError()) and (chk.registers[0] == u16)
                    return {
                        "ok": True,
                        "symbol": symbol,
                        "label_ar": eq_label,
                        "plc_address": sp.plc_address,
                        "written_engineering": value,
                        "written_raw": raw_i16,
                        "confirmed": confirmed,
                        "advisories": advisories,
                        "message_ar": f"تم ضبط {eq_label} على {float(value):g} بنجاح",
                    }

            raise PermissionError(f"{eq_label} غير مصنف ضمن قوائم الأوامر المعتمدة على الخط")
