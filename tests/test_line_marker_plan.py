import pytest
from tools.marker_plan import allocation, encode_request


def test_marker_slots():
    rows = allocation()
    assert len(rows) == len({r[3] for r in rows}) == 50
    assert sum(r[4] != '—' for r in rows) == 32
    assert [r[2] for r in rows] == [f'%MD{i}' for i in range(1000,1196,4)] + ['%MD1208']
    for n, *_ in rows:
        assert encode_request(n, 257, 2) == bytes([1,1,n,2])
    for args in [(50,1,1),(7,1,1),(1,1,11),(1,0,1)]:
        with pytest.raises(ValueError):
            encode_request(*args)


def test_mrk1_transport_and_generated_slots():
    from unittest.mock import MagicMock
    from snap7.type import Area
    from tools.package_shared_dose import marker_sources
    from pluto_scada.plc.siemens_s7_manager import Session, SequenceRejected
    files = marker_sources()
    fc = files['05_FC_DoseSim.scl']
    assert len(files) == 5 and '.RequestPacket' not in fc and '.Decision' not in fc
    assert 'DW#16#4D524B31' in fc and '#Slot = #Channel' in fc
    line = Session()
    line.client = MagicMock()
    line.client.db_read.return_value = b'CW'+bytes(6)+b'MRK1'+bytes(3)+b'\x01'+bytes(22)
    image = {address: False for row in allocation() for address in row[3:5]}
    line.read_line = lambda **_: image
    for n, _, addr, output, *_ in allocation():
        assert f'{n}: {addr} := #Packet;' in fc and f'#Packet := {addr};' in fc
        offset = int(addr[3:])
        if n == 19:  # Historical mailbox retained in offline review, not a live command target.
            with pytest.raises(ValueError):
                line.submit_manual(output, True)
            continue
        for action in ([11,12,13,2] if 7 <= n <= 16 else [1,2]):
            packet = encode_request(n, 1, action)
            line.client.read_area.side_effect = [bytes(4),packet,packet[:3]+bytes([128+action])]
            assert line.submit_manual(output,action != 2,action-10 if action>10 else None) == (1,action)
            line.client.write_area.assert_called_once_with(Area.MK,0,offset,bytearray(packet))
            line.client.write_area.reset_mock()
    line.client.read_area.side_effect = [encode_request(1,1,1)]
    with pytest.raises(SequenceRejected):
        line.submit_manual('%Q2.0', True)
    line.client.write_area.assert_not_called()
    line.client.db_write.assert_not_called()

