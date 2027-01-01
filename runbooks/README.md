# Runbooks

Short guides for known problems of the demo system. People read them, and the agent searches them with the tool `search_runbooks`. When the agent finds an error in the logs that still happens, its code searches with the text of that error. When far more requests than usual come and the system is slow, or when a connection, the logins, the reading of data or the events look unusual, it brings the guide for that.

**Status:** 14 guides, written from failures that I really caused. Every command in them was run.

| Guide | When |
|---|---|
| [bad-release.md](bad-release.md) | The new release, v2, is slow or fails |
| [data-theft.md](data-theft.md) | One account reads far too much, or a server sends data to an unknown address |
| [events-not-saved.md](events-not-saved.md) | Events wait in Kafka, and the event service does not save them |
| [failed-logins.md](failed-logins.md) | Many logins fail: stolen passwords, or a broken release |
| [false-alarm.md](false-alarm.md) | Users complain, but every number is normal |
| [gateway.md](gateway.md) | Nginx answers 502, 504 or 429, or the browser warns about the certificate |
| [monitoring-gaps.md](monitoring-gaps.md) | The monitoring shows no data |
| [network.md](network.md) | Packets get lost, connections break off, or the way to Redis or Postgres is slow |
| [postgres-connections.md](postgres-connections.md) | Postgres has no free connections |
| [postgres-down.md](postgres-down.md) | Postgres is down |
| [postgres-locks.md](postgres-locks.md) | Bookings hang, because a transaction holds a lock |
| [rabbitmq.md](rabbitmq.md) | RabbitMQ or Kafka is down, or emails do not arrive |
| [redis.md](redis.md) | Redis is down or does not answer |
| [traffic-spike.md](traffic-spike.md) | Far more requests than usual |

## A guide is advice, not evidence

It says what can happen, not what happens now. So the agent may use it to decide where to look, but normal code refuses a diagnosis that names a guide as its proof. The agent also cannot run the commands. They are for people.

## Write or change a guide

- Start with a title and one sentence for people. Then exactly these parts: Signs, Confirm, Easy to confuse with, Repair, After the repair. If one is missing, the index is not built.
- Each part is found alone, so it must make sense alone. The title is added to it.
- Use the words of the people who will search. They say "the cache" and not "Redis".
- Copy the exact error text from the log into Signs or Confirm. The agent searches with it.
- Write only what you saw, and only commands that you ran.
- Never mention how the faults of the tests are made. The agent reads these files, and that would give away the answer.

Then start the MCP server again. A job builds the index first, and only if a guide changed:

```powershell
docker compose up -d --build runbooks-index mcp-server
docker compose exec mcp-server python -m pytest -q tests/test_runbooks.py tests/test_search.py
```

How well the search finds them: [evals/runbook-search](../evals/runbook-search/README.md)
