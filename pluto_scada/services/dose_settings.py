"""Per-tank dosing limits/speeds (DTS1) + manual learning bounds (DTS2).

The SCADA database is the source of truth: one row per weigher tank (TK1..TK10)
holding the speed thresholds (medium/slow remaining weight), the in-flight
cut-off weight, the dose tolerance, and the operator-entered learning bounds:
the plausible error window [err_low, err_high] (errors outside it are outliers
and are ignored by the learner) and the maximum correction per batch
(corr_max, 0 = no extra clamp). Rows are streamed to the PLC (DB_SCADA_CW DTS1/DTS2
extensions) on save, before every automatic dosing start, and once per
S7 (re)connection when saved, so the settings survive PLC restarts. The PLC bridge falls back
to its site defaults whenever a value is zero or DTS1/DTS2 is absent.
"""

from sqlalchemy import inspect, select, text

from pluto_scada.db.models import DoseTankSetting

TANKS = 10
MAX_G = 500_000_000
# Operator-set floor only: the PLC additionally requires Tolerance_g >= its
# StableBand_g (bridge/TIA site value, default 2000 g) and faults 10 below it.
MIN_TOLERANCE_G = 100

# Site defaults by tank group (operator sheet): TK1..TK6 run the big
# triggers, TK7..TK10 the small ones. Saved rows always override these.
DEFAULT_MEDIUM_G = 20_000
DEFAULT_SLOW_G = 10_000
DEFAULT_FLIGHT_G = 2_000
DEFAULT_MEDIUM_G_SMALL = 10_000
DEFAULT_SLOW_G_SMALL = 5_000
DEFAULT_FLIGHT_G_SMALL = 1_000
DEFAULT_TOLERANCE_G = 5_000
DEFAULT_ERR_LOW_G = -10_000
DEFAULT_ERR_HIGH_G = 10_000
DEFAULT_CORR_MAX_G = 0


def defaults():
    return [
        {
            'tank': tank,
            'medium_g': DEFAULT_MEDIUM_G if tank <= 6 else DEFAULT_MEDIUM_G_SMALL,
            'slow_g': DEFAULT_SLOW_G if tank <= 6 else DEFAULT_SLOW_G_SMALL,
            'flight_g': DEFAULT_FLIGHT_G if tank <= 6 else DEFAULT_FLIGHT_G_SMALL,
            'tolerance_g': DEFAULT_TOLERANCE_G,
            'err_low_g': DEFAULT_ERR_LOW_G,
            'err_high_g': DEFAULT_ERR_HIGH_G,
            'corr_max_g': DEFAULT_CORR_MAX_G,
        }
        for tank in range(1, TANKS + 1)
    ]


def _ensure_table(db):
    DoseTankSetting.__table__.create(db.get_bind(), checkfirst=True)
    existing = {c['name'] for c in inspect(db.get_bind()).get_columns('dose_tank_settings')}
    added = False
    for name, default in (('err_low_g', DEFAULT_ERR_LOW_G), ('err_high_g', DEFAULT_ERR_HIGH_G),
                          ('corr_max_g', DEFAULT_CORR_MAX_G)):
        if name not in existing:
            db.execute(text(
                f'ALTER TABLE dose_tank_settings ADD COLUMN {name} INTEGER NOT NULL DEFAULT {default}'))
            added = True
    if added:
        db.commit()
        db.expire_all()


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
                err_low_g=saved.err_low_g,
                err_high_g=saved.err_high_g,
                corr_max_g=saved.corr_max_g,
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
                f'تسامح الخزان {tank} أقل من الحد الأدنى المسموح ({MIN_TOLERANCE_G} جم)'
            )
        for key in ('err_low_g', 'err_high_g'):
            value = row.get(key)
            if type(value) is not int or not -MAX_G <= value <= MAX_G:
                raise ValueError(f'قيمة {key} للخزان {tank} خارج النطاق المسموح')
            values[key] = value
        value = row.get('corr_max_g')
        if type(value) is not int or not 0 <= value <= MAX_G:
            raise ValueError(f'قيمة corr_max_g للخزان {tank} خارج النطاق المسموح')
        values['corr_max_g'] = value
        if values['err_low_g'] > values['err_high_g']:
            raise ValueError(
                f'حدود خطأ التعلم للخزان {tank}: الحد الأدنى أكبر من الأقصى'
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
        obj.err_low_g = row['err_low_g']
        obj.err_high_g = row['err_high_g']
        obj.corr_max_g = row['corr_max_g']
        obj.updated_by = username
