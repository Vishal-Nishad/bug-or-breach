"""Builds packets for the tests, byte for byte as tcpdump writes them."""
import io
import struct

from app import packets
from app.packets import ACK, FIN, RST, SYN

PSH_ACK = 0x18
CLIENT, SERVER = ("172.22.0.16", 41000), ("172.22.0.12", 8000)


def pcap(*frames: tuple[float, bytes], link: int = 276, order: str = "<") -> io.BytesIO:
    out = struct.pack(order + "IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 4096, link)
    for at, frame in frames:
        out += struct.pack(order + "IIII", int(at), round(at % 1 * 1e6), len(frame), len(frame)) + frame
    return io.BytesIO(out)


def frame(source, to, seq, flags, data=b"", link: int = 276, protocol=6, fragment=0, options=b"") -> bytes:
    address = lambda text: bytes(map(int, text.split(".")))
    tcp = struct.pack("!HHIIBBHHH", source[1], to[1], seq & 0xFFFFFFFF, 0, (5 + len(options) // 4) << 4, flags, 1000, 0, 0) + options
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp) + len(data), 0, fragment, 64, protocol, 0,
                     address(source[0]), address(to[0]))
    before = {276: b"\x08\x00" + bytes(18), 113: bytes(14) + b"\x08\x00", 1: bytes(12) + b"\x08\x00"}[link]
    return before + ip + tcp + data


class Talk:
    """A connection between two computers. It remembers the sequence numbers, so a test says only what happens."""

    def __init__(self, client=CLIENT, server=SERVER, at=1000.0, start=5000):
        self.client, self.server, self.at = client, server, at
        self.seq = {True: start, False: start + 90_000}
        self.frames: list[tuple[float, bytes]] = []
        self.last: tuple | None = None

    def send(self, from_client: bool, flags=PSH_ACK, data=b"", after=0.0, seen=True):
        """`seen` is False if it is lost before it reaches our capture."""
        self.at += after
        self.last = from_client, self.seq[from_client], flags, data
        self.seq[from_client] += len(data) + bool(flags & SYN) + bool(flags & FIN)
        if seen:
            self._put(*self.last)
        return self

    def again(self, after=0.2):
        """The last packet is sent again."""
        self.at += after
        self._put(*self.last)
        return self

    def again_first(self, after=0.2):
        """The first packet is sent again."""
        self.at += after
        self.frames.append((self.at, self.frames[0][1]))
        return self

    def _put(self, from_client, seq, flags, data):
        ends = (self.client, self.server) if from_client else (self.server, self.client)
        self.frames.append((self.at, frame(*ends, seq, flags, data)))

    def open(self, network=0.001):
        return self.send(True, SYN).send(False, SYN | ACK, after=network).send(True, ACK)

    def ask(self, data=b"GET / HTTP/1.1\r\n", after=0.0, **more):
        return self.send(True, data=data, after=after, **more)

    def answer(self, after=0.05, data=b"HTTP/1.1 200 OK\r\n", **more):
        return self.send(False, data=data, after=after, **more)

    def close(self):
        return self.send(True, FIN | ACK).send(False, FIN | ACK).send(True, ACK)

    def segments(self):
        return list(packets.read(pcap(*self.frames)))
