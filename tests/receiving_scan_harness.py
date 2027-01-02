"""Execute the team's small CHG1 SCL subset offline; not a Siemens compiler/CPU.

IEC TON uses a monotonic fake scan clock. By default the BST calls are spies.
Scan(real_dose=True, real_bst=True) instead runs the translated FB_DoseControl,
FC_BST106, FB_BSTPoll and FC_DoseRuntimeBridge; the physical RTU/scale layer
behind DB_BST106 signals is then simulated by the test plant.
"""
from functools import lru_cache
import re
from types import SimpleNamespace

from tools.package_line_control import line_sources
from tools.plc_tag_names import io_symbols


class Fields(SimpleNamespace):
    def __getattr__(self, name):
        return False


def ton(block, key, active, preset, now):
    if not active:
        block.timers.pop(key, None)
        return False
    return now - block.timers.setdefault(key, now) >= preset


class Ton:
    """Standalone IEC TON object: `x.TON(IN := ..., PT := ...)` calls plus `.Q` reads."""

    def __init__(self, block, key):
        self.block, self.key, self.Q = block, key, False

    def TON(self, IN, PT):
        self.Q = ton(self.block, self.key, bool(IN), PT, self.block.owner.now)
        return self.Q


def expression(scl):
    value = re.sub(r'"([A-Za-z_][\w]*)"', r'g["\1"]', scl)
    value = re.sub(r'(%[IQ]\d+\.\d+)', r'g["\1"]', value)
    value = re.sub(r'\bAND (?=(?:D?W)#16#)', '& ', value)
    value = re.sub(r'\bOR (?=(?:D?W)#16#|INT_TO_DWORD|WORD_TO_DWORD)', '| ', value)
    value = re.sub(r'\b(?:W|DW)#16#(\w+)', r'0x\1', value)
    value = re.sub(r'\bT#(\d+)s\b', lambda match: str(int(match[1]) * 1000), value)
    value = re.sub(r'\bT#(\d+)ms\b', r'\1', value)
    value = re.sub(r'\bUDINT#(\d+)', r'\1', value)
    value = re.sub(r'\bDINT#(-?\d+)(?!#)', r'\1', value)
    value = re.sub(r'#([A-Za-z_]\w*)', r'm.\1', value)
    value = re.sub(r'\b(?:WORD|DWORD|INT|DINT)_TO_(?:WORD|DWORD|INT|DINT|REAL)\(', 'int(', value)
    value = re.sub(r'SHR\(IN := ([^,]+), N := (\d+)\)', r'(\1 >> \2)', value)
    value = re.sub(r'SHL\(IN := ([^,]+), N := (\d+)\)', r'(\1 << \2)', value)
    value = re.sub(r'([\w.\[\]]+)\.%X(\d+)', r'((\1 >> \2) & 1)', value)
    value = re.sub(r'\b(AND|OR|NOT)\b', lambda match: match[0].lower(), value)
    value = value.replace('FALSE', 'False').replace('TRUE', 'True').replace('<>', '!=')
    value = re.sub(r'(?<![!<>=:])=(?!=)', '==', value)
    return value.replace(':=', '=')


def split_inline_statements(lines):
    """Split one-line IF/ELSIF/ELSE ... END_IF constructs into logical lines
    the statement joiner understands (dose/poll FBs use inline style)."""
    logical = []
    for line in lines:
        pending = [line.strip()]
        while pending:
            cur = pending.pop(0)
            if match := re.match(r'^((?:IF|ELSIF) .+? THEN) (.+)$', cur):
                pending[0:0] = [match[1], match[2]]
            elif match := re.match(r'^(ELSE) (.+)$', cur):
                pending[0:0] = [match[1], match[2]]
            elif '; END_IF;' in cur:
                head, tail = cur.split('; END_IF;', 1)
                pending[0:0] = [head + ';', 'END_IF;' + tail]
            elif '; END_FOR;' in cur:
                head, tail = cur.split('; END_FOR;', 1)
                pending[0:0] = [head + ';', 'END_FOR;' + tail]
            else:
                logical.append(cur)
    return logical


@lru_cache(maxsize=1)
def translated_blocks():
    sources = line_sources()
    joined = sources['05_LineControlCycle.scl'] + '\n' + sources['03_FB_DoseControl.scl']
    result = {}
    for match in re.finditer(r'^FUNCTION(?:_BLOCK)? "(\w+)"[^\n]*\n(.*?)^END_FUNCTION(?:_BLOCK)?(?:\s|$)', joined, re.S | re.M):
        name, raw = match.groups()
        raw = re.sub(r'//[^\n]*', '', raw).split('\nBEGIN', 1)[1]
        program = ['def run(m, g, now):']
        depth, lines, cases = 1, [], []
        for part in filter(None, map(str.strip, split_inline_statements(raw.splitlines()))):
            lines.append(part)
            if not (part.endswith((';', 'THEN', 'DO', 'OF', ':')) or part == 'ELSE'):
                continue
            line = ' '.join(lines).removesuffix(';')
            lines.clear()
            if line.startswith('CASE ') and line.endswith(' OF'):
                cases.append((depth, expression(line[5:-3]), False))
                continue
            if line == 'END_CASE':
                depth, _, _ = cases.pop()
                continue
            if line in {'END_IF', 'END_FOR'}:
                depth -= 1
                continue
            if labels := re.fullmatch(r'([\d, ]+):', line):
                depth, selector, seen = cases.pop()
                statement = f'{"elif" if seen else "if"} {selector} in ({labels[1]},):'
                cases.append((depth, selector, True))
            elif line.startswith('IF '):
                statement = f'if {expression(line[3:-5])}:'
            elif line.startswith('ELSIF '):
                depth -= 1
                statement = f'elif {expression(line[6:-5])}:'
            elif line == 'ELSE':
                depth -= 1
                statement = 'else:'
            elif loop := re.fullmatch(r'FOR (#\w+) := (\d+) TO (\d+) DO', line):
                statement = f'for {expression(loop[1])} in range({loop[2]}, {int(loop[3])+1}):'
            elif timer := re.fullmatch(r'#(\w+)\.TON\(IN := (.*), PT := (\S+), Q => (#\w+)\)', line):
                key, active, preset, target = timer.groups()
                statement = f'{expression(target)} = ton(m, {key!r}, {expression(active)}, {expression(preset)}, now)'
            elif line.startswith('"DB_DoseInstance"('):
                params = re.findall(r'(\w+) (:=|=>) (.+?)(?=, \w+ (?::=|=>) |\)$)', line)
                inputs = ', '.join(f'{n}={expression(e)}' for n, kind, e in params if kind == ':=')
                outputs = '; '.join(f'{expression(e)} = _out[{n!r}]' for n, kind, e in params if kind == '=>')
                statement = f"_out = g['DB_DoseInstance']({inputs}); {outputs}"
            elif line == '#ClockResult := RD_SYS_T(OUT => #Stamp)':
                statement = 'm.ClockResult = -1'
            elif line == 'RETURN':
                statement = 'return'
            else:
                statement = expression(line)
            program.append('    ' * depth + statement)
            if statement.endswith(':'):
                depth += 1
        assert not lines and not cases and depth == 1, (name, lines, cases, depth)
        scope = {'ton': ton,
                 'LIMIT': lambda MN, IN, MX: int(max(MN, min(IN, MX))),
                 'MIN': lambda IN1, IN2: IN1 if IN1 < IN2 else IN2,
                 'MAX': lambda IN1, IN2: IN1 if IN1 > IN2 else IN2,
                 'ABS': abs}
        try:
            code = compile('\n'.join(program), name, 'exec')
        except SyntaxError as exc:
            raise AssertionError('\n'.join(program)) from exc
        exec(code, scope)
        result[name] = scope['run']
    return result


class Instance(Fields):
    def __init__(self, owner, name, init=None, outputs=None):
        super().__init__(timers={})
        self.owner, self.name = owner, name
        self._outputs = outputs
        for key, value in (init or {}).items():
            setattr(self, key, value)

    def __call__(self, **params):
        for key, value in params.items():
            setattr(self, key, value)
        translated_blocks()[self.name](self, self.owner.tags, self.owner.now)
        if self._outputs:
            return {key: getattr(self, key, False) for key in self._outputs}


class Scan:
    def __init__(self, cycle_name="FC_LineControlCycle", *, real_dose=False, real_bst=False):
        self.cycle_name = cycle_name
        self.now = self.polls = self.decodes = self.seq = 0
        self.cw = Fields(TankMaterialView=[0]*7, DefaultFlightView_g=[0]*7,
                         OrderProtocol=0, OrderPlannedBatches=0, OrderDoneBatches=0, OrderTarget_g=[0]*11,
                         DoseProtocol=0, DoseNetBatch_g=0, DoseActual_g=[0]*11, DoseError_g=[0]*11,
                         DoseFlight_g=[0]*11, DoseLearnedFlight_g=[0]*11, DoseMedium_g=[0]*11, DoseSlow_g=[0]*11,
                         ManProtocol=0x4D414E31, ManCmdSpeed=0, ManCmdOn=[False]*54, ManCmdPrev=[False]*54,
                         DoseSettingsMagic=0, DoseSetMedium_g=[0]*11, DoseSetSlow_g=[0]*11,
                         DoseSetFlight_g=[0]*11, DoseSetTolerance_g=[0]*11,
                         DoseLearnMagic=0, DoseLearnErrLow_g=[0]*11,
                         DoseLearnErrHigh_g=[0]*11, DoseLearnCorrMax_g=[0]*11,
                         PrcMagic=0, PrcDumpOpenMs=0, PrcDumpCloseMs=0, PrcDumpCycles=0, PrcZeroReq=False)
        self.status = Fields(ManualRun=[False]*54, Trip=[False]*54, Silenced=[False]*54)
        self.material = Fields(TankMaterial=[0]*7, DefaultFlight_g=[0]*7)
        self.dose_runtime = Fields(
            Stimulus=Fields(Trip=[False]*11, Gross_g=0, StartReq=False, StopReq=False, ResetReq=False,
                            MediumRemain_g=[0]*11, SlowRemain_g=[0]*11,
                            LearnErrLow_g=[0]*11, LearnErrHigh_g=[0]*11, LearnCorrMax_g=[0]*11),
            Result=Fields(SelectK=[False]*11, RunReq=False, Done=False, StepNo=0, FaultCode=0,
                          Actual_g=[0]*11, Error_g=[0]*11, AppliedFlight_g=[0]*11,
                          LearnedFlight_g=[0]*11, NetBatch_g=0),
        )
        if real_dose:
            # Complete UDT_DoseStimulus/Result mirror (DB zeroes) for the real FB.
            self.dose_runtime.Stimulus = Fields(
                StartReq=False, StopReq=False, ResetReq=False, Permit=False,
                FeedbackValid=False, DriveReady=False, DriveFault=False, OutputDisabled=False,
                Closed=[False] * 11, Trip=[False] * 11, ScaleOK=False, Fresh=False, Gross_g=0,
                Capacity_g=0, EmptyBand_g=0, StableBand_g=0,
                Target_g=[0] * 11, MediumRemain_g=[0] * 11, SlowRemain_g=[0] * 11,
                Flight_g=[0] * 11, Tolerance_g=[0] * 11,
                LearnErrLow_g=[0] * 11, LearnErrHigh_g=[0] * 11, LearnCorrMax_g=[0] * 11,
                LearnEnable=[False] * 11,
                ProfileID=[0] * 11, Division_g=0, LearnPermit=False,
                MaxGap=0, MaxStep=0, MaxDose=0, MinSettle=0, ConfirmTime=0)
            self.dose_runtime.Result = Fields(
                SelectK=[False] * 11, RunReq=False, SelA=False, SelB=False, Done=False,
                StepNo=0, BinNo=0, FaultCode=0, Actual_g=[0] * 11, Error_g=[0] * 11,
                ObservedFlight_g=[0] * 11, AppliedFlight_g=[0] * 11, LearnedFlight_g=[0] * 11,
                LearnCount=[0] * 11, NetBatch_g=0)
        self.process_cfg = Fields(
            AutoProcessEnable=True,
            ProcessStopReq=False,
            ProcessResetReq=False,
            DoseMixReq=False,
            GrindReq=False,
            FinalRouteSilo2=False,
            GrindToExtruder=False,
            StageStartDelay=3000,
            BlowerWarmupDelay=5000,
            MillFeederDelay=10000,
            Mix1DryTime=180000,
            MixerDumpOpenTime=20000,
            MixerDumpCloseTime=10000,
            MixerDumpCycles=3,
            WeigherEmpty_g=5000,
            Status=Fields(Enabled=False, Running=False, Faulted=False, ActiveStep=0, FaultChannel=0, FinalRouteSilo2=False, Mix1Done=False, Paused=False, DumpCycle=0, BatchesDone=0),
        )
        # No gate or level feedback exists here, and only absolute I/Q tags are mapped.
        self.tags = dict.fromkeys(io_symbols(), False)
        self.tags['%I0.0'] = True
        self.tags.update(DB_SCADA_CW=self.cw, DB_OutputStatus=self.status, DB_ReceivingMaterial=self.material,
                         DB_LineControlRuntime=self.dose_runtime, DB_ProcessLineConfig=self.process_cfg,
                         DB_BST106=Fields(CurrentWeight_kg=39.62, EnableRTU=True, LinkHealthy=True, DisplayValid=True,
                                            Tare_g=0, ZeroReq=False, ZeroPending=False, ZeroWriteReq=False,
                                            ZeroWriteDone=False, ZeroWriteFault=False, ZeroRegAddr=40008,
                                            ZeroCmdWord=42253, ZeroPtr=None, WriteReq=False, WriteDone=False,
                                            WriteBusy=False, WriteError=False, WriteStatus=0),
                         DB_BSTPoll=self.poll, FC_BST106=self.decode, FC_DoseRuntimeBridge=lambda: None)
        for name in ('FC_LineTrips', 'FC_ManualCommandHandler', 'FC_OutputStatusControl', 'FC_LineControlCycle'):
            self.tags[name] = Instance(self, name)
        self.tags['DB_LineSupervisor'] = Instance(self, 'FB_LineSupervisor')
        self.tags['DB_ReceivingSequence'] = Instance(self, 'FB_ReceivingSequence')
        self.tags['DB_ProcessLineSequence'] = Instance(self, 'FB_ProcessLineSequence')
        if real_bst:
            poll = Instance(self, 'FB_BSTPoll', init={'Phase': 0, 'Good': False, 'WasEnabled': False,
                                                      'Initialized': False, 'PrevDone': False, 'WritePhase': 0})
            for timer_name in ('WaitPoll', 'Retry', 'Deadline', 'Age', 'WriteTimer'):
                setattr(poll, timer_name, Ton(poll, timer_name))
            self.tags['DB_BSTPoll'] = poll
            self.tags['FC_BST106'] = Instance(self, 'FC_BST106')
            self.tags['DB_BST106'] = Fields(
                Registers=[0] * 5, EnableRTU=True, LinkHealthy=False, DisplayValid=False,
                Valid=False, Stable=False, Fresh=False, NewFrame=False, LoadReq=False,
                LoadDone=False, LoadBusy=False, LoadError=False, LoadStatus=0, ReadReq=False,
                ReadDone=False, ReadBusy=False, ReadError=False, ReadStatus=0, UseFrames=False,
                PollPhase=0, LastError=0, RawValue=0, Overload=False, InstrumentFault=False,
                CurrentWeight_kg=0.0, Weight_g=0, FormatVerified=False, Tare_g=0, ZeroReq=False,
                ZeroPending=False, ZeroWriteReq=False, ZeroWriteDone=False, ZeroWriteFault=False,
                ZeroRegAddr=40008, ZeroCmdWord=42253, ZeroPtr=None, WriteReq=False, WriteDone=False,
                WriteBusy=False, WriteError=False, WriteStatus=0)
        if real_dose:
            dose = Instance(self, 'FB_DoseControl', init={
                'CurrentStep': 0, 'CurrentBin': 0, 'LatchedFault': 0, 'Armed': False,
                'PrevStart': False, 'PrevReset': False, 'Selected': 0, 'LastStep': 0,
                'Samples': 0, 'Speed': 0, 'StartGross': 0, 'Base': 0, 'AtCut': 0, 'Lo': 0, 'Hi': 0,
                'Target': [0] * 11, 'Medium': [0] * 11, 'Slow': [0] * 11, 'Flight': [0] * 11,
                'Tol': [0] * 11, 'StoredCount': [0] * 11, 'StoredFlight_g': [0] * 11,
                'Profile': [0] * 11, 'Eligible': [False] * 11, 'ScaleDivision': 0,
                'SelectK': [False] * 11, 'RunReq': False, 'SelA': False, 'SelB': False,
                'Done': False, 'StepNo': 0, 'BinNo': 0, 'FaultCode': 0,
                'Actual_g': [0] * 11, 'Error_g': [0] * 11, 'ObservedFlight_g': [0] * 11,
                'AppliedFlight_g': [0] * 11, 'LearnedFlight_g': [0] * 11,
                'LearnCount': [0] * 11, 'NetBatch_g': 0,
            }, outputs=['SelectK', 'RunReq', 'SelA', 'SelB', 'Done', 'StepNo', 'BinNo', 'FaultCode',
                        'Actual_g', 'Error_g', 'ObservedFlight_g', 'AppliedFlight_g',
                        'LearnedFlight_g', 'LearnCount', 'NetBatch_g'])
            for timer_name in ('Gap', 'StepTimer', 'DoseTimer', 'Settle', 'Confirm'):
                setattr(dose, timer_name, Ton(dose, timer_name))
            self.tags['FC_DoseRuntimeBridge'] = Instance(self, 'FC_DoseRuntimeBridge')
            self.tags['DB_DoseInstance'] = dose
        self.scan()

    def poll(self):
        self.polls += 1

    def decode(self):
        self.decodes += 1

    def scan(self, elapsed=1, *, pulse=True):
        self.now += elapsed
        if pulse:
            self.cw.Heartbeat += 1
        self.tags[self.cycle_name]()

    def command(self, action, argument=0):
        self.seq += 1
        self.cw.LineRequest = self.seq << 16 | action << 8 | argument
        self.scan()
        return self.cw.LineDecision & 255

    def arm(self, mode):
        assert self.command(5) == 1 and self.cw.EmergencyState == 0
        assert self.command(mode) == 1
        assert self.command(3) == 1
        self.scan()
        assert self.status.Armed

    def prepare_charge(self, tank, *, material=1):
        self.material.TankMaterial[tank] = material
        self.arm(2)

    def stop(self):
        self.cw.StopRequest += 1
        self.scan()
        assert self.cw.StopRequest == self.cw.StopAck
        assert not self.status.Armed and not self.cw.ChargeSelection

    @property
    def energized(self):
        return {symbol for addr, symbol in io_symbols().items() if addr.startswith('%Q') and self.tags[addr]}
