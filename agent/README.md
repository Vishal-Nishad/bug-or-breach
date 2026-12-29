# Agent

LangGraph agent that investigates an incident, proposes a fix, waits for a person, and checks whether it helped. It can never change the system itself.

**Status:** working (Stage 2)

Give the running agent an incident, and approve or refuse at http://127.0.0.1:8098:

```powershell
docker compose exec agent python -m app.incident "Users say booking is slow"
```

The model chooses the tools. Two steps are done by the code, because the models skipped them when they thought that they already knew the cause:

- **It counts the requests** when the version that gets most of them is slow or fails. A rush of users leaves no error in the logs. The model sees these numbers only if there are far more requests than usual.
- **It searches the [runbooks](../runbooks/README.md)** when the logs show an error that still happens, or when there is such a rush. The model can also search them itself.

A runbook tells the agent where to look, but it is never accepted as evidence. The code never names a cause. That is the work of the model, and `app/diagnosis.py` checks it.

The command also prints the address of the trace in Jaeger. It shows every step, tool call and LLM call of the incident with its time, tokens and result, also in the other services. It has no prompts and no log text.

Only investigate, without approval and saved state:

```powershell
.venv\Scripts\python -m app.investigate "Users say booking is slow"
```

| Path | Purpose |
|---|---|
| `app/agent.py` | The investigation as a graph: choose a tool, collect, diagnose, check, propose |
| `app/after_proposal.py` | The rest of the graph: send, wait for a person, look whether it helped, report |
| `app/worker.py` | The service. Works on one investigation at a time, and continues after a restart |
| `app/store.py` | The list of investigations in Postgres |
| `app/approvals.py` | Client of the approval service. It has no function to approve |
| `app/diagnosis.py` | Normal code that refuses a diagnosis the evidence does not support |
| `app/evidence.py` | Connection to the MCP server |
| `app/incident.py` | Command: give the agent an incident and follow it |
| `app/investigate.py` | Command: only investigate. Saves each investigation in `runs/` |
| `app/tracing.py` | Everything about the spans: their names, and what may be in them |
| `app/llm.py` | The only code that calls the LLM provider: retries, limits, saved answers |
| `app/evaluate.py` | Investigates recorded incidents for the [evaluation](../evals/README.md). It does not know the right answers |
| `app/one_call.py` | Only for the comparison: one question to the LLM with all measurements, without an agent |
| `app/judge.py` | Another model reads every claim next to its measurement. Only in the evaluation |
| `app/check_llm.py` | Checks the real provider with 2 requests |
| `tests/` | Tests with a scripted model, no LLM calls. `test_worker.py` needs the database, so it runs only in the container |
