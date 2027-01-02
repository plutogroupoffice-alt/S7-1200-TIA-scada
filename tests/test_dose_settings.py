"""DTS1 per-tank dosing limits/speeds: SCADA database persistence + PLC stream."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pluto_scada.plc import line_control as chg
from pluto_scada.services import dose_settings as svc
from test_line_receiving_api import s7_line  # noqa: F401  (fixture)


def custom_rows():
    rows = svc.defaults()
    rows[2].update(medium_g=80000, slow_g=15000, flight_g=2500, tolerance_g=7000)  # TK3
    return rows


def test_dts1_wire_roundtrip_and_magic_gate():
    payload = chg.DOSE_SETTINGS_WIRE.pack(
        chg.DOSE_SETTINGS_MAGIC, *([100000] * 10), *([20000] * 10),
        *([0] * 10), *([5000] * 10))
    decoded = chg.decode_dose_settings(payload)
    assert decoded['medium_g'] == [100000] * 10
    assert decoded['tolerance_g'] == [5000] * 10
    with pytest.raises(ValueError, match='DTS1'):
        chg.decode_dose_settings(b'XXXX' + payload[4:])
    with pytest.raises(ValueError, match='DTS1'):
        chg.decode_dose_settings(payload[:100])


def test_validate_bounds_and_ordering():
    rows = custom_rows()
    assert svc.validate(rows)[2]['medium_g'] == 80000

    bad = custom_rows()
    bad[0]['medium_g'] = bad[0]['slow_g']
    with pytest.raises(ValueError, match='حدود الخزان 1'):
        svc.validate(bad)

    bad = custom_rows()
    bad[1]['slow_g'] = bad[1]['flight_g']
    with pytest.raises(ValueError, match='حدود الخزان 2'):
        svc.validate(bad)

    bad = custom_rows()
    bad[3]['tolerance_g'] = 50  # below the 100 g operator floor
    with pytest.raises(ValueError, match='تسامح الخزان 4'):
        svc.validate(bad)

    bad = custom_rows()
    bad[4]['err_low_g'] = 5000
    bad[4]['err_high_g'] = -5000
    with pytest.raises(ValueError, match='حدود خطأ التعلم للخزان 5'):
        svc.validate(bad)

    bad[4]['flight_g'] = True  # bool is not an accepted int here
    with pytest.raises(ValueError, match='خارج النطاق'):
        svc.validate(bad)

    with pytest.raises(ValueError, match='كاملة'):
        svc.validate(custom_rows()[:9])


def test_service_persists_in_database_across_loads():
    from pluto_scada.db.models import Base

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        assert svc.load(session)[2]['medium_g'] == svc.DEFAULT_MEDIUM_G  # defaults
        svc.save(session, svc.validate(custom_rows()), 'operator')
        session.commit()
    finally:
        session.close()
    session = sessionmaker(bind=engine)()
    try:
        loaded = svc.load(session)
        assert loaded[2] == {
            'tank': 3, 'medium_g': 80000, 'slow_g': 15000, 'flight_g': 2500,
            'tolerance_g': 7000, 'err_low_g': -10000, 'err_high_g': 10000, 'corr_max_g': 0,
            'updated_by': 'operator',
            'updated_at': loaded[2]['updated_at'],
        }
        assert loaded[0]['medium_g'] == svc.DEFAULT_MEDIUM_G
    finally:
        session.close()


@pytest.mark.asyncio
async def test_save_streams_to_plc_and_persists(s7_line, s7_database):
    from pluto_scada.api import plc_routes as api

    f = s7_line  # Fresh PLC: extension magics still zero; the stream initializes them.
    assert f.controller.plc.cw.DoseSettingsMagic == 0
    result = await api.dose_settings_save(
        api.DoseSettingsRequest(tanks=custom_rows()), f.operator)
    assert result['applied'] is True
    assert f.controller.plc.cw.DoseSetMedium_g[3] == 80000
    assert f.controller.plc.cw.DoseSetSlow_g[3] == 15000
    assert f.controller.plc.cw.DoseSetFlight_g[3] == 2500
    assert f.controller.plc.cw.DoseSetTolerance_g[3] == 7000
    assert f.controller.plc.cw.DoseLearnErrLow_g[3] == -10000
    assert f.controller.plc.cw.DoseLearnErrHigh_g[3] == 10000
    assert f.controller.plc.cw.DoseLearnCorrMax_g[3] == 0
    assert f.controller.plc.cw.DoseSettingsMagic == int.from_bytes(chg.DOSE_SETTINGS_MAGIC, 'big')
    assert f.controller.plc.cw.DoseLearnMagic == int.from_bytes(chg.DOSE_LEARN_MAGIC, 'big')
    assert any(address == chg.DOSE_LEARN_START for address, _ in f.controller.writes)
    assert any(address == chg.DOSE_SETTINGS_START for address, _ in f.controller.writes)
    with s7_database() as db:
        assert svc.load(db)[2]['medium_g'] == 80000


@pytest.mark.asyncio
async def test_save_without_plc_extension_still_persists(s7_line, s7_database):
    from pluto_scada.api import plc_routes as api

    f = s7_line  # Unsupported PLC: extension magics hold foreign values.
    f.controller.plc.cw.DoseSettingsMagic = 0xDEADBEEF
    f.controller.plc.cw.DoseLearnMagic = 0xDEADBEEF
    result = await api.dose_settings_save(
        api.DoseSettingsRequest(tanks=custom_rows()), f.operator)
    assert result['applied'] is False
    assert 'DTS1' in result['error']
    with s7_database() as db:
        assert svc.load(db)[2]['medium_g'] == 80000  # saved in SCADA DB regardless
