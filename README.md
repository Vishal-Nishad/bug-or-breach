# BugOrBreach

### AI Incident Response Agent for Distributed Systems

*Is your system broken or under attack? An AI agent finds the cause, shows the evidence and proposes a fix for human approval.*

> **Status: in development.**

## How it will work

1. A release, dependency, network fault or attack breaks the demo system.
2. The agent collects evidence from metrics, logs, releases, packets and logins.
3. It names the most likely cause and proposes a fix.
4. A human approves, and the system recovers.

## Project structure

| Folder | Purpose | Status |
|---|---|---|
| `workloads/booking` | Demo booking service that we break | 
| `infra` | Nginx, PostgreSQL, Prometheus, Grafana, OpenTelemetry | Working |
| `agent` | LangGraph investigation agent | Not started |
| `mcp-server` | Read-only tools for the agent | Not started |
| `controller` | Go canary controller | Not started |
| `event-service` | Go Kafka consumer and incident replay | Not started |
| `approval-service` | Carries out approved actions | Not started |
| `network-analyzer` | Packet and connection analysis | Not started |
| `evals` | Failure scenarios and results | Not started |
| `runbooks` | Guides the agent searches | Not started |
| `chaos` | Scripts that break our own system | Not started |
| `web` | Approval page and public sandbox | Not started |
| `contracts` | Shared formats | Not started |
| `analytics` | dbt models | Not started |

## Run it locally

You need Docker Desktop. On Windows PowerShell, from this folder:

```powershell
Copy-Item .env.example .env        # then change the passwords
.\scripts\generate-dev-certs.ps1   # creates local HTTPS certificates
docker compose up -d --build
```

| Page | Address |
|---|---|
| API docs | http://localhost:8080/docs |
| Through Nginx | https://localhost |
| Grafana | http://localhost:3001 |
| Prometheus | http://localhost:9091 |
| Load tests | http://localhost:8090 |

Stop it with `docker compose down`.
