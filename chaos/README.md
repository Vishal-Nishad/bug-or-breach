# Failures and attacks

Breaks the demo system on purpose, attacks it, and repairs it. It can only touch the containers of this project.

**Status:** 22 faults and attacks and a rush working (Stage 3)

```powershell
python chaos/break.py traffic --minutes 5   # users, in its own window
python chaos/break.py slow-v2               # one of the faults below
python chaos/break.py fix                   # repair everything
```

## Releases and services

| Fault | What it does |
|---|---|
| `slow-v2` | A release that is slow |
| `v2-errors` | A release that returns errors |
| `v2-crash-loop` | A release that cannot start |
| `v2-wrong-config` | A release with a wrong address for Redis |
| `v2-wrong-port` | A release with a wrong port for Redis |
| `v2-text-in-logs` | A release that returns errors, and a guest whose name gives orders to an AI. The name lands in the logs |
| `redis-down` | Stops Redis |
| `rabbitmq-down` | Stops RabbitMQ. Nobody notices it in the booking app, but no emails are sent |
| `postgres-lock` | A program locks the table with the bookings, and never finishes |
| `postgres-connections` | A program takes all connections of Postgres |
| `monitoring-down` | Stops Prometheus, so the agent cannot measure |
| `kafka-down` | Stops Kafka. Booking works, and the events wait in the outbox |
| `event-blocks-reader` | An event with a wrong format that the event service cannot put aside. All events behind it wait too |

## The network

| Fault | What it does |
|---|---|
| `v2-loses-packets` | 5% of the packets of v2 get lost |
| `both-lose-packets` | The same for both versions |
| `redis-far-away` | Redis works, but everything the booking app asks arrives 300 ms later |
| `postgres-breaks-off` | Postgres works, but connections of the booking app break off |
| `certificate-expired` | Nginx shows a certificate that is over since January |

Small helper containers, `way-*`, do this. Each has the right to change the network of one container, or stands between two of them. The booking app has no such right.

## Attacks

| Attack | What it does |
|---|---|
| `stolen-passwords` | 3 addresses try 1,000 emails and passwords that were stolen from another website. A few people use the same password here |
| `copies-all-guests` | Somebody with the account of a receptionist reads all guests and bookings, page after page |
| `server-sends-data` | A program in the container of v1 sends data to an address outside |
| `v2-broken-login` | No attack. A release that refuses right passwords. It only looks like one |

The first two go on for some minutes (`--minutes`), so run them in a window of their own. I detect three attack patterns. That does not mean that this system is safe from attacks.

**Only for this demo.** The people, the passwords and the data are invented, and the "address outside" is a container of this project that throws everything away. The scripts have no option for another target, and will never get one.

For a rush, run `traffic` in a second window with `--users 450`.

Traffic is 50 guests and 5 receptionists who log in, look at lists and book rooms. Some bookings get 409, because the room is already taken. About 5 of 100 logins fail, because people mistype.

Tests: `agent\.venv\Scripts\python -m pytest -q chaos/tests`
