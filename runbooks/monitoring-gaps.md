# The monitoring shows no data

Prometheus asks every part for its numbers. The exporters answer for Redis and Postgres. Alloy collects the logs and gives them to Loki.

## Signs

- There is no number at all for v1, v2, Redis, Postgres, RabbitMQ or Kafka, or the graphs in Grafana are empty.
- No log lines arrive from v1, v2 or Nginx, although users send requests.
- Nothing can be said about the system then. It may be healthy or broken.

## Confirm

1. http://localhost:9091/targets lists everything that Prometheus asks. `DOWN` means that this one gives no numbers.
2. See which part of the monitoring is stopped:

```powershell
docker compose ps -a prometheus loki alloy redis-exporter postgres-exporter
```

3. Ask v1 yourself, without the monitoring: `curl.exe http://localhost:8080/api/v1/units/`

## Easy to confuse with

- **The part itself is down.** "Redis does not answer" is a measurement, so the monitoring works. "No value for Redis" means that nobody measured.
- **No users.** A version without requests has no response times. That is normal at night.
- **A quiet log.** Postgres, Redis and RabbitMQ write almost nothing when all is well. But v1, v2 and Nginx write a line for every request, so silence there is a sign.

## Repair

```powershell
docker compose up -d prometheus loki alloy redis-exporter postgres-exporter
```

Do not change the booking system because of missing numbers. No rollback, and no restart.

If an exporter runs but gives nothing, its login may be wrong: `docker compose logs --tail 20 postgres-exporter`

## After the repair

- Prometheus asks every 15 seconds. Wait 3 minutes before you trust an average.
- Numbers from the time without Prometheus are lost. Log lines are not: when Alloy runs again, it sends what it missed.
- Then ask the first question again: is the booking system healthy? The gap could have hidden a real problem.
