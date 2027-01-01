# Booking service

The demo application that is broken on purpose. It is a FastAPI service using PostgreSQL, Redis, Celery with RabbitMQ, and Kafka.

| Path | Purpose |
|---|---|
| `app/` | API, login, database access, cache, idempotency, outbox and email worker |
| `tests/` | API, database and model tests |
| `locust/` | Load tests: guests and staff who log in, each from an address of their own |

## How an email and an event leave the app

A booking, its email and its event belong together. But the database, RabbitMQ and Kafka are three systems, and each can be down when the others work.

1. The app saves the booking and two notes in the table `outbox`, one for the email and one for the event. All in one transaction, so either everything is saved or nothing.
2. A program of its own, `outbox-relay`, reads the notes and sends them: the email task to RabbitMQ, the event to Kafka. It deletes a note only after the other side has confirmed it.
3. If the other side is down, the note waits and the relay tries again. The user gets the answer at once and notices nothing.

A note can be sent twice, if the relay stops between sending and deleting. So every note has an ID that never changes. It is the ID of the event and the `Message-ID` of the email, and a reader can recognise a repeat by it.

On 28 December 2026, I stopped Kafka and the mail server and made two bookings. Each was answered in 0.05 seconds. Both emails and all events arrived after the repair, and nothing was lost.

## Who may do what

| | Without a login | Guest | Staff |
|---|---|---|---|
| Look at the rooms, make an account | yes | yes | yes |
| Guests and bookings | no | only their own | all, at most 100 for each request |
| Add rooms and other staff | no | no | yes |

1. `POST /api/v1/guests/` makes an account with a password of at least 12 characters.
2. `POST /api/v1/sessions/` takes the email and the password, and gives a token for 12 hours. Every other request sends it as `Authorization: Bearer <token>`. In http://localhost:8080/docs, use the button "Authorize".
3. `DELETE /api/v1/sessions/` ends this session at once.

The first staff account comes from `STAFF_EMAIL` and `STAFF_PASSWORD` in `.env`.

- **Passwords** are saved as Argon2id hashes, in a table apart from the guests. Of a token, the database has only a hash.
- **A booking of somebody else is "not found"**, the same answer as for one that does not exist. A login with a wrong password and one with an unknown email also get the same answer, after the same work.
- **Every request is a line in the log** with the ID of the account and the number of records it got. So an account that copies everything can be seen.
- **Every try to log in is an event** in the Kafka topic `security.logins`. It has no email and no address, only hashes that need a secret key. So many tries from one place can be counted, and nobody can read who or where it was.

## Stop an attack

The agent proposes these steps, and a person runs them:

```powershell
# An account was stolen: close it. All its sessions end at once
docker compose exec app python -m app.suspend <account>
docker compose exec app python -m app.suspend <account> --undo

# Somebody tries many passwords: allow each address only 6 logins a minute. An empty file switches it off
docker compose exec -T nginx sh -c "echo 'limit_req zone=logins burst=5 nodelay;' > /etc/nginx/limits/logins.conf"
docker compose exec -T nginx sh -c ": > /etc/nginx/limits/logins.conf"
```

A database from before 31 December needs one new column first: `docker compose exec postgres psql -U admin -d reservations -c "ALTER TABLE accounts ADD COLUMN IF NOT EXISTS suspended_at timestamptz"`

## Known problems

- **The limit for logins is off** until a person switches it on. Until then, only the 10 requests a second for each address protect the login. It is off on purpose, because the agent must have an attack to find.
- **Nobody checks that an email belongs to the guest**, and a forgotten password cannot be changed.
- Making an account says whether an email is already used.
