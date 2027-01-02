"""CHG1 standard-access DB3 layout. No writes to PE/PA or raw marker bits."""
import struct

SCADA_DB = 3  # Default DB_SCADA_CW number; the S7 manager auto-detects the real number by CW/CHG1 signature when a site project renumbered it.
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
    3: 'طلب غير صالح أو أمر غير مدعوم في برنامج PLC الحالي — راجع توافق إصدارات SCADA وPLC',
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

# DOS1: live dosing readback appended after ORD1 (DBB156..403); DBB0..155 unchanged.
DOSE_MAGIC = b'DOS1'
DOSE_START = ORDER_TARGETS + 40          # 156
DOSE_NET = DOSE_START + 4                # 160
DOSE_ACTUAL = DOSE_NET + 4               # 164
DOSE_ERROR = DOSE_ACTUAL + 40            # 204
DOSE_FLIGHT = DOSE_ERROR + 40            # 244
DOSE_LEARNED = DOSE_FLIGHT + 40          # 284
DOSE_MEDIUM = DOSE_LEARNED + 40          # 324
DOSE_SLOW = DOSE_MEDIUM + 40             # 364
DOSE_SIZE = DOSE_SLOW + 40 - DOSE_START  # 248
DOSE_WIRE = struct.Struct('>4s i 10i 10i 10i 10i 10i 10i')

# MAN1: shared HMI/SCADA manual commands appended after DOS1 (DBB404..423); DBB0..403 unchanged.
# One maintained bit per %Q channel (1..53): rising edge = start, falling edge = stop.
# The HMI panel and SCADA write the same bits; PLC FC_ManualCommandHandler applies the
# packet validations (ManualReady, trip, single TK owner, speed 1..3). Display color on
# both panels follows the actual %Q image, never the command bit.
MAN_MAGIC = b'MAN1'
MAN_START = DOSE_START + DOSE_SIZE   # 404: ManProtocol DWord
MAN_SPEED = MAN_START + 4            # 408: ManCmdSpeed Word (1..3, dosing screws only)
MAN_BITS = MAN_SPEED + 2             # 410: ManCmdOn[1..53] -> DBX410.0..416.4
MAN_PREV_OFF = 418 * 8               # bit 3344 -> DBX418.0: ManCmdPrev[1..53] PLC edge memory (never written externally;
                                     # TIA word-aligns the array start, leaving DBX416.5..417.7 as padding)
MAN_CHANNELS = 53


def man_bit(channel):
    """(byte offset, bit) of ManCmdOn[channel] in DB3; channel is the 1..53 %Q index."""
    if not 1 <= channel <= MAN_CHANNELS:
        raise ValueError('قناة MAN1 خارج النطاق 1..53')
    return MAN_BITS + (channel - 1) // 8, (channel - 1) % 8


# DTS1: per-tank dosing limits/speeds appended after MAN1 (DBB426..589); DBB0..425 unchanged.
# NOTE: TIA byte-aligns the ManCmdPrev Bool array (starts DBX418.0; DBX416.5..417.7
# is padding), so DTS1/DTS2/PRC1 sit 2 bytes past the packed layout — verified
# against a real TIA V17 compile of DB_SCADA_CW (site offsets 426/590/714).
# SCADA keeps the source of truth in its database and streams the values here;
# the PLC dose bridge copies them over its site defaults each cycle (magic-gated).
DOSE_SETTINGS_MAGIC = b'DTS1'
DOSE_SETTINGS_START = 426
DOSE_SETTINGS_MEDIUM = DOSE_SETTINGS_START + 4          # 430
DOSE_SETTINGS_SLOW = DOSE_SETTINGS_MEDIUM + 40          # 470
DOSE_SETTINGS_FLIGHT = DOSE_SETTINGS_SLOW + 40          # 510
DOSE_SETTINGS_TOLERANCE = DOSE_SETTINGS_FLIGHT + 40     # 550
DOSE_SETTINGS_SIZE = DOSE_SETTINGS_TOLERANCE + 40 - DOSE_SETTINGS_START  # 164
DOSE_SETTINGS_WIRE = struct.Struct('>4s 10i 10i 10i 10i')


def decode_dose_settings(data):
    """DTS1 mirror: per-tank medium/slow/flight/tolerance grams (TK1..TK10)."""
    if len(data) != DOSE_SETTINGS_WIRE.size:
        raise ValueError('بيانات حدود التنسيب DTS1 غير صالحة')
    magic, *rest = DOSE_SETTINGS_WIRE.unpack(bytes(data))
    if magic != DOSE_SETTINGS_MAGIC:
        raise ValueError('امتداد DTS1 غير موجود في DB3')
    return {
        'medium_g': list(rest[0:10]),
        'slow_g': list(rest[10:20]),
        'flight_g': list(rest[20:30]),
        'tolerance_g': list(rest[30:40]),
    }


# DTS2: per-tank manual learning error window + correction cap, appended after DTS1 (DBB590..713).
# The PLC dose FB learns only from errors inside [err_low, err_high]; outside values are
# treated as outliers and ignored. corr_max_g == 0 disables the extra per-batch clamp.
DOSE_LEARN_MAGIC = b'DTS2'
DOSE_LEARN_START = DOSE_SETTINGS_START + DOSE_SETTINGS_SIZE      # 590
DOSE_LEARN_ERR_LOW = DOSE_LEARN_START + 4                        # 594
DOSE_LEARN_ERR_HIGH = DOSE_LEARN_ERR_LOW + 40                    # 634
DOSE_LEARN_CORR_MAX = DOSE_LEARN_ERR_HIGH + 40                   # 674
DOSE_LEARN_SIZE = DOSE_LEARN_CORR_MAX + 40 - DOSE_LEARN_START    # 124
DOSE_LEARN_WIRE = struct.Struct('>4s 10i 10i 10i')

# PRC1: operator-entered mixer dump timings + manual weigher-zero request, appended after DTS2 (DBB714..728).
PROCESS_MAGIC = b'PRC1'
PROCESS_START = DOSE_LEARN_START + DOSE_LEARN_SIZE            # 714
PROCESS_DUMP_OPEN = PROCESS_START + 4                         # 718
PROCESS_DUMP_CLOSE = PROCESS_DUMP_OPEN + 4                    # 722
PROCESS_DUMP_CYCLES = PROCESS_DUMP_CLOSE + 4                  # 726
PROCESS_ZERO_BYTE = PROCESS_DUMP_CYCLES + 2                   # 728, bit 0: manual weigher-zero request
PROCESS_WIRE = struct.Struct('>4s i i h')


def decode_dose_learn_settings(data):
    """DTS2 mirror: per-tank learning error window/cap grams (TK1..TK10)."""
    if len(data) != DOSE_LEARN_WIRE.size:
        raise ValueError('بيانات حدود تعلم الخطأ DTS2 غير صالحة')
    magic, *rest = DOSE_LEARN_WIRE.unpack(bytes(data))
    if magic != DOSE_LEARN_MAGIC:
        raise ValueError('امتداد DTS2 غير موجود في DB3')
    return {
        'err_low_g': list(rest[0:10]),
        'err_high_g': list(rest[10:20]),
        'corr_max_g': list(rest[20:30]),
    }


def decode_dose_readback(data):
    """DOS1 mirror of FB_DoseControl Result/Stimulus for the live F1 display."""
    if len(data) != DOSE_WIRE.size:
        raise ValueError('بيانات قراءة التنسيب الحية غير صالحة')
    values = DOSE_WIRE.unpack(data)
    if values[0] != DOSE_MAGIC:
        raise ValueError('بيانات قراءة التنسيب الحية غير صالحة')
    arrays = [list(values[2 + i * 10:2 + (i + 1) * 10]) for i in range(6)]
    return dict(net_g=values[1], actual_g=arrays[0], error_g=arrays[1], flight_g=arrays[2],
                learned_g=arrays[3], medium_g=arrays[4], slow_g=arrays[5])


def selection(tank, source, grind):
    if not 1 <= tank <= 6 or source not in (1, 4) or (source == 4 and grind):
        raise ValueError('اختر خزان 1–6 ومصدرًا صالحًا؛ الجرش من الهوبر الخارجي فقط')
    return (source << 4) | (int(grind) << 3) | tank


def decode_extension(data):
    request, decision, stop, stopped, heartbeat, flags, selected, step = struct.unpack('>II6H', data)
    if flags & ~15 or step not in (0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 100):
        raise ValueError('بيانات حالة الشحن غير صالحة')
    route = None
    if selected:
        tank, source, grind = selected & 7, selected >> 4, bool(selected & 8)
        selection(tank, source, grind)  # Fail closed on a layout mismatch.
        route = dict(tank=tank, source=source, grind=grind)
    # Bit 1 retains its old decoding for legacy PLCs; new sources leave it clear.
    # Bit 3 mirrors the latched process-sequence fault (FB_ProcessLineSequence #Faulted).
    return dict(armed=bool(flags & 1), autoReady=bool(flags & 2), hornMuted=bool(flags & 4),
                processFaulted=bool(flags & 8),
                charge=route, step=step, request=request, decision=decision, stop=stop,
                stopped=stopped, heartbeat=heartbeat)
