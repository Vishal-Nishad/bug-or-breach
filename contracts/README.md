# Contracts

Shared formats for APIs, events, tool results and diagnoses.

**Status:** in progress (Stage 2)

| File | Used by |
|---|---|
| `diagnosis.schema.json` | The agent writes it. The approval service, the page and the evaluation read it |
| `controller.openapi.yaml` | API of the canary controller |
| `approval.openapi.yaml` | API of the approval service, used by the agent and the page |
| `events.asyncapi.yaml` | Events in Kafka: `bookings.events` from the booking app, `releases.events` from the controller |

Every event is a CloudEvent 1.0 and has an ID. An event can arrive twice, always with the same ID, so a reader must ignore repeats. No event has a name or an address of a person.

`scripts/smoke_test.py` makes real events and checks them against this format.
