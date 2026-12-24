"""Ten-bin recipe contract, including persisted versions and effective dosing buckets."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from pluto_scada.db.models import Base, Material
from pluto_scada.services.recipe_service import (
    _validate_and_prepare_items, create_recipe, update_recipe_new_version, recipe_breakdown,
)


@pytest.fixture
def db():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for i in range(1, 23):
            session.add(Material(id=i, code=f'M{i}', name=f'Material {i}', is_oil_liquid=i==22,
                                 is_manual_micro=i==3))
        session.flush()
        yield session
    engine.dispose()


def items(raw, manual):
    return [dict(material_id=i+1, percentage=round(100/(raw+manual),6),
                 dosing_type='AUTO_HOPPER' if i<raw else 'MANUAL_ADD') for i in range(raw+manual)]


@pytest.mark.parametrize('raw,manual',[(0,1),(1,0),(11,1),(1,11),(11,10),(10,11)])
def test_invalid_count(db,raw,manual):
    with pytest.raises(ValueError,match='من 1 إلى 10'):
        _validate_and_prepare_items(db,items(raw,manual),1000)


def test_create_and_revise(db):
    args = dict(batch_size_kg=1000, mix_time_s=90, oil_enabled=False, oil_delay_s=10,
                oil_duration_s=15,manual_add_enabled=True,username='review',user_role='manager')
    rec = create_recipe(db,code=None,name='Blend',description=None,items=items(1,1),**args)
    db.flush()
    new = items(10,10)
    new[0]['percentage'] -= 1
    new.append(dict(material_id=22,percentage=1,dosing_type='MANUAL_ADD'))
    update_recipe_new_version(db,recipe_id=rec.id,items=new,**args)
    db.flush()
    v2 = recipe_breakdown(db,rec.id,2)
    assert len(v2['base_materials'])==len(v2['manual_additives'])==10
    assert sum(i['kg_per_batch'] for i in v2['base_materials'])==490
    assert len(recipe_breakdown(db,rec.id,1)['base_materials'])==1
    with pytest.raises(ValueError,match='من 1 إلى 10'):
        update_recipe_new_version(db,recipe_id=rec.id,items=items(10,11),**args)
    assert rec.current_version_no==2


def test_duplicate_and_unbalanced(db):
    rows=items(1,1)
    rows[0]['material_id']=2
    with pytest.raises(ValueError,match='تكرار'):
        _validate_and_prepare_items(db,rows,500)
    with pytest.raises(ValueError,match='100%'):
        _validate_and_prepare_items(db,items(1,2)[:2],500)


def test_old_kinco_request_without_manual_pause_does_not_relax_limits(db):
    _validate_and_prepare_items(db,items(1,0),500,legacy_kinco=True)
    with pytest.raises(ValueError):
        _validate_and_prepare_items(db,items(2,0),500,legacy_kinco=True)
    with pytest.raises(ValueError):
        _validate_and_prepare_items(db,items(1,11),500,legacy_kinco=True)


def test_s7_order_by_material_not_recipe_position(db, monkeypatch):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from sqlalchemy import select
    from pluto_scada.api import mes_routes as api
    from pluto_scada.db.models import Customer, WorkOrder, RecipeVersion
    from pluto_scada.services import silo_plan
    monkeypatch.setattr(api.s7, 'profile', SimpleNamespace(enabled=True))
    monkeypatch.setattr(api.runtime_instance, 'active_work_order_id', None)
    ctx = SimpleNamespace(username='supervisor', role_code='manager')
    args = dict(batch_size_kg=1000, mix_time_s=90, oil_enabled=False, oil_delay_s=10,
                oil_duration_s=15, manual_add_enabled=True, username='review', user_role='manager')
    rows = items(2, 1)
    for row, pct in zip(rows, [60, 30, 8]):
        row['percentage'] = pct
    rows.append(dict(material_id=22, percentage=2, dosing_type='OIL_PUMP'))
    rec = create_recipe(db, code=None, name='Blend', description=None, items=rows, **args)
    db.add(Customer(id=1, code='C1', name='Client'))
    db.flush()
    version = db.scalar(select(RecipeVersion).where(RecipeVersion.recipe_id == rec.id))
    wo = WorkOrder(order_number='W1', customer_id=1, recipe_id=rec.id, recipe_version_id=version.id,
                   total_required_kg=2000, batch_size_kg=500, planned_batches=4)
    db.add(wo)
    db.flush()
    update_recipe_new_version(db, recipe_id=rec.id, items=items(1, 1), **args)
    for ids in [[1]*10, [None]*9, [22]+[None]*9, [999]+[None]*9]:
        with pytest.raises(HTTPException):
            api.save_silos(api.SiloMapIn(ids=ids), db, ctx)
    with pytest.raises(HTTPException) as err:
        api.activate_work_order(wo.id, ctx, db)
    assert 'Material 2' in err.value.detail and api.runtime_instance.active_work_order_id is None
    ids = [2]+[None]*8+[1]
    api.save_silos(api.SiloMapIn(ids=ids), db, ctx)
    reviewed = api.preview_line_order(wo.id, db, ctx)
    assert reviewed['remaining'] == 4 and reviewed['raw'] == 450
    assert reviewed['manual'] == [{'name': 'Material 3', 'kg': 40}]
    with pytest.raises(HTTPException) as changed:
        api.activate_work_order(wo.id, ctx, db, {**reviewed, 'remaining': 2})
    assert changed.value.status_code == 409
    api.activate_work_order(wo.id, ctx, db, reviewed)
    db.expire_all()
    assert silo_plan.read(db, 'active_work_order_id') == wo.id
    assert api.silo_config(db, ctx)['ids'] == ids
    info = api.line_order(db, ctx)
    assert (info['customer'], info['recipe'], info['total']) == ('Client', 'Blend', 2000)
    assert info['targets'] == [150]+[None]*8+[300]
    api.save_silos(api.SiloMapIn(ids=ids[::-1]), db, ctx)
    assert 'targets' not in api.line_order(db, ctx)
    api.activate_work_order(wo.id, ctx, db)
    assert api.line_order(db, ctx)['targets'][0] == 300
    wo.status = 'COMPLETED'
    assert not api.line_order(db, ctx)
