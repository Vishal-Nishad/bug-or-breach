# Nginx refuses requests: HTTP 502, 504, 429 or a certificate warning

Every request of a user goes through Nginx before it reaches v1 or v2.

## Signs

- **HTTP 502:** Nginx found no version that answers.
- **HTTP 504:** the app needed more than 60 seconds.
- **HTTP 429:** one client sent more than 10 requests in a second. Nginx keeps no reserve, so even two requests at the same moment are too many.
- **A warning in the browser** that the connection is not private: the certificate is too old, or nobody trusts it. Nobody gets in over HTTPS then, and the network numbers count `certificate_expired`.
- The numbers of v1 and v2 look normal, because refused requests never reach them.

## Confirm

1. The Nginx log names the reason: `docker compose logs --since 5m nginx`

   | Text in the log | Answer to the user |
   |---|---|
   | `limiting requests` | 429 |
   | `could not be resolved`, `connect() failed`, `no live upstreams` | 502 |
   | `upstream timed out` | 504 |

2. Ask v1 without Nginx: `curl.exe http://localhost:8080/api/v1/units/`
3. Ask like a browser that trusts our certificate: `curl.exe --ssl-no-revoke --cacert infra\nginx\certs\booking.crt https://localhost/`. It must answer with a welcome, and not with an error about the certificate.
4. See when the certificate in the folder ends: `(Get-PfxCertificate infra\nginx\certs\booking.crt).NotAfter`

## Easy to confuse with

- **The app itself fails.** HTTP 500 comes from v1 or v2, never from Nginx.
- **A lock in Postgres.** Bookings hang, Nginx gives up on both versions, and then even reading gives 502. Nginx is only the messenger.
- **The normal warning on a laptop.** Our certificate is made by ourselves, so every browser warns about it. That is no failure.

## Repair

- **502, and v1 or v2 is stopped:** `docker compose up -d app app-v2`
- **504:** find out why the app is slow. A restart of Nginx does not help.
- **429 for a real user:** allow short peaks in `infra/nginx/nginx.conf` with `limit_req zone=api_limit burst=20 nodelay;`, then load the file again.
- **Certificate:** `.\scripts\generate-dev-certs.ps1` makes a new one. Nginx loads it by itself within some seconds.

Nginx reads `nginx.conf` only when you tell it: `docker compose exec -T nginx nginx -t`, and if that says "successful", `docker compose exec -T nginx nginx -s reload`. Users notice nothing.

## After the repair

- https://localhost/api/v1/units/ answers with HTTP 200.
- The Nginx log has no new `[error]` lines.
- A certificate of ours is valid for 365 days. Write the next date into a calendar.
