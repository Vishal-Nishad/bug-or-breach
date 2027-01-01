# Many logins fail

Either somebody tries stolen passwords, or our own login is broken. Both look the same at first: far more failed logins than usual. The difference is who fails, and on which version.

## Signs

- About 5 of 100 logins fail on a normal day, because people mistype. Now it is far more.
- Nothing is slow, and there are no server errors. For the app, a refused login is a right answer. Only the share of client errors goes up.
- **Somebody tries stolen passwords:** a few addresses try hundreds of accounts, most of them once, and nearly all fail. Some succeed, because people use one password for many websites. It happens on v1 and v2 alike.
- **A broken release:** all or most logins fail on v2 and nearly none on v1. Each one is a normal user with an address of their own.

## Confirm

1. The numbers about logins show the addresses with the most failed accounts. A person has 1 or 2. More than 5 from one address is not a person.
2. Compare the versions. If only v2 refuses passwords, and v1 accepts the same people, the release is wrong.
3. `opened_accounts` says how many accounts the address got into. If it is not 0, the attack has worked, and those people need help.
4. See which accounts one address has opened:

```powershell
docker compose exec -T postgres psql -U admin -d events -c "SELECT DISTINCT event #>> '{data,account_id}' AS account FROM events WHERE event #>> '{data,source}' = '<address>' AND event #>> '{data,outcome}' = 'succeeded'"
```

## Easy to confuse with

- **A rush.** Then all kinds of requests go up, not only logins, and the passwords are right.
- **A forgotten password.** Then one account fails several times, from one address.
- **An office with one address.** Then most of its logins succeed.

## Repair

- Somebody tries many passwords: stop it with a limit. Each address may then log in only 6 times a minute, and normal guests do not notice it. The change works within 2 seconds:

```powershell
docker compose exec -T nginx sh -c "echo 'limit_req zone=logins burst=5 nodelay;' > /etc/nginx/limits/logins.conf"
```

- Then close every account that was opened. Its sessions end at once: `docker compose exec app python -m app.suspend <account>`
- A broken release: approve the rollback on the approval page, http://127.0.0.1:8098. A limit would only lock out more real users.

## After the repair

- The addresses of the attacker get HTTP 429 for almost every try, and the number of failed logins falls. Real users still get in.
- An attacker can change the address. Look again after 10 minutes.
- Talk to the owners of the closed accounts before you open one again with `python -m app.suspend <account> --undo`. The stolen password still works then, and the app cannot change a password yet.
- Switch the limit off when it is over: write an empty file with `docker compose exec -T nginx sh -c ": > /etc/nginx/limits/logins.conf"`. A new Nginx container also starts without it.
