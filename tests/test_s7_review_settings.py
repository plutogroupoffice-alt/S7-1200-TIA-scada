import pytest
from pluto_scada.services.s7_review_settings import FIELDS, OPERATOR_SETTINGS_GROUPS, validate


def test_catalog():
    assert [len(g['items']) for g in OPERATOR_SETTINGS_GROUPS] == [10,9,10,15,15,3]
    validate({'CFG_MAN_SEQ':True,'REQ_BATCH_SP':10,'TOL_WT_SP':0.2})
    assert all(i['kind'] in ('number','toggle') for i in FIELDS.values())


@pytest.mark.parametrize('values', [{'CFG_OV_NC':True},{'CFG_ESTOP_NC':False},{'RESUME_BTN':True},
    {'ACT_WEIGHT':5},{'CFG_MAN_SEQ':1},{'MAX_CAP_SP':1600},{'TOL_WT_SP':0.055},
    {'MIN_INFL_SP':10,'MAX_INFL_SP':5},{'SETTLE_T_SP':4,'MAX_STL_T_SP':3}])
def test_invalid(values):
    with pytest.raises(ValueError):
        validate(values)
