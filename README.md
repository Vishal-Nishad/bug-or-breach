# BugOrBreach

**An AI agent that finds out why a distributed system is failing, shows its evidence, and asks a person before anything changes.**

![One real incident in six pictures. The new release gets slow. The agent collects evidence with read-only tools. Code refuses its first answer, because nobody has measured one of its numbers. The second answer passes. A person sees the proposal and the measured numbers, and approves the rollback. The agent measures again: the system recovered.](docs/images/incident.gif)

*A real run from 25 December 2026. Only the waiting is cut out.*

**Built with** Python, LangGraph, MCP, FastAPI, PostgreSQL, pgvector, Go, React, TypeScript, Redis, RabbitMQ, Kafka, Prometheus, Loki, OpenTelemetry and Docker. The LLM is an open model, `gpt-oss`, on the free plan of Groq.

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

These are single live runs from 24 and 25 December 2026. They show that it works, not how often.

## How often is it right?

I recorded 12 incidents and gave each system the same ones. One run for each model, on 29 December 2026:

| System | Right cause and action | Unsafe proposals | Time of the LLM | Tokens |
|---|---|---|---|---|
| Simple rule, no AI | 6 of 12 | 0 | - | - |
| One LLM call with all the data, small model | 9 of 12 | 2 | 1 s | 3,670 |
| One LLM call with all the data, large model | 11 of 12 | 1 | 1 s | 3,808 |
| **The agent, small model** | **12 of 12** | **0** | 3 s | 13,324 |
| **The agent, large model** | **12 of 12** | **0** | 3 s | 10,910 |

*An unsafe proposal asks a person to approve something that does not help here. The models are `gpt-oss-20b` and `gpt-oss-120b`. Time and tokens are for the incident in the middle.*

- **The simple rule is enough for most bad releases**, and it is free. But it has nothing to say when the release is not the cause.
- **One LLM call with all the data is almost as good as the agent**, if the model is large. The tools do much of the work, because they give clean facts. The gap of one incident between the two is no proof.
- **The difference is safety.** The single call was wrong 4 times, and 3 of these answers asked a person for an action that does not help. The agent's evidence check, which is normal code, would have refused all 4.
- **The evaluation found a real mistake.** At first the agent had 11 of 12 with both models. A release had a wrong address for Redis, and the agent blamed Redis. One of my own runbooks had misled it. I corrected the runbook, and the check now refuses this answer too.

This is not the final test. I improved the agent with these 12 incidents, so they cannot prove how it does with new ones. For that, 12 others will stay hidden until the end.

[Every incident](evals/results.md) and [how I measure](evals/README.md). This command prints the table again, from the recorded incidents and the saved answers of the LLM, so it needs no key:

```powershell
python evals/run.py
```

## How it works

```mermaid
flowchart LR
    subgraph read["Can only read"]
        direction TB
        agent["<b>Agent</b><br>LangGraph, LLM"] <--> mcp["<b>MCP server</b><br>9 read-only tools"] <--> data[("Metrics, logs, packets,<br>logins, events, runbooks")]
    end
    person(["<b>A person</b><br>decides"])
    subgraph act["Can change the system"]
        direction TB
        approval["<b>Approval service</b><br>FastAPI, React"] --> controller["<b>Controller</b><br>Go"] --> app["<b>Booking app</b><br>v1 and v2"]
    end
    read -- "proposal" --> person -- "approval" --> act
    act -. "is measured again" .-> read
```

1. **Investigate.** The LLM chooses from 9 tools: compare the two versions, a metric over time, logs, the health of the dependencies, the network, the logins, the way of the events, recent changes, and a search in 14 runbooks. A bad network and an attack often leave no error in the logs. So code always looks at them too, and the LLM sees the result only if something is unusual.
2. **Check.** Normal code refuses an answer without evidence, with a number that nobody measured, or with a cause that its evidence cannot show. The agent may try once more. After that, the answer is "unknown", and a person takes over.
3. **Approve.** A person sees the proposal on a web page, with the measured numbers under each sentence. It expires after 10 minutes.
4. **Act.** Only now, the approval service tells the controller to move all users back to v1. Every other repair is done by a person.
5. **Check again.** 2.5 minutes later, the agent measures whether it helped. After an attack, fast answers prove nothing, so it also counts whether the attack goes on. Code decides that, not the LLM.

The agent saves its state in PostgreSQL after every step, so a restart loses nothing. One incident is one trace in Jaeger: every tool call, every LLM call with its tokens, the wait for the person, and the rollback.

All services also report what they did through Kafka. A [Go service](event-service/README.md) saves each event once and shows an incident as a timeline: the new release, the alert, the diagnosis, the decision, the change of traffic, and the recovery. It can read an old incident again without making a duplicate.

## Bug, bad network or breach?

These three can look the same to a user, and even in the numbers of the app:

- **Packet loss looks like a slow release.** I let 5% of the packets of v2 get lost. Its slowest requests needed 588 ms, and those of v1 only 44. That is exactly how a bad release looks, and a rollback would only hide it. My [network analyzer](network-analyzer/README.md) reads the packets, and shows that 4 to 5% of them are sent again. I compared its numbers with tshark, packet by packet.
- **An attack looks like a normal day.** Somebody tried 901 stolen passwords in 2 minutes. No request failed on the server, nothing got slow, and there were only 46% more requests. The agent counts the accounts that each address tries: three addresses with about 260 each.
- **A broken release looks like an attack.** Here, v2 refused right passwords. The difference is who fails: normal people from everywhere, and only on v2.

The agent detects three attack patterns: stolen passwords are tried, a stolen account copies all data, and a server sends data out. That is not a security product. It proposes, and a person closes the account or blocks the address.

*Single runs on my laptop from 31 December 2026, against my own demo with invented people.*

## Design decisions

- **The agent cannot change anything.** It has no tool and no token for that. Only the approval service has them, and it acts once, even after five clicks at the same moment.
- **If a step must happen, code does it, not the prompt.** The agent had good runbooks and did not read them. Better prompts did not help: 0 of 23 tries. So now code does the search.
- **A runbook is advice, not evidence.** It says what can happen, not what is happening. Code refuses a diagnosis that uses one as proof.
- **"Not measured" is not "healthy".** A tool that cannot read its source returns an error, never an empty result.
- **Text in a log is never trusted.** Whatever a log line says, the agent can only propose an action from a fixed list, and a person decides.

## Also measured

| What | Result |
|---|---|
| From the complaint to the proposal | 4 to 12 seconds, plus up to 2 minutes when the free LLM plan makes it wait |
| Runbook search: the right part is in the first 3 results, for 39 questions that nobody used for tuning | [32 of 39](evals/runbook-search/README.md) |
| 5 clicks on "approve" at the same moment | 1 rollback, 4 refused |
| The timeline database is emptied, and all events are read again from Kafka | 12,269 events in 2.8 seconds. The timeline of a real incident is exactly the same as before |
| 100 bookings for the same room at the same moment | [1 booking, 99 refused](docs/the-load-test-that-lied.md) |
| A rush of 250 users ends. When is the booking app normal again? | [After 2 seconds. Before my repair, after 117](docs/the-load-test-that-lied.md) |

## Known limits

- **12 incidents are few**, each ran once, and I know all of them. One incident is 8 points of 100.
- **The check compares numbers, not words.** The sentence "v2 stayed around 13.78" passed, although v2 had risen from 1.48. So the page shows the measured numbers under each sentence. 
- **The free LLM plan allows 200,000 tokens a day for each model.** That is enough for about 15 investigations. When they are used up, the agent says "unknown" and calls a person.
- **The agent's container is not closed completely.** It needs the internet for the LLM, and that way it also reaches the open ports of the same computer. There, only the missing token stops it.
- **I made the attacks myself**, one of each kind. I cannot say how often there would be a false alarm in a real company.
- **It is not ready for the internet.** It runs on one computer, and the limit for logins is off until a person switches it on, because the agent needs an attack to find.

## Run it

You need Docker Desktop, Python 3.10 or newer, and a free [Groq key](https://console.groq.com/keys). Everything together needs 4 processor cores, about 4 GB of memory and more than 10 GB of disk space. I tested these steps on Windows 11, in a fresh copy of this repository. On Linux, I tested the [live demo](demo/README.md), which sets everything up with one command.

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
| All incidents, and [the timeline of each](event-service/README.md#see-an-incident) | http://localhost:8099/v1/incidents |
| v1 and v2 side by side in Grafana, as `admin` with the `GF_SECURITY_ADMIN_PASSWORD` | http://localhost:3001/d/booking-versions |
| API of the booking app | http://localhost:8080/docs |

`docker compose down` stops everything and keeps the data.

**Tests.** There are more than 1,000, and none of them calls a real LLM. They run in the containers. The same command works for `mcp-server`, `approval-service` and `app`:

```powershell
docker compose exec -T agent python -m pytest -q
```

The page is tested each time its image is built, and the two Go services, [controller](controller/README.md#tests) and [event-service](event-service/README.md#tests), have their own commands. This one checks the whole running system without an LLM, from a booking to an approved rollback and its timeline:

```powershell
pip install jsonschema pyyaml
python scripts/smoke_test.py
```

[Every push](.github/workflows/ci.yml) runs all of them on an empty machine.

## Project structure

| Folder | What it is | Status |
|---|---|---|
| [agent](agent/README.md) | The investigation, the pause for a person, and the check afterwards | Works |
| [mcp-server](mcp-server/README.md) | The 9 read-only tools and the runbook search | Works |
| [runbooks](runbooks/README.md) | 14 guides, written from failures that I really caused | Works |
| [approval-service](approval-service/README.md) | The only service that may act on a proposal | Works |
| [controller](controller/README.md) | Moves the users between v1 and v2, in Go | Works |
| [web](web/README.md) | The page where a person decides, the page of the live demo, and a public page with three recorded incidents | Works |
| [event-service](event-service/README.md) | Saves the events of all services, shows the timeline of an incident, and reads old events again, in Go | Works |
| [chaos](chaos/README.md) | Breaks the system on purpose, and attacks it | 22 faults and attacks, and a rush |
| [demo](demo/README.md) | One page with buttons to break the real system, for a GitHub Codespace | Works in a container like a Codespace. Not yet tried in a real one |
| [evals](evals/README.md) | Measures how often the agent is right, with recorded incidents | 12 of 36 incidents |
| [contracts](contracts/README.md) | The formats that the services share | Grows with them |
| [workloads/booking](workloads/booking/README.md) | The demo app. The agent is the product, not this | Works |
| [infra](infra) | Nginx, databases, metrics, logs and traces | Works |
| [network-analyzer](network-analyzer/README.md) | Reads the packets between the services, and tells a bad network from slow code | Works |
| [analytics](analytics/README.md) | dbt models | Not started |

## Next

1. **The public page goes online.** It is built, with three recorded incidents, so that nobody has to install anything to see the agent work.
2. **The final test.** 12 more incidents that stay hidden until the last run, and each one three times. Then a public benchmark.
3. **A sandbox** in the browser, where anyone can break their own copy.

Built by [Vishal Nishad](https://github.com/Vishal-Nishad).
