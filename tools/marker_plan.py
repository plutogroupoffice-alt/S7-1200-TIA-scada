"""Offline M allocation proposal. No connection or write to the PLC."""
import csv
import struct
from pathlib import Path
from tools.validate_mapping import channels

ROOT = Path(__file__).resolve().parents[1]
BASE = 1000


def allocation():
    with (ROOT/'plc/legacy/commissioning_v17/IO.csv').open(encoding='utf-8-sig') as f:
        mapped = channels(list(csv.DictReader(f)))
    result = []
    for item in sorted(mapped, key=lambda row: row['channel']):
        n = item['channel']
        addr = BASE + 4*(n-1)
        result.append((n, item['tag'], f'%MD{addr}', item['output'], item['overload'] if str(item['overload']).startswith('%I') else '—',
                       '11 / 12 / 13' if 7 <= n <= 16 else '1', 2))
    return result


def encode_request(channel, sequence, action):
    if channel not in {row[0] for row in allocation()} or not 1 <= sequence <= 65535:
        raise ValueError('Invalid channel or sequence')
    if action not in ((2,11,12,13) if 7 <= channel <= 16 else (1,2)):
        raise ValueError('Invalid action')
    return struct.pack('>HBB', sequence, channel, action)


def workbook():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    ws = book.active
    ws.title = 'خريطة الأوامر'
    ws.append(['PLUTO   /   S7-1200     •     خريطة مقترحة فقط — غير مفعّلة'])
    ws.append(['القناة','المعدة','أمر SCADA','خرج اللمبة','أوفرلود','كود التشغيل','كود الإيقاف'])
    for row in allocation():
        ws.append(row)
    ws.auto_filter.ref = 'A2:G52'
    info = book.create_sheet('دليل العناوين')
    info.append(['F1    /    قواعد التخصيص المقترحة'])
    info.append(['البند','التفاصيل'])
    for row in [('%MB1000–1211','نطاق مقترح غير احتفاظي. يلزم مراجعة التداخلات وإعدادات CPU قبل التفعيل.'),
                ('%MB1196–1207','محجوز للقنوات 50–52. لا توجد أوامر لهذه القنوات.'),
                ('SCADA → M','كتابة DWORD واحد للمعدة. أول بايتين رقم الطلب ثم القناة ثم كود الأمر.'),
                ('Sequence','من 1 إلى 65535. يتجاهل PLC الطلب القديم عند البدء والمكرر في الدورات التالية.'),
                ('TK 1–10','الأكواد 11 و12 و13 للسرعات الثلاث. يظل تعشيق الإنفرتر المشترك إلزاميًا.'),
                ('PLC → SCADA','قراءة I وQ مباشرة. الأمر ليس تأكيدًا. الشرطة تعني عدم وجود مدخل أوفرلود مخصص.'),
                ('الحماية','الأوفرلود يفصل الخرج ولا يعاد التشغيل عند زواله إلا بطلب جديد.'),
                ('مرجع 2.11.36','DB100 كان واجهة التجربة التاريخية. هذا المقترح غير مستخدم مع CHG1 على DB3؛ لا تكتب على M.')]:
        info.append(row)
    for sheet,widths in [(ws,[12,24,19,18,18,22,18]),(info,[25,90])]:
        sheet.sheet_view.rightToLeft=True
        sheet.sheet_view.showGridLines=False
        sheet.freeze_panes='A3'
        sheet.merge_cells(start_row=1,end_row=1,start_column=1,end_column=len(widths))
        for i,width in enumerate(widths,1):
            sheet.column_dimensions[get_column_letter(i)].width=width
        for i,row in enumerate(sheet.rows,1):
            sheet.row_dimensions[i].height=36 if i==1 or sheet==info else 23
            for cell in row:
                cell.font=Font(name='Arial',size=14 if i==1 else 11,bold=i<=2 or cell.column==3,color='FFFFFF' if i<=2 else '103650')
                cell.fill=PatternFill('solid',fgColor='103650' if i==1 else '087F83' if i==2 else 'D3F4EE' if cell.column==3 else 'EDF4FA' if i%2 else 'FFFFFF')
                cell.alignment=Alignment(horizontal='center',vertical='center',wrap_text=True)
    book.save(ROOT/'مرفقات/F1-Memory-Map.xlsx')


if __name__ == '__main__':
    workbook()
