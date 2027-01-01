"""Did it help? And the client of the approval service. No LLM, no database, no Docker."""
import asyncio
import json

import httpx
import pytest

from app.after_proposal import judge, measure, write_report
from app.approvals import Approvals, ApprovalsDown, NotAccepted
from app.diagnosis import PIPELINE, SECURITY, Evidence
from tests.test_diagnosis import LEAK, NO_KAFKA, QUIET, THEFT, activity, is_attack, late, pipeline, tries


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


class Healthy:
    """Every version is fast and without errors, as in every attack. Only what the two other tools say is different."""

    def __init__(self, security=QUIET, events=pipeline()):
        self.results = {
            "compare_versions": {"versions": {"v1": version(), "v2": version()}}, "get_deployments": {"v2_percent_now": 10},
            "check_dependencies": {"dependencies": deps(kafka=True)}, SECURITY: security and security.result, PIPELINE: events and events.result}

    async def call(self, name, arguments):
        result = self.results[name]
        return (result | {"minutes": arguments["minutes"]}, None) if result else (None, "the event service did not answer")


def minute(failed):
    """Two minutes in which one address fails on `failed` accounts a minute."""
    return activity(addresses=((2 * failed, 2 * failed, 0), (1, 2, 1)))


ATTACK = activity(addresses=((750, 800, 9), (745, 800, 8), (740, 800, 8)), v1=tries(2300, 2200), v2=tries(240, 230))  # 5 minutes


@pytest.mark.parametrize("action, before, security, events, recovered, says", [
    ("limit_logins", ATTACK, minute(150), pipeline(), False, "One address fails on up to 150 accounts a minute, 150 before."),
    ("limit_logins", ATTACK, minute(6), pipeline(), True, "One address fails on up to 6 accounts a minute, 150 before."),  # what the limit lets through
    ("limit_logins", ATTACK, QUIET, pipeline(), True, "a minute, 150 before"),
    ("limit_logins", ATTACK, QUIET, NO_KAFKA, None, "events about logins are late"),  # no tries are seen, because nobody counts them
    ("limit_logins", ATTACK, QUIET, pipeline(logins={"oldest_waits_seconds": 90}), None, "events about logins are late"),
    ("limit_logins", ATTACK, None, pipeline(), None, "did not answer"),
    ("suspend_account", THEFT, THEFT, pipeline(), False, "Account 7 still reads far more than usual."),
    ("suspend_account", THEFT, QUIET, NO_KAFKA, True, "No account reads far more than usual."),       # this number does not come from Kafka
    ("block_destination", LEAK, LEAK, pipeline(), False, "booking-v1 still sends data to an unknown address."),
    ("block_destination", LEAK, QUIET, pipeline(), True, "No data goes to an unknown address."),
])
def test_an_attack_is_over_only_if_the_attack_is_over(action, before, security, events, recovered, says):
    """Nobody notices an attack: nothing is slow and nothing fails. So fast answers do not show that the action helped."""
    component = "booking-v1" if action == "block_destination" else "none"
    answer, why = asyncio.run(measure(Healthy(security, events), is_attack(action, component), [before]))
    assert answer is recovered, why
    assert says in why


@pytest.mark.parametrize("events, recovered, says", [
    (pipeline(), True, "No event or email waits."), (NO_KAFKA, False, "Still stuck: kafka, bookings."), (None, None, "did not answer")])
def test_events_must_move_again(events, recovered, says):
    answer, why = asyncio.run(measure(Healthy(events=events), late("kafka"), [NO_KAFKA]))
    assert answer is recovered, why
    assert says in why


def test_an_attack_that_is_over_is_not_enough_if_users_wait():
    world = Healthy()
    world.results["compare_versions"]["versions"]["v1"] = version(p95=2006)
    assert asyncio.run(measure(world, is_attack("limit_logins"), [ATTACK]))[0] is False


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
