"""Industrial PLC Network Discovery, Commissioning, Safe-Write Verification & Live Command Endpoints."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import socket
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Annotated, Any, Optional, Literal

from fastapi import APIRouter, Depends, HTTPException, Path as RequestPath
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.timeutil import local_now
from pluto_scada.api.deps import AuthContext, get_current_user, get_db, require_any_perm, require_perm
from pluto_scada.config import DEFAULT_PLC_IP, DEFAULT_PLC_PORT
from pluto_scada.db.engine import db_session
from pluto_scada.db.models import (
    EventHistory,
    PLCConfiguration,
    PLCTagMapping,
    ProductionBatch,
    SystemSetting,
    User,
    WorkOrder,
)
from pluto_scada.plc import tank_settings as tks
from pluto_scada.plc.siemens_s7_manager import (
    KEY, SNAPSHOT_MAX_AGE, ControllerNotRunning, Profile, Pulse, SequenceRejected, s7,
)
from pluto_scada.plc.driver import ConnectionParams, label_of
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.services.audit_service import log_audit
from pluto_scada.services.session_service import get_session_id
from pluto_scada.security import password_stamp

router = APIRouter(prefix="/api/plc", tags=["PLC & SCADA Control"])

# 2.11.4 — سجل خاص بأخطاء الاستكمال التي لا يجوز أن تُفشل التسلسل الميداني
_logger_cycle = logging.getLogger("pluto.cycle")
_logger_s7 = logging.getLogger("pluto.s7")


class PLCConfigUpdateRequest(BaseModel):
    profile_name: str = "Kinco K606-24DR Main Line"
    protocol: str = "MODBUS_TCP"
    ip_address: str
    tcp_port: int = 502
    unit_id: int = 1
    timeout_ms: int = 1500
    poll_interval_ms: int = 250
    vw_holding_base: int = 100
    m_coil_base: int = 320
    q_coil_base: int = 0
    i_input_base: int = 0
    word_order_32bit: str = "CDAB"
    safe_test_vw_offset: int = 600
    auto_reconnect: bool = True


class NetworkScanRequest(BaseModel):
    subnet_prefix: Optional[str] = None  # e.g. "192.168.0" or "192.168.1"
    tcp_port: int = 502
    timeout_ms: int = 280


class ModeSwitchRequest(BaseModel):
    operating_mode: str  # READ_ONLY | CONTROL_ENABLED


class CommandWriteRequest(BaseModel):
    symbol: str
    value: Any
    confirmed_critical: bool = False
    command_token: Optional[str] = None


def _detect_local_subnet_prefix() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.2)
        s.connect(("192.168.1.1", 80))
        local_ip = s.getsockname()[0]
        s.close()
        parts = local_ip.split(".")
        if len(parts) == 4 and not local_ip.startswith("127."):
            return f"{parts[0]}.{parts[1]}.{parts[2]}"
    except Exception:
        pass
    return "192.168.0"


@router.get("/config")
def get_plc_config(
    _ctx: AuthContext = Depends(get_current_user),
    session: Session = Depends(get_db),
):
    cfg = session.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
    if cfg is None:
        raise HTTPException(status_code=404, detail="إعدادات PLC غير موجودة")
    mode = cfg.operating_mode if cfg.operating_mode in ("READ_ONLY", "CONTROL_ENABLED") else "READ_ONLY"
    payload = {
        "id": cfg.id,
        "profile_name": cfg.profile_name,
        "plc_model": cfg.plc_model,
        "protocol": cfg.protocol,
        "ip_address": cfg.ip_address,
        "tcp_port": cfg.tcp_port,
        "unit_id": cfg.unit_id,
        "timeout_ms": cfg.timeout_ms,
        "poll_interval_ms": cfg.poll_interval_ms,
        "vw_holding_base": cfg.vw_holding_base,
        "m_coil_base": cfg.m_coil_base,
        "q_coil_base": cfg.q_coil_base,
        "i_input_base": cfg.i_input_base,
        "word_order_32bit": cfg.word_order_32bit,
        "safe_test_vw_offset": cfg.safe_test_vw_offset,
        "operating_mode": mode,
        "read_only_enforced": cfg.read_only_enforced or mode == "READ_ONLY",
        "safe_write_verified": cfg.safe_write_verified,
        "safe_write_verified_at": cfg.safe_write_verified_at.strftime("%Y-%m-%d %H:%M:%S") if cfg.safe_write_verified_at else None,
        "initial_setup_completed": cfg.initial_setup_completed,
        "auto_reconnect": cfg.auto_reconnect,
        "detected_subnet": _detect_local_subnet_prefix(),
    }
    # Plant network topology (controller IP/port, register bases) only goes to the roles
    # that may configure the link — everyone else gets the profile without the addresses.
    if "plc.configure" not in _ctx.permissions:
        for key in (
            "ip_address", "tcp_port", "unit_id", "vw_holding_base", "m_coil_base",
            "q_coil_base", "i_input_base", "safe_test_vw_offset", "detected_subnet",
        ):
            payload.pop(key, None)
        payload["network_redacted"] = True
    return payload


@router.post("/scan-network")
async def scan_lan_for_modbus_devices(
    req: NetworkScanRequest,
    _ctx: AuthContext = Depends(require_perm("plc.configure")),
):
    """
    Asynchronous Industrial Ethernet LAN Scanner:
    Probes TCP port 502 across .1..254 on the factory subnet concurrently to discover live PLCs.
    Performs strictly zero Modbus writes.
    """
    if s7.block_modbus:
        raise HTTPException(409, "Siemens active")
    prefix = (req.subnet_prefix or _detect_local_subnet_prefix()).strip().rstrip(".")
    octets = prefix.split(".")
    if len(octets) != 3 or not all(o.isdigit() and 0 <= int(o) <= 255 for o in octets):
        raise HTTPException(status_code=400, detail="صيغة نطاق الشبكة غير صحيحة — مثال صحيح: 192.168.0 أو 192.168.1")

    port = max(1, min(65535, int(req.tcp_port)))
    timeout_s = max(0.12, min(1.5, req.timeout_ms / 1000.0))
    sem = asyncio.Semaphore(64)
    found: list[dict[str, Any]] = []

    async def _probe_host(host_ip: str) -> None:
        async with sem:
            t0 = time.perf_counter()
            try:
                _reader, writer = await asyncio.wait_for(asyncio.open_connection(host_ip, port), timeout=timeout_s)
                rtt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass
                found.append({"ip_address": host_ip, "tcp_port": port, "rtt_ms": rtt_ms})
            except Exception:
                return

    await asyncio.gather(*(_probe_host(f"{prefix}.{i}") for i in range(1, 255)))
    found.sort(key=lambda d: int(d["ip_address"].split(".")[-1]))
    return {
        "subnet_prefix": prefix,
        "tcp_port": port,
        "scanned_hosts": 254,
        "discovered": found,
    }


@router.post("/test-connection")
async def test_plc_connection(
    req: PLCConfigUpdateRequest,
    _ctx: AuthContext = Depends(require_perm("plc.configure")),
):
    """
    Read-Only connection test & hardware diagnostic probe (performs ZERO writes).

    IMPORTANT: the Kinco K606-24DR accepts only ONE Modbus TCP client. A second
    competing socket on port 502 silently breaks the live poll loop, so the probe is
    executed on the runtime's own client under its lock instead of opening a new one.
    """
    candidate = ConnectionParams(
        ip_address=req.ip_address.strip(),
        tcp_port=req.tcp_port,
        unit_id=req.unit_id,
        protocol=req.protocol,
        timeout_ms=req.timeout_ms,
        poll_interval_ms=req.poll_interval_ms,
        vw_holding_base=req.vw_holding_base,
        m_coil_base=req.m_coil_base,
        q_coil_base=req.q_coil_base,
        i_input_base=req.i_input_base,
        word_order_32bit=req.word_order_32bit,
        read_only_enforced=True,
    )
    res = await runtime_instance.driver.probe_with_params(candidate)
    res["single_socket_probe"] = True
    return res


@router.post("/config")
async def save_plc_config(
    req: PLCConfigUpdateRequest,
    ctx: AuthContext = Depends(require_perm("plc.configure")),
    session: Session = Depends(get_db),
):
    """Save PLC IP & communication mapping locally (resets to Read-Only safety gate if target IP/Port changed)."""
    cfg = session.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
    if cfg is None:
        raise HTTPException(status_code=404, detail="Config record missing")

    old_ip = f"{cfg.ip_address}:{cfg.tcp_port}"
    ip_changed = (cfg.ip_address != req.ip_address.strip()) or (cfg.tcp_port != req.tcp_port)

    cfg.profile_name = req.profile_name.strip()
    cfg.protocol = req.protocol.upper()
    cfg.ip_address = req.ip_address.strip()
    cfg.tcp_port = req.tcp_port
    cfg.unit_id = req.unit_id
    cfg.timeout_ms = req.timeout_ms
    cfg.poll_interval_ms = max(150, req.poll_interval_ms)
    cfg.vw_holding_base = req.vw_holding_base
    cfg.m_coil_base = req.m_coil_base
    cfg.q_coil_base = req.q_coil_base
    cfg.i_input_base = req.i_input_base
    cfg.word_order_32bit = req.word_order_32bit.upper()
    cfg.safe_test_vw_offset = req.safe_test_vw_offset
    cfg.auto_reconnect = req.auto_reconnect
    cfg.initial_setup_completed = True

    if ip_changed or cfg.operating_mode not in ("READ_ONLY", "CONTROL_ENABLED"):
        cfg.read_only_enforced = True
        cfg.safe_write_verified = False
        cfg.operating_mode = "READ_ONLY"

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="SAVE_PLC_CONFIG",
        entity_type="PLCConfiguration",
        entity_id=cfg.id,
        old_value=old_ip,
        new_value={"ip": cfg.ip_address, "port": cfg.tcp_port, "protocol": cfg.protocol, "word_order": cfg.word_order_32bit},
    )
    session.commit()
    runtime_instance.load_config_from_db()
    return {"ok": True, "initial_setup_completed": True, "operating_mode": cfg.operating_mode}


@router.get("/config/default")
def get_default_plc_config(_ctx: AuthContext = Depends(require_perm("plc.configure"))):
    """The factory-declared endpoint of the installed controller (for form prefill)."""
    return {
        "ip_address": DEFAULT_PLC_IP,
        "tcp_port": DEFAULT_PLC_PORT,
        "protocol": "MODBUS_TCP",
        "label_ar": f"عنوان وحدة التحكم المعتمدة في المصنع ({DEFAULT_PLC_IP}:{DEFAULT_PLC_PORT})",
    }


@router.post("/config/default")
async def apply_default_plc_config(
    ctx: AuthContext = Depends(require_perm("plc.configure")),
    session: Session = Depends(get_db),
):
    """
    «ضبط كإفتراضي» — restore the plant's declared controller endpoint.

    The communication mapping (bases, word order, timeouts) is preserved; only the network
    endpoint is reset, and the station falls back to READ_ONLY until a safe write is verified
    again. The change is persisted in SQLite and reloaded into the running poll loop.
    """
    cfg = session.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
    if cfg is None:
        raise HTTPException(status_code=404, detail="سجل إعدادات وحدة التحكم غير موجود")

    old = {"ip": cfg.ip_address, "port": cfg.tcp_port}
    changed = cfg.ip_address != DEFAULT_PLC_IP or cfg.tcp_port != DEFAULT_PLC_PORT

    cfg.ip_address = DEFAULT_PLC_IP
    cfg.tcp_port = DEFAULT_PLC_PORT
    cfg.protocol = "MODBUS_TCP"
    cfg.operating_mode = "READ_ONLY"
    cfg.read_only_enforced = True
    cfg.safe_write_verified = False
    cfg.initial_setup_completed = True

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="APPLY_DEFAULT_PLC_ENDPOINT",
        entity_type="PLCConfiguration",
        entity_id=cfg.id,
        old_value=old,
        new_value={"ip": cfg.ip_address, "port": cfg.tcp_port},
    )
    session.commit()
    runtime_instance.load_config_from_db()
    return {
        "ok": True,
        "ip_address": cfg.ip_address,
        "tcp_port": cfg.tcp_port,
        "changed": changed,
        "operating_mode": cfg.operating_mode,
        "message_ar": f"تم ضبط عنوان وحدة التحكم الافتراضي {cfg.ip_address}:{cfg.tcp_port} وحفظه — المحطة في وضع المراقبة الآمنة حتى إعادة التحقق من الكتابة",
    }


@router.post("/test-safe-write")
async def verify_safe_write(
    ctx: AuthContext = Depends(require_perm("plc.configure")),
    session: Session = Depends(get_db),
):
    res = await runtime_instance.driver.verify_safe_non_critical_write()
    if res.get("ok"):
        cfg = session.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
        if cfg:
            cfg.safe_write_verified = True
            cfg.safe_write_verified_at = local_now()
        log_audit(
            session,
            username=ctx.username,
            user_role=ctx.role_code,
            action="PLC_SAFE_WRITE_VERIFIED",
            entity_type="PLCConfiguration",
            entity_id=res.get("tested_plc_address"),
            new_value=res,
        )
        session.commit()
        runtime_instance.load_config_from_db()
    return res


@router.post("/mode")
async def switch_operating_mode(
    req: ModeSwitchRequest,
    ctx: AuthContext = Depends(require_perm("plc.configure")),
    session: Session = Depends(get_db),
):
    mode = req.operating_mode.upper()
    if mode not in ("READ_ONLY", "CONTROL_ENABLED"):
        raise HTTPException(status_code=400, detail="وضع التشغيل المعتمد هو READ_ONLY أو CONTROL_ENABLED فقط")

    cfg = session.scalar(select(PLCConfiguration).where(PLCConfiguration.is_active.is_(True)).limit(1))
    if cfg is None:
        raise HTTPException(status_code=404, detail="Config missing")

    verification: dict[str, Any] | None = None
    if mode == "CONTROL_ENABLED" and not cfg.safe_write_verified:
        # 1-click activation: run the non-critical echo verification on a spare word now.
        verification = await runtime_instance.driver.verify_safe_non_critical_write()
        if not verification.get("ok"):
            raise HTTPException(
                status_code=400,
                detail=(
                    "لا يمكن تفعيل التحكم الحي: تعذر اجتياز فحص الكتابة الآمنة على وحدة التحكم — "
                    f"{verification.get('error') or 'راجع اتصال الشبكة وحالة الوحدة'}"
                ),
            )
        cfg.safe_write_verified = True
        cfg.safe_write_verified_at = local_now()
        log_audit(
            session,
            username=ctx.username,
            user_role=ctx.role_code,
            action="PLC_SAFE_WRITE_VERIFIED",
            entity_type="PLCConfiguration",
            entity_id=cfg.id,
            new_value={"auto_verified_on_mode_switch": True},
        )

    old_mode = cfg.operating_mode
    cfg.operating_mode = mode
    cfg.read_only_enforced = mode == "READ_ONLY"
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="SWITCH_OPERATING_MODE",
        entity_type="PLCConfiguration",
        entity_id=cfg.id,
        old_value=old_mode,
        new_value=mode,
    )
    session.commit()
    runtime_instance.load_config_from_db()
    return {
        "ok": True,
        "operating_mode": mode,
        "safe_write_verified": cfg.safe_write_verified,
        "verification": verification,
        "message_ar": "تم تفعيل وضع التحكم الحي — أوامر التشغيل أصبحت مسموحة"
        if mode == "CONTROL_ENABLED"
        else "تم الرجوع إلى وضع المراقبة الآمنة (قراءة فقط)",
    }


@router.get("/state")
def get_live_state(_ctx: AuthContext = Depends(require_perm("scada.view"))):
    return runtime_instance.get_public_state()


def _remember_line_operator(session: Session, ctx: AuthContext) -> None:
    for key, value, desc in (
        ("line_operator_user_id", str(ctx.user_id), "معرّف المستخدم المسؤول عن الخط الآن (يُسجَّل مع كل أمر تشغيلي)"),
        ("line_operator_username", ctx.username, "اسم المستخدم المسؤول عن الخط الآن (يُنسب إليه كل باتشة جديدة)"),
    ):
        row = session.scalar(select(SystemSetting).where(SystemSetting.key == key))
        if row is None:
            session.add(SystemSetting(key=key, value=value, value_type="STR", description_ar=desc, updated_by=ctx.username))
        else:
            row.value = value
            row.updated_by = ctx.username
    try:
        session.flush()
    except Exception:
        session.rollback()


@router.post("/manual-add/resume")
async def resume_after_manual_add(
    req: ManualAddResumeRequest,
    ctx: AuthContext = Depends(require_perm("scada.control")),
    session: Session = Depends(get_db),
):
    """أمر الاستكمال بعد الإضافة اليدوية (2.10.18) — من زر الشاشة أو الزر الفيزيائي.

    الترتيب مقصود:
    1. نتحقق أولاً أن الخط فعلاً في حالة انتظار إضافة يدوية (`WAIT_ADD_LMP`).
       إرسال استكمال خارج هذه الحالة يحرّك دورة لا تنتظر — خطر حقيقي.
    2. نرسل `RESUME_BTN` إلى الـ PLC بنفس مسار الأوامر المُدقَّق (لا باب خلفي).
    3. نرجع الحكم على الوزن (مطابق/ناقص/زائد) مع الأرقام، لتظهر للمشغّل فوراً.

    لا يُسجَّل هنا أي سطر إضافة ولا يُحرَّك مخزون: الأسطر تُسجَّل من إدخال المشغّل،
    والمخزون يُحرَّك مرة واحدة في مكان واحد (نهاية الباتشة أو حفظ الأسطر).
    """
    values = runtime_instance.get_public_state().get("values") or {}
    st = runtime_instance.get_manual_add_public_state() or {}

    # 2.11.6 — «الزر لم يعمل» عند المشغّل: ثلاث حالات كانت تُرفض برسالة واحدة مضلِّلة.
    #
    # كان الشرط `WAIT_ADD_LMP` وحده. وهذا البت يُمسح في البرنامج بأي من: الإيقاف
    # الفوري/الطوارئ (شبكة 64)، تبديل الوضع (شبكة 57)، التحويل ليدوي (شبكة 137)،
    # والخطوة 90 (شبكة 223) — بينما الدورة تنتظر فعلاً على `AUTO_STEP == 30`.
    # فيقول النظام «لا يوجد ما يُستكمل» والمشغّل واقف أمام شاشة تقول «ضع الإضافات
    # ثم اضغط استكمال». الآن نفرّق بين الحالات الثلاث ونقول الحقيقة:
    #
    #   (أ) `AUTO_STEP == 30` والبت ممسوح ⇒ الوقفة قائمة والزر هو المطلوب تماماً.
    #       نُعيد إشعال لمبة الانتظار ثم نرسل الأمر — بلا أخبار كاذبة.
    #   (ب) `WAIT_ADD_LMP` مرفوع ⇒ المسار القديم كما هو.
    #   (ج) لا هذا ولا ذاك ⇒ لا وقفة إضافة فعلاً، والرفض صحيح ويُشرح سببه.
    waiting = bool(values.get("WAIT_ADD_LMP"))
    at_step_30 = int(values.get("AUTO_STEP") or 0) == 30

    if not waiting and not at_step_30:
        raise HTTPException(
            status_code=400,
            detail=(
                "الخط ليس في وقفة إضافة يدوية الآن — لا يوجد ما يُستكمل. "
                f"الخطوة الحالية {values.get('AUTO_STEP') if values else 'غير معروفة'} ووحدة التحكم لا تنتظر "
                "إضافة يدوية. زر الاستكمال يعمل فقط في الخطوة 30 (بعد وصول وزن الخامات وقبل إنزالها في الخلاط)."
            ),
        )
    if not waiting:
        # (أ) الوقفة قائمة واللمبة ممسوحة: نُعيدها ثم نُنفّذ الأمر — لا نُخبر المشغّل بشيء لم يحدث
        await runtime_instance.execute_write(
            symbol="WAIT_ADD_LMP",
            value=True,
            username=ctx.username,
            user_role=ctx.role_code,
            command_token=f"MANUAL-ADD-WAIT-LAMP-{ctx.username}",
        )
    result = await runtime_instance.execute_write(
        symbol="RESUME_BTN",
        value=True,
        username=ctx.username,
        user_role=ctx.role_code,
    )
    if isinstance(result, dict):
        result.pop("plc_address", None)
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="MANUAL_ADD_RESUME",
        entity_type="ProductionBatch",
        entity_id=str(st.get("batch_id") or ""),
        new_value={
            "confirmed_kg": req.confirmed_kg,
            "added_kg": st.get("added_kg"),
            "expected_kg": st.get("expected_kg"),
            "verdict_ar": st.get("verdict_ar"),
            "resume_only": req.resume_only,
            "notes": req.notes,
        },
        source="SCADA_CONTROL",
    )
    return {
        "ok": True,
        "sent": "RESUME_BTN",
        "manual_add": st,
        "message_ar": "أُرسل أمر الاستكمال إلى وحدة التحكم — " + str(st.get("verdict_ar") or ""),
        "plc": result,
    }


@router.get("/manual-add/status")
def manual_add_status(
    _ctx: AuthContext = Depends(require_any_perm("scada.view", "batch.view")),
    session: Session = Depends(get_db),
):
    """حالة وقفة الإضافة اليدوية الآن: مطلوب / مرصود / متبقٍّ / الحكم (2.10.18).

    تُقرأ من ذاكرة الأسكادا (الوزن الحقيقي لحظة الانتظار) ومن تركيبة أمر التشغيل
    النشط — لا من إدخال المشغّل. الشاشة تعرضها لكي يرى العامل «باقي كذا كجم»
    وهو واقف عند الميزان، لا بعد إغلاق الباتشة.
    """
    st = runtime_instance.get_manual_add_public_state()
    active = session.scalar(
        select(WorkOrder)
        .where(WorkOrder.status.in_(("RUNNING", "PAUSED")))
        .order_by(WorkOrder.id.desc())
    )
    batch = session.scalar(
        select(ProductionBatch)
        .where(ProductionBatch.status.in_(("WEIGHING", "MIXING")), ProductionBatch.is_simulated.is_(False))
        .order_by(ProductionBatch.id.desc())
    )
    return {
        "manual_add": st,
        "active_work_order": active.order_number if active else None,
        "batch": (
            {"id": batch.id, "batch_number": batch.batch_number, "status": batch.status} if batch else None
        ),
    }


@router.post("/command")
async def send_plc_command(
    req: CommandWriteRequest,
    ctx: AuthContext = Depends(require_perm("scada.control")),
    session: Session = Depends(get_db),
):
    tm = session.scalar(select(PLCTagMapping).where(PLCTagMapping.symbol == req.symbol))
    if tm is None:
        raise HTTPException(status_code=400, detail=f"متغير غير موثق: {req.symbol}")
    if tm.access_mode != "RW":
        raise HTTPException(status_code=403, detail=f"المتغير {req.symbol} للقراءة فقط")
    if tm.is_critical_command and not req.confirmed_critical:
        raise HTTPException(
            status_code=400,
            detail=f"الأمر ({req.symbol}) أمر تشغيلي حرج — يتطلب تأكيد المشغّل الصريح قبل الإرسال",
        )
    try:
        result = await runtime_instance.execute_write(
            symbol=req.symbol,
            value=req.value,
            username=ctx.username,
            user_role=ctx.role_code,
            command_token=req.command_token,
        )
        # The historian attributes every batch that follows to this user, so a batch is
        # never credited to whichever operator happens to be first in the table.
        _remember_line_operator(session, ctx)
        # Hardware register addresses never leave the server.
        result.pop("plc_address", None)
        return result
    except (PermissionError, ValueError, RuntimeError, ConnectionError) as exc:
        # Persist the rejection in the operations journal so the operator can see
        # exactly which command was refused and why.
        try:
            with db_session() as s:
                s.add(
                    EventHistory(
                        event_code="PLC_COMMAND_REJECTED",
                        event_category="COMMAND",
                        message_ar=f"تم رفض أمر تشغيلي ({label_of(req.symbol)}): {exc}",
                        source=ctx.username,
                        severity="WARNING",
                        is_simulated=False,
                    )
                )
        except Exception:
            pass
        raise HTTPException(status_code=400, detail=str(exc))


class ManualAddResumeRequest(BaseModel):
    """تأكيد الاستكمال بعد الإضافة اليدوية (2.10.18).

    `resume_only=True` يعني: أرسل أمر الاستكمال إلى الـ PLC **دون** تسجيل أسطر
    الإضافات — يُستخدم حين يكون الزر الفيزيائي بيد المشغّل. الأسطر تُسجَّل من
    الإدخال اليدوي، والوزن يُتحقق منه من الميزان نفسه (baseline وقت الانتظار).
    """

    confirmed_kg: Optional[float] = Field(
        default=None, ge=0, le=500, description="الوزن الذي رآه المشغّل على الميزان (كجم) — اختياري للمراجعة"
    )
    notes: Optional[str] = Field(default=None, max_length=300)
    resume_only: bool = False


class BatchWeightRequest(BaseModel):
    weight_kg: float = Field(..., gt=0, le=2000)


def _batch_weight_row(session: Session) -> SystemSetting | None:
    return session.scalar(select(SystemSetting).where(SystemSetting.key == "approved_batch_weight_kg"))


class OilPumpSettingsIn(BaseModel):
    oil_pump_lps: float = Field(..., gt=0, le=500, description="معدل الطلمبة لتر/ثانية")
    oil_start_delay_s: int = Field(..., ge=0, le=3600, description="تأخير بدء الرش بعد بدء الخلط")
    oil_density_kg_l: float = Field(0.92, gt=0.3, le=1.5, description="كثافة الزيت كجم/لتر")
    manual_add_tolerance_kg: float = Field(2.0, ge=0, le=100, description="تسامح تحقق الإضافة اليدوية ±كجم")
    sample_liters: float | None = Field(None, ge=0, le=100000, description="كمية تجريبية لحساب الثواني")


@router.get("/oil-pump")
def get_oil_pump_settings(
    _ctx: AuthContext = Depends(require_perm("scada.view")),
    session: Session = Depends(get_db),
):
    """
    إعدادات معايرة طلمبة الزيت — تُعرض للجميع للقراءة، وتُعدَّل بصلاحية إعدادات النظام فقط.

    المشغّل لا يعدّل هذه الأرقام: يرى فقط «X لتر — يستغرق Y ثانية» في تفاصيل أمر الشغل.
    """
    from pluto_scada.services.oil_service import oil_settings, seconds_for_liters

    cfg = oil_settings(session)
    sample = 10.0
    return {
        **cfg,
        "sample_liters": sample,
        "sample_seconds": seconds_for_liters(sample, cfg["oil_pump_lps"]) if cfg["oil_pump_lps"] > 0 else 0,
        "editable_by_operator": False,
        "editable_perm": "system.settings",
        "note_ar": "معايرة الطلمبة وتأجيل بدء الرش يضبطهما مهندس المصنع فقط — المشغّل يرى اللترات والثواني المحسوبة.",
    }


@router.post("/oil-pump")
def set_oil_pump_settings(
    req: OilPumpSettingsIn,
    ctx: AuthContext = Depends(require_perm("system.settings")),
    session: Session = Depends(get_db),
):
    """حفظ معايرة طلمبة الزيت + تأخير بدء الرش (للمهندس/المدير فقط) مع تسجيل في سجل المراجعة."""
    from pluto_scada.services.oil_service import seconds_for_liters

    values = {
        "oil_pump_lps": f"{float(req.oil_pump_lps):.4f}",
        "oil_start_delay_s": str(int(req.oil_start_delay_s)),
        "oil_density_kg_l": f"{float(req.oil_density_kg_l):.4f}",
        "manual_add_tolerance_kg": f"{float(req.manual_add_tolerance_kg):.3f}",
    }
    labels = {
        "oil_pump_lps": ("FLOAT", "معدل طلمبة الزيت (لتر/ثانية) — شهادة المعايرة"),
        "oil_start_delay_s": ("INT", "تأخير بدء رش الزيت بعد بدء الخلط (ثانية)"),
        "oil_density_kg_l": ("FLOAT", "كثافة الزيت كجم/لتر لتحويل الوزن إلى لترات"),
        "manual_add_tolerance_kg": ("FLOAT", "تسامح تحقق الإضافة اليدوية (± كجم)"),
    }
    for key, value in values.items():
        row = session.scalar(select(SystemSetting).where(SystemSetting.key == key))
        vtype, desc = labels[key]
        if row is None:
            session.add(
                SystemSetting(key=key, value=value, value_type=vtype, description_ar=desc, updated_by=ctx.username)
            )
            continue
        old_v = row.value
        if old_v != value:
            row.value = value
            row.updated_by = ctx.username
            log_audit(
                session,
                username=ctx.username,
                user_role=ctx.role_code,
                action="CALIBRATE_OIL_PUMP",
                entity_type="SystemSetting",
                entity_id=key,
                old_value=old_v,
                new_value=value,
            )
    session.commit()
    sample = float(req.sample_liters or 10.0)
    return {
        "ok": True,
        "oil_pump_lps": float(req.oil_pump_lps),
        "oil_start_delay_s": int(req.oil_start_delay_s),
        "sample_liters": sample,
        "sample_seconds": seconds_for_liters(sample, float(req.oil_pump_lps)),
        "message_ar": (
            f"تم حفظ المعايرة: {req.oil_pump_lps:.2f} لتر/ثانية — "
            f"{sample:.1f} لتر تستغرق {seconds_for_liters(sample, float(req.oil_pump_lps))} ثانية"
        ),
    }


# ===================================================================================== #
# 2.11.5 — تشخيص حقن الزيت وإصلاحه: «الطلمبة لم تتعرف على الزيت»
# ===================================================================================== #
def _oil_context(session: Session) -> tuple[Any, int | None, float, bool]:
    """أمر التشغيل النشط وإصدار تركيبته — مصدر التشخيص نفسه الذي يستخدمه الإرسال."""
    wo_id = runtime_instance.active_work_order_id
    if not wo_id:
        return None, None, 0.0, False
    wo = session.get(WorkOrder, int(wo_id))
    if wo is None or wo.status in ("COMPLETED", "CANCELLED"):
        return None, None, 0.0, False
    return wo, wo.recipe_version_id, float(wo.batch_size_kg or 0.0), True


@router.get("/oil-dosing/diagnose")
def diagnose_oil_dosing_now(
    _ctx: AuthContext = Depends(require_perm("scada.view")),
    session: Session = Depends(get_db),
):
    """لماذا لا يضخ الخط الزيت؟ إجابة واحدة مرتّبة بالأسباب، لا صمت.

    يفحص السلسلة كاملة: تصنيف سطور التركيبة ← المعايرة ← إرسال الأمر ← مفاتيح
    وحدة التحكم ← حماية الطلمبة. كل فحص يقول سبب فشله **وكيف يُصلح**، وأول فحص
    فاشل يصبح الجملة الواحدة المعروضة على المشغّل.
    """
    from pluto_scada.services.oil_dosing_check import diagnose_oil_dosing

    _wo, ver_id, batch_kg, active = _oil_context(session)
    values = runtime_instance.get_public_state().get("values")
    return diagnose_oil_dosing(
        session,
        values=values,
        recipe_version_id=ver_id,
        batch_size_kg=batch_kg,
        work_order_active=active,
        order_mix_time_s=int(_wo.mix_time_s or 0) if _wo is not None else 0,
        order_oil_delay_s=int(_wo.oil_delay_s or 0) if _wo is not None else None,
    )


class OilFixIn(BaseModel):
    """إصلاح إعدادات الزيت على وحدة التحكم من أمر التشغيل النشط."""

    confirmed_critical: bool = Field(
        default=False,
        description="تأكيد المشغّل أن الكتابة ستغيّر توقيت ضخ الزيت داخل الخلاط",
    )


@router.post("/oil-dosing/apply")
async def apply_oil_dosing_settings(
    req: OilFixIn,
    ctx: AuthContext = Depends(require_perm("scada.control")),
    session: Session = Depends(get_db),
):
    """يكتب مفتاح الزيت ومدة الضخ وتأخيره **من أمر التشغيل** إلى وحدة التحكم.

    المسار مُدقَّق بالكامل: كل وسم يمرّ على ``execute_write`` بقراءة تأكيد، وتصحيح
    ``OIL_DLY_SP`` يُقصّ ليكون أقل من زمن الخلط لأن البرنامج يعلن ``ALM_BAD_SP``
    ويجمّد الخلط إن كان التأخير ≥ زمن الخلط (شبكة 135).

    لماذا لا يُصلح هذا الملف تصنيف الخامات؟ لأن تصنيف الصنف قرار مخزني يُسجَّل في
    بطاقة الصنف، وتغييره من شاشة الخط يخفي السبب بدل معالجته. الدالة تُعيد الخطوة
    الصحيحة صراحةً، والزر المنفصل أدناه يتولاها بصلاحية الأصناف.
    """
    from pluto_scada.services.oil_dosing_check import diagnose_oil_dosing, resolve_oil_write_delay
    from pluto_scada.services.oil_service import seconds_for_liters

    if not req.confirmed_critical:
        raise HTTPException(
            status_code=400,
            detail="تغيير توقيت ضخ الزيت يمسّ دورة الخلط — أكّد العملية قبل الإرسال",
        )

    wo, ver_id, batch_kg, active = _oil_context(session)
    if not active or wo is None or not ver_id:
        raise HTTPException(
            status_code=409,
            detail="لا أمر تشغيل محمّل على الخط — أوامر الزيت تُكتب من أمر التشغيل لا يدوياً",
        )

    state = runtime_instance.get_public_state()
    if state.get("data_quality") != "LIVE":
        raise HTTPException(
            status_code=409,
            detail="قراءة وحدة التحكم غير حيّة الآن — لا تُكتب أوامر الزيت على قراءة قديمة",
        )

    diag = diagnose_oil_dosing(
        session,
        values=state.get("values"),
        recipe_version_id=ver_id,
        batch_size_kg=batch_kg,
        work_order_active=True,
        order_mix_time_s=int(wo.mix_time_s or 0),
        order_oil_delay_s=int(wo.oil_delay_s or 0),
    )
    rec = diag["recipe"]
    if not rec["oil_enabled"]:
        raise HTTPException(
            status_code=409,
            detail=(
                "التركيبة النشطة لا تحتوي زيتاً معروفاً للنظام — الكتابة ستُطفئ الزيت لا تُشغّله. "
                "صحّح تصنيف خامة الزيت في بطاقة الصنف أولاً."
            ),
        )

    mix_sp = int((state.get("values") or {}).get("MIX_TIME_SP") or wo.mix_time_s or 0)
    delay, delay_fixed = resolve_oil_write_delay(stored_delay_s=int(rec["oil_delay_s"]), mix_time_s=mix_sp)
    duration = int(rec["oil_duration_s"])
    if duration <= 0:
        raise HTTPException(
            status_code=409,
            detail="مدة الضخ المحسوبة صفر — عايِر طلمبة الزيت (لتر/ثانية) أولاً",
        )

    writes: list[tuple[str, Any]] = [
        ("OIL_DLY_SP", delay),
        ("OIL_DUR_SP", duration),
        ("CFG_OIL_EN", True),
    ]
    results: list[dict[str, Any]] = []
    for sym, value in writes:
        res = await runtime_instance.execute_write(
            symbol=sym,
            value=value,
            username=ctx.username,
            user_role=ctx.role_code,
            command_token=f"OILFIX-{wo.id}-{sym}-{secrets.token_hex(3)}",
        )
        results.append({"symbol": sym, "value": value, "confirmed": bool(res.get("confirmed", True))})
        if not res.get("confirmed", True):
            raise HTTPException(
                status_code=409,
                detail=f"لم تؤكد وحدة التحكم قيمة {sym} — راجع الاتصال وأعد المحاولة",
            )

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="APPLY_OIL_DOSING_TO_PLC",
        entity_type="WorkOrder",
        entity_id=wo.order_number,
        new_value={
            "oil_liters": rec["oil_liters"],
            "oil_duration_s": duration,
            "oil_delay_s": delay,
            "delay_clamped": delay_fixed,
            "writes": results,
        },
        source="SCADA_OIL_DIAGNOSIS",
    )
    session.commit()

    return {
        "ok": True,
        "writes": results,
        "oil_liters": rec["oil_liters"],
        "oil_duration_s": duration,
        "oil_delay_s": delay,
        "delay_clamped": delay_fixed,
        "message_ar": (
            f"تم تفعيل ضخ الزيت: {rec['oil_liters']:.2f} لتر ≈ {duration} ثانية، "
            f"تبدأ بعد {delay} ثانية من بدء الخلط"
            + (" (قُصّ التأخير ليكون أقل من زمن الخلط)" if delay_fixed else "")
        ),
    }


class OilClassificationFixIn(BaseModel):
    """تصحيح تصنيف خامة في بطاقة الأصناف: «هذه زيت/سائل»."""

    material_ids: list[int] = Field(..., min_length=1, max_length=20)
    confirmed: bool = Field(
        default=False,
        description="تأكيد أن هذه الخامات سوائل تُضخ بطلمبة ولا تُوزن على الميزان",
    )


@router.post("/oil-dosing/classify")
def classify_oil_materials(
    req: OilClassificationFixIn,
    ctx: AuthContext = Depends(require_perm("inventory.manage")),
    session: Session = Depends(get_db),
):
    """يعلّم الخامات المحددة كـ«زيت/سائل» — الإصلاح الجذري لسبب «لم تتعرف على الزيت».

    هذا هو الفحص الذي كان غائباً: خامة اسمها «زيت» وبطاقتها ليست سائلاً. النظام يوزنها
    على الميزان أو ينتظرها كإضافة يدوية، ووحدة التحكم لا ترى زيتاً إطلاقاً. التصحيح
    هنا يُسجَّل في سجل التدقيق ويُعيد الإصدار الجديد للتركيبة عند الحفظ التالي.
    """
    from pluto_scada.db.models import Material

    if not req.confirmed:
        raise HTTPException(
            status_code=400,
            detail="تعليم خامة كسائل يغيّر مسار جرعاتها بالكامل — أكّد التصنيف قبل الحفظ",
        )

    changed: list[dict[str, Any]] = []
    for mid in req.material_ids:
        mat = session.get(Material, int(mid))
        if mat is None:
            continue
        if bool(mat.is_oil_liquid):
            continue
        mat.is_oil_liquid = True
        # السائل يُضخ بطلمبة ولا يُوزن: إزالة وسم الإضافة اليدوية الدقيقة إن كان مرفوعاً
        if bool(getattr(mat, "is_manual_micro", False)):
            mat.is_manual_micro = False
        changed.append({"id": mat.id, "code": mat.code, "name": mat.name})
        log_audit(
            session,
            username=ctx.username,
            user_role=ctx.role_code,
            action="CLASSIFY_MATERIAL_AS_OIL",
            entity_type="Material",
            entity_id=mat.code,
            old_value={"is_oil_liquid": False},
            new_value={"is_oil_liquid": True},
        )
    session.commit()

    return {
        "ok": True,
        "changed": changed,
        "message_ar": (
            f"تم تعليم {len(changed)} خامة كـ«زيت/سائل». "
            "احفظ إصداراً جديداً للتركيبة (أو أرسل أمر التشغيل من جديد) ليتحوّل سطرها إلى «مضخة زيت» "
            "وتُكتب أوامر الضخ في وحدة التحكم."
            if changed
            else "لم يتغيّر شيء — الخامات المحددة معلَّمة كسوائل بالفعل."
        ),
    }


@router.get("/batch-weight")
def get_approved_batch_weight(
    _ctx: AuthContext = Depends(require_perm("scada.view")),
    session: Session = Depends(get_db),
):
    """
    آخر وزن باتشة اعتمده المشغّل من شاشة الخط.

    يُعرض الرقم المعتمد واسم من اعتمده ووقته — ولا يُختلق رقم بديل عند غيابه.
    """
    row = _batch_weight_row(session)
    value: float | None = None
    if row and (row.value or "").strip():
        try:
            value = float(row.value)
        except ValueError:
            value = None
    return {
        "weight_kg": value,
        "updated_by": row.updated_by if row else None,
        "updated_at": row.updated_at.strftime("%Y-%m-%d %H:%M:%S") if row and row.updated_at else None,
        "min_kg": 5.0,
        "max_kg": 2000.0,
    }


@router.post("/batch-weight")
async def approve_batch_weight(
    req: BatchWeightRequest,
    ctx: AuthContext = Depends(require_perm("scada.control")),
    session: Session = Depends(get_db),
):
    """
    اعتماد الوزن المطلوب للباتشة بواسطة المشغّل.

    يُكتب مباشرة في سجل الوزن المستهدف داخل وحدة التحكم (WEIGHT_SP) بعد التحقق من الحدود
    الهندسية، ثم يُسجَّل الاعتماد بالاسم والوقت في سجل المراجعة وسجل الأحداث.
    اختيار التركيبة نفسها يبقى لصلاحية أعلى — المشغّل يعتمد الوزن فقط.
    """
    try:
        res = await runtime_instance.execute_write(
            symbol="WEIGHT_SP",
            value=float(req.weight_kg),
            username=ctx.username,
            user_role=ctx.role_code,
            command_token=f"WEIGHT_SP-{int(time.time() * 1000)}",
        )
    except (PermissionError, ValueError, RuntimeError, ConnectionError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    row = _batch_weight_row(session)
    if row is None:
        row = SystemSetting(
            key="approved_batch_weight_kg",
            value=f"{float(req.weight_kg):.2f}",
            value_type="FLOAT",
            description_ar="الوزن المطلوب للباتشة الذي اعتمده المشغّل من شاشة الخط الحية",
            updated_by=ctx.username,
        )
        session.add(row)
    else:
        row.value = f"{float(req.weight_kg):.2f}"
        row.updated_by = ctx.username

    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="APPROVE_BATCH_WEIGHT",
        entity_type="PLCTag",
        entity_id="WEIGHT_SP",
        new_value={"weight_kg": float(req.weight_kg)},
    )
    session.add(
        EventHistory(
            event_code="BATCH_WEIGHT_APPROVED",
            event_category="PRODUCTION",
            message_ar=f"اعتمد المشغّل {ctx.username} وزن الباتشة المطلوب: {float(req.weight_kg):.1f} كجم",
            source=ctx.username,
            severity="INFO",
            is_simulated=False,
        )
    )
    session.commit()

    return {
        "ok": True,
        "weight_kg": float(req.weight_kg),
        "written_engineering": res.get("written_engineering"),
        "message_ar": f"تم اعتماد وزن الباتشة {float(req.weight_kg):.1f} كجم وتسجيله باسم {ctx.username}",
    }


@router.get("/tags")
def list_tag_mappings(
    area: Optional[str] = None,
    access_mode: Optional[str] = None,
    ctx: AuthContext = Depends(require_perm("plc.configure")),
    session: Session = Depends(get_db),
):
    q = select(PLCTagMapping).order_by(PLCTagMapping.id)
    if area:
        q = q.where(PLCTagMapping.area == area.upper())
    if access_mode:
        q = q.where(PLCTagMapping.access_mode == access_mode.upper())
    tags = session.scalars(q).all()
    live_vals = runtime_instance.get_public_state().get("values", {})
    return [
        {
            "id": t.id,
            "symbol": t.symbol,
            "plc_address": t.plc_address,
            "area": t.area,
            "data_type": t.data_type,
            "modbus_function": t.modbus_function,
            "modbus_address": t.modbus_address,
            "register_count": t.register_count,
            "scale_factor": t.scale_factor,
            "unit": t.unit,
            "access_mode": t.access_mode,
            "category": t.category,
            "is_critical_command": t.is_critical_command,
            "description_ar": t.description_ar,
            "current_value": live_vals.get(t.symbol),
        }
        for t in tags
    ]


@router.get("/comm-diagnostics")
def get_comm_diagnostics(_ctx: AuthContext = Depends(require_perm("scada.view"))):
    """Live link health for the whole workstation (operator readable)."""
    return runtime_instance.driver.get_comm_diagnostics()


@router.get("/comm-errors")
def get_comm_error_log(_ctx: AuthContext = Depends(require_perm("scada.view"))):
    return list(runtime_instance.driver.metrics.error_log)


@router.post("/comm-errors/clear")
def clear_comm_error_log(ctx: AuthContext = Depends(require_perm("plc.configure"))):
    cleared = runtime_instance.driver.clear_error_log()
    return {"ok": True, "cleared": cleared, "message_ar": "تم تفريغ سجل أخطاء الاتصال التشخيصي"}

@router.get("/operator-settings")
def get_operator_settings(_ctx: AuthContext = Depends(require_perm("scada.view"))):
    """كتالوج الإعدادات المتقدمة لشاشة الخط — مصدر واحد مطابق لشاشة الـ HMI.

    الواجهة ترسم المجموعات كما هي (مفتاح/رقم/زر/عرض/حساس)، والقيم الحية تأتي من
    حالة الـ PLC المنشورة. لا تُكشف أي عناوين Modbus هنا.
    """
    from pluto_scada.plc import operator_settings

    return operator_settings.catalog()


@router.get("/line-context")
def get_line_context(
    _ctx: AuthContext = Depends(require_perm("scada.view")),
    session: Session = Depends(get_db),
):
    """سياق أمر التشغيل النشط لشاشة الخط — مصدر كل قراءة تُعرض فوق المعدات.

    قراءة فقط: لا نستدعي ``work_order_sheet`` (فهي تُطبّق مزامنة جرعات وتكتب في قاعدة
    البيانات) لأن هذه النقطة تُقرأ كل ٨ ثوانٍ من كل شاشة. نقرأ أمر التشغيل وتركيبته
    كما هما، ونفس أرقام ورقة الأمر (وزن الباتشة، وزن الميزان للخامات، الباتشات، الزيت).
    """
    from sqlalchemy import select as _select

    from pluto_scada.db.models import ProductionBatch, WorkOrder
    from pluto_scada.services.recipe_service import recipe_breakdown

    empty = {"active": False, "order_number": None}
    wo_id = runtime_instance.active_work_order_id
    if not wo_id:
        return empty

    wo = session.get(WorkOrder, wo_id)
    if wo is None or wo.status in {"COMPLETED", "CANCELLED"}:
        return empty

    breakdown: dict[str, Any] | None = None
    if wo.recipe_id:
        try:
            version_no = wo.recipe_version.version_no if wo.recipe_version else None
            breakdown = recipe_breakdown(session, wo.recipe_id, version_no)
        except ValueError:
            breakdown = None
    breakdown = breakdown or {}

    def _rows(key: str) -> list[dict[str, Any]]:
        return [
            {
                "code": r.get("material_code") or "",
                "name": r.get("material_name") or "",
                "kg_per_batch": float(r.get("kg_per_batch") or 0.0),
                "percentage": float(r.get("percentage") or 0.0),
            }
            for r in (breakdown.get(key) or [])
        ]

    batch = session.scalar(
        _select(ProductionBatch)
        .where(
            ProductionBatch.work_order_id == wo.id,
            ProductionBatch.status.in_(("WEIGHING", "MIXING")),
            ProductionBatch.is_simulated.is_(False),
        )
        .order_by(ProductionBatch.id.desc())
    )

    return {
        "active": True,
        "status": wo.status,
        "order_number": wo.order_number,
        "customer_name": wo.customer.name if wo.customer else None,
        "recipe_code": wo.recipe.code if wo.recipe else None,
        "recipe_name": wo.recipe.name if wo.recipe else None,
        "batch_size_kg": wo.batch_size_kg,
        # وزن الميزان = خامات الصوامع فقط (هو ما يُكتب في WEIGHT_SP) — لا يُخلط بوزن الباتشة
        "raw_weight_kg": wo.raw_weight_kg,
        "manual_add_kg": wo.manual_add_kg,
        "planned_batches": wo.planned_batches,
        "completed_batches": wo.completed_batches,
        "total_required_kg": wo.total_required_kg,
        "actual_produced_kg": wo.actual_produced_kg,
        "oil_enabled": wo.oil_enabled,
        "oil_liters": wo.oil_liters,
        "mix_time_s": wo.mix_time_s,
        "silo_no": wo.silo_no,
        "feed": _rows("base_materials"),
        "manual": _rows("manual_additives"),
        "oil": _rows("oil_materials"),
        "batch_number": batch.batch_number if batch else None,
        "batch_target_kg": batch.target_weight_kg if batch else wo.batch_size_kg,
        "batch_index": (int(wo.completed_batches or 0) + 1)
        if (wo.planned_batches or 0)
        else None,
    }


# ===================================================================================== #
# 2.11.3 — تفريغ الشحنة العالقة في الخلاط ثم تحميل طلبية جديدة
# ===================================================================================== #
class MixerDrainRequest(BaseModel):
    """طلب تفريغ الشحنة العالقة.

    ``hold_s`` هو زمن إبقاء بوابة التفريغ مفتوحة. الحد الأدنى 5 ثوانٍ لأن وحدة
    التحكم تعلن الفراغ (``MAN_CLR_DN``) بعد 3 ثوانٍ متصلة من فتح البوابة في
    الوضع اليدوي (Network 49/50) — ولا يوجد أي طريق آخر لتحرير ``MIX_HAS_BCH``.
    """

    hold_s: float = Field(default=5.0, ge=5.0, le=60.0, description="زمن إبقاء بوابة التفريغ مفتوحة (ثانية)")
    confirmed_physically_checked: bool = Field(
        default=False,
        description="تأكيد المشغّل أنه وقف على الخط ورأى الحلة: لا أحد داخل الخلاط ولا عائق ميكانيكي تحت البوابة",
    )


@router.get("/mixer/stuck-batch")
def get_mixer_stuck_batch(_ctx: AuthContext = Depends(require_perm("scada.view"))):
    """حكم الخلاط الآن: هل توجد شحنة عالقة؟ وما الخطوة التالية الواحدة؟

    تُقرأ كل الأعلام من لقطة الوسوم الحية؛ لا استنتاج ولا افتراض. الشاشة تستخدم
    ``next_step_ar`` لتقول للمشغّل خطوة واحدة بدل قائمة تعليمات طويلة.
    """
    from pluto_scada.services.mixer_drain_service import (
        describe_next_manual_step,
        prepare_blockers,
        read_stuck_batch_state,
    )

    st = read_stuck_batch_state(runtime_instance.get_public_state().get("values"))
    blockers = prepare_blockers(st)
    return {
        **st.to_public(),
        "can_drain": not blockers,
        "blockers_ar": blockers,
        "next_step_ar": describe_next_manual_step(st),
        "hold_s_default": 5.0,
    }


@router.get("/mixer/drain-plan")
def get_mixer_drain_plan(_ctx: AuthContext = Depends(require_perm("scada.view"))):
    """شرح المسار الكامل (لا كتابة): خطوات التفريغ الست كما ستُعرض للمشغّل."""
    from pluto_scada.services.mixer_drain_service import DRAIN_HOLD_MIN_S, DRAIN_STEPS_AR

    return {
        "steps": DRAIN_STEPS_AR,
        "hold_min_s": DRAIN_HOLD_MIN_S,
        "note_ar": (
            "الطلبّية القديمة لا تُستأنف: الشحنة العالقة تُفرَّغ كمنتج نهائي بوسم «تفريغ يدوي»، "
            "ثم تُغلق الطلبية القديمة، ثم تُحمَّل طلبية جديدة من الصفر."
        ),
    }


@router.post("/mixer/drain")
async def drain_stuck_mixer(
    req: MixerDrainRequest,
    ctx: AuthContext = Depends(require_perm("scada.control")),
    session: Session = Depends(get_db),
):
    """تنفيذ تسلسل التفريغ عبر مسار الأوامر المُدقَّق نفسه (لا كتابة خام على الوسوم).

    التسلسل — بترتيب يمنع سقوط الشحنة على بريمة ساكنة:

    1. تحقق من الإنترلوك: الخط متوقف، الوضع يدوي، والشحنة معلنة فعلاً.
    2. تشغيل ساقية المنتج النهائي (``SW_SAQ_FIN``) — الإنترلوك اليدوي يشترطها قبل البريمة.
    3. تشغيل بريمة التفريغ (``SW_SC_MIX``).
    4. فتح بوابة تفريغ الخلاط (``SW_GATE_MIX``).
    5. **الإبقاء مفتوحة** حتى يعلن البرنامج الفراغ (T37 → ``MAN_CLR_DN`` → تحرير الذاكرة).
    6. إغلاق البوابة وإيقاف البريمة والساقية.

    لا يُكتب أي بت ذاكرة مباشرة: ``MIX_HAS_BCH`` يُحرَّر بواسطة وحدة التحكم نفسها
    بعد أن ترى بوابة مفتوحة فعلياً — وهذا هو الفرق بين تفريغ حقيقي ومسح كاذب.
    """
    from pluto_scada.services.mixer_drain_service import read_stuck_batch_state

    if not req.confirmed_physically_checked:
        raise HTTPException(
            status_code=400,
            detail=(
                "يلزم تأكيد الفحص الميداني قبل فتح بوابة الخلاط: قف على الخط وتأكد أن الخلاط خالٍ من "
                "الأشخاص وأنه لا يوجد عائق ميكانيكي تحت البوابة"
            ),
        )

    state = runtime_instance.get_public_state()
    if state.get("data_quality") != "LIVE":
        # قراءة متقادمة لا تُبنى عليها قرارات ميكانيكية: بدل رسالة «قد تبقى مادة ملتصقة»
        # المضلِّلة، نقول الحقيقة — الاتصال بالوحدة غير حيّ الآن.
        raise HTTPException(
            status_code=409,
            detail=(
                "قراءة وحدة التحكم غير حيّة الآن (البيانات متقادمة أو الاتصال مقطوع) — "
                "لا يمكن تنفيذ تفريغ بلا قراءة مؤكدة. افحص الشبكة ثم أعد المحاولة"
            ),
        )

    values = state.get("values") or {}
    st = read_stuck_batch_state(values)
    if st.sys_run:
        raise HTTPException(
            status_code=400,
            detail="الخط يعمل الآن (SYS_RUN=1) — أوقفه أولاً ثم أعد طلب التفريغ",
        )
    if st.auto_mode:
        raise HTTPException(
            status_code=400,
            detail="مفتاح الوضع على «أوتوماتيكي» — حوّله إلى «يدوي»؛ بوابة التفريغ لا تُفتح يدوياً في الأوتوماتيكي",
        )
    if not st.has_stuck_batch:
        raise HTTPException(
            status_code=400,
            detail="لا توجد شحنة عالقة معلنة في الخلاط — لا شيء لتفريغه (الذاكرة محرَّرة أصلاً)",
        )

    steps: list[dict[str, Any]] = []

    async def _write(symbol: str, value: Any, note_ar: str) -> None:
        res = await runtime_instance.execute_write(
            symbol=symbol,
            value=value,
            username=ctx.username,
            user_role=ctx.role_code,
            command_token=f"STUCK-DRAIN-{ctx.username}-{symbol}",
        )
        steps.append({"symbol": symbol, "value": value, "note_ar": note_ar, "ok": bool(res.get("confirmed", True))})

    await _write("SW_SAQ_FIN", True, "تشغيل ساقية المنتج النهائي لسحب الشحنة")
    await _write("SW_SC_MIX", True, "تشغيل بريمة التفريغ تحت الخلاط")
    # 2.11.6 — الخلاط نفسه: تفريغ حلة ساكنة يترك مادة ملتصقة، ولذلك يبدأ التفريغ
    # بدوران بطيء آمن ثم يتوقف مع بقية المعدات. لا يُشغَّل إن كان دائراً أصلاً.
    mixer_was_started = not st.mixer_running
    if mixer_was_started:
        await _write("SW_MIXER", True, "تشغيل الخلاط لتفريغ الحلة وهي دائرّة")
    await _write("SW_GATE_MIX", True, "فتح بوابة تفريغ الخلاط")

    # الانتظار الحقيقي: نراقب الوسوم حتى تُعلن وحدة التحكم الفراغ، أو ينتهي الزمن.
    #
    # 2.11.6 — «التحرير» ليس نهاية التفريغ الميكانيكي. الشبكة 50 تحرّر `MIX_HAS_BCH`
    # بمجرد أن يرى البرنامج البوابة مفتوحة 3 ثوانٍ (T37)، بينما المنتج قد يظل يخرج
    # بعدها. الخروج الفوري عند أول تحرير كان يغلق البوابة على شحنة لم تكتمل، ويترك
    # `AUX_MAN_MIX` مرفوعاً — أي خلاطاً يدور بعد «انتهاء» التفريغ. لذلك:
    #   • البوابة تبقى مفتوحة الحد الأدنى كاملاً (`hold`) ولو تحرّرت الذاكرة،
    #   • والخلاط يبقى دائراً حتى آخر لحظة من نافذة التفريغ ثم يُطفأ صراحةً.
    hold = float(req.hold_s)
    elapsed = 0.0
    released = False
    while elapsed < hold:
        await asyncio.sleep(0.5)
        elapsed += 0.5
        live = read_stuck_batch_state(runtime_instance.get_public_state().get("values"))
        if live.is_released and not released:
            # نُسجّل لحظة التحرير للمشغّل، ونكمل النافذة كاملة
            released = True

    # 2.11.6 — إغلاق وإيقاف، لا «فتح وتشغيل» مرة أخرى.
    #
    # هذه الأزرار **مبدّلات** في البرنامج لا ملفات مستمرة: الشبكات 100/106/118 تفرّغ
    # `SW_*` فور التقاط الحافة، والشبكات 101–121 تعكس `AUX_MAN_*` عند كل لمسة. لذلك
    # كانت `_write(..., True)` في خطوات الغلق تعني «لمسة أخرى» — أي إعادة فتح
    # البوابة وإعادة تشغيل البريمة والساقية بدل إيقافها. القيمة هنا تُعرض في سجل
    # الخطوات وتعليقها هو الذي يقول للمشغّل ماذا فعلناه فعلاً.
    await _write("SW_GATE_MIX", False, "إغلاق بوابة تفريغ الخلاط بعد اعتماد الفراغ")
    await _write("SW_SC_MIX", False, "إيقاف بريمة التفريغ")
    await _write("SW_SAQ_FIN", False, "إيقاف ساقية المنتج النهائي")
    if mixer_was_started:
        await _write("SW_MIXER", False, "إيقاف الخلاط بعد إتمام التفريغ")

    after = read_stuck_batch_state(runtime_instance.get_public_state().get("values"))

    # سجلّ تشغيلي: التفريغ اليدوي حدث مادي يستحق أثراً — لا يُخفى في سجل التغييرات فقط.
    with db_session() as s:
        log_audit(
            s,
            username=ctx.username,
            user_role=ctx.role_code,
            action="MIXER_STUCK_BATCH_DRAINED",
            entity_type="PLCTag",
            entity_id="MIX_HAS_BCH",
            old_value={"mix_has_bch": st.mix_has_bch, "dump_in_prog": st.dump_in_prog},
            new_value={
                "mix_has_bch": after.mix_has_bch,
                "dump_in_prog": after.dump_in_prog,
                "released": after.is_released,
                "hold_s": hold,
                "moved_kg": values.get("ACT_WEIGHT"),
            },
            source="SCADA_MANUAL_DRAIN",
        )
        s.add(
            EventHistory(
                event_code="MIXER_STUCK_BATCH_DRAINED",
                event_category="COMMAND",
                message_ar=(
                    f"تفريغ الشحنة العالقة من الخلاط يدوياً بواسطة {ctx.username} — "
                    + ("تحرّرت ذاكرة الشحنة وأُعلن الخلاط فارغاً" if after.is_released
                       else "لم تُعلن وحدة التحكم الفراغ بعد — أعد المحاولة بزمن فتح أطول")
                ),
                source=ctx.username,
                severity="INFO" if after.is_released else "WARNING",
                is_simulated=False,
            )
        )

    if not after.is_released:
        raise HTTPException(
            status_code=409,
            detail=(
                "لم تُعلن وحدة التحكم فراغ الخلاط بعد إغلاق البوابة — "
                "أعد المحاولة بزمن فتح أطول، أو افحص ميكانيكياً: قد تبقى مادة ملتصقة بالحلة أو حساس "
                "غلق البوابة لا يؤكد الغلق"
            ),
        )

    return {
        "ok": True,
        "released": after.is_released,
        "mix_has_bch": after.mix_has_bch,
        "dump_in_prog": after.dump_in_prog,
        "mix_is_empty": after.mix_is_empty,
        "steps": steps,
        "next_step_ar": "أغلق الطلبية القديمة ثم حمّل طلبية جديدة — لا تُستأنف الطلبية القديمة",
    }


# ===================================================================================== #
# 2.11.4 — استكمال الدورة من نقطة التوقف (زمن الخلط ثم التفريغ) ثم فصل الخط
# ===================================================================================== #
class CycleResumeRequest(BaseModel):
    """طلب استكمال الشحنة العالقة.

    ``hold_s``: زمن إبقاء بوابة التفريغ مفتوحة بعد آخر ثانية تفريغ. البرنامج يحرّر
    ذاكرة الشحنة بعد 3 ثوانٍ متصلة من الفتح اليدوي (شبكة 49/50)، والحد الأدنى هنا
    5 ثوانٍ حتى لا يُغلق المشغّل البوابة قبل أن يعتمد البرنامج الفراغ.
    """

    hold_s: float = Field(default=5.0, ge=5.0, le=60.0, description="زمن إبقاء بوابة التفريغ مفتوحة (ثانية)")
    confirmed_physically_checked: bool = Field(
        default=False,
        description="تأكيد المشغّل أنه وقف على الخط: لا أحد في الحلة ولا عائق تحت البوابة",
    )


@router.get("/mixer/cycle-state")
def get_mixer_cycle_state(_ctx: AuthContext = Depends(require_perm("scada.view"))):
    """حالة الدورة العالقة: المرحلة والأزمنة المحفوظة والخطوة التالية.

    كل الأرقام تأتي من ``MIX_ELAP_S``/``MIX_REM_S``/``DISCH_*`` المحفوظة في وحدة
    التحكم. هذه الأزمنة تبقى صحيحة بعد الإيقاف أو انقطاع الكهرباء لأن شبكات
    الإيقاف لا تصفّرها.
    """
    from pluto_scada.services.cycle_resume_service import (
        prepare_blockers,
        read_resume_plan,
        resume_steps,
    )

    values = runtime_instance.get_public_state().get("values")
    plan = read_resume_plan(values)
    blockers = prepare_blockers(plan)
    return {
        **plan.to_public(),
        "can_resume": not blockers,
        "blockers_ar": blockers,
        "steps": resume_steps(plan),
        "hold_s_default": 5.0,
    }


@router.post("/mixer/cycle-resume")
async def resume_stuck_cycle(
    req: CycleResumeRequest,
    ctx: AuthContext = Depends(require_perm("scada.control")),
    session: Session = Depends(get_db),
):
    """استكمال الدورة من نقطة التوقف بالضبط، ثم فصل الخط.

    **مرحلة الخلط** (``MIX_ELAP_S < MIX_TIME_SP``):

    1. ساقية المنتج النهائي ← البريمة ← الخلاط (بدون الخلاط لا فراغ ولا تفريغ).
    2. عدّ زمن الخلط المتبقي ثانية بثانية حتى ``MIX_ELAP_S = MIX_TIME_SP``.
    3. فتح بوابة التفريغ وعدّ ``DISCH_TM_SP`` كاملة.
    4. إغلاق البوابة، وإيقاف الخلاط والبريمة والساقية، وفصل ``SYS_RUN``.

    **مرحلة التفريغ** (زمن الخلط منتهٍ والتفريغ ناقص):

    1. تشغيل الخلاط (لا يُفرَّغ ساكناً) + الساقية + البريمة.
    2. فتح البوابة وعدّ زمن التفريغ المتبقي فقط.
    3. إغلاق البوابة وفصل كل شيء.

    في الحالتين: لا تُمسح ذاكرة الشحنة برمجياً — وحدة التحكم وحدها تحرّرها بعد أن
    ترى البوابة مفتوحة مدة كافية. ولا تُستأنف الطلبية القديمة.
    """
    import time as _time

    from pluto_scada.services.cycle_resume_service import (
        PHASE_DISCHARGING,
        PHASE_MIXING,
        cycle_finished_note,
        prepare_blockers,
        read_resume_plan,
    )

    if not req.confirmed_physically_checked:
        raise HTTPException(
            status_code=400,
            detail=(
                "يلزم تأكيد الفحص الميداني قبل تشغيل الخلاط وفتح البوابة: قف على الخط وتأكد أن "
                "الخلاط خالٍ من الأشخاص وأنه لا يوجد عائق ميكانيكي تحت البوابة"
            ),
        )

    state = runtime_instance.get_public_state()
    if state.get("data_quality") != "LIVE":
        raise HTTPException(
            status_code=409,
            detail=(
                "قراءة وحدة التحكم غير حيّة الآن (البيانات متقادمة أو الاتصال مقطوع) — "
                "لا يمكن استكمال بلا قراءة مؤكدة للأزمنة المحفوظة. افحص الشبكة ثم أعد المحاولة"
            ),
        )

    values = state.get("values") or {}
    plan = read_resume_plan(values)
    blockers = prepare_blockers(plan)
    if blockers:
        raise HTTPException(status_code=400, detail=" | ".join(blockers))

    async def _write(symbol: str, value: Any) -> None:
        await runtime_instance.execute_write(
            symbol=symbol,
            value=value,
            username=ctx.username,
            user_role=ctx.role_code,
            command_token=f"CYCLE-RESUME-{ctx.username}-{symbol}",
        )

    async def _live_plan():
        live = runtime_instance.get_public_state().get("values") or {}
        return read_resume_plan(live)

    async def _wait_until(seconds_check, *, limit_s: float, poll_s: float = 0.5) -> bool:
        """انتظار حتى تتحقق دالة القراءة الحيّة أو ينتهي الحد — لا افتراض."""
        spent = 0.0
        while spent < limit_s:
            if await seconds_check():
                return True
            await asyncio.sleep(poll_s)
            spent += poll_s
        return await seconds_check()

    started = _time.monotonic()
    actions: list[str] = []

    # 1) نهاية الخط أولاً ثم البوابة: لا تُسقط شحنة على بريمة ساكنة
    await _write("SW_SAQ_FIN", True)
    actions.append("تشغيل ساقية المنتج النهائي")
    await _write("SW_SC_MIX", True)
    actions.append("تشغيل بريمة التفريغ")
    # 2) الخلاط لازم في الحالتين — لا تفريغ من حلة ساكنة
    if not plan.mixer_running:
        await _write("SW_MIXER", True)
        actions.append("تشغيل الخلاط")

    reached_discharge = False
    # 2.11.6 — الحقيقة التي يجب أن تُقال للمشغّل: `cycle-resume` **لا يستطيع** تحريك
    # عدّادي الخلط والتفريغ. الشبكتان 226 و237 تشرطان `AUTO_MODE ∧ SYS_RUN` و
    # `MIX_STEP = 50/70`، وهذا التسلسل يدوي بالكامل (`SYS_RUN=0`, `MIX_STEP=0`).
    # فالمتغيّران يبقيان على قيمتهما القديمة — وهذا بالضبط ما رآه المشغّل «واقفاً على
    # قيمته القديمة حتى في الاتش إم آي». لذلك نقيس الفرق بين لقطة البداية ولقطة
    # النهاية ونعلنه رقمياً بدل الادّعاء بأننا «أكملنا العدّ».
    counters_before = {
        "mix_elapsed_s": plan.mix_elapsed_s,
        "disch_elapsed_s": plan.disch_elapsed_s,
    }
    if plan.phase == PHASE_MIXING:
        # عدّ ما تبقّى من الخلط. الزمن المرجعي من وحدة التحكم لا من ساعة السيرفر.
        remaining = plan.mix_remaining_s

        async def _mix_done() -> bool:
            live = await _live_plan()
            return bool(live.mix_step >= 70 or live.disch_elapsed_s > 0 or live.gate_open)

        await _wait_until(_mix_done, limit_s=float(remaining) + 30.0)
        # الصياغة تصف الانتظار لا العدّ: البرنامج لا يعدّ في الوضع اليدوي
        actions.append(f"إبقاء الخلاط دائراً {remaining} ثانية (المدة المتبقية من الخلط)")
        reached_discharge = True
    else:
        reached_discharge = True

    if reached_discharge:
        if not plan.gate_open:
            await _write("SW_GATE_MIX", True)
            actions.append("فتح بوابة تفريغ الخلاط")
        remaining_disch = plan.disch_remaining_s if plan.phase == PHASE_DISCHARGING else plan.disch_time_sp
        # البوابة تبقى مفتوحة زمن التفريغ المتبقي + هامش اعتماد الفراغ (T37 = 3 ث)
        hold = max(float(remaining_disch), 1.0) + max(5.0, float(req.hold_s))
        await asyncio.sleep(hold)
        actions.append(f"إبقاء بوابة التفريغ مفتوحة {int(remaining_disch)} ثانية (المدة المتبقية من التفريغ)")

    # 3) إغلاق البوابة وفصل كل شيء — البوابة تُغلق دائماً لأننا فتحناها في هذا التسلسل
    #
    # 2.11.6 — `SW_*` مبدّلات في البرنامج (شبكات 101–121): كل لمسة تعكس `AUX_MAN_*`.
    # فالكتابة هنا بقيمة `True` كانت تفتح البوابة وتشغّل البريمة والساقية من جديد
    # بدل إغلاقها وإيقافها. القيمة `False` تُمرَّر للتبديل الثاني عمداً لأن البرنامج
    # لا يقرأ قيمة الملف بل حافته — والتوثيق في سجل الخطوات هو ما يحكم.
    await _write("SW_GATE_MIX", False)
    actions.append("إغلاق بوابة التفريغ")
    await _write("SW_SC_MIX", False)
    actions.append("إيقاف بريمة التفريغ")
    if (await _live_plan()).mixer_running:
        await _write("SW_MIXER", False)
        actions.append("إيقاف الخلاط")
    await _write("SW_SAQ_FIN", False)
    actions.append("إيقاف ساقية المنتج النهائي")

    after = await _live_plan()
    elapsed_s = int(round(_time.monotonic() - started))
    counters_after = {
        "mix_elapsed_s": after.mix_elapsed_s,
        "disch_elapsed_s": after.disch_elapsed_s,
    }
    # 2.11.6 — قياس العدادين قبل/بعد: هذا هو الفرق الحقيقي الذي يطلبه المشغّل
    counter_delta = {
        k: counters_after[k] - counters_before[k] for k in counters_before
    }
    counters_advanced = any(v != 0 for v in counter_delta.values())
    counters_note_ar = (
        "عدّادا الخلط والتفريغ تحرّكا فعلياً على وحدة التحكم."
        if counters_advanced
        else (
            "عدّادا الخلط والتفريغ لم يتحركا: البرنامج يعدّ فقط في الوضع الأوتوماتيكي "
            "داخل مرحلة الخلط/التفريغ، والاستكمال يدوي. القيمتان المحفوظتان لم تتغيّرا "
            "ولم تُصفَّرا — وهذا مقصود."
        )
    )

    with db_session() as s:
        log_audit(
            s,
            username=ctx.username,
            user_role=ctx.role_code,
            action="STUCK_CYCLE_RESUMED",
            entity_type="PLCTag",
            entity_id="MIX_STEP",
            old_value={
                "phase": plan.phase,
                "mix_elapsed_s": plan.mix_elapsed_s,
                "mix_remaining_s": plan.mix_remaining_s,
                "disch_elapsed_s": plan.disch_elapsed_s,
                "disch_remaining_s": plan.disch_remaining_s,
            },
            new_value={
                "phase_after": after.phase,
                "mix_elapsed_s": after.mix_elapsed_s,
                "disch_elapsed_s": after.disch_elapsed_s,
                "released": not after.has_stuck_batch,
                "duration_s": elapsed_s,
                # 2.11.6 — أثر القياس: هل تحرّك العدّاد فعلاً على وحدة التحكم؟
                "counter_delta": counter_delta,
                "counters_advanced": counters_advanced,
            },
            source="SCADA_CYCLE_RESUME",
        )
        s.add(
            EventHistory(
                event_code="STUCK_CYCLE_RESUMED",
                event_category="COMMAND",
                message_ar=(
                    f"استكمال الدورة العالقة ({plan.phase}) بواسطة {ctx.username} في {elapsed_s} ثانية — "
                    + ("تحرّرت الشحنة وأُعلن الخلاط فارغاً، والخط مفصول" if not after.has_stuck_batch
                       else "لم تُعلن وحدة التحكم الفراغ بعد؛ راجع الفحص الميكانيكي")
                    + " · "
                    + counters_note_ar
                ),
                source=ctx.username,
                severity="INFO" if not after.has_stuck_batch else "WARNING",
                is_simulated=False,
            )
        )

    # 4) إقفال الباتشة في سجل الإنتاج: منتجها خرج فعلاً عبر البوابة، فتركها
    #    `MIXING` كان سيُجمّد عدّاد الباتشات في أمر التشغيل إلى الأبد.
    closed_batch = None
    try:
        from pluto_scada.runtime.historian import BatchHistorian

        with db_session() as s:
            closed_batch = BatchHistorian().close_mixer_batch_manually(
                s,
                values=runtime_instance.get_public_state().get("values") or {},
                reason_ar=(
                    "أُقفلت الباتشة بعد استكمال الدورة العالقة وتفريغها يدوياً "
                    f"(المرحلة: {plan.phase}) — الوزن الفعلي كما قرأه الميزان لحظة الالتقاط"
                ),
            )
            s.commit()
    except Exception as exc:  # لا يُفشل التسلسل الميداني بسبب سجل
        _logger_cycle.warning("cycle-resume: تعذّر إقفال الباتشة في السجل: %s", exc)

    return {
        "ok": True,
        "phase": plan.phase,
        "batch_closed": None if closed_batch is None else closed_batch.batch_number,
        "duration_s": elapsed_s,
        "actions": actions,
        "released": not after.has_stuck_batch,
        "mix_elapsed_s": after.mix_elapsed_s,
        "mix_remaining_s": after.mix_remaining_s,
        "disch_elapsed_s": after.disch_elapsed_s,
        "disch_remaining_s": after.disch_remaining_s,
        "line_stopped": True,
        # 2.11.6 — القياس الصريح لحركة العدّادين (لا ادّعاء بالاستكمال)
        "counters_before": counters_before,
        "counters_after": counters_after,
        "counter_delta": counter_delta,
        "counters_advanced": counters_advanced,
        "counters_note_ar": counters_note_ar,
        "note_ar": cycle_finished_note(plan),
    }


# ===================================================================================== #
# 2.11.6 — استكمال عدّ الزمن من نقطة التوقف (شبكات 384–389 في MAIN_MAIN.ilp)
# ===================================================================================== #
class ResumeCountersRequest(BaseModel):
    """طلب بدء أو إيقاف استكمال عدّ زمن الخلط والتفريغ."""

    enable: bool = Field(description="True = ابدأ الاستكمال، False = أوقفه")
    confirmed_physically_checked: bool = Field(
        default=False,
        description="تأكيد المشغّل أنه وقف على الخط: لا أحد في الحلة ولا عائق تحت البوابة",
    )


def _resume_counter_blockers(values: dict[str, Any]) -> list[str]:
    """أسباب رفض بدء الاستكمال — كل سبب جملة واحدة تُنفَّذ.

    البوابات حقيقية لا تجميلية: العلم لا يعمل في الأوتوماتيكي (البرنامج يشترطه
    ``ANDN AUTO_MODE``)، ولا بلا شحنة معلنة (لا شيء لاستكماله)، ولا مع طوارئ أو
    أوفرلود (الشبكات 384/385 تشترط سلامتها).
    """
    reasons: list[str] = []
    if not values:
        reasons.append("لا توجد قراءة حيّة من وحدة التحكم الآن — لا يمكن بدء استكمال بلا قراءة مؤكدة")
        return reasons
    if values.get("AUTO_MODE"):
        reasons.append("مفتاح الوضع على «أوتوماتيكي» — الاستكمال مخصّص للوضع اليدوي؛ حوّله إلى يدوي أولاً")
    if values.get("SYS_RUN"):
        reasons.append("الخط يعمل (SYS_RUN=1) — الدورة الأوتوماتيكية تعدّ بنفسها؛ أوقف الخط أولاً")
    if not (values.get("MIX_HAS_BCH") or values.get("DUMP_IN_PROG")):
        reasons.append("لا توجد شحنة معلنة في الخلاط — لا شيء لاستكمال عدّه")
    if values.get("FLT_ESTOP"):
        reasons.append("الطوارئ مفعّل — حرّر مفتاح الطوارئ قبل الاستكمال")
    if values.get("ANY_OV_FLT"):
        reasons.append("يوجد عطل أوفرلود قائم — افحص المعدّة واعمل ريسيت قبل الاستكمال")
    return reasons


@router.get("/mixer/resume-counters")
def get_resume_counters_state(_ctx: AuthContext = Depends(require_perm("scada.view"))):
    """حالة استكمال العدّ الآن: هل هو شغّال؟ وأين وقف الزمنان؟ وهل اكتمل أحدهما؟

    كل الأرقام تأتي من ``MIX_ELAP_S``/``DISCH_ELAP_S`` المحفوظة في وحدة التحكم —
    لا حساب ولا تخمين في الساسكادا.
    """
    state = runtime_instance.get_public_state()
    values = state.get("values") or {}
    live = state.get("data_quality") == "LIVE"

    mix_elap = int(values.get("MIX_ELAP_S") or 0)
    mix_sp = int(values.get("MIX_TIME_SP") or 0)
    disch_elap = int(values.get("DISCH_ELAP_S") or 0)
    disch_sp = int(values.get("DISCH_TM_SP") or 0)

    return {
        "live": live,
        "resume_active": bool(values.get("RESUME_CONT")),
        "mix_elapsed_s": mix_elap,
        "mix_time_sp": mix_sp,
        "mix_remaining_s": max(0, mix_sp - mix_elap),
        "mix_done": bool(values.get("RESUME_MIX_DONE")) or (mix_sp > 0 and mix_elap >= mix_sp),
        "disch_elapsed_s": disch_elap,
        "disch_time_sp": disch_sp,
        "disch_remaining_s": max(0, disch_sp - disch_elap),
        "disch_done": bool(values.get("RESUME_DISCH_DONE")) or (disch_sp > 0 and disch_elap >= disch_sp),
        "batch_in_memory": bool(values.get("MIX_HAS_BCH") or values.get("DUMP_IN_PROG")),
        "auto_mode": bool(values.get("AUTO_MODE")),
        "sys_run": bool(values.get("SYS_RUN")),
        "gate_open": bool(values.get("Q_GATE_MIX")),
        "mixer_running": bool(values.get("Q_MIXER")),
        "blockers_ar": _resume_counter_blockers(values) if live else [],
    }


@router.post("/mixer/resume-counters")
async def set_resume_counters(
    req: ResumeCountersRequest,
    ctx: AuthContext = Depends(require_perm("scada.control")),
    session: Session = Depends(get_db),
):
    """تشغيل/إيقاف استكمال عدّ الزمن — عبر مسار الأوامر المُدقَّق نفسه.

    **لماذا هذه النقطة موجودة**

    البرنامج قبل 2.11.6 لا يعدّ إلا داخل دورة أوتوماتيكية سليمة (الشبكتان 226/237
    تشترطان ``AUTO_MODE ∧ SYS_RUN`` و``MIX_STEP``). وبعد أي إيقاف تصفّر الشبكة 137
    خطوات السيكونس، فيتجمّد الزمنان على قيمتهما القديمة حتى في شاشة الاتش إم آي —
    وهو عطل المشغّل بالحرف.

    الشبكات 384–389 الجديدة تعيد العدّ في الوضع اليدوي بشرط علم ``RESUME_CONT``،
    مرتبطاً **بالمخارج الفعلية**: الخلاط دار وبوابته مغلقة ⇒ يتقدّم زمن الخلط؛
    وبوابة التفريغ مفتوحة فوق بريمة وساقية دارتين ⇒ يتقدّم زمن التفريغ.

    **ما تفعله هذه النقطة:** ترفع العلم فقط. لا تشغّل معدّة ولا تفتح بوابة ولا
    تمسح أي ذاكرة — التشغيل الميكانيكي يبقى بيد المشغّل من أزرار الوضع اليدوي.
    """
    values = runtime_instance.get_public_state().get("values") or {}

    if req.enable:
        if not req.confirmed_physically_checked:
            raise HTTPException(
                status_code=400,
                detail=(
                    "يلزم تأكيد الفحص الميداني قبل بدء استكمال العدّ: قف على الخط وتأكد أن الخلاط "
                    "خالٍ من الأشخاص وأنه لا يوجد عائق ميكانيكي تحت البوابة"
                ),
            )
        blockers = _resume_counter_blockers(values)
        if blockers:
            raise HTTPException(status_code=400, detail=" | ".join(blockers))

    result = await runtime_instance.execute_write(
        symbol="RESUME_CONT",
        value=bool(req.enable),
        username=ctx.username,
        user_role=ctx.role_code,
        command_token=f"RESUME-COUNTERS-{ctx.username}",
    )
    if isinstance(result, dict):
        result.pop("plc_address", None)

    after = runtime_instance.get_public_state().get("values") or {}
    log_audit(
        session,
        username=ctx.username,
        user_role=ctx.role_code,
        action="MIXER_RESUME_COUNTERS_ON" if req.enable else "MIXER_RESUME_COUNTERS_OFF",
        entity_type="PLCTag",
        entity_id="RESUME_CONT",
        old_value={
            "mix_elapsed_s": values.get("MIX_ELAP_S"),
            "disch_elapsed_s": values.get("DISCH_ELAP_S"),
        },
        new_value={
            "enable": req.enable,
            "mix_elapsed_s": after.get("MIX_ELAP_S"),
            "disch_elapsed_s": after.get("DISCH_ELAP_S"),
            "physically_checked": req.confirmed_physically_checked,
        },
        source="SCADA_CONTROL",
    )

    return {
        "ok": True,
        "resume_active": bool(req.enable),
        "message_ar": (
            "بدأ استكمال العدّ من نقطة التوقف — شغّل الخلاط وبوابته مغلقة ليكمل زمن الخلط، "
            "أو افتح بوابة التفريغ فوق بريمة وساقية دارتين ليكمل زمن التفريغ"
            if req.enable
            else "أُوقف استكمال العدّ — الأزمنة المحفوظة باقية كما هي ولم تُصفَّر"
        ),
        "mix_elapsed_s": after.get("MIX_ELAP_S"),
        "mix_time_sp": after.get("MIX_TIME_SP"),
        "disch_elapsed_s": after.get("DISCH_ELAP_S"),
        "disch_time_sp": after.get("DISCH_TM_SP"),
        "plc": result,
    }


@router.get('/s7/profile')
async def s7_profile(ctx: AuthContext = Depends(require_perm('plc.configure'))):
    return s7.profile


@router.post('/s7/profile')
async def select_profile(profile: Profile, ctx: AuthContext = Depends(require_perm('plc.configure'))):
    async with s7.lock:
        if s7.closing:
            raise HTTPException(503, 'Runtime unavailable')
        if runtime_instance.active_work_order_id and profile.enabled:
            raise HTTPException(409, 'Finish the active work order first')
        s7.block_modbus = True
        try:
            await runtime_instance.driver.disconnect()
            await s7.run(s7.close, 'controller profile changed')
            await asyncio.to_thread(_persist_s7_profile, profile, ctx.username)
            s7.profile = profile
        finally:
            s7.block_modbus = s7.profile.enabled
        return profile


def _persist_s7_profile(profile: Profile, operator: str):
    with db_session() as db:
        row = db.scalar(select(SystemSetting).where(SystemSetting.key == KEY))
        if row is None:
            row = SystemSetting(key=KEY)
            db.add(row)
        row.value = profile.model_dump_json()
        row.updated_by = operator


@router.post('/s7/status')
async def s7_status(target: Profile, ctx: AuthContext = Depends(require_perm('plc.configure'))):
    if not target.enabled or target != s7.profile:
        raise HTTPException(409, 'Controller changed')
    frame = await _read_s7_display()
    if target != s7.profile:
        raise HTTPException(409, 'Controller changed')
    return frame


@router.post('/s7/pulse', dependencies=[Depends(require_perm('plc.configure'))])
async def s7_pulse(req: Pulse, ctx: AuthContext = Depends(require_perm('scada.control'))):
    raise HTTPException(409, 'نبضات الاختبار غير متاحة')


class ElevatorRequest(BaseModel):
    target: Profile
    action: Literal['read', 'start', 'stop', 'renew'] = 'read'


@router.get('/s7/line-profile')
async def line_profile(ctx: AuthContext = Depends(require_perm('scada.view'))):
    return s7.profile


@router.post('/s7/elevator')
async def elevator(req: ElevatorRequest, ctx: AuthContext = Depends(require_perm('scada.view'))):
    raise HTTPException(410, 'EL101 legacy path disabled')


@router.get('/active-endpoint')
async def active_endpoint(ctx: AuthContext = Depends(require_any_perm('scada.view', 'plc.configure'))):
    # Configuration metadata, not an S7 transaction.
    profile = s7.profile
    params = runtime_instance.driver.params
    return {'siemens': profile.enabled,
            'ip': str(profile.ip) if profile.enabled else params.ip_address,
            'port': profile.port if profile.enabled else params.tcp_port,
            'rack': profile.rack if profile.enabled else None,
            'slot': profile.slot if profile.enabled else None}


async def _read_s7_display():
    if not s7.profile.enabled:
        raise HTTPException(409, 'اختر Siemens S7-1200 من إعدادات الاتصال')
    try:
        frame = await s7.display_line()
        cache = s7.snapshot_cache
        if not cache or cache[1] is not frame or s7.closing:
            raise TimeoutError('STALE')
        return {**frame, 'ageMs': round((time.monotonic() - cache[0]) * 1000)}
    except TimeoutError as exc:
        raise HTTPException(504, 'STALE') from exc
    except Exception as exc:
        raise HTTPException(503, 'تعذرت قراءة مداخل ومخارج الخط') from exc


@router.get('/s7/line-io')
async def line_io(ctx: AuthContext = Depends(require_perm('scada.view'))):
    return await _read_s7_display()


class ReviewSelection(BaseModel):
    code: int = Field(strict=True, ge=1, le=4)
    ip: str
    port: int


@router.post('/s7/review-mode', dependencies=[Depends(require_perm('scada.view'))])
async def review_mode(req: ReviewSelection, ctx: AuthContext = Depends(require_perm('scada.control'))):
    async with s7.lock:
        if not s7.profile.enabled or (req.ip, req.port) != (str(s7.profile.ip), s7.profile.port):
            raise HTTPException(409, 'راجع وحدة التحكم')
        try:
            s7.invalidate_line()
            await s7.run(s7.select_review, req.code)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(503, 'تعذّر اختيار وضع المراقبة') from exc
        return {'ok': True}


class LineTarget(BaseModel):
    ip: str
    port: int
    rack: int = Field(default=0, ge=0, le=7)
    slot: int = Field(default=1, ge=0, le=31)


def line_target_matches(req: LineTarget):
    profile = s7.profile
    return (not s7.closing and profile.enabled and (req.ip, req.port, req.rack, req.slot) ==
            (str(profile.ip), profile.port, profile.rack, profile.slot))


class LineCommand(LineTarget):
    action: Literal['manual', 'auto', 'start', 'charge', 'stop', 'ack', 'mute',
                    'chargePause', 'chargeResume', 'doseMixStart', 'doseMixStop', 'grindStart', 'grindStop']
    epoch: int | None = Field(default=None, strict=True, ge=0)
    sampledAt: int | None = Field(default=None, strict=True, gt=0)
    tank: int | None = Field(default=None, strict=True, ge=1, le=6)
    source: Literal[1, 4] | None = None
    grind: bool | None = Field(default=None, strict=True)
    grind_to_extruder: bool | None = Field(default=None, strict=True)


def _line_operator_authorized(ctx: AuthContext) -> bool:
    """Revalidate the same operator grant the Start request was authenticated with.

    This only governs heartbeat renewal liveness (the PLC watchdog link); it is not
    a control permissive — manual/charge acceptance is decided by the PLC program.
    """
    if not ctx.session_id or int(time.time()) > ctx.expires_at:
        return False
    with db_session() as db:
        if get_session_id(db) != ctx.session_id:
            return False
        user = db.get(User, ctx.user_id)
        return bool(user and user.is_active and user.username == ctx.username and user.role
                    and password_stamp(user.password_version) == ctx.password_version
                    and {'scada.view', 'scada.control'} <= {p.code for p in user.role.permissions})


def _store_s7_event(event_code, source, severity, message):
    with db_session() as db:
        db.add(EventHistory(event_code=event_code, event_category='PLC', source=source,
                            severity=severity, message_ar=message))


async def _record_s7_event(event_code, source, severity, details):
    message = json.dumps(details, ensure_ascii=False)
    try:
        await asyncio.to_thread(_store_s7_event, event_code, source, severity, message)
    except Exception:
        # A reporting failure cannot change or retry the PLC decision.
        _logger_s7.exception('S7 event journal unavailable: %s %s', event_code, message)


UpperTankNumber = Annotated[int, RequestPath(ge=1, le=tks.TANKS)]
TankMaterialNumber = Annotated[int, RequestPath(ge=1, le=10)]


class TankSettingIn(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    material: int
    # Flight weight has ONE source: dose limits (DTS1). Omitting it mirrors the
    # dose-limits value into this TKS1 reference; sending it stays supported.
    default_flight_g: int | None = None

    @model_validator(mode='after')
    def check_setting(self):
        if type(self.material) is not int or self.material not in (0, 1, 4):
            raise ValueError('نوع الخامة غير صالح')
        if self.default_flight_g is not None and not 0 <= self.default_flight_g <= tks.MAX_FLIGHT_G:
            raise ValueError('الوزن الطاير الافتراضي من 0 إلى 100 كجم بدقة جرام')
        return self


class TankSettingsSave(LineTarget):
    model_config = ConfigDict(extra='forbid')
    epoch: int = Field(strict=True, ge=0)
    sampledAt: int = Field(strict=True, gt=0)
    expected: TankSettingIn
    setting: TankSettingIn


@router.get('/s7/upper-tank-settings/{tank}')
async def upper_tank_settings(tank: UpperTankNumber, req: LineTarget = Depends(),
                              ctx: AuthContext = Depends(require_perm('scada.view'))):
    async with s7.command_slot():
        if not line_target_matches(req):
            raise HTTPException(409, 'تغيرت وحدة التحكم')
        if s7.priority_work_waiting:
            raise HTTPException(409, 'الخط يعالج طلبًا ذا أولوية؛ أعد القراءة')
        try:
            setting = await s7.run(s7.read_tank_setting, tank, time.monotonic() + SNAPSHOT_MAX_AGE)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(503, 'تعذرت قراءة إعدادات الخزان؛ تحقق من الاتصال ودعم TKS1') from exc
    return dict(tank=tank, **asdict(setting))


@router.put('/s7/upper-tank-settings/{tank}', dependencies=[Depends(require_perm('scada.view'))])
async def save_upper_tank_settings(tank: UpperTankNumber, req: TankSettingsSave,
                                   ctx: AuthContext = Depends(require_any_perm('plc.configure', 'scada.control'))):
    async with s7.command_slot():
        if not line_target_matches(req):
            raise HTTPException(409, 'تغيرت وحدة التحكم')
        deadline = s7.command_deadline(req.epoch, req.sampledAt)
        if deadline is None or s7.priority_work_waiting:
            raise HTTPException(409, 'انتهت صلاحية قراءة PLC أو يجري الإيقاف؛ أعد القراءة')
        if runtime_instance.active_work_order_id:
            raise HTTPException(409, 'أنهِ أمر التشغيل النشط قبل تعديل إعدادات الخزان')
        monitor = s7.snapshot_cache[1].get('monitor') or {}
        if not monitor.get('lineControl') or monitor.get('armed') is not False or monitor.get('charge'):
            raise HTTPException(409, 'أوقف الخط قبل تعديل إعدادات الخزان')
        try:
            from pluto_scada.services import dose_settings as dose_settings_svc

            with db_session() as db:
                dose_flight_g = min(dose_settings_svc.load(db)[tank - 1]['flight_g'], tks.MAX_FLIGHT_G)
            resolved = tks.TankSetting(req.setting.material,
                                       req.setting.default_flight_g
                                       if req.setting.default_flight_g is not None else dose_flight_g)
            if req.expected.default_flight_g is None:
                current = await s7.run(s7.read_tank_setting, tank, deadline)
                expected = tks.TankSetting(req.expected.material, current.default_flight_g)
            else:
                expected = tks.TankSetting(req.expected.material, req.expected.default_flight_g)
            setting = await s7.run(s7.save_tank_setting, tank, expected, resolved, deadline)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except TimeoutError as exc:
            raise HTTPException(504, 'لم يتأكد حفظ إعداد الخزان؛ أعد القراءة دون إعادة تلقائية') from exc
        except Exception as exc:
            raise HTTPException(503, 'تعذر تأكيد إعداد الخزان؛ تحقق من الاتصال ودعم TKS1 ثم أعد القراءة') from exc
    await _record_s7_event('S7_TANK_SETTINGS', 'TKS1', 'INFO', dict(user=ctx.username, tank=tank,
                           old=asdict(expected), new=asdict(setting)))
    return dict(tank=tank, **asdict(setting))


class UpperTankMaterialIn(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    material_id: int | None = Field(default=None, strict=True, ge=1)


@router.get('/s7/upper-tank-materials', dependencies=[Depends(require_perm('scada.view'))])
async def upper_tank_materials(session: Session = Depends(get_db)):
    from pluto_scada.services import silo_plan

    return silo_plan.upper_tank_materials(session)


@router.put('/s7/upper-tank-materials/{tank}', dependencies=[Depends(require_perm('scada.view'))])
async def save_upper_tank_material(tank: TankMaterialNumber, req: UpperTankMaterialIn,
                                   session: Session = Depends(get_db),
                                   ctx: AuthContext = Depends(require_any_perm('plc.configure', 'scada.control'))):
    from pluto_scada.services import silo_plan

    try:
        row = silo_plan.set_upper_tank_material(session, tank, req.material_id, ctx.username)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    await _record_s7_event('S7_UPPER_TANK_MATERIAL', 'SCADA', 'INFO', dict(user=ctx.username, **row))
    return row


@router.post('/s7/line-command', dependencies=[Depends(require_perm('scada.view'))])
async def line_command(req: LineCommand, ctx: AuthContext = Depends(require_perm('scada.control'))):
    from pluto_scada.plc.line_control import selection

    if req.action == 'charge':
        if req.tank is None or req.source is None or req.grind is None:
            raise HTTPException(422, 'حدد الخزان والمصدر ونوع الخامة')
        try:
            argument = selection(req.tank, req.source, req.grind)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    else:
        if any(value is not None for value in (req.tank, req.source, req.grind)):
            raise HTTPException(422, 'اختيار الخزان والمصدر لأمر الشحن فقط')
        if req.grind_to_extruder is not None and req.action != 'grindStart':
            raise HTTPException(422, 'اختيار وجهة الطحن لأمر بدء الطحن فقط')
        argument = 1 if req.action == 'grindStart' and req.grind_to_extruder else 0  # 0=مكبس · 1=إكسترودر

    resynced_from = None
    async with s7.command_slot(stop=req.action == 'stop'):
        if not line_target_matches(req):
            raise HTTPException(409, 'تغيرت وحدة التحكم')
        try:
            if req.action == 'stop':
                # Invalidate queued starts and disown this lease before touching the PLC.
                s7.revoke_line('operator Stop requested')
                s7.invalidate_line()
                sequence = await s7.run(s7.stop_charge_line)
            else:
                deadline = s7.command_deadline(req.epoch, req.sampledAt)
                if deadline is None or s7.stop_waiters:
                    raise HTTPException(409, 'انتهت صلاحية قراءة PLC')
                monitor = s7.snapshot_cache[1].get('monitor') or {}
                if not monitor.get('lineControl'):
                    raise HTTPException(409, 'يلزم تثبيت مصادر PLC بإصدار CHG1')
                # The PLC program is the control authority: mode/armed/sequence/trip
                # permissives are decided in the PLC supervisor. SCADA is the HMI/data
                # layer — it validates transport freshness above and, for doseMixStart,
                # transfers the calculated order targets before forwarding the request.
                if req.action == 'doseMixStart':
                    from pluto_scada.services import silo_plan

                    with db_session() as db:
                        data = silo_plan.display(db, runtime_instance.active_work_order_id)
                    if not data or data.get('error') or not data.get('remaining') or not data.get('targets'):
                        raise HTTPException(409, (data or {}).get('error') or
                                            'فعّل أمر تشغيل من «اختيار أمر التشغيل» قبل بدء التنسيب والخلط')
                    targets_g = [int(round(float(kg or 0) * 1000)) for kg in data['targets']]
                    await s7.run(s7.write_order, int(data['remaining']), targets_g, deadline)
                    try:
                        # Re-stream saved DTS1 limits/speeds so they survive PLC restarts.
                        from pluto_scada.services import dose_settings as dose_settings_svc
                        with db_session() as settings_db:
                            saved_rows = dose_settings_svc.load(settings_db)
                        await s7.run(s7.write_dose_settings,
                                     [r['medium_g'] for r in saved_rows], [r['slow_g'] for r in saved_rows],
                                     [r['flight_g'] for r in saved_rows], [r['tolerance_g'] for r in saved_rows],
                                     deadline)
                        await s7.run(s7.write_dose_learn_settings,
                                     [r['err_low_g'] for r in saved_rows], [r['err_high_g'] for r in saved_rows],
                                     [r['corr_max_g'] for r in saved_rows], deadline)
                        from pluto_scada.services import process_settings as process_settings_svc
                        with db_session() as process_db:
                            saved_process = process_settings_svc.load(process_db)
                        await s7.run(s7.write_process_settings, saved_process['dump_open_ms'],
                                     saved_process['dump_close_ms'], saved_process['dump_cycles'], deadline)
                    except Exception:
                        pass  # best-effort: PLC bridge site defaults remain in effect
                # Already armed (SCADA restarted, lease lost): re-bind the lease to this
                # operator without writing Start again — the PLC rejects a second Start.
                attached = await s7.run(s7.attach_armed_line, deadline) if req.action == 'start' else None
                try:
                    decision = attached if attached is not None else \
                        await s7.run(s7.line_command, req.action, argument, deadline)
                finally:
                    s7.invalidate_line()
                sequence = decision.sequence
                resynced_from = decision.resynced_from
                if req.action == 'start':
                    s7.grant_line(ctx.username, decision, lambda: _line_operator_authorized(ctx))
                elif req.action in ('manual', 'auto') and decision.mode != (1 if req.action == 'manual' else 2):
                    s7.revoke_line('operator changed mode')
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except TimeoutError as exc:
            message = ('انتهت صلاحية القراءة الحية أثناء إرسال الأمر؛ أعد المحاولة'
                       if str(exc) == 'STALE' else str(exc))
            raise HTTPException(504, message) from exc
        except HTTPException:
            raise
        except Exception as exc:
            if isinstance(exc, ControllerNotRunning):
                s7.revoke_line(str(exc))
            await s7.run(s7.drop_transport)
            message = 'تعذر تأكيد الإيقاف؛ استخدم دائرة الإيقاف الميدانية' if req.action == 'stop' else 'تعذّر الاتصال بوحدة التحكم'
            raise HTTPException(503, message) from exc

    event = dict(user=ctx.username, action=req.action, sequence=sequence,
                 tank=req.tank, source=req.source, grind=req.grind)
    if resynced_from is not None:
        event['resynced_from'] = resynced_from
    await _record_s7_event('S7_LINE', 'CHG1', 'INFO', event)
    return {'ok': True, 'sequence': sequence}


class ManualEquipmentRequest(LineTarget):
    epoch: int = Field(strict=True, ge=0)
    sampledAt: int = Field(strict=True, gt=0)
    request_id: str = Field(pattern=r'^[a-zA-Z0-9_-]{8,80}$')
    speed: int | None = Field(default=None, strict=True, ge=1, le=3)
    output: str = Field(pattern=r'^%Q(?:[2-7]\.[0-7]|8\.[04])$')
    desired: bool = Field(strict=True)


class DoseTankSettingIn(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    tank: int = Field(strict=True, ge=1, le=10)
    medium_g: int = Field(strict=True, ge=0, le=500_000_000)
    slow_g: int = Field(strict=True, ge=0, le=500_000_000)
    flight_g: int = Field(strict=True, ge=0, le=500_000_000)
    tolerance_g: int = Field(strict=True, ge=0, le=500_000_000)
    err_low_g: int = Field(strict=True, ge=-500_000_000, le=500_000_000)
    err_high_g: int = Field(strict=True, ge=-500_000_000, le=500_000_000)
    corr_max_g: int = Field(strict=True, ge=0, le=500_000_000)


class DoseSettingsRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    tanks: list[DoseTankSettingIn] = Field(strict=True, min_length=10, max_length=10)


@router.get('/s7/dose-settings', dependencies=[Depends(require_perm('scada.view'))])
async def dose_settings_list(ctx: AuthContext = Depends(require_perm('scada.view'))):
    from pluto_scada.services import dose_settings as dose_settings_svc

    with db_session() as db:
        return {'tanks': dose_settings_svc.load(db)}


@router.post('/s7/dose-settings', dependencies=[Depends(require_perm('scada.control'))])
async def dose_settings_save(req: DoseSettingsRequest, ctx: AuthContext = Depends(require_perm('scada.control'))):
    """Persist per-tank DTS1 limits/speeds in the SCADA database, then stream to PLC.

    The database copy is the source of truth: even when the PLC write cannot be
    confirmed now (offline/stale program), the settings are re-streamed before
    every automatic dosing start.
    """
    from pluto_scada.services import dose_settings as dose_settings_svc

    try:
        rows = dose_settings_svc.validate([row.model_dump() for row in req.tanks])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with db_session() as db:
        dose_settings_svc.save(db, rows, ctx.username)
        db.commit()
    applied, error = True, None
    try:
        await s7.run(s7.write_dose_settings,
                     [row['medium_g'] for row in rows], [row['slow_g'] for row in rows],
                     [row['flight_g'] for row in rows], [row['tolerance_g'] for row in rows],
                     time.monotonic() + SNAPSHOT_MAX_AGE)
    except Exception as exc:
        applied = False
        error = (str(exc) if isinstance(exc, SequenceRejected)
                 else 'تعذّر الاتصال بوحدة التحكم؛ ستُبثّ الإعدادات المحفوظة عند بدء التنسيب')
    if applied:
        try:
            await s7.run(s7.write_dose_learn_settings,
                         [row['err_low_g'] for row in rows], [row['err_high_g'] for row in rows],
                         [row['corr_max_g'] for row in rows],
                         time.monotonic() + SNAPSHOT_MAX_AGE)
        except Exception as exc:
            applied = False
            error = (str(exc) if isinstance(exc, SequenceRejected)
                     else 'تعذّر الاتصال بوحدة التحكم؛ ستُبثّ الإعدادات المحفوظة عند بدء التنسيب')
    await _record_s7_event('S7_DOSE_SETTINGS', 'DTS1/DTS2', 'INFO' if applied else 'WARNING',
                           dict(user=ctx.username, applied=applied))
    with db_session() as db:
        saved = dose_settings_svc.load(db)
    return {'ok': True, 'applied': applied, 'error': error, 'tanks': saved}


class ProcessSettingsRequest(BaseModel):
    dump_open_ms: int = Field(strict=True)
    dump_close_ms: int = Field(strict=True)
    dump_cycles: int = Field(strict=True)


@router.get('/s7/process-settings', dependencies=[Depends(require_perm('scada.view'))])
async def process_settings_get(ctx: AuthContext = Depends(require_perm('scada.view'))):
    from pluto_scada.services import process_settings as process_settings_svc

    with db_session() as db:
        return {'settings': process_settings_svc.load(db)}


@router.post('/s7/process-settings', dependencies=[Depends(require_perm('scada.control'))])
async def process_settings_save(req: ProcessSettingsRequest, ctx: AuthContext = Depends(require_perm('scada.control'))):
    """Persist mixer dump timings in the SCADA database, then stream PRC1 to PLC."""
    from pluto_scada.services import process_settings as process_settings_svc

    try:
        values = process_settings_svc.validate(req.model_dump())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with db_session() as db:
        process_settings_svc.save(db, values, ctx.username)
        db.commit()
    applied, error = True, None
    try:
        await s7.run(s7.write_process_settings, values['dump_open_ms'], values['dump_close_ms'],
                     values['dump_cycles'], time.monotonic() + SNAPSHOT_MAX_AGE)
    except Exception as exc:
        applied = False
        error = (str(exc) if isinstance(exc, SequenceRejected)
                 else 'تعذّر الاتصال بوحدة التحكم؛ ستُبثّ الإعدادات المحفوظة عند بدء التنسيب')
    await _record_s7_event('S7_PROCESS_SETTINGS', 'PRC1', 'INFO' if applied else 'WARNING',
                           dict(user=ctx.username, applied=applied, **values))
    with db_session() as db:
        saved = process_settings_svc.load(db)
    return {'ok': True, 'applied': applied, 'error': error, 'settings': saved}


@router.post('/s7/weigher-zero', dependencies=[Depends(require_perm('scada.view'))])
async def weigher_zero(req: LineTarget, ctx: AuthContext = Depends(require_perm('scada.control'))):
    """Manual weigher zero: raise the DB3 request bit; the PLC bridge forwards it
    to the BST106 tare only while the dose FB is idle and clears the bit as ack."""
    if not line_target_matches(req):
        raise HTTPException(409, 'تغيرت وحدة التحكم')
    try:
        await s7.run(s7.request_weigher_zero, time.monotonic() + 3)
    except SequenceRejected as exc:
        raise HTTPException(409, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(503, 'تعذّر الاتصال بوحدة التحكم') from exc
    await _record_s7_event('S7_WEIGHER_ZERO', 'PRC1', 'INFO', dict(user=ctx.username))
    return {'ok': True}


@router.post('/s7/order-send', dependencies=[Depends(require_perm('scada.view'))])
async def order_send(req: LineTarget, ctx: AuthContext = Depends(require_perm('scada.control'))):
    """Stream the activated work order (ORD1) to the PLC now, readback-verified."""
    from pluto_scada.services import silo_plan

    if not line_target_matches(req):
        raise HTTPException(409, 'تغيرت وحدة التحكم')
    with db_session() as db:
        data = silo_plan.display(db, runtime_instance.active_work_order_id)
    if not data or data.get('error') or not data.get('remaining') or not data.get('targets'):
        raise HTTPException(409, (data or {}).get('error') or
                            'لا يوجد أمر تشغيل مفعّل — فعّله أولًا من «اختيار أمر التشغيل»')
    targets_g = [int(round(float(kg or 0) * 1000)) for kg in data['targets']]
    try:
        await s7.run(s7.write_order, int(data['remaining']), targets_g,
                     time.monotonic() + SNAPSHOT_MAX_AGE)
    except SequenceRejected as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(503, 'تعذّر الاتصال بوحدة التحكم') from exc
    await _record_s7_event('S7_ORDER_SEND', 'ORD1', 'INFO', dict(user=ctx.username))
    return {'ok': True, 'message_ar': 'تم إرسال أمر التشغيل إلى PLC وتأكيد القراءة العكسية'}


@router.post('/s7/manual-request', dependencies=[Depends(require_perm('scada.view'))])
async def manual_equipment(req: ManualEquipmentRequest, ctx: AuthContext = Depends(require_perm('scada.control'))):
    result = await _dispatch_manual(req, ctx.username)
    details = {k: v for k, v in result.items() if k != 'readback'}
    await _record_s7_event('S7_MANUAL', result['protocol'], 'INFO' if result['ok'] else 'WARNING',
                           dict(details, user=ctx.username))
    return result


async def _dispatch_manual(req: ManualEquipmentRequest, operator: str):
    from pluto_scada.plc.siemens_s7_manager import line_protections
    received = time.monotonic()
    profile = s7.profile
    result = dict(ok=False, accepted=False, state='REJECTED', feedback='FEEDBACK_UNAVAILABLE',
                  output=req.output, desired=req.desired, request_id=req.request_id,
                  output_state=None, previous=None, overload=None, plc_decision=None,
                  protocol='REQ2', ip=req.ip, port=req.port, rack=profile.rack, slot=profile.slot)

    def finish(state, message):
        result.update(state=state, message_ar=message)
        return result

    async with s7.lock:
        if not line_target_matches(req):
            return finish('REJECTED', 'تغيرت وحدة التحكم')
        if req.request_id in s7.recent_requests:
            return finish('REJECTED', 'طلب مكرر')
        deadline = s7.command_deadline(req.epoch, req.sampledAt)
        if deadline is None or s7.stop_waiters:
            return finish('STALE', 'انتهت صلاحية القراءة أو يجري الإيقاف')
        # No SCADA-side order block: the PLC manual handler decides from its own
        # mode/armed/alarm state when it receives the request packet.
        protection = line_protections()
        if req.output not in protection:
            return finish('REJECTED', 'المعدة خارج نطاق التحكم اليدوي')
        trip = protection[req.output]
        result['protocol'] = s7.snapshot_cache[1].get('protocol') or 'REQ2'
        cached = s7.snapshot_cache[1]
        monitor = cached.get('monitor') or {}
        if monitor.get('lineControl'):
            if not monitor['armed'] or req.output == '%Q5.7':
                return finish('REJECTED_SEQUENCE', 'اختَر اليدوي وابدأ التشغيل أولاً؛ استخدم زر الكتم للسرينة')
        image = cached['image']
        result.update(previous=image[req.output], overload=image.get(trip))
        if req.desired and result['overload']:
            return finish('OVERLOAD_INPUT', 'أوفرلود')
        if req.desired and result['protocol']=='QBT2' and any(v for k,v in image.items() if k.startswith('%Q')):
            return finish('REJECTED_SEQUENCE','افصل الخرج الحالي أولاً')
        if time.monotonic() < s7.manual_not_before:
            return finish('REJECTED', 'انتظر نصف ثانية بين طلبات التبديل')
        s7.manual_not_before = time.monotonic() + 0.5
        if len(s7.recent_requests) >= 1024:
            s7.recent_requests.pop(next(iter(s7.recent_requests)))
        s7.recent_requests[req.request_id] = True
        s7.invalidate_line()
        command_epoch = s7.line_epoch
        try:
            seq, code = await s7.run(s7.submit_manual, req.output, req.desired, req.speed, deadline)
            result.update(accepted=True, sequence=seq, plc_decision=code,
                          dispatch_ms=round((s7.packet_sent_at-received)*1000),
                          decision_ms=round((time.monotonic()-s7.packet_sent_at)*1000))
        except TimeoutError as exc:
            return finish('STALE' if str(exc)=='STALE' else 'TIMEOUT', 'لم يتأكد التنفيذ')
        except SequenceRejected as exc:
            return finish('REJECTED_SEQUENCE', str(exc))
        except ValueError as exc:
            return finish('OVERLOAD_INPUT' if 'أوفرلود' in str(exc) else 'REJECTED', str(exc))
        except Exception as exc:
            if isinstance(exc, ControllerNotRunning):
                s7.revoke_line(str(exc))
            await s7.run(s7.drop_transport)
            return finish('DISCONNECTED', 'تعذرت قراءة قرار أو خرج PLC')

    try:
        after = await s7.confirm_output(req.output, req.desired, trip, command_epoch)
    except TimeoutError:
        return finish('TIMEOUT', 'لم يتأكد التنفيذ')
    except Exception:
        return finish('DISCONNECTED', 'تعذرت قراءة قرار أو خرج PLC')
    result['total_ms'] = round((time.monotonic()-received)*1000)
    q = after['image'][req.output]
    result.update(output_state=q, overload=after['image'].get(trip), readback_at=after['sampledAt'])
    if result['overload']:
        return finish('OVERLOAD_INPUT', 'أوفرلود')
    if not after['monitor'] or type(q) is not bool:
        return finish('PLC_ACCEPTED', 'تعذّر تأكيد القراءة الراجعة')
    if (after['monitor']['alarm'] == 1 or after['monitor']['mode'] != 1 or
            (after['monitor'].get('lineControl') and not after['monitor']['armed'])):
        return finish('REJECTED_SEQUENCE', 'تغير الوضع أو الطوارئ أثناء تأكيد الخرج')
    if q != req.desired:
        return finish('PLC_ACCEPTED_NO_Q_CHANGE', 'قُبل الطلب ولم يتأكد تغير الخرج')
    if q and after.get('protocol') == 'QBT2':
        s7.bench_owner = (operator, req.request_id, req.output, s7.line_epoch, time.monotonic())
        result['watchdog'] = True
    result['ok'] = True
    response = finish('OUTPUT_ON' if q else 'OUTPUT_OFF', 'تطابق الخرج فقط؛ لا توجد إشارة دوران مستقلة')
    return {**response, 'readback':after}


class BenchRenewal(BaseModel):
    request_id: str = Field(pattern=r'^[a-zA-Z0-9_-]{8,80}$')


@router.post('/s7/bench-renew', dependencies=[Depends(require_perm('scada.view'))])
async def renew_bench(req: BenchRenewal, ctx: AuthContext = Depends(require_perm('scada.control'))):
    async with s7.lock:
        owner = s7.bench_owner
        if not owner or owner[:2] != (ctx.username, req.request_id):
            raise HTTPException(409, 'لا يوجد طلب اختبار مطابق')
        now = time.monotonic()
        if (not s7.profile.enabled or owner[3] != s7.line_epoch or now-owner[4] >= 3
                or runtime_instance.active_work_order_id or not s7.snapshot_cache
                or now-s7.snapshot_cache[0] >= 1.8):
            s7.bench_owner = None
            raise HTTPException(409, 'انتهت جلسة الاختبار')
        if now-owner[4] < .4:
            raise HTTPException(429, 'نبضة مكررة')
        try:
            await s7.run(s7.renew_bench, owner[2], min(now+1,owner[4]+3))
        except Exception as exc:
            s7.bench_owner = None
            raise HTTPException(409, 'تعذر تجديد الاختبار') from exc
        s7.bench_owner = (*owner[:4], now)
        return {'ok': True}
