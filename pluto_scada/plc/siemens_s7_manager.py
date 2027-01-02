"""Single-process Siemens session: CHG1 controls and legacy commissioning transports."""
import asyncio
import struct
import secrets
import csv
from contextlib import asynccontextmanager, suppress
from functools import lru_cache
from pathlib import Path
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import IPv4Address
from typing import Callable
from pydantic import BaseModel, Field
from pluto_scada.plc import line_control as chg, tank_settings as tks
from pluto_scada.plc.line_control import SCADA_DB

KEY = 'commissioning_s7_profile'
SNAPSHOT_MAX_AGE = 1.8
PENDING_GRACE_SECONDS = 1.2  # supervisor answers within a scan; longer pending = orphaned packet
DECISION_WAIT_SECONDS = 3.0  # own budget for the decision echo after the packet is sent
DISPLAY_SAMPLE_INTERVAL = .2
CPU_STATE_CACHE_SECONDS = 2.0  # display samples only; command/renewal paths always re-check RUN
HEARTBEAT_INTERVAL = .9
RENEWAL_TICK = .2
PLC_WATCHDOG_SECONDS = 5  # Same limit as FB_LineSupervisor; SCADA cannot extend it.
log = logging.getLogger('pluto.s7')


class Profile(BaseModel):
    enabled: bool = False
    ip: IPv4Address = IPv4Address('192.168.0.1')
    port: int = Field(102, ge=1, le=65535)
    rack: int = Field(0, ge=0, le=7)
    slot: int = Field(1, ge=0, le=31)


class Pulse(BaseModel):
    address: str = Field(pattern=r'^M[0-9]{1,4}\.[0-7]$')
    duration: int = Field(300, ge=200, le=500)
    target: Profile


@lru_cache(maxsize=1)
def line_protections():
    path = Path(__file__).resolve().parents[2] / 'plc' / 'current' / 'mapping' / 'IO.csv'
    with path.open(encoding='utf-8-sig') as stream:
        tags = {r['PDF_label'].lower(): r['Address'] for r in csv.DictReader(stream)}
    return {q: None if name.startswith('gt_') or name in ('sarena','q_siren_2') else tags[name + '_ov']
            for name, q in tags.items() if q.startswith('%Q')}


class SequenceRejected(ValueError):
    """Command inhibited before submission or by a matching decision."""


class ControllerNotRunning(RuntimeError):
    """The controller did not report RUN; do not carry a lease across this state."""


@dataclass(frozen=True)
class LineDecision:
    sequence: int
    sent_at: float
    mode: int
    stop_token: int
    resynced_from: int | None = None  # orphaned pending packet sequence adopted during resync


@dataclass
class LineLease:
    operator: str
    decision: LineDecision
    authorized: Callable[[], bool]
    sent_at: float | None = None
    last_error: str | None = None

    @property
    def deadline(self):
        # Count from the write, not the later arrival of its S7 acknowledgement.
        last = self.sent_at if self.sent_at is not None else self.decision.sent_at
        return last + PLC_WATCHDOG_SECONDS


class Session:
    def __init__(self):
        self.profile = Profile()
        self.lock = asyncio.Lock()
        self.worker = ThreadPoolExecutor(1)
        self.client = None
        self.cw_db = SCADA_DB
        # Bumped on every fresh snap7 connection; the runtime re-streams saved
        # DTS1/DTS2/PRC1 extension blocks once per epoch (PLC-restart restore).
        self.connect_epoch = 0
        self._last_magic_raw = ''
        self._cw_probe_at = float('-inf')
        self._display_error = None
        self._last_monitor_error = None
        self._wide_read_ok = None
        self._cpu_run_at = float('-inf')
        self.block_modbus = False
        self.closing = False
        self.snapshot_cache = None
        self._display_task: asyncio.Task | None = None
        self._renewal_waiting = False
        self.stop_waiters = 0
        self.line_epoch = secrets.randbits(48)
        self._command_samples: dict[int, float] = {}
        self.recent_requests = {}
        self.manual_not_before = 0.0
        self.bench_owner = None
        self.line_lease: LineLease | None = None
        self.display_degraded = False

    @property
    def priority_work_waiting(self):
        return bool(self.stop_waiters or self._renewal_waiting)

    @property
    def line_operator(self):
        lease = self.line_lease
        if lease is not None and not self.closing and time.monotonic() < lease.deadline:
            return lease.operator
        return None

    def grant_line(self, operator, decision, authorized):
        # Only an acknowledged explicit Start can create a lease, never a read.
        self.revoke_line('new Start acknowledged')
        self.line_lease = LineLease(operator, decision, authorized)
        log.info('S7 line renewal started: operator=%s target=%s:%s start=%s',
                 operator, self.profile.ip, self.profile.port, decision.sequence)

    def revoke_line(self, reason):
        lease, self.line_lease = self.line_lease, None
        if lease is not None:
            log.info('S7 line renewal ended: %s; operator=%s target=%s:%s start=%s; field state requires PLC readback',
                     reason, lease.operator, self.profile.ip, self.profile.port, lease.decision.sequence)

    def _lease_live(self, lease):
        if self.line_lease is not lease or self.closing or self.stop_waiters:
            return False
        if not self.profile.enabled:
            self.revoke_line('controller disabled')
            return False
        if time.monotonic() >= lease.deadline:
            self.revoke_line(f'no confirmed renewal within PLC watchdog interval ({lease.last_error or "runtime/S7 delay"})')
            return False
        return True

    async def maintain_line(self):
        """One Runtime tick, independent of F1, including its read/response quality."""
        lease = self.line_lease
        if lease is None or not self._lease_live(lease):
            return
        if lease.sent_at is not None and time.monotonic() - lease.sent_at < HEARTBEAT_INTERVAL:
            return
        try:
            # No SQLite work holds the S7 lock or blocks the Runtime event loop.
            authorized = await asyncio.wait_for(asyncio.to_thread(lease.authorized),
                                                timeout=max(0, lease.deadline - time.monotonic()))
        except Exception as exc:
            self._renewal_failed(lease, f'operator authorization unavailable ({type(exc).__name__})')
            return
        if not self._lease_live(lease):
            return
        if not authorized:
            self.revoke_line('operator authorization ended')
            self.invalidate_line()
            return
        self._renewal_waiting = True
        try:
            async with self.lock:
                if not self._lease_live(lease):
                    return
                deadline = min(lease.deadline, time.monotonic() + SNAPSHOT_MAX_AGE)
                try:
                    sent_at = await self.run(self.renew_charge_line, deadline, lease.decision)
                except (ControllerNotRunning, SequenceRejected) as exc:
                    self.revoke_line(str(exc))
                    self.invalidate_line()
                except Exception as exc:
                    self.invalidate_line()
                    self._renewal_failed(lease, f'S7 renewal failed ({type(exc).__name__})')
                else:
                    # Do not revive an expired lease on a late or ambiguous write.
                    if self._lease_live(lease):
                        lease.sent_at = sent_at
                        if lease.last_error:
                            log.info('S7 line renewal recovered before watchdog expiry')
                            lease.last_error = None
        finally:
            self._renewal_waiting = False

    def _renewal_failed(self, lease, reason):
        if self.line_lease is lease:
            if not lease.last_error:
                log.warning('S7 line renewal interrupted: %s', reason)
            lease.last_error = reason
            self._lease_live(lease)

    @asynccontextmanager
    async def command_slot(self, *, stop=False):
        self.stop_waiters += int(stop)
        try:
            async with self.lock:
                yield
        finally:
            self.stop_waiters -= int(stop)

    def cached_display(self):
        cache = self.snapshot_cache
        if cache and time.monotonic() - cache[0] < DISPLAY_SAMPLE_INTERVAL:
            return cache[1]
        return None

    async def display_line(self):
        # At most one display sample in the worker/lock queue, even with many HMIs.
        if (cached := self.cached_display()) is not None:
            return cached
        if self._display_task is None:
            self._display_task = asyncio.create_task(self._sample_display())
            # A client may time out while snap7 is still inside a read. Consume
            # the already logged read error even if all HTTP waiters have left.
            self._display_task.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        return await asyncio.shield(self._display_task)

    async def _sample_display(self):
        try:
            while True:
                async with self.lock:
                    if self.closing or not self.profile.enabled:
                        raise IOError('S7 controller unavailable')
                    # If queued before a Stop or due renewal, yield to it instead
                    # of starting another non-preemptible snap7 read.
                    if not self.stop_waiters and not self._renewal_waiting:
                        return await self.shared_line()
        finally:
            self._display_task = None

    async def run(self, fn, *args):
        pending = asyncio.get_running_loop().run_in_executor(self.worker, fn, *args)
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError:
            # Cancelling an HTTP/task waiter cannot interrupt a native S7 call.
            # Retain serialization until it finishes; never resubmit the operation.
            with suppress(Exception):
                await pending
            raise

    def invalidate_line(self):
        self.bench_owner = None
        self.snapshot_cache = None
        self._command_samples.clear()
        self.line_epoch += 1

    def command_deadline(self, epoch, sampled_at):
        if epoch != self.line_epoch or not self.snapshot_cache or sampled_at not in self._command_samples:
            return None
        deadline = self._command_samples[sampled_at] + SNAPSHOT_MAX_AGE
        return deadline if time.monotonic() < deadline else None

    async def shared_line(self, *, fresh=False):
        # Caller holds the S7 lock. Keep an observation failure separate from ownership.
        if not fresh and (cached := self.cached_display()) is not None:
            return cached
        now = time.monotonic()
        sampled_at = int(time.time()*1000)
        try:
            image, kg, monitor = await self.run(self.monitor_snapshot)
            if time.monotonic() - now >= SNAPSHOT_MAX_AGE:
                raise TimeoutError('STALE')
        except Exception as exc:
            if isinstance(exc, ControllerNotRunning):
                self.revoke_line('PLC not in RUN')
            self.invalidate_line()  # Old display samples cannot authorize commands.
            elapsed_ms = round((time.monotonic() - now) * 1000)
            self._display_status(
                f"{type(exc).__name__} after {elapsed_ms}ms: {str(exc)[:200]}",
                key=f"{type(exc).__name__}:{str(exc)[:200]}")
            raise
        if monitor is None:
            detail = getattr(self, '_last_monitor_error', None)
            status = f'DB{self.cw_db} status unavailable'
            self._display_status(f'{status} ({detail})' if detail else status)
        else:
            self._display_status(None)
        if monitor is None:
            self.invalidate_line()  # A partial frame is display only.
        if self.line_lease is not None:
            if time.monotonic() >= self.line_lease.deadline:
                self.revoke_line('no confirmed renewal within PLC watchdog interval')
            elif monitor is not None and (not monitor.get('lineControl') or not monitor['armed'] or monitor['alarm'] == 1):
                self.revoke_line('PLC reports stopped, emergency or changed protocol')
        data = dict(image=image, weightKg=kg, monitor=monitor, quality='LIVE' if monitor is not None else 'PARTIAL',
                    ip=str(self.profile.ip), port=self.profile.port, rack=self.profile.rack,
                    slot=self.profile.slot, protocol=('CHG1' if monitor.get('lineControl') else 'MRK1' if monitor.get('marker') else 'LMP2' if monitor.get('dualHorn') else 'LMP1' if monitor.get('lamps') else 'QBT2' if monitor.get('watchdog') else 'QBT1' if monitor.get('bench') else 'REQ2') if monitor else None,
                    epoch=self.line_epoch, sampledAt=sampled_at)
        self.snapshot_cache = now, data
        if monitor is not None:
            cutoff = time.monotonic() - SNAPSHOT_MAX_AGE
            self._command_samples = {stamp: started for stamp, started in self._command_samples.items()
                                     if started > cutoff}
            self._command_samples.setdefault(sampled_at, now)
        return data

    def _display_status(self, error, key=None):
        # Log once per distinct failure: the displayed text may carry a fresh
        # elapsed time on every retry, so dedupe on the stable key instead.
        error = str(error)[:240] if error else None
        dedupe = str(key)[:240] if key else error
        if error:
            if dedupe != getattr(self, '_display_error_key', None):
                log.warning('S7 display degraded: %s', error)
        elif self.display_degraded:
            log.info('S7 display readback recovered')
        self._display_error = error
        self._display_error_key = dedupe
        self.display_degraded = error is not None

    async def confirm_output(self, output, desired, trip, command_epoch):
        # Yield the lock between reads so that Stop/renewal need not wait for the
        # complete readback loop. Never replay a command on delay.
        deadline = time.monotonic() + SNAPSHOT_MAX_AGE
        for attempt in range(6):
            if attempt:
                await asyncio.sleep(.05)
            async with self.lock:
                if self.closing or self.stop_waiters or command_epoch != self.line_epoch or time.monotonic() >= deadline:
                    raise TimeoutError('READBACK')
                frame = await self.shared_line(fresh=True)
            if time.monotonic() >= deadline:
                raise TimeoutError('READBACK')
            image, monitor = frame['image'], frame['monitor']
            if type(image.get(output)) is not bool or (trip and type(image.get(trip)) is not bool):
                raise IOError('Incomplete process image')
            if (not monitor or monitor['alarm'] == 1 or monitor['mode'] != 1
                    or image.get(trip) or image[output] is desired):
                return frame
        return frame

    def drop_transport(self):
        client, self.client = self.client, None
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                log.debug('S7 disconnect during transport cleanup failed', exc_info=True)

    def close(self, reason='controller profile changed'):
        self.revoke_line(reason)
        self.invalidate_line()
        self.drop_transport()

    def read_snapshot(self):
        image = self.read_line()
        try:
            kg = self._weight(self.client.db_read(self.cw_db, 0, 8))
        except Exception:
            kg = None
        if kg is None and self._detect_cw_db():
            try:
                kg = self._weight(self.client.db_read(self.cw_db, 0, 8))
            except Exception:
                kg = None
        return image, kg

    @staticmethod
    def _weight(data):
        signature, quality, kg = struct.unpack_from('>HHf',data)
        if signature == 0x4357 and quality == 1 and -1500 <= kg <= 1500:
            return round(kg, 2)
        return None

    def _read_block(self):
        return self.client.db_read(self.cw_db, 0, 38)

    def _charge_state(self):
        return chg.decode_extension(self.client.db_read(self.cw_db, chg.EXT_START, chg.EXT_SIZE))

    def _complete_monitor(self, data, *, allow_ext_fallback=True):
        state = self._decode_monitor(data[:38])
        if state.get('lineControl'):
            if len(data) >= chg.EXT_START + chg.EXT_SIZE:
                ext = chg.decode_extension(data[chg.EXT_START:chg.EXT_START + chg.EXT_SIZE])
            elif allow_ext_fallback:
                ext = self._charge_state()
            else:
                raise IOError('CHG1 extension unavailable in atomic DB3 read')
            # Keep legacy autoReady in the API payload for old CHG1 readers only.
            state.update({k: ext[k] for k in ('armed', 'autoReady', 'hornMuted', 'charge', 'step', 'processFaulted')})
        return state

    def monitor_state(self):
        try:
            data = self.client.db_read(self.cw_db, 0, chg.EXT_START + chg.EXT_SIZE)
        except Exception:
            data = self._read_block()
        return self._complete_monitor(data)

    @staticmethod
    def _decode_monitor(data):
        if len(data) != 38 or data[:2] != b'CW' or data[8:12] not in (b'REQ2', b'QBT1', b'QBT2', b'LMP1', b'LMP2', b'MRK1', chg.MAGIC):
            raise ValueError('راجع DB_SCADA_CW وتوقيع CW وإصدار الواجهة')
        mode, alarm = struct.unpack('>HH', data[14:18])
        if mode > 2 or alarm > 2:
            raise ValueError('بيانات مراقبة غير صالحة')
        tk, speed = struct.unpack('>HH', data[34:38])
        if tk > 10 or speed > 3 or bool(tk) != bool(speed):
            raise ValueError('بيانات اختيار الإنفرتر غير صالحة')
        return {'mode': mode, 'alarm': alarm, 'tk': tk, 'speed': speed, 'bench': data[8:12] in (b'QBT1', b'QBT2'),
                'watchdog': data[8:12] == b'QBT2', 'lamps': data[8:12] in (b'LMP1', b'LMP2', b'MRK1'), 'dualHorn': data[8:12] in (b'LMP2', b'MRK1', chg.MAGIC), 'marker': data[8:12] == b'MRK1',
                'lineControl': data[8:12] == chg.MAGIC}

    def _detect_cw_db(self, force=False):
        # Site projects renumber blocks on re-import; DB_SCADA_CW is found by its
        # CW signature + CHG1 protocol magic instead of trusting DB3 blindly.
        # Throttled: a failed signature re-probes at most once per 10 s, unless
        # a write path forces one probe (operator-initiated, so bounded).
        now = time.monotonic()
        if self.client is None or (not force and now - self._cw_probe_at < 10):
            return False
        self._cw_probe_at = now
        for db in range(1, 33):
            if db == self.cw_db:
                continue
            try:
                head = bytes(self.client.db_read(db, 0, 12))
            except Exception:
                continue
            if len(head) == 12 and head[:2] == b'CW' and head[8:12] == chg.MAGIC:
                log.info('S7 DB_SCADA_CW auto-detected at DB%d (CW/CHG1 signature); configured default was DB%d', db, self.cw_db)
                self.cw_db = db
                self._wide_read_ok = None  # new block: re-probe wide-read support
                return True
        return False

    def monitor_snapshot(self):
        deadline = time.monotonic() + SNAPSHOT_MAX_AGE
        image = self.read_line(deadline=deadline)
        self._check_deadline(deadline)
        kg = None
        monitor = None
        self._last_monitor_error = None
        try:
            # One wide DB read (CW+CHG1+ORD1+DOS1 = 404 B) when the block supports
            # it: on a ~200 ms RTT path (routed/Wi-Fi reach to the PLC) the old
            # 60 B + DOS1 + ORD1 reads cost three extra sequential round-trips
            # and pushed samples past the freshness budget. Smaller/older
            # blocks fall back to the separate reads, once per connection.
            wide = None
            head_size = chg.EXT_START + chg.EXT_SIZE
            wide_size = chg.DOSE_START + chg.DOSE_SIZE
            if getattr(self, '_wide_read_ok', None) is not False and time.monotonic() < deadline:
                try:
                    wide = bytes(self.client.db_read(self.cw_db, 0, wide_size))
                except Exception:
                    self._wide_read_ok = False
                    wide = None
            if wide is not None and len(wide) >= head_size:
                self._wide_read_ok = len(wide) >= wide_size
                data = wide[:head_size]
                atomic_ok = True
            else:
                if wide is not None:
                    self._wide_read_ok = False
                try:
                    data = self.client.db_read(self.cw_db, 0, head_size)
                    atomic_ok = True
                except Exception:
                    data = self._read_block()
                    atomic_ok = False
            kg = self._weight(data[:8])
            if time.monotonic() < deadline:
                monitor = self._complete_monitor(data, allow_ext_fallback=atomic_ok)
            if monitor is not None and time.monotonic() < deadline:
                try:
                    dose_raw = (wide[chg.DOSE_START:wide_size]
                                if wide is not None and len(wide) >= wide_size
                                else self.client.db_read(self.cw_db, chg.DOSE_START, chg.DOSE_SIZE))
                    monitor = {**monitor, 'dose': chg.decode_dose_readback(dose_raw)}
                except Exception:
                    pass  # Older PLC without DOS1: order targets/names still display from SCADA.
            if monitor is not None and time.monotonic() < deadline:
                try:
                    raw = (wide[chg.ORDER_START:chg.ORDER_START + 8]
                           if wide is not None and len(wide) >= chg.ORDER_START + 8
                           else self.client.db_read(self.cw_db, chg.ORDER_START, 8))
                    if raw[:4] == chg.ORDER_MAGIC:
                        planned, done = struct.unpack('>hh', raw[4:8])
                        monitor = {**monitor, 'orderPlanned': planned, 'orderDone': done}
                except Exception:
                    pass  # Older PLC without ORD1 counts.
        except Exception as exc:
            self._last_monitor_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            if self._detect_cw_db():
                return self.monitor_snapshot()
            # Keep valid physical I/O and weight separate from unavailable CHG1 status.
        return image, kg, monitor

    def select_review(self, code):
        self.read_line()
        state = self.monitor_state()
        if state.get('lineControl') or code not in (1, 2, 3, 4) or (code == 4 and not state.get('dualHorn')) or state['alarm'] != (2 if code == 3 else 0):
            raise ValueError('راجع حالة الطوارئ')
        self._review_word(code)

    def _review_word(self, code):
        self.client.db_write(self.cw_db, 12, bytearray(struct.pack('>H', code)))

    def renew_bench(self, output, deadline):
        trip = line_protections()[output]
        image = self.read_line()
        state = self.monitor_state()
        if (not state.get('watchdog') or state['mode'] != 1 or state['alarm'] == 1
                or not image[output] or not image['%I0.0'] or (trip and image[trip])
                or time.monotonic() >= deadline):
            raise SequenceRejected('انتهى طلب الاختبار')
        byte, bit = map(int, output[2:].split('.'))
        self._review_word(0x8000 | ((byte - 2) * 8 + bit + 1))

    def submit_manual(self, output, desired, speed=None, deadline=None):
        trips = line_protections()
        if output not in trips:
            raise ValueError('المعدة خارج نطاق التحكم اليدوي')
        byte, bit = map(int, output[2:].split('.'))
        channel = (byte - 2) * 8 + bit + 1
        dose_start = desired and 7 <= channel <= 16
        if dose_start and (type(speed) is not int or speed not in (1,2,3)):
            raise ValueError('اختر سرعة الإنفرتر')
        if not dose_start and speed is not None:
            raise ValueError('السرعة لطلب تشغيل بريمة تنسيب فقط')
        image = self.read_line(deadline=deadline)
        self._check_deadline(deadline)
        data = self._read_block()
        self._check_deadline(deadline)
        state = self._complete_monitor(data)
        if state.get('lineControl') and (not state['armed'] or channel == 32 or not image.get('%I0.0')):
            raise SequenceRejected('ابدأ التشغيل في اليدوي؛ سرينة 1 للإنذارات فقط')
        if channel == 53 and not state.get('dualHorn'):
            raise SequenceRejected('السرينة الثانية تتطلب LMP2')
        if deadline is not None:
            if state['mode'] != 1 or state['alarm'] == 1:
                raise SequenceRejected('الوضع أو الطوارئ يمنع الطلب')
            if image[output] == desired:
                raise ValueError('تغير الخرج أو الطلب مكرر')
        if desired and (state['alarm'] == 1 or state['mode'] != 1):
            raise SequenceRejected('اختيار اليدوي وإزالة إنذار الطوارئ مطلوبان')
        if dose_start and state['tk']:
            raise SequenceRejected('ألغ طلب البريمة الحالية أولاً')
        if desired and trips[output] and image[trips[output]]:
            raise ValueError('أوفرلود: طلب التشغيل مرفوض')
        marker = state.get('marker', False)
        if marker:
            from snap7.type import Area
            offset = 1000 + 4*(channel-1)
            slot = bytes(self.client.read_area(Area.MK, 0, offset, 4))
            if len(slot) != 4 or (any(slot) and not slot[3] & 0x80):
                raise SequenceRejected('طلب M سابق قيد المعالجة')
            old = decision = int.from_bytes(slot, 'big')
        else:
            old, decision = struct.unpack_from('>II', data, 20)
        if old >> 16 != decision >> 16:
            raise SequenceRejected('طلب سابق قيد المعالجة')
        seq = ((decision >> 16) % 65535) + 1
        packet = struct.pack('>HBB', seq, channel, 10 + speed if dose_start else (1 if desired else 2))
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('STALE')
        self.packet_sent_at = time.monotonic()
        if marker:
            self.client.write_area(Area.MK, 0, offset, bytearray(packet))
        else:
            self.client.db_write(self.cw_db, 20, bytearray(packet))
        for attempt in range(13):
            if attempt:
                time.sleep(0.02)
            if deadline is not None and time.monotonic() >= deadline:
                break
            if marker:
                result = bytes(self.client.read_area(Area.MK, 0, offset, 4))
                if len(result) != 4 or not result[3] & 0x80:
                    continue
                result = result[:3] + bytes([result[3] & 0x7f])
            else:
                result = self.client.db_read(self.cw_db, 24, 4)
            if result[:3] == packet[:3] and len(result) == 4:
                if result[3] == packet[3]:
                    return seq, result[3]
                if result[3] in (4, 7, 8):
                    raise SequenceRejected({4:'الطوارئ أو الوضع يمنع التشغيل',
                                            7:'طلب إنفرتر مشغول', 8:'تعارض تسلسل التشغيل'}[result[3]])
                raise ValueError({3:'طلب غير مدعوم',5:'أوفرلود'}.get(result[3], 'رفض PLC الطلب'))
        raise TimeoutError('نتيجة الطلب غير معروفة — راجع حالة الخرج')

    @staticmethod
    def _check_deadline(deadline):
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('STALE')

    def _running_client(self, deadline=None, *, cached_cpu=False):
        from snap7.client import Client
        from snap7.type import Parameter
        self._check_deadline(deadline)
        p = self.profile
        if not p.enabled:
            raise ValueError('Siemens disabled')
        if self.client is None:
            self.client = Client()
            # Preserve a signature-detected DB number across reconnects: resetting
            # to the DB3 default here made every transient drop replay the probe
            # (and, inside the 10 s throttle window, left the display PARTIAL
            # against the wrong DB until the throttle expired). The probe below
            # still self-heals if the preserved number no longer carries CW/CHG1,
            # because a fresh connection also resets the probe throttle.
            self._cw_probe_at = float('-inf')
            for key in (Parameter.PingTimeout, Parameter.SendTimeout, Parameter.RecvTimeout):
                self.client.set_param(key, 1500)
            self.client.connect(str(p.ip), p.rack, p.slot, p.port)
            self.connect_epoch += 1
            self._wide_read_ok = None
            self._cpu_run_at = float('-inf')
        self._check_deadline(deadline)
        if cached_cpu and time.monotonic() - getattr(self, '_cpu_run_at', float('-inf')) < CPU_STATE_CACHE_SECONDS:
            return self.client
        cpu = self.client.get_cpu_state()
        if cpu == 'S7CpuStatusStop':
            raise ControllerNotRunning('PLC CPU reports STOP')
        if cpu != 'S7CpuStatusRun':
            raise IOError('PLC RUN status unavailable')
        self._cpu_run_at = time.monotonic()
        return self.client

    def _line_block(self, deadline=None):
        # A valid DB number alone does not authorize writing the CHG1 offsets.
        self._check_deadline(deadline)
        try:
            state = self._decode_monitor(self._read_block())
        except ValueError:
            if not self._detect_cw_db():
                raise
            state = self._decode_monitor(self._read_block())
        if not state.get('lineControl'):
            raise SequenceRejected('يلزم تثبيت مصادر PLC بإصدار CHG1')
        self._check_deadline(deadline)
        return {**state, **self._charge_state()}

    def line_command(self, action, argument, deadline):
        c = self._running_client(deadline)
        state = self._line_block(deadline)
        if state['stop'] != state['stopped']:
            raise SequenceRejected('PLC يعالج طلب إيقاف سابقًا؛ راجع الحالة')
        # The supervisor answers within one PLC scan. A packet still pending after
        # the grace window was ignored by the PLC (older program generation that
        # does not know the action): resync on its decision sequence instead of
        # wedging every later command behind the orphaned packet.
        resynced_from = None
        if state['request'] >> 16 != state['decision'] >> 16:
            grace_end = time.monotonic() + PENDING_GRACE_SECONDS
            answered = False
            while time.monotonic() < grace_end:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                time.sleep(.05)
                ext = self._charge_state()
                if ext['request'] >> 16 == ext['decision'] >> 16:
                    state.update(ext)
                    answered = True
                    break
            if not answered:
                resynced_from = state['request'] >> 16
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError('STALE')
        # Send the explicit operator request; route acceptance belongs to the PLC.
        # The legacy readiness bit is telemetry, not a permissive for this source.
        sequence = (state['decision'] >> 16) % 65535 + 1
        packet = struct.pack('>HBB', sequence, chg.ACTION[action], argument)
        sent_at = time.monotonic()
        c.db_write(self.cw_db, chg.LINE_REQUEST, bytearray(packet))
        # The decision echo gets its own budget: the snapshot-freshness deadline
        # already gated sending; cutting the wait short there used to report
        # failure for commands the PLC had in fact accepted (slow pre-writes on
        # the doseMixStart path ate the whole 1.8 s before the packet was sent).
        wait_end = max(deadline or 0.0, sent_at + DECISION_WAIT_SECONDS)
        while True:
            decision = bytes(c.db_read(self.cw_db, chg.LINE_DECISION, 4))
            if len(decision) == 4 and decision[:3] == packet[:3]:
                if decision[3] != 1:
                    raise SequenceRejected(chg.REJECTION.get(decision[3], 'رفض PLC الطلب'))
                return LineDecision(sequence, sent_at, state['mode'], state['stop'], resynced_from)
            if time.monotonic() >= wait_end:
                break
            time.sleep(.02)
        stage_labels = {'doseMixStart': 'بدء التنسيب والخلط', 'doseMixStop': 'إيقاف التنسيب والخلط',
                        'grindStart': 'بدء الطحن', 'grindStop': 'إيقاف الطحن'}
        if action in stage_labels:
            raise TimeoutError(f'لم يردّ PLC على أمر {stage_labels[action]} خلال مهلة القرار — '
                               'غالبًا برنامج PLC أقدم من إصدار SCADA ولا يدعم هذا الأمر؛ '
                               'حدّث مصادر TIA للخط ثم أعد المحاولة')
        raise TimeoutError('لم يتأكد تنفيذ الأمر من PLC؛ راجع حالة الخط دون إعادة تلقائية')

    def attach_armed_line(self, deadline):
        """Re-bind a lease when the PLC is already armed (e.g. SCADA restarted).

        The PLC latches Armed across a SCADA restart, but the lease is runtime-only:
        without this, manual/charge stay rejected («ابدأ التشغيل» أولاً) while the PLC
        itself rejects a second Start. Renewal only rechecks mode/Stop token, so a
        decision built from the live block renews normally. Writes nothing to the PLC.
        """
        state = self._line_block(deadline)
        if state['alarm'] == 1 or not state['armed'] or not state['mode'] \
                or state['stop'] != state['stopped'] \
                or state['request'] >> 16 != state['decision'] >> 16:
            return None
        return LineDecision(state['decision'] >> 16, time.monotonic(), state['mode'], state['stop'])

    def _tank_settings_frame(self, deadline):
        self._check_deadline(deadline)
        frame = tks.decode(self.client.db_read(self.cw_db, tks.START, tks.WIRE.size))
        self._check_deadline(deadline)
        return frame

    def read_tank_setting(self, tank, deadline):
        self._running_client(deadline)
        self._line_block(deadline)
        if self.priority_work_waiting:
            raise SequenceRejected('الخط يعالج طلبًا ذا أولوية؛ أعد القراءة')
        return self._tank_settings_frame(deadline).tank(tank)

    def save_tank_setting(self, tank, expected, setting, deadline):
        c = self._running_client(deadline)
        line = self._line_block(deadline)
        if line['armed'] or line['charge'] or line['stop'] != line['stopped']:
            raise SequenceRejected(tks.REJECTIONS[2])
        if line['request'] >> 16 != line['decision'] >> 16:
            raise SequenceRejected('PLC يعالج طلب تشغيل سابقًا؛ أعد القراءة')
        frame = self._tank_settings_frame(deadline)
        if frame.request >> 24 != frame.decision >> 24:
            raise SequenceRejected('PLC يعالج إعدادًا سابقًا؛ أعد القراءة')
        if frame.tank(tank) != expected:
            raise SequenceRejected('تغيّر إعداد الخزان؛ أعد قراءة الإعدادات قبل الحفظ')

        sequence = (frame.decision >> 24) % 255 + 1
        request = tks.packet(sequence, tank, setting)
        self._check_deadline(deadline)
        if self.priority_work_waiting:
            raise SequenceRejected('الخط يعالج طلبًا ذا أولوية؛ أعد قراءة الإعدادات')
        c.db_write(self.cw_db, tks.REQUEST, bytearray(struct.pack('>I', request)))
        for attempt in range(13):
            if attempt:
                time.sleep(.02)
            if self.priority_work_waiting or time.monotonic() >= deadline:
                break
            frame = self._tank_settings_frame(deadline)
            if frame.request != request or frame.decision & tks.ECHO_MASK != request & tks.ECHO_MASK:
                continue
            result = frame.decision & 255
            if result != 1:
                raise SequenceRejected(tks.REJECTIONS.get(result, 'رفض PLC إعداد الخزان'))
            if frame.tank(tank) == setting:
                return setting
        raise TimeoutError('لم يتأكد حفظ إعداد الخزان؛ أعد القراءة دون إعادة تلقائية')

    def _extension_magic_ok(self, client, start, magic):
        # Extension magics (ORD1/DTS1/DTS2/PRC1) are written by SCADA itself; a
        # fresh DB reads zero there. Zero = supported but not yet initialized ->
        # the stream payload writes the magic. Any other value = unsupported PLC.
        try:
            current = bytes(client.db_read(self.cw_db, start, 4))
        except Exception:
            self._last_magic_raw = 'read-error'
            return False
        self._last_magic_raw = current.hex()
        return current in (magic, b'\x00\x00\x00\x00')

    def _require_extension(self, client, start, magic, message):
        # A stale cw_db (default DB3 before the first signature probe lands)
        # reads foreign bytes at the extension offset, so re-probe by force
        # once before rejecting — mirrors write_order's self-healing path.
        if self._extension_magic_ok(client, start, magic):
            return
        if self._detect_cw_db(force=True) and self._extension_magic_ok(client, start, magic):
            return
        raise SequenceRejected(
            f'{message} (DB{self.cw_db}، السحر المقروء: {self._last_magic_raw or "?"})')

    def write_order(self, planned_batches, targets_g, deadline):
        # ORD1 transfer: planned batches + per-tank gram targets for TK1..TK10.
        if type(planned_batches) is not int or not 1 <= planned_batches <= 32767:
            raise ValueError('عدد باتشات أمر التشغيل غير صالح')
        if len(targets_g) != chg.ORDER_TANKS or any(
                type(value) is not int or not 0 <= value <= 500000000 for value in targets_g):
            raise ValueError('أهداف خامات أمر التشغيل غير صالحة')
        c = self._running_client(deadline)
        self._require_extension(c, chg.ORDER_START, chg.ORDER_MAGIC,
                                'مصادر PLC لا تدعم امتداد أمر التشغيل ORD1؛ راجع توافق مصادر الخط')
        self._check_deadline(deadline)
        payload = chg.ORDER_WIRE.pack(chg.ORDER_MAGIC, planned_batches, 0, *targets_g)
        c.db_write(self.cw_db, chg.ORDER_START, bytearray(payload))
        self._check_deadline(deadline)
        magic, planned, _done, *targets = chg.ORDER_WIRE.unpack(
            bytes(c.db_read(self.cw_db, chg.ORDER_START, chg.ORDER_WIRE.size)))
        if magic != chg.ORDER_MAGIC or planned != planned_batches or targets != list(targets_g):
            raise IOError('لم يتأكد تحميل أمر التشغيل إلى PLC؛ أعد القراءة دون إعادة تلقائية')
        return planned_batches

    def write_process_settings(self, dump_open_ms, dump_close_ms, dump_cycles, deadline):
        # PRC1 transfer: mixer dump timings (ms) + dump cycles per batch.
        if any(type(value) is not int for value in (dump_open_ms, dump_close_ms, dump_cycles)):
            raise ValueError('أزمنة تفريغ الخلاط غير صالحة')
        c = self._running_client(deadline)
        self._require_extension(c, chg.PROCESS_START, chg.PROCESS_MAGIC,
                                'مصادر PLC لا تدعم امتداد أزمنة التفريغ PRC1؛ حدّث مصادر الخط')
        self._check_deadline(deadline)
        payload = chg.PROCESS_WIRE.pack(chg.PROCESS_MAGIC, dump_open_ms, dump_close_ms, dump_cycles)
        c.db_write(self.cw_db, chg.PROCESS_START, bytearray(payload))
        self._check_deadline(deadline)
        magic, opened, closed, cycles = chg.PROCESS_WIRE.unpack(
            bytes(c.db_read(self.cw_db, chg.PROCESS_START, chg.PROCESS_WIRE.size)))
        if (magic, opened, closed, cycles) != (chg.PROCESS_MAGIC, dump_open_ms, dump_close_ms, dump_cycles):
            raise IOError('لم يتأكد تحميل أزمنة التفريغ إلى PLC؛ أعد القراءة دون إعادة تلقائية')
        return dump_cycles

    def request_weigher_zero(self, deadline):
        # Manual weigher zero: raise the DB3 bit; the PLC bridge consumes it within
        # a scan (only while the dose FB is idle) and clears the bit as the ack.
        c = self._running_client(deadline)
        if not self._line_block(deadline).get('lineControl'):
            raise SequenceRejected('يلزم تثبيت مصادر PLC بإصدار CHG1')
        c.db_write(self.cw_db, chg.PROCESS_ZERO_BYTE, bytearray(b'\x01'))
        while time.monotonic() < deadline:
            time.sleep(.05)
            if not bytes(c.db_read(self.cw_db, chg.PROCESS_ZERO_BYTE, 1))[0] & 1:
                return True
        raise TimeoutError('لم يتأكد تصفير الميزان من PLC؛ راجع حالة الخط دون إعادة تلقائية')

    def write_dose_settings(self, medium_g, slow_g, flight_g, tolerance_g, deadline):
        # DTS1 transfer: per-tank medium/slow/flight/tolerance grams (TK1..TK10).
        groups = (medium_g, slow_g, flight_g, tolerance_g)
        if any(len(group) != chg.ORDER_TANKS or
               any(type(value) is not int or not 0 <= value <= 500000000 for value in group)
               for group in groups):
            raise ValueError('حدود وسرعات التنسيب غير صالحة')
        c = self._running_client(deadline)
        self._require_extension(c, chg.DOSE_SETTINGS_START, chg.DOSE_SETTINGS_MAGIC,
                                'مصادر PLC لا تدعم امتداد DTS1 لحدود التنسيب؛ حدّث مصادر DB_SCADA_CW')
        self._check_deadline(deadline)
        payload = chg.DOSE_SETTINGS_WIRE.pack(chg.DOSE_SETTINGS_MAGIC, *medium_g, *slow_g,
                                              *flight_g, *tolerance_g)
        c.db_write(self.cw_db, chg.DOSE_SETTINGS_START, bytearray(payload))
        self._check_deadline(deadline)
        applied = chg.decode_dose_settings(
            bytes(c.db_read(self.cw_db, chg.DOSE_SETTINGS_START, chg.DOSE_SETTINGS_WIRE.size)))
        if applied != {'medium_g': list(medium_g), 'slow_g': list(slow_g),
                       'flight_g': list(flight_g), 'tolerance_g': list(tolerance_g)}:
            raise IOError('لم يتأكد بث حدود التنسيب إلى PLC؛ أعد المحاولة')
        return True

    def write_dose_learn_settings(self, err_low_g, err_high_g, corr_max_g, deadline):
        # DTS2 transfer: per-tank learning error window + correction cap grams (TK1..TK10).
        signed_ok = all(len(group) == chg.ORDER_TANKS and
                        all(type(value) is int and -500000000 <= value <= 500000000
                            for value in group)
                        for group in (err_low_g, err_high_g))
        cap_ok = (len(corr_max_g) == chg.ORDER_TANKS and
                  all(type(value) is int and 0 <= value <= 500000000 for value in corr_max_g))
        if not (signed_ok and cap_ok) or any(lo > hi for lo, hi in zip(err_low_g, err_high_g)):
            raise ValueError('حدود تعلم الخطأ غير صالحة')
        c = self._running_client(deadline)
        self._require_extension(c, chg.DOSE_LEARN_START, chg.DOSE_LEARN_MAGIC,
                                'مصادر PLC لا تدعم امتداد DTS2 لحدود تعلم الخطأ؛ حدّث مصادر DB_SCADA_CW')
        self._check_deadline(deadline)
        payload = chg.DOSE_LEARN_WIRE.pack(chg.DOSE_LEARN_MAGIC, *err_low_g, *err_high_g,
                                           *corr_max_g)
        c.db_write(self.cw_db, chg.DOSE_LEARN_START, bytearray(payload))
        self._check_deadline(deadline)
        applied = chg.decode_dose_learn_settings(
            bytes(c.db_read(self.cw_db, chg.DOSE_LEARN_START, chg.DOSE_LEARN_WIRE.size)))
        if applied != {'err_low_g': list(err_low_g), 'err_high_g': list(err_high_g),
                       'corr_max_g': list(corr_max_g)}:
            raise IOError('لم يتأكد بث حدود تعلم الخطأ إلى PLC؛ أعد المحاولة')
        return True

    def stop_charge_line(self):
        c = self._running_client()
        state = self._line_block()
        # Do not wait for any regular mailbox, nor for a fresh F1 snapshot.
        token = state['stop']
        if token == state['stopped']:
            token = token % 65535 + 1
            c.db_write(self.cw_db, chg.STOP_REQUEST, bytearray(struct.pack('>H', token)))
        deadline = time.monotonic() + SNAPSHOT_MAX_AGE
        for attempt in range(13):
            if attempt:
                time.sleep(.02)
            if time.monotonic() >= deadline:
                break
            check = self._charge_state()
            if check['stopped'] == token and not check['armed'] and not check['charge']:
                return token
        raise TimeoutError('لم يتأكد الإيقاف من PLC؛ استخدم دائرة الإيقاف الميدانية')

    def renew_charge_line(self, deadline, start=None):
        # Recheck RUN, CHG1, Armed and the original mode/Stop token. No Start or
        # equipment command is ever sent here, even after a reconnect.
        try:
            c = self._running_client(deadline)
            state = self._line_block(deadline)
            if state['alarm'] == 1 or not state['armed'] or state['stop'] != state['stopped']:
                raise SequenceRejected('PLC reports disarmed, emergency or Stop pending')
            if start is not None and (state['mode'], state['stop']) != (start.mode, start.stop_token):
                raise SequenceRejected('PLC mode or Stop token changed since Start')
            value = state['heartbeat'] % 65535 + 1
            sent_at = time.monotonic()
            if sent_at >= deadline:
                raise TimeoutError('STALE')
            c.db_write(self.cw_db, chg.HEARTBEAT, bytearray(struct.pack('>H', value)))
            return sent_at
        except (SequenceRejected, ControllerNotRunning, ValueError):
            raise
        except Exception:
            self.drop_transport()
            raise

    def read_line(self, *, deadline=None):
        return self.sample(hardware_only=True, deadline=deadline)

    # Site-specific PLC manual request interface. A process image is feedback,
    # not a substitute for a sequencer that enforces interlocks.
    manual_request = None

    def request_line(self, output, desired):
        protection = line_protections()[output]
        image = self.read_line()
        if image[output] == desired:
            return
        if desired and protection and image[protection]:
            raise ValueError('أوفرلود: التشغيل محظور')
        if self.manual_request is None:
            raise ValueError('لم يتم ربط أوامر التشغيل اليدوي بمنطق وحدة التحكم')
        self.manual_request(output, desired)

    def sample(self, pulse=None, command=None, *, hardware_only=False, deadline=None):
        from snap7.type import Area
        from snap7.util import set_bool
        if not self.profile.enabled:
            raise ValueError('Siemens disabled')
        try:
            c = self._running_client(deadline, cached_cpu=hardware_only)
            if hardware_only:
                # F1: fixed process-image ranges only. Never return a partial scan.
                image = {}
                protection = line_protections()
                for area, count in [(Area.PE, 32), (Area.PA, 49)]:
                    self._check_deadline(deadline)
                    size = (count + 7) // 8
                    # Include CPU I0.0 in the same PE read as the extension trips.
                    # Do not expose the remaining unassigned onboard inputs.
                    start = 0 if area == Area.PE else 2
                    length = size + (2 - start)
                    data = c.read_area(area, 0, start, length)
                    if len(data) != length:
                        raise IOError('Incomplete S7 process image')
                    if area == Area.PE:
                        image['%I0.0'] = bool(data[0] & 1)
                        data = data[2:]
                    if area == Area.PA:
                        for address in protection:
                            byte, bit = map(int, address[2:].split('.'))
                            image[address] = bool(data[byte - start] & (1 << bit))
                        continue
                    for address in sorted(set(protection.values()) - {None}):
                        byte, bit = map(int, address[2:].split('.'))
                        image[address] = bool(data[byte - 2] & (1 << bit))
                return image
            if pulse:
                offset, bit = map(int, pulse.address[1:].split('.'))

                if offset == 10:
                    raise ValueError("MB10 reserved for EL-101")

                def write(value):
                    data = c.read_area(Area.MK, 0, offset, 1)
                    set_bool(data, 0, bit, value)
                    c.write_area(Area.MK, 0, offset, data)

                try:
                    write(True)
                    time.sleep(pulse.duration / 1000)
                finally:
                    write(False)
            motor = bool(c.read_area(Area.PA, 0, 0, 1)[0] & 1)
            sensor = bool(c.read_area(Area.PE, 0, 0, 1)[0] & 1)
            if command:
                # Single-byte mailbox cleared by OB1. Renew never starts the drive.
                if command == 'start' and (sensor or motor):
                    raise ValueError('Overload or already running')
                if command == 'stop' or not c.read_area(Area.MK, 0, 10, 1)[0]:
                    code = {'start': 1, 'stop': 2, 'renew': 3}[command]
                    c.write_area(Area.MK, 0, 10, bytearray([code]))
                elif command == 'start':
                    raise ValueError('EL-101 command pending')
            return {'motor': motor, 'sensor': sensor}
        except Exception:
            # A transport failure during observation is not authorization to
            # discard a running CHG1 session. The renewal path checks it itself.
            if hardware_only:
                log.debug('S7 process image read failed', exc_info=True)
                self.drop_transport()
            else:
                logging.exception('S7 diagnostic failed; verify marker reset after a pulse')
                self.close('legacy diagnostic failed')
            raise


s7 = Session()
