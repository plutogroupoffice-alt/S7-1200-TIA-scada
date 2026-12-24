import csv
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'plc' / 'current' / 'mapping'


class BatchContract(unittest.TestCase):
    def test_address_ranges(self):
        with (ROOT / 'IO.csv').open() as stream:
            rows = list(csv.DictReader(stream))
        io = {r['Address']: r['PDF_label'] for r in rows}
        self.assertEqual(len(rows), 80)
        expected = {f'%{k}{b}.{i}' for k, end in [('I', 6), ('Q', 8)]
                    for b in range(2, end) for i in range(8)} | {'%Q8.0','%Q8.4'}
        self.assertEqual(set(io), expected - {'%I2.7', '%Q4.2'})
        for n in range(10):
            for k, first, suffix in [('I', 37, '_ov'), ('Q', 22, '')]:
                byte, bit = divmod(first + n, 8)
                self.assertEqual(io[f'%{k}{byte}.{bit}'], f'tk_{n+1}{suffix}')

    def test_offsets_and_isolation(self):
        from tools.package_shared_dose import simulation_sources

        sources = dict(simulation_sources())
        block = sources['02_DB_DoseSim.db'].split('DATA_BLOCK "DB_SCADA_CW"')[1].split('END_DATA_BLOCK')[0]
        self.assertIn("S7_Optimized_Access := 'FALSE'", block)
        fields = re.findall(r'(\w+)\s*:\s*(\w+);', block)
        # Standard DB: adjacent BOOLs share a byte; WORD/DWORD align to even bytes.
        bit = 0
        offsets = {}
        for name, kind in fields:
            if kind != 'Bool':
                bit = (bit + 15) // 16 * 16
            offsets[name] = (bit // 8, bit % 8, kind)
            bit += {'Bool': 1, 'Word': 16, 'Real': 32, 'DWord': 32}[kind]
        self.assertEqual(bit, 38 * 8)
        self.assertEqual(offsets, {
            'Signature': (0, 0, 'Word'), 'Quality': (2, 0, 'Word'), 'Weight_kg': (4, 0, 'Real'),
            'MonitorProtocol': (8, 0, 'DWord'), 'ReviewRequest': (12, 0, 'Word'),
            'ReviewMode': (14, 0, 'Word'), 'EmergencyState': (16, 0, 'Word'),
            'SeenHealthy': (18, 0, 'Bool'), 'AckArmed': (18, 1, 'Bool'),
            'RequestPacket': (20, 0, 'DWord'), 'Decision': (24, 0, 'DWord'),
            'StartEvent': (28, 0, 'Word'), 'StopEvent': (30, 0, 'Word'),
            'SessionReady': (32, 0, 'Bool'), 'RequestedTK': (34, 0, 'Word'),
            'RequestedSpeed': (36, 0, 'Word'),
        })
        self.assertNotRegex(sources['03_FB_SharedDose.scl'], r'%[IQM]')
