"""Generate the V17 review workbook and offline source bundle from canonical tags."""
import csv
from pathlib import Path
from zipfile import ZipFile
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'plc/legacy/commissioning_v17'
SRC = ROOT / 'plc/current/tia_v17'
SIM = ROOT / 'plc/simulation/plcsim'


def rows(path):
    with path.open(encoding='utf-8-sig') as stream:
        return list(csv.DictReader(stream))


def request_logic():
    # Channel IDs are derived from addresses, not from DB numbering or row order.
    tags = {r['PDF_label'].lower(): r['Address'] for r in rows(BASE/'IO.csv')}
    checks = []
    for name, addr in tags.items():
        if not addr.startswith('%Q'):
            continue
        byte, bit = map(int, addr[2:].split('.'))
        index = (byte - 2) * 8 + bit + 1
        trip = tags.get(name + '_ov')
        assert trip or name in ('sarena','q_siren_2') or name.startswith('gt_')
        checks.append(f'      {index}: #Supported := TRUE;' + (f' #Trip := {trip};' if trip else '') + f' // {name}')
    assert len(checks) == 50
    dose = [f'      {n}: #OwnerTrip := {tags[f"tk_{n}_ov"]};' for n in range(1,11)]
    return ((SRC/'ManualRequests.scl').read_text().replace('// CHANNEL_MAP', '\n'.join(checks))
            .replace('// OWNER_MAP', '\n'.join(dose)))


def simulation_sources():
    """Derive symbolic PLCSIM wiring from the FB's single authoritative interface."""
    fb = (SIM / 'FB_SharedDose.scl').read_text(encoding='utf8')
    params, types = [], []
    for kind, field, op in [('INPUT', 'Stimulus', ':='), ('OUTPUT', 'Result', '=>')]:
        body = fb.split('VAR_' + kind + '\n', 1)[1].split('END_VAR', 1)[0]
        types.append(f'TYPE "UDT_Dose{field}"\nVERSION : 0.1\n   STRUCT\n{body}   END_STRUCT;\nEND_TYPE\n')
        for line in body.splitlines():
            name = line.split(':')[0].strip()
            assert name.isidentifier() and line.endswith(';')
            params.append(f'      {name} {op} "DB_DoseSim".{field}.{name}')
    yield '01_DoseTypes.udt', '\n'.join(types)
    yield '02_DB_DoseSim.db', '''DATA_BLOCK "DB_DoseSim"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
NON_RETAIN
   STRUCT
      Stimulus : "UDT_DoseStimulus";
      Result : "UDT_DoseResult";
   END_STRUCT;
BEGIN
END_DATA_BLOCK

DATA_BLOCK "DB_BST106"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
NON_RETAIN
   STRUCT
      EnableRTU : Bool;
      LoadReq : Bool;
      LoadDone : Bool;
      LoadError : Bool;
      LoadStatus : Word;
      ReadReq : Bool;
      ReadDone : Bool;
      ReadBusy : Bool;
      ReadError : Bool;
      ReadStatus : Word;
      LastError : Word;
      PollPhase : Int;
      UseFrames : Bool;
      FormatVerified : Bool;
      LinkHealthy : Bool;
      NewFrame : Bool;
      Registers : Array[0..4] of Word;
      Fresh : Bool;
      Valid : Bool;
      Stable : Bool;
      Overload : Bool;
      InstrumentFault : Bool;
      RawValue : DInt;
      Weight_g : DInt;
      CurrentWeight_kg : Real;
      DisplayValid : Bool;
   END_STRUCT;
BEGIN
END_DATA_BLOCK

// Assign number 100 manually in TIA. Standard access for the F1 reader.
DATA_BLOCK "DB_SCADA_CW"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
NON_RETAIN
   STRUCT
      Signature : Word;
      Quality : Word;
      Weight_kg : Real;
      MonitorProtocol : DWord;
      ReviewRequest : Word;
      ReviewMode : Word;
      EmergencyState : Word;
      SeenHealthy : Bool;
      AckArmed : Bool;
      RequestPacket : DWord;
      Decision : DWord;
      StartEvent : Word;
      StopEvent : Word;
      SessionReady : Bool;
      RequestedTK : Word;
      RequestedSpeed : Word;
   END_STRUCT;
BEGIN
END_DATA_BLOCK
'''
    yield '03_FB_SharedDose.scl', fb + '\n' + (SRC/'FC_BST106.scl').read_text(encoding='utf8') + '\n' + (SRC/'FB_BSTPoll.scl').read_text(encoding='utf8')
    yield '04_DB_DoseInstance.db', '''DATA_BLOCK "DB_DoseInstance"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
NON_RETAIN
"FB_SharedDose"
BEGIN
END_DATA_BLOCK

DATA_BLOCK "DB_BSTPoll"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
NON_RETAIN
"FB_BSTPoll"
BEGIN
END_DATA_BLOCK
'''
    yield '05_FC_DoseSim.scl', request_logic() + '\n' + '''FUNCTION "FC_DoseSim" : Void
VERSION : 0.1
BEGIN
   "DB_BSTPoll"();
   "FC_BST106"();
   "DB_SCADA_CW".Signature := W#16#4357;
   // Request arbitration only; no output assignment.
   "DB_SCADA_CW".MonitorProtocol := DW#16#52455132;
   IF NOT %I0.0 THEN
      "DB_SCADA_CW".EmergencyState := W#16#1;
      "DB_SCADA_CW".SeenHealthy := FALSE;
      "DB_SCADA_CW".AckArmed := FALSE;
      "DB_SCADA_CW".ReviewMode := W#16#0;
   ELSIF NOT "DB_SCADA_CW".SeenHealthy THEN
      "DB_SCADA_CW".SeenHealthy := TRUE;
      "DB_SCADA_CW".EmergencyState := W#16#2;
      "DB_SCADA_CW".ReviewMode := W#16#0;
      "DB_SCADA_CW".AckArmed := FALSE;
   ELSIF "DB_SCADA_CW".EmergencyState = W#16#2 THEN
      IF "DB_SCADA_CW".ReviewRequest = W#16#0 THEN
         "DB_SCADA_CW".AckArmed := TRUE;
      ELSIF "DB_SCADA_CW".AckArmed AND ("DB_SCADA_CW".ReviewRequest = W#16#3) THEN
         "DB_SCADA_CW".EmergencyState := W#16#0;
         "DB_SCADA_CW".AckArmed := FALSE;
      END_IF;
   ELSIF ("DB_SCADA_CW".ReviewRequest = W#16#1) OR ("DB_SCADA_CW".ReviewRequest = W#16#2) THEN
      "DB_SCADA_CW".ReviewMode := "DB_SCADA_CW".ReviewRequest;
   END_IF;
   "DB_SCADA_CW".ReviewRequest := W#16#0;
   "DB_SCADA_CW".Weight_kg := "DB_BST106".CurrentWeight_kg;
   IF "DB_BST106".EnableRTU AND "DB_BST106".LinkHealthy AND "DB_BST106".DisplayValid THEN
      "DB_SCADA_CW".Quality := W#16#0001;
   ELSE
      "DB_SCADA_CW".Quality := W#16#0000;
   END_IF;
   "FC_ManualRequests"();
END_FUNCTION
'''
    yield 'README.md', (SRC / 'README.md').read_text(encoding='utf8')



def isolated_q_sources():
    """Isolated unloaded output test only: exclusive single-channel bench, never the site sequence.

    Explicit bench build only. Standard packages never include these assignments.
    The bench must be reset between sessions; REQ2 has no heartbeat.
    """
    from tools.validate_mapping import channels
    mapped = channels(rows(BASE/'IO.csv'))
    sources = dict(simulation_sources())
    sources['02_DB_DoseSim.db'] += '''
DATA_BLOCK "DB_IsolatedBench"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
NON_RETAIN
   STRUCT
    Active : Word;
    Renew : Bool;
    LimitTimer : IEC_TIMER;
   END_STRUCT;
BEGIN
END_DATA_BLOCK
'''
    fc = sources['05_FC_DoseSim.scl'].replace('DW#16#52455132','DW#16#51425432')
    # FC3 consumes the one-scan review word. Reserved high-bit pulses cannot
    # select a mode, acknowledge an alarm, or generate a StartEvent.
    clear = '   "DB_SCADA_CW".ReviewRequest := W#16#0;'
    assert fc.count(clear) == 1
    fc = fc.replace(clear, '''   "DB_IsolatedBench".Renew := ("DB_IsolatedBench".Active <> W#16#0) AND
      ("DB_SCADA_CW".ReviewRequest = (W#16#8000 OR "DB_IsolatedBench".Active));
''' + clear)
    guard = 'ELSIF #IsDose AND (#Owner <> 0) THEN'
    assert fc.count(guard) == 1
    fc = fc.replace(guard, '''ELSIF "DB_IsolatedBench".Active <> W#16#0 THEN
            #ResultCode := 8;
         ''' + guard)
    active = '"DB_IsolatedBench".Active'
    db = '"DB_SCADA_CW".'
    # Consume the one-scan events AFTER arbitration. Drop the latch on a trip;
    # clearing the input or reconnecting cannot set it again without a new event.
    lines = ['FUNCTION "FC_IsolatedQ" : Void', 'VERSION : 0.1', 'BEGIN',
             f'   IF ({db}EmergencyState <> W#16#0) OR ({db}ReviewMode <> W#16#1) OR NOT {db}SessionReady OR (({db}StopEvent <> W#16#0) AND ({db}StopEvent = {active})) THEN',
             f'      {active} := W#16#0;',
             f'   ELSIF {db}StartEvent <> W#16#0 THEN',
             f'      {active} := {db}StartEvent;', '   END_IF;']
    for item in mapped:
        n, trip = item['channel'], item['overload']
        if trip != 'NOT_MAPPED':
            lines.extend([f'   IF ({active} = W#16#{n:X}) AND {trip} THEN',
                          f'      {active} := W#16#0;', '   END_IF;'])
    lines.extend([
        f'   "DB_IsolatedBench".LimitTimer.TON(IN := ({active} <> W#16#0) AND NOT "DB_IsolatedBench".Renew, PT := T#5s);',
        '   IF "DB_IsolatedBench".LimitTimer.Q THEN',
        f'      {active} := W#16#0;', '   END_IF;',
        f'   IF {active} = W#16#0 THEN',
        f'      {db}RequestedTK := W#16#0;',
        f'      {db}RequestedSpeed := W#16#0;', '   END_IF;'])
    for item in mapped:
        lines.append(f"   {item['output']} := {active} = W#16#{item['channel']:X};")
    lines.append('END_FUNCTION')
    header = 'FUNCTION "FC_DoseSim" : Void'
    call = '   "FC_ManualRequests"();'
    assert fc.count(header) == fc.count(call) == 1
    fc = fc.replace(header, '\n'.join(lines)+'\n\n'+header)
    fc = fc.replace(call, call+'\n   "FC_IsolatedQ"();')
    sources['05_FC_DoseSim.scl'] = fc.replace('Request arbitration only; no output assignment.',
                                            'QBT2: PHYSICAL OUTPUT TEST ONLY. Disconnect all loads. Never for plant operation.')
    return {k:v for k,v in sources.items() if k.endswith(('.udt','.db','.scl'))}


def lamp_sources():
    """LMP1 educational panel. Never substitute this for a drive program."""
    from tools.validate_mapping import channels
    mapped = channels(rows(BASE/'IO.csv'))
    sources = dict(simulation_sources())
    sources['02_DB_DoseSim.db'] += '''
DATA_BLOCK "DB_LampPanel"
{ S7_Optimized_Access := 'TRUE' }
VERSION : 0.1
NON_RETAIN
   STRUCT
      Lit : Array[1..53] of Bool;
      // Symbolic process inputs. No invented physical addresses.
      WAIT_ADD_LMP : Bool;
      ALM_FEED_TMO : Bool;
      MuteRequest : Bool;
      Silenced : Array[1..53] of Bool;
      AlarmMuted : Bool;
      AlarmPulse : Bool;
   END_STRUCT;
BEGIN
END_DATA_BLOCK
'''
    lines = ['FUNCTION "FC_LampPanel" : Void', 'VERSION : 0.1', 'VAR_TEMP',
             '   Permit : Bool;', '   Alarm : Bool;', '   Stamp : DTL;', '   ClockResult : Int;', 'END_VAR', 'BEGIN',
             '   #Permit := "DB_SCADA_CW".SessionReady AND ("DB_SCADA_CW".ReviewMode = W#16#1) AND ("DB_SCADA_CW".EmergencyState = W#16#0);',
             '   #ClockResult := RD_SYS_T(OUT => #Stamp);',
             '   "DB_LampPanel".AlarmPulse := TRUE;',
             '   IF #ClockResult = 0 THEN',
             '      "DB_LampPanel".AlarmPulse := #Stamp.NANOSECOND < UDINT#500000000;',
             '   END_IF;',
             '   "DB_LampPanel".AlarmMuted := "DB_LampPanel".ALM_FEED_TMO AND ("DB_LampPanel".AlarmMuted OR "DB_LampPanel".MuteRequest);',
             '   #Alarm := "DB_LampPanel".ALM_FEED_TMO AND NOT "DB_LampPanel".AlarmMuted;']
    for item in mapped:
        ch, trip = item['channel'], item['overload']
        latch = f'"DB_LampPanel".Lit[{ch}]'
        reset = f'NOT #Permit OR ("DB_SCADA_CW".StopEvent = W#16#{ch:X})'
        if trip != 'NOT_MAPPED':
            reset += f' OR {trip}'
            muted = f'"DB_LampPanel".Silenced[{ch}]'
            lines.append(f'   {muted} := {trip} AND ({muted} OR "DB_LampPanel".MuteRequest);')
            lines.append(f'   #Alarm := #Alarm OR ({trip} AND NOT {muted});')
        lines.extend([f'   IF {reset} THEN', f'      {latch} := FALSE;',
                      f'   ELSIF "DB_SCADA_CW".StartEvent = W#16#{ch:X} THEN',
                      f'      {latch} := TRUE;', '   END_IF;'])
    for item in mapped:
        value = f'"DB_LampPanel".Lit[{item["channel"]}]'
        if item['tag'] == 'sarena':
            value += ' OR (#Permit AND #Alarm AND "DB_LampPanel".AlarmPulse)'
        elif item['tag'] == 'q_siren_2':
            value += (' OR (#Permit AND ("DB_LampPanel".WAIT_ADD_LMP OR '
                      '("DB_LampPanel".ALM_FEED_TMO AND NOT "DB_LampPanel".AlarmMuted AND "DB_LampPanel".AlarmPulse)))')
        lines.append(f"   {item['output']} := {value};")
    lines.append('END_FUNCTION')
    header = 'FUNCTION "FC_DoseSim" : Void'
    call = '   "FC_ManualRequests"();'
    fc = sources['05_FC_DoseSim.scl']
    assert fc.count(header) == fc.count(call) == fc.count('DW#16#52455132') == 1
    fc = fc.replace(header, '\n'.join(lines)+'\n\n'+header)
    fc = fc.replace(call, call+'\n   "FC_LampPanel"();')
    clear = '   "DB_SCADA_CW".ReviewRequest := W#16#0;'
    assert fc.count(clear) == 1
    fc = fc.replace(clear, '   "DB_LampPanel".MuteRequest := "DB_SCADA_CW".ReviewRequest = W#16#4;\n' + clear)
    fc = fc.replace('DW#16#52455132','DW#16#4C4D5032')
    sources['05_FC_DoseSim.scl'] = fc.replace('Request arbitration only; no output assignment.',
                                            'LMP2: physical teaching lamps only. Not for drives.')
    return {k:v for k,v in sources.items() if k.endswith(('.udt','.db','.scl'))}


def marker_sources():
    """MRK1: exclusive DWORD mailboxes for the educational panel."""
    from tools.marker_plan import allocation
    files = lamp_sources()
    db = '02_DB_DoseSim.db'
    files[db] = files[db].replace('      Lit :', '      LastSeq : Array[1..53] of DWord;\n      Lit :')
    key = '05_FC_DoseSim.scl'
    fc = files[key].replace('4C4D5032','4D524B31').replace('LMP2:', 'MRK1:')
    fc = fc.replace('    Packet : DWord;', '    Slot : Int;\n    Packet : DWord;')
    a = fc.index('   #Packet := "DB_SCADA_CW".RequestPacket;')
    b = fc.index('   #Channel := DWORD_TO_INT',a)
    end = fc.index('   "DB_SCADA_CW".Decision :=',b)
    slots = [(n,addr) for n,_,addr,*_ in allocation()]
    seq = '(#Packet AND DW#16#FFFF0000)'
    last = '"DB_LampPanel".LastSeq'
    lines = ['   IF NOT "DB_SCADA_CW".SessionReady THEN']
    for n,addr in slots:
        lines.extend([f'      {last}[{n}] := {addr} AND DW#16#FFFF0000;',
                      f'      {addr} := ({addr} AND DW#16#FFFFFF00) OR DW#16#86;'])
    lines += ['      "DB_SCADA_CW".SessionReady := TRUE;', '      RETURN;', '   END_IF;', '   #Slot := 0;']
    for n,addr in slots:
        lines += ['   IF #Slot = 0 THEN', f'      #Packet := {addr};',
                  '      IF (#Packet <> DW#16#0) AND ((#Packet AND DW#16#80) = DW#16#0) THEN',
                  f'         #Slot := {n};', '      END_IF;', '   END_IF;']
    lines += ['   IF #Slot = 0 THEN', '      RETURN;', '   END_IF;']
    body = fc[b:end].replace('IF #Supported AND', f'IF (#Slot = #Channel) AND ({seq} <> {last}[#Slot]) AND #Supported AND')
    lines += [body, f'   {last}[#Slot] := {seq};',
              '   #Packet := (#Packet AND DW#16#FFFFFF00) OR DW#16#80 OR INT_TO_DWORD(#ResultCode);',
              '   CASE #Slot OF']
    lines += [f'      {n}: {addr} := #Packet;' for n,addr in slots]
    lines += ['   END_CASE;']
    files[key] = fc[:a] + '\n'.join(lines) + '\n' + fc[fc.index('END_FUNCTION',end):]
    return files


def main():
    old, new = rows(BASE/'IO.csv'), rows(SIM/'VFD.csv')
    assert len(old) == 82 and len(new) == 3
    assert len({r['Address'] for r in old+new}) == 85
    assert len({r['PDF_label'].lower() for r in old+new}) == 85
    book = Workbook()
    sheet = book.active
    sheet.title = 'PLC Tags'
    sheet.append(['Name','Data Type','Logical Address','Status','Source'])
    for tag in old+new:
        sheet.append([tag['PDF_label'],'Bool',tag['Address'], 'PROPOSED' if tag in new else 'EXISTING',
                      tag['Note'] if tag in new else 'PDF p.'+tag['Page']])
    sheet.append(['Emergency_OK','Bool','%I0.0','MONITOR','NC 24V DC'])
    speed = book.create_sheet('VFD - Simulation only')
    speed.append(['Preset','RUN','A','B','Note'])
    for label,a,b in [('Fast',1,1),('Medium',1,0),('Slow',0,0)]:
        speed.append([label,1,a,b,'Confirm VFD manual before use'])
    speed.append(['Stopped',0,'–','–','Wait for output disabled feedback'])
    mapping = book.create_sheet('Contactors')
    mapping.append(['Bin','Select request','Overload','Feedback','Status'])
    tags = {r['PDF_label']:r['Address'] for r in old}
    for i in range(1,11):
        mapping.append([i,tags[f'tk_{i}'],tags[f'tk_{i}_ov'],'UNMAPPED','Simulation only'])
    for ws in book:
        ws.freeze_panes='A2'
        ws.auto_filter.ref=ws.dimensions
        for col,width in zip('ABCDE',[24,22,23,24,46]):
            ws.column_dimensions[col].width=width
        for row in ws:
            for cell in row:
                header=cell.row==1
                proposed=ws==sheet and cell.row>83
                color='123952' if header else 'FFE0A3' if proposed else 'E3F2F1' if cell.row%2==0 else 'FFFFFF'
                cell.fill=PatternFill('solid',fgColor=color)
                cell.font=Font(name='Calibri',bold=header or proposed,color='FFFFFF' if header else '183448')
    dest=ROOT/'dist'
    dest.mkdir(exist_ok=True)
    file=dest/'Project5_V17_Tags_REVIEW.xlsx'
    book.save(file)
    assert [(r[0],r[2]) for r in list(load_workbook(file).active.values)[1:-1]] == [(r['PDF_label'],r['Address']) for r in old+new]
    with ZipFile(dest/'Project5_V17_SharedDose.zip','w') as z:
        z.write(file,file.name)
        for name, text in simulation_sources():
            if name != 'README.md':
                assert '%Q' not in text and '%M' not in text
                for line in text.splitlines():
                    if '%I' in line:
                        assert 'IF NOT %I0.0 THEN' in line or '#Trip := %I' in line or '#OwnerTrip := %I' in line
            z.writestr(name, text.replace('\n','\r\n').encode('utf-8-sig'))


if __name__=='__main__':
    main()
