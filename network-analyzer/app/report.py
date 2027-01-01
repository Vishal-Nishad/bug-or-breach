"""Gives the numbers of all connections to Prometheus, by link: who talks to whom.

An address is only useful with a name. The capture writes down the names of the services that a computer should talk to.
An address without a name is a user, if they came to us. If one of our own servers went there, it is an unknown destination.
"""
from collections import Counter as TallyOfLinks
from collections.abc import Iterable
from pathlib import Path

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from app.connections import Connection, Counts

NAMES = {"app": "booking-v1", "app-v2": "booking-v2"}  # the names that the agent knows. The others stay as they are
USERS, UNKNOWN = "users", "unknown"
WAIT_FOR_A_NAME = 15     # a new container has its address some seconds before we know its name
SHOW_ZERO = 20           # Prometheus reads every 15 seconds
MOST_DESTINATIONS = 20   # an attacker could contact thousands, and each would be a new metric
SECONDS = (.0002, .0005, .001, .002, .005, .01, .02, .05, .1, .2, .5, 1, 2, 5, 10, 30)
LINK = ["from", "to", "port"]


class Names:
    """What the captures wrote down. An old name stays valid until another service gets the address."""

    def __init__(self, folder: Path):
        self._folder, self._names = folder, {}

    def load(self) -> None:
        for file in self._folder.glob("*.names"):
            for line in file.read_text().splitlines():
                address, _, name = line.partition(" ")
                self._names[address] = NAMES.get(name.split()[0], name.split()[0]) if name.strip() else None

    def __getitem__(self, address: str) -> str | None:
        return self._names.get(address)


class Report:
    def __init__(self, registry: CollectorRegistry | None = None):
        registry = registry or CollectorRegistry()
        count = lambda name, text, labels=(): Counter(f"network_{name}", text, [*LINK, *labels], registry=registry)
        self.registry = registry
        self._opened = count("connections_opened", "Connections that opened")
        self._failed = count("connections_failed", "Connections that did not open", ["why"])
        self._reset = count("connections_reset", "Connections that were broken off")
        self._segments = count("segments", "Packets with data")
        self._resent = count("segments_resent", "Packets that were sent again, because they were lost or came too late")
        self._bytes = count("sent_bytes", "Data from the one who opened the connection to the other")
        self._tls = count("tls_handshakes", "Encrypted connections, by how the start ended", ["outcome"])
        self._open_time = Histogram("network_open_seconds", "Time to open a connection. No program is involved", LINK,
                                    buckets=SECONDS, registry=registry)
        self._answer_time = Histogram("network_answer_seconds", "Time from a question to the first byte of the answer", LINK,
                                      buckets=SECONDS, registry=registry)
        self._waiting = Gauge("network_questions_waiting", "Questions without an answer for more than 5 seconds", LINK,
                              registry=registry)
        self._destination = Counter("network_unknown_destination_sent_bytes",
                                    "Data that one of our servers sent to an address without a name",
                                    ["from", "address", "server_name"], registry=registry)
        self._missed = Counter("network_capture_missed", "Packets that were sent, and the capture did not see them",
                               ["point"], registry=registry)
        self._up = Gauge("network_capture_up", "1 while this capture gives us packets", ["point"], registry=registry)
        self._destinations: dict[tuple[str, str, str], float] = {}
        self._links: dict[tuple[str, str, str], float] = {}  # when we saw each one first

    def link(self, point: str, c: Connection, names: Names, now: float) -> tuple[str, str, str] | None:
        """None if an address has no name yet, and could still get one."""
        client, server, port = names[c.client[0]], names[c.server[0]], str(c.server[1])
        if server == point:
            return client or USERS, point, port
        if client == point and (server or now - c.first > WAIT_FOR_A_NAME):
            return point, server or UNKNOWN, port
        return None

    def add(self, point: str, c: Connection, link: tuple[str, str, str], now: float) -> None:
        """What is new on this connection. A new link shows only zeros for some seconds, and its numbers wait. Prometheus sees
        only changes: if the first number that it reads is 5 MB, it does not know that these were sent just now."""
        where = self._destination_of(link, c)
        shown = [self._links.setdefault(link, now)] + ([self._destinations.setdefault(where, now)] if where else [])
        ready = now - max(shown) >= SHOW_ZERO
        n = c.counts if ready else Counts()
        if ready:
            c.counts = Counts()
        for metric, value in ((self._opened, n.opened), (self._reset, n.reset), (self._segments, n.segments),
                              (self._resent, n.resent), (self._bytes, n.bytes_out)):
            metric.labels(*link).inc(value)
        for why, value in (("refused", n.refused), ("no_answer", n.no_answer)):
            self._failed.labels(*link, why).inc(value)
        for metric, values in ((self._open_time, n.open_seconds), (self._answer_time, n.answer_seconds)):
            series = metric.labels(*link)
            for value in values:
                series.observe(max(0, value))
        for outcome in ("done", "closed", *c.counts.tls) if c.tls else ():
            self._tls.labels(*link, outcome).inc(0)
        for outcome in n.tls:
            self._tls.labels(*link, outcome).inc()
        self._missed.labels(point).inc(n.missed)
        if where:
            self._destination.labels(*where).inc(n.bytes_out)

    def _destination_of(self, link: tuple[str, str, str], c: Connection) -> tuple[str, str, str] | None:
        if link[1] != UNKNOWN:
            return None
        where = link[0], f"{c.server[0]}:{c.server[1]}", (c.tls.name if c.tls else "") or ""
        if where not in self._destinations and len(self._destinations) >= MOST_DESTINATIONS:
            return link[0], "others", ""
        return where

    def waiting(self, links: Iterable[tuple[str, str, str]]) -> None:
        now = TallyOfLinks(links)
        for link in self._links:
            self._waiting.labels(*link).set(now[link])

    def up(self, point: str, value: bool) -> None:
        self._up.labels(point).set(value)
