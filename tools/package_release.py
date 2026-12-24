"""Offline source, TIA sources and tag catalog from the same working tree/version."""
import argparse
import os
from pathlib import Path
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile

from pluto_scada import __version__
from tools.generate_tia_tag_catalog import generate
from tools.package_line_control import ROOT, package


def source_archive(output_dir):
    output = output_dir / f'PLUTO-SCADA-Source-{__version__}.zip'
    manifest = ROOT / 'SOURCE-MANIFEST.txt'
    if (ROOT / '.git').exists():
        raw = subprocess.check_output(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'], cwd=ROOT)
        names = {os.fsdecode(n) for n in raw.split(b'\0') if n}
    else:
        names = set(manifest.read_text(encoding='utf-8').splitlines())
    written = []
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        prefix = f'PLUTO-SCADA-{__version__}/'
        for name in sorted(names - {manifest.name}):
            relative = Path(name)
            if relative.is_absolute() or '..' in relative.parts or '.git' in relative.parts:
                raise ValueError(f'Unsafe source path: {name}')
            source = ROOT / relative
            if source.is_file() and not source.is_symlink() and source.suffix.lower() not in ('.zip', '.rar', '.7z', '.exe'):
                archive.write(source, prefix + relative.as_posix())
                written.append(relative.as_posix())
        archive.writestr(prefix + manifest.name, '\n'.join(written) + '\n')
    with ZipFile(output) as archive:
        expected = ('frontend/src/components/ChargeDialog.tsx', 'pluto_scada/plc/line_control.py',
                    'plc/current/tia_v17/line_control/02_DB_LineControlRuntime.db',
                    'packaging_win/build_release.ps1')
        assert all(f'PLUTO-SCADA-{__version__}/{name}' in archive.namelist() for name in expected)
        assert archive.testzip() is None
    return output


def build(output_dir):
    generate(output_dir, f'-{__version__}')
    print(package(output_dir))
    print(source_archive(output_dir))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--output-dir', type=Path, default=ROOT / 'installer/output')
    build(cli.parse_args().output_dir)
