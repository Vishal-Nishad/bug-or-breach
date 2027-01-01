"""The names of the links, and what Prometheus gets."""
import os
import threading
import time

import pytest

from app import packets
from app.connections import Connections
from app.main import Capture, report
from app.packets import ACK, RST, SYN
from app.report import MOST_DESTINATIONS, SHOW_ZERO, Names, Report
from tests.wire import Talk, pcap

V2, POSTGRES, NGINX = "172.22.0.12", "172.22.0.5", "172.22.0.16"


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "app-v2.names").write_text(f"{V2} app-v2\n{POSTGRES} postgres\n")
    (tmp_path / "nginx.names").write_text(f"{NGINX} nginx\n172.28.0.4 nginx\n{V2} app-v2\n")
    return tmp_path


@pytest.fixture
def seen(folder):
    """What Prometheus sees after these connections, `seconds` after the last packet."""
    names, metrics = Names(folder), Report()
    captures = {}

    def run(point: str, *talks: Talk, seconds=20.0, later=SHOW_ZERO):
        capture = captures.setdefault(point, Capture(folder / f"{point}.pcap"))
        for talk in talks:
            for s in talk.segments():
                capture.connections.add(s)
        names.load()
        now = max(t.at for t in talks) + seconds
        for at in (now, now + later) if later else (now,):
            metrics.waiting(report(capture, names, metrics, at))

        def value(name: str, link: str = "", **labels) -> float | None:
            if link:
                labels.update(zip(("from", "to", "port"), link.split()))
            return metrics.registry.get_sample_value(f"network_{name}", labels)
        return value
    return run


def test_nginx_to_v2_and_users_to_nginx(seen):
    value = seen("nginx", Talk(client=(NGINX, 5000), server=(V2, 8000)).open().ask().answer(after=0.03),
                 Talk(client=("172.22.0.99", 5000), server=(NGINX, 8080)).open().ask().answer(after=0.04))
    assert value("connections_opened_total", "nginx booking-v2 8000") == 1
    assert value("connections_opened_total", "users nginx 8080") == 1
    assert value("answer_seconds_count", "users nginx 8080") == 1
    assert value("answer_seconds_sum", "nginx booking-v2 8000") == pytest.approx(0.03, abs=1e-4)


def test_the_counters_are_zero_before_the_first_problem(seen):
    """Otherwise Prometheus cannot see that the first one is an increase."""
    value = seen("app-v2", Talk(client=(V2, 5000), server=(POSTGRES, 5432)).open())
    link = "booking-v2 postgres 5432"
    assert value("segments_resent_total", link) == value("connections_reset_total", link) == 0
    assert value("connections_failed_total", link, why="refused") == value("connections_failed_total", link, why="no_answer") == 0


def test_a_wrong_port_keeps_its_number(seen):
    value = seen("app-v2", Talk(client=(V2, 5000), server=(POSTGRES, 5433)).send(True, SYN).send(False, RST | ACK))
    assert value("connections_failed_total", "booking-v2 postgres 5433", why="refused") == 1


def test_our_server_sends_data_to_an_unknown_address(seen):
    value = seen("app-v2", Talk(client=(V2, 5000), server=("203.0.113.9", 9000)).open().ask(b"x" * 5000))
    assert value("unknown_destination_sent_bytes_total", **{"from": "booking-v2"}, address="203.0.113.9:9000", server_name="") == 5000
    assert value("sent_bytes_total", "booking-v2 unknown 9000") == 5000


def test_a_new_container_is_not_called_unknown(seen, folder):
    """Its address is not in the file for some seconds. It must not look like an attack."""
    talk = Talk(client=(V2, 5000), server=("172.22.0.77", 6379)).open().ask(b"x" * 10).answer().close()
    value = seen("app-v2", talk, seconds=1, later=0)
    assert value("segments_total", "booking-v2 unknown 6379") is None
    (folder / "app-v2.names").write_text(f"{V2} app-v2\n172.22.0.77 redis\n")
    value = seen("app-v2", Talk(client=(V2, 5001), server=("172.22.0.77", 6379), at=talk.at + 6).open(), seconds=1)
    assert value("connections_opened_total", "booking-v2 redis 6379") == 2
    assert value("segments_total", "booking-v2 unknown 6379") is None


def test_our_own_address_must_be_known_first(seen, folder):
    """Otherwise the app would look like one of its users."""
    (folder / "app-v2.names").write_text("")
    (folder / "nginx.names").write_text("")
    talk = Talk(client=(V2, 5000), server=(POSTGRES, 5432)).open()
    value = seen("app-v2", talk)
    assert value("connections_opened_total", "users booking-v2 5432") is None
    assert value("connections_opened_total", "booking-v2 unknown 5432") is None


def test_prometheus_sees_a_zero_before_the_first_number(seen):
    """It counts only changes. So 5 MB that were sent at once would never be seen."""
    talk = Talk(client=(V2, 5000), server=("203.0.113.9", 9000)).open().ask(b"x" * 1000).close()
    where = {"from": "booking-v2", "address": "203.0.113.9:9000", "server_name": ""}
    first = seen("app-v2", talk, later=0)
    assert first("unknown_destination_sent_bytes_total", **where) == 0
    assert first("connections_opened_total", "booking-v2 unknown 9000") == 0
    more = Talk(client=(V2, 5001), server=("203.0.113.9", 9000), at=talk.at + SHOW_ZERO).open().ask(b"y" * 10)
    assert seen("app-v2", more)("unknown_destination_sent_bytes_total", **where) == 1010


def test_an_attacker_cannot_make_endless_metrics(seen):
    talks = [Talk(client=(V2, 5000 + i), server=(f"203.0.113.{i}", 9000)).open().ask(b"x") for i in range(40)]
    value = seen("app-v2", *talks)
    assert value("unknown_destination_sent_bytes_total", **{"from": "booking-v2"}, address="others", server_name="") == 40 - MOST_DESTINATIONS


def test_who_waits_goes_back_to_zero(seen):
    talk = Talk(client=(V2, 5000), server=(POSTGRES, 5432)).open().ask()
    link = "booking-v2 postgres 5432"
    assert seen("app-v2", talk)("questions_waiting", link) == 1
    late = Talk(client=(V2, 5000), server=(POSTGRES, 5432))
    late.at, late.seq = talk.at + 60, talk.seq
    assert seen("app-v2", late.answer())("questions_waiting", link) == 0


def test_the_numbers_are_taken_only_once(seen):
    talk = Talk(client=(V2, 5000), server=(POSTGRES, 5432)).open()
    seen("app-v2", talk)
    more = Talk(client=(V2, 5001), server=(POSTGRES, 5432), at=talk.at + 1).open()
    assert seen("app-v2", more)("connections_opened_total", "booking-v2 postgres 5432") == 2


def test_a_capture_that_stops_and_starts_again(tmp_path):
    """tcpdump can be restarted. The analyzer waits for it, and says when nobody gives it packets."""
    pipe = tmp_path / "nginx.pcap"
    os.mkfifo(pipe)
    capture = Capture(pipe)
    threading.Thread(target=capture.run, daemon=True).start()

    def wait_for(what):
        end = time.monotonic() + 5
        while not what() and time.monotonic() < end:
            time.sleep(0.01)
        assert what()

    for i in range(1, 3):
        with open(pipe, "wb") as tcpdump:
            tcpdump.write(pcap(*Talk(client=(NGINX, 5000 + i), server=(V2, 8000)).open().frames).getvalue())
            tcpdump.flush()
            wait_for(lambda: len(capture.connections.all) == i and capture.up)
        wait_for(lambda: not capture.up)


def test_it_is_fast_enough():
    """A rush has about 3,000 packets a second in each capture."""
    talk = Talk().open()
    for _ in range(5000):
        talk.ask().answer(after=0.0001)
    stream, connections, start = pcap(*talk.frames), Connections(), time.perf_counter()
    for s in packets.read(stream):
        connections.add(s)
    assert len(talk.frames) / (time.perf_counter() - start) > 15_000
