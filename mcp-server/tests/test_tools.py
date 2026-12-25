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

    def logs(self, *lines, seen=None):
        self.on("count_over_time", prom([{"metric": {}, "value": [0, str(len(lines) if seen is None else seen)]}]))
        return self.on("{service", prom([{"stream": {}, "values": list(lines)}]))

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
            server = build_server(Sources("http://prom", "http://loki", "http://controller", http), self.runbooks)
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

def test_there_are_exactly_six_tools_and_all_are_read_only(fake):
    async def run():
        server = build_server(Sources("http://prom", "http://loki", "http://controller"), fake.runbooks)
        async with Client(server) as client:
            return (await client.list_tools()).tools
    tools = asyncio.run(run())
    assert sorted(t.name for t in tools) == ["check_dependencies", "compare_versions", "get_deployments",
                                              "query_metric", "search_logs", "search_runbooks"]
    for tool in tools:
        assert tool.annotations.read_only_hint is True and tool.annotations.destructive_hint is False
        assert len(tool.description) > 60


@pytest.mark.parametrize("tool, arguments", [
    ("compare_versions", {"minutes": 100000}),
    ("query_metric", {"metric": "up{job='x'}"}),
    ("search_logs", {"component": "oneapp"}),
    ("delete_logs", {}),
])
def test_requests_outside_the_rules_are_refused(fake, tool, arguments):
    assert fake.call(tool, **arguments).is_error
    assert fake.asked == []


@pytest.mark.parametrize("tool, arguments, source", [
    ("compare_versions", {}, "Prometheus"), ("query_metric", {"metric": "p95_ms"}, "Prometheus"),
    ("get_deployments", {}, "The canary controller"), ("search_logs", {}, "Loki"),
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
    assert '{service=\\"secret" | json' in query  # its quotes are escaped, so it stays inside the search text


def test_version_and_level_filters(fake):
    fake.logs().data("search_logs", version="v2", min_level="ERROR")
    query = next(a["query"] for a in fake.asked if "count_over_time" not in a["query"])
    assert '{service="app-v2"}' in query and 'level=~"ERROR|CRITICAL"' in query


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
            .on("pg_up", one(1)).on("redis_up", one(1)).on('up{job="rabbitmq"}', one(1)))


def test_healthy_dependencies(fake):
    fake.on("pg_stat_activity_count{", one(0)).on("pg_stat_activity_count", one(17)).on("max_connections", one(100))
    data = healthy(fake).data("check_dependencies")
    assert sorted(data["dependencies"]) == ["postgres", "rabbitmq", "redis"]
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


def test_old_details_are_not_shown_for_a_stopped_dependency(fake):
    """Prometheus can still know numbers from before the stop. They would look like it still works."""
    fake.on("redis_up", one(0)).on("redis_connected_clients", one(12))
    redis = healthy(fake).data("check_dependencies")["dependencies"]["redis"]
    assert "connected_clients" not in redis


def test_missing_monitoring_is_unknown_and_never_healthy(fake):
    data = fake.data("check_dependencies")  # Prometheus answers, but has no numbers at all
    for name in ("postgres", "redis", "rabbitmq"):
        assert data["dependencies"][name]["reachable_now"] is None
        assert any(name in note and "not proof that it is healthy" in note for note in data["notes"])


def test_reachable_for_monitoring_is_not_a_promise_for_the_app(fake):
    notes = healthy(fake).data("check_dependencies")["notes"]
    assert any("booking logs" in note for note in notes)


def test_dependencies_cannot_be_checked_without_prometheus(fake):
    fake.on("", httpx.ConnectError("refused"))
    result = fake.call("check_dependencies")
    assert result.is_error and "says nothing about the health" in result.content[0].text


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
