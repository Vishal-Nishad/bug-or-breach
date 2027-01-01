# Agent

LangGraph agent that investigates an incident, proposes a fix, waits for a person, and checks whether it helped. It can never change the system itself.

**Status:** working (Stage 3)

Give the running agent an incident, and approve or refuse at http://127.0.0.1:8098:

```powershell
docker compose exec agent python -m app.incident "Users say booking is slow"
```

The model chooses the tools. Three steps are done by the code, because the models skipped them when they thought that they already knew the cause:

- **It counts the requests** when the version that gets most of them is slow or fails. A rush of users leaves no error in the logs. The model sees these numbers only if there are far more requests than usual.
- **It looks at the network, the logins and the way of the events** after every comparison of the versions. These problems often leave no error in the logs, and packet loss looks exactly like a slow release. The model sees an answer only if something in it is unusual.
- **It searches the [runbooks](../runbooks/README.md)** when the logs show an error that still happens, or when one of the two steps above found something. The model can also search them itself.

A runbook tells the agent where to look, but it is never accepted as evidence. The code never names a cause. That is the work of the model, and `app/diagnosis.py` checks it.

## What the check refuses

A person decides about a proposal with the evidence next to it. So before that, normal code compares the diagnosis with the results of the tools:

- **Numbers.** Every number in a claim must be in the result that it names. Rounding is allowed. "Above 2,000" is allowed if it is true and close to the measured number.
- **The cause.** Each cause needs a result that can show it. An attack needs `get_security_activity`, a bad network needs `analyze_network`.
- **The part.** For a bad network, the part must be an end of *every* bad connection. If v1 and v2 both lose packets to Postgres and to Nginx, no single part explains that, and the right answer is `none`.
- **The way.** An email never passes Kafka, and an event never passes RabbitMQ. So if only emails wait, Kafka is not the reason.
- **The dependency.** Postgres, Redis, RabbitMQ or Kafka is not to blame if another one of them does not work, or if the connections to it already fail on their way.
- **What is usual.** "Far more requests" needs at least three earlier moments with users. Otherwise the start of the traffic looks like a rush. And while an attack is visible, a rush is not accepted.
- **Two problems that look the same.** Slow code and lost packets both make v2 slow. So a bad release is refused while the network of v2 is bad. And a program that does not run also has failed connections. So the network is not blamed for the connections of a part that does not answer the monitoring either.
- **The action.** Closing an account needs an account that read far too much. Blocking an address needs a server that sends data there. A limit for all requests is never the answer to an attack.
- **The opposite.** "No fault" is refused while something unusual is in the results. "Not an attack" is left out if the model never looked at the logins.

If a diagnosis is refused twice, the answer is `unknown`, and a person must look.

The command also prints the address of the trace in Jaeger. It shows every step, tool call and LLM call of the incident with its time, tokens and result, also in the other services. It has no prompts and no log text.

The agent also reports when an incident opens, when it has a diagnosis, and when the incident closes. It saves these events in its own database, together with its work. It cannot reach Kafka, so [agent-relay](../event-service/README.md) sends them. The event service shows them as a timeline.

Only investigate, without approval and saved state:

```powershell
.venv\Scripts\python -m app.investigate "Users say booking is slow"
```

| Path | Purpose |
|---|---|
| `app/agent.py` | The investigation as a graph: choose a tool, collect, diagnose, check, propose |
| `app/after_proposal.py` | The rest of the graph: send, wait for a person, look whether it helped, report. After an attack or with events that wait, it asks the tool again that showed the problem |
| `app/worker.py` | The service. Works on one investigation at a time, and continues after a restart |
| `app/store.py` | The list of investigations in Postgres |
| `app/outbox.py` | The events about an incident. They have only IDs and fixed words, never the text of the alert |
| `app/approvals.py` | Client of the approval service. It has no function to approve |
| `app/diagnosis.py` | Normal code that refuses a diagnosis the evidence does not support |
| `app/evidence.py` | Connection to the MCP server |
| `app/incident.py` | Command: give the agent an incident and follow it |
| `app/investigate.py` | Command: only investigate. Saves each investigation in `runs/` |
| `app/tracing.py` | Everything about the spans: their names, and what may be in them |
| `app/llm.py` | The only code that calls the LLM provider: retries, limits, saved answers |
| `app/evaluate.py` | Investigates recorded incidents for the [evaluation](../evals/README.md). It does not know the right answers |
| `app/one_call.py` | Only for the comparison: one question to the LLM with all measurements, without an agent |
| `app/every_answer.py` | Gives the evidence check every possible answer, without an LLM. Only in the evaluation |
| `app/judge.py` | Another model reads every claim next to its measurement. Only in the evaluation |
| `app/check_llm.py` | Checks the real provider with 2 requests |
| `tests/` | Tests with a scripted model, no LLM calls. `test_worker.py` needs the database, so it runs only in the container |
