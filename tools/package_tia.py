"""Package the canonical TIA V15 sources, never runtime data or project caches."""
from pathlib import Path
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
FILES = ('01_FB_EL101.scl', '02_DB_EL101.db', '03_FC_EL101_Cycle.scl',
         'OB1_call.txt', 'S7_1200_Test_Logic.txt')


def main():
    output = ROOT / 'dist' / 'EL101-TIA-V15.zip'
    output.parent.mkdir(exist_ok=True)
    with ZipFile(output, 'w') as archive:
        for name in FILES:
            text = (ROOT / 'plc/legacy/el101' / name).read_text(encoding='utf-8-sig')
            archive.writestr(ZipInfo(name), text.replace('\n', '\r\n').encode('utf-8-sig'))
    print(output)


if __name__ == '__main__':
    main()
