import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest
from sqlalchemy import select
from pluto_scada.api import plc_routes as api
from pluto_scada.plc.siemens_s7_manager import Session as Line, Profile
from pluto_scada.db.models import EventHistory


@pytest.mark.parametrize('case,expected', [('on','OUTPUT_ON'), ('delayed','OUTPUT_ON'), ('lost_ack_read','DISCONNECTED'), ('late_trip','OVERLOAD_INPUT'), ('late_alarm','REJECTED_SEQUENCE'), ('off','OUTPUT_OFF'), ('trip','OVERLOAD_INPUT'),
    ('old','STALE'), ('ip','REJECTED'), ('port','REJECTED'), ('offline','DISCONNECTED'),
    ('alarm','REJECTED_SEQUENCE'), ('unchanged','PLC_ACCEPTED_NO_Q_CHANGE'), ('wrong decision','TIMEOUT')])
def test_command(monkeypatch, s7_database, case, expected):
    line = Line()
    line.profile = Profile(enabled=True)
    monkeypatch.setattr(api,'s7',line)
    monkeypatch.setattr(api.runtime_instance,'active_work_order_id',None)
    client = line.client = MagicMock()
    before = {'%Q2.0':case=='off','%I2.0':case=='trip'}
    after = dict(before)
    if case not in ('unchanged','trip'):
        after['%Q2.0'] = case!='off'
    mode = dict(mode=1,alarm=int(case=='alarm'),tk=0,speed=0)
    post = [(after,None,mode)]
    if case == 'unchanged':
        post *= 6
    elif case == 'delayed':
        post.insert(0,(before,None,mode))
    elif case == 'lost_ack_read':
        post = [ConnectionError()]
    elif case == 'late_alarm':
        post = [(after,None,dict(mode,alarm=1))]
    elif case == 'late_trip':
        after['%I2.0'] = True
    line.monitor_snapshot = MagicMock(side_effect=[(before,None,mode),*post])
    line._decode_monitor = MagicMock(return_value=mode)
    line.read_line = MagicMock(side_effect=IOError() if case=='offline' else None,return_value=before)
    packet = bytes([0,2,1,2 if case=='off' else 1])
    line.client.db_read.side_effect=[bytes(20)+bytes([0,1,0,0])*2+bytes(10)]+([bytes(4)]*13 if case=='wrong decision' else [packet])

    async def check():
        snap=await line.shared_line()
        assert snap is await line.shared_line()
        req=api.ManualEquipmentRequest(output='%Q2.0',desired=case!='off',epoch=snap['epoch'],request_id='request-1',
            sampledAt=snap['sampledAt']-(3000 if case=='old' else 0),ip='bad' if case=='ip' else snap['ip'],
            port=999 if case=='port' else 102)
        user=SimpleNamespace(username='test')
        result=await api.manual_equipment(req,user)
        assert result['state']==expected and result['feedback']=='FEEDBACK_UNAVAILABLE'
        assert result['ok']==(case in ('on','off','delayed'))
        if result['ok']:
            assert result['readback']['image'][req.output] is req.desired
            assert 0 <= result['dispatch_ms'] <= result['total_ms']
        else:
            assert 'readback' not in result
        with s7_database() as db:
            assert expected in db.scalar(select(EventHistory)).message_ar
        if case in ('on','off','unchanged','wrong decision','delayed','lost_ack_read','late_trip','late_alarm'):
            if case == 'delayed':
                assert line.monitor_snapshot.call_count == 3 and result['readback_at'] >= snap['sampledAt']
            assert not (await api.manual_equipment(req,user))['ok']
            client.db_write.assert_called_once_with(3,20,packet)
        else:
            client.db_write.assert_not_called()
        client.write_area.assert_not_called()
    asyncio.run(check())
    line.worker.shutdown()


class Bench:
    """DB transport double. Model arbitration; interpret generated executor statements.

    No snap7, network, or preset post-command image. Not a Siemens compiler.
    """
    def __init__(self):
        import re
        from tools.package_shared_dose import BASE, isolated_q_sources, rows, simulation_sources
        from tools.validate_mapping import channels
        sources = isolated_q_sources()
        assert len(sources) == 5
        assert "DW#16#51425432" in sources["05_FC_DoseSim.scl"]
        fc = sources['05_FC_DoseSim.scl']
        assert 'CHANNEL_MAP' not in fc and 'OWNER_MAP' not in fc
        assert '"FC_ManualRequests"();\n   "FC_IsolatedQ"();' in fc
        assert '%Q' not in dict(simulation_sources())['05_FC_DoseSim.scl']
        block = fc.split('FUNCTION "FC_IsolatedQ" : Void')[1].split('END_FUNCTION')[0]
        self.code = block.split('BEGIN')[1].strip().splitlines()
        self.trips = {c["output"]: None if c["overload"] == "NOT_MAPPED" else c["overload"]
                      for c in channels(rows(BASE / "IO.csv"))}
        self.image = dict.fromkeys([v for v in self.trips.values() if v], False)
        # MAN1 shared HMI/SCADA bits (site handler): maintained command per channel.
        self.man_bits = {}
        self.man_prev = {}
        self.man_speed = 1
        def _channel(addr):
            byte, bit = map(int, addr[2:].split('.'))
            return (byte - 2) * 8 + bit + 1
        self.by_channel = {_channel(a): a for a in self.trips}
        self.packet = self.decision = bytes(4)
        self.ms = 0
        self.started = None
        self.active = 0
        self.alarm = False
        self.online = True
        self.scan()
        assert len(re.findall(r'%Q\d+\.\d+ :=',block)) == len(self.trips) == 50
        assert set(self.trips) <= set(self.image)

    def scan(self, pulse=0):
        import re
        seq, channel, action = int.from_bytes(self.packet[:2],'big'), *self.packet[2:]
        start = stop = 0
        # MAN1 edges first (site handler order). Bench approximation: the single
        # Active latch also stands in for the TK owner interlock; an edge raised
        # while blocked is consumed (prev := on) and never fires late.
        for ch in sorted(self.man_bits):
            on, prev = self.man_bits[ch], self.man_prev.get(ch, False)
            dose = 7 <= ch <= 16
            if on and not prev:
                if ch in self.by_channel and ch != 32 and not self.alarm and not self.active and not (dose and self.man_speed not in (1, 2, 3)):
                    start = ch
            elif prev and not on:
                if ch in self.by_channel and ch != 32:
                    stop = ch
            self.man_prev[ch] = on
        if seq and self.packet[:2] != self.decision[:2]:
            code = action
            start = stop = 0  # packet wins the scan; bits resync below
            if action == 2:
                stop = channel
            elif self.alarm:
                code = 4
            elif self.active:
                code = 8
            else:
                start = channel
            self.decision = self.packet[:3] + bytes([code])
            if channel in self.by_channel:  # resync MAN1 bit with packet outcome
                on = action != 2 and (start == channel or self.active == channel)
                self.man_bits[channel] = self.man_prev[channel] = on
        # Interpret only this flat subset; fail on unsupported statements.
        values = dict(EmergencyState=int(self.alarm), ReviewMode=1, SessionReady=True,
                      StartEvent=start, StopEvent=stop, Active=self.active, **self.image)
        def expr(text):
            if ' OR ' in text:
                return any(expr(x) for x in text.split(' OR '))
            if ' AND ' in text:
                return all(expr(x) for x in text.split(' AND '))
            text = text.strip('()')
            if text.startswith('NOT '):
                return not expr(text[4:])
            for op in (' = ', ' <> '):
                if op in text:
                    left,right = text.split(op)
                    return (expr(left)==expr(right)) == (op==' = ')
            return int(text[5:],16) if text.startswith('W#16#') else values[text]
        enabled = True
        for raw in self.code:
            line = re.sub(r'"(?:DB_SCADA_CW|DB_IsolatedBench)"\.', '', raw.strip())
            if line == 'LimitTimer.TON(IN := (Active <> W#16#0) AND NOT Renew, PT := T#5s);':
                if not values['Active'] or (self.active and pulse == (0x8000 | self.active)):
                    self.started = None
                elif self.started is None:
                    self.started = self.ms
                values['LimitTimer.Q'] = self.started is not None and self.ms - self.started >= 5000
            elif line.startswith('IF '):
                enabled = expr(line[3:-5])
            elif line.startswith('ELSIF '):
                enabled = not enabled and expr(line[6:-5])
            elif line == 'END_IF;':
                enabled = True
            else:
                dest,rhs = line.rstrip(';').split(' := ')
                if enabled:
                    values[dest] = expr(rhs)
        self.active = values['Active']
        self.image.update({k:v for k,v in values.items() if k.startswith('%Q')})

    def db_read(self,db,offset,length):
        assert db==3 and (offset,length) in ((0,38),(24,4))
        return b'CW'+bytes(6)+b'REQ2'+bytes(3)+b'\x01'+bytes(4)+self.packet+self.decision+bytes(10) if offset==0 else self.decision

    def db_write(self,db,offset,packet):
        assert (db,offset,len(packet))==(3,20,4)
        self.packet = bytes(packet)
        self.scan()

    def man_command(self, channel, on, speed=None):
        # HMI/SCADA maintained MAN1 write; caller runs scan() like a PLC cycle.
        if speed is not None:
            self.man_speed = speed
        self.man_bits[channel] = on

    def read(self, *, deadline=None):
        if not self.online:
            raise ConnectionError
        return dict(self.image)


def test_generated_executor_all_channels():
    bench = Bench()
    for q,trip in bench.trips.items():
        byte,bit = map(int,q[2:].split('.'))
        n = 8*(byte-2)+bit+1
        packet = bytes([0,2*n-1,n,11 if 7<=n<=16 else 1])
        bench.db_write(3,20,packet)
        bench.scan()
        assert [k for k in bench.trips if bench.image[k]] == [q]
        bench.db_write(3,20,bytes([0,2*n,n,2]))
        assert not any(bench.image[k] for k in bench.trips)
        if trip:
            packet = bytes([1,n])+packet[2:]
            bench.db_write(3,20,packet)
            assert bench.image[q]
            bench.image[trip] = True
            bench.scan()
            assert not bench.image[q]  # Trip drops Q before the input clears.
            bench.image[trip] = False
            bench.db_write(3,20,packet)
            assert not bench.image[q]
        assert not any(bench.image[k] for k in bench.trips)
    bench.db_write(3,20,bytes([0,100,1,1]))
    bench.alarm = True
    bench.scan()
    bench.alarm = False
    bench.scan()
    assert not any(bench.image[k] for k in bench.trips)


def test_api_to_bench_roundtrip(monkeypatch, s7_database):
    bench = Bench()
    line = Line()
    line.profile = Profile(enabled=True)
    line.client = bench
    line.read_line = bench.read
    line.monitor_state = lambda: dict(mode=1,alarm=0,tk=0,speed=0)
    line.monitor_snapshot = lambda: (bench.read(),None,line.monitor_state())
    monkeypatch.setattr(api,'s7',line)
    monkeypatch.setattr(api.runtime_instance,'active_work_order_id',None)

    async def exercise():
        async def click(q,expected,offline=False):
            line.invalidate_line()
            snap=await line.shared_line()
            req=api.ManualEquipmentRequest(output=q,desired=not snap['image'][q],epoch=snap['epoch'],
                request_id=f"bench-{snap['epoch']:05d}",sampledAt=snap['sampledAt'],ip=snap['ip'],port=102)
            bench.online = not offline
            result=await api.manual_equipment(req,SimpleNamespace(username='bench'))
            assert result['state']==expected
            assert result['ok']==expected.startswith('OUTPUT_')
            if result['ok']:
                assert result['output_state'] is bench.image[q] is req.desired
        await click('%Q2.0','OUTPUT_ON')
        sent = bench.packet
        await click('%Q2.0','REJECTED')
        assert bench.packet == sent and bench.image['%Q2.0']
        await asyncio.sleep(.51)
        await click('%Q2.1','REJECTED_SEQUENCE')
        assert bench.image['%Q2.0'] and not bench.image['%Q2.1']
        await asyncio.sleep(.51)
        await click('%Q2.0','OUTPUT_OFF')
        bench.image['%I2.0']=True
        await click('%Q2.0','OVERLOAD_INPUT')
        bench.image['%I2.0']=False
        await asyncio.sleep(.51)
        await click('%Q2.0','DISCONNECTED',offline=True)
        bench.online=True
        bench.scan()
        assert not bench.image['%Q2.0']
    asyncio.run(exercise())
    line.worker.shutdown()


def test_bench_no_client_timeout_and_no_replay():
    bench = Bench()
    packet = bytes([0,1,7,11])
    bench.db_write(3,20,packet)
    bench.online = False
    bench.ms = 4999
    bench.scan()
    assert bench.image['%Q2.6']
    bench.ms = 5000
    bench.scan()
    assert not any(bench.image[k] for k in bench.trips)
    bench.online = True
    bench.db_write(3,20,packet)
    assert not bench.read()['%Q2.6']


def test_owner_pulses_only_extend_active_channel():
    b = Bench()
    b.scan(0x8001)
    assert not b.image['%Q2.0']
    b.db_write(3,20,bytes([0,1,1,1]))
    for ms in range(1000,21000,1000):
        b.ms = ms
        b.scan(0x8001)
        b.scan()
        assert b.image['%Q2.0']
    b.ms += 5000
    b.scan(0x8002)
    assert not b.image['%Q2.0']
    b.scan(0x8001)
    assert not b.image['%Q2.0']
    b.db_write(3,20,bytes([0,2,1,1]))
    b.image['%I2.0'] = True
    b.scan(0x8001)
    assert not b.image['%Q2.0']
    b.image['%I2.0'] = False
    b.scan(0x8001)
    assert not b.image['%Q2.0']


def test_renewal_is_owner_only_and_never_starts(monkeypatch):
    import time
    line = Line()
    line.profile = Profile(enabled=True)
    line.client = MagicMock()
    line.read_line = MagicMock(return_value={'%I0.0':True,'%Q2.0':True,'%I2.0':False})
    line.monitor_state = lambda: dict(mode=1,alarm=0,watchdog=True)
    monkeypatch.setattr(api,'s7',line)
    monkeypatch.setattr(api.runtime_instance,'active_work_order_id',None)
    line.snapshot_cache = (time.monotonic(),{})
    line.bench_owner = ('a','test-owner','%Q2.0',line.line_epoch,time.monotonic()-1)
    req = api.BenchRenewal(request_id='test-owner')
    async def run():
        with pytest.raises(api.HTTPException):
            await api.renew_bench(req,SimpleNamespace(username='b'))
        line.client.db_write.assert_not_called()
        await api.renew_bench(req,SimpleNamespace(username='a'))
        line.client.db_write.assert_called_once_with(3,12,bytes([128,1]))
        line.read_line.return_value['%Q2.0'] = False
        line.bench_owner = (*line.bench_owner[:4],time.monotonic()-1)
        with pytest.raises(api.HTTPException):
            await api.renew_bench(req,SimpleNamespace(username='a'))
        assert line.bench_owner is None and line.client.db_write.call_count==1
    asyncio.run(run())


def test_lamp_panel_bindings_and_reset_priority():
    from tools.package_shared_dose import lamp_sources, BASE, rows
    from tools.validate_mapping import channels
    sources = lamp_sources()
    assert len(sources)==5 and 'NON_RETAIN' in sources['02_DB_DoseSim.db'].split('DATA_BLOCK "DB_LampPanel"')[1]
    fc = sources['05_FC_DoseSim.scl']
    assert 'DW#16#4C4D5032' in fc
    assert '"FC_ManualRequests"();\n   "FC_LampPanel"();' in fc
    assert not any(token in fc for token in ['LimitTimer','Renew','TON(', 'CHANNEL_MAP','OWNER_MAP'])
    assert fc.count('%Q') == 50 and fc.count('#Alarm := #Alarm OR') == 32
    for item in channels(rows(BASE/'IO.csv')):
        n,trip=item['channel'],item['overload']
        latch=f'"DB_LampPanel".Lit[{n}]'
        guard='' if trip=='NOT_MAPPED' else f' OR {trip}'
        assert (f'IF NOT #Permit OR ("DB_SCADA_CW".StopEvent = W#16#{n:X}){guard} THEN\n'
                f'      {latch} := FALSE;\n   ELSIF "DB_SCADA_CW".StartEvent = W#16#{n:X} THEN\n'
                f'      {latch} := TRUE;') in fc
        alarm=' OR (#Permit AND #Alarm AND "DB_LampPanel".AlarmPulse)' if item['tag']=='sarena' else ''
        if item['tag']=='q_siren_2':
            assert item['output']=='%Q8.4' and n==53
            assert f'%Q8.4 := {latch} OR (#Permit AND ("DB_LampPanel".WAIT_ADD_LMP OR ("DB_LampPanel".ALM_FEED_TMO AND NOT "DB_LampPanel".AlarmMuted AND "DB_LampPanel".AlarmPulse)));' in fc
        else:
            assert f"{item['output']} := {latch}{alarm};" in fc


def test_lamp_profile_not_renewable():
    line = Line()
    line.client = MagicMock()
    line.client.db_read.return_value = b'CW'+bytes(6)+b'LMP1'+bytes(26)
    state = line.monitor_state()
    assert state['lamps'] and not state['watchdog'] and not state['bench']


def test_single_db_sample_for_cw_and_mode():
    import struct
    line=Line()
    line.client=MagicMock()
    line.read_line=lambda **_: {'%Q2.0':False}
    line.client.db_read.return_value=(struct.pack('>2sHf4sHH',b'CW',1,39.75,b'LMP2',0,1)+bytes(22)).ljust(404,b'\0')
    _,kg,state=line.monitor_snapshot()
    assert kg==39.75 and state['mode']==1 and state['dualHorn']
    # One wide 404-byte read carries the CW+CHG1 head, ORD1 counts and DOS1 readback.
    from unittest.mock import call
    assert line.client.db_read.call_args_list == [call(3,0,404)]


def test_cw_db_auto_detected_by_signature_when_site_renumbered_it():
    # Site project: DB_SCADA_CW lives at DB6 while DB3 is DB_BST106. The first
    # snapshot must probe by CW+CHG1 signature, switch to DB6 and decode LIVE.
    import struct

    line = Line()
    line.client = MagicMock()
    line.read_line = lambda **_: {'%Q2.0': False}
    block = struct.pack('>2sHf4sHH', b'CW', 1, 12.5, b'CHG1', 0, 2) + bytes(22) + bytes(22)  # mode lands at DBW14

    def read(db, offset, length):
        if db != 6:
            raise ConnectionError('no such DB')
        return block[offset:offset + length]

    line.client.db_read.side_effect = read
    _, kg, state = line.monitor_snapshot()
    assert line.cw_db == 6
    assert kg == 12.5 and state is not None and state['lineControl'] and state['mode'] == 2
    # Steady state: the detected DB is used directly, no DB3 probing anymore.
    line.client.db_read.reset_mock(side_effect=True)
    line.client.db_read.side_effect = read
    _, kg2, state2 = line.monitor_snapshot()
    assert kg2 == 12.5 and state2['lineControl']
    first = line.client.db_read.call_args_list[0]
    assert first.args[0] == 6

def test_wide_read_falls_back_to_separate_reads_once():
    # Older/smaller DB: the 404 B wide read fails, the snapshot must still
    # decode from the separate 60 B/DOS1/ORD1 reads — and must not retry the
    # wide read on every sample (one probe per connection).
    import struct

    from pluto_scada.plc import line_control as chg

    line = Line()
    line.client = MagicMock()
    line.read_line = lambda **_: {'%Q2.0': False}
    head = struct.pack('>2sHf4sHH', b'CW', 1, 12.5, b'CHG1', 0, 2) + bytes(22) + bytes(22)

    def read(db, offset, length):
        if length == chg.DOSE_START + chg.DOSE_SIZE:
            raise IOError('DB too small for wide read')
        if offset == 0 and length == chg.EXT_START + chg.EXT_SIZE:
            return head
        if offset == chg.DOSE_START:
            return bytes(length)
        if offset == chg.ORDER_START:
            return bytes(length)
        raise IOError('bad read')

    line.client.db_read.side_effect = read
    _, kg, state = line.monitor_snapshot()
    assert kg == 12.5 and state is not None and state['lineControl']
    _, kg2, state2 = line.monitor_snapshot()
    assert kg2 == 12.5 and state2 is not None and state2['lineControl']
    wide_calls = [c for c in line.client.db_read.call_args_list
                  if c.args[1:] == (0, chg.DOSE_START + chg.DOSE_SIZE)]
    assert len(wide_calls) == 1


def test_hmi_man1_bits_share_q_with_scada_packets():
    bench = Bench()
    on = lambda: [k for k in bench.trips if bench.image[k]]
    # HMI bit start srw_1 (channel 1 -> %Q2.0): color follows Q on both panels.
    bench.man_command(1, True); bench.scan()
    assert on() == ['%Q2.0']
    bench.scan()  # held bit: consumed edge, no retrigger
    assert on() == ['%Q2.0']
    # SCADA packet stop resyncs the shared bit so the HMI button follows.
    bench.db_write(3, 20, bytes([0, 9, 1, 2])); bench.scan()
    assert on() == [] and bench.man_bits[1] is False and bench.man_prev[1] is False
    # TK bit start with valid speed; second TK blocked by owner and never fires late.
    bench.man_command(7, True, speed=2); bench.scan()
    assert on() == ['%Q2.6']
    bench.man_command(8, True); bench.scan()
    assert on() == ['%Q2.6']
    bench.man_command(7, False); bench.scan()
    assert on() == []
    # Alarm blocks a bit start and consumes the edge.
    bench.alarm = True
    bench.man_command(3, True); bench.scan()
    assert on() == []
    bench.alarm = False
    bench.man_command(3, False); bench.scan()
    assert on() == []
    # Invalid speed blocks a TK bit start until re-toggled with 1..3.
    bench.man_command(9, True, speed=9); bench.scan()
    assert on() == []
    bench.man_command(9, False); bench.scan()
    bench.man_command(9, True, speed=1); bench.scan()
    assert on() == ['%Q3.0']
    bench.man_command(9, False); bench.scan()
    assert on() == []
    # Siren channel 32 is alarm-driven only: shared bit ignored.
    bench.man_command(32, True); bench.scan()
    assert on() == []


def test_site_handler_and_db_declare_man1_shared_bits():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    scl = (root / 'plc/current/tia_v17/line_control/05_LineControlCycle.scl').read_text(encoding='utf-8-sig')
    handler = scl.split('FUNCTION "FC_ManualCommandHandler"')[1].split('END_FUNCTION')[0]
    assert 'ManCmdOn[#Index]' in handler and 'ManCmdPrev[#Index] := #CmdOn' in handler
    assert '"DB_SCADA_CW".ManCmdOn[#Channel] := "DB_OutputStatus".ManualRun[#Channel]' in handler
    # Bits must run before the packet block's early RETURN.
    assert handler.index('ManCmdOn[#Index]') < handler.index('#Packet := "DB_SCADA_CW".RequestPacket')
    db = (root / 'plc/current/tia_v17/line_control/02_DB_LineControlRuntime.db').read_text(encoding='utf-8-sig')
    for frag in ('ManProtocol : DWord', 'ManCmdSpeed : Word',
                 'ManCmdOn : Array[1..53] of Bool', 'ManCmdPrev : Array[1..53] of Bool'):
        assert frag in db
    assert db.index('DoseSlow_g') < db.index('ManProtocol')
