"""Watches the start of a TLS connection: which name does the client ask for, and does the handshake succeed?

In TLS 1.3, everything after the first two messages is encrypted, also the certificate. A client that refuses the certificate
says why. OpenSSL says it before it starts to encrypt, so the reason can be read. Other programs encrypt it. But the length of
a record is never secret: the first encrypted message of a client is either "finished", which has 53 or 69 bytes, or an alert,
which always has 19: 2 for the alert, 1 for its type and 16 for the seal.
"""
import struct

ALERT_LENGTH = 19
MOST_BYTES = 32_768  # for one direction. A handshake is shorter, and this limits our memory
CHANGE_CIPHER, ALERT, HANDSHAKE, ENCRYPTED = 20, 21, 22, 23
CLIENT_HELLO = 1

# The reasons that a computer can say before the encryption starts
REASONS = {40: "handshake_failure", 42: "bad_certificate", 43: "unsupported_certificate", 44: "certificate_revoked",
           45: "certificate_expired", 46: "certificate_unknown", 48: "unknown_ca", 70: "protocol_version",
           112: "unrecognized_name"}


class Handshake:
    def __init__(self):
        self.name: str | None = None      # the name that the client asks for (SNI)
        self.outcome: str | None = None   # "done", or why it failed
        self._bytes = {True: _InOrder(), False: _InOrder()}  # by "from the client"
        self._hello = bytearray()
        self._client_encrypts = False

    def begin(self, from_client: bool, seq: int) -> None:
        """The first byte of this direction will have this number."""
        self._bytes[from_client].next = seq

    def add(self, from_client: bool, seq: int, data: bytes, length: int) -> None:
        stream = self._bytes[from_client]
        stream.add(seq, data, length)
        while self.outcome is None and (record := stream.next_record()):
            self._record(from_client, *record)

    def closed(self) -> None:
        """The connection is over. If the handshake was not, somebody gave up without a word."""
        self.outcome = self.outcome or "closed"

    def _record(self, from_client: bool, kind: int, body: bytes) -> None:
        if kind == ALERT:
            who = "client" if from_client else "server"
            self.outcome = REASONS.get(body[1], "other_alert") if len(body) == 2 else f"refused_by_{who}"
        elif from_client and kind == HANDSHAKE and self._client_encrypts:
            self.outcome = "done"  # TLS 1.2: this is the encrypted "finished"
        elif from_client and kind == HANDSHAKE and self.name is None:
            self._hello += body  # it can be split over several records
            self.name = server_name(self._hello)
        elif from_client and kind == CHANGE_CIPHER:
            self._client_encrypts = True
        elif from_client and kind == ENCRYPTED:
            self.outcome = "refused_by_client" if len(body) == ALERT_LENGTH else "done"


class _InOrder:
    """Puts the bytes of one direction in order. A greeting of a modern browser does not fit into one packet, and one that
    was lost comes later."""

    def __init__(self):
        self.next = 0
        self._early: dict[int, bytes] = {}
        self._bytes = bytearray()
        self._broken = False

    def add(self, seq: int, data: bytes, length: int) -> None:
        if self._broken or (self.next - seq - 1) & 0xFFFFFFFF < 0x80000000:  # we have this one already
            return
        if len(data) < length:  # the capture cut this packet
            self._broken = True
            return
        self._early.setdefault(seq, data)
        while self.next in self._early:
            part = self._early.pop(self.next)
            self._bytes += part
            self.next = (self.next + len(part)) & 0xFFFFFFFF
        if len(self._bytes) + sum(map(len, self._early.values())) > MOST_BYTES:
            self._broken = True
            self._bytes.clear()
            self._early.clear()

    def next_record(self) -> tuple[int, bytes] | None:
        if len(self._bytes) < 5:
            return None
        kind, length = self._bytes[0], struct.unpack_from("!H", self._bytes, 3)[0]
        if len(self._bytes) < 5 + length:
            return None
        body = bytes(self._bytes[5:5 + length])
        del self._bytes[:5 + length]
        return kind, body


def server_name(hello: bytes) -> str | None:
    """The name in a ClientHello. None if it is not complete yet, and "" if it has no name."""
    try:
        if hello[0] != CLIENT_HELLO:
            return ""
        end = 4 + int.from_bytes(hello[1:4])
        if len(hello) < end:
            return None
        at = 4 + 2 + 32                                         # version, random
        at += 1 + hello[at]                                     # session
        at += 2 + int.from_bytes(hello[at:at + 2])              # ciphers
        at += 1 + hello[at]                                     # compression
        at += 2
        while at + 4 <= end:
            kind, length = struct.unpack_from("!HH", hello, at)
            if kind == 0:                                       # a list with one name: 2 for the list, 1 type, 2 length
                name = bytes(hello[at + 9:at + 4 + length]).decode("ascii", "replace")
                return "".join(c for c in name if c.isalnum() or c in ".-")[:100]
            at += 4 + length
    except IndexError:
        return "" if len(hello) > 4 else None
    return ""
