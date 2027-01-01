"""Reads TCP segments out of a stream of packets in the pcap format, as tcpdump writes it.

Only the headers and the first bytes are used. Nothing of the content is kept, except the name in a TLS greeting.
IPv4 only, because the networks of Docker have no IPv6 here.
"""
import struct
from collections.abc import Iterator
from typing import BinaryIO, NamedTuple

FIN, SYN, RST, ACK = 0x01, 0x02, 0x04, 0x10

# How many bytes stand before the IP header, and where the type of the packet is. By link type
_LINKS = {
    1: (14, 12),    # Ethernet
    113: (16, 14),  # tcpdump -i any, old
    276: (20, 0),   # tcpdump -i any
}
_IPV4, _TCP = 0x0800, 6


class NotPcap(ValueError):
    pass


class Segment(NamedTuple):
    at: float
    source: tuple[str, int]  # address, port
    to: tuple[str, int]
    seq: int
    flags: int
    length: int   # of the data, as it was sent
    data: bytes   # as much of it as was captured


def read(stream: BinaryIO) -> Iterator[Segment]:
    """All TCP segments, until the stream ends."""
    header = stream.read(24)
    if len(header) < 24:
        return
    order = {b"\xd4\xc3\xb2\xa1": "<", b"\xa1\xb2\xc3\xd4": ">"}.get(header[:4])
    if order is None:
        raise NotPcap(f"this is no pcap with microseconds: {header[:4].hex()}")
    link, = struct.unpack(order + "I", header[20:24])
    if link not in _LINKS:
        raise NotPcap(f"unknown link type {link}")
    before_ip, type_at = _LINKS[link]
    packet_header = struct.Struct(order + "IIII")
    while len(head := stream.read(16)) == 16:
        seconds, micros, captured, _ = packet_header.unpack(head)
        packet = stream.read(captured)
        if len(packet) < captured:
            return
        if packet[type_at:type_at + 2] == b"\x08\x00":
            if segment := _segment(seconds + micros / 1e6, packet, before_ip):
                yield segment


_ip = struct.Struct("!BxHxxHxB")    # version and length, total length, fragment, protocol
_tcp = struct.Struct("!HHIxxxxBB")  # ports, sequence number, length of the header, flags


def _segment(at: float, packet: bytes, start: int) -> Segment | None:
    """None for what is no complete TCP header. A broken packet must never stop the others."""
    if len(packet) < start + 20:
        return None
    first, total, fragment, protocol = _ip.unpack_from(packet, start)
    ip_header = (first & 15) * 4
    if first >> 4 != 4 or protocol != _TCP or fragment & 0x1FFF or ip_header < 20:
        return None
    tcp = start + ip_header
    if len(packet) < tcp + 20:
        return None
    source_port, port, seq, offset, flags = _tcp.unpack_from(packet, tcp)
    tcp_header = (offset >> 4) * 4
    length = total - ip_header - tcp_header
    if tcp_header < 20 or length < 0:
        return None
    data = tcp + tcp_header
    return Segment(at, (_address(packet, start + 12), source_port), (_address(packet, start + 16), port), seq, flags, length,
                   packet[data:data + length])


def _address(packet: bytes, at: int) -> str:
    return "%d.%d.%d.%d" % tuple(packet[at:at + 4])
