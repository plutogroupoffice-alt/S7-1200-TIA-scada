"""Create a concise Arabic Siemens tag and symbol description catalog."""
import argparse
import csv
import re
from pathlib import Path

from xml.etree.ElementTree import Element, SubElement, tostring

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pluto_scada import __version__
from pluto_scada.plc import line_control as chg, tank_settings as tks
from tools.package_line_control import line_sources
from tools.plc_tag_names import IO_CSV, io_tag_name

ROOT = Path(__file__).resolve().parents[1]
TAG_XML_OUTPUT = ROOT / 'plc/current/tia_v17/line_control/06_PLC_Tags_F1_IO_V17.xml'
TAG_TABLE_NAME = 'F1_IO'
OUTPUT = ROOT / 'مرفقات' / 'S7-1200-TIA-Tag-Catalog.csv'
XLSX_OUTPUT = ROOT / 'مرفقات' / 'S7-1200-TIA-PLC-Tags.xlsx'
CATALOG_XLSX_OUTPUT = ROOT / 'مرفقات' / 'S7-1200-TIA-Tag-Catalog.xlsx'

# Standard-access CHG1 offsets. Used only in maintenance catalogs, not in the PLC Tags import sheet.
CW_OFFSETS = {
    'Signature': 'DBW0', 'Quality': 'DBW2', 'Weight_kg': 'DBD4', 'MonitorProtocol': 'DBD8',
    'ReviewRequest': 'DBW12', 'ReviewMode': 'DBW14', 'EmergencyState': 'DBW16',
    'SeenHealthy': 'DBX18.0', 'ManualReady': 'DBX18.1', 'RequestPacket': 'DBD20', 'Decision': 'DBD24',
    'StartEvent': 'DBW28', 'StopEvent': 'DBW30', 'SessionReady': 'DBX32.0',
    'RequestedTK': 'DBW34', 'RequestedSpeed': 'DBW36', 'Reserved38': 'DBW38',
    'LineRequest': f'DBD{chg.LINE_REQUEST}', 'LineDecision': f'DBD{chg.LINE_DECISION}',
    'StopRequest': f'DBW{chg.STOP_REQUEST}', 'StopAck': 'DBW50', 'Heartbeat': f'DBW{chg.HEARTBEAT}',
    'LineFlags': 'DBW54', 'ChargeSelection': 'DBW56', 'ChargeStep': 'DBW58',
    'TankSettingsProtocol': f'DBD{tks.START}', 'TankSettingsRequest': f'DBD{tks.REQUEST}',
    'TankSettingsDecision': f'DBD{tks.DECISION}', 'TankMaterialView': f'DBW{tks.MATERIAL_VIEW}',
    'DefaultFlightView_g': f'DBD{tks.FLIGHT_VIEW}',
    'OrderProtocol': f'DBD{chg.ORDER_START}', 'OrderPlannedBatches': f'DBW{chg.ORDER_PLANNED}',
    'OrderDoneBatches': f'DBW{chg.ORDER_DONE}', 'OrderTarget_g': f'DBD{chg.ORDER_TARGETS}',
    'DoseProtocol': f'DBD{chg.DOSE_START}', 'DoseNetBatch_g': f'DBD{chg.DOSE_NET}',
    'DoseActual_g': f'DBD{chg.DOSE_ACTUAL}', 'DoseError_g': f'DBD{chg.DOSE_ERROR}',
    'DoseFlight_g': f'DBD{chg.DOSE_FLIGHT}', 'DoseLearnedFlight_g': f'DBD{chg.DOSE_LEARNED}',
    'DoseMedium_g': f'DBD{chg.DOSE_MEDIUM}', 'DoseSlow_g': f'DBD{chg.DOSE_SLOW}',
    'ManProtocol': f'DBD{chg.MAN_START}', 'ManCmdSpeed': f'DBW{chg.MAN_SPEED}',
    'ManCmdOn': f'DBX{chg.MAN_BITS}.0', 'ManCmdPrev': f'DBX{chg.MAN_PREV_OFF // 8}.{chg.MAN_PREV_OFF % 8}',
    'DoseSettingsMagic': f'DBD{chg.DOSE_SETTINGS_START}', 'DoseSetMedium_g': f'DBD{chg.DOSE_SETTINGS_MEDIUM}',
    'DoseSetSlow_g': f'DBD{chg.DOSE_SETTINGS_SLOW}', 'DoseSetFlight_g': f'DBD{chg.DOSE_SETTINGS_FLIGHT}',
    'DoseSetTolerance_g': f'DBD{chg.DOSE_SETTINGS_TOLERANCE}',
    'DoseLearnMagic': f'DBD{chg.DOSE_LEARN_START}', 'DoseLearnErrLow_g': f'DBD{chg.DOSE_LEARN_ERR_LOW}',
    'DoseLearnErrHigh_g': f'DBD{chg.DOSE_LEARN_ERR_HIGH}', 'DoseLearnCorrMax_g': f'DBD{chg.DOSE_LEARN_CORR_MAX}',
    'PrcMagic': f'DBD{chg.PROCESS_START}', 'PrcDumpOpenMs': f'DBD{chg.PROCESS_DUMP_OPEN}',
    'PrcDumpCloseMs': f'DBD{chg.PROCESS_DUMP_CLOSE}', 'PrcDumpCycles': f'DBW{chg.PROCESS_DUMP_CYCLES}',
    'PrcZeroReq': f'DBX{chg.PROCESS_ZERO_BYTE}.0',
}

EQUIPMENT = {
    'srw': 'بريمة', 'saq': 'ساقية', 'mix': 'خلاط', 'mill': 'مطحنة',
    'vaib': 'رافعة', 'gt': 'بوابة', 'tk': 'خزان جرعات', 'blawer': 'منفاخ',
    'sarena': 'سيرينة', 'q_siren_2': 'السيرينة الثانية', 'oil': 'طلمبة زيت',
}


def equipment_name(tag):
    key = tag.lower().replace('_ov', '')
    for prefix, label in EQUIPMENT.items():
        if key.startswith(prefix):
            return f'{label} {key[len(prefix):].strip("_")}'.strip()
    return key.replace('_', ' ')


def build_rows():
    result = []
    with IO_CSV.open(encoding='utf-8-sig') as source:
        for item in csv.DictReader(source):
            address, raw_name = item['Address'], item['PDF_label']
            name = io_tag_name(raw_name)
            equipment = equipment_name(raw_name)
            if address.startswith('%I'):
                desc = f'أوفرلود {equipment}؛ القيمة 1 تعني عطل.'
                owner, used_by = 'دخل ميداني للقراءة', 'FC_LineTrips'
                effect = 'إسقاط خرج المعدة وتعشيق المسار عند اللزوم.'
            else:
                desc = f'خرج {equipment}؛ حالة Q ليست إثبات دوران أو موضع.'
                owner, used_by = 'PLC فقط؛ SCADA يقرأ Q', 'FC_OutputStatusControl'
                effect = 'خرج فعلي حسب حالة PLC؛ لا يكتب SCADA إلى عنوان Q.'
            result.append([name, 'Bool', address, desc, owner, used_by, effect])
    result.append(['EMERGENCY_STOP_OK', 'Bool', '%I0.0', 'TRUE تعني أن سلسلة الطوارئ سليمة حسب التوصيل.',
                   'دخل ميداني للقراءة', 'FB_LineSupervisor', 'يسقط التصريح ولا يعيده تلقائياً.'])
    result.append(['SPARE_Q4_2', 'Bool', '%Q4.2', 'خارجية احتياطية مفصولة في خريطة F1 (لا معدّة عليها)؛ تُصفَّر كل مسح.',
                   'PLC فقط؛ SCADA يقرأ Q', 'FC_OutputStatusControl', 'تبقى مفصولة دائمًا ولا تُفعَّل من أي أمر يدوي أو تسلسل.'])
    return result


def db_symbol_rows():
    # Document the non-absolute interface and runtime symbols declared by the generated sources.
    sources = line_sources()
    text = '\n'.join(value for name, value in sources.items() if name.endswith(('.db', '.scl')))
    rows_out = []
    db_desc = {
        'DB_SCADA_CW': ('واجهة بيانات التحكم بين SCADA والـPLC', 'FC_LineControlCycle وFC_ManualCommandHandler', 'حالة الاتصال/المراجعة/الطوارئ وطلب الجرعة وبيانات الوزن.'),
        'DB_OutputStatus': ('حالة المخارج والإنذارات داخل PLC', 'FC_ManualCommandHandler وFC_OutputStatusControl', 'السماح والتشغيل اليدوي والأوفرلود والإنذارات.'),
        'DB_ReceivingMaterial': ('الإعداد المحتفظ به للخزانات العلوية داخل PLC', 'FB_LineSupervisor وFC_LineControlCycle', 'يقبل PLC طلب إعداد TKS1 والخط غير ممكّن. لا يكتب التعلم هذه القيم.'),
        'DB_LineControlRuntime': ('بيانات التشغيل وقياس الوزن', 'FB_DoseControl وFC_LineControlCycle', 'مدخلات ونتائج حساب الجرعة والوزن وحالة واجهة القياس.'),
    }
    active_db = None
    for line in text.splitlines():
        match = re.search(r'DATA_BLOCK\s+"([^"]+)"', line)
        if match:
            active_db = match.group(1)
            continue
        if 'END_DATA_BLOCK' in line:
            active_db = None
            continue
        if active_db in db_desc:
            decl = re.match(r'\s*([A-Za-z_]\w*)\s*:\s*([^;]+);', line)
            if decl:
                symbol, dtype = decl.groups()
                dtype = dtype.split(':=', 1)[0].strip()
                title, used_by, effect = db_desc[active_db]
                meaning = {
                    'Signature': 'معرّف توافق واجهة SCADA مع PLC.',
                    'Quality': 'صلاحية بيانات القراءة والوزن.',
                    'Weight_kg': 'قيمة الوزن بالكيلوغرام للقراءة من SCADA.',
                    'MonitorProtocol': 'رمز بروتوكول المراقبة الذي يعلنه PLC.',
                    'ReviewRequest': 'محجوز للتوافق؛ لا تستخدمه في CHG1.',
                    'ReviewMode': 'وضع التحكم المقبول حالياً داخل PLC.',
                    'EmergencyState': 'حالة الطوارئ التي يقيّمها PLC.',
                    'SeenHealthy': 'ذاكرة PLC لاستقرار دخل الطوارئ.',
                    'SessionReady': 'علامة تهيئة واجهة التحكم.',
                    'RequestedTK': 'رقم خزان الجرعات المطلوب من SCADA.',
                    'RequestedSpeed': 'سرعة الجرعات المطلوبة التي يتحقق منها PLC.',
                    'LineRequest': 'DBD40: أمر نمط/بدء/شحن/إقرار/كتم.',
                    'LineDecision': 'DBD44: قرار الطلب من PLC.',
                    'StopRequest': 'DBW48: رقم طلب إيقاف فوري مستقل.',
                    'StopAck': 'DBW50: رقم آخر إيقاف معالج بعد كتابة Q.',
                    'Heartbeat': 'DBW52: نبضة استمرار التصريح، لا تبدأ تشغيل.',
                    'LineFlags': 'DBW54: البت 0 للإذن، 1 محجوز في هذا المصدر، 2 للكتم.',
                    'ChargeSelection': 'DBW56: اختيار المصدر والجرش ورقم الخزان الذي قبله PLC.',
                    'ChargeStep': 'DBW58: مرحلة أوامر الشحن، لا إثبات حركة أو امتلاء.',
                    'TankSettingsProtocol': 'معرّف الامتداد الاختياري TKS1.',
                    'TankSettingsRequest': 'طلب إعداد واحد يحوي رقم الخزان والخامة والوزن الطاير الافتراضي.',
                    'TankSettingsDecision': 'قرار PLC على طلب الإعداد بعد نشر قيم القراءة.',
                    'TankMaterialView': 'صورة مصدر استقبال الخزانات العلوية للقراءة: 0 غير مخصص، 1 هوبر خارجي، 4 هوبر داخلي.',
                    'DefaultFlightView_g': 'صورة الوزن الطاير الافتراضي بالجرام، وليست قراءة محسوبة.',
                    'TankMaterial': 'نوع الخامة المخصص لكل خزان علوي، لا يقيس المحتوى.',
                    'DefaultFlight_g': 'مرجع الوزن الطاير اليدوي بالجرام لكل خزان علوي، منفصل عن نتائج التعلم.',
                    'DoseProtocol': 'معرّف امتداد قراءة التنسيب الحية الاختياري DOS1.',
                    'DoseNetBatch_g': 'صافي وزن الباتشة الحالية المتنسّبة حركةً بالجرام من FB التنسيب.',
                    'DoseActual_g': 'الوزن الفعلي المتراكم لكل خزان تنسيب بالجرام، صورة عرض حية.',
                    'DoseError_g': 'خطأ آخر جرعة لكل خزان تنسيب بالجرام (فعلي ناقص مطلوب).',
                    'DoseFlight_g': 'الوزن الطاير المطبّق لكل خزان تنسيب بالجرام عند قطع الجرعة.',
                    'DoseLearnedFlight_g': 'الوزن الطاير المتعلّم من PLC لكل خزان تنسيب بالجرام.',
                    'DoseMedium_g': 'باقي الوزن بالجرام الذي عنده يتحول الإنفرتر للسرعة المتوسطة لكل خزان.',
                    'DoseSlow_g': 'باقي الوزن بالجرام الذي عنده يتحول الإنفرتر للسرعة البطيئة لكل خزان.',
                    'ManProtocol': 'معرّف امتداد الأوامر اليدوية المشتركة MAN1 بين HMI وSCADA.',
                    'ManCmdSpeed': 'DBW408: سرعة الإنفرتر 1..3 لبدء بريمة التنسيب بأمر البت المشترك.',
                    'ManCmdOn': 'DBX410.0..416.4: بت دائم لكل قناة 1..53 يكتبه HMI أو SCADA؛ الحافة الصاعدة بدء والهابطة إيقاف.',
                    'ManCmdPrev': 'ذاكرة حافة داخلية في PLC لكشف حواف ManCmdOn — لا يُكتب من أي لوحة.',
                    'DoseSettingsMagic': 'معرّف امتداد حدود وسرعات التنسيب DTS1؛ يكتبها SCADA من قاعدة بياناته.',
                    'DoseSetMedium_g': 'حد السرعة المتوسطة بالجرام لكل خزان تنسيب TK1..TK10 — إعداد موقع من SCADA (DTS1).',
                    'DoseSetSlow_g': 'حد السرعة البطيئة بالجرام لكل خزان تنسيب — إعداد موقع من SCADA (DTS1).',
                    'DoseSetFlight_g': 'الوزن الطاير بالجرام لكل خزان تنسيب (القطع المبكر) — إعداد موقع من SCADA (DTS1).',
                    'DoseSetTolerance_g': 'سماحية خطأ الجرعة بالجرام لكل خزان تنسيب — إعداد موقع من SCADA (DTS1).',
                    'DoseLearnMagic': 'معرّف امتداد حدود تعليم الطاير DTS2؛ يكتبها SCADA من قاعدة بياناته.',
                    'DoseLearnErrLow_g': 'الحد الأدنى لخطأ الجرعة الطبيعي بالجرام لكل خزان — خطأ خارجه قيمه شاذة تتجاهل تعليمها (DTS2).',
                    'DoseLearnErrHigh_g': 'الحد الأقصى لخطأ الجرعة الطبيعي بالجرام لكل خزان — خطأ خارجه قيمه شاذة تتجاهل تعليمها (DTS2).',
                    'DoseLearnCorrMax_g': 'حد تصحيح تعليم الطاير بالجرام لكل باتشة ولكل خزان — ٠ بلا حد إضافي (DTS2).',
                    'PrcMagic': 'معرّف امتداد إعدادات العملية PRC1؛ يكتبها SCADA من قاعدة بياناته.',
                    'PrcDumpOpenMs': 'مدة فتح بوابة تفريغ الخلاط GT15 بالمللي ثانية — إعداد مشغّل من SCADA (PRC1).',
                    'PrcDumpCloseMs': 'مدة غلق بوابة تفريغ الخلاط GT15 بالمللي ثانية — إعداد مشغّل من SCADA (PRC1).',
                    'PrcDumpCycles': 'عدد دورات فتح/غلق التفريغ لكل باتشة — إعداد مشغّل من SCADA (PRC1).',
                    'PrcZeroReq': 'طلب تصفير الميزان يدويًا من SCADA؛ يمسحه جسر PLC بعد التمرير لوزن BST106.',
                    'ZeroRegAddr': 'عنوان سجل Operation في عداد BST106 لأمر التصفير (40008)؛ صفر بلا نبضة جهاز.',
                    'ZeroCmdWord': 'قيمة أمر Zero Fine Adjustment ‏16#A50D المكتوبة في سجل Operation.',
                    'ZeroWriteReq': 'طلب داخلي من FC_BST106 إلى FB_BSTPoll بتنفيذ نبضة تصفير العداد.',
                    'Silenced': 'حالة كتم إنذار الأوفرلود للمعدة.',
                    'AlarmMuted': 'حالة كتم إنذار التغذية.',
                    'MuteRequest': 'طلب كتم لحظي من واجهة التحكم.',
                }.get(symbol, f'{title}؛ الحقل {symbol} من النوع {dtype}.')
                if active_db == 'DB_SCADA_CW':
                    address = f'DB{chg.SCADA_DB}.{CW_OFFSETS[symbol]}'
                    owner = ('SCADA يكتب الطلب وفق CHG1؛ PLC يتحقق وينفذ'
                             if symbol in ('RequestPacket', 'LineRequest', 'StopRequest', 'Heartbeat')
                             else 'PLC؛ لا يكتب SCADA لهذا الحقل')
                    if symbol.startswith(('TankSettings', 'TankMaterialView', 'DefaultFlightView')):
                        used_by = 'FB_LineSupervisor وFC_LineControlCycle'
                        effect = 'إعداد خزانات TKS1 دون أمر حركة أو نتيجة تعلّم.'
                    if symbol == 'TankSettingsRequest':
                        owner = 'SCADA يكتب طلب TKS1؛ PLC يتحقق ويحفظ إذا كان الخط غير ممكّن'
                    if symbol.startswith('Order'):
                        used_by = 'FB_ProcessLineSequence وFC_LineControlCycle'
                        effect = 'نقل أمر التشغيل ORD1: عدد الباتشات وأهداف الخزانات العشرة بالجرام.'
                    if symbol.startswith('Dose'):
                        used_by = 'FB_DoseControl وFC_DoseRuntimeBridge وFC_LineControlCycle'
                        effect = 'صورة عرض حية DOS1: فعلي وطاير وخطأ وعتبات سرعات الإنفرتر لكل خزان تنسيب.'
                    if symbol.startswith('DoseSet') or symbol == 'DoseSettingsMagic' or symbol in ('DoseLearnMagic', 'DoseLearnErrLow_g', 'DoseLearnErrHigh_g', 'DoseLearnCorrMax_g'):
                        used_by = 'FC_DoseRuntimeBridge وFB_DoseControl'
                        effect = ('إعدادات حدود تعليم وزن الطاير DTS2 لكل خزان TK1..TK10 من قاعدة بيانات SCADA.'
                                  if symbol.startswith('DoseLearn') else
                                  'إعدادات حدود وسرعات التنسيب DTS1 لكل خزان TK1..TK10 من قاعدة بيانات SCADA.')
                        owner = 'SCADA يكتب الإعدادات (محفوظة بقاعدة بياناته)؛ PLC يقرأها في جسر التنسيب'
                    if symbol.startswith('Prc'):
                        used_by = 'FC_LineControlCycle وFB_ProcessLineSequence وFC_BST106'
                        effect = 'امتداد PRC1: أزمنة فتح/غلق بوابة تفريغ الخلاط GT15 وعدد دورات التفريغ لكل باتشة، تُدخل يدويًا من إعدادات SCADA.'
                        owner = 'SCADA يكتب الإعدادات (محفوظة بقاعدة بياناته)؛ PLC يقرأها في جسر التنسيب'
                        if symbol == 'PrcZeroReq':
                            owner = 'SCADA يكتب طلب تصفير الميزان اليدوي؛ جسر PLC يستهلك الطلب ويفرّغه عند التأكيد'
                    if symbol.startswith('Man'):
                        used_by = 'FC_ManualCommandHandler'
                        effect = 'أمر يدوي مشترك HMI/SCADA بنفس تحقق الحزم؛ لون المعدة في الشاشتين من خرج %Q الفعلي.'
                    if symbol in ('ManCmdOn', 'ManCmdSpeed'):
                        owner = 'HMI أو SCADA يكتب البت/السرعة؛ PLC يكشف الحافة ويتحقق وينفذ (MAN1)'
                    if symbol in ('OrderPlannedBatches', 'OrderTarget_g'):
                        owner = 'SCADA يكتب أمر التشغيل ORD1 عند بدء التنسيب والخلط؛ PLC يعدّ الباتشات المكتملة'
                else:
                    address = 'DB رمزي؛ العنوان يحدده TIA'
                    owner = 'متغير داخلي في PLC؛ لا يُعامل كعنوان M مباشر'
                rows_out.append([f'{active_db}.{symbol}', dtype, address, meaning, owner, used_by, effect])
    return rows_out


def _style_sheet(sheet, widths, rtl=False):
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    sheet.sheet_view.showGridLines = False
    sheet.sheet_view.rightToLeft = rtl
    for cell in sheet[1]:
        cell.fill = PatternFill('solid', fgColor='123952')
        cell.font = Font(name='Arial', bold=True, color='FFFFFF')
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    sheet.row_dimensions[1].height = 28
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.fill = PatternFill('solid', fgColor='E8F2F5' if cell.row % 2 == 0 else 'FFFFFF')
            cell.font = Font(name='Arial', color='163448')
            cell.alignment = Alignment(vertical='top', wrap_text=True)
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + index)].width = width


def write_tia_workbook(path=XLSX_OUTPUT):
    # TIA V17 Excel exchange headings, as exported for this project's F1_IO table.
    workbook = Workbook()
    tags = workbook.active
    tags.title = 'PLC Tags'
    headers = ('Name', 'Path', 'Data Type', 'Logical Address', 'Comment',
               'Hmi Visible', 'Hmi Accessible', 'Hmi Writeable', 'Typeobject ID', 'Version ID')
    tags.append(headers)
    rows = []
    for name, dtype, address, description, _owner, _used_by, _effect in build_rows():
        # Use the export's text flags; physical I/O is visible for diagnostics, not writable from HMI.
        rows.append((name, 'F1_IO', dtype, address, description, 'True', 'True', 'False', None, None))
        tags.append(rows[-1])
    _style_sheet(tags, [32, 14, 13, 18, 82, 14, 18, 17, 17, 14])
    for row in range(2, tags.max_row + 1):
        tags.cell(row, 4).number_format = '@'
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    verify = load_workbook(path, read_only=True, data_only=True)
    try:
        assert verify.sheetnames == ['PLC Tags']
        assert list(verify['PLC Tags'].values) == [headers, *rows]
        assert len({row[0] for row in rows}) == len({row[3] for row in rows}) == len(rows)
    finally:
        verify.close()


def write_tia_tag_xml(path=TAG_XML_OUTPUT):
    # TIA Portal tag-table import (Import tags... accepts XML). Mirrors the
    # S7-1200-TIA-PLC-Tags.xlsx sheet row-for-row: same names/addresses/comments,
    # table F1_IO, HMI visible+accessible, never writable from HMI.
    document = Element('Document')
    SubElement(document, 'Engineering', {'version': 'V17'})
    table = SubElement(document, 'SW.Tags.PlcTagTable', {'ID': '0'})
    table_attrs = SubElement(table, 'AttributeList')
    SubElement(table_attrs, 'Name').text = TAG_TABLE_NAME
    objects = SubElement(table, 'ObjectList')
    for index, (name, dtype, address, description, _owner, _used_by, _effect) in enumerate(build_rows()):
        tag = SubElement(objects, 'SW.Tags.PlcTag', {'ID': str(index)})
        attrs = SubElement(tag, 'AttributeList')
        comment = SubElement(attrs, 'Comment')
        SubElement(comment, 'MultiLanguageText', {'Lang': 'ar-EG'}).text = description
        SubElement(attrs, 'DataType').text = dtype
        SubElement(attrs, 'ExternalAccessible').text = 'true'
        SubElement(attrs, 'ExternalVisible').text = 'true'
        SubElement(attrs, 'ExternalWritable').text = 'false'
        SubElement(attrs, 'LogicalAddress').text = address
        SubElement(attrs, 'Name').text = name
    from xml.etree.ElementTree import indent
    indent(document)
    payload = tostring(document, encoding='utf-8', xml_declaration=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload + b'\n')
    return path


def write_catalog_workbook(path=CATALOG_XLSX_OUTPUT):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Tag Catalog'
    sheet.append(['Name', 'Data type', 'Logical address', 'Description (Arabic)', 'Owner / source', 'Used by', 'Effect / purpose'])
    for row in build_rows() + db_symbol_rows():
        sheet.append(row)
    _style_sheet(sheet, [36, 26, 42, 70, 42, 48, 78], rtl=True)
    CATALOG_XLSX_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)


def generate(output_dir, suffix=''):
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f'S7-1200-TIA-Tag-Catalog{suffix}.csv'
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(['Name', 'Data type', 'Logical address', 'Description (Arabic)', 'Owner / source', 'Used by', 'Effect / purpose'])
        writer.writerows(build_rows() + db_symbol_rows())
    write_tia_workbook(output_dir / f'S7-1200-TIA-PLC-Tags{suffix}.xlsx')
    write_catalog_workbook(output_dir / f'S7-1200-TIA-Tag-Catalog{suffix}.xlsx')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'مرفقات')
    parser.add_argument('--versioned', action='store_true')
    args = parser.parse_args()
    generate(args.output_dir, f'-{__version__}' if args.versioned else '')
    print(f'TIA tag import XML: {write_tia_tag_xml()}')
