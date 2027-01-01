# The new release, v2, is slow or fails

v2 is the new release and gets about 10% of the requests. v1 is the stable release.

## Signs

- Only some users have a problem: about 1 request in 10 is slow or ends with HTTP 500. For all others everything is fine.
- v2 has more than 5% server errors, or its p95 is above 500 ms and also 3 times that of v1. (p95: 95 of 100 requests are faster than this.)
- v1 is normal in the same minutes.
- Often v2 was started, or got more traffic, shortly before.
- Or only v2 is refused by a service, and v1 reaches the same service. Then v2 has a wrong address or port in its settings. With a wrong port for Redis, its log has `Error 111 connecting to redis:6380. Connection refused.` The pages still work, because the app can do without Redis, but every request of v2 has to ask Postgres. Redis itself is fine.
- Or v2 does not run at all. Then users notice nothing, because Nginx sends their requests to v1. But v2 cannot be reached, and it has no new requests.

## Confirm

1. Compare v1 and v2 over the last 3 minutes. Each needs at least 30 requests, or nothing can be said.
2. Check that Redis and Postgres answer. Both versions use them.
3. Read the errors of v2: `docker compose logs --since 5m app-v2`. The last line of each crash names the reason.
4. A start of v2 just before the problem supports this cause. Alone it proves nothing.

## Easy to confuse with

- **A shared part fails.** Then v1 suffers too, and a rollback repairs nothing. But if only v2 logs errors about Redis or Postgres, that part is fine: v2 uses it in a wrong way, for example with a wrong address.
- **Only v1 is slow.** Then more requests come than it can answer. v2 stays fast, because it gets only 10% of them.
- **Too few requests.** With 10 requests, one error is already 10%.
- **v2 is only restarting.** Then it is back within a minute, with the same code.

## Repair

Send all users to v1: approve the rollback on the approval page, http://127.0.0.1:8098.

If the page does not work, tell the controller directly. The token is `CONTROLLER_TOKEN` in `.env`:

```powershell
$now = Invoke-RestMethod http://127.0.0.1:8096/v1/canary
$id = [guid]::NewGuid().ToString()
Invoke-RestMethod http://127.0.0.1:8096/v1/canary/rollback -Method Post -ContentType application/json `
  -Headers @{ Authorization = "Bearer <token>"; "Idempotency-Key" = $id } `
  -Body (@{ expected_version = $now.version; proposal_id = $id; approved_by = "<your name>" } | ConvertTo-Json)
```

Restarting v2 does not repair bad code.

## After the repair

- v2 gets 0% of the requests, and v1 stays fast although it now gets all of them.
- Wait 3 minutes before you judge. Measurements over the last minutes still contain the time before the rollback.
- v2 keeps running without users, so its logs are still there for whoever repairs it.
- Give v2 traffic again only with a repaired release, and start with 10%.
