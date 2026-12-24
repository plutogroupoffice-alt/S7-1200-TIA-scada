import pytest
from pluto_scada.services.flight import Settings, Dose, learn, fresh


def config(slot=1):
    return Settings(bin=slot, material=100+slot, enabled=True, medium=20000, slow=5000,
                    initial=2000, lower=2500, upper=3000, division=500, settle=800)


def sample(slot=1, error=1000, **changes):
    end = 100000 + error
    values = dict(bin=slot, material=100+slot, sequence=1, target=100000, used=2000,
                  cut_ms=5000, stable=True, automatic=True, calibrated=True, slowCut=True,
                  uninterrupted=True, faults=[], samples=[[0,0],[4000,95000],[5000,98000],
                                                         [5800,end],[5900,end],[6000,end]])
    return Dose(**dict(values, **changes))


@pytest.mark.parametrize('slot', range(1,11))
def test_correction(slot):
    state = fresh(config(slot))
    updated = learn(state, sample(slot))
    assert updated['estimate'] == 2250 and updated['last']['observed'] == 3000
    assert state['count'] == 0 and updated['count'] == 1
    assert learn(state, sample(slot, -1000))['estimate'] == 1750
    assert learn(state, sample(slot, 3000))['estimate'] == 2500
    assert learn(state, sample(slot, 0))['estimate'] == 2000
    with pytest.raises(ValueError):
        learn(updated, sample(slot, used=2250))


@pytest.mark.parametrize('change', [dict(faults=['jam']), dict(stable=False), dict(automatic=False),
    dict(calibrated=False),dict(uninterrupted=False),dict(slowCut=False),dict(material=9),
    dict(cut_ms=10),dict(error=3500),dict(error=-2500),dict(used=2500),dict(error=51)])
def test_reject(change):
    with pytest.raises(ValueError):
        learn(fresh(config()), sample(**change))


def test_api_profiles(monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from pluto_scada.db.models import Base, Material
    from pluto_scada.api import mes_routes as api
    from pluto_scada.services import silo_plan
    from fastapi import HTTPException
    from pluto_scada.services.flight import Record
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    monkeypatch.setattr(api.s7, 'profile', SimpleNamespace(enabled=True))
    ctx = SimpleNamespace(username='manager', role_code='manager')
    with Session(engine) as db:
        db.add_all(Material(id=i, code=str(i), name=str(i)) for i in [101,102])
        silo_plan.store(db,silo_plan.MAP,[101,102]+[None]*8,'manager')
        api.change_flight('settings',config(),db,ctx)
        api.change_flight('review',sample(),db,ctx)
        db.commit()
        assert api.flight_profile(1,db,ctx)['state']['estimate']==2250
        assert api.flight_profile(2,db,ctx)['state'] is None
        silo_plan.store(db,silo_plan.MAP,[102,101]+[None]*8,'manager')
        assert api.flight_profile(1,db,ctx)['state'] is None
        with pytest.raises(HTTPException):
            api.change_flight('review',sample(),db,ctx)
        silo_plan.store(db,silo_plan.MAP,[101,102]+[None]*8,'manager')
        reset = api.change_flight('reset',Record(bin=1,material=101),db,ctx)
        assert reset['estimate']==2000 and reset['count']==0 and reset['sequence']==1


def test_200g_division_accepts_200g_steps_and_caps_correction():
    cfg = Settings(**dict(config().model_dump(), division=200))
    for error, correction in [(200, 50), (-200, -50), (1000, 200)]:
        assert learn(fresh(cfg), sample(error=error))['estimate'] == cfg.initial + correction
    with pytest.raises(ValueError):
        learn(fresh(cfg), sample(error=500))
