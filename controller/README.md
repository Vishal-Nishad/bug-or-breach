# Canary controller (Go)

Splits traffic between v1 and v2, and rolls back a bad release.

**Status:** working (Stage 1). API: [controller.openapi.yaml](../contracts/controller.openapi.yaml)

- It writes a split file, Nginx reloads it, and the controller asks Nginx if the split is active. It has no access to Docker.
- Every version start and every traffic change becomes an event in the Kafka topic `releases.events`. The change is saved first and sent afterwards. So the controller also works without Kafka, and sends the missing events later.
- Changing traffic needs `CONTROLLER_TOKEN`. Reading does not.
- `CANARY_MODE=advisory` only advises a rollback. `auto` rolls back when v2 fails twice in a row while v1 is healthy.

| File | Purpose |
|---|---|
| `canary.go` | The split, the history, and changes that never happen twice |
| `nginx.go` | Writes the split and waits for the confirmation |
| `rule.go` | The simple automatic rule |
| `api.go` | HTTP API |
| `kafka.go` | Sends the events, in the right order and until Kafka has them |
| `tracing.go` | Adds the change to the trace of the incident |

## Give v2 its traffic back

After a rollback, v2 gets nothing. This gives it 10% again. Run it from the repo root:

```powershell
$token = ((Get-Content .env) -match '^CONTROLLER_TOKEN=')[0].Split('=', 2)[1]
$now = Invoke-RestMethod http://127.0.0.1:8096/v1/canary
$change = @{ v2_percent = 10; expected_version = $now.version; proposal_id = "by-hand-$(New-Guid)"; approved_by = 'me' }
$headers = @{ Authorization = "Bearer $token"; 'Idempotency-Key' = "$(New-Guid)" }
Invoke-RestMethod http://127.0.0.1:8096/v1/canary/weight -Method Post -Headers $headers -ContentType 'application/json' -Body ($change | ConvertTo-Json)
```

`expected_version` protects a change that somebody else made in the meantime: then the controller refuses with 409.

## Tests

Go is not needed on your computer. Run them from the repo root:

```powershell
docker run --rm -v "${PWD}/controller:/src" -v go-mod:/go/pkg/mod -w /src golang:1.26-alpine go test ./...
```
