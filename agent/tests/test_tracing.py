"""What Jaeger shows of an incident. The spans are real, and only the LLM, the tools and the approvals are scripted."""
import asyncio
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON

from app import tracing
from app.agent import investigate
from app.evidence import Tools
from app.llm import LLM, LLMUnavailable, Settings
from test_agent import DONE, FULL, GOOD, RUSH, UNKNOWN, Script, ask, lines, says, server
from test_worker import NOBODY, URL, runs, script, world  # noqa: F401  (world is a fixture)

OURS = "bug_or_breach."
caught = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def recording():
    """The tests in the files before this one run with tracing switched off."""
    provider = TracerProvider(sampler=ALWAYS_ON)
    provider.add_span_processor(SimpleSpanProcessor(caught))
    trace.set_tracer_provider(provider)


@pytest.fixture(autouse=True)
def empty():
    caught.clear()


def spans(name=""):
    return sorted((s for s in caught.get_finished_spans() if name in s.name), key=lambda s: s.start_time)


def tree(root):
    """The spans below one span, as Jaeger draws them. Without the spans of the MCP library."""
    lines = []
    for child in (s for s in spans() if s.parent and s.parent.span_id == root.context.span_id):
        if not child.instrumentation_scope.name.startswith("mcp"):
            lines += [child.name] + ["  " + line for line in tree(child)]
    return lines


def ours(span):
    return {k[len(OURS):]: v for k, v in span.attributes.items() if k.startswith(OURS)}


def is_error(span):
    return span.status.status_code is trace.StatusCode.ERROR


def everything():
    return "".join(s.to_json() for s in caught.get_finished_spans())


# ---------- one investigation ----------

def answer(message, finish="stop"):
    return httpx.Response(200, headers={"x-ratelimit-remaining-requests": "93"}, json={
        "id": "chatcmpl-1", "model": "openai/gpt-oss-20b", "choices": [{"message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 50,
                  "completion_tokens_details": {"reasoning_tokens": 30}}})


def groq(*replies):
    """The real LLM client. Only the network is scripted."""
    queue, requests = list(replies), []

    def network(request):
        requests.append(request)
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    llm = LLM(Settings(api_key="secret-key", model="openai/gpt-oss-20b", temperature=0.0, cache_mode="off"),
              httpx.MockTransport(network), lambda s: None)
    llm.requests = requests
    return llm


def look(**arguments):
    return answer(ask(("compare_versions", arguments)), "tool_calls")


def written(diagnosis):
    return answer({"content": json.dumps(diagnosis)})


def run(llm, mcp=None, alert="booking is slow"):
    async def go():
        with tracing.agent_run("inv-1", llm.settings.model, llm):  # as in the worker
            async with Tools(mcp or server()) as tools:
                return await investigate(alert, llm, tools)
    return asyncio.run(go())


def test_one_investigation_as_jaeger_shows_it():
    run(groq(look(minutes=5), answer(DONE), written(says())))
    root = spans("invoke_agent")[0]
    assert tree(root) == [
        "choose_tool",
        "  chat openai/gpt-oss-20b",
        "    POST",
        "collect",
        "  execute_tool compare_versions",
        "choose_tool",
        "  chat openai/gpt-oss-20b",
        "    POST",
        "diagnose",
        "  chat openai/gpt-oss-20b",
        "    POST",
        "check",
        "propose",
    ]
    assert not any(map(is_error, spans())) and len({s.context.trace_id for s in spans()}) == 1
    assert ours(spans("check")[0]) == {
        "diagnosis.root_cause": "bad_release", "diagnosis.component": "booking-v2", "diagnosis.confidence": "high",
        "diagnosis.action": "rollback", "check.problems": 0}


def test_the_names_of_the_standard():
    """https://github.com/open-telemetry/semantic-conventions-genai, version 0.1"""
    run(groq(look(minutes=5), answer(DONE), written(says())))
    agent, chat, tool = spans("invoke_agent")[0], spans("chat")[0], spans("execute_tool")[0]
    assert agent.attributes["gen_ai.operation.name"] == "invoke_agent"
    assert agent.attributes["gen_ai.conversation.id"] == "inv-1"
    assert (agent.attributes["gen_ai.usage.input_tokens"], agent.attributes["gen_ai.usage.output_tokens"]) == (3000, 150)
    assert chat.kind is trace.SpanKind.CLIENT
    assert {k: v for k, v in chat.attributes.items() if k.startswith("gen_ai.")} == {
        "gen_ai.operation.name": "chat", "gen_ai.provider.name": "groq",
        "gen_ai.request.model": "openai/gpt-oss-20b", "gen_ai.request.max_tokens": 1500,
        "gen_ai.request.temperature": 0.0, "gen_ai.request.reasoning.level": "low",
        "gen_ai.response.id": "chatcmpl-1", "gen_ai.response.model": "openai/gpt-oss-20b",
        "gen_ai.response.finish_reasons": ("tool_calls",), "gen_ai.usage.input_tokens": 1000,
        "gen_ai.usage.output_tokens": 50, "gen_ai.usage.reasoning.output_tokens": 30}
    assert ours(chat)["llm.requests_left"] == 93
    assert (tool.attributes["gen_ai.operation.name"], tool.attributes["gen_ai.tool.name"]) == (
        "execute_tool", "compare_versions")
    assert tool.attributes["gen_ai.tool.call.arguments"] == '{"minutes": 5}' and ours(tool) == {"evidence_id": "ev_1"}


def test_a_rate_limit_shows_every_try_and_the_waiting():
    llm = groq(httpx.Response(429, headers={"retry-after": "7"}), httpx.ConnectError("no"), answer(DONE))
    llm.chat([{"role": "user", "content": "hi"}])
    chat = spans("chat")[0]
    assert tree(chat) == ["POST", "wait_before_retry", "POST", "wait_before_retry", "POST"]
    first, second, third = spans("POST")
    assert (first.attributes["http.response.status_code"], first.attributes["error.type"]) == (429, "429")
    assert second.attributes["error.type"] == "ConnectError" and is_error(first) and is_error(second)
    assert [s.attributes.get("http.request.resend_count") for s in (first, second, third)] == [None, 1, 2]
    assert not is_error(chat) and not is_error(third)  # it worked in the end


def test_a_model_that_never_answers_is_an_error_without_its_text():
    with pytest.raises(LLMUnavailable):
        groq(httpx.Response(400, text="secret detail")).chat([{"role": "user", "content": "hi"}])
    chat = spans("chat")[0]
    assert is_error(chat) and chat.attributes["error.type"] == "LLMUnavailable" and "secret detail" not in everything()


def test_a_failed_tool_and_a_refused_diagnosis_are_visible():
    run(groq(look(minutes=5), look(minutes=6), answer(DONE), written(says()), answer(DONE), written(says())),
        server(broken=("compare_versions",)))
    assert [(is_error(s), s.attributes["error.type"]) for s in spans("execute_tool")] == [(True, "tool_error")] * 2
    assert [ours(s)["check.problems"] > 0 for s in spans("check")] == [True, True]


def test_a_question_that_the_code_refuses_is_visible():
    run(groq(look(minutes=5), look(minutes=5), answer(DONE), written(says())))
    assert len(spans("execute_tool")) == 1 and ours(spans("collect")[1])["refused_tool_calls"] == ("asked_again",)


def test_a_runbook_that_the_code_brings_is_visible():
    run(groq(answer(ask(("search_logs", {})), "tool_calls"), answer(DONE), written(UNKNOWN)))
    [collect] = spans("collect")
    assert ours(collect)["runbook_for"] == "ev_1"
    assert [line for line in tree(collect) if "execute_tool" in line] == ["execute_tool search_logs", "execute_tool search_runbooks"]


def test_requests_that_the_code_counts_are_visible():
    run(groq(look(minutes=3), answer(DONE), written(UNKNOWN)), server(v1=FULL, v2=GOOD, requests=RUSH))
    [collect] = spans("collect")
    assert ours(collect) == {"rush_in": "ev_2", "runbook_for": "ev_2"}
    assert [line for line in tree(collect) if "execute_tool" in line] == [
        "execute_tool compare_versions", "execute_tool query_metric", "execute_tool search_runbooks"]


# ---------- what must never be in a trace ----------

def test_no_prompts_no_logs_no_model_text_and_no_key():
    asks_for_a_guest = answer({**ask(("search_logs", {"component": "guest-anna", "minutes": 5})),
                               "content": "thinking about Berta"}, "tool_calls")
    invented = says(claims=(("ev_1", "Carla waited 5551234 ms"), ("ev_Dora", "x")))
    state = run(groq(asks_for_a_guest, answer(DONE), *[written(invented), answer(DONE)] * 2),
                server(logs=[[lines("Emil could not book", "ERROR")]]), alert="Frida says it is slow")
    assert "5551234 is not in any result" in str(state["problems"]) and "ev_Dora" in str(state["problems"])
    assert "Emil" in state["evidence"][0].text()
    assert state["advice"][0]["arguments"] == {"question": "Emil could not book"}  # the code searched with this text
    shown = [json.loads(s.attributes["gen_ai.tool.call.arguments"]) for s in spans("execute_tool")]
    assert shown == [{"component": "<text>", "minutes": 5}, {"question": "<text>"}]
    for private in ("anna", "Berta", "Carla", "5551234", "Dora", "Emil", "Frida", "You are", "secret-key", "Bearer"):
        assert private not in everything(), private


def test_the_llm_provider_never_sees_a_trace_id():
    llm = groq(look(minutes=5), answer(DONE), written(says()))
    run(llm)
    assert len(llm.requests) == 3 and not any("traceparent" in r.headers for r in llm.requests)


# ---------- tracing must never disturb the agent ----------

def test_without_an_address_nothing_is_switched_on(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setattr(trace, "set_tracer_provider", lambda p: pytest.fail("it switched tracing on"))
    tracing.setup()


def test_a_collector_that_hangs_does_not_hold_up_the_end(monkeypatch):
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: SimpleNamespace(force_flush=lambda: time.sleep(3)))
    start = time.monotonic()
    tracing.flush(0.1)
    assert time.monotonic() - start < 1


def test_a_collector_that_is_away_does_not_hold_up_the_end():
    """In a process of its own, because it is about the end of the program. Docker kills it after 10 seconds."""
    program = ("import time; from app import tracing; from opentelemetry import trace; tracing.setup(); "
               "trace.get_tracer('t').start_span('s').end(); print(time.time())")
    away = {**os.environ, "OTEL_EXPORTER_OTLP_ENDPOINT": "http://192.0.2.1:4318", "OTEL_TRACES_SAMPLER": "always_on"}
    done = subprocess.run([sys.executable, "-c", program], env=away, check=True, timeout=90, stdout=subprocess.PIPE)
    assert time.time() - float(done.stdout) < 6  # only the end. The start alone can take that long on a busy machine


# ---------- the whole incident, over pauses and restarts ----------

needs_database = pytest.mark.skipif(not URL, reason="needs the database, so it runs in the container")


def incident_tree():
    roots = [s for s in spans() if s.parent is None]
    assert [r.name for r in roots] == ["incident"]
    assert len({s.context.trace_id for s in spans()}) == 1
    return [line for line in tree(roots[0]) if not line.startswith("    ")]


@needs_database
def test_one_incident_is_one_trace_in_four_processes(world):
    runs(world, script(), alert="slow")
    runs(world, NOBODY)
    world.decide("done")
    runs(world, NOBODY)
    row, _ = runs(world, NOBODY)
    assert row["status"] == "finished"
    assert incident_tree() == [
        "invoke_agent bug-or-breach",
        "  choose_tool", "  collect", "  choose_tool", "  diagnose", "  check", "  propose", "  send",
        "wait_for_person",
        "invoke_agent bug-or-breach",
        "wait_for_new_measurements",
        "invoke_agent bug-or-breach",
        "  look", "  report",
    ]
    assert not any(map(is_error, spans()))  # a pause is not an error
    assert ours(spans("look")[0]) == {"recovered": "yes"} and ours(spans("report")[0]) == {"outcome": "recovered"}
    assert row["trace_parent"].split("-")[1] == f"{spans('incident')[0].context.trace_id:032x}"
    assert "vishal" not in everything()


@needs_database
def test_the_wait_has_its_real_length(world):
    runs(world, script(), alert="slow")
    time.sleep(1.2)
    world.decide("refused")
    time.sleep(0.6)  # the agent notices it later, and that is not the time of the person
    runs(world, NOBODY)
    wait = spans("wait_for_person")[0]
    assert 1.1 < (wait.end_time - wait.start_time) / 1e9 < 1.7 and ours(wait)["decision"] == "refused"
    assert wait.start_time >= spans("send")[0].start_time


@needs_database
def test_the_approval_service_continues_the_trace(world):
    runs(world, script(), alert="slow")
    send = next(s for s in spans() if s.parent and s.parent.span_id == spans("send")[0].context.span_id)
    assert [p[:-3] for p in world.trace_parents] == [f"00-{send.context.trace_id:032x}-{send.context.span_id:016x}"]


@needs_database
def test_asking_for_the_decision_makes_no_spans(world):
    runs(world, script(), alert="slow")
    caught.clear()
    runs(world, NOBODY, times=5)
    assert len(world.trace_parents) == 6 and spans() == []


@needs_database
def test_a_crash_is_visible_and_the_next_try_is_in_the_same_trace(world):
    llm = script(RuntimeError("secret detail"), says())
    runs(world, llm, alert="slow")
    runs(world, llm)
    first, second = spans("invoke_agent")
    assert is_error(first) and first.attributes["error.type"] == "RuntimeError" and not is_error(second)
    assert first.context.trace_id == second.context.trace_id and first.parent.span_id == second.parent.span_id
    assert "secret detail" not in everything()
    assert "send" in tree(second)
