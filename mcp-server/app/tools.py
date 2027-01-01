"""What each tool measures. They report facts and never say what the cause is."""
import asyncio
import json
import re
from datetime import datetime, timezone

from mcp.server.mcpserver.exceptions import ToolError

from app import security
from app.search import Runbooks
from app.sources import CRASH, Lines, SourceDown, Sources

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

    now = sources.now()
    started, *numbers = await sources.values(now, STARTED, *queries(""), *queries(f" offset {minutes}m"))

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
        latest, before = summary(version, numbers[:5]), summary(version, numbers[5:])
        reachable = version in started
        versions[version] = {"reachable": reachable, "now": latest, "before": before if before["requests"] else None}
        if not reachable:
            notes.append(f"{version} cannot be reached by monitoring right now.")
        if latest["requests"] < MIN_REQUESTS:
            notes.append(f"{version} had only {latest['requests']} requests. Under {MIN_REQUESTS} is too few to judge it.")
    return {"minutes": minutes, "until_utc": _clock(now), "versions": versions, "notes": notes}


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
    end = sources.now()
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


def _read_line(line: str, container: str | None) -> tuple[str | None, str | None, str]:
    """Give (level, version, text) for a JSON line from the app, or plain text from anything else."""
    try:
        data = json.loads(line)
        message = str(data["message"])
    except (ValueError, KeyError, TypeError):
        version = next((v for v, name in VERSIONS.items() if name == container), None)
        return "ERROR" if version and re.match(CRASH, line) else None, version, line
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

    services = (component,) if component != "booking" else (VERSIONS[version],) if version else tuple(VERSIONS.values())
    levels = tuple(LEVELS[LEVELS.index(min_level):]) if component == "booking" else ()
    end = sources.now()
    start = end - minutes * 60
    lines = await sources.log_lines(Lines(services, levels, contains), start, end, MAX_LOG_LINES)
    all_lines = await sources.log_count(Lines(services), start, end)

    groups: dict[tuple, dict] = {}
    for at, line, container in lines:
        level, line_version, text = _read_line(line, container)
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
        hidden = await sources.log_count(Lines(services, levels), start, end)
        if hidden:
            notes.append(f"No line contains {contains!r}, but {hidden} other lines match everything else you asked "
                         "for. Search again without 'contains' to see them.")
    compared = {}
    if version:  # errors in only one version, or in both? Without this, the answer looks the same
        other = next(v for v in VERSIONS if v != version)
        compared["other_version"] = {
            "version": other, "matching_lines": await sources.log_count(Lines((VERSIONS[other],), levels, contains), start, end)}
    if component == "booking" and min_level == "ERROR":
        hidden = await sources.log_count(Lines(services, ("WARNING",)), start, end)
        if hidden:
            notes.append(f"{hidden} WARNING lines are not shown. Use min_level WARNING to see them.")
    if len(lines) >= MAX_LOG_LINES:
        notes.append(f"Only the newest {MAX_LOG_LINES} matching lines were read. Use fewer minutes to see older ones.")
    return {
        "component": component, "minutes": minutes, "until_utc": _clock(end),
        "matching_lines": len(lines), **compared, "all_lines_in_period": all_lines,
        "groups": [{**g, "first": _clock(g["first"]), "last": _clock(g["last"])} for g in biggest[:MAX_GROUPS]],
        "groups_not_shown": max(0, len(biggest) - MAX_GROUPS),
        "notes": notes,
    }


# ---------- check_dependencies ----------

# For each one: the query that is 1 while it answers, and details that say how busy it is.
# Exporters measure Postgres and Redis, and RabbitMQ gives its own numbers. The exporter of Kafka gives nothing at all while
# Kafka is down, so there `up` is the only sign.
DEPENDENCIES = {
    "postgres": ("pg_up", {
        "ms_per_command": "1000 * sum(rate(pg_stat_statements_seconds_total[1m])) / sum(rate(pg_stat_statements_calls_total[1m]))",
        "connections_used": "sum(pg_stat_activity_count)",
        "connections_allowed": "max(pg_settings_max_connections)",
        "sessions_waiting_for_a_lock": 'sum(pg_stat_activity_count{wait_event_type="Lock"}) or vector(0)',
        "longest_transaction_seconds": "max(pg_stat_activity_max_tx_duration)",
    }),
    "redis": ("redis_up", {
        "ms_per_command": "1000 * sum(rate(redis_commands_duration_seconds_total[1m])) / sum(rate(redis_commands_total[1m]))",
        "connected_clients": "max(redis_connected_clients)",
        "commands_per_second": "sum(rate(redis_commands_processed_total[1m]))",
        "memory_used_mb": "max(redis_memory_used_bytes) / 1048576",
    }),
    "rabbitmq": ('up{job="rabbitmq"}', {
        "messages_waiting": "sum(rabbitmq_queue_messages_ready)",
        "consumers": "sum(rabbitmq_consumers)",
    }),
    "kafka": ('up{job="kafka"}', {
        "brokers": "max(kafka_brokers)",
        "messages_per_second": 'sum(rate(kafka_topic_partition_current_offset{topic!~"__.*"}[1m]))',
    }),
}


async def check_dependencies(sources: Sources, minutes: int) -> dict:
    queries = []
    for up, details in DEPENDENCIES.values():
        queries += [f"min({up})", f"avg(avg_over_time({up}[{minutes}m]))", *details.values()]
    now = sources.now()
    answers = iter([next(iter(found.values()), None) for found in await sources.values(now, *queries)])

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
            if numbers.get("connections_used", 0) is None:  # for example, because no connection is free for monitoring
                numbers = dict.fromkeys(numbers)  # `or vector(0)` gives 0 if nobody waits, and also if nobody could look
                notes.append(f"{name} answers, but its numbers could not be measured. This is not proof that it is healthy.")
            dependencies[name].update({k: None if v is None else round(v, 2 if k == "ms_per_command" else 1) for k, v in numbers.items()})
    notes.append("Measured by monitoring every 15 seconds, not by the booking app. A dependency can answer here and "
                 "still be slow or fail for the app. The booking logs show what the app sees.")
    return {"minutes": minutes, "until_utc": _clock(now), "dependencies": dependencies, "notes": notes}


# ---------- analyze_network ----------

# For each number of a link: the query, and by which one it is grouped. {w} is the period
NETWORK = {
    "opened": "increase(network_connections_opened_total[{w}])",
    "refused": 'increase(network_connections_failed_total{{why="refused"}}[{w}])',
    "no_answer": 'increase(network_connections_failed_total{{why="no_answer"}}[{w}])',
    "broken_off": "increase(network_connections_reset_total[{w}])",
    "packets": "increase(network_segments_total[{w}])",
    "sent_again": "increase(network_segments_resent_total[{w}])",
    "waiting": "network_questions_waiting",
    "tls": "increase(network_tls_handshakes_total[{w}])",
}
NETWORK_TIMES = {"open_ms": "network_open_seconds_bucket", "answer_ms": "network_answer_seconds_bucket"}
FAILED = ["refused", "no_answer", "broken_off"]
ONLY_IF_ANY = [*FAILED, "waiting"]
MIN_PACKETS = 100      # with fewer, one lost packet changes the percentage too much
LOST_PERCENT = 1       # inside this system it is usually 0


UNKNOWN = "increase(network_unknown_destination_sent_bytes_total[{w}])"


def _by(labels: str, query: str, more: str = "") -> str:
    """A sum for each group. `Sources` gives the numbers by the label "version", so the group is written into it."""
    names = [name.strip() for name in labels.split(",")]
    inside = f"sum by ({labels}{more}) ({query})"
    if more:
        inside = f"histogram_quantile({{q}}, {inside})"
    return f'label_join({inside}, "version", "|", {", ".join(json.dumps(name) for name in names)})'


async def analyze_network(sources: Sources, minutes: int) -> dict:
    w, link = f"{minutes}m", "from, to, port"
    count_by = lambda name, period: _by(link + (", outcome" if name == "tls" else ""), NETWORK[name].format(w=period))
    queries = [count_by(name, w) for name in NETWORK]
    queries += [_by(link, f"increase({metric}[{w}])", ", le").format(q=q) for metric in NETWORK_TIMES.values() for q in (0.5, 0.95)]
    queries += [_by("from, address, server_name", UNKNOWN.format(w=w)),
                _by("point", f"avg_over_time(network_capture_up[{w}])"), _by("point", f"increase(network_capture_missed_total[{w}])")]
    queries += [count_by(name, "2m") for name in (*FAILED, "tls")]  # a new release cuts old connections, and then it is over
    own = {name: details["ms_per_command"] for name, (_, details) in DEPENDENCIES.items() if "ms_per_command" in details}
    now = sources.now()
    *numbers, unknown, captured, missed, refused, no_answer, broken_off, handshakes = (answers := await sources.values(now, *queries, *own.values()))[:len(queries)]
    own = {name: next(iter(found.values()), None) for name, found in zip(own, answers[len(queries):])}
    counts = dict(zip(NETWORK, numbers))
    times = iter(numbers[len(NETWORK):])
    times = {name: {"median": next(times), "p95": next(times)} for name in NETWORK_TIMES}

    links, notes = [], [
        "open_ms is the time to open a connection. The two computers do that alone, so slow code cannot change it. answer_ms "
        "is the time from a question to the first byte of the answer: the network and the program together. own_ms is what "
        "Postgres or Redis itself needs for a command.",
        "sent_again_percent are packets that were lost on the way and sent again. Inside this system it is usually 0.",
        f"{', '.join(ONLY_IF_ANY[:-1])} count failed connections, and waiting counts questions without an answer now. They are "
        "shown only if there were any."]
    for name in sorted(counts["packets"]):
        count = {what: round(counts[what].get(name) or 0) for what in NETWORK if what != "tls"}
        if not any(count.values()):
            continue
        source, to, port = name.split("|")
        found = {"from": source, "to": to, "port": int(port), "connections_opened": count["opened"], "packets": count["packets"],
                 "sent_again_percent": _percent(counts["sent_again"].get(name), counts["packets"].get(name)),
                 **{what: count[what] for what in ONLY_IF_ANY if count[what]},
                 **{what: {q: _short_ms(values[q].get(name)) for q in ("median", "p95")} for what, values in times.items()}}
        if own.get(to) is not None:
            found["own_ms"] = round(own[to], 2)
        tls = {key.rpartition("|")[2]: round(value) for key, value in counts["tls"].items()
               if key.rpartition("|")[0] == name and round(value or 0)}
        if tls:
            found["encryption"] = {"worked": tls.pop("done", 0), "failed": tls}
        if tls or any(count[what] for what in FAILED):
            found["failed_in_last_2_minutes"] = (
                sum(round(recent.get(name) or 0) for recent in (refused, no_answer, broken_off))
                + sum(round(value or 0) for key, value in handshakes.items() if key.startswith(f"{name}|") and not key.endswith("|done")))
        links.append(found)
        if count["packets"] < MIN_PACKETS:
            notes.append(f"{source} to {to} had only {count['packets']} packets. Under {MIN_PACKETS} is too few to judge the losses.")
    for point, name in {"nginx": "nginx", **{f"booking-{v}": f"booking-{v}" for v in VERSIONS}}.items():
        share = captured.get(point)
        if share is None or share < 1:
            notes.append(f"The packets of {name} were captured for {round(100 * (share or 0))}% of the period. What is missing here "
                         "is not proof that nothing happened.")
        if round(missed.get(point) or 0):
            notes.append(f"At {name}, the capture itself missed {round(missed[point])} packets. The numbers can be a little too low.")
    lossy = [f"{link['from']} to {link['to']}" for link in links
             if link["packets"] >= MIN_PACKETS and (link["sent_again_percent"] or 0) >= LOST_PERCENT]
    if lossy:  # one lossy part shows up on every connection that it has, so the whole list says more than the worst one
        notes.append(f"{LOST_PERCENT}% or more of the packets were lost on {len(lossy)} of {len(links)} connections: {', '.join(lossy)}.")
    if any(link.get("failed_in_last_2_minutes") == 0 for link in links):
        notes.append("Where failed_in_last_2_minutes is 0, the failures are over. A start of v1 or v2 cuts its old connections once.")
    for link in links:
        others = {other["port"] for other in links if other["to"] == link["to"] and other["packets"] and not other.get("refused")}
        if link.get("refused") and others and link["port"] not in others:
            notes.append(f"{link['from']} is refused by {link['to']} on port {link['port']}. Others reach {link['to']} on port "
                         f"{' and '.join(map(str, sorted(others)))}.")
    return {"minutes": minutes, "until_utc": _clock(now), "links": links,
            "unknown_destinations": _destinations(unknown), "notes": notes}


def _destinations(unknown: dict[str, float | None]) -> list[dict]:
    """The largest first. Each one is an address that is not one of our services."""
    found = sorted(((key.split("|"), size) for key, size in unknown.items() if size), key=lambda item: -item[1])
    return [{"from": source, "address": address, "name_it_asked_for": name or None, "sent_kb": round(size / 1000, 1)}
            for (source, address, name), size in found[:MAX_GROUPS]]


def _short_ms(seconds: float | None) -> float | int | None:
    return None if seconds is None else round(seconds * 1000, 1) if seconds < 0.01 else round(seconds * 1000)


# ---------- get_security_activity ----------

async def get_security_activity(sources: Sources, minutes: int) -> dict:
    async def sent_out(now: float) -> list[dict]:
        unknown, = await sources.values(now, _by("from, address, server_name", UNKNOWN.format(w=f"{minutes}m")))
        return _destinations(unknown)
    return await security.activity(sources, minutes, _clock, sent_out)


# ---------- get_event_pipeline ----------

# What a new event passes: the outbox in the database, a topic in Kafka, and the event service that saves it. Emails go
# through RabbitMQ to the email worker instead. For each number: how the label with the topic is called, and the query.
# {w} is the period. Kafka gives -1 for a part of a topic that nobody has read yet
PIPELINE = {
    "waiting_in_outbox": ("destination", "booking_outbox_waiting"),
    "oldest_waits_seconds": ("destination", "booking_outbox_oldest_seconds"),
    "written_to_kafka": ("topic", "increase(kafka_topic_partition_current_offset[{w}])"),
    "not_read_yet": ("topic", 'clamp_min(kafka_consumergroup_lag{{consumergroup="event-service"}}, 0)'),
    "saved": ("topic", 'increase(event_service_messages_total{{result="new"}}[{w}])'),
    "failed": ("topic", 'increase(event_service_messages_total{{result="failed"}}[{w}])'),
}
EVENT_TOPICS = ("bookings.events", "security.logins", "agent.actions", "releases.events")
EMAILS = {"waiting_in_rabbitmq": "sum(rabbitmq_queue_messages_ready)", "taken_but_not_finished": "sum(rabbitmq_queue_messages_unacked)"}
PARTS = {"outbox-relay": 'min(up{job="outbox"})', "kafka": 'min(up{job="kafka"})', "event-service": 'min(up{job="event-service"})'}


async def get_event_pipeline(sources: Sources, minutes: int) -> dict:
    def whole(value: float | None) -> int | None:
        return None if value is None else round(value)

    now = sources.now()
    # The sources give one number for each "version". So the topic becomes the "version" here
    queries = [f'sum by (version) (label_replace({query.format(w=f"{minutes}m")}, "version", "$1", "{label}", "(.*)"))'
               for label, query in PIPELINE.values()]
    answers = await sources.values(now, *queries, *EMAILS.values(), *PARTS.values())
    by_topic = dict(zip(PIPELINE, answers))
    single = iter([next(iter(found.values()), None) for found in answers[len(PIPELINE):]])
    emails = {what: whole(by_topic[what].get("emails")) for what in ("waiting_in_outbox", "oldest_waits_seconds")}
    emails |= {what: whole(next(single)) for what in EMAILS}
    up = {part: next(single) for part in PARTS}
    # The outbox of the agent and of the controller is not measured here, so these two have no number for it
    topics = {topic: {what: whole(found[topic]) for what, found in by_topic.items() if topic in found} for topic in EVENT_TOPICS}
    notes = ["The way of an event: the outbox in the booking database, then outbox-relay sends it to Kafka, then event-service saves "
             "it. While something waits, nothing is lost. It only comes late. A few that wait for some seconds are normal.",
             "failed: event-service cannot save it, because its format is wrong, and puts it aside. The sender must be repaired.",
             "A number that is not here could not be measured. It is not 0."]
    if up["kafka"] == 0:
        notes.append("Kafka does not answer, so its own numbers are missing.")
    stopped = [part for part, value in up.items() if value is None]
    if stopped:
        notes.append(f"There is no monitoring data for {', '.join(stopped)}. This is not proof that it works.")
    return {"minutes": minutes, "until_utc": _clock(now), "answers_now": {part: None if value is None else value == 1 for part, value in up.items()},
            "events": topics, "emails": emails, "notes": notes}


# ---------- get_deployments ----------

async def get_deployments(sources: Sources, minutes: int) -> dict:
    v2_percent, events = await sources.changes(minutes)
    now = sources.now()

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
