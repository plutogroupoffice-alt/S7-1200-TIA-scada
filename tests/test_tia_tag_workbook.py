from openpyxl import load_workbook

from tools.generate_tia_tag_catalog import CATALOG_XLSX_OUTPUT, XLSX_OUTPUT, generate, write_tia_workbook
from tools.plc_tag_names import io_symbols


def read_tag_rows(workbook_path):
    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        assert workbook.sheetnames == ['PLC Tags']
        return list(workbook['PLC Tags'].values)
    finally:
        workbook.close()


def test_f1_io_workbook_matches_the_v17_excel_template(tmp_path):
    path = tmp_path / 'F1_IO.xlsx'
    write_tia_workbook(path)
    header, *rows = read_tag_rows(path)
    assert header == ('Name', 'Path', 'Data Type', 'Logical Address', 'Comment',
                      'Hmi Visible', 'Hmi Accessible', 'Hmi Writeable', 'Typeobject ID', 'Version ID')

    expected = {**io_symbols(), '%I0.0': 'EMERGENCY_STOP_OK'}
    assert len(rows) == len(expected) == 81
    assert {row[3]: row[0] for row in rows} == expected
    assert '%Q4.2' not in expected and '%I2.7' not in expected
    for _, table, dtype, _, comment, visible, accessible, writeable, type_id, version in rows:
        assert (table, dtype) == ('F1_IO', 'Bool')
        assert comment
        assert (visible, accessible, writeable) == ('True', 'True', 'False')
        assert type_id is None and version is None

    assert read_tag_rows(XLSX_OUTPUT) == [header, *rows]


def test_maintenance_catalog_documents_db3_without_importing_db_fields(tmp_path):
    import csv

    generate(tmp_path)
    exported = read_tag_rows(tmp_path / 'S7-1200-TIA-PLC-Tags.xlsx')[1:]
    assert all(row[3].startswith(('%I', '%Q')) for row in exported)

    path = tmp_path / 'S7-1200-TIA-Tag-Catalog.csv'
    with path.open(encoding='utf-8-sig') as stream:
        rows = {row['Name']: row for row in csv.DictReader(stream)}
    fields = {name: row['Logical address'] for name, row in rows.items() if name.startswith('DB_SCADA_CW.')}
    assert fields['DB_SCADA_CW.Weight_kg'] == 'DB3.DBD4'
    assert fields['DB_SCADA_CW.LineRequest'] == 'DB3.DBD40'
    assert fields['DB_SCADA_CW.StopRequest'] == 'DB3.DBW48'
    assert all(address.startswith('DB3.') for address in fields.values())
    assert rows['DB_ReceivingMaterial.TankMaterial']['Data type'] == 'Array[1..6] of Int'
    assert rows['DB_ReceivingMaterial.DefaultFlight_g']['Data type'] == 'Array[1..6] of DInt'
    assert 'TKS1' in rows['DB_SCADA_CW.TankSettingsRequest']['Owner / source']
    assert fields['DB_SCADA_CW.TankSettingsRequest'] == 'DB3.DBD64'
    assert fields['DB_SCADA_CW.DefaultFlightView_g'] == 'DB3.DBD84'
    assert fields['DB_SCADA_CW.ManProtocol'] == 'DB3.DBD404'
    assert fields['DB_SCADA_CW.ManCmdSpeed'] == 'DB3.DBW408'
    assert fields['DB_SCADA_CW.ManCmdOn'] == 'DB3.DBX410.0'
    assert fields['DB_SCADA_CW.ManCmdPrev'] == 'DB3.DBX416.5'
    assert 'MAN1' in rows['DB_SCADA_CW.ManCmdOn']['Owner / source']
    assert 'MAN1' in rows['DB_SCADA_CW.ManCmdSpeed']['Owner / source']
    assert '1 محجوز' in rows['DB_SCADA_CW.LineFlags']['Description (Arabic)']
    assert not any(name.startswith('DB_ReceivingSafety.') for name in rows)
    assert CATALOG_XLSX_OUTPUT.with_suffix('.csv').read_bytes() == path.read_bytes()
    catalog = load_workbook(CATALOG_XLSX_OUTPUT, read_only=True, data_only=True)
    try:
        header, *sheet_rows = catalog.active.values
        assert {row[0]: dict(zip(header, row)) for row in sheet_rows} == rows
    finally:
        catalog.close()
