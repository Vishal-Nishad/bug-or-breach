"""Pause, saved state and restart, with a real Postgres. The LLM, the tools and the approval service are scripted.

They run in the container, because only there is a database:  docker compose exec -T agent python -m pytest -q
"""
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from app import after_proposal, worker
from app.agent import MAX_DIAGNOSES
from app.approvals import Approvals
from app.diagnosis import Evidence
from app.evidence import Tools
from app.llm import Settings
from app.store import Store, connect
from test_agent import DONE, GOOD, SLOW, Script, ask, says

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs the database, so it runs in the container")
if URL and "test" not in URL.rsplit("/", 1)[-1]:
    raise RuntimeError("Tests delete all data, so the database name must contain 'test'")


class World:
    """The system and the approval service, as the agent sees them."""

    def __init__(self):
        self.v2, self.v2_percent, self.tool_calls, self.broken = SLOW, 10, [], set()
        self.proposals, self.reports, self.sent, self.lost_answers, self.down = {}, [], [], 0, False
        self.refuses, self.saved_before_sending, self.trace_parents = False, [], []

    def tools(self):
        mcp = MCPServer("fake")
        look = ToolAnnotations(read_only_hint=True)

        def answer(name, result):
            self.tool_calls.append(name)
            if name in self.broken:
                raise ToolError("Prometheus did not answer")
            return result

        @mcp.tool(annotations=look)
        async def compare_versions(minutes: int = 3) -> dict[str, Any]:
            """Compare."""
            return answer("compare_versions", {"minutes": minutes, "versions": {"v1": {"reachable": True, "now": GOOD},
                                                            "v2": {"reachable": True, "now": self.v2}}})

        @mcp.tool(annotations=look)
        async def get_deployments(minutes: int = 60) -> dict[str, Any]:
            """Changes."""
            return answer("get_deployments", {"v2_percent_now": self.v2_percent})

        @mcp.tool(annotations=look)
        async def check_dependencies(minutes: int = 3) -> dict[str, Any]:
            """Check."""
            return answer("check_dependencies", {"dependencies": {"redis": {"reachable_now": True}}})

        return Tools(mcp)

    def approvals(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no")
        self.trace_parents.append(request.headers.get("traceparent"))
        id = request.url.path.split("/")[3] if request.url.path.count("/") > 2 else None
        if request.method == "GET":
            return httpx.Response(200, json=self.proposals[id])
        body = json.loads(request.content)
        if request.url.path.endswith("/report"):
            self.reports.append(body)
            return httpx.Response(200, json=self.proposals[id])
        self.sent.append(body["proposal_id"])
        self.sent_at = datetime.now(timezone.utc)
        self.saved_before_sending.append(is_saved(body["proposal_id"]))
        if self.refuses:
            return httpx.Response(409, json={"detail": "v2 gets no traffic already."})
        self.proposals.setdefault(body["proposal_id"], {
            "proposal_id": body["proposal_id"], "status": "waiting", "effect": "v2 goes from 10% to 0%",
            "decided_by": None, "decided_at": None, "reason": None, "result": None, "finished_at": None})
        if self.lost_answers:
            self.lost_answers -= 1
            raise httpx.ReadTimeout("it was saved, but the answer got lost")
        return httpx.Response(201, json=self.proposals[body["proposal_id"]])

    def decide(self, status, result="v2 now gets 0% of the traffic."):
        now = datetime.now(timezone.utc).isoformat()
        for proposal in self.proposals.values():
            proposal.update(status=status, decided_by="vishal", result=result, finished_at=now,
                            decided_at=None if status == "expired" else now)  # nobody decided
        if status == "done":
            self.v2_percent = 0


def is_saved(proposal_id: str) -> bool:
    """Is this ID in the saved state now, as another process would find it?"""
    with psycopg.connect(URL) as db:
        return db.execute("SELECT count(*) FROM checkpoint_blobs WHERE position(convert_to(%s, 'UTF8') IN blob) > 0",
                          (proposal_id,)).fetchone()[0] > 0


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(after_proposal, "FIRST_LOOK_SECONDS", 0)
    monkeypatch.setattr(after_proposal, "NEXT_LOOK_SECONDS", 0)
    monkeypatch.setattr(worker, "ASK_AGAIN_SECONDS", 0)
    with psycopg.connect(URL, autocommit=True) as db:
        for (table,) in db.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall():
            db.execute(f'DROP TABLE "{table}" CASCADE')
    return World()


def script(*diagnoses):
    return Script([ask(("compare_versions", {"minutes": 3})), DONE], list(diagnoses) or [says()])


async def agent_runs(world, llm, times=1, alert=None):
    """A new process every time: new connections, and nothing remembered except what is in the database."""
    async with await connect(URL) as own, await connect(URL) as locked:
        store = Store(own)
        await store.setup()
        if alert:
            await store.add(alert, "openai/test")
        saver = await worker.open_saver(locked)
        approvals = Approvals("http://approvals", "agent-token", httpx.MockTransport(world.approvals))
        work = worker.Worker(store, saver, approvals, lambda model: llm, world.tools)
        for _ in range(times):
            await own.execute("UPDATE investigations SET next_look_at = now() WHERE problem IS NOT NULL")  # no waiting
            await work.work_once()
        rows = await store.newest()
        return rows[0], [s["what"] for s in await store.steps(str(rows[0]["id"]))]


def runs(*args, **kwargs):
    return asyncio.run(agent_runs(*args, **kwargs))


NOBODY = Script([], [])  # an LLM that must not be asked again


def test_from_the_alert_to_the_report_with_a_restart_at_every_stop(world):
    row, steps = runs(world, script(), alert="booking is slow")
    assert row["status"] == "waiting" and len(world.proposals) == 1
    assert steps[-1] == "proposal sent. If a person approves: v2 goes from 10% to 0%"

    row, _ = runs(world, NOBODY)  # nobody has decided
    assert row["status"] == "waiting" and world.reports == []

    world.decide("done")
    row, steps = runs(world, NOBODY)
    assert row["status"] == "waiting" and steps[-1] == "decision: done"

    row, steps = runs(world, NOBODY)
    assert (row["status"], row["report"]["outcome"]) == ("finished", "recovered")
    assert [r["outcome"] for r in world.reports] == ["recovered"]
    assert "v1 has p95 48 ms and 0.0% server errors; v2 gets no traffic." in world.reports[0]["text"]
    for fact in ("booking is slow", "bad release", "v2 p95 is 2006 ms", "Decision: approved by vishal", "After: recovered"):
        assert fact in row["report"]["text"]
    assert runs(world, NOBODY)[0] == row  # finished is finished


def test_it_looks_only_when_the_numbers_are_new(world, monkeypatch):
    monkeypatch.setattr(after_proposal, "FIRST_LOOK_SECONDS", 150)
    runs(world, script(), alert="slow")
    world.decide("done")
    before = len(world.tool_calls)
    row, _ = runs(world, NOBODY, times=3)
    assert row["status"] == "waiting" and len(world.tool_calls) == before
    assert 140 < (row["next_look_at"] - datetime.now(timezone.utc)).total_seconds() < 151


def test_a_crash_in_the_middle_continues_after_the_last_step(world):
    llm = script(RuntimeError("out of memory"), says())
    row, _ = runs(world, llm, alert="slow")
    assert row["status"] == "running" and "out of memory" in row["problem"]
    row, _ = runs(world, llm)
    assert row["status"] == "waiting" and row["problem"] is None
    assert world.tool_calls == ["compare_versions", "check_dependencies"]  # not measured twice
    assert llm.turns == []                           # and not asked twice


def test_without_the_database_the_process_ends(world):
    """It holds the lock through that connection. Without it, a second agent may be working already."""
    with pytest.raises(psycopg.OperationalError):
        runs(world, Script([psycopg.OperationalError("the connection is lost")], []), alert="slow")
    assert runs(world, script())[0]["status"] == "waiting"  # and Docker starts it again


def test_a_lost_answer_does_not_make_a_second_proposal(world):
    world.lost_answers = 2
    row, _ = runs(world, script(), times=3, alert="slow")
    assert row["status"] == "waiting"
    assert len(world.sent) == 3 and len(set(world.sent)) == 1


def test_the_id_is_saved_before_the_proposal_is_sent(world):
    """If the power fails while it sends, the next process must find this ID and not make a new one."""
    runs(world, script(), alert="slow")
    assert world.saved_before_sending == [True]


def test_a_proposal_that_is_not_accepted_ends_with_the_reason(world):
    world.refuses = True
    row, _ = runs(world, script(), alert="slow")
    assert (row["status"], row["report"]["outcome"]) == ("finished", "not_sent")
    assert "v2 gets no traffic already" in row["report"]["text"] and world.reports == []


@pytest.mark.parametrize("status", ["refused", "expired", "failed", "outdated", "not_known"])
def test_without_an_action_there_is_nothing_to_measure(world, status):
    runs(world, script(), alert="slow")
    world.decide(status, result=None)
    before = len(world.tool_calls)
    row, _ = runs(world, NOBODY)
    assert (row["status"], row["report"]["outcome"]) == ("finished", status)
    assert ("approved" in row["report"]["text"]) == (status not in ("refused", "expired"))
    assert len(world.tool_calls) == before and world.reports == []
    assert told()[-1] == ("closed", {"incident_id": str(row["id"]), "outcome": status})


def test_an_action_that_did_not_help(world, monkeypatch):
    monkeypatch.setitem(after_proposal.MAX_LOOKS, "done", 3)
    runs(world, script(), alert="slow")
    world.decide("done")
    world.v2_percent = 10  # v2 still gets traffic, and it is still slow
    row, steps = runs(world, NOBODY, times=5)
    assert row["report"]["outcome"] == "not_recovered" and world.reports[0]["outcome"] == "not_recovered"
    assert told()[-1][1]["outcome"] == "not_recovered"
    assert sum(s.startswith("look") for s in steps) == 3


def test_broken_monitoring_is_not_a_recovery(world, monkeypatch):
    monkeypatch.setitem(after_proposal.MAX_LOOKS, "done", 1)
    runs(world, script(), alert="slow")
    world.decide("done")
    world.broken = {"compare_versions"}
    row, _ = runs(world, NOBODY, times=2)
    assert row["report"]["outcome"] == "not_measured" and "did not answer" in world.reports[0]["text"]
    assert told()[-1][1]["outcome"] == "not_measured"


def test_waiting_for_a_person_does_not_block_the_next_incident(world):
    llm = Script([ask(("compare_versions", {})), DONE] * 2, [says()] * 2)
    runs(world, llm, alert="first")
    row, _ = runs(world, llm, times=2, alert="second")
    assert (row["alert"], row["status"]) == ("second", "waiting") and len(world.proposals) == 2


def test_the_approval_service_may_be_away_while_it_waits(world):
    runs(world, script(), alert="slow")
    world.down = True
    row, _ = runs(world, NOBODY, times=worker.MAX_TRIES + 3)
    assert row["status"] == "waiting"


def test_old_evidence_is_never_sent(world, monkeypatch):
    monkeypatch.setattr(after_proposal, "MAX_EVIDENCE_AGE_SECONDS", -1)
    row, _ = runs(world, script(), alert="slow")
    assert row["report"]["outcome"] == "not_sent" and world.sent == []
    assert told()[-1][1]["outcome"] == "not_sent"


def test_healthy_and_unknown_need_no_person(world):
    world.v2 = GOOD
    row, _ = runs(world, script(says("no_fault", "none", "none", [("ev_1", "v2 p95 is 48 ms")])), alert="slow")
    assert (row["status"], row["report"]["outcome"]) == ("finished", "no_fault") and world.sent == []
    row, _ = runs(world, script(says("unknown", "none", "escalate", ())), alert="slow")
    assert row["report"]["outcome"] == "unknown" and "A person must look" in row["report"]["text"]


def test_a_broken_investigation_ends_and_frees_the_others(world):
    llm = Script([RuntimeError("always")] * worker.MAX_TRIES, [])
    row, _ = runs(world, llm, times=worker.MAX_TRIES + 1, alert="slow")
    assert (row["status"], row["tries"]) == ("failed", worker.MAX_TRIES + 1) and "always" in row["problem"]
    assert runs(world, script(), alert="next")[0]["status"] == "waiting"


def test_a_crash_after_the_last_step_still_finishes(world):
    row, _ = runs(world, script(says("unknown", "none", "escalate", ())), alert="slow")
    with psycopg.connect(URL, autocommit=True) as db:
        db.execute("UPDATE investigations SET status = 'running', report = NULL, finished_at = NULL")
    assert runs(world, NOBODY)[0]["report"] == row["report"]


def test_saved_data_cannot_create_other_objects(world):
    async def go():
        async with await connect(URL) as db:
            serde = (await worker.open_saver(db)).serde
            return [serde.loads_typed(serde.dumps_typed(thing)) for thing in (Settings(), Evidence("ev_1", "t", {}, {}))]
    other, ours = asyncio.run(go())
    assert not isinstance(other, Settings) and isinstance(ours, Evidence)


# ---------- the events for Kafka ----------

CONTRACTS = Path(worker.__file__).resolve().parents[2] / "contracts"
CONTRACT = yaml.safe_load((CONTRACTS / "events.asyncapi.yaml").read_text(encoding="utf-8"))
OTHER_FILES = Registry(retrieve=lambda name: DRAFT202012.create_resource(json.loads((CONTRACTS / name).read_text(encoding="utf-8"))))


def told() -> list[tuple[str, dict]]:
    """(kind, data) of every event in the outbox. Each one must have the format in contracts/."""
    names = {m["name"]: name for name, m in CONTRACT["components"]["messages"].items() if "name" in m}
    with psycopg.connect(URL) as db:
        rows = db.execute("SELECT id, destination, key, body FROM outbox ORDER BY position").fetchall()
    for id, destination, key, event in rows:
        schema = {**CONTRACT, "$ref": f"#/components/messages/{names[event['type']]}/payload"}
        Draft202012Validator(schema, registry=OTHER_FILES, format_checker=FormatChecker()).validate(event)
        assert (destination, key, event["id"]) == ("agent.actions", event["data"]["incident_id"], str(id))
    assert [r[3]["time"] for r in rows] == sorted(r[3]["time"] for r in rows)
    return [(event["type"].split(".")[2], event["data"]) for *_, event in rows]


def test_an_incident_tells_what_happened(world):
    row, _ = runs(world, script(), alert="booking of Anna Berg is slow")
    world.decide("done")
    runs(world, NOBODY, times=2)
    incident = {"incident_id": str(row["id"])}
    assert told() == [
        ("opened", incident),
        ("diagnosed", {**incident, "root_cause": "bad_release", "component": "booking-v2", "confidence": "high",
                       "action": "rollback", "proposal_id": world.sent[0]}),
        ("closed", {**incident, "outcome": "recovered"})]
    with psycopg.connect(URL) as db:
        everything, diagnosed_at = db.execute("SELECT string_agg(body::text, ''), (array_agg(body->>'time' ORDER BY position))[2]"
                                              " FROM outbox").fetchone()
    assert "Anna" not in everything and "vishal" not in everything and "2006" not in everything
    assert datetime.fromisoformat(diagnosed_at) < world.sent_at  # otherwise the timeline shows the proposal first


def test_the_diagnosis_is_told_once_also_after_a_crash(world, monkeypatch):
    """LangGraph saves its state by itself, so the event cannot be in the same transaction."""
    works = Store.diagnosed

    async def the_power_fails(*_):
        raise psycopg.OperationalError("the connection is lost")
    monkeypatch.setattr(Store, "diagnosed", the_power_fails)
    with pytest.raises(psycopg.OperationalError):
        runs(world, script(), alert="slow")
    monkeypatch.setattr(Store, "diagnosed", works)
    runs(world, NOBODY, times=3)
    assert [kind for kind, _ in told()] == ["opened", "diagnosed"]


def test_an_incident_without_a_proposal_is_told_too(world):
    runs(world, script(says("unknown", "none", "escalate", ())), alert="slow")
    (_, _), (_, diagnosis), (_, end) = told()
    assert (diagnosis["root_cause"], end["outcome"]) == ("unknown", "no_proposal") and "proposal_id" not in diagnosis


def test_a_refused_diagnosis_is_never_told(world):
    invented = says(claims=[("ev_1", "v2 p95 is 777 ms")])
    llm = Script([ask(("compare_versions", {"minutes": 3}))] + [DONE] * MAX_DIAGNOSES, [invented] * MAX_DIAGNOSES)
    runs(world, llm, alert="slow")
    assert [(data.get("root_cause"), data.get("outcome")) for _, data in told()] == [
        (None, None), ("unknown", None), (None, "no_proposal")]


def test_an_agent_that_gives_up_closes_the_incident(world):
    runs(world, Script([RuntimeError("always")] * worker.MAX_TRIES, []), times=worker.MAX_TRIES + 1, alert="slow")
    assert [(kind, data.get("outcome")) for kind, data in told()] == [("opened", None), ("closed", "agent_failed")]

