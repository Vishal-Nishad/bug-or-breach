"""The relay with a real database and fake brokers. Nothing may get lost, whatever fails."""
import json
import subprocess
import sys
import threading

import pytest
from sqlalchemy import func, select, text

from app import relay
from app.database.database import Base, SessionLocal, engine
from app.models.models import OutboxMessage
from app.outbox import BOOKINGS, EMAILS, LOGINS


@pytest.fixture
def db():
    """Committed data, because the relay has its own connections."""
    Base.metadata.create_all(bind=engine)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(OutboxMessage.__table__.delete())
        yield connection
        connection.execute(OutboxMessage.__table__.delete())


def save(*numbers, destination=EMAILS):
    with SessionLocal() as session:
        for n in numbers:
            session.add(OutboxMessage(destination=destination, key="7", body={"n": n}))
            session.flush()
        session.commit()


def left(db, destination=EMAILS):
    return [body["n"] for body in db.scalars(select(OutboxMessage.body).where(OutboxMessage.destination == destination)
                                             .order_by(OutboxMessage.position))]


def broker(got, fails_at=None):
    """A broker that takes messages until it comes to the one that fails."""
    def send(messages):
        for m in messages:
            if m.body["n"] == fails_at:
                raise ConnectionError("the broker is down")
            got.append(m.body["n"])
            yield m.position
    return send


def test_messages_are_sent_in_order_and_then_deleted(db):
    save(1, 2, 3)
    got = []
    assert relay.send_batch(db, EMAILS, broker(got)) == 3
    assert got == [1, 2, 3] and left(db) == []


def test_a_message_that_was_not_taken_stays(db):
    save(1, 2, 3)
    got = []
    with pytest.raises(ConnectionError):
        relay.send_batch(db, EMAILS, broker(got, fails_at=2))
    assert left(db) == [2, 3]  # 1 arrived, so it is not sent again
    assert relay.send_batch(db, EMAILS, broker(got)) == 2
    assert got == [1, 2, 3]


def test_a_relay_that_stops_after_sending_sends_it_again_with_the_same_id(db):
    save(1)
    ids = []

    def stops_before_the_answer(messages):
        ids.append(messages[0].id)
        raise SystemExit
        yield

    with pytest.raises(SystemExit):
        relay.send_batch(db, EMAILS, stops_before_the_answer)
    relay.send_batch(db, EMAILS, lambda messages: (ids.append(m.id) or m.position for m in messages))
    assert len(ids) == 2 and ids[0] == ids[1]


def test_one_broken_broker_does_not_stop_the_other(db):
    save(1, destination=EMAILS)
    save(2, destination=BOOKINGS)
    got = []
    with pytest.raises(ConnectionError):
        relay.send_batch(db, EMAILS, broker(got, fails_at=1))
    assert relay.send_batch(db, BOOKINGS, broker(got)) == 1
    assert got == [2] and left(db) == [1] and left(db, BOOKINGS) == []


def test_no_transaction_is_open_while_the_broker_is_asked(db):
    """An open transaction would keep old rows alive, and look like the cause of a slow database."""
    save(1)
    pid, open_since = db.scalar(select(func.pg_backend_pid())), []

    def look(messages):
        with engine.connect() as other:
            open_since.append(other.scalar(text("SELECT xact_start FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid}))
        yield messages[0].position

    relay.send_batch(db, EMAILS, look)
    assert open_since == [None]


def test_monitoring_sees_what_waits(db):
    def waiting(name):
        return relay.registry.get_sample_value(name, {"destination": EMAILS})

    save(1, 2)
    db.execute(text("UPDATE outbox SET created_at = now() - interval '5 minutes'"))
    with pytest.raises(ConnectionError):
        relay.send_batch(db, EMAILS, broker([], fails_at=1))
    assert waiting("booking_outbox_waiting") == 2 and 300 <= waiting("booking_outbox_oldest_seconds") < 310
    relay.send_batch(db, EMAILS, broker([]))
    relay.send_batch(db, EMAILS, broker([]))
    assert waiting("booking_outbox_waiting") == 0 == waiting("booking_outbox_oldest_seconds")


@pytest.mark.parametrize("program", ["app.worker", "app.relay"])
def test_the_background_programs_do_not_load_the_web_app(program):
    """The web app connects to the database when it is loaded. The email worker has no login for it, so every start of the
    worker was a failed login in the log of Postgres."""
    check = f"import sys, {program}; sys.exit('app.main' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", check]).returncode == 0


def test_the_relay_does_not_look_like_a_version_of_the_app():
    """It loads code of the app, and with it the app's own metrics. So the controller announced that "unknown" had started."""
    assert {m.name for m in relay.registry.collect()} == {"booking_outbox_waiting", "booking_outbox_oldest_seconds"}


@pytest.fixture
def run_for_a_while(monkeypatch):
    """The loop itself, with a broker that is down at the first try. Gives (messages that arrived, how long it slept)."""
    class Enough(BaseException):
        pass

    def run(when_locked=lambda: None):
        got, slept, broken = [], [], [True]

        def sleep(seconds):
            slept.append(seconds)
            if len(slept) > 6:
                raise Enough
            if seconds == 5:
                when_locked()

        def send(messages):
            if broken and broken.pop():
                raise ConnectionError("the broker is down")
            yield from broker(got)(messages)

        monkeypatch.setattr(relay.time, "sleep", sleep)
        with pytest.raises(Enough):
            relay.run(EMAILS, send)
        return got, slept
    return run


def test_a_second_relay_waits_and_then_goes_on(db, run_for_a_while):
    """It takes the lock when the first relay ends, survives a broken broker, and sends what came in the meantime."""
    db.execute(select(func.pg_advisory_lock(func.hashtext(f"outbox {EMAILS}"))))
    save(1, 2)
    got, slept = run_for_a_while(when_locked=lambda: db.execute(text("SELECT pg_advisory_unlock_all()")))
    assert slept[:2] == [5, 2]  # waited for the lock, and after the error a little longer than usual
    assert got == [1, 2] and left(db) == []


def test_a_relay_that_failed_does_not_wait_for_its_own_lock(db, run_for_a_while):
    """Its connection went back to the pool with the lock. If the next try got another connection, it waited for itself, for
    ever. With RabbitMQ and Kafka down at the same time, the two threads could swap their connections like this."""
    with engine.connect(), engine.connect():
        pass  # now the pool has other connections that come first
    save(1)
    got, slept = run_for_a_while()
    assert got == [1] and 5 not in slept


class FakeKafka:
    """Answers later, like the real one, and refuses the messages in `refuses`."""
    def __init__(self, refuses=()):
        self.refuses, self.asked, self.got = refuses, [], []

    def produce(self, topic, key, value, headers, on_delivery):
        self.asked.append((topic, key, json.loads(value), headers, on_delivery))

    def flush(self, timeout):
        for topic, key, body, headers, answer in self.asked:
            refused = body["n"] in self.refuses
            if not refused:
                self.got.append((topic, key, body["n"], headers["content-type"].split(";")[0]))
            answer("timed out" if refused else None, None)
        self.asked = []


def test_kafka_gets_the_topic_the_key_and_the_type(db):
    save(1, 2, destination=BOOKINGS)
    kafka = FakeKafka()
    relay.send_batch(db, BOOKINGS, relay.to_kafka(kafka))
    assert kafka.got == [("bookings.events", "7", n, "application/cloudevents+json") for n in (1, 2)]
    assert left(db, BOOKINGS) == []


def test_what_kafka_refused_is_sent_again_with_everything_after_it(db):
    """Otherwise "changed" could arrive before "created"."""
    save(1, 2, 3, destination=BOOKINGS)
    with pytest.raises(ConnectionError):
        relay.send_batch(db, BOOKINGS, relay.to_kafka(FakeKafka(refuses=[2])))
    assert left(db, BOOKINGS) == [2, 3]


def test_a_job_for_rabbitmq_has_the_id_of_the_message(db, sent_tasks):
    save(1)
    id = db.scalar(select(OutboxMessage.id))
    relay.send_batch(db, EMAILS, relay.to_rabbitmq)
    assert sent_tasks == [("send_reservation_email", [{"n": 1}], str(id))]


def test_every_destination_has_a_thread(monkeypatch):
    started = []
    monkeypatch.setenv("KAFKA_BROKERS", "kafka:9092")
    monkeypatch.setattr(relay, "Producer", lambda *args, **options: FakeKafka())
    monkeypatch.setattr(relay, "start_http_server", lambda port, registry: None)
    monkeypatch.setattr(relay, "configure_logging", lambda: None)
    monkeypatch.setattr(threading.Thread, "start", lambda thread: started.append(thread.name))
    relay.main()
    assert started == [EMAILS, BOOKINGS, LOGINS]
