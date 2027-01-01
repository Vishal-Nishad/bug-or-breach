# Somebody takes data

There are two ways: a stolen account reads everything that it may see, or a program in one of our servers sends data to an address outside.

## Signs

- No page is slow, nothing fails, and no user complains. So no alert comes from the app itself.
- **One account reads far more records than usual:** a receptionist reads about 1,700 in 2 minutes. A stolen account read 52,000 in the same time, page after page.
- **A server sends data to an unknown address:** the booking app talks only to Postgres, Redis, RabbitMQ and Nginx. Any other destination is wrong, also if its name looks harmless.

## Confirm

1. Compare the account with its own time before, and with other accounts. Everybody reads more on a busy day, but not one account 20 times more than all others.
2. Ask the owner of the account if they read all this. The most common harmless reason is an export.
3. For an unknown destination, look which program runs beside the app: `docker compose top app`. Usually there is only `uvicorn` with its helpers.
4. Look at the last releases. A new library can also send data out, for example for statistics.

## Easy to confuse with

- **A report or an export** that the hotel itself makes. Then the owner of the account knows about it.
- **A rush.** Then many accounts read more, not one.
- **Many failed logins** are an attack on the login. It often comes first, and the account that reads everything was opened there.

## Repair

- One account reads too much: close it. Its sessions end at once, and the reader gets HTTP 401: `docker compose exec app python -m app.suspend <account>`
- A server sends data out: block the address in this container. The app keeps running, and users notice nothing:

```powershell
docker run --rm --network container:bug-or-breach-app-1 --cap-add NET_ADMIN alpine:3.22 sh -c "apk add -q iptables && iptables -I OUTPUT -d <address> -j REJECT"
```

- Then find out how the program came in, before you do anything else with this container. A restart ends the program, but it also takes the block away, and what the program had in memory is gone.

## After the repair

- The account reads nothing more, and `sent_kb` to the unknown address does not grow.
- Write down which data left, and when. For data of guests, the law gives only a short time to report it.
- Open the account again with `docker compose exec app python -m app.suspend <account> --undo` only when its owner is safe. The stolen password still works then, so for a receptionist it is better to make a new account.
