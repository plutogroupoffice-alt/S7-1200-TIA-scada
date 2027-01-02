"""Package the five CHG1 TIA V17 external sources plus the PLC tag-table import XML
(the 06_ file is a TIA Import-tags file, not a compilable source; never a TIA project)."""
import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from pluto_scada import __version__

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'plc/current/tia_v17/line_control'
FILES = ('01_LineControlTypes.udt', '02_DB_LineControlRuntime.db', '03_FB_DoseControl.scl',
         '04_DoseControlInstances.db', '05_LineControlCycle.scl')
TAG_XML = '06_PLC_Tags_F1_IO_V17.xml'


def line_sources():
    return {name: (SOURCE / name).read_text(encoding='utf-8-sig') for name in FILES}


def package(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f'S7-1200_LineControl_V17_{__version__}.zip'
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        for name, text in line_sources().items():
            archive.writestr(name, text.replace('\n', '\r\n').encode('utf-8-sig'))
        archive.write(SOURCE / TAG_XML, TAG_XML)
    return output


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--output-dir', type=Path, default=ROOT / 'installer/output')
    print(package(cli.parse_args().output_dir))
