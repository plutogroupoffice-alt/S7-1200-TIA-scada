import asyncio
import struct
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import Response
from snap7.type import Area

from pluto_scada.api import auth_routes, plc_routes as api
from pluto_scada.api.deps import get_current_user
from pluto_scada.db.models import Permission, Role, SystemSetting, User
from pluto_scada.plc import siemens_s7_manager as manager
from pluto_scada.runtime import scada_runtime
from pluto_scada.security import create_access_token
from pluto_scada.services.session_service import bump_session_id, get_session_id
from pluto_scada.plc import line_control as chg, tank_settings as tks
from pluto_scada.plc.siemens_s7_manager import Profile, Session
from receiving_scan_harness import Scan
from tools.generate_tia_tag_catalog import CW_OFFSETS
from tools.package_line_control import line_sources
from tools.plc_tag_names import io_symbols


class Controller:
    """Test S7 DB wire protocol against the actual offline SCL scan harness."""
    def __init__(self):
        self.plc = Scan()
        self.reads = []
        self.writes = []
        self.trace = []
        self.online = True
        self.cpu = 'S7CpuStatusRun'
        self.fail_image = self.fail_status = self.fail_pulse = False
        self.ignore_line_requests = False

    def set_param(self, *_args):
        pass

    def disconnect(self):
        pass

    def connect(self, *_args):
        self.check_online()

    def check_online(self):
        if not self.online:
            raise OSError('Test S7 link lost')

    def get_cpu_state(self):
        self.check_online()
        return self.cpu

    def read_area(self, area, db, start, length):
        self.check_online()
        assert db == 0 and area in (Area.PE, Area.PA)
        self.trace.append(('read', area))
        if self.fail_image:
            self.fail_image = False
            raise OSError('One missing process image')
        data = bytearray(length)
        image = self.image()
        letter = 'I' if area == Area.PE else 'Q'
        for address, value in image.items():
            if value and address.startswith('%' + letter):
                offset, bit = map(int, address[2:].split('.'))
                assert 0 <= offset-start < length
                data[offset-start] |= 1 << bit
        return data

    def db_read(self, db, address, length):
        self.check_online()
        self.reads.append((db, address, length))
        assert db == 3
        if self.fail_status and address <= chg.EXT_START < address + length:
            self.fail_status -= 1
            raise OSError('One missing extension')
        cw = self.plc.cw
        base = struct.pack('>HHfIHHHxxIIHHBxHHxx', cw.Signature, cw.Quality, cw.Weight_kg,
                           cw.MonitorProtocol, 0, cw.ReviewMode, cw.EmergencyState,
                           cw.RequestPacket, cw.Decision, cw.StartEvent, cw.StopEvent,
                           int(cw.SessionReady), cw.RequestedTK, cw.RequestedSpeed)
        extension = struct.pack('>II6H', cw.LineRequest, cw.LineDecision, cw.StopRequest, cw.StopAck,
                                cw.Heartbeat, cw.LineFlags, cw.ChargeSelection, cw.ChargeStep)
        settings = tks.WIRE.pack(cw.TankSettingsProtocol.to_bytes(4, 'big'), cw.TankSettingsRequest,
                                 cw.TankSettingsDecision, *cw.TankMaterialView[1:], *cw.DefaultFlightView_g[1:])
        order = struct.pack('>Ihh10i', cw.OrderProtocol, cw.OrderPlannedBatches, cw.OrderDoneBatches,
                            *cw.OrderTarget_g[1:])
        dose_settings = chg.DOSE_SETTINGS_WIRE.pack(
            int(cw.DoseSettingsMagic).to_bytes(4, 'big'), *cw.DoseSetMedium_g[1:], *cw.DoseSetSlow_g[1:],
            *cw.DoseSetFlight_g[1:], *cw.DoseSetTolerance_g[1:])
        dose_learn = chg.DOSE_LEARN_WIRE.pack(
            int(cw.DoseLearnMagic).to_bytes(4, 'big'), *cw.DoseLearnErrLow_g[1:],
            *cw.DoseLearnErrHigh_g[1:], *cw.DoseLearnCorrMax_g[1:])
        process = chg.PROCESS_WIRE.pack(
            int(cw.PrcMagic).to_bytes(4, 'big'), cw.PrcDumpOpenMs, cw.PrcDumpCloseMs, cw.PrcDumpCycles) \
            + bytes([1 if cw.PrcZeroReq else 0])
        padded = (base + extension + settings + order).ljust(chg.DOSE_SETTINGS_START, b'\0')
        return (padded + dose_settings + dose_learn + process)[address:address+length]

    def db_write(self, db, address, data):
        self.check_online()
        assert db == 3
        if self.fail_pulse and address == chg.HEARTBEAT:
            self.fail_pulse = False
            raise OSError('One failed heartbeat')
        self.trace.append(('write', address))
        if address == chg.DOSE_SETTINGS_START:
            applied = chg.decode_dose_settings(bytes(data))
            self.plc.cw.DoseSettingsMagic = int.from_bytes(chg.DOSE_SETTINGS_MAGIC, 'big')
            self.plc.cw.DoseSetMedium_g[1:] = applied['medium_g']
            self.plc.cw.DoseSetSlow_g[1:] = applied['slow_g']
            self.plc.cw.DoseSetFlight_g[1:] = applied['flight_g']
            self.plc.cw.DoseSetTolerance_g[1:] = applied['tolerance_g']
            self.writes.append((address, bytes(data)))
            self.plc.scan(pulse=False)
            return
        if address == chg.DOSE_LEARN_START:
            applied = chg.decode_dose_learn_settings(bytes(data))
            self.plc.cw.DoseLearnMagic = int.from_bytes(chg.DOSE_LEARN_MAGIC, 'big')
            self.plc.cw.DoseLearnErrLow_g[1:] = applied['err_low_g']
            self.plc.cw.DoseLearnErrHigh_g[1:] = applied['err_high_g']
            self.plc.cw.DoseLearnCorrMax_g[1:] = applied['corr_max_g']
            self.writes.append((address, bytes(data)))
            self.plc.scan(pulse=False)
            return
        if address == chg.PROCESS_START:
            magic, opened, closed, cycles = chg.PROCESS_WIRE.unpack(bytes(data))
            assert magic == chg.PROCESS_MAGIC
            self.plc.cw.PrcMagic = int.from_bytes(magic, 'big')
            self.plc.cw.PrcDumpOpenMs, self.plc.cw.PrcDumpCloseMs, self.plc.cw.PrcDumpCycles = \
                opened, closed, cycles
            self.writes.append((address, bytes(data)))
            self.plc.scan(pulse=False)
            return
        if address == chg.PROCESS_ZERO_BYTE:
            self.plc.cw.PrcZeroReq = bool(data[0] & 1)
            self.writes.append((address, bytes(data)))
            self.plc.scan(pulse=False)
            return
        if address == chg.ORDER_START:
            _magic, planned, done, *targets = chg.ORDER_WIRE.unpack(bytes(data))
            self.plc.cw.OrderPlannedBatches, self.plc.cw.OrderDoneBatches = planned, done
            self.plc.cw.OrderTarget_g[1:] = targets
            self.writes.append((address, bytes(data)))
            self.plc.scan(pulse=False)
            return
        name = {20: 'RequestPacket', 40: 'LineRequest', 48: 'StopRequest', 52: 'Heartbeat',
                tks.REQUEST: 'TankSettingsRequest'}[address]
        self.writes.append((address, bytes(data)))
        setattr(self.plc.cw, name, int.from_bytes(data, 'big'))
        if name == 'LineRequest' and self.ignore_line_requests:
            return  # dead supervisor: packet recorded but never decided
        self.plc.scan(pulse=False)

    def image(self, *, deadline=None):
        values = {address: self.plc.tags[address] for address in io_symbols()}
        return {**values, '%I0.0':self.plc.tags['%I0.0']}


@pytest.mark.asyncio
async def test_line_requests_gated_stop_bypasses_stale_and_weight_keeps_reading(monkeypatch, s7_database):
    controller = Controller()
    line = Session()
    line.profile = Profile(enabled=True)
    line.client = controller
    line.read_line = controller.image
    monkeypatch.setattr(api, 's7', line)
    monkeypatch.setattr(api.runtime_instance, 'active_work_order_id', None)
    monkeypatch.setattr(api, '_line_operator_authorized', lambda _ctx: True)
    operator = SimpleNamespace(username='operator')
    target = dict(ip=str(line.profile.ip),port=line.profile.port)
    try:
        async def command(action, **kwargs):
            frame = await line.shared_line(fresh=True)
            req = api.LineCommand(action=action, epoch=frame['epoch'], sampledAt=frame['sampledAt'], **target, **kwargs)
            return await api.line_command(req, operator)

        with pytest.raises(api.HTTPException, match='راجع نمط التشغيل'):
            await command('start')
        await command('ack')
        await command('manual')
        frame = await line.shared_line(fresh=True)
        req = api.ManualEquipmentRequest(output='%Q2.0', desired=True, request_id='request-1',
            epoch=frame['epoch'], sampledAt=frame['sampledAt'], **target)
        assert (await api.manual_equipment(req, operator))['state'] == 'REJECTED_SEQUENCE'
        assert not controller.plc.energized
        await command('start')
        frame = await line.shared_line(fresh=True)
        req = req.model_copy(update={'epoch':frame['epoch'], 'sampledAt':frame['sampledAt']})
        assert (await api.manual_equipment(req, operator))['state'] == 'OUTPUT_ON'
        assert controller.plc.energized == {'SRW_1'}
        await line.maintain_line()
        assert controller.writes[-1][0] == chg.HEARTBEAT

        # Changing mode disarms manual. Starting auto does not select a route.
        await command('auto')
        assert not controller.plc.energized
        await command('start')
        idle = await line.shared_line(fresh=True)
        assert idle['monitor']['armed'] is True and not idle['monitor']['autoReady']
        assert idle['monitor']['charge'] is None and not controller.plc.energized

        # Corn/indomie naming abolished: F1 submits the explicit hopper route
        # (خارجي/داخلي) and the PLC accepts it subject only to trips and route interlocks.
        controller.plc.material.TankMaterial[1] = 1
        writes_before = list(controller.writes)
        with pytest.raises(api.HTTPException, match='الجرش من الهوبر الخارجي فقط'):
            await command('charge', tank=1, source=4, grind=True)
        assert controller.writes == writes_before and not controller.plc.energized

        await command('charge', tank=1, source=1, grind=True)
        assert controller.writes[-1][0] == chg.LINE_REQUEST and controller.writes[-1][1][-2:] == b'\x04\x19'
        assert controller.plc.energized == {'GT_2'}
        controller.plc.scan(2000, pulse=False)
        assert controller.plc.energized == {'GT_2', 'SRW_2'}
        frame = await line.shared_line(fresh=True)
        stale_start = api.LineCommand(action='start',epoch=frame['epoch'],sampledAt=frame['sampledAt'],**target)
        # Stop doesn't depend on frame freshness or even a present cached frame.
        line.snapshot_cache = None
        await api.line_command(api.LineCommand(action='stop', **target), operator)
        assert controller.writes[-1][0] == chg.STOP_REQUEST and not controller.plc.energized
        assert line.line_operator is None
        assert (await line.shared_line(fresh=True))['weightKg'] == 39.62
        with pytest.raises(api.HTTPException, match='انتهت صلاحية'):
            await api.line_command(stale_start,operator)
        writes = list(controller.writes)
        await line.maintain_line()
        assert controller.writes == writes
    finally:
        line.worker.shutdown()
    assert {(3, 0, 38), (3, chg.EXT_START, chg.EXT_SIZE), (3, 24, 4), (3, chg.LINE_DECISION, 4)} <= set(controller.reads)


@pytest.mark.asyncio
async def test_dose_mix_start_transfers_active_work_order(monkeypatch, s7_database):
    from pluto_scada.services import silo_plan

    controller = Controller()
    line = Session()
    line.profile = Profile(enabled=True)
    line.client = controller
    line.read_line = controller.image
    monkeypatch.setattr(api, 's7', line)
    monkeypatch.setattr(api.runtime_instance, 'active_work_order_id', None)
    monkeypatch.setattr(api, '_line_operator_authorized', lambda _ctx: True)
    operator = SimpleNamespace(username='operator')
    target = dict(ip=str(line.profile.ip), port=line.profile.port)
    try:
        async def command(action, **kwargs):
            frame = await line.shared_line(fresh=True)
            req = api.LineCommand(action=action, epoch=frame['epoch'], sampledAt=frame['sampledAt'], **target, **kwargs)
            return await api.line_command(req, operator)

        await command('ack')
        await command('auto')
        await command('start')

        # No active work order on screen: dosing cannot start and nothing is written.
        monkeypatch.setattr(silo_plan, 'display', lambda db, wid, **kw: {})
        with pytest.raises(api.HTTPException, match='فعّل أمر تشغيل'):
            await command('doseMixStart')
        assert all(address != chg.ORDER_START for address, _ in controller.writes)

        # Active order: planned batches + gram targets transfer before the CHG1 start.
        monkeypatch.setattr(api.runtime_instance, 'active_work_order_id', 77)
        monkeypatch.setattr(silo_plan, 'display',
                            lambda db, wid, **kw: {'number': 'WO-77', 'remaining': 2,
                                                   'targets': [100.0, 50.5] + [None] * 8})
        await command('doseMixStart')
        assert controller.plc.cw.OrderPlannedBatches == 2
        assert controller.plc.cw.OrderTarget_g[1] == 100000 and controller.plc.cw.OrderTarget_g[2] == 50500
        assert controller.plc.process_cfg.DoseMixReq is True
        await command('doseMixStop')
        assert controller.plc.process_cfg.DoseMixReq is False

        # PLC-led authority: SCADA no longer blocks Charge/Start by its own order or
        # lease state — requests go to the PLC supervisor, which decides (armed,
        # mode, trips, active charge) in its own program.
        await command('charge', tank=1, source=1, grind=False)
        await command('stop')
        assert line.line_operator is None
        await command('start')
        assert line.line_operator == 'operator'

        # Lease lost while the PLC stayed armed (SCADA restart): any operator's
        # Start re-attaches the HMI heartbeat without a second PLC Start write.
        before = len(controller.writes)
        line.revoke_line('simulated SCADA restart')
        assert line.line_operator is None
        other_frame = await line.shared_line(fresh=True)
        other_start = api.LineCommand(action='start', epoch=other_frame['epoch'], sampledAt=other_frame['sampledAt'], **target)
        await api.line_command(other_start, SimpleNamespace(username='other-operator'))
        assert line.line_operator == 'other-operator'
        assert all(address != chg.LINE_REQUEST for address, _ in controller.writes[before:])
        await command('grindStart')
        assert controller.plc.process_cfg.GrindReq is True
        await command('grindStop')
        assert controller.plc.process_cfg.GrindReq is False
    finally:
        line.worker.shutdown()


@pytest.mark.parametrize('db3_available', [False, True])
def test_no_switch_or_writes_without_cw_signature(db3_available):
    plc = Controller()
    # Even with a complete old block at DB100, never probe or write it. The CW
    # auto-detection may READ-probe DB1..32 for the CW/CHG1 signature, but with
    # no signature anywhere it must not switch DB and must never write.
    old_block = plc.db_read(3, 0, 38) + bytes(2) + plc.db_read(3, chg.EXT_START, chg.EXT_SIZE)

    def read(db, start, size):
        assert db != 100
        if db == 3:
            if not db3_available:
                raise OSError('DB3 not found')
            return bytes(size)  # A different DB, without the CW/CHG1 signature.
        return bytes(size)  # Probe candidate: zeros carry no CW/CHG1 signature.

    line = Session()
    line.profile = Profile(enabled=True)
    client = line.client = MagicMock()
    client.get_cpu_state.return_value = 'S7CpuStatusRun'
    client.db_read.side_effect = read
    line.read_line = plc.image
    assert line.read_snapshot()[1] is None
    assert line.monitor_snapshot()[1:] == (None, None)
    for request in (
        lambda: line.submit_manual('%Q2.0', True),
        lambda: line.line_command('start', 0, time.monotonic() + 2),
        line.stop_charge_line,
        lambda: line.renew_charge_line(time.monotonic() + 2),
    ):
        with pytest.raises(ValueError if db3_available else OSError):
            request()
    assert line.cw_db == 3  # No CW/CHG1 signature found anywhere: never switch.
    assert 100 not in {call.args[0] for call in client.db_read.call_args_list}
    client.db_write.assert_not_called()
    client.write_area.assert_not_called()
    line.worker.shutdown()


def test_source_layout_and_malformed_extension_cannot_enable_control():
    import re
    db = line_sources()['02_DB_LineControlRuntime.db'].split('DATA_BLOCK "DB_SCADA_CW"')[1].split('END_STRUCT')[0]
    fields = re.findall(r'^\s+(\w+) : (?:Array\[1\.\.(\d+)\] of )?(\w+)(?:\s*:=.*?)?;', db, re.M)
    offset = 0
    positions = {}
    addresses = {}
    assert "S7_Optimized_Access := 'FALSE'" in db
    for name, count, dtype in fields:
        if dtype != 'Bool' or count:  # TIA word-aligns Bool array starts (ManCmdPrev -> DBX418.0)

            alignment = 32 if dtype == 'DWord' and name in ('LineRequest','LineDecision') else 16
            offset = (offset + alignment-1)//alignment*alignment
        positions[name] = offset//8
        addresses[name] = (f'DBX{offset//8}.{offset%8}' if dtype == 'Bool' else
                           f'{"DBW" if dtype in ("Word", "Int") else "DBD"}{offset//8}')
        offset += {'Bool':1,'Word':16,'Int':16,'DWord':32,'DInt':32,'Real':32}[dtype] * int(count or 1)
    assert addresses == CW_OFFSETS
    assert positions['Weight_kg'] == 4
    assert positions['LineRequest'] == chg.LINE_REQUEST
    assert positions['LineDecision'] == chg.LINE_DECISION
    assert positions['StopRequest'] == chg.STOP_REQUEST
    assert positions['Heartbeat'] == chg.HEARTBEAT
    assert positions['ChargeStep'] + 2 == chg.EXT_START + chg.EXT_SIZE == tks.START
    assert positions['TankSettingsProtocol'] == tks.START
    assert positions['TankSettingsRequest'] == tks.REQUEST
    assert positions['TankSettingsDecision'] == tks.DECISION
    assert positions['TankMaterialView'] == tks.MATERIAL_VIEW
    assert positions['DefaultFlightView_g'] == tks.FLIGHT_VIEW
    assert positions['OrderProtocol'] == chg.ORDER_START
    assert positions['OrderPlannedBatches'] == chg.ORDER_PLANNED
    assert positions['OrderDoneBatches'] == chg.ORDER_DONE
    assert positions['OrderTarget_g'] == chg.ORDER_TARGETS
    assert positions['DoseProtocol'] == chg.DOSE_START
    assert positions['DoseNetBatch_g'] == chg.DOSE_NET
    assert positions['DoseActual_g'] == chg.DOSE_ACTUAL
    assert positions['DoseError_g'] == chg.DOSE_ERROR
    assert positions['DoseFlight_g'] == chg.DOSE_FLIGHT
    assert positions['DoseLearnedFlight_g'] == chg.DOSE_LEARNED
    assert positions['DoseMedium_g'] == chg.DOSE_MEDIUM
    assert positions['DoseSlow_g'] == chg.DOSE_SLOW
    assert positions['ManProtocol'] == chg.MAN_START
    assert positions['ManCmdSpeed'] == chg.MAN_SPEED
    assert positions['ManCmdOn'] == chg.MAN_BITS
    assert positions['DoseSettingsMagic'] == chg.DOSE_SETTINGS_START
    assert positions['DoseSetMedium_g'] == chg.DOSE_SETTINGS_MEDIUM
    assert positions['DoseSetSlow_g'] == chg.DOSE_SETTINGS_SLOW
    assert positions['DoseSetFlight_g'] == chg.DOSE_SETTINGS_FLIGHT
    assert positions['DoseSetTolerance_g'] == chg.DOSE_SETTINGS_TOLERANCE
    assert positions['DoseLearnMagic'] == chg.DOSE_LEARN_START
    assert positions['DoseLearnErrLow_g'] == chg.DOSE_LEARN_ERR_LOW
    assert positions['DoseLearnErrHigh_g'] == chg.DOSE_LEARN_ERR_HIGH
    assert positions['DoseLearnCorrMax_g'] == chg.DOSE_LEARN_CORR_MAX
    assert positions['PrcMagic'] == chg.PROCESS_START
    assert positions['PrcDumpOpenMs'] == chg.PROCESS_DUMP_OPEN
    assert positions['PrcDumpCloseMs'] == chg.PROCESS_DUMP_CLOSE
    assert positions['PrcDumpCycles'] == chg.PROCESS_DUMP_CYCLES
    assert positions['PrcZeroReq'] == chg.PROCESS_ZERO_BYTE
    assert offset == chg.PROCESS_ZERO_BYTE * 8 + 1
    with pytest.raises(ValueError):
        chg.decode_extension(struct.pack('>II6H',0,0,0,0,0,1,0x49,80))
    assert chg.decode_extension(struct.pack('>II6H',0,0,0,0,0,1,0x11,95))['step'] == 95
    assert chg.decode_extension(struct.pack('>II6H',0,0,0,0,0,9,0x11,95))['processFaulted'] is True
    assert chg.decode_extension(struct.pack('>II6H',0,0,0,0,0,1,0x11,95))['processFaulted'] is False
    with pytest.raises(ValueError):
        chg.decode_extension(struct.pack('>II6H',0,0,0,0,0,17,0x11,95))
    line = Session()
    controller = Controller()
    line.client = controller
    line.read_line = controller.image
    data = controller.db_read(3,0,38)
    controller.db_read = lambda db,address,size: data if address == 0 else bytes(1)
    _, kg, status = line.monitor_snapshot()
    assert kg == 39.62 and status is None


@pytest.fixture
def s7_line(monkeypatch, s7_database):
    controller = Controller()
    line = Session()
    line.profile = Profile(enabled=True)
    line.client = controller
    monkeypatch.setattr('snap7.client.Client', lambda: controller)  # Never open a real connection.
    monkeypatch.setattr(api, 's7', line)
    monkeypatch.setattr(auth_routes, 's7', line)
    monkeypatch.setattr(scada_runtime, 's7', line)
    monkeypatch.setattr(api.runtime_instance, 'active_work_order_id', None)
    # Use the same deterministic clock for the worker deadline and the PLC scan.
    monotonic = lambda: 100 + controller.plc.now / 1000
    monkeypatch.setattr(manager, 'time', SimpleNamespace(monotonic=monotonic,
        time=lambda: 1_800_000_000 + monotonic(), sleep=time.sleep))
    monkeypatch.setattr(api, 'time', SimpleNamespace(monotonic=monotonic, time=time.time))
    with s7_database() as db:
        role = Role(code='operator', name_ar='operator', name_en='operator', permissions=[
            Permission(code=code, name_ar=code, name_en=code) for code in ('scada.view', 'scada.control')])
        user = User(username='operator', full_name='Test operator', password_hash='unused', role=role)
        db.add_all([user, SystemSetting(key=manager.KEY, value=line.profile.model_dump_json())])
        db.flush()
        token = create_access_token(user.id, user.username, role.code, session_id=get_session_id(db))
        operator = get_current_user(authorization=f'Bearer {token}', x_pluto_token=None, pluto_token=None, session=db)
    target = dict(ip=str(line.profile.ip), port=line.profile.port, rack=line.profile.rack, slot=line.profile.slot)

    async def request(action, frame=None):
        if frame is None:
            frame = await api.line_io(operator)
        return await api.line_command(api.LineCommand(action=action, epoch=frame['epoch'],
                                      sampledAt=frame['sampledAt'], **target), operator)

    async def start_manual(*, start=True):
        await request('ack')
        await request('manual')
        if start:
            await request('start')

    async def turn_on(q):
        frame = await api.line_io(operator)
        req = api.ManualEquipmentRequest(output=q, desired=True, request_id=f'manual-{frame["epoch"]}',
                                         epoch=frame['epoch'], sampledAt=frame['sampledAt'], **target)
        assert (await api.manual_equipment(req, operator))['state'] == 'OUTPUT_ON'

    try:
        yield SimpleNamespace(line=line, controller=controller, plc=controller.plc, target=target,
                              operator=operator, request=request, start_manual=start_manual, turn_on=turn_on)
    finally:
        line.worker.shutdown()


@pytest.mark.asyncio
async def test_transient_reads_keep_physical_outputs_then_real_loss_expires_without_replay(s7_line, caplog):
    f = s7_line
    line, plc, controller = f.line, f.plc, f.controller
    caplog.set_level('INFO', logger='pluto.s7')
    await f.start_manual()
    await f.turn_on('%Q2.0')
    await line.maintain_line()
    plc.scan(501, pulse=False)
    await f.turn_on('%Q2.1')
    assert plc.energized == {'SRW_1', 'SAQ_1'}
    live = await api.line_io(f.operator)
    lease = line.line_lease
    stop_token = plc.cw.StopRequest
    writes_before = list(controller.writes)

    # Previously one failed PA/PE read disconnected the client AND discarded the lease.
    plc.scan(1000, pulse=False)
    controller.fail_image = True
    with pytest.raises(api.HTTPException) as missing:
        await api.line_io(f.operator)
    assert missing.value.status_code == 503 and line.client is None
    assert line.line_lease is lease
    req = api.ManualEquipmentRequest(output='%Q2.0', desired=False, request_id='stale-toggle',
                                     epoch=live['epoch'], sampledAt=live['sampledAt'], **f.target)
    assert (await api.manual_equipment(req, f.operator))['state'] == 'STALE'
    with pytest.raises(api.HTTPException, match='انتهت صلاحية'):
        await f.request('start', live)
    assert controller.writes == writes_before

    # Resume renewing with no browser read or heartbeat request. Even one missed
    # heartbeat and a separate partial DB read don't end this permission.
    controller.fail_pulse = True
    await line.maintain_line()
    assert line.line_lease is lease and lease.last_error
    plc.scan(250, pulse=False)
    await line.maintain_line()
    assert line.line_lease is lease and lease.last_error is None
    controller.fail_status = 2  # wide read + fallback head read both miss the extension
    partial = await api.line_io(f.operator)
    assert partial['quality'] == 'PARTIAL' and partial['monitor'] is None
    assert partial['image']['%Q2.0'] is True and partial['image']['%Q2.1'] is True
    with pytest.raises(api.HTTPException, match='انتهت صلاحية'):
        await f.request('mute', partial)
    for _ in range(7):
        plc.scan(1000, pulse=False)
        await line.maintain_line()
        assert plc.energized == {'SRW_1', 'SAQ_1'} and line.line_lease is lease
    assert all(offset == chg.HEARTBEAT for offset, _packet in controller.writes[len(writes_before):])

    # A genuine Runtime/PLC link loss: the unchanged PLC TON cuts actual Q.
    controller.online = False
    plc.scan(1, pulse=False)  # First scan without a new heartbeat starts the TON.
    plc.scan(1000, pulse=False)
    await line.maintain_line()
    writes_before = list(controller.writes)
    plc.scan(3999, pulse=False)
    assert plc.energized == {'SRW_1', 'SAQ_1'} and plc.status.Armed
    plc.scan(1, pulse=False)
    await line.maintain_line()
    assert not plc.energized and not plc.status.Armed and line.line_lease is None
    assert plc.cw.StopRequest == stop_token and plc.cw.EmergencyState == 0
    assert 'no confirmed renewal within PLC watchdog interval' in caplog.text

    controller.online = True
    recovered = await api.line_io(f.operator)
    assert recovered['quality'] == 'LIVE' and not recovered['monitor']['armed']
    assert not recovered['image']['%Q2.0'] and not recovered['image']['%Q2.1']
    await line.maintain_line()
    assert controller.writes == writes_before and not plc.energized


@pytest.mark.asyncio
async def test_freshness_checks_issued_samples_and_stop_checks_cpu_target(s7_line):
    f = s7_line
    await f.start_manual(start=False)
    old = await api.line_io(f.operator)
    f.plc.scan(1801, pulse=False)
    current = await api.line_io(f.operator)
    assert current['epoch'] == old['epoch']
    for invalid in (old, {**current, 'sampledAt': current['sampledAt'] + 1}):
        with pytest.raises(api.HTTPException, match='انتهت صلاحية'):
            await f.request('start', invalid)
    f.plc.scan(300, pulse=False)
    await api.line_io(f.operator)
    # A newer read by another window doesn't invalidate a still-fresh issued frame.
    await f.request('start', current)
    other_slot = {**f.target, 'slot': f.target['slot'] + 1}
    before = list(f.controller.writes)
    with pytest.raises(api.HTTPException, match='تغيرت وحدة التحكم'):
        await api.line_command(api.LineCommand(action='stop', **other_slot), f.operator)
    assert f.controller.writes == before and f.line.line_operator == 'operator'


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['emergency', 'cpu-stop', 'logout', 'permission', 'password', 'session', 'expiry', 'profile'])
async def test_runtime_does_not_resume_ended_permission(s7_line, s7_database, caplog, ending):
    f = s7_line
    caplog.set_level('INFO', logger='pluto.s7')
    await f.start_manual()
    await f.line.maintain_line()
    before = list(f.controller.writes)
    f.plc.scan(1000, pulse=False)
    if ending == 'emergency':
        f.plc.tags['%I0.0'] = False
        f.plc.scan(pulse=False)
    elif ending == 'cpu-stop':
        f.controller.cpu = 'S7CpuStatusStop'
    elif ending == 'logout':
        await auth_routes.logout(Response(), f.operator)
    elif ending == 'expiry':
        f.operator.expires_at = int(time.time()) - 1
    elif ending in ('permission', 'password', 'session'):
        with s7_database() as db:
            user = db.get(User, f.operator.user_id)
            if ending == 'permission':
                user.role.permissions = [p for p in user.role.permissions if p.code != 'scada.control']
            elif ending == 'password':
                user.password_version += 1
            else:
                bump_session_id(db)
    else:
        await api.select_profile(f.line.profile.model_copy(update={'slot': 2}), f.operator)
    await f.line.maintain_line()
    assert f.line.line_lease is None and f.controller.writes == before
    f.plc.tags['%I0.0'] = True
    f.controller.cpu = 'S7CpuStatusRun'
    f.plc.scan(pulse=False)
    await api.line_io(f.operator)
    await f.line.maintain_line()
    assert f.controller.writes == before and 'S7 line renewal ended:' in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('with_stop', [False, True])
async def test_display_coalesces_and_yields_the_transport_to_due_renewal_or_stop(s7_line, with_stop):
    f = s7_line
    await f.start_manual()
    f.controller.trace.clear()

    async def wait_until(predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0)

    async with f.line.lock:
        views = [asyncio.create_task(api.line_io(f.operator)) for _ in range(16)]
        await wait_until(lambda: f.line._display_task is not None)
        # Metadata lookup cannot be held hostage by the file/PLC lock.
        endpoint = await asyncio.wait_for(api.active_endpoint(f.operator), 1)
        assert endpoint['ip'] == str(f.line.profile.ip) and endpoint['port'] == f.line.profile.port
        renewal = asyncio.create_task(f.line.maintain_line())
        await wait_until(lambda: f.line._renewal_waiting)
        if with_stop:
            stopping = asyncio.create_task(api.line_command(api.LineCommand(action='stop', **f.target), f.operator))
            await wait_until(lambda: f.line.stop_waiters)
    await asyncio.gather(renewal, *views, *([stopping] if with_stop else []))
    assert f.controller.trace == [
        ('write', chg.STOP_REQUEST if with_stop else chg.HEARTBEAT), ('read', Area.PE), ('read', Area.PA),
    ]


@pytest.mark.asyncio
async def test_runtime_renews_without_f1_during_slow_event_journal_and_shutdown_disowns_it(s7_line, s7_database, monkeypatch):
    f = s7_line
    rt = scada_runtime.ScadaRuntime()
    monkeypatch.setattr(rt, 'load_config_from_db', lambda: None)
    monkeypatch.setattr(scada_runtime, 'db_session', s7_database)
    await rt.start()
    async def wait_first_heartbeat():
        async with asyncio.timeout(3):
            while not any(offset == chg.HEARTBEAT for offset, _ in f.controller.writes):
                await asyncio.sleep(.01)

    # Block the post-Start journal in its thread, not the S7 worker or event loop.
    real_store = api._store_s7_event
    gate = threading.Event()
    journal_entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    def slow_journal(code, source, severity, message):
        loop.call_soon_threadsafe(journal_entered.set)
        assert gate.wait(5)
        real_store(code, source, severity, message)

    try:
        await f.start_manual(start=False)
        monkeypatch.setattr(api, '_store_s7_event', slow_journal)
        start = asyncio.create_task(f.request('start'))
        await asyncio.wait_for(journal_entered.wait(), 2)
        await wait_first_heartbeat()
        assert f.plc.status.Armed and not start.done()
        gate.set()
        assert (await start)['ok']
    finally:
        gate.set()
        await rt.stop()
    assert f.line.line_lease is None and f.line.client is None
    last = list(f.controller.writes)
    await rt.start()
    try:
        await f.line.maintain_line()
        assert f.controller.writes == last
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_grind_start_destination_argument_reaches_plc(s7_line):
    f = s7_line
    f.plc.process_cfg.AutoProcessEnable = True
    await f.request('ack')
    await f.request('auto')
    await f.request('start')

    async def command(action, **kwargs):
        frame = await api.line_io(f.operator)
        req = api.LineCommand(action=action, epoch=frame['epoch'], sampledAt=frame['sampledAt'], **f.target, **kwargs)
        return await api.line_command(req, f.operator)

    # Destination selection belongs to grindStart only; anything else is rejected before any write.
    writes_before = list(f.controller.writes)
    with pytest.raises(api.HTTPException, match='وجهة الطحن') as wrong_action:
        await command('ack', grind_to_extruder=True)
    assert wrong_action.value.status_code == 422
    assert f.controller.writes == writes_before

    await command('grindStart', grind_to_extruder=True)  # إكسترودر: CHG1 action 11, argument 1.
    assert f.controller.writes[-1][0] == chg.LINE_REQUEST and f.controller.writes[-1][1][-2:] == b'\x0b\x01'
    assert f.plc.process_cfg.GrindToExtruder is True
    assert 'SRW_9' not in f.plc.energized
    await command('grindStop')
    assert f.controller.writes[-1][1][-2:] == b'\x0c\x00'

    await command('grindStart')  # Default destination: مكبس, argument 0.
    assert f.controller.writes[-1][1][-2:] == b'\x0b\x00'
    assert f.plc.process_cfg.GrindToExtruder is False
    assert 'SRW_9' in f.plc.energized
    f.plc.stop()

def test_man1_bits_drive_outputs_through_the_site_handler():
    # HMI/SCADA shared maintained bit -> real FC_ManualCommandHandler -> %Q.
    plc = Scan()
    plc.arm(1)
    plc.cw.ManCmdOn[1] = True
    plc.scan()
    assert plc.tags['%Q2.0'] is True and plc.cw.ManCmdPrev[1] is True
    # SCADA packet stop resyncs the shared bit so the HMI button follows.
    plc.cw.RequestPacket = (7 << 16) | (1 << 8) | 2
    plc.scan()
    assert plc.tags['%Q2.0'] is False
    assert plc.cw.ManCmdOn[1] is False and plc.cw.ManCmdPrev[1] is False
    # Dosing screw bit start carries the shared speed word and the single owner.
    plc.cw.ManCmdSpeed = 2
    plc.cw.ManCmdOn[7] = True
    plc.scan()
    assert plc.tags['%Q2.6'] is True and plc.cw.RequestedTK == 1 and plc.cw.RequestedSpeed == 2
    plc.cw.ManCmdOn[7] = False
    plc.scan()
    assert plc.tags['%Q2.6'] is False and plc.cw.RequestedTK == 0


def test_line_command_resyncs_orphaned_pending_packet(monkeypatch):
    """An unanswered packet (older PLC program) must not wedge later commands:
    after the grace window the manager resyncs onto the decision sequence, sends
    the new packet, and the timeout message names the likely cause."""
    import pluto_scada.plc.siemens_s7_manager as mgr
    monkeypatch.setattr(mgr, 'PENDING_GRACE_SECONDS', 0.2)
    monkeypatch.setattr(mgr, 'DECISION_WAIT_SECONDS', 0.4)
    controller = Controller()
    line = Session()
    line.profile = Profile(enabled=True)
    line.client = controller
    line.read_line = controller.image
    try:
        controller.ignore_line_requests = True  # supervisor never decides
        controller.plc.cw.LineDecision = (3 << 16) | 1
        controller.plc.cw.LineRequest = (7 << 16) | (9 << 8)  # orphaned doseMixStart packet
        with pytest.raises(TimeoutError, match='برنامج PLC أقدم'):
            line.line_command('grindStart', 0, time.monotonic() + 5)
        sent = [struct.unpack('>HBB', data)[0] for address, data in controller.writes
                if address == chg.LINE_REQUEST]
        assert sent[-1] == 4  # resynced onto decision sequence + 1, not wedged at 7
    finally:
        line.worker.shutdown()


@pytest.mark.asyncio
async def test_process_settings_persist_and_stream_prc1(s7_line):
    f = s7_line
    # Fresh PLC: PRC1 magic still zero -> the stream initializes it and applies.
    assert f.plc.cw.PrcMagic == 0
    result = await api.process_settings_save(
        api.ProcessSettingsRequest(dump_open_ms=25000, dump_close_ms=12000, dump_cycles=4), f.operator)
    assert result['applied'] is True
    assert result['settings']['dump_cycles'] == 4
    assert f.plc.cw.PrcMagic == int.from_bytes(b'PRC1', 'big')
    assert f.plc.cw.PrcDumpOpenMs == 25000 and f.plc.cw.PrcDumpCloseMs == 12000
    assert f.plc.cw.PrcDumpCycles == 4
    saved = await api.process_settings_get(f.operator)
    assert saved['settings']['dump_open_ms'] == 25000
    # An unsupported PLC (foreign magic) still persists locally without applying.
    f.plc.cw.PrcMagic = 0xDEADBEEF
    result = await api.process_settings_save(
        api.ProcessSettingsRequest(dump_open_ms=30000, dump_close_ms=9000, dump_cycles=2), f.operator)
    assert result['applied'] is False
    assert f.plc.cw.PrcDumpOpenMs == 25000  # untouched: never written to unsupported PLC
    saved = await api.process_settings_get(f.operator)
    assert saved['settings']['dump_open_ms'] == 30000 and saved['settings']['dump_cycles'] == 2
    with pytest.raises(api.HTTPException) as invalid:
        await api.process_settings_save(
            api.ProcessSettingsRequest(dump_open_ms=30000, dump_close_ms=9000, dump_cycles=0), f.operator)
    assert invalid.value.status_code == 422


@pytest.mark.asyncio
async def test_weigher_zero_route_consumed_by_bridge(s7_line):
    f = s7_line
    await f.start_manual()
    result = await api.weigher_zero(api.LineTarget(**f.target), f.operator)
    assert result['ok'] is True
    assert f.plc.cw.PrcZeroReq is False  # consumed and cleared by the bridge as the ack
    assert f.plc.tags['DB_BST106'].ZeroReq is True  # forwarded while the dose FB is idle


@pytest.mark.asyncio
async def test_recovered_emergency_state2_keeps_lease_and_armed(s7_line):
    """Emergency released (state 2): restart without ack; heartbeat lease must survive
    past the PLC 5 s watchdog instead of revoking and dropping every output."""
    f = s7_line
    await f.start_manual()
    f.plc.tags['%I0.0'] = False
    f.plc.scan(pulse=False)
    assert f.plc.cw.EmergencyState == 1 and not f.plc.status.Armed
    f.plc.tags['%I0.0'] = True
    f.plc.scan(pulse=False)
    assert f.plc.cw.EmergencyState == 2
    await f.request('manual')
    await f.request('start')
    for _ in range(10):
        f.plc.scan(1000, pulse=False)
        await f.line.maintain_line()
    assert f.plc.cw.EmergencyState == 2
    assert f.plc.status.Armed and f.line.line_lease is not None


@pytest.mark.asyncio
async def test_order_send_requires_active_order_then_streams_ord1(s7_line, monkeypatch):
    f = s7_line
    from pluto_scada.services import silo_plan
    monkeypatch.setattr(silo_plan, 'display', lambda db, wid, **kw: {})
    with pytest.raises(api.HTTPException) as missing:
        await api.order_send(api.LineTarget(**f.target), f.operator)
    assert missing.value.status_code == 409
    monkeypatch.setattr(silo_plan, 'display',
                        lambda db, wid, **kw: {'remaining': 7, 'targets': [10] * 10})
    f.plc.cw.OrderProtocol = int.from_bytes(chg.ORDER_MAGIC, 'big')
    result = await api.order_send(api.LineTarget(**f.target), f.operator)
    assert result['ok'] is True
    assert f.plc.cw.OrderPlannedBatches == 7 and f.plc.cw.OrderTarget_g[1:] == [10000] * 10
