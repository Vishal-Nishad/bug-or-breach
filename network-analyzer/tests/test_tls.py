"""Real greetings, made by OpenSSL: the client and the server talk through memory, and we listen."""
import datetime
import ssl
import subprocess

import pytest

from app.connections import Connections
from app.packets import FIN
from app.tls import server_name
from tests.wire import CLIENT, SERVER, Talk

HTTPS = (SERVER[0], 443)


@pytest.fixture(scope="session")
def certificates(tmp_path_factory):
    """A good certificate and one that ended years ago."""
    folder = tmp_path_factory.mktemp("certificates")
    for name, dates in (("good", ["-days", "2"]), ("old", ["-not_before", "20200101000000Z", "-not_after", "20200102000000Z"])):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                        "-subj", "/CN=booking.test", "-addext", "subjectAltName=DNS:booking.test",
                        "-keyout", folder / f"{name}.key", "-out", folder / f"{name}.crt", *dates], check=True, capture_output=True)
    return folder


def handshake(certificates, certificate="good", trusted=None, version=ssl.TLSVersion.TLSv1_3, name="booking.test", size=1400) -> Talk:
    """Every message goes in packets of this size."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(certificates / f"{certificate}.crt", certificates / f"{certificate}.key")
    client = ssl.create_default_context(cafile=certificates / f"{trusted or certificate}.crt")
    client.maximum_version = version
    ends = {}
    for is_client, context in ((True, client), (False, server)):
        came, goes = ssl.MemoryBIO(), ssl.MemoryBIO()
        ends[is_client] = came, goes, context.wrap_bio(came, goes, server_side=not is_client, server_hostname=name if is_client else None)
    talk = Talk(server=HTTPS).open()
    done, gave_up = set(), False
    for _ in range(6):
        for is_client in (True, False):
            came, goes, tls = ends[is_client]
            if is_client not in done and not gave_up:
                try:
                    tls.do_handshake()
                    done.add(is_client)
                except ssl.SSLWantReadError:
                    pass
                except ssl.SSLError:
                    gave_up = True
            data = goes.read()
            for i in range(0, len(data), size):
                talk.send(is_client, data=data[i:i + size], after=0.001)
            ends[not is_client][0].write(data)
    return talk


def outcome(talk: Talk) -> tuple:
    connections = Connections()
    for s in talk.segments():
        connections.add(s)
    c, = connections.all.values()
    return c.tls.name, c.counts.tls


VERSIONS = [ssl.TLSVersion.TLSv1_3, ssl.TLSVersion.TLSv1_2]


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("size", [1400, 100, 7])  # in one packet, or split over many
def test_a_good_handshake(certificates, version, size):
    assert outcome(handshake(certificates, version=version, size=size)) == ("booking.test", ["done"])


@pytest.mark.parametrize("version", VERSIONS)
def test_an_expired_certificate(certificates, version):
    assert outcome(handshake(certificates, "old", version=version)) == ("booking.test", ["certificate_expired"])


@pytest.mark.parametrize("length, ended", [(19, "refused_by_client"), (53, "done"), (69, "done")])
def test_a_client_that_encrypts_its_refusal(certificates, length, ended):
    """Only the length shows what it is."""
    talk = handshake(certificates)
    hello = next(i for i, (_, f) in enumerate(talk.frames) if f[60:61] == b"\x16" and i > 4)  # the answer of the server
    talk.frames = talk.frames[:hello]
    talk.seq[True] = 5001 + sum(len(f) - 60 for _, f in talk.frames[3:])
    assert outcome(talk.send(True, data=b"\x17\x03\x03" + length.to_bytes(2) + bytes(length)))[1] == [ended]


def test_a_certificate_from_somebody_else(certificates):
    assert outcome(handshake(certificates, "good", trusted="old", version=ssl.TLSVersion.TLSv1_2))[1] == ["unknown_ca"]


def test_a_client_that_leaves_in_the_middle(certificates):
    talk = handshake(certificates)
    talk.frames = talk.frames[:5]  # this greeting is so long that it needs two packets
    assert outcome(talk.send(True, FIN).send(False, FIN)) == ("booking.test", ["closed"])


def test_the_greeting_can_arrive_in_a_wrong_order(certificates):
    talk = handshake(certificates, size=100)
    talk.frames[3], talk.frames[4] = (talk.frames[3][0], talk.frames[4][1]), (talk.frames[4][0], talk.frames[3][1])
    assert outcome(talk) == ("booking.test", ["done"])


def test_an_encrypted_connection_has_no_answer_time_but_can_wait(certificates):
    talk = handshake(certificates)
    connections = Connections()
    for s in talk.ask().segments():
        connections.add(s)
    c, = connections.all.values()
    assert c.counts.answer_seconds == [] and c.is_waiting(talk.at + 6)
    for s in talk.answer(after=0.3).segments()[-1:]:
        connections.add(s)
    assert c.counts.answer_seconds == [] and not c.is_waiting(talk.at + 6)


def test_a_greeting_without_a_name(certificates):
    name, ended = outcome(handshake(certificates, name="10.0.0.1"))
    assert not name and ended == ["bad_certificate"]


@pytest.mark.parametrize("hello", [b"", b"\x01", b"\x01\x00\x00\x05abcde", b"\x02\x00\x00\x00", b"\x01\x00\x00\x30" + b"\xff" * 48])
def test_nonsense_is_not_a_name(hello):
    assert not server_name(hello)
