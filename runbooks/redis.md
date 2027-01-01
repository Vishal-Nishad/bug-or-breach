# Redis, the cache, is down or does not answer

Redis keeps a copy of the room list for 60 seconds, and remembers requests that were sent twice. The bookings themselves are in Postgres.

## Signs

- v1 and v2 get slow at the same moment. The room list needs 3 to 8 seconds and a booking 2 to 4. The guest list stays fast, because it does not use Redis.
- There are almost no errors. The app waits for Redis, gives up, and then works without it.

## Confirm

1. `docker compose exec -T redis redis-cli ping` must answer `PONG` at once. No answer at all is also a no.
2. The booking log of **both** versions has lines such as `[CACHE ERROR] Redis get failed (failing open to Postgres)`. "Failing open" means that the app goes on without this part. The lines are warnings, so a search for errors only does not show them.
   `Name or service not known` at the end means that Redis is stopped, and `Timeout` that it runs but does not answer.
3. The newest of these lines is less than a minute old.

## Easy to confuse with

- **A slow release of v2.** Then v1 stays fast, and nothing in the log is about Redis.
- **A release of v2 with a wrong address for Redis.** Then only v2 is slow, and only v2 logs these lines, with an address other than `redis:6379`. v1 uses the same Redis and stays fast. So Redis is fine, and v2 is the problem.
- **A lock in Postgres.** Then bookings hang for a minute, but the room list is fast.
- **A slow way to Redis.** Then nothing in the log is about Redis, and Redis itself needs less than 1 ms, but its answers take much longer to arrive. See [the guide for the network](network.md).
- **An outage that is over.** The warnings stay in the log. Compare the time of the last one with now.

## Repair

- Redis is stopped: `docker compose up -d redis`
- Redis runs but does not answer: `docker compose restart redis`
- It stops again: `docker compose logs --tail 50 redis` shows why.

A rollback of v2 does not help, because v1 needs the same Redis. Restarting the app is not needed: it connects again by itself.

## After the repair

- The room list answers in less than a second again. The measured numbers need 3 minutes, because they still contain the outage.
- No booking is lost, and the copy of the room list fills itself with the first request.
- While Redis was away, a request that was sent twice was not recognised. Postgres still refused a second booking for the same room and dates.
