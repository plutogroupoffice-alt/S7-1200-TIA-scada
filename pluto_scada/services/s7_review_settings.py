"""S7 engineering worksheet. Never write legacy symbols to either controller."""
from decimal import Decimal
from math import isfinite
from pluto_scada.plc.operator_settings import OPERATOR_SETTINGS_GROUPS

KEY = 's7_advanced_review_v1'
FIELDS = {item['symbol']: item for group in OPERATOR_SETTINGS_GROUPS for item in group['items']
          if item['kind'] in ('number', 'toggle') and item['symbol'] not in ('CFG_ESTOP_NC', 'CFG_OV_NC')}


def validate(values):
    for key, value in values.items():
        item = FIELDS.get(key)
        if not item:
            raise ValueError('إعداد غير قابل للتحرير')
        if item['kind'] == 'toggle':
            if type(value) is not bool:
                raise ValueError(item['label_ar'])
            continue
        maximum = min(item['max'], 1500) if key in ('WEIGHT_SP', 'MAX_CAP_SP') else item['max']
        if (type(value) not in (float, int) or not item['min'] <= value <= maximum or not isfinite(value)
                or Decimal(str(value)) % Decimal(str(item['step']))):
            raise ValueError('قيمة غير صالحة: ' + item['label_ar'])
    for chain in [('EMPTY_WT_SP','MIN_WT_SP','WEIGHT_SP','MAX_CAP_SP'),
                  ('MIN_INFL_SP','DEF_INFL_SP','MAX_INFL_SP'), ('SETTLE_T_SP','MAX_STL_T_SP'),
                  ('TOL_WT_SP','MAX_OVER_SP')]:
        keys = [key for key in chain if key in values]
        for a,b in zip(keys, keys[1:]):
            if values[a] > values[b]:
                raise ValueError(FIELDS[a]['label_ar']+' أكبر من '+FIELDS[b]['label_ar'])
