# RabbitMQ or Kafka is down, or emails do not arrive

A new booking is saved together with two messages, in the table `outbox` in Postgres. The relay (`outbox-relay`) gives the confirmation email to RabbitMQ and an event to Kafka. The email worker (`celery_worker`) takes the email from RabbitMQ and sends it.

## Signs

- Bookings work, no page is slow, and v1 and v2 log no errors. Only the messages are late: guests get no confirmation email, or other systems do not hear about new bookings.
- With RabbitMQ down, only the emails wait. With Kafka down, only the events wait. Each has its own way out of the relay.
- The relay writes `emails cannot be sent, next try in 8 seconds` or `bookings.events cannot be sent`. It tries again forever, at least every 30 seconds.

## Confirm

1. `docker compose ps rabbitmq kafka outbox-relay celery_worker` shows all four as running.
2. The outbox is empty, or gets empty while you watch. Waiting `emails` point to RabbitMQ, waiting `bookings.events` to Kafka, and both to the relay:

```powershell
docker compose exec -T postgres psql -U admin -d reservations -c "SELECT destination, count(*), min(created_at) FROM outbox GROUP BY 1"
```

3. The queue `celery` has 1 consumer and almost no messages. 0 consumers and a growing number of messages mean that the worker is gone:

```powershell
docker compose exec -T rabbitmq rabbitmqctl list_queues name messages consumers
```

4. The worker reaches the mail server. If not, `docker compose logs --since 10m celery_worker` has `retry: Retry in 10s: SMTPConnectError`.

## Easy to confuse with

- **Postgres is down.** Then the pages fail. RabbitMQ and Kafka can only delay messages.
- **A slow or failing booking.** It does not wait for RabbitMQ or Kafka, so look for another cause.

## Repair

- RabbitMQ: `docker compose up -d rabbitmq`. The relay and the worker connect again by themselves, and the emails arrive about 15 seconds later.
- Kafka: `docker compose up -d kafka`. It needs about 10 seconds.
- Relay: `docker compose up -d outbox-relay`. Only one relay works at a time, so a second one does not make it faster.
- Email worker: `docker compose up -d celery_worker`. It sends everything that waited.
- Mail server: `docker compose up -d mailhog`

Never empty the table `outbox`, and do not delete the volumes of RabbitMQ and Kafka. The waiting messages are in them.

## After the repair

- Make one booking. Its email appears in MailHog, http://localhost:8026, and the outbox is empty again.
- Nothing is lost. Bookings from the time of the outage get their emails and events late. The worker tries an email again after 5 seconds, then 10, and at last every 10 minutes, so the last ones can need some time.
- A message can arrive twice if something stopped at the wrong moment. Both have the same ID.
