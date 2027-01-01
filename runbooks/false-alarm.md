# Users complain, but every number is normal

An alert can be wrong, or the problem is already over. This guide helps you to be sure before you change anything.

## Signs

- v1 and v2 are fast and have almost no server errors.
- Redis, Postgres, RabbitMQ and Kafka answer, and nothing waits for a lock or in a queue.
- The booking log has no new warnings.

## Confirm

1. v1 and v2 each had at least 30 requests in the last 3 minutes. With fewer, the numbers say nothing.
2. Look at the last hour, not only at now. A peak that ended some minutes ago explains the alert: the problem is over.
3. Read the Nginx log for 429, 502 and 504. The app never sees these answers: `docker compose logs --since 10m nginx`
4. Do what the user did, for example a booking at http://localhost:8080/docs.

## Easy to confuse with

- **HTTP 409.** "Already reserved" is the right answer for a room that is taken. HTTP 400, 404 and 422 also refuse a wrong request correctly. Only HTTP 5xx is a failure of ours.
- **Requests that hang.** They are counted only when they end. So users wait while the numbers look good. The number of requests is then much lower than before.
- **Missing numbers.** Empty is not normal. It means that nobody measured.

## Repair

Change nothing. A rollback or a restart "to be safe" can start a new problem, and it hides the old one.

Ask the user for the time, the page and the `request_id` from the error message. With it you find the request in the log:

```powershell
docker compose logs --since 24h --no-log-prefix app app-v2 | Select-String "<request_id>"
```

## After the repair

- Look again after 10 minutes. Some problems come and go.
- Write down the time of the complaint and the numbers you saw. The next person can compare.
- If a rule raised the alarm for a normal state, change its limit. An alarm that is often wrong will be ignored when it is right.
