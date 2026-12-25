# Contracts

Shared formats for APIs, events, tool results and diagnoses.

**Status:** in progress (Stage 2)

| File | Used by |
|---|---|
| `diagnosis.schema.json` | The agent writes it. The approval service and the page read it, and later the evaluations |
| `controller.openapi.yaml` | API of the canary controller |
| `approval.openapi.yaml` | API of the approval service, used by the agent and the page |
