"""Offline scan-level verification of FB_ProcessLineSequence batch flow."""
from receiving_scan_harness import Scan


def start_dose(plc):
    plc.arm(2)
    plc.process_cfg.AutoProcessEnable = True
    assert plc.command(9) == 1  # doseMixStart


def reach_mixer(plc):
    plc.scan(100)
    assert plc.energized == {'VAIB_1'}
    plc.scan(3000)
    assert {'VAIB_1', 'SAQ_4', 'SRW_6'} <= plc.energized and 'MIX_1' not in plc.energized
    plc.scan(3000)
    assert 'MIX_1' in plc.energized
    assert 'GT_14' not in plc.energized and 'GT_15' not in plc.energized


def set_scale(plc, gross_g, done):
    plc.dose_runtime.Stimulus.Gross_g = gross_g
    plc.dose_runtime.Result.Done = done


def scan_until(plc, predicate, budget_ms=3_600_000, step_ms=100):
    elapsed = 0
    while not predicate():
        plc.scan(step_ms)
        elapsed += step_ms
        assert elapsed <= budget_ms
    return elapsed


def test_dose_mix_stays_off_until_auto_enable_and_starts_sieve_first():
    plc = Scan()
    plc.arm(2)
    plc.process_cfg.AutoProcessEnable = False  # SAT interlock state under test
    assert plc.command(9) == 1
    for _ in range(5):
        plc.scan(3000)
    assert not plc.energized
    assert plc.process_cfg.Status.Enabled is False
    assert plc.process_cfg.Status.ActiveStep == 0

    plc.process_cfg.AutoProcessEnable = True
    plc.scan(100)
    assert plc.energized == {'VAIB_1'}
    plc.scan(3000)
    assert {'VAIB_1', 'SAQ_4', 'SRW_6'} <= plc.energized
    plc.scan(3000)
    assert 'MIX_1' in plc.energized
    assert 'GT_14' not in plc.energized and 'GT_15' not in plc.energized

    # Stop button (doseMixStop) drops the whole dosing branch.
    assert plc.command(10) == 1
    plc.scan(100)
    assert not plc.energized
    plc.stop()
    assert not plc.energized


def test_batch_weight_dump_mixing_cycles_and_order_completion():
    plc = Scan()
    plc.cw.OrderPlannedBatches = 1
    plc.process_cfg.Mix1DryTime = 5000
    start_dose(plc)
    reach_mixer(plc)

    # Batch complete in the scale: GT_14 opens only with the mixer running.
    set_scale(plc, 60000, True)
    scan_until(plc, lambda: 'GT_14' in plc.energized)
    assert 'GT_15' not in plc.energized and 'MIX_1' in plc.energized

    # Scale near empty (<= 5 kg): GT_14 closes and mixing time runs.
    set_scale(plc, 4000, True)
    scan_until(plc, lambda: 'GT_14' not in plc.energized)
    assert 'MIX_1' in plc.energized
    set_scale(plc, 0, False)  # dosing reset consumed; next batch may dose during mixing

    scan_until(plc, lambda: 'GT_15' in plc.energized)
    assert {'VAIB_1', 'SAQ_4', 'SRW_6', 'MIX_1', 'GT_15'} <= plc.energized

    opens = 0
    was_open = False
    for _ in range(4000):
        plc.scan(500)
        is_open = 'GT_15' in plc.energized
        if is_open and not was_open:
            opens += 1
        was_open = is_open
        if plc.cw.OrderDoneBatches >= 1 and not is_open:
            break
    assert opens == 3
    assert plc.cw.OrderDoneBatches == 1
    plc.scan(100)
    assert 'GT_15' not in plc.energized and 'MIX_1' not in plc.energized
    plc.stop()
    assert not plc.energized


def test_discharge_overload_pauses_dump_but_mixer_keeps_mixing():
    plc = Scan()
    plc.cw.OrderPlannedBatches = 2
    plc.process_cfg.Mix1DryTime = 5000
    start_dose(plc)
    reach_mixer(plc)
    set_scale(plc, 60000, True)
    scan_until(plc, lambda: 'GT_14' in plc.energized)
    set_scale(plc, 4000, True)
    scan_until(plc, lambda: 'GT_14' not in plc.energized)
    set_scale(plc, 0, False)

    # Sieve overload during mixing: mix timer completes, discharge waits paused.
    plc.tags['%I3.4'] = True  # VAIB_1 overload
    scan_until(plc, lambda: plc.process_cfg.Status.ActiveStep == 65)
    plc.scan(6000)
    assert 'GT_15' not in plc.energized and 'MIX_1' in plc.energized
    assert plc.process_cfg.Status.Faulted is False
    plc.tags['%I3.4'] = False
    scan_until(plc, lambda: 'GT_15' in plc.energized)

    # Sieve overload during discharge: GT_15/SAQ_4/SRW_6 stop, mixer keeps mixing.
    plc.tags['%I3.4'] = True
    plc.scan(100)
    assert 'GT_15' not in plc.energized and 'SRW_6' not in plc.energized
    assert 'SAQ_4' not in plc.energized and 'VAIB_1' not in plc.energized
    assert 'MIX_1' in plc.energized
    assert plc.process_cfg.Status.Paused is True
    plc.tags['%I3.4'] = False
    plc.scan(100)
    assert 'GT_15' in plc.energized
    plc.stop()
    assert not plc.energized


def test_grind_pellet_sequence_feeder_delay_and_motor_overload_fault_latch():
    plc = Scan()
    plc.arm(2)
    plc.process_cfg.AutoProcessEnable = True
    assert plc.command(11) == 1  # grindStart arg 0 = مكبس (pellet mill destination)
    assert plc.process_cfg.GrindToExtruder is False
    plc.scan(100)
    assert plc.energized == {'SRW_9'}

    plc.scan(3000)
    assert plc.energized == {'SRW_9', 'GT_16'}
    plc.scan(3000)
    assert plc.energized == {'SRW_9', 'GT_16', 'SRW_8'}
    plc.scan(3000)
    assert {'SRW_9', 'GT_16', 'SRW_8', 'SAQ_5', 'SRW_7', 'MIX_2'} == plc.energized

    plc.scan(3000)
    assert 'BLAWER' in plc.energized
    assert 'MILL_2' not in plc.energized
    plc.scan(5000)
    assert 'MILL_2' in plc.energized
    assert 'F_MILL_2' not in plc.energized
    plc.scan(3000)
    assert 'F_MILL_2' not in plc.energized  # Feeder waits MillFeederDelay (10 s), not the 3 s stage delay.
    plc.scan(7000)
    assert 'F_MILL_2' in plc.energized
    assert 'MIX_1' not in plc.energized and 'VAIB_1' not in plc.energized

    # Thermal overload on BLAWER (%I5.7, channel 49) immediately drops all outputs & latches fault
    plc.tags['%I5.7'] = True
    plc.scan(100)
    assert plc.process_cfg.Status.Faulted is True
    assert plc.process_cfg.Status.FaultChannel == 49
    assert plc.process_cfg.Status.ActiveStep == 900
    assert not plc.energized - {'SARENA'}  # Horn only: every drive output dropped.

    # Clearing overload does NOT auto-restart until explicit ProcessResetReq
    plc.tags['%I5.7'] = False
    plc.scan(1000)
    assert plc.process_cfg.Status.Faulted is True
    assert 'SRW_9' not in plc.energized and 'SRW_8' not in plc.energized

    plc.process_cfg.ProcessResetReq = True
    plc.scan(100)
    assert plc.process_cfg.Status.Faulted is False
    assert plc.process_cfg.Status.FaultChannel == 0
    plc.process_cfg.ProcessResetReq = False
    plc.stop()
    assert not plc.energized


def test_process_fault_clears_on_stage_stop_edge_after_trip_clears():
    plc = Scan()
    plc.arm(2)
    plc.process_cfg.AutoProcessEnable = True
    assert plc.command(11) == 1  # grindStart
    plc.scan(3000)
    plc.tags['%I5.7'] = True  # BLAWER overload -> process fault latch
    plc.scan(100)
    assert plc.process_cfg.Status.Faulted is True
    assert plc.cw.LineFlags & 8  # mirrored to DB3 LineFlags bit 3 for SCADA visibility
    plc.tags['%I5.7'] = False
    plc.scan(1000)
    assert plc.process_cfg.Status.Faulted is True  # GrindReq still held: no operator ack yet
    assert plc.command(12) == 1  # grindStop: falling GrindReq edge acknowledges the fault
    plc.scan(100)
    assert plc.process_cfg.Status.Faulted is False
    assert not (plc.cw.LineFlags & 8)
    plc.stop()


def test_grind_extruder_destination_skips_screw9_and_rejects_bad_argument():
    plc = Scan()
    plc.arm(2)
    plc.process_cfg.AutoProcessEnable = True
    assert plc.command(11, 2) == 2  # Unknown destination argument never starts grinding.
    assert not plc.energized and plc.process_cfg.GrindToExtruder is False
    assert plc.command(11, 1) == 1  # grindStart arg 1 = إكسترودر (extruder destination)
    assert plc.process_cfg.GrindToExtruder is True
    plc.scan(100)
    assert plc.energized == set()  # G16 opens first; SRW_9 never runs toward the extruder.
    plc.scan(3000)
    assert plc.energized == {'GT_16'}
    plc.scan(3000)
    assert plc.energized == {'GT_16', 'SRW_8'}
    plc.scan(3000)
    assert {'GT_16', 'SRW_8', 'SAQ_5', 'SRW_7', 'MIX_2'} == plc.energized
    for _ in range(8):
        plc.scan(3000)
        assert 'SRW_9' not in plc.energized
    assert 'F_MILL_2' in plc.energized
    assert plc.command(12) == 1  # grindStop
    plc.scan(100)
    assert not plc.energized
    plc.stop()


def test_grind_feed_overload_pauses_chain_and_resumes_where_it_stopped():
    plc = Scan()
    plc.arm(2)
    plc.process_cfg.AutoProcessEnable = True
    assert plc.command(11) == 1
    for _ in range(10):
        plc.scan(3000)
    assert 'F_MILL_2' in plc.energized

    # SRW_9 overload (pellet selected): every feed stage and G16 stop; downstream keeps running.
    plc.tags['%I4.2'] = True
    plc.scan(100)
    assert {'SRW_9', 'GT_16', 'SRW_8', 'SAQ_5', 'SRW_7'}.isdisjoint(plc.energized)
    assert {'MIX_2', 'BLAWER', 'MILL_2', 'F_MILL_2'} <= plc.energized
    assert plc.process_cfg.Status.Paused is True and plc.process_cfg.Status.Faulted is False
    plc.tags['%I4.2'] = False
    plc.scan(100)
    assert {'SRW_9', 'GT_16', 'SRW_8', 'SAQ_5', 'SRW_7'} <= plc.energized

    # SRW_8 overload: SAQ_5 and the rest of the feed chain stop too; mixer/mill keep running.
    plc.tags['%I4.1'] = True
    plc.scan(100)
    assert 'SAQ_5' not in plc.energized and 'SRW_7' not in plc.energized
    assert 'MIX_2' in plc.energized and 'MILL_2' in plc.energized
    assert plc.process_cfg.Status.Paused is True
    plc.tags['%I4.1'] = False
    plc.scan(100)
    assert 'SAQ_5' in plc.energized
    assert plc.command(12) == 1
    plc.scan(100)
    assert not plc.energized
    plc.stop()


def test_bridge_derives_dose_proofs_and_site_defaults():
    """Regression: the real FC_DoseRuntimeBridge must hand FB_DoseControl a
    usable Stimulus. Previously FeedbackValid/DriveReady/OutputDisabled were
    never written (FALSE), Capacity/bands/timers were all zero, per-tank
    Medium/Slow/Tolerance were zero and Closed[] was never driven, so every
    automatic dosing start faulted at step 0 on the real PLC (FaultCode
    2/10/4) while scan tests stubbed Result.Done by hand."""
    from receiving_scan_harness import Instance
    plc = Scan()
    plc.tags['FC_DoseRuntimeBridge'] = Instance(plc, 'FC_DoseRuntimeBridge')
    captured = {}

    def fake_dose_instance(**kwargs):
        captured.update(kwargs)
        captured['Closed'] = list(plc.dose_runtime.Stimulus.Closed)
        captured['OutputDisabled'] = plc.dose_runtime.Stimulus.OutputDisabled
        return dict(SelectK=list(plc.dose_runtime.Result.SelectK),
                    RunReq=plc.dose_runtime.Result.RunReq, SelA=False, SelB=False,
                    Done=False, StepNo=0, BinNo=0, FaultCode=0,
                    Actual_g=[0]*11, Error_g=[0]*11, ObservedFlight_g=[0]*11,
                    AppliedFlight_g=[0]*11, LearnedFlight_g=[0]*11,
                    LearnCount=[0]*11, NetBatch_g=0)

    plc.tags['DB_DoseInstance'] = fake_dose_instance
    stim = plc.dose_runtime.Stimulus
    stim.Closed = [False]*11
    stim.Tolerance_g = [0]*11
    stim.Target_g = [0]*11
    stim.Flight_g = [0]*11
    stim.LearnEnable = [False]*11
    stim.ProfileID = [0]*11
    bst = plc.tags['DB_BST106']
    bst.Valid = True
    bst.Fresh = True
    bst.Weight_g = 12345
    plc.status.Armed = True
    plc.cw.ReviewMode = 2
    plc.cw.OrderTarget_g[3] = 60000
    plc.dose_runtime.Result.SelectK[3] = True  # previous cycle selected tank 3

    plc.tags['FC_DoseRuntimeBridge']()
    assert captured['FeedbackValid'] is True and captured['DriveReady'] is True
    assert captured['LearnPermit'] is True and captured['Division_g'] == 10
    assert captured['LearnEnable'][3] is True and captured['ProfileID'][3] == 3
    assert captured['Permit'] is True and captured['ScaleOK'] is True
    assert captured['Fresh'] is True and captured['Gross_g'] == 12345
    assert captured['Capacity_g'] == 1500000
    assert captured['EmptyBand_g'] == 20000 and captured['StableBand_g'] == 2000
    assert captured['MaxGap'] == 5000 and captured['ConfirmTime'] == 2000
    assert captured['MinSettle'] == 3000
    assert captured['MaxDose'] == 1200000 and captured['MaxStep'] == 1260000
    assert captured['MediumRemain_g'][3] == 100000
    assert captured['SlowRemain_g'][3] == 20000
    assert captured['Tolerance_g'][3] == 5000
    assert captured['MediumRemain_g'][4] == 100000  # defaults fill every tank
    assert captured['Closed'][3] is True
    assert sum(1 for c in captured['Closed'][1:11] if c) == 1
    assert captured['OutputDisabled'] is True  # RunReq was False last cycle

    # DTS1 settings streamed from SCADA (DB3) override the bridge defaults.
    plc.cw.DoseSettingsMagic = 0x44545331
    plc.cw.DoseSetMedium_g = [0]*11
    plc.cw.DoseSetMedium_g[3] = 80000
    plc.cw.DoseSetSlow_g = [0]*11
    plc.cw.DoseSetSlow_g[3] = 15000
    plc.cw.DoseSetFlight_g = [0]*11
    plc.cw.DoseSetFlight_g[3] = 2500
    plc.cw.DoseSetTolerance_g = [0]*11
    plc.cw.DoseSetTolerance_g[3] = 7000
    plc.tags['FC_DoseRuntimeBridge']()
    assert captured['MediumRemain_g'][3] == 80000
    assert captured['SlowRemain_g'][3] == 15000
    assert captured['Flight_g'][3] == 2500
    assert captured['Tolerance_g'][3] == 7000
    assert captured['ProfileID'][3] == 2503  # flight-default change resets the learned profile
    assert captured['MediumRemain_g'][4] == 100000  # untouched tanks keep defaults

    # Dosing energized last cycle: power is on, selection feedback stays.
    plc.dose_runtime.Result.RunReq = True
    plc.tags['FC_DoseRuntimeBridge']()
    assert captured['OutputDisabled'] is False
    assert captured['Closed'][3] is True

    # A manual TK_2 command (channel 8) also drives its Closed feedback.
    plc.dose_runtime.Result.RunReq = False
    plc.dose_runtime.Result.SelectK[3] = False
    plc.status.ManualRun[8] = True
    plc.tags['FC_DoseRuntimeBridge']()
    assert captured['Closed'][2] is True
    assert captured['OutputDisabled'] is False
