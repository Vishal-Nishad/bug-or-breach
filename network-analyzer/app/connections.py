"""Follows every TCP connection, and counts what tells a slow network from a slow program.

The receiving *computer* answers when a connection opens, and the program there does not even notice. So the time to open is
only the network. The time from a question to the first byte of the answer is the network and the program together.
"""
from dataclasses import dataclass, field

from app.packets import ACK, FIN, RST, SYN, Segment
from app.tls import Handshake

GIVE_UP_SECONDS = 10      # nobody answered the first packet for so long
WAITING_SECONDS = 5       # a question without an answer for so long is "waiting"
FORGET_CLOSED_SECONDS = 5  # late packets still belong to the connection
FORGET_IDLE_SECONDS = 900
FORGET_UNNAMED_SECONDS = 60
MOST_CONNECTIONS = 50_000
MOST_HOLES = 50
TLS_PORT = 443
SERVER_PORTS = {80, TLS_PORT, 5432, 6379, 8000, 8080, 8081}  # for a connection that was open before we started to look


@dataclass
class Counts:
    """What happened since somebody took these numbers."""
    opened: int = 0
    refused: int = 0
    no_answer: int = 0
    reset: int = 0       # broken off by the server, or by a client that still waited for its answer
    segments: int = 0    # with data, or the start or the end of a connection
    resent: int = 0
    missed: int = 0      # they were sent, but our capture did not see them
    bytes_out: int = 0   # from the client to the server
    bytes_in: int = 0
    open_seconds: list[float] = field(default_factory=list)
    answer_seconds: list[float] = field(default_factory=list)
    tls: list[str] = field(default_factory=list)  # how handshakes ended

    def __bool__(self) -> bool:
        return self != Counts()


class _Direction:
    def __init__(self):
        self.next: int | None = None
        self.holes: dict[int, int] = {}  # start: end. What came later than the data after it
        self.finished = False

    def add(self, seq: int, size: int, counts: Counts, is_data: bool) -> bool:
        """False if this was sent before. On a local network nothing overtakes, so late data was lost and sent again."""
        counts.segments += 1
        end = (seq + size) & 0xFFFFFFFF
        if self.next is None or seq == self.next:
            self.next = end
            return True
        if _after(seq, self.next):
            self.skip_to(seq)
            self.next = end
            return True
        if is_data and size == 1 and end == self.next:  # "are you still there?"
            counts.segments -= 1
            return False
        counts.resent += 1
        self._fill(seq, end)
        if _after(end, self.next):  # the old data, and new data behind it
            self.next = end
        return False

    def skip_to(self, seq: int) -> None:
        """What is between was sent, and we did not see it. An empty packet shows this too, by its number."""
        if self.next is not None and _after(seq, self.next):
            if len(self.holes) < MOST_HOLES:
                self.holes[self.next] = seq
            self.next = seq

    def _fill(self, seq: int, end: int) -> None:
        for start, stop in list(self.holes.items()):
            if not _after(seq, start) and not _after(stop, end):
                del self.holes[start]
            elif start == seq and _after(stop, end):
                self.holes[end] = self.holes.pop(start)


def _after(a: int, b: int) -> bool:
    """Sequence numbers start again at 0 after 4 GB, so "larger" is not enough."""
    return a != b and (a - b) & 0xFFFFFFFF < 0x80000000


class Connection:
    def __init__(self, client: tuple[str, int], server: tuple[str, int], at: float):
        self.client, self.server = client, server
        self.first = self.last = at
        self.first_seq: int | None = None  # each new connection starts with another number
        self.counts = Counts()
        self.tls: Handshake | None = None  # only if we see it from its first packet
        self.closed_at: float | None = None
        self._sides = {True: _Direction(), False: _Direction()}  # by "from the client"
        self._asked_to_open: float | None = None
        self._accepted = False
        self._open = True
        self._asked: float | None = None

    def add(self, s: Segment) -> None:
        self.last = s.at
        from_client = s.source == self.client
        side, counts = self._sides[from_client], self.counts
        if s.flags & SYN:
            if from_client and self._asked_to_open is None:
                self._asked_to_open, self._open, self.first_seq = s.at, False, s.seq
                self.tls = Handshake() if self.server[1] == TLS_PORT else None
            elif not from_client:
                self._accepted = True
            if self.tls:
                self.tls.begin(from_client, s.seq + 1 & 0xFFFFFFFF)
        size = s.length + bool(s.flags & SYN) + bool(s.flags & FIN)
        new = side.add(s.seq, size, counts, is_data=not s.flags & (SYN | FIN)) if size and not s.flags & RST else False

        if s.flags & RST:
            self._reset(s.at, from_client)
            return
        if not size:
            side.skip_to(s.seq)
        if not self._open and self._accepted and from_client and s.flags & ACK:
            self._open = True
            counts.opened += 1
            counts.open_seconds.append(s.at - self._asked_to_open)
        if self.tls and s.length and self.tls.outcome is None:  # not a question yet, and not an answer
            self.tls.add(from_client, s.seq, s.data, s.length)
            if self.tls.outcome:
                counts.tls.append(self.tls.outcome)
        elif s.length:
            self._data(s, from_client, new)
        if s.flags & FIN:
            side.finished = True
            if all(d.finished for d in self._sides.values()):
                self._close(s.at)

    def _data(self, s: Segment, from_client: bool, new: bool) -> None:
        counts = self.counts
        if new and from_client:
            counts.bytes_out += s.length
            self._asked = s.at  # the last packet of the question counts, but not its repeat: the user waits since the first
        elif new:
            counts.bytes_in += s.length
        if not from_client and self._asked is not None:
            if not self.tls:  # in an encrypted connection, nobody outside knows if this is the answer
                counts.answer_seconds.append(s.at - self._asked)
            self._asked = None

    def _reset(self, at: float, from_client: bool) -> None:
        if self.closed_at is not None:
            return
        if not self._open and not self._accepted:
            self.counts.refused += 1
        elif not any(d.finished for d in self._sides.values()) and (not from_client or self._asked is not None):
            self.counts.reset += 1  # a client that has its answer may hang up without a goodbye
        self._close(at)

    def _close(self, at: float) -> None:
        self.closed_at, self._asked = at, None
        if self.tls and self.tls.outcome is None and self._open:
            self.tls.closed()
            self.counts.tls.append(self.tls.outcome)
        self.counts.missed += sum(len(d.holes) for d in self._sides.values())

    def tick(self, now: float) -> None:
        if self.closed_at is None and not self._open and not self._accepted and now - self._asked_to_open > GIVE_UP_SECONDS:
            self.counts.no_answer += 1
            self._close(now)

    def is_waiting(self, now: float) -> bool:
        """A question that got no answer yet. Or the first packet, and nobody is there."""
        since = self._asked if self._open else self._asked_to_open
        return self.closed_at is None and since is not None and now - since > WAITING_SECONDS

    def is_over(self, now: float) -> bool:
        return (now - self.closed_at > FORGET_CLOSED_SECONDS if self.closed_at is not None
                else now - self.last > FORGET_IDLE_SECONDS)


class Connections:
    """All connections that one capture sees."""

    def __init__(self):
        self.all: dict[tuple, Connection] = {}
        self._old: list[Connection] = []  # replaced, but their numbers were not taken yet

    def add(self, s: Segment) -> None:
        key = (s.source, s.to) if s.source < s.to else (s.to, s.source)
        found = self.all.get(key)
        starts = s.flags & SYN and not s.flags & ACK
        if found and starts and found.closed_at is not None and s.seq != found.first_seq:  # the same ports for a new connection
            self._old.append(found)
            found = None
        if found is None:
            if s.flags & RST:  # an answer to a connection that is long over
                return
            if len(self.all) >= MOST_CONNECTIONS:
                self._old.append(self.all.pop(next(iter(self.all))))
            found = self.all[key] = Connection(*self._who_is_client(s, bool(starts)), s.at)
        found.add(s)

    @staticmethod
    def _who_is_client(s: Segment, starts: bool) -> tuple[tuple[str, int], tuple[str, int]]:
        if starts:
            return s.source, s.to
        if s.flags & SYN or s.source[1] in SERVER_PORTS and s.to[1] not in SERVER_PORTS:
            return s.to, s.source
        if s.to[1] in SERVER_PORTS and s.source[1] not in SERVER_PORTS or s.to[1] < s.source[1]:
            return s.source, s.to
        return s.to, s.source

    def changed(self, now: float) -> list[Connection]:
        """The connections with new numbers. Whoever takes them sets `counts` back."""
        for c in self.all.values():
            c.tick(now)
        return [c for c in (*self._old, *self.all.values()) if c.counts]

    def forget(self, now: float) -> None:
        """Those that are over. If their numbers were not taken, they wait: perhaps an address gets a name."""
        self._old = [c for c in self._old if c.counts and now - c.last < FORGET_UNNAMED_SECONDS]
        for key, c in list(self.all.items()):
            if c.is_over(now) and (not c.counts or now - c.last > FORGET_UNNAMED_SECONDS):
                del self.all[key]
