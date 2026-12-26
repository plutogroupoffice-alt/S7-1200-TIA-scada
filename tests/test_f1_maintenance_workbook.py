"""Offline checks for the Phase 2 reference, never a source of deployed PLC tags."""

import re
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from tools.plc_tag_names import io_symbols

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'مرفقات'
MAINTENANCE = FIXTURES / 'F1-Maintenance-Tags-Phase2.xlsx'
TIA_SOURCES = ROOT / 'plc/current/tia_v17/line_control'


@pytest.fixture
def maintenance():
    workbook = load_workbook(MAINTENANCE)
    try:
        yield workbook
    finally:
        workbook.close()


def sheet_records(sheet):
    header, *rows = sheet.iter_rows(min_row=6, values_only=True)
    return [dict(zip(header, row)) for row in rows]


def test_maintenance_reference_matches_current_import_without_being_an_import(maintenance):
    assert maintenance.sheetnames == ['دليل الصيانة', 'مداخل I', 'مخارج Q', 'شروط الشحن']
    assert all(sheet.sheet_view.rightToLeft for sheet in maintenance)
    with ZipFile(MAINTENANCE) as package:
        assert package.testzip() is None
        assert not any('vbaproject' in name.lower() or '/externallinks/' in name.lower()
                       for name in package.namelist())
    assert all(cell.data_type != 'f' for sheet in maintenance for row in sheet for cell in row)

    inputs = sheet_records(maintenance['مداخل I'])
    outputs = sheet_records(maintenance['مخارج Q'])
    assert (len(inputs), len(outputs)) == (32, 49)
    assert all(row['نوع الدخل'].startswith('Bool') and row['عنوان PLC'].startswith('%I') for row in inputs)
    assert all(row['نوع الخرج'].startswith('Bool') and row['عنوان PLC'].startswith('%Q') for row in outputs)
    reference = {row['عنوان PLC']: row['Tag المرجعي'] for row in inputs + outputs}
    assert len(reference) == 81
    assert reference == {**io_symbols(), '%I0.0': 'EMERGENCY_STOP_OK'}
    assert '%I2.7' not in reference and '%Q4.2' not in reference
    assert reference['%Q8.4'] == 'Q_SIREN_2'

    exported = load_workbook(FIXTURES / 'S7-1200-TIA-PLC-Tags.xlsx', read_only=True)
    try:
        rows = list(exported['PLC Tags'].values)[1:]
        assert {row[3]: row[0] for row in rows} == reference
        assert len(rows) == 81 and all(row[1:3] == ('F1_IO', 'Bool') and row[7] == 'False' for row in rows)
    finally:
        exported.close()


def test_program_semantics_and_diagnostic_pairs_are_distinct_from_field_evidence(maintenance):
    cycle = (TIA_SOURCES / '05_LineControlCycle.scl').read_text(encoding='utf-8-sig')
    cycle = re.sub(r'//[^\n]*', '', cycle)
    trips = {int(channel): address for channel, address in re.findall(
        r'\.Trip\[(\d+)\]\s*:=\s*(%I\d+\.\d+)\s*;', cycle)}
    output_code = cycle.split('FUNCTION "FC_OutputStatusControl"', 1)[1].split('END_FUNCTION', 1)[0]
    outputs_using_trips = {address: trips[int(channel)] for address, channel in re.findall(
        r'(%Q\d+\.\d+)\s*:=\s*[^;]+?\.ManualRun\[(\d+)\]', output_code) if int(channel) in trips}

    inputs = sheet_records(maintenance['مداخل I'])
    overloads = {row['Q مرتبط للتشخيص']: row['عنوان PLC'] for row in inputs if row['عنوان PLC'] != '%I0.0'}
    outputs = sheet_records(maintenance['مخارج Q'])
    assert len(trips) == len(overloads) == 31
    assert overloads == outputs_using_trips
    assert {row['عنوان PLC']: row['I أوفرلود مرتبط'] for row in outputs
            if row['I أوفرلود مرتبط'] != '—'} == overloads
    assert {row['عنوان PLC'] for row in outputs} | {'%Q4.2'} == set(re.findall(
        r'(%Q\d+\.\d+)\s*:=', output_code))
    assert re.search(r'%Q4\.2\s*:=\s*FALSE\s*;', output_code)
    for row in inputs:
        if row['عنوان PLC'] == '%I0.0':
            assert 'طوارئ' in row['معنى 0 في الكود'] and 'السلسلة' in row['معنى 1 في الكود']
            assert 'غير موصل' in row['Slot / قناة في مرجع التوصيل فقط']
        else:
            assert row['معنى 0 في الكود'] == 'لا إشارة أوفرلود من هذا الدخل'
            assert row['معنى 1 في الكود'] == 'إشارة أوفرلود من هذا الدخل'
        assert row['نوع الحساس / التلامس (الموقع)'] is None
    for row in outputs:
        assert row['معنى Q=0'] == 'بت أمر الخرج غير مفعّل' and row['معنى Q=1'] == 'بت أمر الخرج مفعّل'
        assert all('إثبات' not in heading and 'فيدباك' not in heading for heading in row)
        assert row['الحمل / لمبة اللوحة (الموقع)'] is None
    for row in inputs + outputs:
        assert row['قطبية الموقع'] == 'غير مؤكدة'
        assert row['حالة المراجعة'] in {'بانتظار الموقع', 'أولوية تحقق'}
        for field in ('Slot / طرف / سلك (الموقع)', 'ملاحظة الموقع عند 0', 'ملاحظة الموقع عند 1',
                      'دليل / المراجع / التاريخ'):
            assert row[field] is None


def test_receiving_reference_documents_operator_decision_and_material_configuration(maintenance):
    source = (TIA_SOURCES / '02_DB_LineControlRuntime.db').read_text(encoding='utf-8-sig')
    material = source.split('DATA_BLOCK "DB_ReceivingMaterial"', 1)[1].split('END_DATA_BLOCK', 1)[0]
    low, high = map(int, re.search(r'TankMaterial\s*:\s*Array\[(\d+)\.\.(\d+)\] of Int;', material).groups())
    assert (low, high) == (1, 6)
    assert 'VAR RETAIN' in material and 'DefaultFlight_g : Array[1..6] of DInt;' in material
    assert 'DB_ReceivingSafety' not in source

    sheet = maintenance['شروط الشحن']
    assert sheet.freeze_panes == 'B7' and sheet.auto_filter.ref == 'A6:D12'
    assert 'المتابعة' in sheet['A3'].value and 'قبل الامتلاء' in sheet['A3'].value
    assert 'لا توجد حساسات امتلاء' in sheet['A2'].value
    assert 'DB3.DBW48/50' in sheet['B9'].value
    assert sheet.data_validations is None or not sheet.data_validations.dataValidation
    assert list(sheet.iter_rows(min_row=16, max_row=21, values_only=True)) == [
        (tank, f'TankMaterial[{tank}]', 0, '0 غير مخصص · 1 هوبر خارجي · 4 هوبر داخلي') for tank in range(low, high + 1)
    ]
    text = ' '.join(str(cell.value) for row in sheet for cell in row if cell.value is not None)
    assert not any(name in text for name in ('GateOpened', 'G1Open', 'G1Closed', 'TankAvailable', 'AutoHardwareReady'))
