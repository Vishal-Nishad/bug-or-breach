"""A saved incident must answer exactly like the running system did."""
import asyncio
import json
import re
import zlib
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from mcp import Client
from starlette.testclient import TestClient

from app import record as recording
from app import replay, snapshot, tools
from app.server import build_server
from app.snapshot import NotRecorded, Recorder, SavedSources, ask_everything, record
from app.sources import Lines, Sources

AT = 1_800_000_000.5


def line(at, text, level="WARNING", **more):
    return at, json.dumps({"level": level, "version": "v1", "message": text, **more})


def login(minutes_ago, outcome="failed", account="a1"):
    at = datetime.fromtimestamp(AT - minutes_ago * 60, timezone.utc).isoformat()
    return {"at": at, "outcome": outcome, "account": account, "source": "home", "app_version": "v2"}


class System:
    """A small running system. Every query has its own answer, so a mixed up answer is noticed."""

    def __init__(self, down=()):
        self.down = down
        self.logs = {"app": [line(AT - 3000, "old"), line(AT - 400, "request", "INFO", account_id=7, records=30),
                             line(AT - 100, "Redis get failed"), line(AT - 90, "ok", "INFO"), line(AT - 85, "request", "INFO", account_id=8, records=0),
                             line(AT - 84, "request", "INFO", account_id=7, records=1000), line(AT - 83, "request", "INFO", account_id=7, records=900)],
                     "app-v2": [line(AT - 80, "crash", "ERROR"), (AT - 70, "Traceback (most recent call last):"),
                                (AT - 70, "KeyError: 'PAYMENTS_URL'"), (AT - 60, "INFO:     Started server process [1]")],
                     "nginx": [(AT - 5, "upstream timed out")]}
        self.logins, self.all_logins = [login(1), login(1.5, "succeeded"), login(8), login(59, account="a2")], True
        self.events = [
            {"id": "1", "at": "2027-01-15T07:59:00Z", "type": "traffic", "from_percent": 10, "to_percent": 0,
             "by": "human", "approved_by": "Vishal", "reason": "v2 is slow"},
            {"id": "2", "at": "2027-01-15T02:00:00Z", "type": "start", "version": "v2"}]

    def __call__(self, request):
        q, host = dict(request.url.params), request.url.host
        if host in self.down:
            raise httpx.ConnectError("refused")
        if request.url.path == "/v1/canary":
            return httpx.Response(200, json={"v2_percent": 0, "rule": {"mode": "advisory", "advises_rollback": True}})
        if host == "controller":
            return httpx.Response(200, json={"v2_percent": 0, "events": self.events})
        if host == "events":
            start, end = (datetime.fromisoformat(q[name]) for name in ("from", "to"))
            return httpx.Response(200, json={"complete": self.all_logins, "logins": [
                one for one in self.logins if start <= datetime.fromisoformat(one["at"]) < end]})
        if host == "loki":
            return self.loki(q)
        value = str(zlib.crc32(q["query"].encode()) % 1000)
        if "start" in q:
            points = [[float(q["start"]), value], [float(q["end"]), "NaN"]]
            return self.found([{"metric": {"version": "v1"}, "values": points}])
        assert float(q["time"]) == AT  # every question is about the same moment
        names = {'"from", "to", "port"': ["nginx|booking-v1|8000", "booking-v1|redis|6379"],
                 '"from", "to", "port", "outcome"': ["users|nginx|443|done"],
                 '"from", "address", "server_name"': ["booking-v1|203.0.113.9|"], '"point"': ["nginx", "booking-v1"]}
        joined = q["query"].partition('"version", "|", ')[2].removesuffix(")")
        return self.found([{"metric": {"version": v}, "value": [AT, value]} for v in names.get(joined, ("v1", "v2"))])

    def loki(self, q):
        if "by (account)" in q["query"]:
            end = Decimal(q["time"]) / 10**9
            start = end - int(q["query"].split("[")[1].split("s]")[0])
            read = [json.loads(text) for name in ("app", "app-v2") for t, text in self.logs[name] if start <= t < end and '"records"' in text]
            adding = "sum_over_time" in q["query"]
            return self.found([{"metric": {"account": str(account)}, "value": [0, str(sum(r["records"] if adding else 1 for r in read if r["account_id"] == account))]}
                               for account in {r["account_id"] for r in read}])
        counting = q["query"].startswith("sum(count_over_time(")
        which = q["query"].removeprefix("sum(count_over_time(")
        end = Decimal(q["time" if counting else "end"]) / 10**9  # exact, like the real one
        start = end - int(which.split("[")[-1].split("s]")[0]) if counting else Decimal(q["start"]) / 10**9
        names = re.search(r'service=~?"([^"]*)"', which)[1].split("|")
        levels = re.search(r'level=~"([^"]*)"', which)
        texts = [json.JSONDecoder().raw_decode(part)[0] for part in which.split("|~ ")[1:]]

        def right_level(text):
            return json.loads(text)["level"] in levels[1].split("|") if text.startswith("{") else 'or __error__!=""' in which
        lines = [(t, text, name) for name in names for t, text in self.logs.get(name, []) if start <= t < end
                 and all(re.search(wanted, text) for wanted in texts) and (not levels or right_level(text))]
        if counting:
            return self.found([{"metric": {}, "value": [0, str(len(lines))]}] if lines else [])
        newest = sorted(lines, reverse=True)[:int(q["limit"])]
        return self.found([{"stream": {"service": name}, "values": [[str(int(t * 10**9)), text]]} for t, text, name in newest])

    @staticmethod
    def found(result):
        return httpx.Response(200, json={"data": {"result": result}})


def recorder(system):
    return Recorder(AT, "http://prom", "http://loki", "http://controller", "http://events",
                    httpx.AsyncClient(transport=httpx.MockTransport(system)))


def saved_and_live(system):
    """Record the system, bring the recording through a file, and give it together with the system."""
    async def run():
        live = recorder(system)
        return json.loads(json.dumps(await record(live))), live
    data, live = asyncio.run(run())
    return data, SavedSources(data), live


def test_a_recording_answers_like_the_running_system():
    data, saved, live = saved_and_live(System())
    # The same function that every real recording has to pass
    assert asyncio.run(recording.compare(live, saved)) > 40
    found = asyncio.run(tools.search_logs(saved, "booking", 3, "WARNING", None, None))
    assert [(g["example"], g["version"]) for g in found["groups"]] == [
        ("KeyError: 'PAYMENTS_URL'", "v2"), ("crash", "v1"), ("Redis get failed", "v1")]


def test_the_simple_rule_is_recorded_but_no_tool_shows_it():
    data, saved, live = saved_and_live(System())
    assert data["rule"]["advises_rollback"] is True
    assert not hasattr(saved, "rule")
    assert saved_and_live(System(down=["controller"]))[0]["rule"] is None


def test_the_comparison_notices_a_difference():
    data, saved, live = saved_and_live(System())
    data["logs"]["app"].pop()
    with pytest.raises(NotRecorded, match="answers differently"):
        asyncio.run(recording.compare(live, SavedSources(data)))


def test_long_logs_are_read_completely(monkeypatch):
    system = System()
    # Real times have 9 digits after the comma, and a float has room for about 6. So the line between two pages came twice
    system.logs["redis"] = [(Decimal(AT - 3000 + n) + Decimal(n * 37) / 10**9, f"line {n}") for n in range(25)]
    monkeypatch.setattr(snapshot, "PAGE", 10)
    data, *_ = saved_and_live(system)
    assert [text for _, text in data["logs"]["redis"]] == [f"line {n}" for n in range(25)]


@pytest.mark.parametrize("host, source, tool, arguments", [
    ("prom", "Prometheus", "compare_versions", {}), ("loki", "Loki", "search_logs", {}),
    ("controller", "The canary controller", "get_deployments", {}), ("events", "The event service", "get_security_activity", {}),
])
def test_a_source_that_was_away_is_still_away_in_the_recording(host, source, tool, arguments):
    """Monitoring that is down is an incident of its own. It must not look like a system without problems."""
    data, saved, _ = saved_and_live(System(down=[host]))
    assert data["down"] == {source: "ConnectError"}

    async def ask(tool):
        async with Client(build_server(saved, None)) as client:
            return await client.call_tool(tool, arguments)
    result = asyncio.run(ask(tool))
    assert result.is_error and f"{source} did not answer (ConnectError)" in result.content[0].text


def test_prometheus_must_not_stop_in_the_middle_of_a_recording():
    class Stops(System):
        asked = 0

        def __call__(self, request):
            self.asked += request.url.host == "prom"
            self.down = ["prom"] if self.asked > 100 else []
            return super().__call__(request)
    with pytest.raises(NotRecorded, match="in the middle"):
        asyncio.run(record(recorder(Stops())))


def test_who_read_records_and_who_logged_in_is_recorded():
    data, saved, live = saved_and_live(System())
    for sources in (live, saved):
        found = asyncio.run(tools.get_security_activity(sources, 5))
        assert found["records_read"]["accounts"] == [{"account_id": 7, "records": 1900, "requests": 2, "records_usually": 30,
                                                       "times_usual": 63.3},
                                                      {"account_id": 8, "records": 0, "requests": 1, "records_usually": 0,
                                                       "times_usual": None}]
        assert (found["logins"]["now"]["tries"], found["logins"]["now"]["failed"], found["logins"]["before"]["tries"]) == (2, 1, 1)
    assert len(data["logins"]) == 4


@pytest.mark.parametrize("minutes, usually", [(2, 20), (3, 30), (10, 100)])
def test_an_attack_that_goes_on_is_not_what_is_usual(minutes, usually):
    """An account reads 10 records a minute, and since 8 minutes 5,000. "The same time before" was full of the attack too, and
    then it looked like a report that always reads so much. A stolen account in a recording was not seen because of this."""
    system = System()
    system.logs["app"] = [line(AT - 60 * m - 30, "request", "INFO", account_id=7, records=5000 if m < 8 else 10) for m in range(49, -1, -1)]
    _, saved, live = saved_and_live(system)
    for sources in (live, saved):
        account, = asyncio.run(tools.get_security_activity(sources, minutes))["records_read"]["accounts"]
        assert account["records"] >= 5000 * min(minutes, 8) and account["records_usually"] == usually


def test_the_time_before_the_first_user_does_not_count_as_usual():
    system = System()
    system.logs["app"] = [line(AT - 60 * m - 30, "request", "INFO", account_id=7, records=900) for m in range(11, -1, -1)]
    _, saved, _ = saved_and_live(system)
    account, = asyncio.run(tools.get_security_activity(saved, 3))["records_read"]["accounts"]
    assert account["records_usually"] == 2700


def test_a_recording_never_has_only_a_part_of_the_logins():
    system = System()
    system.all_logins = False
    with pytest.raises(NotRecorded, match="more logins"):
        saved_and_live(system)


def test_nobody_is_named_in_a_recording():
    data, *_ = saved_and_live(System())
    assert "Vishal" not in json.dumps(data) and "v2 is slow" not in json.dumps(data)


def test_a_question_that_was_not_recorded_is_never_an_empty_answer():
    data, saved, _ = saved_and_live(System())
    with pytest.raises(NotRecorded, match="record it again"):
        asyncio.run(saved.values(AT, "up"))
    del data["numbers"][next(iter(data["numbers"]))]
    with pytest.raises(SystemExit, match="s01"):  # and the replay does not even start with such a file
        asyncio.run(replay.check({"s01": SavedSources(data)}))
    with pytest.raises(NotRecorded, match="format 0"):
        SavedSources({**data, "format": 0})


def test_a_complete_recording_passes_the_check():
    asyncio.run(ask_everything(saved_and_live(System())[1]))


@pytest.mark.parametrize("which, text, fits", [
    (Lines(("app",)), "no json at all", True),
    (Lines(("app",), ("ERROR",)), "no json at all", False),
    (Lines(("app",), ("ERROR",)), '"ERROR"', False),
    (Lines(("app",), ("ERROR", "CRITICAL")), "sqlalchemy.exc.OperationalError: (psycopg2) refused", True),
    (Lines(("app",), ("WARNING",)), "KeyError: 'PAYMENTS_URL'", False),
    (Lines(("app",), ("ERROR",)), "    raise ValueError", False),
    (Lines(("app",), ("WARNING", "ERROR")), line(0, "x")[1], True),
    (Lines(("app",), ("ERROR",)), line(0, "x")[1], False),
    (Lines(("app",), (), "error (GET)"), "Redis Error (get) failed", True),
    (Lines(("app",), (), "a.c"), "abc", False),
])
def test_the_filter_for_saved_lines(which, text, fits):
    assert which.match(text) is fits


def test_every_incident_has_its_own_address():
    first, second = saved_and_live(System())[0], saved_and_live(System())[0]
    second["changes"]["v2_percent"] = 55
    app = replay.build_app({"s01": SavedSources(first), "s02": SavedSources(second)}, None)
    ask = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_deployments", "arguments": {}}}
    with TestClient(app, base_url="http://replay:8000") as http:
        assert http.get("/").json() == [{"id": "s01", "at": AT}, {"id": "s02", "at": AT}]
        percent = [http.post(f"/{id}/mcp", json=ask, headers={"accept": "application/json, text/event-stream"})
                   .json()["result"]["structuredContent"]["v2_percent_now"] for id in ("s01", "s02")]
        assert percent == [0, 55]
        assert http.post("/s03/mcp", json=ask).status_code == 404


def test_the_real_server_and_the_replay_offer_the_same_tools():
    async def names(sources):
        async with Client(build_server(sources, None)) as client:
            return [t.model_dump() for t in (await client.list_tools()).tools]
    saved = saved_and_live(System())[1]
    assert asyncio.run(names(saved)) == asyncio.run(names(Sources("http://p", "http://l", "http://c", "http://e")))
