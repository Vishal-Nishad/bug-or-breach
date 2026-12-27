# Booking service

The demo application that is broken on purpose. It is a FastAPI service using PostgreSQL, Redis and Celery.

| Path | Purpose |
|---|---|
| `app/` | API, database access, cache, idempotency and email worker |
| `tests/` | API, database and model tests |
| `locust/` | Load tests |

## Known problems

- **There is no login.** Anyone who can reach the API can read all guests and bookings, so do not put it online.
- **An email can get lost.** When the mail server is away, the worker does not try again.
- **A saved booking can answer with an error.** The email is sent to the queue after the booking is saved. When RabbitMQ fails at that moment, the user sees an error for a booking that exists.
- **When a user leaves early, the log can say `request crashed`** with `No response returned`. Nothing is broken then.
