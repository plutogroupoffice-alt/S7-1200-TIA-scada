import pytest

from pluto_scada.plc.line_control import selection
from receiving_scan_harness import Scan
from tools.package_line_control import TAG_XML, line_sources, package, FILES
from tools.plc_tag_names import io_symbols


@pytest.mark.parametrize("cycle_name", ["FC_LineControlCycle"])
def test_manual_needs_start_and_stop_has_priority_over_concurrent_start(cycle_name):
    plc = Scan(cycle_name)
    assert plc.command(5) == plc.command(1) == 1
    plc.cw.RequestPacket = 0x00010101
    plc.scan()
    assert plc.cw.Decision & 255 == 4 and plc.energized == set()
    assert plc.command(3) == 1 and not plc.energized
    plc.cw.RequestPacket = 0x00020101
    plc.scan()
    assert plc.energized == {'SRW_1'}
    plc.cw.StopRequest = 8
    calls_before_stop = plc.polls
    assert plc.command(3) == 2
    assert plc.polls == calls_before_stop + 1
    assert plc.cw.StopAck == 8 and not plc.energized and not plc.status.Armed
    assert plc.cw.Weight_kg == 39.62 and plc.cw.Quality == 1
    assert plc.polls == plc.decodes
    plc.scan()
    assert not plc.energized


def test_manual_gate_request_uses_no_position_feedback():
    plc = Scan()
    plc.arm(1)
    plc.cw.RequestPacket = 0x00012201  # Channel 34, GT_2, Start.
    plc.scan()
    assert plc.cw.Decision & 255 == 1 and plc.energized == {'GT_2'}
    plc.stop()
    assert not plc.energized


def test_operator_charge_has_no_fill_timeout_and_stop_wins_over_a_concurrent_charge():
    plc = Scan()
    route = selection(1, 1, False)
    plc.prepare_charge(1)
    for _ in range(10):
        plc.scan(1000)
        assert not plc.energized and plc.cw.ChargeStep == 0  # Arm alone never starts filling.
    assert plc.cw.LineFlags == 1  # No legacy readiness flag needs to be asserted.
    assert plc.command(4, route) == 1
    for _ in range(3):
        plc.scan(2000)
    running = {'GT_2', 'SRW_2', 'SAQ_1', 'SRW_1'}
    for _ in range(120):
        plc.scan(1000)
        assert plc.energized == running and plc.cw.ChargeStep == 80

    plc.cw.StopRequest += 1
    assert plc.command(4, route) == 2
    assert plc.cw.StopAck == plc.cw.StopRequest
    assert not plc.energized and plc.cw.ChargeSelection == plc.cw.ChargeStep == 0
    assert not plc.status.Armed
    assert plc.command(3) == 1
    plc.scan(2000)
    assert plc.status.Armed and not plc.energized and not plc.cw.ChargeSelection


def test_charge_pause_freezes_outputs_and_resume_continues_same_route():
    plc = Scan()
    route = selection(1, 1, False)
    plc.prepare_charge(1)
    assert plc.command(7) == 9  # Pause without an active charge is rejected.
    assert plc.command(4, route) == 1
    for _ in range(3):
        plc.scan(2000)
    assert plc.energized == {'GT_2', 'SRW_2', 'SAQ_1', 'SRW_1'} and plc.cw.ChargeStep == 80

    assert plc.command(7) == 1  # chargePause
    plc.scan(100)
    assert not plc.energized and plc.cw.ChargeSelection == route and plc.cw.ChargeStep == 95
    # While paused, a new tank/route replaces the held selection (operator re-picks).
    replacement = selection(2, 1, False)
    assert plc.command(4, replacement) == 1
    plc.scan()
    assert plc.cw.ChargeSelection == replacement and plc.cw.ChargeStep != 95

    assert plc.command(8) == 1  # chargeResume stays accepted (hold already cleared)
    plc.scan(100)
    assert plc.energized and plc.cw.ChargeSelection == replacement and plc.cw.ChargeStep == 80
    plc.stop()
    assert not plc.energized and plc.cw.ChargeSelection == 0


@pytest.mark.parametrize('cycle_name', ['FC_LineControlCycle'])
def test_plc_owns_one_charge_selection_and_db3_only_publishes_it(cycle_name):
    plc = Scan(cycle_name)
    plc.material.TankMaterial[2] = 4
    first, other = selection(1, 1, False), selection(2, 4, False)
    plc.prepare_charge(1)

    # A stale value in the published field cannot substitute for a request.
    plc.cw.ChargeSelection = other
    plc.scan()
    assert not plc.energized and plc.cw.ChargeSelection == 0

    assert plc.command(4, first) == 1
    assert plc.energized == {'GT_2'} and plc.cw.ChargeSelection == first
    plc.cw.ChargeSelection = 0
    assert plc.command(4, other) == 4
    assert plc.energized == {'GT_2'} and plc.cw.ChargeSelection == first
    plc.cw.ChargeSelection = other
    plc.scan(2000)
    assert plc.energized == {'GT_2', 'SRW_2'} and plc.cw.ChargeSelection == first

    plc.stop()
    assert plc.command(3) == 1
    plc.cw.ChargeSelection = first
    plc.scan()
    assert not plc.energized and plc.cw.ChargeSelection == 0


@pytest.mark.parametrize(('material', 'source', 'grind'), [
    (0, 1, True), (4, 1, False), (4, 1, True), (1, 4, False), (99, 4, False),
])
def test_source_hopper_does_not_bind_tank_material(material, source, grind):
    # Corn/indomie naming is abolished: the reception source is only
    # هوبر استقبال خارجي (1) / داخلي (4); the PLC never gates on a material name.
    plc = Scan()
    plc.prepare_charge(1, material=material)
    assert plc.command(4, selection(1, source, grind)) == 1
    assert plc.energized


@pytest.mark.parametrize('tank', range(1, 7))
@pytest.mark.parametrize(('source', 'grind'), [(1, True), (1, False), (4, False)])
def test_each_valid_charge_commands_only_the_selected_gate_and_sequences_outputs(tank, source, grind):
    plc = Scan()
    plc.prepare_charge(tank, material=source)
    argument = selection(tank, source, grind)
    assert plc.command(4, argument) == 1
    gate = tank + (1 if source == 1 else 7)
    gate_tag = f'GT_{gate}'
    assert plc.energized == {gate_tag}
    assert plc.cw.ChargeStep == 10
    plc.scan(1999)
    assert plc.energized == {gate_tag}  # The delay orders commands, not device motion.
    plc.scan()
    final_screw = 'SRW_2' if source == 1 else 'SRW_3'
    assert plc.energized == {gate_tag, final_screw}
    plc.scan(1999)
    assert plc.energized == {gate_tag, final_screw}
    plc.scan()
    lift = 'SAQ_3' if grind else 'SAQ_1' if source == 1 else 'SAQ_2'
    assert plc.energized == {gate_tag, final_screw, lift}
    if grind:
        plc.scan()
        assert 'MILL_1' in plc.energized and 'F_MILL_1' not in plc.energized
        plc.scan(4999)
        assert 'F_MILL_1' not in plc.energized
        plc.scan()
        assert 'F_MILL_1' in plc.energized and 'GT_1' not in plc.energized
        plc.scan()
        assert 'GT_1' in plc.energized and 'SAQ_1' not in plc.energized and plc.cw.ChargeStep == 60
        plc.scan()
        assert {'GT_1', 'SAQ_1'} <= plc.energized and plc.cw.ChargeStep == 70
    else:
        assert not ({'GT_1', 'MILL_1', 'F_MILL_1', 'SAQ_3'} & plc.energized)
    intake = 'SRW_1' if source == 1 else 'SRW_4'
    plc.scan(1999)
    assert intake not in plc.energized
    plc.scan()
    assert intake in plc.energized and plc.cw.ChargeStep == 80
    assert plc.tags['%Q4.2'] is False
    plc.stop()
    assert not plc.energized and plc.cw.Weight_kg == 39.62


def coarse_running():
    plc = Scan()
    plc.prepare_charge(1)
    assert plc.command(4, selection(1, 1, True)) == 1
    plc.scan(2000)
    plc.scan(2000)
    plc.scan()
    plc.scan(5000)
    plc.scan()  # G1 command.
    plc.scan()  # SAQ1 command.
    plc.scan(2000)
    assert plc.energized == {'GT_1', 'GT_2', 'SAQ_1', 'SRW_1', 'MILL_1', 'F_MILL_1', 'SAQ_3', 'SRW_2'}
    return plc


def test_revaluating_tank_material_code_does_not_cancel_route():
    plc = coarse_running()
    before = set(plc.energized)
    plc.material.TankMaterial[1] = 4  # Stored PLC code no longer gates the route.
    plc.scan()
    assert plc.energized == before and plc.cw.ChargeStep != 100
    plc.material.TankMaterial[1] = 1
    plc.scan(3000)
    assert plc.energized
    plc.stop()


@pytest.mark.parametrize('silence', [5, 6])
def test_srw2_fault_preserves_gapped_recovery_for_the_still_selected_route(silence):
    plc = coarse_running()
    plc.tags['%I2.2'] = True
    plc.scan()
    assert plc.energized == {'GT_1','GT_2','SAQ_1','SRW_1','MILL_1','F_MILL_1','SARENA'}
    assert plc.cw.ChargeStep == 90
    assert plc.command(silence) == 1
    assert not ({'SAQ_3','SRW_2','SARENA'} & plc.energized)
    plc.tags['%I2.2'] = False
    plc.scan()
    assert 'SRW_2' in plc.energized and 'SAQ_3' not in plc.energized
    plc.scan(2999)
    assert 'SAQ_3' not in plc.energized
    plc.scan()
    assert 'SAQ_3' in plc.energized
    plc.tags['%I2.6'] = True
    plc.scan()
    assert plc.energized == {'GT_1','GT_2','SAQ_1','SRW_1','SAQ_3','SRW_2','SARENA'}
    plc.tags['%I2.6'] = False
    plc.scan(6000)
    assert 'MILL_1' not in plc.energized  # Only SRW2 recovery is automatic.


def test_watchdog_emergency_and_mode_change_drop_the_route_and_cannot_restart():
    plc = coarse_running()
    plc.scan(pulse=False)
    plc.scan(5000, pulse=False)
    assert not plc.energized and not plc.cw.ChargeSelection
    plc.scan()
    assert not plc.energized
    plc = coarse_running()
    plc.tags['%I0.0'] = False
    plc.scan()
    assert not plc.energized and plc.cw.EmergencyState == 1
    plc.tags['%I0.0'] = True
    plc.scan()
    assert not plc.energized and plc.cw.EmergencyState == 2
    # عاد الدخل سليمًا (حالة 2): لا إقرار مطلوبًا — النمط ثم البدء يعملان مباشرة
    assert plc.command(1) == 1 and plc.command(3) == 1
    plc.scan()
    assert plc.status.Armed and plc.cw.EmergencyState == 2
    plc = coarse_running()
    assert plc.command(1) == 1
    assert not plc.energized and not plc.cw.ChargeSelection and not plc.status.Armed
    assert plc.command(2) == plc.command(3) == 1
    assert not plc.energized and not plc.cw.ChargeSelection


@pytest.mark.parametrize(('address', 'source', 'grind'), [
    ('%I2.2', 1, False), ('%I2.1', 1, True), ('%I4.3', 1, True), ('%I2.4', 4, False),
])
def test_relevant_overload_rejects_charge_even_with_a_matching_material(address, source, grind):
    plc = Scan()
    plc.prepare_charge(1, material=source)
    plc.tags[address] = True
    assert plc.command(4, selection(1, source, grind)) == 7
    assert plc.energized == {'SARENA'} and not plc.cw.ChargeSelection


def test_disarmed_invalid_and_retired_commands_fail_closed(tmp_path):
    from zipfile import ZipFile
    plc = Scan()
    plc.material.TankMaterial[1] = 1
    assert plc.command(4, selection(1, 1, True)) == 2 and not plc.energized
    plc.arm(2)
    assert plc.command(4, 0x49) == 3 and not plc.energized
    assert plc.command(4, 0x17) == 3
    assert plc.command(1) == plc.command(3) == 1
    plc.cw.RequestPacket = 0x00011301  # Channel 19 was SRW5.
    plc.scan()
    assert plc.cw.Decision & 255 == 3 and not plc.energized
    with ZipFile(package(tmp_path)) as zip_file:
        assert tuple(zip_file.namelist()) == FILES + (TAG_XML,)
        assert zip_file.testzip() is None
        for name, text in line_sources().items():
            assert 'SRW_5' not in text and 'CMD_' not in text
            assert zip_file.read(name).decode('utf-8-sig').replace('\r\n', '\n') == text
    assert '%Q4.2' not in io_symbols() and '%I2.7' not in io_symbols()


def test_v17_sources_need_no_imported_io_tags_and_bind_every_mapped_bit_once():
    import re
    from collections import Counter

    sources = line_sources()
    # Ignore comments: signal names are documentation, not PLC tag dependencies.
    code = re.sub(r'//[^\n]*', '', '\n'.join(sources.values()))
    definitions = set(re.findall(r'(?m)^(?:FUNCTION(?:_BLOCK)?|DATA_BLOCK|TYPE)\s+"(\w+)"', code))
    assert set(re.findall(r'"(\w+)"', code)) == definitions
    assert 'DB_ReceivingSafety' not in code  # No placeholder or faked proof inputs.

    mapping = io_symbols()
    inputs = {address for address in mapping if address.startswith('%I')}
    outputs = {address for address in mapping if address.startswith('%Q')}
    assert set(re.findall(r'%I\d+\.\d+', code)) == inputs | {'%I0.0'}
    assert Counter(re.findall(r'(?m)^\s*(%Q\d+\.\d+)\s*:=', code)) == Counter(outputs | {'%Q4.2'})
    assert re.search(r'(?m)^\s*%Q4\.2 := FALSE;', code)

    # Destination and input addresses agree with the F1 map, not just with a list of symbols.
    cycle = sources['05_LineControlCycle.scl']
    symbols = {symbol: address for address, symbol in mapping.items()}
    for output in outputs:
        byte, bit = map(int, output[2:].split('.'))
        channel = (byte - 2) * 8 + bit + 1
        signal = mapping[output]
        overload_input = symbols.get(signal + '_OVERLOAD', 'FALSE')
        assert f'"DB_OutputStatus".Trip[{channel}] := {overload_input};' in code
        assert re.search(rf'{re.escape(output)} := [^;]+; // {signal}\s', cycle)



def test_cold_start_with_healthy_emergency_input_needs_no_ack():
    plc = Scan()
    plc.scan()
    assert plc.tags['%I0.0'] is True
    assert plc.cw.EmergencyState == 0  # لم يُضغط الطوارئ قط: لا حالة انتظار إقرار
    assert plc.command(1) == 1 and plc.command(3) == 1
    plc.scan()
    assert plc.status.Armed
