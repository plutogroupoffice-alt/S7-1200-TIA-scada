"""CHG1 standard-access DB3 layout. No writes to PE/PA or raw marker bits."""
import struct

SCADA_DB = 3  # DB_SCADA_CW in the target TIA V17 project; no alternate DB.
MAGIC = b'CHG1'
EXT_START = LINE_REQUEST = 40
LINE_DECISION = 44
STOP_REQUEST = 48
HEARTBEAT = 52
EXT_SIZE = 20
ACTION = {'manual': 1, 'auto': 2, 'start': 3, 'charge': 4, 'ack': 5, 'mute': 6,
          'chargePause': 7, 'chargeResume': 8, 'doseMixStart': 9, 'doseMixStop': 10,
          'grindStart': 11, 'grindStop': 12}
REJECTION = {
    2: 'راجع نمط التشغيل، بدء التشغيل، وحالة الطوارئ',
    3: 'اختيار الشحن غير صالح',
    4: 'فيه مسار شحن قائم؛ أوقفه قبل اختيار مسار آخر',
    5: 'وحدة التحكم في بداية التهيئة؛ راجع الحالة',
    6: 'مصدر PLC الأقدم رفض الشحن بشروطه السابقة؛ راجع توافق مصادر CHG1',
    7: 'الشحن محظور: يوجد أوفرلود في المسار المختار',
    8: 'الشحن مرفوض: الخزان غير مخصّص للخامة المختارة',
    9: 'لا يوجد مسار شحن نشط لهذا الأمر',
}

# ORD1: work-order transfer appended after DBB107; offsets DBB0..107 unchanged.
ORDER_MAGIC = b'ORD1'
ORDER_START = 108
ORDER_PLANNED = ORDER_START + 4
ORDER_DONE = ORDER_PLANNED + 2
ORDER_TARGETS = ORDER_DONE + 2
ORDER_TANKS = 10
ORDER_WIRE = struct.Struct('>4s hh10i')


def selection(tank, source, grind):
    if not 1 <= tank <= 6 or source not in (1, 4) or (source == 4 and grind):
        raise ValueError('اختر خزان 1–6 ومصدرًا صالحًا؛ الجرش من الهوبر الخارجي فقط')
    return (source << 4) | (int(grind) << 3) | tank


def decode_extension(data):
    request, decision, stop, stopped, heartbeat, flags, selected, step = struct.unpack('>II6H', data)
    if flags & ~7 or step not in (0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100):
        raise ValueError('بيانات حالة الشحن غير صالحة')
    route = None
    if selected:
        tank, source, grind = selected & 7, selected >> 4, bool(selected & 8)
        selection(tank, source, grind)  # Fail closed on a layout mismatch.
        route = dict(tank=tank, source=source, grind=grind)
    # Bit 1 retains its old decoding for legacy PLCs; new sources leave it clear.
    return dict(armed=bool(flags & 1), autoReady=bool(flags & 2), hornMuted=bool(flags & 4),
                charge=route, step=step, request=request, decision=decision, stop=stop,
                stopped=stopped, heartbeat=heartbeat)
