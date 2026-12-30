"""Unified tank<->material assignment: right-click links feed the F2/F1 silo plan."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from pluto_scada.db import models
from pluto_scada.services import silo_plan

RECIPE_MATERIALS = [
    ('MAIZE', 'ذرة صفراء', 30.0),
    ('SOY46', 'كسب فول صويا 46%', 25.0),
    ('SUN36', 'كسب عباد شمس 36%', 15.0),
    ('GLUTEN', 'جلوتين ذرة 60%', 10.0),
    ('BRAN', 'ردة / نخالة قمح', 12.0),
    ('LIME', 'حجر جيري (كربونات كالسيوم)', 8.0),
]


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f'sqlite:///{tmp_path / "silo.sqlite3"}')
    models.Base.metadata.create_all(engine, tables=[
        models.SystemSetting.__table__, models.Material.__table__,
        models.Customer.__table__, models.Recipe.__table__,
        models.RecipeVersion.__table__, models.RecipeItem.__table__, models.WorkOrder.__table__,
    ])
    with Session(engine) as session, session.begin():
        yield session
    engine.dispose()


def seed_recipe(db):
    customer = models.Customer(code='CUST-1', name='الهدى للتجارة')
    recipe = models.Recipe(code='REC-15', name='تجريبي 15')
    db.add_all([customer, recipe])
    db.flush()
    version = models.RecipeVersion(recipe_id=recipe.id, version_no=1, batch_size_kg=500.0)
    db.add(version)
    db.flush()
    materials = []
    for code, name, pct in RECIPE_MATERIALS:
        material = models.Material(code=code, name=name)
        db.add(material)
        materials.append((material, pct))
    db.flush()
    for material, pct in materials:
        db.add(models.RecipeItem(recipe_version_id=version.id, material_id=material.id,
                                 percentage=pct, qty_per_ton_kg=pct * 10,
                                 target_qty_per_batch_kg=pct * 5))
    db.flush()
    order = models.WorkOrder(order_number='WO-2026-0001', customer_id=customer.id, recipe_id=recipe.id,
                             recipe_version_id=version.id, total_required_kg=20000.0, batch_size_kg=500.0,
                             planned_batches=20, status='APPROVED')
    db.add(order)
    db.flush()
    return order, [m for m, _ in materials]


def test_tank_dialog_links_make_work_order_display_without_silo_error(db):
    order, materials = seed_recipe(db)
    # Before any link the display refuses activation (the reported screenshot error).
    assert 'اربط الخامات التالية بالصوامع' in silo_plan.display(db, order.id, preview=True)['error']

    # Right-click assignment for tanks 1..6 (same store the F1 dialog writes).
    for tank, material in enumerate(materials, 1):
        row = silo_plan.set_upper_tank_material(db, tank, material.id, 'operator')
        assert row['name'] == material.name
    # Tanks 7..10 are linkable too and stay empty here.
    assert silo_plan.set_upper_tank_material(db, 10, materials[0].id, 'operator')['tank'] == 10
    silo_plan.set_upper_tank_material(db, 10, None, 'operator')

    assert silo_plan.slots(db)[:6] == [m.id for m in materials]
    display = silo_plan.display(db, order.id, preview=True)
    assert 'error' not in display
    assert display['names'][:6] == [m.name for m in materials]
    assert display['targets'][:6] == [150.0, 125.0, 75.0, 50.0, 60.0, 40.0]
    assert display['targets'][6:] == [None] * 4
    assert [row['tank'] for row in silo_plan.upper_tank_materials(db)] == list(range(1, 11))


def test_legacy_f2_silo_map_survives_first_tank_assignment(db):
    _, materials = seed_recipe(db)
    legacy_ids = [m.id for m in materials] + [None] * 4
    silo_plan.store(db, silo_plan.MAP, legacy_ids, 'planner')
    assert silo_plan.slots(db) == legacy_ids  # Fallback before UPPER exists.

    silo_plan.set_upper_tank_material(db, 7, materials[0].id, 'operator')
    slots = silo_plan.slots(db)
    assert slots[:6] == legacy_ids[:6] and slots[6] == materials[0].id
    assert silo_plan.read(db, silo_plan.MAP) == slots  # Both stores stay in sync.


def test_tank_assignment_range_and_unknown_material(db):
    _, materials = seed_recipe(db)
    with pytest.raises(ValueError, match='1 إلى 10'):
        silo_plan.set_upper_tank_material(db, 11, materials[0].id, 'operator')
    with pytest.raises(ValueError, match='غير موجودة'):
        silo_plan.set_upper_tank_material(db, 1, 999999, 'operator')

def test_manual_micro_linked_to_ground_tank_gets_dosing_target(db):
    # خامة دقيقة موسومة «إضافة يدوية» لكنها مربوطة بخزان أرضي (TK7): ضمن منظومة
    # التنسيب العشرة، فيجب أن يصلها وزنها المطلوب ولا تُنتظر كإضافة يدوية.
    order, materials = seed_recipe(db)
    salt = models.Material(code='SALT', name='ملح طعام', is_manual_micro=True)
    db.add(salt)
    db.flush()
    db.add(models.RecipeItem(recipe_version_id=order.recipe_version_id, material_id=salt.id,
                             percentage=1.5, qty_per_ton_kg=15.0,
                             target_qty_per_batch_kg=7.5, dosing_type='MANUAL_ADD'))
    db.flush()
    for tank, material in enumerate(materials, 1):
        silo_plan.set_upper_tank_material(db, tank, material.id, 'operator')
    silo_plan.set_upper_tank_material(db, 7, salt.id, 'operator')
    display = silo_plan.display(db, order.id, preview=True)
    assert 'error' not in display
    assert display['targets'][6] == 7.5
    assert all(row['name'] != 'ملح طعام' for row in display['manual'])
