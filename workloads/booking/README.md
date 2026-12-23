# Booking service

The demo application that we break on purpose. It is a FastAPI service using PostgreSQL, Redis and Celery.

| Path | Purpose |
|---|---|
| `app/` | API, database access, cache, idempotency and email worker |
| `tests/` | API, database and model tests |
| `locust/` | Load tests |

Known problems and their fixes are listed in section 4 of [PROJECT_PLAN.md](../../PROJECT_PLAN.md).
