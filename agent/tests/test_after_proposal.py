"""Did it help? And the client of the approval service. No LLM, no database, no Docker."""
import json

import httpx
import pytest

from app.after_proposal import judge, write_report
from app.approvals import Approvals, ApprovalsDown, NotAccepted
from app.diagnosis import Evidence


def version(p95=43, errors=0.0, requests=500, reachable=True):
    return {"reachable": reachable, "now": {"requests": requests, "server_error_percent": errors, "p95_ms": p95}}


def deps(**state):
    return {name: {"reachable_now": state.get(name, True)} for name in ("postgres", "redis", "rabbitmq")}


@pytest.mark.parametrize("component, v1, v2, v2_percent, dependencies, recovered", [
    ("booking-v2", version(), version(requests=0), 0, deps(), True),
    ("booking-v2", version(), version(reachable=False), 0, deps(), True),      # broken, but nobody uses it
    ("booking-v2", version(), version(p95=2006), 10, deps(), False),           # only made smaller, and still slow
    ("booking-v2", version(), version(reachable=False), 10, deps(), False),
    ("booking-v2", version(errors=20.0), version(requests=0), 0, deps(), False),
    ("booking-v2", version(requests=3), version(requests=0), 0, deps(), None),  # nobody used it: no proof
    ("redis", version(), version(), 10, deps(redis=False), False),
    ("redis", version(), version(), 10, deps(redis=None), None),
    ("redis", version(p95=5684), version(), 10, deps(), False),                # Redis is back, users still wait
    ("redis", version(), version(), 10, deps(), True),
    ("redis", version(p95=5684), version(requests=2), 10, deps(), False),      # one clear no is enough
])
def test_only_numbers_say_that_it_recovered(component, v1, v2, v2_percent, dependencies, recovered):
    answer, why = judge(component, {"v1": v1, "v2": v2}, v2_percent, dependencies)
    assert answer is recovered, why


def test_the_report_names_the_runbooks_that_were_read():
    """If a wrong decision came from bad advice, the reader must be able to find that advice."""
    unknown = {"root_cause": "unknown", "component": "unknown", "confidence": "low", "evidence": []}
    state = {"alert": "slow", "diagnosis": unknown}
    advice = [{"sources": ["redis.md#signs", "redis.md#confirm"]}, {"sources": ["redis.md#signs"]}]
    text = write_report({**state, "advice": advice})["text"]
    assert "Runbooks that the agent read: redis.md#confirm, redis.md#signs.\n" in text
    # An investigation that was saved before the agent could read runbooks has no such list
    assert "Runbooks" not in write_report(state)["text"]


def client(answer):
    seen = []

    def service(request):
        seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return Approvals("http://approvals", "agent-token", httpx.MockTransport(service)), seen


def test_only_the_evidence_that_was_used_is_sent():
    approvals, seen = client(httpx.Response(201, json={"status": "waiting"}))
    evidence = [Evidence(f"ev_{n}", "compare_versions", {}, {"n": n}) for n in (1, 2)]
    approvals.send("p1", "slow", {"evidence": [{"id": "ev_2", "claim": "x"}]}, evidence)
    assert seen[0].headers["Authorization"] == "Bearer agent-token"
    assert [e["id"] for e in json.loads(seen[0].content)["evidence"]] == ["ev_2"]


@pytest.mark.parametrize("answer, error", [
    (httpx.Response(422, json={"detail": "A proposal needs evidence."}), NotAccepted),
    (httpx.Response(409, json={"detail": "v2 gets no traffic already."}), NotAccepted),
    (httpx.Response(503, json={"detail": "The controller did not say"}), ApprovalsDown),
    (httpx.Response(401, json={"detail": "Wrong token"}), ApprovalsDown),
    (httpx.Response(200, text="<html>"), ApprovalsDown),
    (httpx.ConnectError("no"), ApprovalsDown),
])
def test_a_final_no_is_different_from_no_answer(answer, error):
    with pytest.raises(error):
        client(answer)[0].get("p1")


def test_the_agent_has_no_way_to_approve():
    assert {name for name in vars(Approvals) if not name.startswith("_")} == {"send", "get", "report"}
