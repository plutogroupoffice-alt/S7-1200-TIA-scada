"""Saved DTS1/DTS2/PRC1 blocks are re-streamed once per S7 connection epoch.

After a PLC restart (or DB_SCADA_CW download) the extension blocks are zero,
so the PLC bridge runs on its site fallbacks until the next explicit save or
dose start. The runtime restores operator-saved settings automatically when
the S7 connection is (re)established; unsaved defaults are never pushed.
"""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pluto_scada.plc import line_control as chg
from pluto_scada.plc.siemens_s7_manager import Profile, SequenceRejected, Session
from pluto_scada.runtime import scada_runtime
from pluto_scada.services import dose_settings as dose_svc
from pluto_scada.services import process_settings as process_svc


class _FakeSnap7Client:
    instances = 0

    def __init__(self):
        type(self).instances += 1

    def set_param(self, *args):
        pass

    def connect(self, *args):
        pass

    def get_cpu_state(self):
        return 'S7CpuStatusRun'


def test_connect_epoch_bumps_only_on_fresh_connection(monkeypatch):
    monkeypatch.setattr('snap7.client.Client', _FakeSnap7Client)
    mgr = Session()
    mgr.profile = Profile(enabled=True, ip='192.0.2.1')
    mgr._running_client()
    assert mgr.connect_epoch == 1
    mgr._running_client()  # same live client: no bump
    assert mgr.connect_epoch == 1
    mgr.cw_db = 6  # signature-detected at the site (DB_SCADA_CW is DB6 there)
    mgr._cw_probe_at = 123.0  # a probe just ran: the 10 s throttle would block re-detection
    mgr.client = None  # connection dropped (close path)
    mgr._running_client()
    assert mgr.connect_epoch == 2
    # Reconnect must keep the detected DB and re-arm the probe throttle, not
    # reset to DB3 and then wait out the throttle against the wrong DB.
    assert mgr.cw_db == 6
    assert mgr._cw_probe_at == float('-inf')


def test_display_route_serves_newer_cached_frame(monkeypatch):
    import asyncio
    import time

    from pluto_scada.api import plc_routes as api

    old = {'sampledAt': 1, 'image': {}}
    new = {'sampledAt': 2, 'image': {}}

    async def display_line():
        return old

    stub = SimpleNamespace(
        profile=SimpleNamespace(enabled=True), display_line=display_line,
        snapshot_cache=(time.monotonic(), new), closing=False)
    monkeypatch.setattr(api, 's7', stub)
    result = asyncio.run(api._read_s7_display())
    assert result['sampledAt'] == 2 and 'ageMs' in result


def test_display_status_logs_each_new_error_once(monkeypatch):
    from pluto_scada.plc import siemens_s7_manager as mgr_mod

    calls = []

    class _StubLog:
        def warning(self, fmt, *args):
            calls.append(fmt % args if args else fmt)

        def info(self, fmt, *args):
            calls.append(fmt % args if args else fmt)

    monkeypatch.setattr(mgr_mod, 'log', _StubLog())
    mgr = Session()
    mgr._display_status('Snap7Exception after 1805ms: timed out',
                        key='Snap7Exception: timed out')
    mgr._display_status('Snap7Exception after 1902ms: timed out',
                        key='Snap7Exception: timed out')  # retry, same failure: quiet
    mgr._display_status('DB6 status unavailable (ValueError: bad signature)')
    mgr._display_status(None)
    assert calls == [
        'S7 display degraded: Snap7Exception after 1805ms: timed out',
        'S7 display degraded: DB6 status unavailable (ValueError: bad signature)',
        'S7 display readback recovered',
    ]


def _db_with_saved_settings():
    from pluto_scada.db.models import Base

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    rows = dose_svc.defaults()
    rows[0].update(medium_g=30000, slow_g=10000, flight_g=2000, tolerance_g=500,
                   err_low_g=-3000, err_high_g=3000, corr_max_g=3000)
    session = maker()
    try:
        dose_svc.save(session, dose_svc.validate(rows), 'operator')
        process_svc.save(session, {'dump_open_ms': 1234, 'dump_close_ms': 2345,
                                   'dump_cycles': 7}, 'operator')
        session.commit()
    finally:
        session.close()

    @contextmanager
    def fake_session():
        s = maker()
        try:
            yield s
        finally:
            s.close()

    return fake_session


def _stub_s7(monkeypatch, epoch, calls, fail=False):
    def write_dose_settings(*args):
        pass

    def write_dose_learn_settings(*args):
        pass

    def write_process_settings(*args):
        pass

    async def run(fn, *args):
        if fail:
            raise RuntimeError('PLC unreachable')
        calls.append((fn.__name__, args))

    stub = SimpleNamespace(
        connect_epoch=epoch,
        profile=SimpleNamespace(enabled=True),
        run=run,
        write_dose_settings=write_dose_settings,
        write_dose_learn_settings=write_dose_learn_settings,
        write_process_settings=write_process_settings,
    )
    monkeypatch.setattr(scada_runtime, 's7', stub)
    return stub


@pytest.mark.asyncio
async def test_restream_saved_settings_once_per_epoch(monkeypatch):
    monkeypatch.setattr(scada_runtime, 'db_session', _db_with_saved_settings())
    calls = []
    stub = _stub_s7(monkeypatch, epoch=3, calls=calls)

    runtime = scada_runtime.ScadaRuntime()
    await runtime._maybe_stream_extension_settings()
    assert [name for name, _ in calls] == [
        'write_dose_settings', 'write_dose_learn_settings', 'write_process_settings']
    dose_args = calls[0][1]
    expected_medium = [r['medium_g'] for r in dose_svc.defaults()]
    expected_medium[0] = 30000
    assert dose_args[0] == expected_medium
    assert dose_args[3] == [500] + [dose_svc.DEFAULT_TOLERANCE_G] * 9
    learn_args = calls[1][1]
    assert learn_args[0][0] == -3000 and learn_args[1][0] == 3000 and learn_args[2][0] == 3000
    assert calls[2][1][:3] == (1234, 2345, 7)

    await runtime._maybe_stream_extension_settings()  # same epoch: no-op
    assert len(calls) == 3

    stub.connect_epoch = 4  # reconnect: stream again
    await runtime._maybe_stream_extension_settings()
    assert len(calls) == 6


@pytest.mark.asyncio
async def test_defaults_only_never_streamed(monkeypatch):
    from pluto_scada.db.models import Base

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)

    @contextmanager
    def fake_session():
        s = maker()
        try:
            yield s
        finally:
            s.close()

    monkeypatch.setattr(scada_runtime, 'db_session', fake_session)
    calls = []
    _stub_s7(monkeypatch, epoch=9, calls=calls)

    await scada_runtime.ScadaRuntime()._maybe_stream_extension_settings()
    assert calls == []


@pytest.mark.asyncio
async def test_restream_failure_swallowed_and_epoch_marked(monkeypatch):
    monkeypatch.setattr(scada_runtime, 'db_session', _db_with_saved_settings())
    calls = []
    stub = _stub_s7(monkeypatch, epoch=5, calls=calls, fail=True)

    runtime = scada_runtime.ScadaRuntime()
    await runtime._maybe_stream_extension_settings()  # must not raise
    assert runtime._settings_streamed_epoch == 5
    stub.connect_epoch = 6
    calls.clear()
    _stub_s7(monkeypatch, epoch=6, calls=calls)  # PLC back: next epoch streams
    await runtime._maybe_stream_extension_settings()
    assert len(calls) == 3


class _StubClient:
    """Minimal snap7 stand-in: DB6-only CW/CHG1 signature, configurable magic."""

    def __init__(self, magic_at_dose_start):
        self.magic = magic_at_dose_start

    def db_read(self, db, start, size):
        if start == 0 and size == 12:
            if db == 6:
                return b'CW' + b'\x00' * 6 + chg.MAGIC
            raise IOError('no such DB')
        if db == 6 and start == chg.DOSE_SETTINGS_START and size == 4:
            return self.magic
        raise IOError('bad read')


def test_require_extension_redetects_db_despite_probe_throttle():
    import time

    mgr = Session()
    mgr.cw_db = 3  # stale default; the real DB_SCADA_CW is DB6
    mgr._cw_probe_at = time.monotonic()  # throttle would block a normal probe
    client = _StubClient(b'\x00\x00\x00\x00')
    mgr.client = client
    mgr._require_extension(client, chg.DOSE_SETTINGS_START, chg.DOSE_SETTINGS_MAGIC,
                           'مصادر PLC لا تدعم امتداد DTS1 لحدود التنسيب؛ حدّث مصادر DB_SCADA_CW')
    assert mgr.cw_db == 6  # self-healed instead of rejecting the stream


def test_require_extension_reports_detected_db_and_raw_magic():
    mgr = Session()
    mgr.cw_db = 6
    client = _StubClient(b'\xde\xad\xbe\xef')
    mgr.client = client
    with pytest.raises(SequenceRejected) as excinfo:
        mgr._require_extension(client, chg.DOSE_SETTINGS_START, chg.DOSE_SETTINGS_MAGIC,
                               'مصادر PLC لا تدعم امتداد DTS1 لحدود التنسيب؛ حدّث مصادر DB_SCADA_CW')
    message = str(excinfo.value)
    assert 'DTS1' in message and 'DB6' in message and 'deadbeef' in message
