import unittest
from unittest.mock import MagicMock, patch
from snap7.type import Area
from pluto_scada.plc.siemens_s7_manager import Session, Pulse, Profile


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.session = Session()
        self.session.profile = Profile(enabled=True)
        self.client = self.session.client = MagicMock()
        self.client.get_cpu_state.return_value = 'S7CpuStatusRun'
        self.client.read_area.side_effect = lambda a,*args: bytearray([0 if a == Area.PE else 1])

    def test_cw_bridge(self):
        import struct
        self.client.read_area.side_effect = lambda area, db, start, size: bytes(size)
        for signature, quality, kg, expected in [(0x4357,1,39.62,39.62),(0x4357,1,0,0),(0x4357,0,39,None),(1,1,39,None),(0x4357,1,float('nan'),None)]:
            self.client.db_read.return_value = struct.pack('>HHf',signature,quality,kg)
            self.assertEqual(self.session.read_snapshot()[1],expected)
            self.client.db_read.assert_called_with(3,0,8)
        self.client.db_read.side_effect = IOError()
        image, kg = self.session.read_snapshot()
        self.assertEqual(len(image),81)
        self.assertIsNone(kg)
        self.client.db_write.assert_not_called()

    @patch('time.sleep')
    def test_pulse(self, sleep):
        result = self.session.sample(Pulse(address='M0.1', target=self.session.profile))
        self.assertEqual(result, dict(motor=True, sensor=False))
        self.assertEqual([c.args[-1][0] for c in self.client.write_area.call_args_list], [3,1])
        sleep.assert_called_once_with(0.3)

    def test_stop(self):
        self.client.get_cpu_state.return_value = 'S7CpuStatusStop'
        with self.assertRaises(RuntimeError), self.assertLogs(level='ERROR'):
            self.session.sample()
        self.client.disconnect.assert_called_once()
        self.client.write_area.assert_not_called()

    def test_mailbox(self):
        self.client.read_area.return_value = bytearray([0])
        self.client.read_area.side_effect = None
        for action, code in [('start', 1), ('stop', 2), ('renew', 3)]:
            result = self.session.sample(command=action)
            self.assertFalse(result['motor'])
            self.client.write_area.assert_called_with(Area.MK, 0, 10, bytearray([code]))

    def test_overload_blocks_start(self):
        self.client.read_area.side_effect = [bytearray([0]), bytearray([1])]
        with self.assertRaises(ValueError), self.assertLogs(level='ERROR'):
            self.session.sample(command='start')
        self.client.write_area.assert_not_called()

    def test_reserved_marker(self):
        with self.assertRaises(ValueError), self.assertLogs(level='ERROR'):
            self.session.sample(Pulse(address='M010.0', target=self.session.profile))
        self.client.write_area.assert_not_called()

    def test_hardware_only(self):
        self.client.read_area.side_effect = [bytes([255, 255, 1, 0, 0, 128]), bytes([64, 0, 0, 0, 0, 128, 255])]
        image = self.session.sample(hardware_only=True)
        self.assertEqual(len(image), 81)
        self.assertEqual({k for k,v in image.items() if v},
                         {'%I0.0','%I2.0','%I5.7','%Q2.6','%Q7.7','%Q8.0','%Q8.4'})
        self.assertEqual([x.args for x in self.client.read_area.call_args_list],
                         [(Area.PE,0,0,6),(Area.PA,0,2,7)])
        self.client.write_area.assert_not_called()

    def test_display_sample_caches_cpu_run_check(self):
        # Display (hardware_only) samples may reuse a RUN verdict for 2 s —
        # one round-trip saved per sample on slow paths. Uncached callers
        # (commands, lease renewal) always re-check the CPU state.
        self.client.get_cpu_state.reset_mock()
        self.session._running_client(cached_cpu=True)
        self.session._running_client(cached_cpu=True)
        self.assertEqual(self.client.get_cpu_state.call_count, 1)
        self.session._running_client()
        self.assertEqual(self.client.get_cpu_state.call_count, 2)

    def test_cpu_input_low_and_short_pe(self):
        self.client.read_area.side_effect = [bytes([254,255,0,0,0,0]), bytes(7), bytes(5)]
        image = self.session.sample(hardware_only=True)
        self.assertIs(image['%I0.0'], False)
        self.assertNotIn('%I0.1', image)
        with self.assertRaises(IOError):
            self.session.sample(hardware_only=True)
        self.client.write_area.assert_not_called()

    def test_short_image(self):
        self.client.read_area.side_effect = [bytes(6), bytes(6)]
        with self.assertRaises(IOError):
            self.session.sample(hardware_only=True)
        self.client.disconnect.assert_called_once()

    def test_manual_requests_use_feedback_and_overload(self):
        from pluto_scada.plc.siemens_s7_manager import line_protections
        mapping = line_protections()
        self.assertEqual(len(mapping), 49)
        self.assertEqual(len(set(mapping.values()) - {None}), 31)
        self.assertEqual(mapping['%Q4.1'], '%I4.3')
        image = {'%Q4.1': False, '%I4.3': False}
        self.session.read_line = lambda: image
        with self.assertRaises(ValueError):
            self.session.request_line('%Q4.1', True)
        self.session.manual_request = MagicMock()
        image['%I4.3'] = True
        with self.assertRaises(ValueError):
            self.session.request_line('%Q4.1', True)
        self.session.manual_request.assert_not_called()
        image['%I4.3'] = False
        for desired in (True, False):
            self.session.request_line('%Q4.1', desired)
            self.session.manual_request.assert_called_with('%Q4.1', desired)
            image['%Q4.1'] = desired
        self.client.write_area.assert_not_called()

class ReviewProtocol(unittest.TestCase):
    def test_monitor_only(self):
        import struct
        s = Session()
        s.client = MagicMock()
        s.read_line = MagicMock()
        for sig, state, code, accept in [(b'LMP2',0,4,True),(b'LMP1',0,4,False),(b'QBT1',0,1,True),(b'REQ1',0,1,False),(b'TES1',0,1,False),(b'REQ2',1,3,False),(b'REQ2',2,1,False),(b'REQ2',2,3,True),(b'REQ2',0,1,True),(b'REQ2',0,2,True),(b'REQ2',0,4,False)]:
            s.client.reset_mock()
            s.client.db_read.return_value = b'CW'+bytes(6)+sig+struct.pack('>HHH',0,0,state)+bytes(20)
            if accept:
                s.select_review(code)
                s.client.db_write.assert_called_once_with(3,12,bytes([0,code]))
            else:
                with self.assertRaises(ValueError):
                    s.select_review(code)
                s.client.db_write.assert_not_called()
            s.client.write_area.assert_not_called()

    @patch('time.sleep')
    def test_request_packet_and_inhibits(self, _sleep):
        from pluto_scada.plc.siemens_s7_manager import line_protections
        s = Session()
        s.client = MagicMock()
        image = {i:False for i in line_protections().values()}
        s.read_line = MagicMock(return_value=image)
        s._decode_monitor = MagicMock(return_value={'dualHorn':True,'mode':1,'alarm':0,'tk':0,'speed':0})
        for n in [*range(49),52]:
            q = f'%Q{2+n//8}.{n%8}'
            if q not in line_protections():
                continue
            dose = 6 <= n <= 15
            for action in ([11,12,13,2] if dose else [1,2]):
                packet = bytes([0,1,n+1,action])
                s.client.db_read.side_effect = [bytes(38),packet]
                s.submit_manual(q,action!=2,action-10 if action>=11 else None)
                s.client.db_write.assert_called_with(3,20,packet)
        self.assertEqual(s.client.db_write.call_count,118)
        for q,speed in [('%Q2.6',None),('%Q2.6',4),('%Q6.0',1),('%Q8.1',1),('%Q4.2',None)]:
            with self.assertRaises(ValueError):
                s.submit_manual(q,True,speed)
        s.client.db_read.side_effect = None
        s.client.db_read.return_value = bytes(38)
        s._decode_monitor.return_value['tk']=1
        with self.assertRaises(ValueError):
            s.submit_manual('%Q2.7',True,1)
        s._decode_monitor.return_value['tk']=0
        image['%I5.6']=True
        with self.assertRaises(ValueError):
            s.submit_manual('%Q3.7',True,2)
        self.assertEqual(s.client.db_write.call_count,118)
        image['%I2.0'] = True
        with self.assertRaises(ValueError):
            s.submit_manual('%Q2.0',True)
        s._decode_monitor.return_value['alarm'] = 1
        with self.assertRaises(ValueError):
            s.submit_manual('%Q2.1',True)
        s.client.write_area.assert_not_called()
