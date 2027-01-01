"""Per-tank dosing limits/speeds (DTS1).

The SCADA database is the source of truth: one row per weigher tank (TK1..TK10)
holding the speed thresholds (medium/slow remaining weight), the in-flight
cut-off weight and the dose tolerance. Rows are streamed to the PLC (DB3 DTS1
extension) on save and again before every automatic dosing start, so the
settings survive PLC/SCADA restarts and power loss. The PLC bridge falls back
to its site defaults whenever a value is zero or DTS1 is absent.
"""

from sqlalchemy import select

from pluto_scada.db.models import DoseTankSetting

TANKS = 10
MAX_G = 500_000_000
# PLC-side dose-cycle StableBand default; a tighter tolerance would fault the
# PLC dose cycle at step 0 (Tolerance_g must be >= StableBand_g).
MIN_TOLERANCE_G = 2_000

DEFAULT_MEDIUM_G = 100_000
DEFAULT_SLOW_G = 20_000
DEFAULT_FLIGHT_G = 0
DEFAULT_TOLERANCE_G = 5_000


def defaults():
    return [
        {
            'tank': tank,
            'medium_g': DEFAULT_MEDIUM_G,
            'slow_g': DEFAULT_SLOW_G,
            'flight_g': DEFAULT_FLIGHT_G,
            'tolerance_g': DEFAULT_TOLERANCE_G,
        }
        for tank in range(1, TANKS + 1)
    ]


def _ensure_table(db):
    DoseTankSetting.__table__.create(db.get_bind(), checkfirst=True)


def load(db):
    """All ten tank rows, stored values merged over the site defaults."""
    _ensure_table(db)
    stored = {row.tank_number: row for row in db.scalars(select(DoseTankSetting)).all()}
    rows = []
    for row in defaults():
        saved = stored.get(row['tank'])
        if saved is not None:
            row.update(
                medium_g=saved.medium_g,
                slow_g=saved.slow_g,
                flight_g=saved.flight_g,
                tolerance_g=saved.tolerance_g,
                updated_by=saved.updated_by,
                updated_at=saved.updated_at.isoformat() if saved.updated_at else None,
            )
        rows.append(row)
    return rows


def validate(rows):
    """Normalize and validate ten tank rows; raises ValueError (Arabic)."""
    if not isinstance(rows, list) or len(rows) != TANKS:
        raise ValueError('يلزم إعدادات الخزانات العشرة كاملة (TK1..TK10)')
    seen = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('صف إعدادات خزان غير صالح')
        tank = row.get('tank')
        if type(tank) is not int or not 1 <= tank <= TANKS:
            raise ValueError('رقم خزان غير صالح')
        if tank in seen:
            raise ValueError(f'إعدادات الخزان {tank} مكررة')
        values = {}
        for key in ('medium_g', 'slow_g', 'flight_g', 'tolerance_g'):
            value = row.get(key)
            if type(value) is not int or not 0 <= value <= MAX_G:
                raise ValueError(f'قيمة {key} للخزان {tank} خارج النطاق المسموح')
            values[key] = value
        if not values['medium_g'] > values['slow_g'] > values['flight_g'] >= 0:
            raise ValueError(
                f'حدود الخزان {tank}: يلزم SP1 أكبر من SP2 أكبر من الوزن الطاير'
            )
        if values['tolerance_g'] < MIN_TOLERANCE_G:
            raise ValueError(
                f'تسامح الخزان {tank} أقل من الحد الأدنى المسموح ({MIN_TOLERANCE_G // 1000} كجم)'
            )
        seen[tank] = {'tank': tank, **values}
    if sorted(seen) != list(range(1, TANKS + 1)):
        raise ValueError('يلزم إعدادات الخزانات العشرة كاملة (TK1..TK10)')
    return [seen[tank] for tank in range(1, TANKS + 1)]


def save(db, rows, username):
    """Upsert validated rows. Caller commits."""
    _ensure_table(db)
    for row in rows:
        obj = db.get(DoseTankSetting, row['tank'])
        if obj is None:
            obj = DoseTankSetting(tank_number=row['tank'])
            db.add(obj)
        obj.medium_g = row['medium_g']
        obj.slow_g = row['slow_g']
        obj.flight_g = row['flight_g']
        obj.tolerance_g = row['tolerance_g']
        obj.updated_by = username
