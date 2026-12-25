# Far more requests than usual

v1 can answer about 75 requests in a second. When more come, they wait in line, and every answer gets later.

## Signs

- v1 gets many times the usual number of requests. With 450 users at once, half of the answers took more than 3 seconds, and the slowest took 6.
- v1 is slow and v2 is fast, because v2 gets only 10% of the requests. So v1 is not broken, it is only full.
- There are almost no errors, and the booking log looks normal. Every page answers, but late.
- Redis, Postgres and RabbitMQ still answer.
- Some seconds after the rush, every page is fast again.

## Confirm

1. Compare the number of requests in a second with that of an hour ago. The rise must come **before** the slow answers. The metrics count answers, not the requests that wait. So the number stops at about 75 for v1, also when far more users are waiting.
2. See who sends them. This counts the requests for each address in the Nginx log:

```powershell
docker compose logs --since 5m --no-log-prefix nginx | Select-String '^(\S+) - ' | Group-Object { $_.Matches[0].Groups[1].Value } | Sort-Object Count -Descending | Select-Object -First 5 Count, Name
```

3. Look at the pages they ask for. Real users read many different pages. A broken program asks for the same one again and again.

## Easy to confuse with

- **A lock in Postgres.** Then pages hang until they fail, and the number of requests falls. In a rush it rises, and no session waits for a lock.
- **A bad release.** That makes v2 slow. A rush makes v1 slow, because v1 gets most of the requests.
- **The system is slow for another reason,** and users press "reload". Then the slow answers came first, and more requests followed.
- **An attack.** Many refused logins or one account that reads the data of all guests is not a normal rise. Do not repair it as one: tell the person who is responsible for security.
- **A load test.** Ask the team first.

## Repair

End the rush:

- **One client sends too much:** Nginx already allows only 10 requests a second for each address on the public port. Make it stricter in `infra/nginx/nginx.conf` with a lower `rate`, then load the file again: `docker compose exec -T nginx nginx -s reload`
- **Many real users:** pause everything that can wait, such as reports and imports.

Do not restart v1 or v2. It does not help: while v1 starts again, v2 gets all requests and becomes slow too. In a test, 8 bookings then failed with HTTP 502, and the slowest answer took 8 seconds instead of 6.

## After the repair

- Some seconds after the rush, every page answers in less than a second. The measured numbers need 3 minutes, because they still contain the rush.
- If a page still hangs a minute after the rush, the cause is something else, such as a lock in Postgres.
- Set the limit back when the rise is over, or real users will get HTTP 429.
- Write down the highest number of requests in a second that worked well. It is the limit of this system today.
