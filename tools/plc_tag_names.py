"""Canonical project PLC symbols shared by generated SCL and TIA tag tables."""
import csv
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IO_CSV = ROOT / 'plc' / 'current' / 'mapping' / 'IO.csv'


def _canonical(label):
    tag = re.sub(r'[^A-Za-z0-9]+', '_', str(label).strip()).strip('_').upper()
    if tag.endswith('_OV'):
        tag = tag[:-3] + '_OVERLOAD'
    if not tag or not tag[0].isalpha():
        raise ValueError(f'Invalid PLC label: {label!r}')
    return tag


@lru_cache(maxsize=1)
def io_symbols():
    with IO_CSV.open(encoding='utf-8-sig', newline='') as stream:
        records = list(csv.DictReader(stream))
    symbols = {}
    for row in records:
        address = row['Address'].strip().upper()
        name = _canonical(row['PDF_label'])
        if name in symbols.values():
            raise ValueError(f'Duplicate canonical IO symbol: {name}')
        if address in symbols:
            raise ValueError(f'Duplicate IO address: {address}')
        symbols[address] = name
    return symbols


def io_tag_name(label):
    return _canonical(label)


def command_tag_name(label):
    name = _canonical(label)
    return name if name.startswith('CMD_') else f'CMD_{name}'


def address_tag_aliases(io_rows, mapped_rows):
    """Return precise address-to-symbol substitutions for generated SCL."""
    aliases = {}
    for row in io_rows:
        address = row['Address'].strip().upper()
        if address.startswith(('%I', '%Q')):
            aliases[address] = io_tag_name(row['PDF_label'])
    for index, row in enumerate(sorted(mapped_rows, key=lambda item: item['channel'])):
        address = f'%M{1000 + index // 8}.{index % 8}'
        aliases[address] = command_tag_name(row['tag'])
    aliases['%I0.0'] = 'EMERGENCY_STOP_OK'  # Existing hardwired safety input; address unchanged.
    aliases['%MB1007'] = 'DOSE_SPEED_REQUEST'
    return aliases
