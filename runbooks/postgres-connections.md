# Postgres has no free connections

Postgres allows 100 connections at the same time. v1 and v2 use up to 15 each.

## Signs

- With few requests, users notice nothing, because the app keeps some connections open and uses them again.
- With more requests, or after a restart, the app needs new ones and is refused. Then v1 and v2 answer some requests with HTTP 500. Nginx soon takes both for broken, and every page gives HTTP 502.
- Other programs that want to connect are refused too.

## Confirm

1. The Postgres log shows it first: `docker compose logs --since 5m postgres` has `FATAL: sorry, too many clients already` or `remaining connection slots are reserved`.
2. The monitoring can say that Postgres answers, but give no number of connections. It needs a free connection too, so here a missing number is a sign.
3. See which program holds them:

```powershell
docker compose exec -T postgres psql -U admin -d reservations -c "SELECT usename, application_name, client_addr, state, count(*) FROM pg_stat_activity GROUP BY 1, 2, 3, 4 ORDER BY 5 DESC"
```

## Easy to confuse with

- **Postgres is down.** Then every request fails, not only those that need a new connection.
- **The app's own limit.** `QueuePool limit of size 5 overflow 10 reached` in the booking log means that one version uses all its 15. Postgres still has free ones. Usually the queries wait for a lock.

## Repair

End the connections of the program that holds too many. Here for the name `nightly-report`:

```powershell
docker compose exec -T postgres psql -U admin -d reservations -c "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE application_name = 'nightly-report'"
```

Then stop that program, or it takes them again. If `psql` is refused too, first stop something that you can spare, such as `docker compose stop app-v2`.

A higher limit is not a repair. It needs a restart and more memory, and the program will fill it again.

## After the repair

- With normal traffic, about 10 to 40 connections are in use.
- The Postgres log has no new `FATAL` lines, and the monitoring shows a number again.
- Find out why the program opened so many. It should use a small pool of connections, as the app does.
