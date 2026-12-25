# Bookings hang, because a transaction in Postgres holds a lock

Every booking locks the row of its room for a moment. If another transaction keeps that lock, the booking waits, and more bookings queue up behind it.

## Signs

- Booking gets no answer for a minute and then ends with HTTP 504. Reading works at first.
- Later every page gives HTTP 502, also reading. After a timeout, Nginx sends nothing to that version for 10 seconds, and soon both versions are blocked in this way.
- In the first minute, the numbers of v1 and v2 look good: no errors, fast answers. Only the number of requests falls, because a request that hangs is counted when it ends.

## Confirm

1. In Postgres, sessions wait for a lock, and one transaction has been open for a minute or more. In a healthy system both numbers are 0.
2. The Nginx log has `upstream timed out` and after that `no live upstreams`.
3. When 15 bookings wait in one version, they use all its connections. Then reading fails there too, with HTTP 500 after 30 seconds, and the booking log has `QueuePool limit of size 5 overflow 10 reached, connection timed out`.
4. Find the transaction that blocks the others. It is the oldest, with an empty `blocked_by`:

```powershell
docker compose exec -T postgres psql -U admin -d reservations -c "SELECT pid, pg_blocking_pids(pid) AS blocked_by, now() - xact_start AS open_for, application_name, state, left(query, 60) AS query FROM pg_stat_activity WHERE datname = 'reservations' AND xact_start IS NOT NULL AND pid <> pg_backend_pid() ORDER BY xact_start"
```

## Easy to confuse with

- **Nginx is broken.** It gives the 502, but it is not the cause. Ask v1 without Nginx, for example http://localhost:8080/api/v1/units/. If only Nginx is broken, it answers at once. With a lock and many bookings, it hangs there too after about a minute.
- **Postgres is down.** Then nothing can be read either, and v1 and v2 report errors.
- **A slow query.** It uses the processor and is `active` too, but nobody waits for it: no session has it in `blocked_by`.

## Repair

End the transaction that blocks the others, with its `pid` from the list:

```powershell
docker compose exec -T postgres psql -U admin -d reservations -c "SELECT pg_terminate_backend(12345)"
```

Its changes are undone. First look at its `query`: a big import or a change of the tables may be worth waiting for.

Do not restart v1 and v2. Their new requests would wait for the same lock.

## After the repair

- The waiting bookings finish within seconds. Some users gave up long ago, but their booking may be saved now.
- Nginx sends requests to both versions again after 10 seconds, and the 502 answers stop.
- Find the program that left the transaction open. Often it waits for a person or for another system between two SQL commands. The state `idle in transaction` shows this.
