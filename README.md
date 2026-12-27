# BugOrBreach

**An AI agent that finds out why a distributed system is failing, shows its evidence, and asks a person before anything changes.**

![One real incident in six pictures. The new release gets slow. The agent collects evidence with read-only tools. Code refuses its first answer, because nobody has measured one of its numbers. The second answer passes. A person sees the proposal and the measured numbers, and approves the rollback. The agent measures again: the system recovered.](docs/images/incident.gif)

*A real run from 25 December 2026. Only the waiting is cut out.*

**Built with** Python, LangGraph, MCP, FastAPI, PostgreSQL, pgvector, Go, React, TypeScript, Redis, RabbitMQ, Prometheus, Loki, OpenTelemetry and Docker. The LLM is an open model, `gpt-oss`, on the free plan of Groq.

## Same complaint, different causes

"Users say that booking is slow" can mean a bad release, a dead cache, or too many users. A rollback repairs the first one. It does nothing for the second, and it makes the third one worse.

So I built a small booking system that runs in two versions, the old one (v1) and a new release (v2). I broke it on purpose and told the agent only what a user would say:

| What I broke | Does a rollback help? | What the agent found | What it proposed |
|---|---|---|---|
| The new release is slow | Yes | Bad release: v2 | Roll back |
| The new release returns errors | Yes | Bad release: v2 | Roll back |
| Redis is down | No | Dependency: Redis | A person repairs Redis |
| 450 more users at once | No, v1 would get even more | Traffic | A person limits the traffic |

Each time I approved, the agent measured again, and it reported that the system had recovered.

These are single live runs from 24 and 25 December 2026. They show that it works, not how often. [Measuring that](#next) is the next step.

**Does this need an AI?** The first two rows do not. For a clear bad release, a simple rule in the controller gives the same advice after about a minute, for free. The agent is for the other two, where the release is not the cause and the rule has no answer.

## How it works

```mermaid
flowchart LR
    subgraph read["Can only read"]
        direction TB
        agent["<b>Agent</b><br>LangGraph, LLM"] <--> mcp["<b>MCP server</b><br>6 read-only tools"] <--> data[("Metrics, logs,<br>releases, runbooks")]
    end
    person(["<b>A person</b><br>decides"])
    subgraph act["Can change the system"]
        direction TB
        approval["<b>Approval service</b><br>FastAPI, React"] --> controller["<b>Controller</b><br>Go"] --> app["<b>Booking app</b><br>v1 and v2"]
    end
    read -- "proposal" --> person -- "approval" --> act
    act -. "is measured again" .-> read
```

1. **Investigate.** The LLM chooses from 6 tools: compare the two versions, a metric over time, logs, the health of the dependencies, recent changes, and a search in 10 runbooks.
2. **Check.** Normal code refuses an answer without evidence, with a number that nobody measured, or with a cause that its evidence cannot show. The agent may try once more. After that, the answer is "unknown", and a person takes over.
3. **Approve.** A person sees the proposal on a web page, with the measured numbers under each sentence. It expires after 10 minutes.
4. **Act.** Only now, the approval service tells the controller to move all users back to v1. Every other repair is done by a person.
5. **Check again.** 2.5 minutes later, the agent measures whether it helped. Code decides that, not the LLM.

The agent saves its state in PostgreSQL after every step, so a restart loses nothing. One incident is one trace in Jaeger: every tool call, every LLM call with its tokens, the wait for the person, and the rollback.

## Design decisions

- **The agent cannot change anything.** It has no tool and no token for that. Only the approval service has them, and it acts once, even after five clicks at the same moment.
- **If a step must happen, code does it, not the prompt.** The agent had good runbooks and did not read them. Better prompts did not help: 0 of 23 tries. So now code does the search.
- **A runbook is advice, not evidence.** It says what can happen, not what is happening. Code refuses a diagnosis that uses one as proof.
- **"Not measured" is not "healthy".** A tool that cannot read its source returns an error, never an empty result.
- **Text in a log is never trusted.** Whatever a log line says, the agent can only propose an action from a fixed list, and a person decides.

## Measured so far

| What | Result |
|---|---|
| From the complaint to the proposal | 4 to 12 seconds, plus up to 2 minutes when the free LLM plan makes it wait |
| Runbook search: the right part is in the first 3 results, for 39 questions that nobody used for tuning | [32 of 39](evals/runbook-search/README.md) |
| 5 clicks on "approve" at the same moment | 1 rollback, 4 refused |
| 100 bookings for the same room at the same moment | [1 booking, 99 refused](docs/the-load-test-that-lied.md) |
| A rush of 250 users ends. When is the booking app normal again? | [After 2 seconds. Before my repair, after 117](docs/the-load-test-that-lied.md) |

## Known limits

- **There is no success rate yet**, only the runs above.
- **When nothing is wrong**, the smaller model often answers "unknown". That calls a person for nothing, but it changes nothing.
- **The check compares numbers, not words.** The sentence "v1 remains healthy" passed, although its own evidence showed the opposite. So the page shows the measured numbers under each sentence. For v1 and v2, these are only the last minutes, not yet the time before.
- **The agent's container is not closed completely.** It needs the internet for the LLM, and that way it also reaches the open ports of the same computer. There, only the missing token stops it.
- **Attacks and network faults are not built yet.** Today it finds bugs, not breaches.
- **It is not ready for the internet.** It runs on one computer, and the booking app has no login.

## Run it

You need Docker Desktop, Python 3.10 or newer, and a free [Groq key](https://console.groq.com/keys). Everything together uses about 3 GB of memory and more than 10 GB of disk space. I tested these steps on Windows 11, in a fresh copy of this repository.

```powershell
git clone https://github.com/Vishal-Nishad/bug-or-breach.git
cd bug-or-breach
Copy-Item .env.example .env
```

Open `.env`, write your key behind `GROQ_API_KEY=`, and change the passwords. Use only letters and digits. Then:

```powershell
# Certificates for HTTPS on this computer
powershell -ExecutionPolicy Bypass -File scripts\generate-dev-certs.ps1

# Build and start everything. If a download breaks off, run it again
docker compose up -d --build
```

Now break the new release, and let the agent find it:

```powershell
# 30 users. Keep this window open, and use a second one for the rest
python chaos/break.py traffic --minutes 15

# 2 minutes later: the new release gets slow
python chaos/break.py slow-v2

# 3 minutes later: tell the agent only what a user would say
docker compose exec agent python -m app.incident "Users say that booking is slow"
```

Open http://localhost:8098, log in as `approver` with the `APPROVER_PASSWORD` from your `.env`, and decide. 2.5 minutes later, the agent tells you whether it helped.

`python chaos/break.py fix` repairs the release. After a rollback v2 has no users, and [this gives them back](controller/README.md#give-v2-its-traffic-back). Then try [another fault](chaos/README.md).

| Page | Address |
|---|---|
| Approve or refuse | http://localhost:8098 |
| Traces of the agent | http://localhost:16686 |
| v1 and v2 side by side in Grafana, as `admin` with the `GF_SECURITY_ADMIN_PASSWORD` | http://localhost:3001/d/booking-versions |
| API of the booking app | http://localhost:8080/docs |

`docker compose down` stops everything and keeps the data.

**Tests.** There are more than 450, and none of them calls a real LLM. They run in the containers. The same command works for `mcp-server`, `approval-service` and `app`:

```powershell
docker compose exec -T agent python -m pytest -q
```

The page is tested each time its image is built, and the [controller](controller/README.md#tests) has its own command.

## Project structure

| Folder | What it is | Status |
|---|---|---|
| [agent](agent/README.md) | The investigation, the pause for a person, and the check afterwards | Works |
| [mcp-server](mcp-server/README.md) | The 6 read-only tools and the runbook search | Works |
| [runbooks](runbooks/README.md) | 10 guides, written from failures that I really caused | Works |
| [approval-service](approval-service/README.md) | The only service that may act on a proposal | Works |
| [controller](controller/README.md) | Moves the users between v1 and v2, in Go | Works |
| [web](web/README.md) | The page where a person decides | Works |
| [chaos](chaos/README.md) | Breaks the system on purpose | 3 faults and a rush |
| [evals](evals/README.md) | Measures the search, and later the agent | Search measured |
| [contracts](contracts/README.md) | The formats that the services share | Grows with them |
| [workloads/booking](workloads/booking/README.md) | The demo app. The agent is the product, not this | Works |
| [infra](infra) | Nginx, databases, metrics, logs and traces | Works |
| [event-service](event-service/README.md), [network-analyzer](network-analyzer/README.md), [analytics](analytics/README.md) | Kafka events in Go, packet analysis, dbt models | Not started |

## Next

1. **How often is it right?** 36 failures, 12 of them hidden until the final run. I will compare three systems: the simple rule, one LLM call with all the data, and this agent. Then a public benchmark.
2. **Events.** Kafka, and a Go service that replays an incident.
3. **Breaches.** Packet loss, account takeover and data theft, and a broken release that only looks like an attack.
4. **A sandbox** in the browser, where anyone can break their own copy.

Built by [Vishal Nishad](https://github.com/Vishal-Nishad).
