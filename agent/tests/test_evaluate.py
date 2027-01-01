"""The evaluation, with a scripted model and the small MCP server of test_agent.py."""
import argparse
import asyncio
import json

import httpx
import pytest

from app import agent, evaluate, judge, one_call
from app.diagnosis import NEEDS, UNUSUAL, Evidence
from app.evaluate import NotMeasured, PatientLLM, SavedAnswers
from app.llm import LLM, LLMUnavailable, Settings
from tests.test_agent import DONE, GOOD, SLOW, ask, server

AT = 1_800_000_000.0
RIGHT = {"root_cause": "bad_release", "component": "booking-v2", "confidence": "high", "ruled_out": [],
         "evidence": [{"id": "ev_1", "claim": "v2 p95 is 2006 ms"}], "action": "rollback"}


def reply(content="", tool_calls=None):
    message = {"content": content, **({"tool_calls": tool_calls} if tool_calls else {})}
    return httpx.Response(200, json={"model": "m", "choices": [{"message": message}],
                                     "usage": {"prompt_tokens": 100, "completion_tokens": 10}})


@pytest.fixture
def provider(monkeypatch):
    """Answers with the given replies, one after another, and remembers what it was asked."""
    class Provider:
        replies, asked = [], []

        def __call__(self, request):
            self.asked.append(json.loads(request.content))
            return self.replies.pop(0)

    it = Provider()
    it.replies, it.asked = [], []
    real = LLM.__init__
    monkeypatch.setattr(LLM, "__init__", lambda self, settings, **more: real(
        self, settings, **{**more, "transport": httpx.MockTransport(it), "sleep": lambda seconds: None}))
    it.broken, connect = [], evaluate.Tools.__init__
    monkeypatch.setattr(evaluate.Tools, "__init__", lambda self, url: connect(self, server(broken=it.broken)))
    monkeypatch.setenv("GROQ_API_KEY", "secret-key")
    return it


def measure(tmp_path, system="agent", ask=False, judged_by=None):
    args = argparse.Namespace(system=system, model="openai/small", judge=judged_by, run=1, ask=ask, wait=65)
    return asyncio.run(evaluate.measure({"id": "s01", "at": AT}, args, "http://replay", tmp_path))


def script(provider):
    provider.replies += [reply(tool_calls=ask(("compare_versions", {"minutes": 3}))["tool_calls"]), reply("enough"),
                         reply(json.dumps(RIGHT))]


def test_the_agent_can_be_measured_again_without_the_llm(provider, tmp_path):
    script(provider)
    first = measure(tmp_path, ask=True)
    assert first["diagnosis"] == RIGHT and first["refused_by_check"] == []
    assert (first["llm_calls"], first["tokens"], first["tool_calls"]) == (3, 330, 1)
    assert measure(tmp_path) == first and len(provider.asked) == 3
    assert [f.name for f in (tmp_path / "small" / "run-1").iterdir()] == ["s01-agent.json"]
    assert "secret-key" not in (tmp_path / "small" / "run-1" / "s01-agent.json").read_text()


def test_the_clock_stands_still_at_the_moment_of_the_incident(provider, tmp_path):
    """Otherwise the same incident would lead to other questions each time, and no saved answer would fit."""
    script(provider)
    measure(tmp_path, ask=True)
    assert "Alert at 08:00:00 UTC" in provider.asked[0]["messages"][1]["content"]


def test_a_changed_prompt_never_uses_an_old_answer(provider, tmp_path, monkeypatch):
    script(provider)
    measure(tmp_path, ask=True)
    monkeypatch.setattr(agent, "SYSTEM", "Another prompt")
    with pytest.raises(NotMeasured, match="no saved answer"):
        measure(tmp_path)
    provider.asked.clear()
    script(provider)
    measure(tmp_path, ask=True)
    assert len(provider.asked) == 3
    assert len(json.loads((tmp_path / "small" / "run-1" / "s01-agent.json").read_text())) == 3  # the old ones are gone


def test_a_limit_is_not_a_wrong_diagnosis(provider, tmp_path):
    """The live agent says unknown then. In a table this would look like a mistake of the agent."""
    script(provider)
    provider.replies[1] = httpx.Response(429, headers={"retry-after": "864"})
    with pytest.raises(NotMeasured, match="864 seconds"):
        measure(tmp_path, ask=True)
    provider.replies[:] = [reply("enough"), reply(json.dumps(RIGHT))]
    assert measure(tmp_path, ask=True)["diagnosis"] == RIGHT  # the first answer was kept, so it goes on from there
    assert len(provider.asked) == 4


@pytest.mark.parametrize("asked", [("search_logs", {"minutes": 3}), ("search_runbooks", {"question": "slow"})])
def test_without_the_runbooks_nothing_is_measured(provider, tmp_path, asked, monkeypatch):
    """The live agent goes on without them. Once, their database was stopped during a run. The agent then took another
    way, and the result looked like any other."""
    monkeypatch.setattr(agent, "to_look_up", lambda evidence: "Redis get failed")
    provider.broken.append("search_runbooks")
    provider.replies += [reply(tool_calls=ask(asked)["tool_calls"]), reply("enough"), reply(json.dumps(RIGHT))]
    with pytest.raises(NotMeasured, match="runbook search did not answer"):
        measure(tmp_path, ask=True)


def test_a_source_that_was_down_in_the_incident_is_measured(provider, tmp_path):
    provider.broken.append("search_logs")
    provider.replies += [reply(tool_calls=ask(("compare_versions", {}), ("search_logs", {}))["tool_calls"]), reply("enough"),
                         reply(json.dumps(RIGHT))]
    assert measure(tmp_path, ask=True)["evidence"][1]["error"].endswith("Loki did not answer")


def test_a_model_that_only_writes_broken_calls_is_measured(provider, tmp_path):
    provider.replies += [httpx.Response(400, json={"error": {"code": "tool_use_failed"}})] * 4
    result = measure(tmp_path, ask=True)
    assert result["diagnosis"]["root_cause"] == "unknown" and "tool_use_failed" in result["stopped"]
    assert measure(tmp_path) == result


def test_one_call_gets_all_measurements_and_the_same_facts(provider, tmp_path):
    provider.replies.append(reply(json.dumps(RIGHT)))
    result = measure(tmp_path, system="one-call", ask=True)
    question, = provider.asked
    text = question["messages"][1]["content"]
    assert result["diagnosis"] == RIGHT and result["llm_calls"] == 1
    assert question["messages"][0]["content"].startswith(agent.FACTS) and agent.DIAGNOSE in text
    assert all(f'"evidence_id":"ev_{n}"' in text for n in range(1, len(one_call.EVERYTHING) + 1))
    assert "tools" not in question and question["response_format"]["type"] == "json_schema"
    given = {tool for tool, _ in one_call.EVERYTHING}
    assert "search_runbooks" not in given
    assert {*NEEDS.values(), *UNUSUAL} <= given  # a cause that it cannot see would make the comparison unfair


def test_nobody_checks_the_answer_of_one_call_but_the_table_can_show_it(provider, tmp_path):
    wrong = {**RIGHT, "evidence": [{"id": "ev_1", "claim": "v2 p95 is 777 ms"}]}
    provider.replies.append(reply(json.dumps(wrong)))
    result = measure(tmp_path, system="one-call", ask=True)
    assert result["diagnosis"] == wrong and any("777" in problem for problem in result["refused_by_check"])


# ---------- judge ----------

EVIDENCE = [Evidence("ev_1", "compare_versions", {"minutes": 3}, {"versions": {"v1": {"now": GOOD}, "v2": {"now": SLOW}}}),
            Evidence("ev_2", "search_logs", {}, None, "Loki did not answer")]


class Judge:
    def __init__(self, *claims):
        self.claims, self.asked = claims, []

    def chat(self, messages, **options):
        self.asked.append(messages[0]["content"])
        return type("Reply", (), {"content": json.dumps({"claims": list(self.claims)})})


def claims(*pairs):
    return {**RIGHT, "evidence": [{"id": id, "claim": claim} for id, claim in pairs]}


def test_the_judge_sees_each_claim_with_its_measurement():
    model = Judge({"number": 1, "supported": True, "reason": "2006 is above 500"}, {"number": 2, "supported": False, "reason": "no"})
    found = judge.check_claims(claims(("ev_1", "v2 is slow"), ("ev_1", "v1 is slow")), EVIDENCE, model)
    assert [c["supported"] for c in found] == [True, False]
    assert '"p95_ms":2006' in model.asked[0] and "2. (ev_1) v1 is slow" in model.asked[0]


def test_a_claim_about_a_failed_tool_or_nothing_has_no_support():
    model = Judge({"number": 1, "supported": True, "reason": "x"}, {"number": 2, "supported": True, "reason": "x"},
                  {"number": 9, "supported": True, "reason": "a claim that does not exist"})
    found = judge.check_claims(claims(("ev_2", "no errors in the logs"), ("ev_7", "all is fine")), EVIDENCE, model)
    assert [c["supported"] for c in found] == [False, False] and model.asked == []
    assert judge.check_claims(claims(), EVIDENCE, model) == []


def test_a_claim_that_the_judge_forgot_is_not_supported():
    found = judge.check_claims(claims(("ev_1", "a"), ("ev_1", "b")), EVIDENCE, Judge({"number": 1, "supported": True, "reason": ""}))
    assert [c["supported"] for c in found] == [True, False]
