"""One incident is one trace, from the proposal to the changed traffic. Everything else leaves no spans."""
import os
import subprocess
import sys
import time

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ParentBased

from conftest import AGENT, decide, proposal

caught = InMemorySpanExporter()
provider = TracerProvider(sampler=ParentBased(ALWAYS_OFF))  # as in docker-compose.yaml
provider.add_span_processor(SimpleSpanProcessor(caught))
trace.set_tracer_provider(provider)

INCIDENT = "4bf92f3577b34da6a3ce929d0e0e4736"
FROM_AGENT = {**AGENT, "traceparent": f"00-{INCIDENT}-00f067aa0ba902b7-01"}


@pytest.fixture
def found(service):
    """A proposal that the agent sent inside its trace."""
    caught.clear()
    reply = service.post("/v1/proposals", json=proposal(), headers=FROM_AGENT)
    assert reply.status_code == 201
    return reply.json()


def spans(name=""):
    return [s for s in caught.get_finished_spans() if name in s.name]


def test_the_approved_action_is_in_the_trace_of_the_incident(found, person, controller):
    received = spans("POST /v1/proposals")[0]
    assert received.parent.span_id == 0x00F067AA0BA902B7
    decide(person, found)
    action = spans("carry_out")[0]
    assert action.parent.span_id == received.context.span_id
    assert dict(action.attributes) == {
        "bug_or_breach.proposal_id": found["proposal_id"], "bug_or_breach.action": "rollback",
        "bug_or_breach.try": 1, "bug_or_breach.result": "done"}
    request = [s for s in spans() if s.kind is trace.SpanKind.CLIENT and s.parent.span_id == action.context.span_id]
    assert len(request) == 1
    assert {f"{s.context.trace_id:032x}" for s in spans()} == {INCIDENT}


def test_the_controller_continues_the_trace(found, person, controller, monkeypatch):
    got = []
    answer = type(controller).__call__
    monkeypatch.setattr(type(controller), "__call__", lambda self, r: got.append(r.headers.get("traceparent")) or answer(self, r))
    decide(person, found)
    assert len(got) == 1 and got[0].startswith(f"00-{INCIDENT}-") and got[0].endswith("-01")


def test_a_try_after_a_crash_is_in_the_same_trace(service, found, person, controller, sql):
    controller.problems = [httpx.ConnectError("away")]
    decide(person, found)
    sql("UPDATE proposals SET next_try_at = now()")
    service.app.state.approvals.finish_old_work()  # another process does this, without any click
    first, second = spans("carry_out")
    assert (first.attributes["bug_or_breach.result"], second.attributes["bug_or_breach.result"]) == ("no_answer", "done")
    assert first.status.status_code is trace.StatusCode.ERROR and second.status.status_code is trace.StatusCode.UNSET
    assert first.context.trace_id == second.context.trace_id == int(INCIDENT, 16)


def test_the_page_makes_no_traces(service, person):
    caught.clear()
    person.get("/v1/proposals")
    service.get("/health", headers=FROM_AGENT)
    assert spans() == []


def test_a_proposal_without_a_trace_works_the_same(service, person):
    caught.clear()
    new = service.post("/v1/proposals", json=proposal(), headers=AGENT).json()
    assert decide(person, new).json()["status"] == "done" and spans() == []


def test_no_names_and_no_secrets(found, person):
    decide(person, found, reason="It hurts Anna")
    everything = "".join(s.to_json() for s in spans())
    for private in ("vishal", "right-password", "agent-token", "controller-token", "Anna", "Users say", "2292"):
        assert private not in everything, private


def test_a_collector_that_is_away_does_not_hold_up_the_end():
    """In a process of its own, because it is about the end of the program. Docker kills it after 10 seconds."""
    program = ("import time; from app import tracing; from opentelemetry import trace; tracing.setup(); "
               "trace.get_tracer('t').start_span('s').end(); print(time.time())")
    away = {**os.environ, "OTEL_EXPORTER_OTLP_ENDPOINT": "http://192.0.2.1:4318", "OTEL_TRACES_SAMPLER": "always_on"}
    done = subprocess.run([sys.executable, "-c", program], env=away, check=True, timeout=90, stdout=subprocess.PIPE)
    assert time.time() - float(done.stdout) < 6  # only the end. The start alone can take that long on a busy machine
