"""TKS1: optional upper-tank configuration mailbox at the end of CHG1 DB3.

Nothing in this extension commands motion or accepts dosing/learning results.
"""
import struct
from dataclasses import dataclass

from pluto_scada.plc import line_control as chg

START = chg.EXT_START + chg.EXT_SIZE
MAGIC = b'TKS1'
REQUEST = START + 4
DECISION = START + 8
MATERIAL_VIEW = START + 12
FLIGHT_VIEW = MATERIAL_VIEW + 12
TANKS = 6
MAX_FLIGHT_G = 100_000  # Same upper limit as the existing default flight weight reference.
ECHO_MASK = 0xFFE00000  # Sequence (8 bits) and tank (3 bits).
WIRE = struct.Struct('>4sII6h6i')
REJECTIONS = {
    2: 'أوقف الخط قبل تعديل إعدادات الخزان',
    3: 'رقم الخزان أو الخامة أو الوزن الطاير الافتراضي غير صالح',
    5: 'وحدة التحكم في بداية التهيئة؛ أعد قراءة الإعدادات',
}


@dataclass(frozen=True)
class TankSetting:
    material: int
    default_flight_g: int

    def __post_init__(self):
        if type(self.material) is not int or self.material not in (0, 1, 4):
            raise ValueError('نوع الخامة غير صالح')
        if type(self.default_flight_g) is not int or not 0 <= self.default_flight_g <= MAX_FLIGHT_G:
            raise ValueError('الوزن الطاير الافتراضي من 0 إلى 100 كجم بدقة جرام')
        if self.material == 0 and self.default_flight_g:
            raise ValueError('لا يُحفظ وزن طاير لخزان غير مخصّص')


@dataclass(frozen=True)
class SettingsFrame:
    request: int
    decision: int
    tanks: tuple[TankSetting, ...]

    def tank(self, number: int) -> TankSetting:
        return self.tanks[tank_index(number)]


def tank_index(number: int) -> int:
    if type(number) is not int or not 1 <= number <= TANKS:
        raise ValueError('اختر خزانًا علويًا من 1 إلى 6')
    return number - 1


def decode(data) -> SettingsFrame:
    if len(data) != WIRE.size:
        raise ValueError('مصادر PLC لا تدعم إعدادات الخزانات TKS1 أو القراءة غير مكتملة')
    magic, request, decision, *rows = WIRE.unpack(data)
    if magic != MAGIC:
        raise ValueError('مصادر PLC لا تدعم إعدادات الخزانات TKS1')
    return SettingsFrame(request, decision, tuple(TankSetting(m, g) for m, g in zip(rows[:TANKS], rows[TANKS:])))


def packet(sequence: int, tank: int, setting: TankSetting) -> int:
    tank_index(tank)
    if not 1 <= sequence <= 255:
        raise ValueError('رقم المعاملة غير صالح')
    # One DWORD: sequence [31:24], tank [23:21], material [20:18], grams [17:0].
    return (sequence << 24) | (tank << 21) | (setting.material << 18) | setting.default_flight_g
