"""Offline scan-level verification of the complete FB_ProcessLineSequence logic."""
from receiving_scan_harness import Scan


def test_process_line_stays_off_until_auto_enable_and_armed():
    plc = Scan()
    plc.arm(2)
    plc.process_cfg.ProcessStartReq = True
    for _ in range(5):
        plc.scan(3000)
    assert not plc.energized
    assert plc.process_cfg.Status.Enabled is False
    assert plc.process_cfg.Status.ActiveStep == 0


def test_process_line_downstream_to_upstream_sequence_and_silo_interlock():
    plc = Scan()
    plc.arm(2)
    plc.process_cfg.AutoProcessEnable = True
    plc.process_cfg.FinalRouteSilo2 = False
    plc.process_cfg.ProcessStartReq = True

    # Stage 10: SRW_8 only (Silo 1)
    plc.scan(100)
    assert plc.energized == {'SRW_8'}
    assert plc.process_cfg.Status.ActiveStep == 10

    # Stage 20: SAQ_5, SRW_7, MIX_2
    plc.scan(3000)
    assert {'SRW_8', 'SAQ_5', 'SRW_7', 'MIX_2'} == plc.energized
    assert plc.process_cfg.Status.ActiveStep == 20

    # Stage 30: BLAWER + VAIB_1 first, MILL_2 after 5s, F_MILL_2 after 3s more
    plc.scan(3000)
    assert {'BLAWER', 'VAIB_1'} <= plc.energized
    assert 'MILL_2' not in plc.energized
    plc.scan(5000)
    assert 'MILL_2' in plc.energized
    assert 'F_MILL_2' not in plc.energized
    plc.scan(3000)
    assert 'F_MILL_2' in plc.energized

    # Stages 40 & 50 already reached (SAQ_4/SRW_6 at +3s after VAIB_1, MIX_1 at +3s after SRW_6)
    assert {'SAQ_4', 'SRW_6', 'MIX_1'} <= plc.energized
    assert 'GT_14' not in plc.energized and 'GT_15' not in plc.energized

    # Weigher dump GT_14 runs while WeigherDumpReq=True for WeigherDumpTime (15s)
    plc.process_cfg.WeigherDumpReq = True
    plc.scan(1000)
    assert 'GT_14' in plc.energized
    plc.scan(15000)
    assert 'GT_14' not in plc.energized
    plc.process_cfg.WeigherDumpReq = False

    # After Mix1DryTime (180s), GT_15 opens only while SRW_6 and SAQ_4 are active
    plc.scan(180000)
    assert 'GT_15' in plc.energized
    assert plc.process_cfg.Status.ActiveStep == 70
    plc.scan(20000)
    assert 'GT_15' not in plc.energized
    assert 'SRW_9' not in plc.energized and 'GT_16' not in plc.energized


def test_process_line_silo2_mutual_exclusion_and_overload_fault_latch():
    plc = Scan()
    plc.arm(2)
    plc.process_cfg.AutoProcessEnable = True
    plc.process_cfg.FinalRouteSilo2 = True
    plc.process_cfg.ProcessStartReq = True
    plc.scan(100)
    assert plc.energized == {'GT_16', 'SRW_9'}
    assert 'SRW_8' not in plc.energized

    # Thermal overload on BLAWER (%I5.7, channel 49) immediately drops all process outputs & latches fault
    plc.tags['%I5.7'] = True
    plc.scan(100)
    assert plc.process_cfg.Status.Faulted is True
    assert plc.process_cfg.Status.FaultChannel == 49
    assert plc.process_cfg.Status.ActiveStep == 900
    assert 'SRW_9' not in plc.energized and 'GT_16' not in plc.energized

    # Clearing overload does NOT auto-restart until explicit ProcessResetReq
    plc.tags['%I5.7'] = False
    plc.scan(1000)
    assert plc.process_cfg.Status.Faulted is True
    assert 'SRW_9' not in plc.energized

    # Explicit reset clears fault; next scan may restart cleanly
    plc.process_cfg.ProcessResetReq = True
    plc.scan(100)
    assert plc.process_cfg.Status.Faulted is False
    assert plc.process_cfg.Status.FaultChannel == 0
    plc.process_cfg.ProcessResetReq = False
    plc.stop()
    assert not plc.energized
