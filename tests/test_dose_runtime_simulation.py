"""End-to-end automatic dosing simulation against the REAL translated SCL.

Runs the full FC_LineControlCycle (FB_BSTPoll + FC_BST106 + supervisor +
FC_DoseRuntimeBridge + FB_DoseControl + FB_ProcessLineSequence + outputs)
with a simulated physical layer behind DB_BST106: RTU load/read handshakes,
a weigh hopper, and feeder screws whose material takes a fixed transit time
to land. That in-transit mass is the true flight weight the dose FB must
learn, per tank.

Verified behaviours:
  * speed 3 until remaining crosses SP1 (Medium), speed 2 until SP2 (Slow),
    speed 1 until the applied flight weight, then cut;
  * the learned flight is corrected by half the dose error of each successful
    batch, so the actual weight converges to the target within a few batches;
  * errors outside the manual plausible window [err_low, err_high] are ignored
    as outliers, and each correction can be clamped by the manual corr_max;
  * learning commits per completed bin even if the batch then faults on
    tolerance (12), so tight tolerances still converge;
  * a dose fault recovers through a reset pulse at step 910 and the sequence
    retries automatically (fault 11 while the weigher is non-empty);
  * a changed DTS1 flight default reseeds the learned profile
    (ProfileID = flight_default + tank);
  * invalid DTS1 ordering faults 10 in the FB; a BST load handshake that
    never completes leaves FormatVerified FALSE and dosing faults 2;
  * a slow load handshake recovers through poll phase 90 -> 0 retry.
"""

from collections import deque

from receiving_scan_harness import Scan
from pluto_scada.plc import line_control as chg
from pluto_scada.services import dose_settings as svc

DT_MS = 100
RATES_GS = {1: 1200, 2: 3000, 3: 6000}          # feeder screw delivery per speed
TRANSIT_MS = {1: 2600, 2: 1300}                 # screw -> hopper transit (true flight)
TRUE_FLIGHT_G = {k: RATES_GS[1] * TRANSIT_MS[k] / 1000.0 for k in TRANSIT_MS}  # TK1 3120 · TK2 1560
TK_OUTPUT = {1: '%Q2.6', 2: '%Q2.7', 3: '%Q3.0', 4: '%Q3.1', 5: '%Q3.2',
             6: '%Q3.3', 7: '%Q3.4', 8: '%Q3.5', 9: '%Q3.6', 10: '%Q3.7'}
GT14_OUTPUT = '%Q7.5'


class Plant:
    """Physical layer: hopper, in-transit material pipelines, RTU handshakes."""

    def __init__(self, sim, *, load_delay_scans=2, load_never=False):
        self.sim = sim
        self.hopper_g = 0.0
        self.pipe = {k: deque() for k in TRANSIT_MS}  # [due_ms, grams] chunks
        self.load_delay_scans = load_delay_scans
        self.load_never = load_never
        self._load_busy = False
        self._load_due = 0
        self._loads_seen = 0
        self._read_busy = False
        self._read_due = 0
        self._prev_read_req = False
        self.zero_offset_g = 0.0  # device-side fine-zero offset (Operation 0xA50D)
        self.write_error = False
        self.write_never = False
        self._write_busy = False
        self._write_due = 0
        self._prev_write_req = False

    def hardware(self):
        bst = self.sim.tags['DB_BST106']
        now = self.sim.now
        if self.load_never:
            bst.LoadDone = False
            bst.LoadBusy = bool(bst.LoadReq)
        else:
            if bst.LoadReq and not self._load_busy and not bst.LoadDone:
                # The configured delay applies to the first load only (slow startup).
                delay = self.load_delay_scans if self._loads_seen == 0 else 2
                self._loads_seen += 1
                self._load_busy = True
                self._load_due = now + delay * DT_MS
                bst.LoadBusy = True
            if self._load_busy and now >= self._load_due:
                self._load_busy = False
                bst.LoadBusy = False
                bst.LoadDone = True
        # MB read: REQ rising edge starts the exchange and resets DONE (CM semantics).
        if bst.ReadReq and not self._prev_read_req and not self._read_busy:
            self._read_busy = True
            self._read_due = now + 2 * DT_MS
            bst.ReadBusy = True
            bst.ReadDone = False
        if self._read_busy and now >= self._read_due:
            self._read_busy = False
            bst.ReadBusy = False
            wobble_g = ((now // DT_MS * 37) % 5 - 2) * 10  # deterministic ±20 g display noise
            raw = max(0, int(round((self.hopper_g - self.zero_offset_g + wobble_g) / 10)))
            raw32 = raw & 0xFFFFFFFF
            bst.Registers[0] = (raw32 >> 16) & 0xFFFF
            bst.Registers[1] = raw32 & 0xFFFF
            bst.Registers[4] = 0x2000  # status X13 = stable
            bst.ReadDone = True
        self._prev_read_req = bool(bst.ReadReq)
        # MB write (zero pulse): REQ rising edge starts FC06 to the Operation register.
        if bst.WriteReq and not self._prev_write_req and not self._write_busy:
            self._write_busy = True
            self._write_due = now + 2 * DT_MS
            bst.WriteBusy = True
            bst.WriteDone = False
            bst.WriteError = False
        if self._write_busy and now >= self._write_due and not self.write_never:
            self._write_busy = False
            bst.WriteBusy = False
            if self.write_error:
                bst.WriteError = True
                bst.WriteStatus = 0x8100
            else:
                bst.WriteDone = True
                if bst.ZeroCmdWord == 0xA50D:
                    self.zero_offset_g = self.hopper_g
        self._prev_write_req = bool(bst.WriteReq)

    def step(self):
        sim = self.sim
        res = sim.dose_runtime.Result
        now = sim.now
        for tank, transit in TRANSIT_MS.items():
            if sim.tags[TK_OUTPUT[tank]] and res.RunReq and res.SelectK[tank]:
                speed = 3 if res.SelB else 2 if res.SelA else 1
                self.pipe[tank].append([now + transit, RATES_GS[speed] * DT_MS / 1000.0])
            while self.pipe[tank] and self.pipe[tank][0][0] <= now:
                self.hopper_g += self.pipe[tank].popleft()[1]
        if sim.tags[GT14_OUTPUT]:
            self.hopper_g = max(0.0, self.hopper_g - 40000 * DT_MS / 1000.0)
        self.hardware()


class Rig:
    """Real-translated-PLC Scan with the plant stepping after every cycle."""

    def __init__(self, *, load_delay_scans=2, load_never=False, warmup=True):
        self.sim = Scan(real_dose=True, real_bst=True)
        self.plant = Plant(self.sim, load_delay_scans=load_delay_scans, load_never=load_never)
        self.batches = []
        self.speed_log = []  # (batch_index, bin, speed, hopper_g) at each speed change in step 40
        self.fault_seen = 0
        self.fault_codes = set()
        self._prev_done = False
        self._prev_speed = None
        cfg = self.sim.process_cfg
        cfg.Mix1DryTime = 6000
        cfg.MixerDumpOpenTime = 3000
        cfg.MixerDumpCloseTime = 2000
        cfg.MixerDumpCycles = 2
        cfg.StageStartDelay = 2000
        stim = self.sim.dose_runtime.Stimulus
        stim.ConfirmTime = 800   # site-tuned values the bridge preserves (> 0)
        stim.MinSettle = 1200
        self._orig_scan = self.sim.scan
        self.sim.scan = self._wrapped_scan
        if warmup:
            bst = self.sim.tags['DB_BST106']
            assert self.run_until(lambda: bst.LinkHealthy and bst.Valid, 60), \
                f'BST poll never became healthy: phase={bst.PollPhase} verified={bst.FormatVerified}'

    def _wrapped_scan(self, elapsed=1, pulse=True):
        self._orig_scan(elapsed, pulse=pulse)
        self._observe()
        self.plant.step()

    def _observe(self):
        res = self.sim.dose_runtime.Result
        if res.StepNo >= 900 and res.FaultCode:
            self.fault_seen = res.FaultCode
            self.fault_codes.add(res.FaultCode)
        if res.Done and not self._prev_done:
            self.batches.append({
                'actual': list(res.Actual_g), 'error': list(res.Error_g),
                'learned': list(res.LearnedFlight_g), 'applied': list(res.AppliedFlight_g),
                'learn_count': list(res.LearnCount), 'observed': list(res.ObservedFlight_g),
            })
        self._prev_done = bool(res.Done)
        if res.StepNo == 40:
            speed = 3 if res.SelB else 2 if res.SelA else 1
            if speed != self._prev_speed:
                self.speed_log.append((len(self.batches), res.BinNo, speed, int(self.plant.hopper_g)))
                self._prev_speed = speed
        else:
            self._prev_speed = None

    def step(self, scans=1):
        for _ in range(scans):
            self.sim.scan(DT_MS)

    def run_until(self, predicate, max_seconds):
        for _ in range(int(max_seconds * 1000 / DT_MS)):
            self.step()
            if predicate():
                return True
        return False

    def start_order(self, targets_g, planned, *, arm=False):
        cw = self.sim.cw
        cw.OrderTarget_g = [0] + [targets_g.get(k, 0) for k in range(1, 11)]
        cw.OrderPlannedBatches = planned
        cw.OrderDoneBatches = 0
        if arm:
            self.sim.arm(2)
        assert self.sim.command(9) == 1  # doseMixStart

    def run_order(self, planned, max_seconds=1500):
        ok = self.run_until(
            lambda: self.sim.cw.OrderDoneBatches >= planned
            and not self.sim.process_cfg.Status.Running, max_seconds)
        assert ok, (f'order did not finish: done={self.sim.cw.OrderDoneBatches} '
                    f'batches={len(self.batches)} fault_seen={self.fault_seen} '
                    f'step={self.sim.dose_runtime.Result.StepNo} '
                    f'code={self.sim.dose_runtime.Result.FaultCode} hopper={self.plant.hopper_g:.0f}')

    def speed_sequence(self, batch, tank):
        return [(speed, hopper) for (b, k, speed, hopper) in self.speed_log
                if b == batch and k == tank]


def apply_dts1(sim, rows):
    """Stream a DTS1 payload exactly as the SCADA manager packs it."""
    payload = chg.DOSE_SETTINGS_WIRE.pack(
        chg.DOSE_SETTINGS_MAGIC,
        *[r['medium_g'] for r in rows], *[r['slow_g'] for r in rows],
        *[r['flight_g'] for r in rows], *[r['tolerance_g'] for r in rows])
    decoded = chg.decode_dose_settings(payload)
    sim.cw.DoseSettingsMagic = int.from_bytes(chg.DOSE_SETTINGS_MAGIC, 'big')
    sim.cw.DoseSetMedium_g = [0] + decoded['medium_g']
    sim.cw.DoseSetSlow_g = [0] + decoded['slow_g']
    sim.cw.DoseSetFlight_g = [0] + decoded['flight_g']
    sim.cw.DoseSetTolerance_g = [0] + decoded['tolerance_g']
    learn = chg.DOSE_LEARN_WIRE.pack(
        chg.DOSE_LEARN_MAGIC,
        *[r.get('err_low_g', -10000) for r in rows], *[r.get('err_high_g', 10000) for r in rows],
        *[r.get('corr_max_g', 0) for r in rows])
    learned = chg.decode_dose_learn_settings(learn)
    sim.cw.DoseLearnMagic = int.from_bytes(chg.DOSE_LEARN_MAGIC, 'big')
    sim.cw.DoseLearnErrLow_g = [0] + learned['err_low_g']
    sim.cw.DoseLearnErrHigh_g = [0] + learned['err_high_g']
    sim.cw.DoseLearnCorrMax_g = [0] + learned['corr_max_g']


def test_dosing_learns_flight_over_batches_with_bridge_defaults():
    rig = Rig()
    rig.start_order({1: 150000, 2: 80000}, planned=7, arm=True)
    rig.run_order(7)

    assert rig.fault_seen == 0
    assert len(rig.batches) == 7
    stim = rig.sim.dose_runtime.Stimulus
    assert stim.MediumRemain_g[1] == 100000 and stim.SlowRemain_g[1] == 20000  # bridge defaults, no DTS1
    assert stim.Flight_g[1] == 0 and stim.ProfileID[1] == 1

    # TK1: true flight 3120 g learned from a 0 default over 7 batches.
    errs1 = [b['error'][1] for b in rig.batches]
    assert 2400 <= errs1[0] <= 4400, errs1
    assert errs1[0] > errs1[-1] + 1500, errs1
    assert abs(errs1[3]) < 700, errs1  # half-error law: converged by batch 4
    assert abs(errs1[-1]) < 900, errs1
    assert 2100 <= rig.batches[-1]['learned'][1] <= 3700
    assert rig.batches[-1]['learn_count'][1] == 7
    assert [s for s, _ in rig.speed_sequence(0, 1)] == [3, 2, 1]

    # TK2: true flight 1560 g.
    errs2 = [b['error'][2] for b in rig.batches]
    assert 900 <= errs2[0] <= 2600, errs2
    assert abs(errs2[1]) < 900, errs2
    assert abs(errs2[-1]) < 800, errs2
    assert 800 <= rig.batches[-1]['learned'][2] <= 2400
    assert rig.batches[-1]['learn_count'][2] == 7

    bst = rig.sim.tags['DB_BST106']
    assert bst.Valid is True and bst.LinkHealthy is True and bst.FormatVerified is True
    assert abs(bst.Weight_g - rig.plant.hopper_g) <= 1500


def test_dts1_thresholds_and_flight_default_reseed():
    rig = Rig()
    rows = svc.defaults()
    rows[0].update(medium_g=60000, slow_g=15000, flight_g=2500, tolerance_g=4000)   # TK1 · SP1/SP2
    rows[1].update(medium_g=40000, slow_g=10000, flight_g=1000, tolerance_g=3000)   # TK2
    apply_dts1(rig.sim, rows)
    rig.start_order({1: 150000, 2: 80000}, planned=4, arm=True)
    rig.run_order(4)

    assert rig.fault_seen == 0
    assert len(rig.batches) == 4
    stim = rig.sim.dose_runtime.Stimulus
    assert (stim.MediumRemain_g[1], stim.SlowRemain_g[1], stim.Flight_g[1], stim.Tolerance_g[1]) \
        == (60000, 15000, 2500, 4000)
    assert stim.ProfileID[1] == 2501

    # Speed 3 -> 2 at SP1 (60 kg remaining of 150 kg), 2 -> 1 at SP2 (15 kg remaining).
    seq1 = rig.speed_sequence(0, 1)
    assert [s for s, _ in seq1] == [3, 2, 1], seq1
    assert 89500 <= seq1[1][1] <= 96000, seq1   # dosed ≈ 90 kg when speed drops to 2
    assert 134500 <= seq1[2][1] <= 138500, seq1  # dosed ≈ 135 kg when speed drops to 1
    # TK2 rides on TK1's hopper base (≈150 kg): 3->2 at +40 kg, 2->1 at +70 kg.
    seq2 = rig.speed_sequence(0, 2)
    assert [s for s, _ in seq2] == [3, 2, 1], seq2
    assert 189000 <= seq2[1][1] <= 196000, seq2
    assert 219000 <= seq2[2][1] <= 225000, seq2

    errs1 = [b['error'][1] for b in rig.batches]
    assert -600 <= errs1[0] <= 2200, errs1  # default 2500 g vs true ≈3120 g
    assert abs(errs1[-1]) < 700, errs1
    assert 2400 <= rig.batches[-1]['learned'][1] <= 3900
    assert rig.batches[-1]['learn_count'][1] == 4

    # Changing TK1's flight default reseeds learning (ProfileID 2501 -> 5001).
    rows[0]['flight_g'] = 5000
    apply_dts1(rig.sim, rows)
    rig.step(3)
    assert rig.sim.dose_runtime.Stimulus.ProfileID[1] == 5001
    rig.start_order({1: 150000, 2: 80000}, planned=3)
    assert rig.run_until(lambda: rig.sim.dose_runtime.Result.StepNo >= 40, 300)
    assert rig.sim.dose_runtime.Result.AppliedFlight_g[1] == 5000  # reseeded, not the old learned value
    rig.run_order(3)

    assert rig.fault_seen == 0
    assert len(rig.batches) == 7
    after = rig.batches[4]  # first batch after the default change
    assert -2800 <= after['error'][1] <= -900, after['error']
    assert after['learn_count'][1] == 1
    assert 3800 <= after['learned'][1] <= 4600  # 5000 default corrected by half the −1660 g-class error
    assert rig.batches[-1]['learn_count'][1] == 3
    assert abs(rig.batches[5]['error'][1]) < 1400  # halving toward the target after reseed
    assert abs(rig.batches[-1]['error'][1]) < abs(after['error'][1])


def test_invalid_dts1_ordering_faults_10_and_never_completes():
    rig = Rig()
    rows = svc.defaults()
    # SCADA validation rejects this ordering; inject raw PLC fields to prove the FB guard.
    rows[0].update(medium_g=15000, slow_g=60000, flight_g=1000, tolerance_g=4000)
    apply_dts1(rig.sim, rows)
    rig.start_order({1: 150000}, planned=1, arm=True)
    assert rig.run_until(lambda: rig.fault_seen == 10, 180)
    assert rig.batches == []
    assert rig.sim.command(10) == 1  # doseMixStop
    rig.step(200)
    assert rig.batches == [] and rig.sim.cw.OrderDoneBatches == 0


def test_slow_bst_load_handshake_recovers_through_poll_retry():
    rig = Rig(load_delay_scans=70)  # 7 s load vs the poll's 5 s load deadline
    bst = rig.sim.tags['DB_BST106']
    assert bst.FormatVerified is True and bst.Valid is True
    rig.start_order({1: 30000}, planned=1, arm=True)
    rig.run_order(1, max_seconds=600)
    assert rig.fault_seen == 0
    assert len(rig.batches) == 1
    assert 1800 <= rig.batches[0]['error'][1] <= 5000  # default flight 0, tolerance 5000: no fault 12


def test_dead_bst_load_blocks_dosing_with_fault_2():
    rig = Rig(load_never=True, warmup=False)  # poll can never verify the format
    rig.start_order({1: 30000}, planned=1, arm=True)
    assert rig.run_until(lambda: rig.fault_seen == 2, 600)
    bst = rig.sim.tags['DB_BST106']
    assert bst.FormatVerified is False and bst.Valid is False
    assert rig.batches == []
    assert rig.sim.command(10) == 1


def test_learning_ignores_outlier_errors_outside_manual_window():
    rig = Rig()
    rows = svc.defaults()
    rows[0].update(err_low_g=-1000, err_high_g=2000, flight_g=0, medium_g=100000, slow_g=20000)  # TK1: the ~+3.7 kg first error is an outlier here
    apply_dts1(rig.sim, rows)
    rig.start_order({1: 150000}, planned=3, arm=True)
    rig.run_order(3)
    assert rig.fault_seen == 0  # batches succeed (within tolerance) but learning is ignored
    assert len(rig.batches) == 3
    assert all(b['error'][1] > 3000 for b in rig.batches)
    assert all(b['learned'][1] == 0 for b in rig.batches)
    assert all(b['learn_count'][1] == 0 for b in rig.batches)


def test_learning_correction_limit_clamps_each_batch_step():
    rig = Rig()
    rows = svc.defaults()
    rows[0].update(corr_max_g=300, flight_g=0, medium_g=100000, slow_g=20000)  # manual per-batch correction cap for TK1
    apply_dts1(rig.sim, rows)
    rig.start_order({1: 150000}, planned=3, arm=True)
    rig.run_order(3)
    assert rig.fault_seen == 0
    assert rig.batches[0]['learned'][1] == 300  # half of +3730 clamped to the manual cap
    assert rig.batches[0]['learn_count'][1] == 1
    assert rig.batches[1]['learned'][1] == 600
    assert rig.batches[1]['learn_count'][1] == 2


def test_learning_commits_even_when_tolerance_faults_batch():
    rig = Rig()
    rows = svc.defaults()  # bridge StableBand default (2000 g) must not block a 300 g tolerance
    rows[0].update(tolerance_g=300, flight_g=0, medium_g=100000, slow_g=20000)  # tight tolerance: early attempts fault 12 until flight converges
    apply_dts1(rig.sim, rows)
    rig.start_order({1: 150000}, planned=1, arm=True)
    for _attempt in range(10):
        rig.fault_seen = 0
        assert rig.run_until(lambda: rig.fault_seen or rig.batches, 300), 'attempt stalled'
        if rig.batches:
            break
        # operator dumps the faulted (overweight) weigher contents; the sequence
        # auto-retries the dose with the flight learned from the faulted attempt
        rig.plant.hopper_g = 0.0
        for pipe in rig.plant.pipe.values():
            pipe.clear()
        rig.step(5)
    assert 12 in rig.fault_codes  # early attempts faulted on tolerance...
    assert rig.batches  # ...but per-bin learning committed, so dosing converged
    assert abs(rig.batches[-1]['error'][1]) <= 400
    assert 2400 <= rig.batches[-1]['learned'][1] <= 3900


def test_device_zero_pulse_zeroes_counter_and_clears_plc_tare():
    rig = Rig()
    bst = rig.sim.tags['DB_BST106']
    rig.plant.hopper_g = 3000.0  # residual load the device itself must absorb
    bst.Tare_g = 1500            # stale PLC tare from before
    bst.ZeroReq = True
    assert rig.run_until(lambda: not bst.ZeroPending and bst.Tare_g == 0, 10)
    assert rig.plant.zero_offset_g == 3000.0
    assert abs(bst.Weight_g) <= 100  # display wobble only


def test_device_zero_write_error_falls_back_to_plc_tare():
    rig = Rig()
    rig.plant.write_error = True
    bst = rig.sim.tags['DB_BST106']
    rig.plant.hopper_g = 3000.0
    bst.ZeroReq = True
    assert rig.run_until(lambda: not bst.ZeroPending and bst.Tare_g != 0, 10)
    assert 2900 <= bst.Tare_g <= 3100
    assert rig.plant.zero_offset_g == 0.0
