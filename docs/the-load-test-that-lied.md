# The load test that passed for the wrong reason

A hotel booking API must never sell one room twice. This one had a database lock against that, and a test that sent 100 bookings for the same room at once. The test passed: 1 booking, 99 refusals.

The lock had never been tested. The server was handling the requests one at a time.

## Why the requests never overlapped

The booking endpoint was declared `async def`, but it used a normal, blocking database driver. Simplified:

```python
@router.post("/reservations/")
async def create_reservation(...):       # runs on the event loop
    unit = db.query(Unit).with_for_update()...   # blocks the event loop
```

FastAPI runs `async def` functions on a single event loop. While one of them waits for the database, nothing else runs. So 100 "parallel" requests formed a queue, and two of them were never inside the booking code together. The test would have passed without any lock.

## Then the server froze

A test that really overlapped did not fail. It hung, and so did the server. `pg_stat_activity` showed one session waiting for a lock held by a request that had **already been refused**:

1. Request A finds the room taken. It still holds the row lock until its cleanup runs.
2. Request B asks for the same lock and blocks, on the only event loop.
3. A's cleanup needs that event loop. A waits for B, and B waits for A.

Postgres normally detects a deadlock and ends it. It could not see this one, because half of the circle was inside Python.

## The fix, and the next limit

Removing one word fixed both problems. A plain `def` runs in FastAPI's thread pool, so one request can wait without stopping the others.

That exposed the next limit. With 100 bookings that did **not** conflict, the server stalled again:

- 15 finished bookings each held a database connection, and needed a thread to build the reply.
- 40 threads each waited for a database connection.

A bigger pool would only move that limit. The repair is to give the connection back before the reply is built.

At first I repaired only the two booking endpoints, where I had seen it. One day later, a rush of 250 users stalled the whole app through the other five. It needed 117 seconds after the last user had left. Now all seven endpoints work in the same way, and after the same rush the app is normal again in 2 seconds.

## Proving that the test works

| Test, 24 December 2026 | Result |
|---|---|
| 100 parallel bookings for one room | 1 success, 99 refusals, 1 row in the database |
| The same test with the lock removed | **7 bookings for one room**, so the test fails |
| 100 parallel bookings that do not conflict | 100 successes |
| 5 requests that must all be inside the booking code at the same moment | Pass. With the old code, this could never happen |

The second row is the important one. Later I added a Postgres exclusion constraint as a second layer, so today both the lock and the constraint must be removed before rooms are sold twice.

## What I took from it

- **A test that you have never seen fail proves nothing.** Remove the protection and check that the test notices.
- **Check that a concurrency test is concurrent.** A barrier that all requests must reach together does this directly.
- **Test success as well as conflict.** 99 refusals looked healthy, while 100 good bookings stalled the server.
- **A bug in one place is often in others too.** Search for the pattern, and not only for the place where it hurt.

Code: [the endpoint](../workloads/booking/app/api/endpoints.py), [the lock](../workloads/booking/app/crud/crud.py), [the tests](../workloads/booking/tests/concurrency/test_parallel_bookings.py)
