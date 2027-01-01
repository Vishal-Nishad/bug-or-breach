# Postgres is down

Postgres holds all rooms, guests and bookings. Without it, v1 and v2 can answer nothing.

## Signs

- Every page fails, on v1 and on v2: rooms, guests and bookings. The answer is HTTP 500 after about 4 seconds.
- It starts for everybody in the same second.

## Confirm

1. `docker compose ps -a postgres` does not say `Up ... (healthy)`.
2. The booking log has `could not translate host name "postgres"` when the container is stopped. With `connection to server at "postgres", port 5432 failed: Connection refused` or `the database system is starting up` it runs, but Postgres does not accept anybody yet.
3. The reason is in its own log: `docker compose logs --tail 50 postgres`

## Easy to confuse with

- **Postgres has no free connections.** Then it runs and is healthy, and its log says `too many clients already`.
- **Connections to Postgres break off on the way.** Then only some requests fail, the booking log ends with `server closed the connection unexpectedly`, and Postgres is healthy. See [the guide for the network](network.md).
- **Kafka or RabbitMQ is down.** Then every page works, and only emails and events are late.
- **Nginx has no version to send to.** Then users see HTTP 502, not 500, and the booking log has no new lines at all.

## Repair

Start it: `docker compose up -d postgres`. It is ready after about 10 seconds. v1 and v2 connect again by themselves.

If it stops again, read its log before you try anything else:

- `No space left on device`: make room on the disk first.
- `database system was not properly shut down; automatic recovery in progress`: it repairs itself. Wait, and do not restart it.

**Never** run `docker compose down -v` or delete the volume `postgres_data`. That deletes all bookings.

## After the repair

- Rooms, guests and bookings answer again within some seconds.
- Every booking that a user saw as confirmed is still there, because Postgres writes it to the disk before it answers.
- Bookings that failed with HTTP 500 were not saved. The users must try again.
- The agent keeps its own notes in the same Postgres. So it could not investigate during the outage, and it goes on now.
