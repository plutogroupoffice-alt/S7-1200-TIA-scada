"""S7 display only. Slot 0 corresponds to TK1; no PLC addresses or writes."""
import json
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select
from pluto_scada.db.models import Customer, Material, Recipe, RecipeVersion, SystemSetting, WorkOrder
from pluto_scada.services.oil_service import dosing_bucket

MAP = 's7_silo_material_ids'
ACTIVE = 's7_display_plan'


def read(db, key, default=None):
    row = db.scalar(select(SystemSetting).where(SystemSetting.key == key))
    return json.loads(row.value) if row else default


def store(db, key, value, username):
    row = db.scalar(select(SystemSetting).where(SystemSetting.key == key))
    if row is None:
        row = SystemSetting(key=key, value_type='JSON')
        db.add(row)
    row.value = json.dumps(value, ensure_ascii=False)
    row.updated_by = username
    db.flush()


def slots(db):
    return read(db, MAP, [None] * 10)


def materials(db):
    return db.execute(select(Material.id, Material.name, Material.code).where(
        Material.is_active.is_(True), Material.is_oil_liquid.is_(False)
    ).order_by(Material.name)).mappings().all()


def validate(db, ids):
    used = [i for i in ids if i is not None]
    if len(ids) != 10 or len(set(used)) != len(used):
        raise ValueError('اختر عشر صوامع بدون تكرار الخامة، واترك غير المستخدمة فارغة')
    if set(used) - {m.id for m in materials(db)}:
        raise ValueError('خامة غير متاحة أو زيت — راجع إعداد الصوامع')


def plan(db, wo):
    ids = slots(db)
    validate(db, ids)
    version = db.get(RecipeVersion, wo.recipe_version_id)
    if not version or version.recipe_id != wo.recipe_id or wo.is_simulated:
        raise ValueError('أمر أو إصدار تركيبة غير صالح للخط')
    amounts = {}
    missing = []
    for item in version.items:
        if dosing_bucket(item) != 'silo':
            continue
        mid = item.material_id
        if mid not in ids:
            missing.append(item.material.name)
            continue
        amounts[mid] = amounts.get(mid, 0) + Decimal(str(item.percentage)) * Decimal(str(wo.batch_size_kg)) / 100
    if missing:
        raise ValueError('اربط الخامات التالية بالصوامع في F2: ' + '، '.join(missing))
    if not amounts or any(q < Decimal('0.005') for q in amounts.values()):
        raise ValueError('راجع كميات خامات الصوامع في التركيبة')
    targets = [float(amounts[i].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
               if i in amounts else None for i in ids]
    return dict(id=wo.id, number=wo.order_number, version=version.id, ids=ids, targets=targets,
                batch=wo.batch_size_kg, total=wo.total_required_kg)


def display(db, active_id, *, preview=False):
    wo = db.get(WorkOrder, active_id) if active_id else None
    if not wo or wo.status in ('COMPLETED', 'CANCELLED') or wo.is_simulated:
        return {}
    result = dict(number=wo.order_number, customer=db.get(Customer, wo.customer_id).name,
                  recipe=db.get(Recipe, wo.recipe_id).name, total=wo.total_required_kg,
                  batch=wo.batch_size_kg, planned=wo.planned_batches, completed=wo.completed_batches)
    try:
        current = plan(db, wo)
        if wo.completed_batches >= wo.planned_batches:
            raise ValueError('لا توجد باتشات متبقية لهذا الأمر')
        if not preview and read(db, ACTIVE) != current:
            raise ValueError('راجع الربط وأعد تفعيل الأمر من F2 لعرض الأوزان')
        result.update(remaining=wo.planned_batches - wo.completed_batches,
                      revision=wo.recipe_version.version_no, mixSeconds=wo.mix_time_s,
                      oilLiters=wo.oil_liters if wo.oil_enabled else 0,
                      oilDelay=wo.oil_delay_s, oilDuration=wo.oil_duration_s,
                      raw=round(sum(x or 0 for x in current['targets']), 2),
                      manual=[dict(name=item.material.name,
                                   kg=round(wo.batch_size_kg * item.percentage / 100, 3))
                              for item in wo.recipe_version.items if dosing_bucket(item) == 'manual'])
        result['targets'] = current['targets']
        names = {m.id: m.name for m in materials(db)}
        result['names'] = [names.get(i) for i in current['ids']]
    except ValueError as exc:
        result['error'] = str(exc)
    return result
