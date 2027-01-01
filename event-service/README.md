# Event service (Go)

Reads the events of all services from Kafka, saves each one once, and shows what happened in an incident. It can read an old incident again.

**Status:** working (Stage 3). API: [events.openapi.yaml](../contracts/events.openapi.yaml). Events: [events.asyncapi.yaml](../contracts/events.asyncapi.yaml)

```
booking app ──► outbox ──► relay (Python) ──► bookings.events ─┐
                                       └────► security.logins ─┤
controller  ──► its own file ───────────────► releases.events ─┼─► event service ──► Postgres ──► timeline
agent       ──► outbox ──► agent-relay ─────► agent.actions ───┤        │
approvals   ──► outbox ──► approval-relay ──► agent.actions ───┘        └──► *.failed
```

## See an incident

```powershell
docker compose up -d event-service agent-relay approval-relay
Invoke-RestMethod http://127.0.0.1:8099/v1/incidents | Select-Object -ExpandProperty incidents
(Invoke-RestMethod http://127.0.0.1:8099/v1/incidents/<incident id>).events | Format-Table at, type, data
```

The timeline has the events of the incident and of its proposal. It also has every version start and every traffic change from 30 minutes before the alert, because the cause is often a change shortly before it.

## Who tried to log in

`GET /v1/logins?from=2026-12-31T08:00:00Z&to=2026-12-31T08:30:00Z` lists every try to log in: when, which account, from where, whether it worked, and which version answered. At most 3 hours in one request. The account and the address are only hashes. The tool `get_security_activity` of the agent finds attacks with it. At most 20,000 tries are returned, and the answer says so if there were more.

## Read old events again

```powershell
docker compose exec event-service /event-service replay <incident id>   # one incident
docker compose exec event-service /event-service replay                 # everything that Kafka still has, 30 days
```

A replay adds what is missing and leaves the rest as it is. So it can run again and again, also while new events come in. Use it after a repair of this service, or when its database was lost. It writes only to its own table. So it can never send an email or move traffic.

## What happens when something goes wrong

| Problem | What it does |
|---|---|
| The same event comes twice | The database knows its source and ID, and ignores it |
| It stops before it could tell Kafka what it has saved | The messages come again, and are ignored |
| Events come in a wrong order | A timeline is sorted by the time of the event when somebody reads it |
| A message has the wrong format | It goes to `<topic>.failed` at once, with the reason. Trying again would never help |
| The database refuses one message | 3 tries, because the reason can be temporary. Then `.failed`. The messages around it are saved |
| The database is away | It waits, and nothing goes to `.failed`. The messages stay in Kafka |
| Kafka is away | It waits. The events stay in the outbox of each sender |

After a repair, nobody has to move messages back from `.failed`. The original is still in its own topic, so a replay is enough.

## Files

| File | Purpose |
|---|---|
| `contract.go` | Reads the topics and the format of every event from the contract. A new event needs no change here |
| `saver.go` | Saves each event once, and decides between the kinds of problems |
| `store.go`, `timeline.go` | The database |
| `reader.go` | Reads new messages, and writes to `.failed` |
| `replay.go` | Reads old messages |
| `relay.go` | Sends the outbox of the agent and of the approval service, because these two cannot reach Kafka |
| `logins.go` | The last tries to log in |
| `api.go` | HTTP API. It can only read |

Metrics for Prometheus are at `/metrics`: `event_service_messages_total` counts new, repeated and failed messages. `outbox_waiting` and `outbox_oldest_seconds` show whether a relay is stuck.

## Known limits

- One Kafka broker and one database on one computer. It is not highly available.
- After a hard kill, Kafka waits 45 seconds before it gives the messages to the new process. After a normal stop, it does not wait.
- Nothing deletes old events from the database.
- When it reads messages again after a crash, a failed message can be in `.failed` twice. The headers `failed-partition` and `failed-offset` show that it is the same one.

## Tests

They need Docker, but no Go. A small Kafka runs inside the tests, and Postgres is a real one:

```powershell
docker compose run --rm --build event-service-tests
```
