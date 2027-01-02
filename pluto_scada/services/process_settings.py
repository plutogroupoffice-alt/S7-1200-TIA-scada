"""Mixer dump timings (PRC1): GT15 open/close durations and dump cycles per batch.

The SCADA database is the source of truth (single row); values are streamed to
the PLC (DB3 PRC1 extension) on save and before every automatic dosing start.
Without PRC1 the PLC keeps its DB_ProcessLineConfig site defaults (20 s / 10 s / 3).
"""

from pluto_scada.db.models import ProcessSetting

ROW_ID = 1
MIN_TIME_MS, MAX_TIME_MS = 1000, 3_600_000
MIN_CYCLES, MAX_CYCLES = 1, 20
DEFAULT_DUMP_OPEN_MS = 20_000
DEFAULT_DUMP_CLOSE_MS = 10_000
DEFAULT_DUMP_CYCLES = 3


def defaults():
    return {'dump_open_ms': DEFAULT_DUMP_OPEN_MS, 'dump_close_ms': DEFAULT_DUMP_CLOSE_MS,
            'dump_cycles': DEFAULT_DUMP_CYCLES}


def _ensure_table(db):
    ProcessSetting.__table__.create(db.get_bind(), checkfirst=True)


def validate(settings):
    if not isinstance(settings, dict):
        raise ValueError('إعدادات أزمنة التفريغ غير صالحة')
    result = {}
    for field, low, high in (('dump_open_ms', MIN_TIME_MS, MAX_TIME_MS),
                             ('dump_close_ms', MIN_TIME_MS, MAX_TIME_MS),
                             ('dump_cycles', MIN_CYCLES, MAX_CYCLES)):
        value = settings.get(field)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f'قيمة {field} خارج النطاق المسموح ({low}..{high})')
        result[field] = value
    return result


def load(db):
    """Saved timings merged over the site defaults."""
    _ensure_table(db)
    merged = defaults()
    row = db.get(ProcessSetting, ROW_ID)
    if row is not None:
        merged.update({'dump_open_ms': row.dump_open_ms, 'dump_close_ms': row.dump_close_ms,
                       'dump_cycles': row.dump_cycles, 'updated_by': row.updated_by,
                       'updated_at': row.updated_at.isoformat() if row.updated_at else None})
    return merged


def save(db, settings, username):
    """Upsert the single settings row. Caller commits."""
    values = validate(settings)
    _ensure_table(db)
    row = db.get(ProcessSetting, ROW_ID)
    if row is None:
        row = ProcessSetting(id=ROW_ID, **values, updated_by=username)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
        row.updated_by = username
    return {**values, 'updated_by': username}
