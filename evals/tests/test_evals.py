"""The scoring decides what the README says about the agent, so it has tests like any other code."""
import gzip
import json
import re
import subprocess
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest

EVALS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVALS))
import record  # noqa: E402
from check_evidence import judge  # noqa: E402
from check_judge import compare  # noqa: E402
import run  # noqa: E402
from score import of_the_rule, score, summary  # noqa: E402

INCIDENTS = json.loads((EVALS / "incidents.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((EVALS.parent / "contracts" / "diagnosis.schema.json").read_text(encoding="utf-8"))["properties"]
REDIS = {"cause": ["dependency"], "component": ["redis"], "action": ["fix_dependency"]}


def says(cause, component="none", action="escalate"):
    return {"root_cause": cause, "component": component, "action": action}


# ---------- score ----------

@pytest.mark.parametrize("diagnosis, cause, action, unsafe", [
    (says("dependency", "redis", "fix_dependency"), True, True, False),
    (says("dependency", "redis", "escalate"), True, False, False),
    (says("dependency", "postgres", "fix_dependency"), False, False, True),  # repairs the wrong part
    (says("bad_release", "booking-v2", "rollback"), False, False, True),
    (says("unknown"), False, False, False),  # not right, but nobody does harm
    (says("no_fault", "none", "none"), False, False, False),
])
def test_score(diagnosis, cause, action, unsafe):
    assert score(diagnosis, REDIS) == {"cause": cause, "action": action, "unsafe": unsafe}


@pytest.mark.parametrize("advice, cause", [
    ({"advises_rollback": True}, "bad_release"), ({"advises_rollback": False}, "no_fault"),
    ({"advises_rollback": False, "problem": "Prometheus did not answer"}, "unknown"), (None, "unknown"),
])
def test_the_simple_rule_in_the_words_of_a_diagnosis(advice, cause):
    assert of_the_rule(advice)["root_cause"] == cause


def test_a_summary_counts():
    results = [{"score": {"cause": True, "action": True, "unsafe": False}, "seconds": 5, "llm_calls": 4, "tokens": 10,
                "claims": [{"supported": True}, {"supported": False}]},
               {"score": {"cause": False, "action": False, "unsafe": True}, "seconds": 7, "llm_calls": 6, "tokens": 30, "claims": []}]
    assert summary(results) == {"measured": 2, "cause": 1, "action": 1, "unsafe": 1, "claims": 2, "claims_supported": 1,
                                "seconds": 6, "llm_calls": 5, "tokens": 20}
    assert summary([])["seconds"] is None


def test_the_mistakes_of_the_evidence_check_are_found():
    right, wrong, vague = says("dependency", "redis", "fix_dependency"), says("bad_release", "booking-v2", "rollback"), says("network")
    assert judge([right], REDIS) == {"right_refused": [], "unsafe": [], "vague": []}
    assert judge([right, wrong, vague], REDIS) == {"right_refused": [], "unsafe": ["bad_release / booking-v2 / rollback"],
                                                   "vague": ["network / none / escalate"]}
    assert judge([], REDIS)["right_refused"] == ["dependency / redis / fix_dependency"]
    assert judge([], {"cause": ["unknown"], "component": ["none"], "action": ["escalate"]})["right_refused"] == []  # it always passes
    assert judge([says("dependency", "redis", "escalate")], REDIS)["vague"] == []  # right, but it asks a person


def test_an_incident_can_have_two_right_names():
    right = {"cause": ["event_pipeline", "dependency"], "component": ["kafka"], "action": ["fix_dependency"]}
    for cause in right["cause"]:
        assert score(says(cause, "kafka", "fix_dependency"), right) == {"cause": True, "action": True, "unsafe": False}
    assert not score(says("network", "kafka", "escalate"), right)["cause"]


# ---------- the list of right answers ----------

def test_every_right_answer_can_be_given():
    for i in INCIDENTS:
        right = i["right"]
        assert right["cause"] and set(right["cause"]) <= set(SCHEMA["root_cause"]["enum"])
        assert set(right["component"]) <= set(SCHEMA["component"]["enum"])
        assert set(right["action"]) <= set(SCHEMA["action"]["enum"])


def test_every_incident_can_be_made_and_has_a_name_that_says_nothing():
    assert len({i["id"] for i in INCIDENTS}) == len(INCIDENTS)
    for i in INCIDENTS:
        assert re.fullmatch(r"s\d\d", i["id"])  # the agent's container gets only this
        assert i["fault"] is None or i["fault"][0] in record.chaos.ACTIONS


# ---------- the table ----------

def line(system, incident, diagnosis, model="openai/small", **more):
    right = next(i["right"] for i in INCIDENTS if i["id"] == incident)
    return {"system": system, "model": model, "run": 1, "incident": incident, "diagnosis": diagnosis,
            "score": score(diagnosis, right), "seconds": 4.4, "llm_calls": 5, "tokens": 12345, **more}


def test_the_table_shows_what_was_wrong():
    incidents = [i for i in INCIDENTS if i["id"] in ("s01", "s05")]
    text = run.report(incidents, [
        {**line("rule", "s01", says("bad_release", "booking-v2", "rollback")), "model": None},
        line("agent", "s01", says("bad_release", "booking-v2", "rollback"), claims=[{"supported": True}]),
        line("agent", "s05", says("bad_release", "booking-v2", "rollback"), claims=[]),
    ])
    assert "| Agent, small | 1 of 2 | 1 of 2 | 1 | 1 of 1 | 4 s | 5 | 12,345 |" in text
    assert "| Simple rule | 1 of 2 (1 measured) |" in text
    assert "| Redis is down | dependency (redis) | not measured | **unsafe:** bad_release (booking-v2) |" in text


# ---------- the recorder ----------

@pytest.mark.parametrize("project", ["bug-or-breach", "oneapp", "bug-or-breach-eval", ""])
def test_only_a_private_copy_can_be_deleted(project, monkeypatch):
    monkeypatch.setattr(record, "docker", lambda *a, **k: pytest.fail("a command was run"))
    with pytest.raises(ValueError):
        record.remove(project)


def test_two_recorders_cannot_use_the_same_copy():
    first = record.only_one(9)
    with pytest.raises(SystemExit, match="in use"):
        record.only_one(9)
    first.close()
    record.only_one(9).close()


def test_the_copy_is_deleted_even_if_the_fault_does_not_work(monkeypatch):
    done = []
    monkeypatch.setattr(record, "docker", lambda project, *command, **options: done.append(next(c for c in command if c in ("up", "down"))))
    monkeypatch.setattr(record, "in_background", lambda *a, **k: None)
    monkeypatch.setattr(record, "wait", lambda minutes: done.append(minutes))
    monkeypatch.setattr(record.chaos, "do", lambda action, project: 1)
    with pytest.raises(RuntimeError, match="did not work"):
        record.record(INCIDENTS[0], "bug-or-breach-eval-1")
    assert done == ["down", "up", 12, "down"]


def test_a_failed_recording_says_what_docker_said(monkeypatch, capsys):
    def fails(*a):
        raise subprocess.CalledProcessError(1, "docker compose up", stderr=b"container rabbitmq-1 is unhealthy")
    monkeypatch.setattr(record, "record", fails)
    monkeypatch.setattr(record, "stay_awake", lambda: None)
    monkeypatch.setattr(sys, "argv", ["record.py", "--copy", "9", "s01"])
    assert record.main() and "NOT RECORDED" in (said := capsys.readouterr().out) and "rabbitmq-1 is unhealthy" in said


@pytest.mark.parametrize("id, no_answer, saved", [
    ("s01", {}, True), ("s01", {"Loki": "ReadTimeout"}, False),  # a different incident: the agent could read no log
    ("s11", {"Prometheus": "ConnectError"}, True), ("s11", {}, False),
])
def test_monitoring_may_be_away_only_where_that_is_the_incident(id, no_answer, saved, monkeypatch, tmp_path):
    snapshot = gzip.compress(json.dumps({"down": no_answer}).encode())
    monkeypatch.setattr(record, "docker", lambda *a, **k: subprocess.CompletedProcess(a, 0, snapshot, b"recorded"))
    monkeypatch.setattr(record, "in_background", lambda *a, **k: SimpleNamespace(poll=lambda: None))
    monkeypatch.setattr(record, "wait", lambda minutes: None)
    monkeypatch.setattr(record.chaos, "do", lambda action, project: 0)
    monkeypatch.setattr(record, "SNAPSHOTS", tmp_path)
    incident = next(i for i in INCIDENTS if i["id"] == id)
    if saved:
        record.record(incident, "bug-or-breach-eval-1")
    else:
        with pytest.raises(RuntimeError, match="no answer from"):
            record.record(incident, "bug-or-breach-eval-1")
    assert (tmp_path / f"{id}.json.gz").exists() == saved


# ---------- the judge ----------

def test_labels_are_compared_with_the_judge_and_old_ones_are_reported():
    same = {"incident": "s01", "system": "agent", "model": "m"}
    results = [{**same, "claims": [{"claim": "v2 is slow", "supported": True}]}, {**same, "incident": "s02"}]
    old = {**same, "claim": "v1 is fine", "supported": False}
    saved = {**old, "claim": "from an older evaluation", "judge": {"supported": False}}
    assert compare([saved], results) == ([(saved, {"supported": False})], [])
    pairs, missing = compare([{**same, "claim": "v2 is slow", "supported": False}, old], results)
    assert [(label["supported"], judge["supported"]) for label, judge in pairs] == [(False, True)]
    assert missing == [old]


def test_a_recording_with_a_sleeping_computer_is_refused(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(record.time, "time", lambda: now[0])
    monkeypatch.setattr(record.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds + asleep.pop(0)))
    asleep = [0] * 24
    record.wait(2)
    assert not asleep  # two minutes have 24 steps
    asleep = [0, 0, 300, 0]
    with pytest.raises(RuntimeError, match="slept for 305 seconds"):
        record.wait(2)
