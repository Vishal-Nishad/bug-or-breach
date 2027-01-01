"""Sends the messages in the outbox: emails to RabbitMQ, the events about bookings and logins to Kafka.

    python -m app.relay

A message is deleted only after the broker said that it has it. If the relay stops in between, it sends the message again.
So nothing gets lost, but a message can arrive twice, always with the same ID.

Each destination has its own thread and its own connection, so the emails go on when Kafka is down, and the other way round.
"""
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator

from confluent_kafka import Producer
from prometheus_client import CollectorRegistry, Gauge, start_http_server
from sqlalchemy import Connection, delete, func, select

from app.database.database import engine
from app.logging_config import configure_logging
from app.models.models import OutboxMessage
from app.outbox import BOOKINGS, EMAILS, LOGINS
from app.worker import celery_app

logger = logging.getLogger("outbox-relay")

BATCH = 100
IDLE_SECONDS = 1
LONGEST_PAUSE_SECONDS = 30
KAFKA_SECONDS = 10  # after this, Kafka has said yes or no to every message

# Apart from the metrics of the booking app, whose code is loaded here too. Otherwise the relay looks like a version of it
registry = CollectorRegistry()
WAITING = Gauge("booking_outbox_waiting", "Messages that still have to be sent", ["destination"], registry=registry)
OLDEST = Gauge("booking_outbox_oldest_seconds", "How long the oldest of them has waited", ["destination"], registry=registry)

# Gets messages, the oldest first, and gives the position of each one that the broker has. It raises if one fails.
Send = Callable[[list], Iterator[int]]


def send_batch(db: Connection, destination: str, send: Send) -> int:
    """Send the oldest messages and give their number. No transaction is open while we wait for the broker."""
    count, oldest = db.execute(select(func.count(), func.extract("epoch", func.now() - func.min(OutboxMessage.created_at)))
                               .where(OutboxMessage.destination == destination)).one()
    WAITING.labels(destination).set(count)
    OLDEST.labels(destination).set(oldest or 0)
    if not count:
        return 0
    messages = list(db.execute(select(OutboxMessage.__table__).where(OutboxMessage.destination == destination)
                               .order_by(OutboxMessage.position).limit(BATCH)))
    sent = []
    try:
        for position in send(messages):
            sent.append(position)
    finally:  # when one fails, those before it are still done
        if sent:
            db.execute(delete(OutboxMessage).where(OutboxMessage.position.in_(sent)))
    return len(sent)


def to_rabbitmq(messages: list) -> Iterator[int]:
    for message in messages:
        # No retry here: this loop tries again anyway, and it knows how long to wait
        celery_app.send_task("send_reservation_email", args=[message.body], task_id=str(message.id), retry=False,
                             confirm_timeout=10)
        yield message.position


def to_kafka(producer) -> Send:
    def send(messages: list) -> Iterator[int]:
        problems = {m.position: "no answer" for m in messages}
        for m in messages:
            producer.produce(m.destination, key=m.key, value=json.dumps(m.body),
                             headers={"content-type": "application/cloudevents+json; charset=UTF-8"},
                             on_delivery=lambda error, _, position=m.position: problems.update({position: error}))
        producer.flush(KAFKA_SECONDS + 5)
        for m in messages:
            if problems[m.position]:
                # The ones after it are sent again too, so that the events of one booking stay in order
                raise ConnectionError(f"Kafka did not take a message: {problems[m.position]}")
            yield m.position
    return send


def run(destination: str, send: Send) -> None:
    """Send forever. When something fails, wait a little longer each time."""
    pause = IDLE_SECONDS
    while True:
        try:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
                # It leaves the pool, so that it is really closed after an error. In the pool it would keep the lock, and the
                # next try could get another connection and wait for this one forever
                db.detach()
                # Only one relay may send to this destination. Two could mix up the order
                while not db.scalar(select(func.pg_try_advisory_lock(func.hashtext(f"outbox {destination}")))):
                    time.sleep(5)
                while True:
                    if send_batch(db, destination, send) < BATCH:
                        time.sleep(IDLE_SECONDS)
                    pause = IDLE_SECONDS
        except Exception as e:
            pause = min(2 * pause, LONGEST_PAUSE_SECONDS)
            logger.warning("%s cannot be sent, next try in %s seconds: %s: %s", destination, pause, type(e).__name__, e)
            time.sleep(pause)


def main() -> None:
    configure_logging()
    start_http_server(8001, registry=registry)
    producer = Producer({
        "bootstrap.servers": os.environ["KAFKA_BROKERS"],
        "client.id": "booking-relay",
        "enable.idempotence": True,  # a repeat inside the library never makes a second message, and the order stays
        "message.timeout.ms": KAFKA_SECONDS * 1000,
    }, logger=logging.getLogger("kafka"))
    threads = [threading.Thread(target=run, args=args, name=args[0])
               for args in ((EMAILS, to_rabbitmq), (BOOKINGS, to_kafka(producer)), (LOGINS, to_kafka(producer)))]
    for thread in threads:
        thread.start()
    logger.info("ready")


if __name__ == "__main__":
    main()
