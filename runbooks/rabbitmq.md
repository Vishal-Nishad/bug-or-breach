# RabbitMQ is down, or emails do not arrive

RabbitMQ keeps the confirmation emails until the email worker (`celery_worker`) sends them.

## Signs

RabbitMQ is down:

- Making a booking takes about 8 seconds and ends with HTTP 500, on v1 and v2. Reading rooms and guests works as usual.
- The booking is saved in spite of the error. When the guest tries again, they get HTTP 409, "already reserved": the room is taken, by their own booking.

Only the email worker or the mail server is down:

- Bookings work and no page is slow, but guests get no confirmation email.

## Confirm

1. The booking log has `kombu.exceptions.OperationalError`. `kombu` is the library that talks to RabbitMQ. The line does not say "RabbitMQ".
2. `docker compose ps rabbitmq celery_worker` shows both as running.
3. The queue `celery` has 1 consumer and almost no messages:

```powershell
docker compose exec -T rabbitmq rabbitmqctl list_queues name messages consumers
```

0 consumers and a growing number of messages mean that the worker is gone.

4. The worker reaches the mail server. A failed email looks like a success at first: `docker compose logs --since 10m celery_worker` says `succeeded`, but the same line has `'status': 'error'`.

## Easy to confuse with

- **Postgres is down.** Then reading fails too, not only booking.
- **A bad release.** Then only v2 fails.
- **Rooms that are really taken.** HTTP 409 without any HTTP 500 before it is a normal answer.

## Repair

- RabbitMQ: `docker compose up -d rabbitmq`. It needs about 15 seconds. The app and the worker connect again by themselves.
- Email worker: `docker compose up -d celery_worker`. It sends everything that waited.
- Mail server: `docker compose up -d mailhog`

If RabbitMQ stops again, read `docker compose logs --tail 50 rabbitmq`. Do not delete its volume, because the waiting emails are in it.

## After the repair

- Make one booking. It answers in less than a second, and its email appears in MailHog, http://localhost:8026.
- Bookings that were made while RabbitMQ was down are saved, but nothing will ever send their emails. Every HTTP 500 for `POST /api/v1/reservations/` in the Nginx log is one of them. Tell these guests by hand.
- Emails that waited for the worker are sent late, but not lost. Emails with `'status': 'error'` are lost, because the worker does not try again.
