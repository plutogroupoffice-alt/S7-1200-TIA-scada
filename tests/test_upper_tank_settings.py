from dataclasses import asdict

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from pluto_scada.plc import line_control as chg, tank_settings as tks
from receiving_scan_harness import Scan
from test_line_receiving_api import s7_line  # Shared DB3 transport and clock fixture.


def send(plc, sequence, tank, material, grams):
    request = sequence << 24 | tank << 21 | material << 18 | grams
    plc.cw.TankSettingsRequest = request
    plc.scan()
    assert plc.cw.TankSettingsDecision & tks.ECHO_MASK == request & tks.ECHO_MASK
    return plc.cw.TankSettingsDecision & 255


@pytest.mark.parametrize('cycle', ['FC_LineControlCycle', 'FC_DoseSim'])
def test_saved_setting_authorizes_only_its_material_and_does_not_start_the_line(cycle):
    plc = Scan(cycle)
    assert plc.cw.TankSettingsProtocol.to_bytes(4, 'big') == tks.MAGIC
    assert send(plc, 1, 3, 4, 1275) == 1
    assert send(plc, 2, 4, 4, 2530) == 1  # Same material allowed in more than one tank.
    assert not plc.energized and not plc.status.Armed and not plc.cw.ChargeSelection
    assert plc.cw.TankMaterialView[1:] == [0, 0, 4, 4, 0, 0]
    assert plc.cw.DefaultFlightView_g[1:] == [0, 0, 1275, 2530, 0, 0]

    plc.arm(2)
    # TKS1 readbacks are projections, never an input to acceptance.
    plc.cw.TankMaterialView[3] = 1
    plc.cw.DefaultFlightView_g[3] = 0
    assert plc.command(4, chg.selection(3, 1, False)) == 8
    assert plc.command(4, chg.selection(3, 4, False)) == 1
    assert plc.energized == {'GT_10'}
    assert send(plc, 3, 3, 1, 100) == 2
    assert plc.cw.TankMaterialView[3] == 4 and plc.cw.DefaultFlightView_g[3] == 1275
    plc.stop()
    assert not plc.energized
    assert send(plc, 4, 3, 0, 0) == 1
    assert plc.cw.TankMaterialView[3] == plc.cw.DefaultFlightView_g[3] == 0
    assert plc.command(3) == 1
    assert plc.command(4, chg.selection(3, 4, False)) == 8


@pytest.mark.parametrize(('tank', 'material', 'grams'), [(0, 1, 5), (7, 1, 5), (2, 2, 5), (2, 0, 1), (2, 1, 100001)])
def test_invalid_configuration_packet_leaves_all_rows_unchanged(tank, material, grams):
    plc = Scan()
    assert send(plc, 1, tank, material, grams) == 3
    assert plc.cw.TankMaterialView[1:] == plc.cw.DefaultFlightView_g[1:] == [0]*6
    assert not plc.energized


def test_start_stop_and_initialization_do_not_apply_queued_settings():
    plc = Scan()
    assert send(plc, 1, 1, 1, 1250) == 1
    plc.cw.TankSettingsRequest = tks.packet(1, 1, tks.TankSetting(4, 2250))
    plc.scan()  # Duplicate sequence, even though the payload differs.
    assert plc.cw.TankMaterialView[1] == 1 and plc.cw.DefaultFlightView_g[1] == 1250
    plc.cw.TankSettingsRequest = tks.packet(2, 1, tks.TankSetting(4, 8000))
    plc.cw.StopRequest = 1
    plc.scan()
    assert plc.cw.TankSettingsDecision & 255 == 2 and plc.cw.StopAck == 1
    assert plc.cw.TankMaterialView[1] == 1 and plc.cw.DefaultFlightView_g[1] == 1250

    plc.command(5)
    plc.command(2)
    plc.cw.TankSettingsRequest = tks.packet(3, 1, tks.TankSetting(4, 9000))
    assert plc.command(3) == 1
    assert plc.cw.TankSettingsDecision & 255 == 2 and not plc.energized
    plc.cw.TankSettingsRequest = tks.packet(4, 1, tks.TankSetting(4, 7000))
    plc.cw.SessionReady = False
    plc.scan()  # Session initialization consumes instead of executing a stale mailbox.
    assert plc.cw.TankSettingsDecision & 255 == 5
    assert plc.cw.TankMaterialView[1] == 1 and plc.cw.DefaultFlightView_g[1] == 1250
    plc.scan()
    assert not plc.energized and plc.cw.DefaultFlightView_g[1] == 1250


@pytest.mark.asyncio
async def test_tank_settings_http_validates_permissions_target_snapshot_and_readback(s7_line, monkeypatch):
    from types import SimpleNamespace
    from pluto_scada.api import plc_routes as api
    from pluto_scada.api.deps import get_current_user

    f = s7_line
    # Only authorization is supplied here; requests exercise FastAPI validation and DB3 transport.
    app = FastAPI()
    app.include_router(api.router)
    permissions = {'scada.view'}
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        username='settings-admin', permissions=permissions, role_name_ar='Test role')
    url = '/api/plc/s7/upper-tank-settings/1'
    empty = asdict(tks.TankSetting(0, 0))
    desired = asdict(tks.TankSetting(1, 1275))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver') as client:
        read = await client.get(url, params=f.target)
        assert read.json() == dict(tank=1, **empty)
        frame = await api.line_io(f.operator)
        save = dict(f.target, epoch=frame['epoch'], sampledAt=frame['sampledAt'], expected=empty, setting=desired)
        assert (await client.put(url, json=save)).status_code == 403
        permissions.add('plc.configure')

        for rejected, status in [
            ({**save, 'slot': 2}, 409),
            ({**save, 'sampledAt': 1}, 409),
            ({**save, 'setting': {'material': 1, 'default_flight_g': 100001}}, 422),
            ({**save, 'setting': {'material': 0, 'default_flight_g': 1}}, 422),
            ({**save, 'setting': {'material': True, 'default_flight_g': 0}}, 422),
        ]:
            assert (await client.put(url, json=rejected)).status_code == status
        assert (await client.put(url.replace('/1', '/7'), json=save)).status_code == 422
        assert f.controller.writes == []
        monkeypatch.setattr(api.runtime_instance, 'active_work_order_id', 1)
        assert (await client.put(url, json=save)).status_code == 409
        monkeypatch.setattr(api.runtime_instance, 'active_work_order_id', None)

        # Missing optional extension (old PLC) leaves CHG1 motion protocol unchanged.
        db_read = f.controller.db_read
        monkeypatch.setattr(f.controller, 'db_read', lambda db, address, size:
                            b'' if address == tks.START else db_read(db, address, size))
        assert (await client.put(url, json=save)).status_code == 409
        assert f.controller.writes == []
        monkeypatch.setattr(f.controller, 'db_read', db_read)
        changed = await client.put(url, json=save)
        assert changed.status_code == 200 and changed.json() == dict(tank=1, **desired)
        assert f.controller.writes == [(tks.REQUEST, tks.packet(1, 1, tks.TankSetting(1, 1275)).to_bytes(4, 'big'))]
        assert not f.plc.energized and not f.plc.status.Armed
        assert (await client.get(url, params=f.target)).json() == dict(tank=1, **desired)
        assert (await client.put(url, json=save)).status_code == 409  # Another window's older baseline.
        assert len(f.controller.writes) == 1

        # F2's learning-review route does not participate in this transaction.
        assert {(3, tks.START, tks.WIRE.size)} <= set(f.controller.reads)
        await f.start_manual()
        latest = await api.line_io(f.operator)
        save.update(epoch=latest['epoch'], sampledAt=latest['sampledAt'], expected=desired, setting=empty)
        writes = list(f.controller.writes)
        assert (await client.put(url, json=save)).status_code == 409
        assert f.controller.writes == writes and f.plc.cw.DefaultFlightView_g[1] == 1275


@pytest.mark.asyncio
async def test_operator_with_line_control_can_save_upper_tank_material(s7_line):
    from types import SimpleNamespace

    from pluto_scada.api import plc_routes as api
    from pluto_scada.api.deps import get_current_user

    f = s7_line
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        username='operator', permissions={'scada.view', 'scada.control'}, role_name_ar='المشغل')
    url = '/api/plc/s7/upper-tank-settings/2'
    empty = asdict(tks.TankSetting(0, 0))
    desired = asdict(tks.TankSetting(1, 1275))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver') as client:
        frame = await api.line_io(f.operator)
        save = dict(f.target, epoch=frame['epoch'], sampledAt=frame['sampledAt'], expected=empty, setting=desired)
        changed = await client.put(url, json=save)
        assert changed.status_code == 200 and changed.json() == dict(tank=2, **desired)
        assert (await client.get(url, params=f.target)).json() == dict(tank=2, **desired)
    assert f.plc.cw.TankMaterialView[2] == 1 and f.plc.cw.DefaultFlightView_g[2] == 1275
    assert not f.plc.energized and not f.plc.status.Armed


@pytest.mark.asyncio
@pytest.mark.parametrize('mismatch', ['decision', 'readback', 'request'])
async def test_settings_needs_matching_transaction_and_readback_and_does_not_retry(s7_line, monkeypatch, mismatch):
    from pluto_scada.api import plc_routes as api

    f = s7_line
    frame = await api.line_io(f.operator)
    req = api.TankSettingsSave(**f.target, epoch=frame['epoch'], sampledAt=frame['sampledAt'],
                               expected={'material': 0, 'default_flight_g': 0},
                               setting={'material': 4, 'default_flight_g': 1100})
    real_read = f.controller.db_read

    def read(db, address, size):
        data = real_read(db, address, size)
        if address != tks.START or not f.controller.writes:
            return data
        magic, request, decision, *pairs = tks.WIRE.unpack(data)
        if mismatch == 'decision':
            decision ^= 1 << 21  # It accepted a different tank.
        elif mismatch == 'readback':
            pairs[tks.TANKS] = 0  # Correct decision, stale default.
        else:
            request ^= 1  # Do not confirm another writer's request.
        return tks.WIRE.pack(magic, request, decision, *pairs)

    monkeypatch.setattr(f.controller, 'db_read', read)
    with pytest.raises(api.HTTPException) as failed:
        await api.save_upper_tank_settings(1, req, f.operator)
    assert failed.value.status_code == 504
    assert [address for address, _ in f.controller.writes] == [tks.REQUEST]
    # A missing confirmation does not assert a failed write or replay it.
    monkeypatch.setattr(f.controller, 'db_read', real_read)
    assert await api.upper_tank_settings(1, api.LineTarget(**f.target), f.operator) == {
        'tank': 1, 'material': 4, 'default_flight_g': 1100,
    }
    assert not f.plc.energized


@pytest.mark.asyncio
async def test_unreadable_old_settings_does_not_affect_chg1_line_renewal_or_stop(s7_line, monkeypatch):
    from pluto_scada.api import plc_routes as api

    f = s7_line
    real_read = f.controller.db_read

    def read(db, address, size):
        if address >= tks.START:
            raise OSError('Outside DB3 of a CHG1-only PLC')
        return real_read(db, address, size)

    monkeypatch.setattr(f.controller, 'db_read', read)
    await f.start_manual()
    await f.turn_on('%Q2.0')
    with pytest.raises(api.HTTPException) as failed:
        await api.upper_tank_settings(1, api.LineTarget(**f.target), f.operator)
    assert failed.value.status_code == 503
    await f.line.maintain_line()
    assert f.controller.writes[-1][0] == chg.HEARTBEAT
    live = await api.line_io(f.operator)
    assert live['weightKg'] == 39.62 and live['image']['%Q2.0'] is True
    f.line.invalidate_line()
    await api.line_command(api.LineCommand(action='stop', **f.target), f.operator)
    assert f.controller.writes[-1][0] == chg.STOP_REQUEST and not f.plc.energized


def test_snapshot_default_is_distinct_from_batch_learning_state():
    from pluto_scada.services.flight import fresh, learn
    from test_flight import config, sample

    plc = Scan()
    assert send(plc, 1, 1, 1, 2000) == 1
    learned = learn(fresh(config()), sample())
    assert learned['estimate'] == 2250 and learned['last']['observed'] == 3000
    plc.scan(2000)
    assert plc.cw.DefaultFlightView_g[1] == learned['config']['initial'] == 2000
