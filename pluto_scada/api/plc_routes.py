"""Siemens S7-1200 line-control endpoints: profile, IO, tank/dose/process
settings, orders and line commands."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import asdict
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path as RequestPath
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from pluto_scada.api.deps import AuthContext, get_db, require_any_perm, require_perm
from pluto_scada.db.engine import db_session
from pluto_scada.db.models import EventHistory, SystemSetting, User
from pluto_scada.plc import tank_settings as tks
from pluto_scada.plc.siemens_s7_manager import (
    KEY, SNAPSHOT_MAX_AGE, ControllerNotRunning, Profile, Pulse, SequenceRejected, s7,
)
from pluto_scada.runtime.scada_runtime import runtime_instance
from pluto_scada.services.session_service import get_session_id
from pluto_scada.security import password_stamp

router = APIRouter(prefix="/api/plc", tags=["PLC & SCADA Control"])

_logger_s7 = logging.getLogger("pluto.s7")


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
    return {'ip': str(profile.ip), 'port': profile.port, 'rack': profile.rack, 'slot': profile.slot}


async def _read_s7_display():
    if not s7.profile.enabled:
        raise HTTPException(409, 'اختر Siemens S7-1200 من إعدادات الاتصال')
    try:
        frame = await s7.display_line()
        cache = s7.snapshot_cache
        if not cache or s7.closing:
            raise TimeoutError('STALE')
        if cache[1] is not frame:
            # A newer/concurrent sample landed while this request was waking;
            # serve the newest cached frame instead of failing it as STALE.
            frame = cache[1]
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
