"""Reads the packets of every capture, and gives numbers about the connections to Prometheus.

    python -m app.main

A capture is a tcpdump that writes into a pipe. So no packet is ever saved, and this program needs no rights at all: it reads
a file and answers Prometheus.
"""
import logging
import os
import threading
import time
from pathlib import Path

from prometheus_client import start_http_server

from app import packets
from app.connections import Connections, Counts, FORGET_UNNAMED_SECONDS
from app.report import NAMES, Names, Report

logger = logging.getLogger("network-analyzer")
EVERY_SECONDS = 2


class Capture:
    def __init__(self, pipe: Path):
        self.pipe = pipe
        self.point = NAMES.get(pipe.stem, pipe.stem)
        self.connections = Connections()
        self.lock = threading.Lock()
        self.up = False

    def run(self) -> None:
        while True:
            try:
                self.read_once()
            except (OSError, packets.NotPcap) as e:
                logger.warning("%s: %s", self.point, e)
            time.sleep(1)

    def read_once(self) -> None:
        """Until tcpdump stops. Opening the pipe waits for the next one."""
        with open(self.pipe, "rb", buffering=1 << 20) as stream:
            logger.info("%s: packets are coming", self.point)
            self.up = True
            try:
                for segment in packets.read(stream):
                    with self.lock:
                        self.connections.add(segment)
            finally:
                self.up = False
                logger.warning("%s: no more packets", self.point)


def report(capture: Capture, names: Names, to: Report, now: float) -> list[tuple[str, str, str]]:
    """Hand over what is new. Gives the links on which somebody waits for an answer."""
    with capture.lock:
        for c in capture.connections.changed(now):
            if link := to.link(capture.point, c, names, now):
                to.add(capture.point, c, link, now)
            elif now - c.first > FORGET_UNNAMED_SECONDS:  # neither end is ours
                c.counts = Counts()
        capture.connections.forget(now)
        waiting = [c for c in capture.connections.all.values() if c.is_waiting(now)]
        to.up(capture.point, capture.up)
        return [link for c in waiting if (link := to.link(capture.point, c, names, now))]


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    folder = Path(os.getenv("PACKETS", "/packets"))
    captures = [Capture(folder / f"{point}.pcap") for point in os.environ["POINTS"].split()]
    names, metrics = Names(folder), Report()
    start_http_server(8000, registry=metrics.registry)
    for capture in captures:
        threading.Thread(target=capture.run, name=capture.point, daemon=True).start()
    while True:
        names.load()
        now = time.time()
        metrics.waiting([link for capture in captures for link in report(capture, names, metrics, now)])
        time.sleep(EVERY_SECONDS)


if __name__ == "__main__":
    main()
