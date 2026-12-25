# Canary controller (Go)

Splits traffic between v1 and v2, and rolls back a bad release.

**Status:** working (Stage 1). API: [controller.openapi.yaml](../contracts/controller.openapi.yaml)

- It writes a split file, Nginx reloads it, and the controller asks Nginx if the split is active. It has no access to Docker.
- Changing traffic needs `CONTROLLER_TOKEN`. Reading does not.
- `CANARY_MODE=advisory` only advises a rollback. `auto` rolls back when v2 fails twice in a row while v1 is healthy.

| File | Purpose |
|---|---|
| `canary.go` | The split, the history, and changes that never happen twice |
| `nginx.go` | Writes the split and waits for the confirmation |
| `rule.go` | The simple automatic rule |
| `api.go` | HTTP API |
| `tracing.go` | Adds the change to the trace of the incident |

Go is not needed on your computer. Run the tests from the repo root:

```powershell
docker run --rm -v "${PWD}/controller:/src" -v go-mod:/go/pkg/mod -w /src golang:1.26-alpine go test ./...
```
