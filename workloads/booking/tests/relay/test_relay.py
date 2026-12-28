"""The relay with a real database and fake brokers. Nothing may get lost, whatever fails."""
import json
import threading

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import func, select, text

from app import relay
from app.database.database import Base, SessionLocal, engine
from app.models.models import OutboxMessage
from app.outbox import BOOKINGS, EMAILS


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
        return REGISTRY.get_sample_value(name, {"destination": EMAILS})

    save(1, 2)
    db.execute(text("UPDATE outbox SET created_at = now() - interval '5 minutes'"))
    with pytest.raises(ConnectionError):
        relay.send_batch(db, EMAILS, broker([], fails_at=1))
    assert waiting("booking_outbox_waiting") == 2 and 300 <= waiting("booking_outbox_oldest_seconds") < 310
    relay.send_batch(db, EMAILS, broker([]))
    relay.send_batch(db, EMAILS, broker([]))
    assert waiting("booking_outbox_waiting") == 0 == waiting("booking_outbox_oldest_seconds")


def test_a_second_relay_waits_and_then_goes_on(db, monkeypatch):
    """The loop itself: it takes the lock, survives a broken broker, and sends what came in the meantime."""
    class Enough(BaseException):
        pass

    got, slept = [], []
    broken = [True]

    def sleep(seconds):
        slept.append(seconds)
        if seconds == 5:  # the lock is taken: let the first relay end
            db.execute(text("SELECT pg_advisory_unlock_all()"))
        elif len(slept) > 6:
            raise Enough

    def send(messages):
        if broken.pop() if broken else False:
            raise ConnectionError("the broker is down")
        yield from broker(got)(messages)

    db.execute(select(func.pg_advisory_lock(func.hashtext(f"outbox {EMAILS}"))))
    save(1, 2)
    monkeypatch.setattr(relay.time, "sleep", sleep)
    with pytest.raises(Enough):
        relay.run(EMAILS, send)
    assert slept[:2] == [5, 2]  # waited for the lock, and after the error a little longer than usual
    assert got == [1, 2] and left(db) == []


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
    monkeypatch.setattr(relay, "start_http_server", lambda port: None)
    monkeypatch.setattr(relay, "configure_logging", lambda: None)
    monkeypatch.setattr(threading.Thread, "start", lambda thread: started.append(thread.name))
    relay.main()
    assert started == [EMAILS, BOOKINGS]
