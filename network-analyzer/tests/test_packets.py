import io

import pytest

from app import packets
from app.packets import SYN
from tests.wire import CLIENT, PSH_ACK, SERVER, frame, pcap


@pytest.mark.parametrize("link", [276, 113, 1])
@pytest.mark.parametrize("order", ["<", ">"])
def test_a_segment_is_read(link, order):
    s, = packets.read(pcap((12.5, frame(CLIENT, SERVER, 7, PSH_ACK, b"hello", link)), link=link, order=order))
    assert s == (12.5, CLIENT, SERVER, 7, PSH_ACK, 5, b"hello")


def test_options_are_not_data():
    s, = packets.read(pcap((1, frame(CLIENT, SERVER, 7, SYN, options=bytes(20)))))
    assert (s.length, s.data) == (0, b"")


def test_a_packet_that_was_cut_keeps_its_real_length():
    whole = frame(CLIENT, SERVER, 7, PSH_ACK, b"x" * 1000)
    s, = packets.read(pcap((1, whole[:200])))
    assert s.length == 1000 and len(s.data) == 200 - 60


@pytest.mark.parametrize("bad", [
    b"", b"\x08\x00", b"\x08\x00" + bytes(18) + b"\x45", b"\x86\xdd" + bytes(80), b"\x08\x00" + bytes(80),
    frame(CLIENT, SERVER, 1, 0, protocol=17), frame(CLIENT, SERVER, 1, 0, b"x" * 40, fragment=7),
    frame(CLIENT, SERVER, 1, 0)[:-3], b"\x08\x00" + bytes(18) + b"\x4f" + b"\xff" * 40,
])
def test_a_broken_packet_does_not_stop_the_others(bad):
    good = frame(CLIENT, SERVER, 7, PSH_ACK, b"hello")
    assert [s.data for s in packets.read(pcap((1, bad), (2, good)))] == [b"hello"]


def test_the_stream_can_end_in_the_middle():
    whole = pcap((1, frame(CLIENT, SERVER, 7, PSH_ACK, b"hello")), (2, frame(CLIENT, SERVER, 12, PSH_ACK, b"again"))).getvalue()
    assert [len(list(packets.read(io.BytesIO(whole[:n])))) for n in (0, 10, 24, 30, len(whole) - 1, len(whole))] == [0, 0, 0, 0, 1, 2]


def test_something_else_is_refused():
    with pytest.raises(packets.NotPcap):
        list(packets.read(io.BytesIO(b"x" * 100)))
