"""Every test talks to the server as a real MCP client would. Prometheus and Loki are faked."""
import asyncio
import json
import time

import httpx
import pytest
from mcp import Client

from app.search import Found
from app.server import build_server
from app.sources import SourceDown, Sources


def prom(result):
    return httpx.Response(200, json={"status": "success", "data": {"result": result}})


def by_version(**values):
    return prom([{"metric": {"version": v}, "value": [0, str(x)]} for v, x in values.items()])


def app_log(message, level="WARNING", version="v1", at=1_000, **extra):
    line = json.dumps({"level": level, "version": version, "message": message, **extra})
    return [str(at * 10**9), line]


class FakeRunbooks:
    found = [Found("redis.md#confirm", "Redis is down", "Confirm", "Ask Redis for a PONG.", 0.6)]

    def search(self, question):
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


class Fake:
    """Answers queries by the first rule whose text appears in the query."""

    def __init__(self):
        self.rules, self.asked, self.runbooks = [], [], FakeRunbooks()

    def on(self, text, reply):
        self.rules.append((text, reply))
        return self

    def logs(self, *lines, seen=None, **labels):
        self.on("count_over_time", prom([{"metric": {}, "value": [0, str(len(lines) if seen is None else seen)]}]))
        return self.on("{service", prom([{"stream": labels, "values": list(lines)}]))

    def __call__(self, request):
        params = dict(request.url.params)
        self.asked.append(params)
        for text, reply in self.rules:
            if text in params.get("query", str(request.url)):
                if isinstance(reply, Exception):
                    raise reply
                return reply
        return prom([])

    def call(self, tool, **arguments):
        async def run():
            http = httpx.AsyncClient(transport=httpx.MockTransport(self))
            server = build_server(Sources("http://prom", "http://loki", "http://controller", "http://events", http), self.runbooks)
            async with Client(server) as client:
                return await client.call_tool(tool, arguments)
        return asyncio.run(run())

    def data(self, tool, **arguments):
        result = self.call(tool, **arguments)
        assert not result.is_error, result.content
        return result.structured_content


@pytest.fixture
def fake():
    return Fake()


# ---------- What the agent is allowed to do ----------

def test_there_are_exactly_nine_tools_and_all_are_read_only(fake):
    async def run():
        server = build_server(Sources("http://prom", "http://loki", "http://controller", "http://events"), fake.runbooks)
        async with Client(server) as client:
            return (await client.list_tools()).tools
    tools = asyncio.run(run())
    assert sorted(t.name for t in tools) == ["analyze_network", "check_dependencies", "compare_versions",
                                              "get_deployments", "get_event_pipeline", "get_security_activity", "query_metric", "search_logs", "search_runbooks"]
    for tool in tools:
        assert tool.annotations.read_only_hint is True and tool.annotations.destructive_hint is False
        assert len(tool.description) > 60


@pytest.mark.parametrize("tool, arguments", [
    ("compare_versions", {"minutes": 100000}),
    ("query_metric", {"metric": "up{job='x'}"}),
    ("search_logs", {"component": "oneapp"}),
    ("get_security_activity", {"minutes": 60}),
    ("delete_logs", {}),
])
def test_requests_outside_the_rules_are_refused(fake, tool, arguments):
    assert fake.call(tool, **arguments).is_error
    assert fake.asked == []


@pytest.mark.parametrize("tool, arguments, source", [
    ("compare_versions", {}, "Prometheus"), ("query_metric", {"metric": "p95_ms"}, "Prometheus"),
    ("get_deployments", {}, "The canary controller"), ("search_logs", {}, "Loki"), ("analyze_network", {}, "Prometheus"),
    ("get_event_pipeline", {}, "Prometheus"), ("get_security_activity", {}, "The event service"),
])
def test_a_broken_source_is_an_error_and_not_an_empty_answer(fake, tool, arguments, source):
    result = fake.on("", httpx.ConnectError("refused")).call(tool, **arguments)
    assert result.is_error
    assert f"{source} did not answer" in result.content[0].text
    assert "says nothing about the health" in result.content[0].text


def test_a_source_that_answers_with_an_error_is_also_an_error(fake):
    assert fake.on("", httpx.Response(503, text="overloaded")).call("compare_versions").is_error


# ---------- compare_versions ----------

def healthy_versions(fake, **p95):
    fake.on("start_time", by_version(v1=1, v2=1))
    fake.on('status=~"5.."', by_version(v1=0, v2=5))
    fake.on('status=~"4.."', by_version(v1=9, v2=0))
    fake.on("0.95", by_version(**p95))
    fake.on("0.5,", by_version(v1=0.02, v2=0.03))
    return fake.on("requests_total", by_version(v1=900, v2=100))


def test_compare_versions_shows_both_versions_side_by_side(fake):
    versions = healthy_versions(fake, v1=0.06, v2=1.95).data("compare_versions")["versions"]
    assert versions["v1"]["now"] == {
        "requests": 900, "server_error_percent": 0.0, "client_error_percent": 1.0, "median_ms": 20, "p95_ms": 60}
    assert versions["v2"]["now"]["p95_ms"] == 1950 and versions["v2"]["now"]["server_error_percent"] == 5.0
    assert versions["v1"]["before"]["requests"] == 900


def test_a_version_that_cannot_be_reached_is_shown(fake):
    fake.on("start_time", by_version(v1=1)).on("requests_total", by_version(v1=100))
    data = fake.data("compare_versions")
    assert data["versions"]["v2"]["reachable"] is False
    assert data["versions"]["v2"]["now"]["requests"] == 0
    assert any("v2 cannot be reached" in note for note in data["notes"])


def test_no_requests_gives_no_numbers_instead_of_perfect_numbers(fake):
    fake.on("start_time", by_version(v1=1, v2=1)).on("0.95", by_version(v1="NaN", v2="NaN"))
    now = fake.on("requests_total", by_version(v1=0, v2=0)).data("compare_versions")["versions"]["v1"]["now"]
    assert now["p95_ms"] is None and now["server_error_percent"] is None


def test_too_little_traffic_is_pointed_out(fake):
    fake.on("start_time", by_version(v1=1, v2=1)).on("requests_total", by_version(v1=500, v2=12))
    assert any("v2 had only 12 requests" in note for note in fake.data("compare_versions")["notes"])


# ---------- query_metric ----------

def test_query_metric_returns_a_short_series(fake):
    fake.on("0.95", prom([{"metric": {"version": "v1"}, "values": [[1000, "0.05"], [1050, "NaN"], [1100, "2"]]}]))
    data = fake.data("query_metric", metric="p95_ms", minutes=10)
    assert data["series"]["v1"] == [["00:16:40", 50], ["00:17:30", None], ["00:18:20", 2000]]
    assert data["series"]["v2"] == [] and any("No data for v2" in note for note in data["notes"])
    asked = fake.asked[0]
    assert (float(asked["end"]) - float(asked["start"])) / float(asked["step"]) <= 20


@pytest.mark.parametrize("metric, asked_for, shown", [
    ("requests_per_second", 3, 10), ("requests_per_second", 30, 30), ("p95_ms", 3, 3),
])
def test_the_number_of_requests_always_shows_what_is_usual(fake, metric, asked_for, shown):
    """Three minutes can lie inside a rush. And the tool says it when it shows more than was asked for."""
    data = fake.on("", prom([])).data("query_metric", metric=metric, minutes=asked_for)
    period = float(fake.asked[0]["end"]) - float(fake.asked[0]["start"])
    assert data["minutes"] == shown and period == pytest.approx(shown * 60)
    assert any("what is usual" in note for note in data["notes"]) is (shown != asked_for)


# ---------- search_logs ----------

def test_similar_lines_become_one_group(fake):
    fake.logs(
        app_log("Redis get failed after 101 ms for key 5", at=1000),
        app_log("Redis get failed after 99 ms for key 7", at=1060),
        app_log("Redis get failed after 98 ms for key 7", version="v2", at=1070),
    )
    data = fake.data("search_logs")
    assert data["matching_lines"] == 3
    first = data["groups"][0]
    assert (first["count"], first["version"], first["first"], first["last"]) == (2, "v1", "00:16:40", "00:17:40")
    assert "Redis get failed" in first["example"]


def test_a_crash_shows_its_error_but_not_the_whole_traceback(fake):
    fake.logs(app_log("request crashed", level="ERROR", method="POST", path="/api/v1/reservations/", status=500,
                      exception="Traceback (most recent call last):\n  File x\nValueError: bad room"))
    example = fake.data("search_logs")["groups"][0]["example"]
    assert "ValueError: bad room" in example and "POST /api/v1/reservations/ 500" in example
    assert "Traceback" not in example


@pytest.mark.parametrize("message, shown", [
    # The real text of a stopped database. Its last line is only a link
    ('sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) could not translate host name "postgres" to address: '
     'Name or service not known\n\n(Background on this error at: https://sqlalche.me/e/20/e3q8)',
     'could not translate host name "postgres"'),
    ('sqlalchemy.exc.OperationalError: (psycopg2.OperationalError) connection to server at "postgres" (172.22.0.3), port '
     '5432 failed: Connection refused\n\tIs the server running on that host?\n\n(Background on this error at: https://x)',
     "Connection refused"),
    ("ValueError", "ValueError"),
])
def test_a_long_error_shows_its_message_and_not_its_last_line(fake, message, shown):
    crash = ('Traceback (most recent call last):\n  File "a.py", line 1, in f\n    f()\nOSError: first\n\nThe above exception '
             'was the direct cause of the following exception:\n\nTraceback (most recent call last):\n  File "b.py", line 2, '
             'in g\n    g()\n    ^^^\n  [Previous line repeated 3 more times]\n' + message)
    fake.logs(app_log("request crashed", "ERROR", path="/api/v1/guests/", method="GET", status=500, exception=crash))
    example = fake.data("search_logs")["groups"][0]["example"]
    assert shown in example
    assert "Background" not in example and "first" not in example and "File" not in example


def test_large_results_are_cut_and_it_says_so(fake):
    words = [chr(97 + i) * 5 for i in range(25)]
    fake.logs(*[app_log(f"{w} " + "x" * 5000) for w in words], seen=99999)
    data = fake.data("search_logs")
    assert len(data["groups"]) == 10 and data["groups_not_shown"] == 15
    assert len(json.dumps(data)) < 6000


def test_personal_data_is_hidden(fake):
    fake.logs(app_log("could not send to maria.lopez@example.com"))
    assert fake.data("search_logs")["groups"][0]["example"] == "could not send to <email>"


def test_no_matches_but_logs_are_arriving(fake):
    data = fake.logs(seen=420).data("search_logs")
    assert data["matching_lines"] == 0 and data["all_lines_in_period"] == 420 and data["notes"] == []


def test_no_logs_at_all_is_not_reported_as_healthy(fake):
    data = fake.logs(seen=0).data("search_logs")
    assert any("No logs at all arrived" in note for note in data["notes"])


def test_search_text_cannot_change_the_query(fake):
    fake.logs().data("search_logs", contains='x" } or {service="secret')
    query = next(a["query"] for a in fake.asked if a["query"].startswith("{service"))
    assert '{service=\\"secret" |~ "^' in query  # its quotes are escaped, so it stays inside the search text


def test_version_and_level_filters(fake):
    fake.logs().data("search_logs", version="v2", min_level="ERROR")
    query = next(a["query"] for a in fake.asked if "count_over_time" not in a["query"])
    assert '{service="app-v2"}' in query and 'level=~"ERROR|CRITICAL"' in query


def test_a_release_that_cannot_start_shows_its_error(fake):
    """Its last words are plain text without a level. The level filter hid them, so the tool said "no errors"."""
    fake.logs([str(1000 * 10**9), "KeyError: 'PAYMENTS_URL'"], service="app-v2")
    group = fake.data("search_logs", min_level="ERROR")["groups"][0]
    assert (group["level"], group["version"], group["example"]) == ("ERROR", "v2", "KeyError: 'PAYMENTS_URL'")


@pytest.mark.parametrize("asked, other", [("v2", "v1"), ("v1", "v2")])
def test_a_search_in_one_version_also_says_how_the_other_one_is(fake, asked, other):
    """With a lock in Postgres, the agent searched only in v2, saw its errors, and blamed the release. v1 had more of them."""
    fake.on(f'count_over_time({{service="{"app" if other == "v1" else "app-v2"}"}}', prom([{"metric": {}, "value": [0, "30"]}]))
    data = fake.logs(app_log("request crashed", level="ERROR")).data("search_logs", version=asked, contains="Error (")
    assert data["other_version"] == {"version": other, "matching_lines": 30}
    counted = [q["query"] for q in fake.asked if "count_over_time" in q["query"]]
    assert any('level=~' in q and "Error" in q for q in counted)  # really the same search
    assert "other_version" not in fake.data("search_logs")


def test_other_components_have_plain_text_logs(fake):
    fake.logs([str(1000 * 10**9), "1:M 24 Dec 2026 * Ready to accept connections tcp"])
    group = fake.data("search_logs", component="redis")["groups"][0]
    assert group["level"] is None and "Ready to accept" in group["example"]
    assert all('{service="redis"}' in a["query"] and "level" not in a["query"] for a in fake.asked)


# ---------- get_deployments ----------

def ago(minutes):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - minutes * 60))


def test_deployments_show_starts_and_traffic_changes(fake):
    fake.on("/v1/deployments", httpx.Response(200, json={"minutes": 60, "v2_percent": 0, "events": [
        {"at": ago(5), "type": "traffic", "from_percent": 10, "to_percent": 0, "by": "human",
         "approved_by": "Vishal", "proposal_id": "p1", "reason": "v2 is slow"},
        {"at": ago(20), "type": "start", "version": "v2"},
    ]}))
    data = fake.data("get_deployments", minutes=60)
    assert [(c["what"], c["minutes_ago"]) for c in data["changes"]] == [
        ("v2 share changed from 10% to 0%", 5), ("v2 started", 20)]
    assert data["v2_percent_now"] == 0 and fake.asked == [{"minutes": "60"}]
    # A name is private, and the reason would tell the agent the answer
    assert "Vishal" not in json.dumps(data) and "slow" not in json.dumps(data)


@pytest.mark.parametrize("reply", [
    {}, {"v2_percent": 10}, {"v2_percent": 10, "events": [{"type": "start"}]}, {"v2_percent": 10, "events": ["x"]}])
def test_an_unreadable_history_is_an_error(fake, reply):
    assert fake.on("/v1/deployments", httpx.Response(200, json=reply)).call("get_deployments").is_error


def test_a_long_history_is_shortened(fake):
    events = [{"at": ago(1), "type": "start", "version": "v2"}] * 50
    fake.on("/v1/deployments", httpx.Response(200, json={"v2_percent": 10, "events": events}))
    data = fake.data("get_deployments")
    assert (len(data["changes"]), data["changes_not_shown"]) == (20, 30)


def test_logs_say_when_the_period_ended_so_old_errors_can_be_recognised(fake):
    now = int(time.time())
    data = fake.logs(app_log("Redis get failed", at=now - 240)).data("search_logs", minutes=10)
    clock = lambda text: sum(int(x) * y for x, y in zip(text.split(":"), (3600, 60, 1)))
    assert 235 <= (clock(data["until_utc"]) - clock(data["groups"][0]["last"])) % 86400 <= 250


def test_a_text_search_ignores_upper_and_lower_case(fake):
    """The agent searched for "error" and found 4 lines. 811 lines said "ERROR" or "Error"."""
    fake.logs(app_log("[CACHE ERROR] Redis get failed")).data("search_logs", contains="error (get)")
    query = next(q["query"] for q in fake.asked if q["query"].startswith("{service"))
    assert '|~ "(?i)' in query
    assert r"\\(get\\)" in query  # the text is still only text, never a pattern


def test_it_says_when_the_text_filter_hides_errors(fake):
    data = fake.logs(seen=811).data("search_logs", contains="timeout")
    assert data["matching_lines"] == 0
    assert any("811" in n and "timeout" in n for n in data["notes"])


def test_it_says_when_the_level_filter_hides_warnings(fake):
    """With Redis down, the agent asked only for ERROR. The app logs a failing cache as WARNING, so it saw nothing."""
    fake.on('level=~"WARNING"', prom([{"metric": {}, "value": [0, "256"]}]))
    data = fake.logs(app_log("request crashed", level="ERROR")).data("search_logs", min_level="ERROR")
    assert any("256 WARNING lines" in n for n in data["notes"])
    assert not any("WARNING lines" in n for n in fake.data("search_logs", min_level="WARNING")["notes"])


# ---------- check_dependencies ----------

def one(value):
    return prom([{"metric": {}, "value": [0, str(value)]}])


def healthy(fake):
    """Later rules answer only what earlier ones did not, so a test adds its problem first."""
    return (fake.on("avg_over_time", one(1)).on("last_over_time", one(1))
            .on("pg_up", one(1)).on("redis_up", one(1)).on('up{job="rabbitmq"}', one(1)).on('up{job="kafka"}', one(1)))


def test_healthy_dependencies(fake):
    fake.on("pg_stat_activity_count{", one(0)).on("pg_stat_activity_count", one(17)).on("max_connections", one(100))
    data = healthy(fake).data("check_dependencies")
    assert sorted(data["dependencies"]) == ["kafka", "postgres", "rabbitmq", "redis"]
    postgres = data["dependencies"]["postgres"]
    assert (postgres["reachable_now"], postgres["reachable_percent"]) == (True, 100.0)
    assert (postgres["connections_used"], postgres["connections_allowed"]) == (17, 100)
    assert postgres["sessions_waiting_for_a_lock"] == 0


def test_a_stopped_dependency_is_not_reachable(fake):
    fake.on("avg_over_time(redis_up", one(0.25)).on("redis_up", one(0))
    data = healthy(fake).data("check_dependencies", minutes=4)
    assert data["dependencies"]["redis"]["reachable_now"] is False
    assert data["dependencies"]["redis"]["reachable_percent"] == 25.0
    assert data["dependencies"]["postgres"]["reachable_now"] is True


def test_a_stopped_kafka_is_not_missing_monitoring(fake):
    """Its exporter gives no numbers at all then, as seen on the running system."""
    fake.on('up{job="kafka"}', one(0)).on("kafka_", prom([]))
    data = healthy(fake).data("check_dependencies")
    assert data["dependencies"]["kafka"]["reachable_now"] is False
    assert not any("kafka" in note for note in data["notes"])


def test_old_details_are_not_shown_for_a_stopped_dependency(fake):
    """Prometheus can still know numbers from before the stop. They would look like it still works."""
    fake.on("redis_up", one(0)).on("redis_connected_clients", one(12))
    redis = healthy(fake).data("check_dependencies")["dependencies"]["redis"]
    assert "connected_clients" not in redis


def test_missing_monitoring_is_unknown_and_never_healthy(fake):
    data = fake.data("check_dependencies")  # Prometheus answers, but has no numbers at all
    for name in ("postgres", "redis", "rabbitmq", "kafka"):
        assert data["dependencies"][name]["reachable_now"] is None
        assert any(name in note and "not proof that it is healthy" in note for note in data["notes"])


def test_numbers_that_could_not_be_measured_are_not_zero(fake):
    """With no free connection in Postgres, monitoring cannot ask it either. The tool said "0 sessions wait for a lock"."""
    fake.on("pg_stat_activity_count{", one(0)).on("pg_stat_activity_count", prom([]))
    data = healthy(fake).data("check_dependencies")
    postgres = data["dependencies"]["postgres"]
    assert postgres["connections_used"] is None and postgres["sessions_waiting_for_a_lock"] is None
    assert any("postgres answers, but its numbers could not be measured" in note for note in data["notes"])
    assert not any("answers, but" in note for note in healthy(Fake()).on("", one(1)).data("check_dependencies")["notes"])


def test_reachable_for_monitoring_is_not_a_promise_for_the_app(fake):
    notes = healthy(fake).data("check_dependencies")["notes"]
    assert any("booking logs" in note for note in notes)


def test_dependencies_cannot_be_checked_without_prometheus(fake):
    fake.on("", httpx.ConnectError("refused"))
    result = fake.call("check_dependencies")
    assert result.is_error and "says nothing about the health" in result.content[0].text


def test_one_answer_is_about_one_moment(fake):
    """Otherwise two numbers of the same answer could contradict each other."""
    healthy(fake).data("check_dependencies")
    assert len(fake.asked) > 10 and len({q["time"] for q in fake.asked}) == 1


def test_the_time_for_a_command_keeps_its_small_digits(fake):
    """Redis needs 0.04 ms. Rounded to 0.0 it looks like nobody measured."""
    fake.on("redis_commands_duration", one(0.0423))
    assert healthy(fake).data("check_dependencies")["dependencies"]["redis"]["ms_per_command"] == 0.04


# ---------- analyze_network ----------

APP, REDIS, HTTPS = "nginx|booking-v2|8000", "booking-v1|redis|6379", "users|nginx|443"



def network(fake, **changed):
    """A healthy network, unless a test changes one number of it. The name of a number is a part of its query."""
    usual = {'why="refused"': {}, 'why="no_answer"': {}, "reset_total": {}, "opened_total": {APP: 4, REDIS: 2},
             "resent_total": {APP: 0, REDIS: 0}, "segments_total": {APP: 900, REDIS: 400}, "questions_waiting": {},
             "tls_handshakes": {}, "0.5, sum by (from, to, port, le) (increase(network_open": {APP: 0.0002, REDIS: 0.0001},
             "0.95, sum by (from, to, port, le) (increase(network_open": {APP: 0.0008, REDIS: 0.0004},
             "0.5, sum by (from, to, port, le) (increase(network_answer": {APP: 0.0214, REDIS: 0.0002},
             "0.95, sum by (from, to, port, le) (increase(network_answer": {APP: 0.0951, REDIS: 0.0011},
             "unknown_destination": {}, "capture_up": {"nginx": 1, "booking-v1": 1, "booking-v2": 1}, "capture_missed": {},
             "redis_commands_duration": {"": 0.0423}, "pg_stat_statements": {}}
    short = {"refused": 'why="refused"', "no_answer": 'why="no_answer"', "broken": "reset_total", "again": "resent_total",
             "packets": "segments_total", "waiting": "questions_waiting", "tls": "tls_handshakes",
             "answer_p95": "0.95, sum by (from, to, port, le) (increase(network_answer", "unknown": "unknown_destination",
             "up": "capture_up", "missed": "capture_missed", "opened": "opened_total", "own": "pg_stat_statements"}
    for name, values in {**usual, **{short[k]: {**usual[short[k]], **v} for k, v in changed.items()}}.items():
        fake.on(name, by_version(**{k: v for k, v in values.items() if v is not None}))
    data = fake.data("analyze_network", minutes=5)
    return {f"{x['from']}|{x['to']}|{x['port']}": x for x in data["links"]}, data


def test_a_healthy_network(fake):
    found, data = network(fake)
    assert sorted(found) == [REDIS, APP]
    assert found[APP] == {
        "from": "nginx", "to": "booking-v2", "port": 8000, "connections_opened": 4, "packets": 900,
        "sent_again_percent": 0.0, "open_ms": {"median": 0.2, "p95": 0.8}, "answer_ms": {"median": 21, "p95": 95}}
    assert found[REDIS]["own_ms"] == 0.04
    assert data["unknown_destinations"] == [] and len(data["notes"]) == 3  # nothing to warn about


def test_lost_packets_are_shown_for_the_link_that_loses_them(fake):
    found, data = network(fake, again={APP: 63})
    assert (found[APP]["sent_again_percent"], found[REDIS]["sent_again_percent"]) == (7.0, 0.0)
    assert data["notes"][-1] == "1% or more of the packets were lost on 1 of 2 connections: nginx to booking-v2."


def test_every_connection_that_loses_packets_is_in_one_list(fake):
    """A model looked only at the worst one and blamed one of its two ends."""
    _, data = network(fake, again={APP: 63, REDIS: 20})
    assert data["notes"][-1].endswith("2 of 2 connections: booking-v1 to redis, nginx to booking-v2.")


def test_few_packets_are_pointed_out(fake):
    """One lost packet of 20 is 5%, and says nothing."""
    found, data = network(fake, packets={APP: 20}, again={APP: 1})
    assert any("nginx to booking-v2 had only 20 packets" in note for note in data["notes"])
    assert not any("booking-v1 to redis" in note or "packets were lost on" in note for note in data["notes"])


@pytest.mark.parametrize("number, shown", [
    ("refused", "refused"), ("no_answer", "no_answer"), ("broken", "broken_off"), ("waiting", "waiting")])
def test_failed_connections_are_counted_by_reason(fake, number, shown):
    found, _ = network(fake, **{number: {REDIS: 12}})
    assert found[REDIS][shown] == 12 and shown not in found[APP]


def test_it_says_if_connections_still_fail(fake):
    """A new release cuts the old connections of Nginx for a moment. After that, nothing is wrong with the network."""
    fake.on("reset_total[2m]", by_version()).on("tls_handshakes_total[2m]", by_version(**{HTTPS + "|done": 9, HTTPS + "|closed": 2}))
    found, data = network(fake, broken={APP: 5}, refused={REDIS: 12}, packets={HTTPS: 300}, tls={HTTPS + "|closed": 7})
    assert found[APP]["failed_in_last_2_minutes"] == 0 and found[REDIS]["failed_in_last_2_minutes"] == 12
    assert found[HTTPS]["failed_in_last_2_minutes"] == 2  # 9 others worked
    assert any("failed_in_last_2_minutes is 0" in note for note in data["notes"])


def test_a_wrong_port_is_named_with_the_right_one(fake):
    wrong = "booking-v2|redis|6380"
    _, data = network(fake, packets={wrong: 57}, refused={wrong: 57})
    assert "booking-v2 is refused by redis on port 6380. Others reach redis on port 6379." in data["notes"]
    assert not any("is refused by" in n for n in network(Fake(), refused={REDIS: 9})[1]["notes"])  # nobody reaches it


def test_a_failed_encryption_says_why(fake):
    found, _ = network(fake, packets={HTTPS: 300}, tls={HTTPS + "|done": 3, HTTPS + "|the client refused: certificate expired": 41})
    assert found[HTTPS]["encryption"] == {"worked": 3, "failed": {"the client refused: certificate expired": 41}}
    assert "encryption" not in found[APP]


def test_the_own_time_of_a_dependency_shows_who_is_slow(fake):
    """Asked in the same moment. In two tools, the model would have to know that it needs both."""
    found, _ = network(fake, packets={"booking-v1|postgres|5432": 500}, answer_p95={"booking-v1|postgres|5432": 0.31}, own={"": 298.123})
    assert found["booking-v1|postgres|5432"]["answer_ms"]["p95"] == 310 and found["booking-v1|postgres|5432"]["own_ms"] == 298.12


def test_a_slow_app_is_not_called_a_slow_network(fake):
    """The answer of the app is slow for many reasons. The tool only shows the numbers."""
    found, data = network(fake, answer_p95={APP: 6})
    assert found[APP]["answer_ms"]["p95"] == 6000 and len(data["notes"]) == 3


@pytest.mark.parametrize("share, said", [(0.25, "25%"), (None, "0%")])
def test_a_missing_capture_is_never_a_healthy_network(fake, share, said):
    _, data = network(fake, up={"booking-v2": share})
    note = next(note for note in data["notes"] if "booking-v2 were captured" in note)
    assert said in note and "not proof" in note


def test_packets_that_the_capture_missed_are_pointed_out(fake):
    _, data = network(fake, missed={"nginx": 37})
    assert any("At nginx" in note and "37 packets" in note for note in data["notes"])


def test_an_unknown_destination_is_shown_with_its_size_and_name(fake):
    _, data = network(fake, unknown={"booking-v1|203.0.113.9|": 100, "booking-v1|203.0.113.7|files.example": 5_250_000})
    assert data["unknown_destinations"] == [
        {"from": "booking-v1", "address": "203.0.113.7", "name_it_asked_for": "files.example", "sent_kb": 5250.0},
        {"from": "booking-v1", "address": "203.0.113.9", "name_it_asked_for": None, "sent_kb": 0.1}]


def test_only_the_largest_unknown_destinations_are_shown(fake):
    _, data = network(fake, unknown={f"booking-v1|203.0.113.{n}|": 1000 * n for n in range(1, 40)})
    assert data["unknown_destinations"][0]["address"] == "203.0.113.39" and len(data["unknown_destinations"]) < 15


def test_a_network_without_any_packet_is_not_healthy(fake):
    """Prometheus answers, but the analyzer does not run."""
    data = fake.data("analyze_network")
    assert data["links"] == [] and sum("0% of the period" in note for note in data["notes"]) == 3


# ---------- search_runbooks ----------

def test_a_runbook_comes_with_its_source_and_a_warning(fake):
    data = fake.data("search_runbooks", question="both versions are slow")
    assert data["sections"] == [{"source": "redis.md#confirm", "runbook": "Redis is down", "part": "Confirm",
                                 "text": "Ask Redis for a PONG."}]
    assert "not evidence" in data["notes"][0] and "nearest" in data["notes"][1]


def test_a_broken_runbook_search_is_an_error_and_not_an_empty_answer(fake):
    fake.runbooks.found = SourceDown("The runbook search", "OperationalError")
    result = fake.call("search_runbooks", question="both versions are slow")
    assert result.is_error and "says nothing about the health of the system" in result.content[0].text


@pytest.mark.parametrize("question", ["", "x" * 301])
def test_a_question_has_a_sensible_length(fake, question):
    assert fake.call("search_runbooks", question=question).is_error


# ---------- get_security_activity ----------

def logins(fake, *tries, complete=True):
    """Each one: minutes ago, outcome, account, address, version."""
    return fake.on("/v1/logins", httpx.Response(200, json={"complete": complete, "logins": [
        {"at": ago(minutes), "outcome": outcome, "account": account, "source": source, "app_version": version}
        for minutes, outcome, account, source, version in tries]}))


def test_an_account_takeover_shows_few_addresses_with_many_accounts(fake):
    logins(fake, *((1, "failed", f"a{n}", "thief", "v1") for n in range(40)), (1, "succeeded", "a99", "thief", "v2"),
           (2, "failed", "mia", "home", "v1"), (1.5, "succeeded", "mia", "home", "v1"), (7, "failed", "tom", "office", "v1"))
    data = fake.data("get_security_activity", minutes=5)["logins"]
    assert data["now"] == {"tries": 43, "failed": 41, "accounts_that_failed": 41, "addresses_that_failed": 2}
    assert data["before"] == {"tries": 1, "failed": 1, "accounts_that_failed": 1, "addresses_that_failed": 1}
    assert data["addresses_with_most_failed_accounts"] == [
        {"address": "thief", "tries": 41, "failed_accounts": 40, "opened_accounts": 1},
        {"address": "home", "tries": 2, "failed_accounts": 1, "opened_accounts": 1}]


def test_a_broken_login_shows_many_addresses_and_one_version(fake):
    logins(fake, *((1, "failed", f"a{n}", f"home{n}", "v2") for n in range(20)), *((1, "succeeded", f"b{n}", f"flat{n}", "v1") for n in range(90)))
    data = fake.data("get_security_activity")["logins"]
    assert data["now_by_version"]["v1"]["failed"] == 0
    assert data["now_by_version"]["v2"] == {"tries": 20, "failed": 20, "accounts_that_failed": 20, "addresses_that_failed": 20}
    assert max(a["failed_accounts"] for a in data["addresses_with_most_failed_accounts"]) == 1
    assert len(data["addresses_with_most_failed_accounts"]) == 3  # never the whole list


def test_it_shows_who_read_how_many_records_and_what_is_usual(fake):
    fake.on("sum_over_time", prom([{"metric": {"account": a}, "value": [0, n]} for a, n in (("7", "12000"), ("3", "900"), ("4", "800"), ("5", "2"))]))
    fake.on("count_over_time", prom([{"metric": {"account": a}, "value": [0, "12"]} for a in "7345"]))
    data = logins(fake).data("get_security_activity")["records_read"]
    assert data["accounts"][0] == {"account_id": 7, "records": 12000, "requests": 12, "records_usually": 12000, "times_usual": 1.0}
    assert [a["account_id"] for a in data["accounts"]] == [7, 3, 4] and data["other_accounts"] == 1
    asked = sorted({int(q["time"]) for q in fake.asked if "sum_over_time" in q.get("query", "")}, reverse=True)
    assert [(asked[0] - t) // 10**9 for t in asked] == [300 * n for n in range(7)]  # now, and 30 minutes before in parts of 5


def test_data_that_leaves_the_system_is_shown_with_the_logins(fake):
    logins(fake).on("unknown_destination", by_version(**{"booking-v2|203.0.113.9|files.example": 4_200_000}))
    assert fake.data("get_security_activity")["sent_to_unknown_addresses"] == [
        {"from": "booking-v2", "address": "203.0.113.9", "name_it_asked_for": "files.example", "sent_kb": 4200.0}]


@pytest.mark.parametrize("waiting, unread, said", [(1, 2, False), (150, 0, True), (0, 150, True)])
def test_logins_that_are_still_on_their_way_are_pointed_out(fake, waiting, unread, said):
    """When the event service hangs, "no failed login" would only mean that nobody has saved it yet."""
    logins(fake).on("booking_outbox_waiting", one(waiting)).on("consumergroup_lag", one(unread))
    assert any("150 newer logins are not counted" in n for n in fake.data("get_security_activity")["notes"]) is said


def test_a_part_of_the_logins_is_never_shown_as_all(fake):
    assert any("oldest are missing" in n for n in logins(fake, complete=False).data("get_security_activity")["notes"])
    assert not any("missing" in n for n in logins(Fake()).data("get_security_activity")["notes"])


@pytest.mark.parametrize("reply", [httpx.Response(200, json={"logins": []}), httpx.Response(200, text="not json"),
                                   httpx.Response(200, json={"complete": True, "logins": [{"at": "yesterday"}]})])
def test_unreadable_logins_are_an_error(fake, reply):
    result = fake.on("/v1/logins", reply).call("get_security_activity")
    assert result.is_error and "unreadable reply" in result.content[0].text


# ---------- get_event_pipeline ----------

def pipeline(fake, up=(1, 1, 1), **changed):
    numbers = {"waiting": {"bookings.events": 2, "security.logins": 0, "emails": 1}, "oldest": {"bookings.events": 0.8, "security.logins": 0, "emails": 0.3},
               "written": {"bookings.events": 180.4, "security.logins": 90, "agent.actions": 0, "releases.events": 1, "bookings.events.failed": 0},
               "lag": {"bookings.events": 0, "security.logins": 0, "agent.actions": 0, "releases.events": 0},
               "new": {"bookings.events": 180, "security.logins": 90, "agent.actions": 0, "releases.events": 1},
               "failed": {"bookings.events": 0, "security.logins": 0, "agent.actions": 0, "releases.events": 0}} | changed
    for text, name in (("outbox_waiting", "waiting"), ("oldest_seconds", "oldest"), ("current_offset", "written"), ("_lag", "lag"),
                       ('result="new"', "new"), ('result="failed"', "failed")):
        fake.on(text, by_version(**numbers[name]))
    for job, value in zip(("outbox", "kafka", "event-service"), up):
        fake.on(f'up{{job="{job}"}}', prom([]) if value is None else one(value))
    return fake.on("messages_ready", one(0)).on("messages_unacked", one(2))


def test_a_healthy_pipeline(fake):
    data = pipeline(fake).data("get_event_pipeline")
    assert data["answers_now"] == {"outbox-relay": True, "kafka": True, "event-service": True}
    assert data["events"]["bookings.events"] == {"waiting_in_outbox": 2, "oldest_waits_seconds": 1, "written_to_kafka": 180, "not_read_yet": 0,
                                                 "saved": 180, "failed": 0}
    assert data["events"]["releases.events"] == {"written_to_kafka": 1, "not_read_yet": 0, "saved": 1, "failed": 0}  # its outbox is not measured
    assert data["emails"] == {"waiting_in_outbox": 1, "oldest_waits_seconds": 0, "waiting_in_rabbitmq": 0, "taken_but_not_finished": 2}
    assert len(data["notes"]) == 3


def test_a_stopped_kafka_leaves_its_numbers_out_instead_of_showing_zero(fake):
    data = pipeline(fake, up=(1, 0, 1), written={}, lag={}, waiting={"bookings.events": 210, "security.logins": 88, "emails": 0},
                    oldest={"bookings.events": 241}).data("get_event_pipeline")
    assert data["answers_now"]["kafka"] is False
    events = data["events"]["bookings.events"]
    assert (events["waiting_in_outbox"], events["oldest_waits_seconds"]) == (210, 241) and "written_to_kafka" not in events
    assert any("Kafka does not answer" in note for note in data["notes"])


def test_a_reader_that_hangs_shows_events_that_nobody_saves(fake):
    events = pipeline(fake, lag={"bookings.events": 165}, new={"bookings.events": 0}).data("get_event_pipeline")["events"]["bookings.events"]
    assert (events["written_to_kafka"], events["not_read_yet"], events["saved"]) == (180, 165, 0)


def test_a_pipeline_without_monitoring_is_not_healthy(fake):
    data = pipeline(fake, up=(1, 1, None)).data("get_event_pipeline")
    assert data["answers_now"]["event-service"] is None and any("no monitoring data for event-service" in n for n in data["notes"])
