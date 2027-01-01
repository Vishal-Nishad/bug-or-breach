# The network between the services is bad

The programs work, but the way between them does not: packets get lost, connections break off, or everything arrives late. The programs notice only that they wait.

## Signs

- **Packets get lost.** Requests are slow, and there is no error in any log. Most are fast, but a part of them needs 0.2 to 1.5 seconds more, because the computer waits before it sends a lost packet again. If only v2 loses packets, only v2 is slow, exactly like a slow release.
- **Connections to Postgres break off.** Some requests fail with HTTP 500, on v1 and on v2, and others work in the same second. The error is `server closed the connection unexpectedly`.
- **The way to Redis is slow.** Rooms and bookings are slow on v1 and v2, the guest list is fast, and there is no error.
- Every program says about itself that it is healthy and fast.

## Confirm

1. The network numbers show it for each connection: `sent_again_percent` is usually 0. With 1 or more, packets get lost. `broken_off` counts connections that were cut.
2. Compare the time of the answer with what the program itself needs. Redis needs less than 1 ms for a command. When the answer takes 300 ms and Redis itself still needs less than 1, the time is lost on the way.
3. Ask from the other side: `docker compose exec -T nginx ping -c 100 -i 0.05 -q app-v2` must say `0% packet loss`. Then the same with `app`, to see if it is only one.
4. Connections that break off are in the logs of both sides. The booking log has `connection to server at "postgres", port 5432 failed: server closed the connection unexpectedly`, and the log of Postgres `could not receive data from client: Connection reset by peer`.

## Easy to confuse with

- **A slow release of v2.** Then no packet is sent again. With lost packets, all connections of v2 lose some, also those to Postgres and Redis, and nobody released anything. A rollback hides the problem, but does not repair it.
- **Redis or Postgres is slow or down.** Then its own time is high too, or it does not answer at all.
- **A wrong address or port in a new release.** Then only v2 is refused, always and at once, and v1 reaches the same service.
- **A restart or a new release.** Each start cuts the old connections once. Then `failed_in_last_2_minutes` is 0, and nothing is wrong with the network.
- **Too many requests.** Then no packet is lost, and the number of requests is far higher than before.

## Repair

A person must look at the network. A rollback, a restart of the app code or more memory does not help.

- Only one container has the problem: a restart gives it a new network. `docker compose restart app-v2`, and the same with `app` or `redis`. Users notice some seconds.
- For Postgres, `docker compose restart postgres` does the same, but every page fails for about 5 seconds. Ask first.
- Several containers have it at the same time: the computer or its Docker is the reason, and not one service.

## After the repair

- `ping` says `0% packet loss` again, and `sent_again_percent` is 0.
- The numbers need 3 minutes, because they still contain the time before.
- Bookings that failed with HTTP 500 were not saved, if the user got no confirmation. They must try again.
