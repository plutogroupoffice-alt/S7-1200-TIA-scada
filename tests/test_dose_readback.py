"""DOS1 live dosing readback: DB3 mirror decode, SCL mirror copy, F1 frame attach."""
import pytest

from pluto_scada.plc import line_control as chg
from receiving_scan_harness import Scan
from test_line_receiving_api import s7_line  # Shared DB3 transport and clock fixture.


def dose_bytes(**overrides):
    values = dict(
        net=98765,
        actual=[(k + 1) * 1000 for k in range(10)],
        error=[-50 * (k + 1) for k in range(10)],
        flight=[1250 + k for k in range(10)],
        learned=[1100 + k for k in range(10)],
        medium=[30000 - k * 100 for k in range(10)],
        slow=[5000 - k * 10 for k in range(10)],
    )
    values.update(overrides)
    return chg.DOSE_WIRE.pack(chg.DOSE_MAGIC, values['net'], *values['actual'], *values['error'],
                              *values['flight'], *values['learned'], *values['medium'], *values['slow'])


def test_decode_dose_readback_roundtrip():
    assert chg.DOSE_START == 156 and chg.DOSE_SIZE == 248
    dose = chg.decode_dose_readback(dose_bytes())
    assert dose['net_g'] == 98765
    assert dose['actual_g'] == [(k + 1) * 1000 for k in range(10)]
    assert dose['error_g'][0] == -50 and dose['error_g'][9] == -500
    assert dose['flight_g'][0] == 1250 and dose['learned_g'][0] == 1100
    assert dose['medium_g'][0] == 30000 and dose['slow_g'][9] == 4910


@pytest.mark.parametrize('data', [b'', b'DOS1' + b'\x00' * 100, b'XXXX' + b'\x00' * 244])
def test_decode_dose_readback_rejects_short_or_foreign_data(data):
    with pytest.raises(ValueError, match='قراءة التنسيب'):
        chg.decode_dose_readback(data)


def test_cycle_mirrors_dose_result_and_speed_thresholds_to_db3():
    plc = Scan()
    result, stimulus = plc.dose_runtime.Result, plc.dose_runtime.Stimulus
    result.Actual_g[3] = 45000
    result.Error_g[3] = -50
    result.AppliedFlight_g[3] = 1250
    result.LearnedFlight_g[3] = 1100
    result.NetBatch_g = 98765
    stimulus.MediumRemain_g[3] = 30000
    stimulus.SlowRemain_g[3] = 5000
    plc.scan()
    assert plc.cw.DoseProtocol == 0x444F5331  # DOS1
    assert plc.cw.DoseNetBatch_g == 98765
    assert plc.cw.DoseActual_g[3] == 45000 and plc.cw.DoseError_g[3] == -50
    assert plc.cw.DoseFlight_g[3] == 1250 and plc.cw.DoseLearnedFlight_g[3] == 1100
    assert plc.cw.DoseMedium_g[3] == 30000 and plc.cw.DoseSlow_g[3] == 5000
    assert plc.cw.DoseActual_g[1:3] == [0, 0]  # Untouched tanks stay at their mirrored zero.


@pytest.mark.asyncio
async def test_line_frame_carries_dose_readback_when_plc_publishes_dos1(s7_line, monkeypatch):
    from pluto_scada.api import plc_routes as api

    f = s7_line
    real_read = f.controller.db_read

    def read_with_dose(db, address, size):
        if address == chg.DOSE_START and size == chg.DOSE_SIZE:
            return dose_bytes()
        return real_read(db, address, size)

    monkeypatch.setattr(f.controller, 'db_read', read_with_dose)
    frame = await api.line_io(f.operator)
    dose = frame['monitor']['dose']
    assert dose['net_g'] == 98765
    assert dose['actual_g'][:3] == [1000, 2000, 3000]
    assert dose['flight_g'][0] == 1250 and dose['medium_g'][0] == 30000 and dose['slow_g'][0] == 5000


@pytest.mark.asyncio
async def test_line_frame_without_dos1_keeps_order_display_path(s7_line):
    """Older PLC (no DOS1 block): monitor has no dose key; SCADA order still drives display."""
    from pluto_scada.api import plc_routes as api

    f = s7_line
    calls = []
    real_read = f.controller.db_read

    def short_dose_read(db, address, size):
        calls.append(address)
        if address == chg.DOSE_START:
            return b''  # Old DB3 ends before DOS1.
        return real_read(db, address, size)

    f.controller.db_read = short_dose_read
    try:
        frame = await api.line_io(f.operator)
    finally:
        f.controller.db_read = real_read
    assert chg.DOSE_START in calls  # The readback was attempted...
    assert 'dose' not in frame['monitor']  # ...and failed closed without breaking the frame.
