"""What tells a slow network from a slow program."""
import pytest

from app.connections import Connections, Counts
from app.packets import ACK, FIN, RST, SYN
from tests.wire import CLIENT, SERVER, Talk

CLOSED = 1e6  # long after everything


def counts(*talks: Talk, now=CLOSED) -> Counts:
    """Everything that happened, in one place."""
    connections, total = Connections(), Counts()
    for s in sorted((s for t in talks for s in t.segments()), key=lambda s: s.at):
        connections.add(s)
    for c in connections.changed(now):
        for name, value in vars(c.counts).items():
            setattr(total, name, getattr(total, name) + value)
    return total


def test_a_normal_connection():
    n = counts(Talk().open().ask().answer(after=0.05).ask(after=1).answer(after=0.01).close())
    assert (n.opened, n.refused, n.no_answer, n.reset, n.resent, n.missed) == (1, 0, 0, 0, 0, 0)
    assert n.open_seconds == pytest.approx([0.001], abs=1e-5)
    assert n.answer_seconds == pytest.approx([0.05, 0.01], abs=1e-5)
    assert (n.bytes_out, n.bytes_in) == (32, 34)
    assert n.segments == 8  # the first two, 4 with data, and the last two


def test_slow_code_and_a_slow_network_look_different():
    slow_code = counts(Talk().open(network=0.0002).ask().answer(after=1.2))
    slow_network = counts(Talk().open(network=0.6).ask().answer(after=0.62))
    assert slow_code.open_seconds[0] < 0.001 and slow_code.answer_seconds[0] > 1
    assert slow_network.open_seconds[0] > 0.5


def test_a_packet_that_is_lost_after_us_is_seen_twice():
    n = counts(Talk().open().ask().again(after=0.2).answer(after=0.01))
    assert (n.resent, n.missed) == (1, 0)
    assert n.answer_seconds == pytest.approx([0.21], abs=1e-5)  # the user waited since the first one
    assert n.bytes_out == 16


def test_a_packet_that_is_lost_before_us_comes_late():
    """The answer has three packets. The second one never reached us, so its repeat comes after the third."""
    talk = Talk().open().ask().answer(data=b"a" * 10)
    talk.answer(data=b"b" * 10, after=0, seen=False)
    lost = talk.last
    talk.answer(data=b"c" * 10, after=0)
    talk.last = lost
    n = counts(talk.again(after=0.2))
    assert (n.resent, n.missed) == (1, 0)


def test_an_empty_packet_shows_that_one_is_missing():
    """The answer was lost before us. An empty packet with a higher number comes before its repeat. tshark saw this, and we
    did not: 1 of 172 packets in a comparison."""
    talk = Talk().open().ask().answer(seen=False)
    lost = talk.last
    talk.send(False, ACK)
    talk.last = lost
    n = counts(talk.again(after=0.2).close())
    assert (n.resent, n.missed) == (1, 0)
    assert n.answer_seconds == pytest.approx([0.25], abs=1e-5)


def test_the_start_can_be_lost_too():
    n = counts(Talk().send(True, SYN).again(after=1).send(False, SYN | ACK, after=0.001).send(True, ACK).ask().answer())
    assert (n.resent, n.opened) == (1, 1)
    assert n.open_seconds == pytest.approx([1.001], abs=1e-5)


def test_what_only_the_capture_missed_is_not_a_loss():
    n = counts(Talk().open().ask(data=b"a" * 10).ask(data=b"b" * 10, seen=False).ask(data=b"c" * 10).answer().close())
    assert (n.resent, n.missed) == (0, 1)


def test_a_late_packet_that_fills_a_part_of_the_hole():
    talk = Talk().open().ask(data=b"a" * 10, seen=False)
    first = talk.last
    talk.ask(data=b"b" * 10, seen=False).ask(data=b"c" * 10)
    talk.last = first
    n = counts(talk.again().answer().close())
    assert (n.resent, n.missed) == (1, 1)  # the second one never came


def test_a_wrong_port_is_refused():
    n = counts(*(Talk(client=(CLIENT[0], 41000 + i)).send(True, SYN).send(False, RST | ACK, after=0.0001) for i in range(3)))
    assert (n.refused, n.opened, n.reset, n.open_seconds) == (3, 0, 0, [])


def test_a_refusal_that_was_lost_is_one_connection():
    """The client did not get the answer and asks again, with the same first number. A new connection has another one."""
    n = counts(Talk().send(True, SYN).send(False, RST | ACK).again_first(after=1.0).send(False, RST | ACK))
    assert (n.refused, n.resent) == (1, 1)


def test_nobody_is_there():
    talk = Talk().send(True, SYN).again(after=1).again(after=2)
    assert counts(talk, now=talk.at + 1).no_answer == 0
    assert counts(talk).no_answer == 1


def test_a_connection_that_is_broken_off():
    assert counts(Talk().open().ask().send(False, RST, after=0.1)).reset == 1


def test_a_user_who_hangs_up_after_the_answer_breaks_nothing():
    """Browsers and scripts do that. It was 1 of 36 visits over HTTPS on the healthy system."""
    assert counts(Talk().open().ask().answer().send(True, RST)).reset == 0
    assert counts(Talk().open().ask().send(True, RST, after=5)).reset == 1    # it waited, and gave up
    assert counts(Talk().open().ask().answer().send(False, RST)).reset == 1   # the server never should


def test_an_encrypted_answer_is_not_measured():
    """In TLS 1.3 the server sends something for later (tickets) at once. That looked like an answer after 0.2 ms."""
    talk = Talk(server=("172.22.0.12", 443)).open()
    finished = b"\x17\x03\x03\x00\x35" + bytes(53)
    n = counts(talk.send(True, data=finished).ask().answer(after=0.0002).answer(after=0.5))
    assert n.tls == ["done"] and n.answer_seconds == []
    assert counts(Talk().open().ask().answer(after=0.5)).answer_seconds == [pytest.approx(0.5)]


def test_a_reset_after_the_goodbye_is_harmless():
    """Many programs close like this, when they do not want to read the rest."""
    assert counts(Talk().open().ask().answer().send(False, FIN | ACK).send(True, RST)).reset == 0


def test_a_late_reset_of_an_old_connection_is_not_a_new_one():
    assert not counts(Talk().send(True, RST))


def test_are_you_still_there_is_not_a_resend():
    talk = Talk().open().ask().answer()
    talk.seq[True] -= 1
    talk.send(True, ACK, after=60).send(False, ACK)
    talk.seq[True] += 1
    n = counts(talk.ask().answer())
    assert n.resent == 0


def test_the_sequence_numbers_start_again_at_zero():
    n = counts(Talk(start=2**32 - 20).open().ask(data=b"x" * 16).ask(data=b"y" * 16).answer().close())
    assert (n.resent, n.missed, n.bytes_out) == (0, 0, 32)


def test_the_same_ports_again_are_a_new_connection():
    first = Talk().open().ask().answer().close()
    second = Talk(at=first.at + 0.5, start=77_000).open().ask().answer().close()
    n = counts(first, second)
    assert (n.opened, n.resent, n.missed) == (2, 0, 0)


@pytest.mark.parametrize("skip", [3, 4])
def test_a_connection_that_was_open_before_we_looked(skip):
    """The client is found by the port. And nothing is said about the opening, because we did not see it."""
    talk = Talk().open().ask().answer().ask().answer(after=0.03)
    talk.frames = talk.frames[skip:]
    n = counts(talk)
    assert n.answer_seconds[-1] == pytest.approx(0.03, abs=1e-5)
    assert (n.opened, n.refused, n.no_answer, n.resent) == (0, 0, 0, 0)


def test_who_waits_for_an_answer():
    connections, talk = Connections(), Talk().open().ask()
    for s in talk.segments():
        connections.add(s)
    c, = connections.all.values()
    assert [c.is_waiting(talk.at + t) for t in (1, 6)] == [False, True]
    for s in talk.answer(after=8).segments()[-1:]:
        connections.add(s)
    assert not c.is_waiting(talk.at + 60)


def test_old_connections_are_forgotten_but_not_their_numbers():
    connections, talk = Connections(), Talk().open().ask().answer().close()
    for s in talk.segments():
        connections.add(s)
    connections.forget(talk.at + 10)
    c, = connections.changed(talk.at + 10)
    assert c.counts.opened == 1
    c.counts = Counts()
    connections.forget(talk.at + 10)
    assert not connections.all
