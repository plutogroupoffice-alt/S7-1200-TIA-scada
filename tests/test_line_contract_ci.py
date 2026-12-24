"""Independent regression checks for the offline validator, never a runtime map."""
from pathlib import Path

import pytest
from tools import validate_mapping as mapping

SRC = Path(__file__).resolve().parents[1] / 'frontend/src'


def test_navigation_and_commands():
    app = (SRC/'App.tsx').read_text()
    routing = (SRC/'routing.ts').read_text()
    mapping.routes(app, routing)
    mapping.command_sites(SRC)
    with pytest.raises(ValueError, match='duplicate workstation'):
        mapping.routes(app.replace('key: "F2"', 'key: "F1"', 1), routing)
    with pytest.raises(ValueError, match='duplicate route'):
        mapping.routes(app, routing.replace('path: "produce"', 'path: "live"'))
    with pytest.raises(ValueError, match='without capability'):
        mapping.routes(app, routing.replace('sub: "produce"', 'sub: "missing"'))


def test_reconciled_channels():
    # The spreadsheet/Markdown report is not an input to these checks.
    view = mapping.projection(100)
    assert len(view['channels']) == 50
    assert sum(c['overload'] != 'NOT_MAPPED' for c in view['channels']) == 32
    with pytest.raises(ValueError, match='DB mismatch'):
        mapping.projection(3)


@pytest.mark.parametrize('field,value,error', [
    ('PDF_label','saq_1','duplicate'), ('Address','%Q2.1','duplicate'),
    ('Address','%Q9.0','unknown'), ('PDF_label','missing_motor','no overload'),
])
def test_invalid_source(field,value,error):
    records = mapping.rows(mapping.BASE/'IO.csv')
    next(row for row in records if row['Address']=='%Q2.0')[field]=value
    with pytest.raises(ValueError,match=error):
        mapping.channels(records)


def test_missing_decision(monkeypatch):
    sources = dict(mapping.simulation_sources())
    name = '05_FC_DoseSim.scl'
    sources[name] = sources[name].replace('#ResultCode := 2;', '')
    monkeypatch.setattr(mapping, 'simulation_sources', lambda: sources.items())
    with pytest.raises(ValueError, match='missing SCL command/decision'):
        mapping.projection(100)


def test_unreviewed_archive():
    with pytest.raises(ValueError, match='unreviewed TIA'):
        mapping.evidence(b'wrong revision')


@pytest.mark.parametrize('key', ['db','sizeBytes','packets','commands','exceptions','execution','channels','layout'])
def test_evidence_drift(key):
    from jsonschema import ValidationError
    view = mapping.projection(100)
    doc = mapping.contract(view)
    if key == 'commands':
        doc[key]['value'].append(doc[key]['value'][0])
    elif key == 'exceptions':
        doc[key]['value'].append('unknown')
    elif key == 'channels':
        doc[key]['saq_1'] = doc[key]['srw_1']
    elif key == 'layout':
        doc[key]['Decision']['value'] = {'type':'DWord','bit':160}
    elif key == 'packets':
        doc[key]['Decision']['value']['result'] = '15:8'
    elif key == 'execution':
        doc[key]['status'] = 'VERIFIED'
    else:
        doc[key]['value'] = 3
    with pytest.raises(ValidationError):
        mapping.validate_contract(doc,view)


def test_review_is_not_output_execution():
    view = mapping.projection(100)
    doc = mapping.json.loads((mapping.BASE/'siemens_contract.json').read_text(encoding='utf8'),object_pairs_hook=mapping.unique)
    mapping.validate_contract(doc,view)
    with pytest.raises(ValueError,match='BLOCKED: .*execution'):
        mapping.validate_contract(doc,view,strict=True)
    with pytest.raises(ValueError,match='duplicate JSON'):
        mapping.unique([('db',100),('db',3)])


def test_tia_export_comparison(tmp_path):
    from openpyxl import Workbook
    path = tmp_path/'tags.xlsx'
    book = Workbook()
    sheet = book.active
    sheet.append(['Name','Data Type','Logical Address'])
    for row in mapping.rows(mapping.BASE/'IO.csv'):
        sheet.append([row['PDF_label'],'Bool',row['Address']])
    book.save(path)
    mapping.compare_plc_tags(path)
    sheet['B2'] = 'Word'
    sheet['C3'] = sheet['C2'].value
    book.save(path)
    with pytest.raises(ValueError,match='Word.*duplicate.*missing'):
        mapping.compare_plc_tags(path)
