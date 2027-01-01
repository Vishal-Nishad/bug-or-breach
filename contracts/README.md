# Contracts

Shared formats for APIs, events, tool results and diagnoses.

**Status:** working (Stage 3)

| File | Used by |
|---|---|
| `diagnosis.schema.json` | The agent writes it. The approval service, the page and the evaluation read it |
| `controller.openapi.yaml` | API of the canary controller |
| `approval.openapi.yaml` | API of the approval service, used by the agent and the page |
| `events.openapi.yaml` | API of the event service: the timeline of an incident, and the last tries to log in |
| `events.asyncapi.yaml` | Events in Kafka: `bookings.events` and `security.logins` from the booking app, `releases.events` from the controller, `agent.actions` from the agent and the approval service. The event service checks every message against it |

Every event is a CloudEvent 1.0 and has an ID. An event can arrive twice, always with the same ID, so a reader must ignore repeats. No event has a name or an address of a person. A login has only hashes that need a secret key.

The tests of each sender check its events against this format, and `scripts/smoke_test.py` does it with the running system.
