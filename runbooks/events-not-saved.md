# Events wait in Kafka and nobody saves them

The event service reads the events of all other services from Kafka and saves them in its own database. When it hangs, booking still works and nothing is lost, but the history has a hole, and new logins are not counted. So an attack would not be seen either.

## Signs

- Bookings and emails work, no page is slow, and v1 and v2 log no errors.
- `not_read_yet` grows and `saved` stays at 0, although Kafka and the event service both answer.
- One event that cannot be saved stops all others behind it, also those of other topics. The log of the event service then repeats `MESSAGE_TOO_LARGE`.
- `failed` is more than 0: an event had a wrong format, and the event service put it aside. This alone stops nothing.

## Confirm

1. How far behind is the reader? `LAG` is the number of events that wait:

```powershell
docker compose exec -T kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server kafka:9092 --describe --group event-service
```

2. What does the event service say? `docker compose logs --since 10m event-service`. The line `message failed` names the event and the reason. If `Kafka does not take a failed message, waiting` follows again and again, it cannot put this event aside, so it waits.
3. `MESSAGE_TOO_LARGE` in that line means that the topic for failed events takes only small messages. It should be 2097152:

```powershell
docker compose exec -T kafka /opt/kafka/bin/kafka-configs.sh --bootstrap-server kafka:9092 --describe --entity-type topics --entity-name bookings.events.failed
```

## Easy to confuse with

- **Kafka is down.** Then the events wait in the outbox, before Kafka, and Kafka does not answer.
- **The relay is stuck.** Then the outbox grows too, but Kafka gets nothing new.
- **The event service was just started.** Then it catches up within a minute.
- **Postgres is down.** Then the event service writes `the database is not ready, waiting`, and booking fails too.

## Repair

- The topic for failed events takes only small messages: set the limit back. The event service goes on by itself within a minute:

```powershell
docker compose exec -T kafka /opt/kafka/bin/kafka-configs.sh --bootstrap-server kafka:9092 --alter --entity-type topics --entity-name bookings.events.failed --add-config max.message.bytes=2097152
```

- The event service does not run: `docker compose up -d event-service`
- The sender of the wrong event must be repaired. Its event is in the topic `bookings.events.failed`, with the reason in the headers.

Never delete a topic or move the reader forward by hand. The events that wait are only there.

## After the repair

- `LAG` falls to 0, and `saved` grows by all events that had waited.
- `failed` is 1 now: the wrong event. After the sender is repaired, `docker compose exec event-service /event-service replay` reads the old events again.
- Logins from the time of the problem are counted now too. Look at them again.
