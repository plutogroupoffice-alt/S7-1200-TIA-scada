from openpyxl import load_workbook

from tools.generate_tia_tag_catalog import (CATALOG_XLSX_OUTPUT, TAG_XML_OUTPUT, XLSX_OUTPUT,
                                         build_rows, generate, write_tia_tag_xml, write_tia_workbook)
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

    expected = {**io_symbols(), '%I0.0': 'EMERGENCY_STOP_OK', '%Q4.2': 'SPARE_Q4_2'}
    assert len(rows) == len(expected) == 82
    assert {row[3]: row[0] for row in rows} == expected
    assert '%I2.7' not in expected
    for _, table, dtype, _, comment, visible, accessible, writeable, type_id, version in rows:
        assert (table, dtype) == ('F1_IO', 'Bool')
        assert comment
        assert (visible, accessible, writeable) == ('True', 'True', 'False')
        assert type_id is None and version is None

    assert read_tag_rows(XLSX_OUTPUT) == [header, *rows]


def test_tia_tag_import_xml_matches_excel_and_io_map(tmp_path):
    # The committed 06_ XML ships inside the LineControl zip for TIA "Import tags";
    # it must stay row-for-row identical to build_rows()/the XLSX import sheet.
    import xml.etree.ElementTree as ET

    expected = build_rows()
    generated = write_tia_tag_xml(tmp_path / 'tags.xml')
    assert generated.read_bytes() == TAG_XML_OUTPUT.read_bytes()

    root = ET.parse(TAG_XML_OUTPUT).getroot()
    assert root.tag == 'Document'
    table = root.find('.//SW.Tags.PlcTagTable')
    assert table.findtext('./AttributeList/Name') == 'F1_IO'
    tags = table.findall('./ObjectList/SW.Tags.PlcTag')
    assert len(tags) == len(expected) == 82

    def text(tag, name):
        value = tag.findtext(f'./AttributeList/{name}')
        assert value is not None
        return value

    for tag, (name, dtype, address, desc, *_rest) in zip(tags, expected):
        assert text(tag, 'Name') == name
        assert text(tag, 'DataType') == dtype
        assert text(tag, 'LogicalAddress') == address
        assert (text(tag, 'ExternalVisible'), text(tag, 'ExternalAccessible'),
                text(tag, 'ExternalWritable')) == ('true', 'true', 'false')
        comment = tag.find('./AttributeList/Comment/MultiLanguageText')
        assert comment is not None and comment.text == desc

    header, *rows = read_tag_rows(XLSX_OUTPUT)
    assert [(text(t, 'Name'), text(t, 'LogicalAddress')) for t in tags] == [(r[0], r[3]) for r in rows]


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
    assert fields['DB_SCADA_CW.ManCmdPrev'] == 'DB3.DBX418.0'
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
