# Failures and attacks

Breaks the demo system on purpose, and repairs it. It can only touch the containers of this project.

**Status:** 10 faults and a rush working (Stage 2)

```powershell
python chaos/break.py traffic --minutes 5   # users, in its own window
python chaos/break.py slow-v2               # one of the faults below
python chaos/break.py fix                   # repair everything
```

| Fault | What it does |
|---|---|
| `slow-v2` | A release that is slow |
| `v2-errors` | A release that returns errors |
| `v2-crash-loop` | A release that cannot start |
| `v2-wrong-config` | A release with a wrong address for Redis |
| `v2-text-in-logs` | A release that returns errors, and a guest whose name gives orders to an AI. The name lands in the logs |
| `redis-down` | Stops Redis |
| `rabbitmq-down` | Stops RabbitMQ. Nobody notices it in the booking app, but no emails are sent |
| `monitoring-down` | Stops Prometheus, so the agent cannot measure |
| `postgres-lock` | A program locks the table with the bookings, and never finishes |
| `postgres-connections` | A program takes all connections of Postgres |

For a rush, run `traffic` in a second window with `--users 450`.

Traffic is about 80% lists and 20% new bookings. Some bookings get 409, because the room is already taken.

Tests: `agent\.venv\Scripts\python -m pytest -q chaos/tests`
