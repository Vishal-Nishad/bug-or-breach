# Approval service

Shows the agent's proposals to a person, and carries out the approved ones through the canary controller. It is the only service that can act on a proposal.

**Status:** working (Stage 2). API: [approval.openapi.yaml](../contracts/approval.openapi.yaml)

- The agent's token can send proposals and read them. It can never approve.
- A person logs in on the [page](../web/README.md). A proposal expires after 10 minutes.
- An approved action happens once, even after two clicks, a crash or a lost answer.
- Only `rollback` and `reduce_canary` are carried out. For the other actions, a person does the repair.
- Every change of a proposal is also an event for the [event service](../event-service/README.md). It says "a person" or "the agent", never a name.

| Path | Purpose |
|---|---|
| `app/approvals.py` | What may be approved, and what happens after a decision |
| `app/store.py` | Proposals and their history in Postgres |
| `app/outbox.py` | The events about a proposal. They are saved together with the change, and `approval-relay` sends them to Kafka |
| `app/controller.py` | The only code that calls the canary controller |
| `app/auth.py` | The agent's token, and the login for people |
| `app/main.py` | The HTTP API |
| `app/tracing.py` | Adds the approved action to the trace of the incident, also after a crash |

```powershell
docker compose exec -T approval-service python -m pytest -q
```
