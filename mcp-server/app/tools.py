"""What each tool measures. They report facts and never say what the cause is."""
import asyncio
import json
import re
import time
from datetime import datetime, timezone

from mcp.server.mcpserver.exceptions import ToolError

from app.search import Runbooks
from app.sources import SourceDown, Sources

VERSIONS = {"v1": "app", "v2": "app-v2"}  # version: name of its container in the logs
REQUESTS = "reservation_api_requests_total"
LATENCY = "reservation_api_request_latency_seconds_bucket"
STARTED = "reservation_app_start_time_seconds"

MIN_REQUESTS = 30       # with fewer, one error changes the percentage too much
USUAL_MINUTES = 10      # three minutes can lie inside a rush, and then the rush looks normal
MAX_LOG_LINES = 1000    # read from Loki
MAX_GROUPS = 10         # shown to the model
MAX_EXAMPLE = 300       # characters
MAX_CHANGES = 20
LEVELS = ["INFO", "WARNING", "ERROR", "CRITICAL"]


def _clock(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%H:%M:%S")


def _percent(part: float | None, whole: float | None) -> float | None:
    return round(100 * (part or 0) / whole, 1) if whole else None


def _ms(seconds: float | None) -> int | None:
    return None if seconds is None else round(seconds * 1000)


# ---------- compare_versions ----------

async def compare_versions(sources: Sources, minutes: int) -> dict:
    def queries(offset: str) -> list[str]:
        w = f"[{minutes}m]{offset}"
        return [
            f"sum by (version) (increase({REQUESTS}{w}))",
            f'sum by (version) (increase({REQUESTS}{{status=~"5.."}}{w}))',
            f'sum by (version) (increase({REQUESTS}{{status=~"4.."}}{w}))',
            f"histogram_quantile(0.5, sum by (version, le) (increase({LATENCY}{w})))",
            f"histogram_quantile(0.95, sum by (version, le) (increase({LATENCY}{w})))",
        ]

    started, *numbers = await sources.values(STARTED, *queries(""), *queries(f" offset {minutes}m"))

    def summary(version: str, part: list[dict]) -> dict:
        requests, server, client, median, p95 = (p.get(version) for p in part)
        return {
            "requests": round(requests or 0),
            "server_error_percent": _percent(server, requests),
            "client_error_percent": _percent(client, requests),
            "median_ms": _ms(median) if requests else None,
            "p95_ms": _ms(p95) if requests else None,
        }

    versions, notes = {}, []
    for version in VERSIONS:
        now, before = summary(version, numbers[:5]), summary(version, numbers[5:])
        reachable = version in started
        versions[version] = {"reachable": reachable, "now": now, "before": before if before["requests"] else None}
        if not reachable:
            notes.append(f"{version} cannot be reached by monitoring right now.")
        if now["requests"] < MIN_REQUESTS:
            notes.append(f"{version} had only {now['requests']} requests. Under {MIN_REQUESTS} is too few to judge it.")
    return {"minutes": minutes, "until_utc": _clock(time.time()), "versions": versions, "notes": notes}


# ---------- query_metric ----------

METRICS = {
    "p95_ms": (1000, "histogram_quantile(0.95, sum by (version, le) (rate(" + LATENCY + "[{w}s])))"),
    "server_error_percent": (100, "sum by (version) (rate(" + REQUESTS + '{{status=~"5.."}}[{w}s])) '
                                  "/ sum by (version) (rate(" + REQUESTS + "[{w}s]))"),
    "requests_per_second": (1, "sum by (version) (rate(" + REQUESTS + "[{w}s]))"),
}


async def query_metric(sources: Sources, metric: str, minutes: int) -> dict:
    scale, query = METRICS[metric]
    notes = []
    if metric == "requests_per_second" and minutes < USUAL_MINUTES:
        minutes = USUAL_MINUTES
        notes.append(f"These are {minutes} minutes, because a shorter period does not show what is usual.")
    step = max(15, minutes * 60 // 12)
    end = time.time()
    found = await sources.series(query.format(w=max(60, step)), end - minutes * 60, end, step)

    digits = 0 if metric == "p95_ms" else 2
    series = {}
    for version in VERSIONS:
        series[version] = [
            [_clock(t), None if v is None else (round(v * scale, digits) if digits else round(v * scale))]
            for t, v in found.get(version, [])
        ]
        if not series[version]:
            notes.append(f"No data for {version}. That does not mean it is healthy.")
    return {"metric": metric, "minutes": minutes, "seconds_between_points": step, "series": series, "notes": notes}


# ---------- search_logs ----------

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
CHANGING_PARTS = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}|\d+")
# The first line after the last piece of code is the error itself. The last line of all can be only a link to a manual
ERROR_AFTER_CODE = re.compile(r"^  File .*\n(?:  .*\n)*(\S.*)", re.MULTILINE)


def _read_line(line: str) -> tuple[str | None, str | None, str]:
    """Give (level, version, text) for a JSON line from the app, or plain text from anything else."""
    try:
        data = json.loads(line)
        message = str(data["message"])
    except (ValueError, KeyError, TypeError):
        return None, None, line
    if data.get("path"):
        message += f" | {data.get('method')} {data['path']} {data.get('status')}"
    if data.get("exception"):
        crash = str(data["exception"]).strip()
        message += " | " + (ERROR_AFTER_CODE.findall(crash) or crash.splitlines()[-1:])[-1]
    return data.get("level"), data.get("version"), message


async def search_logs(sources: Sources, component: str, minutes: int, min_level: str,
                      version: str | None, contains: str | None) -> dict:
    if component != "booking" and version:
        raise ToolError("Only the booking component has versions. Leave version empty.")

    if component != "booking":
        selector = f'{{service="{component}"}}'
    elif version:
        selector = f'{{service="{VERSIONS[version]}"}}'
    else:
        selector = '{service=~"' + "|".join(VERSIONS.values()) + '"}'

    level_filter = ""
    if component == "booking":
        level_filter = ' | json level="level" | level=~"' + "|".join(LEVELS[LEVELS.index(min_level):]) + '"'
    text_filter = ""
    if contains:
        # (?i) ignores upper and lower case. Escaped and quoted, so it can only be searched for.
        text_filter = f" |~ {json.dumps('(?i)' + re.escape(contains), ensure_ascii=False)}"

    end = time.time()
    lines = await sources.log_lines(selector + text_filter + level_filter, end - minutes * 60, end, MAX_LOG_LINES)
    all_lines = await sources.log_count(f"sum(count_over_time({selector}[{minutes}m]))")

    groups: dict[tuple, dict] = {}
    for at, line in lines:
        level, line_version, text = _read_line(line)
        text = EMAIL.sub("<email>", text)
        group = groups.setdefault((level, line_version, CHANGING_PARTS.sub("#", text)), {
            "count": 0, "level": level, "version": line_version, "first": at, "last": at,
            "example": text[:MAX_EXAMPLE],
        })
        group["count"] += 1
        group["first"], group["last"] = min(group["first"], at), max(group["last"], at)

    biggest = sorted(groups.values(), key=lambda g: -g["count"])
    notes = []
    if all_lines == 0:
        notes.append(f"No logs at all arrived from {component} in this period. It may be stopped, or logging "
                     "may be broken. This is not proof that it is healthy.")
    elif contains and not lines:
        hidden = await sources.log_count(f"sum(count_over_time({selector}{level_filter}[{minutes}m]))")
        if hidden:
            notes.append(f"No line contains {contains!r}, but {hidden} other lines match everything else you asked "
                         "for. Search again without 'contains' to see them.")
    if component == "booking" and min_level == "ERROR":
        only_warnings = f'{selector} | json level="level" | level=~"WARNING"'
        hidden = await sources.log_count(f"sum(count_over_time({only_warnings}[{minutes}m]))")
        if hidden:
            notes.append(f"{hidden} WARNING lines are not shown. Use min_level WARNING to see them.")
    if len(lines) >= MAX_LOG_LINES:
        notes.append(f"Only the newest {MAX_LOG_LINES} matching lines were read. Use fewer minutes to see older ones.")
    return {
        "component": component, "minutes": minutes, "until_utc": _clock(end),
        "matching_lines": len(lines), "all_lines_in_period": all_lines,
        "groups": [{**g, "first": _clock(g["first"]), "last": _clock(g["last"])} for g in biggest[:MAX_GROUPS]],
        "groups_not_shown": max(0, len(biggest) - MAX_GROUPS),
        "notes": notes,
    }


# ---------- check_dependencies ----------

# For each one: the query that is 1 while it answers, and details that say how busy it is.
# Exporters measure Postgres and Redis, and RabbitMQ gives its own numbers.
DEPENDENCIES = {
    "postgres": ("pg_up", {
        "connections_used": "sum(pg_stat_activity_count)",
        "connections_allowed": "max(pg_settings_max_connections)",
        "sessions_waiting_for_a_lock": 'sum(pg_stat_activity_count{wait_event_type="Lock"}) or vector(0)',
        "longest_transaction_seconds": "max(pg_stat_activity_max_tx_duration)",
    }),
    "redis": ("redis_up", {
        "connected_clients": "max(redis_connected_clients)",
        "commands_per_second": "sum(rate(redis_commands_processed_total[1m]))",
        "memory_used_mb": "max(redis_memory_used_bytes) / 1048576",
    }),
    "rabbitmq": ('up{job="rabbitmq"}', {
        "messages_waiting": "sum(rabbitmq_queue_messages_ready)",
        "consumers": "sum(rabbitmq_consumers)",
    }),
}


async def check_dependencies(sources: Sources, minutes: int) -> dict:
    queries = []
    for up, details in DEPENDENCIES.values():
        queries += [f"min({up})", f"avg(avg_over_time({up}[{minutes}m]))", *details.values()]
    answers = iter([next(iter(found.values()), None) for found in await sources.values(*queries)])

    dependencies, notes = {}, []
    for name, (_, details) in DEPENDENCIES.items():
        up, share = next(answers), next(answers)
        numbers = {detail: next(answers) for detail in details}
        dependencies[name] = {
            "reachable_now": None if up is None else up == 1,
            "reachable_percent": None if share is None else round(100 * share, 1),
        }
        if up is None:
            notes.append(f"There is no monitoring data for {name}. This is not proof that it is healthy.")
        elif up == 1:  # numbers from before a stop would look like it still works
            dependencies[name].update({k: None if v is None else round(v, 1) for k, v in numbers.items()})
    notes.append("Measured by monitoring every 15 seconds, not by the booking app. A dependency can answer here and "
                 "still be slow or fail for the app. The booking logs show what the app sees.")
    return {"minutes": minutes, "until_utc": _clock(time.time()), "dependencies": dependencies, "notes": notes}


# ---------- get_deployments ----------

async def get_deployments(sources: Sources, minutes: int) -> dict:
    v2_percent, events = await sources.changes(minutes)
    now = time.time()

    def describe(event: dict) -> dict:
        at = datetime.fromisoformat(event["at"].replace("Z", "+00:00")).timestamp()
        when = {"at_utc": _clock(at), "minutes_ago": round((now - at) / 60)}
        if event["type"] == "start":
            return {"what": f"{event['version']} started", **when}
        # Who approved it and why stay out: a name is private, and the reason would be a ready answer
        return {"what": f"v2 share changed from {event['from_percent']}% to {event['to_percent']}%",
                "by": event["by"], **when}

    try:
        changes = [describe(e) for e in events]
    except (KeyError, ValueError, TypeError, AttributeError) as e:
        raise SourceDown("The canary controller", "unreadable reply") from e
    return {
        "minutes": minutes, "until_utc": _clock(now), "v2_percent_now": v2_percent,
        "changes": changes[:MAX_CHANGES], "changes_not_shown": max(0, len(changes) - MAX_CHANGES),
        "notes": ["A start can be a new release or only a restart. A new start can take 30 seconds to appear here."],
    }


# ---------- search_runbooks ----------

async def search_runbooks(runbooks: Runbooks, question: str) -> dict:
    found = await asyncio.to_thread(runbooks.search, question)
    return {
        "sections": [{"source": f.source, "runbook": f.title, "part": f.heading, "text": f.text} for f in found],
        "notes": ["This is advice from people who saw such problems before. It is not evidence, and it can be out of date.",
                  "These are the nearest parts, also when no runbook is about your question. Use only what fits your "
                  "measurements."],
    }
