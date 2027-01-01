"""Compares our numbers with those of tshark, packet by packet, on real connections that lose packets. The number of
connections is compared with the truth, because tshark counts one twice when its refusal got lost.

    docker compose run --rm --build network-analyzer-check

It runs in a container of its own and uses only the loopback network there. Nothing else can lose packets.
"""
import random
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from app import packets
from app.connections import Connections

FILE, KEY, CERTIFICATE = "/tmp/check.pcap", "/tmp/key.pem", "/tmp/certificate.pem"
PLAIN, TLS, CLOSED, RUDE = 8000, 443, 8001, 8002  # nobody listens on 8001, and the server on 8002 breaks off
CONNECTIONS, LOSS = 120, 0.04


def port_of(i: int) -> int:
    return random.Random(i).choices((PLAIN, TLS, CLOSED, RUDE), (6, 3, 1, 1))[0]


def run(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


class Answer(socketserver.BaseRequestHandler):
    """Gets a number of bytes as a line, and sends as many."""
    def handle(self):
        with self.request.makefile("rb") as questions:
            for line in questions:
                self.request.sendall(b"x" * int(line))


class Rude(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.recv(10)
        self.request.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")  # close with a reset


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address, daemon_threads, request_queue_size = True, True, 256

    def finish_request(self, request, address):
        if self.server_address[1] == TLS:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(CERTIFICATE, KEY)
            request = context.wrap_socket(request, server_side=True)
        super().finish_request(request, address)

    def handle_error(self, request, address):
        pass  # a client that refuses the certificate, on purpose


def talk(i: int) -> None:
    port = port_of(i)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=10) as connection:
            if port == TLS:
                trusts = i % 3 > 0
                context = ssl.create_default_context(cafile=CERTIFICATE if trusts else None)
                connection = context.wrap_socket(connection, server_hostname="booking.test")
            for size in random.Random(i).choices((10, 2_000, 60_000), k=4):
                connection.sendall(b"%d\n" % size)
                while size > 0 and (part := connection.recv(65536)):
                    size -= len(part)
                if size > 0:
                    return
    except OSError:
        pass


def capture() -> None:
    run("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
        "-subj", "/CN=booking.test", "-addext", "subjectAltName=DNS:booking.test", "-keyout", KEY, "-out", CERTIFICATE)
    run("ip", "link", "set", "lo", "mtu", "1500")
    for port, kind in ((PLAIN, Answer), (TLS, Answer), (RUDE, Rude)):
        threading.Thread(target=Server(("127.0.0.1", port), kind).serve_forever, daemon=True).start()
    # INPUT drops a packet after tcpdump has seen it, and OUTPUT before
    for chain in ("INPUT", "OUTPUT"):
        run("iptables", "-A", chain, "-p", "tcp", "-m", "statistic", "--mode", "random", "--probability", str(LOSS), "-j", "DROP")
    tcpdump = subprocess.Popen(["tcpdump", "-Z", "root", "-i", "lo", "-U", "-B", "8192", "-w", FILE, "tcp"], stderr=subprocess.PIPE, text=True)
    print(tcpdump.stderr.readline().strip())
    time.sleep(0.5)
    users = [threading.Thread(target=talk, args=(i,), daemon=True) for i in range(CONNECTIONS)]
    for user in users:
        user.start()
        time.sleep(0.02)
    end = time.monotonic() + 30
    for user in users:
        user.join(max(0, end - time.monotonic()))
    time.sleep(1)
    tcpdump.terminate()
    print("tcpdump:", ", ".join(line.strip() for line in tcpdump.communicate()[1].splitlines() if "packets" in line))


def tshark(*fields: str, only: str = "") -> list[list[str]]:
    text = run("tshark", "-r", FILE, "-T", "fields", *(["-Y", only] if only else []), *(x for f in fields for x in ("-e", f)))
    return [line.split("\t") for line in text.splitlines()]


def compare() -> bool:
    connections, resent, seen, totals = Connections(), {}, set(), Counter()
    with open(FILE, "rb") as stream:
        for number, segment in enumerate(packets.read(stream), 1):
            before = {id(c): c.counts.resent for c in connections.all.values()}
            connections.add(segment)
            for c in connections.all.values():
                if c.counts.resent > before.get(id(c), 0):
                    resent[number] = segment
    found = connections.changed(segment.at)
    names = Counter(c.tls.name for c in found if c.tls)
    outcomes = Counter(o for c in found for o in c.counts.tls)
    theirs = {int(n) for n, in tshark("frame.number", only="tcp.analysis.retransmission || tcp.analysis.out_of_order"
                                   " || tcp.analysis.reused_ports")}  # nobody uses a port twice here, so this is a repeat too
    frames = tshark("frame.number")
    truth = {"connections": (len(found), CONNECTIONS),
             "refused": (sum(c.counts.refused for c in found), sum(port_of(i) == CLOSED for i in range(CONNECTIONS)))}
    results = {
        "packets": (number, len(frames)),
        "packets sent again": (len(resent), len(theirs)),
        "of these, the same ones": (len(resent.keys() & theirs), len(theirs)),
        "names in greetings": (names["booking.test"],
                               len({n for n, in tshark("tcp.stream", only='tls.handshake.extensions_server_name == "booking.test"')})),
        "certificates refused": (outcomes["unknown_ca"],
                                 len({n for n, in tshark("tcp.stream", only="tls.alert_message.desc == 48")})),
    }
    for right, numbers in (("truth", truth), ("tshark", results)):
        for what, (ours, their) in numbers.items():
            print(f"{what:26} ours {ours:6}   {right:6} {their:6}   {'ok' if ours == their else 'DIFFERENT'}")
    for n in sorted(resent.keys() ^ theirs)[:8]:
        print("only", "ours" if n in resent else "tshark", *tshark(
            "frame.number", "tcp.stream", "tcp.srcport", "tcp.seq", "tcp.len", "tcp.flags.str", "_ws.col.info", only=f"frame.number == {n}")[0])
    return all(ours == their for ours, their in (*truth.values(), *results.values()))


if __name__ == "__main__":
    random.seed(1)
    if not Path(FILE).exists():
        capture()
    sys.exit(not compare())
