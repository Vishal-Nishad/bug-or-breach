"""The spans of the MCP server: complete enough to explain a slow tool, and without the words of the model."""
import asyncio
import os
import subprocess
import sys
import time
from contextlib import nullcontext

import httpx
import pytest
from mcp import Client
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, ALWAYS_OFF

from app.embedding import Embedder
from app.search import Runbooks
from app.server import build_server
from app.sources import Sources

caught = InMemorySpanExporter()
provider = TracerProvider(sampler=ParentBased(ALWAYS_OFF))  # as in docker-compose.yaml
provider.add_span_processor(SimpleSpanProcessor(caught))
trace.set_tracer_provider(provider)

GUIDES = Runbooks(os.environ["RUNBOOKS_URL"], Embedder())
INCIDENT = trace.SpanContext(0x4BF92F3577B34DA6A3CE929D0E0E4736, 0xF067AA0BA902B7, True, trace.TraceFlags(1))


def call(tool, answer=None, traced=True, guides=GUIDES, **arguments):
    """Call a tool as the agent does. Gives (the spans, the requests to the sources, the result)."""
    caught.clear()
    asked = []

    def source(request):
        asked.append(request)
        if isinstance(answer, Exception):
            raise answer
        if "controller" in request.url.host:
            return httpx.Response(200, json={"v2_percent": 10, "events": []})
        return httpx.Response(200, json={"status": "success", "data": {"result": []}})

    async def go():
        http = httpx.AsyncClient(transport=httpx.MockTransport(source))
        sources = Sources("http://prom:9090", "http://loki:3100", "http://controller", "http://events", http)
        async with Client(build_server(sources, guides)) as c:
            return await c.call_tool(tool, arguments)

    parent = trace.use_span(trace.NonRecordingSpan(INCIDENT)) if traced else nullcontext()
    with parent:
        result = asyncio.run(go())
    return caught.get_finished_spans(), asked, result


def named(spans, text):
    return [s for s in spans if text in s.name]


def test_a_tool_call_belongs_to_the_incident():
    spans, asked, _ = call("compare_versions")
    assert {s.context.trace_id for s in spans} == {INCIDENT.trace_id}
    server = next(s for s in named(spans, "tools/call") if s.kind is trace.SpanKind.SERVER)
    questions = named(spans, "query prometheus")
    assert questions and all(q.parent.span_id == server.context.span_id for q in questions)
    # Many small questions at the same moment are one span with their number
    assert len(questions) < len(asked) == sum(q.attributes.get("db.operation.batch.size", 1) for q in questions)


def test_only_our_own_service_gets_the_trace_id():
    spans, asked, _ = call("get_deployments")
    request = named(spans, "GET /v1/deployments")[0]
    assert asked[0].headers["traceparent"] == f"00-{INCIDENT.trace_id:032x}-{request.context.span_id:016x}-01"
    assert all("traceparent" not in r.headers for tool in ("compare_versions", "search_logs") for r in call(tool)[1])


def test_the_words_of_the_model_are_not_in_the_spans():
    spans, asked, result = call("search_logs", contains="guestanna")
    assert not result.is_error and any("guestanna" in str(r.url.params) for r in asked)
    assert named(spans, "query loki") and "guestanna" not in "".join(s.to_json() for s in spans)
    spans, _, result = call("search_runbooks", question="guestanna cannot book a room")
    assert not result.is_error and named(spans, "retrieval")
    assert "guestanna" not in "".join(s.to_json() for s in spans)


def test_a_trace_shows_which_runbooks_were_found():
    """If the agent followed wrong advice, this tells whether the search or the model was the reason."""
    spans, _, result = call("search_runbooks", question="Redis get failed")
    search, query = named(spans, "retrieval")[0], named(spans, "query postgresql")[0]
    assert search.attributes["gen_ai.operation.name"] == "retrieval" and search.attributes["gen_ai.retrieval.top_k"] == 3
    assert list(search.attributes["bug_or_breach.runbooks.found"]) == \
        [s["source"] for s in result.structured_content["sections"]]
    assert 0 < search.attributes["bug_or_breach.runbooks.similarity"] < 1
    assert query.parent.span_id == search.context.span_id and search.context.trace_id == INCIDENT.trace_id


@pytest.mark.parametrize("tool, name", [("compare_versions", "query prometheus"), ("search_logs", "query loki"),
                                        ("get_deployments", "GET /v1/deployments")])
def test_a_broken_source_is_visible(tool, name):
    spans, _, result = call(tool, httpx.ConnectError("secret detail"))
    assert result.is_error
    failed = named(spans, name)[0]
    assert failed.status.status_code is trace.StatusCode.ERROR and failed.attributes["error.type"] == "SourceDown"
    assert "secret detail" not in "".join(s.to_json() for s in spans)


def test_a_broken_runbook_search_is_visible():
    away = Runbooks("postgresql://nobody:secret@127.0.0.1:1/none", Embedder())
    spans, _, result = call("search_runbooks", guides=away, question="Redis get failed")
    assert result.is_error
    for name in ("retrieval", "query postgresql"):
        failed = named(spans, name)[0]
        assert failed.status.status_code is trace.StatusCode.ERROR and failed.attributes["error.type"]
    assert "secret" not in "".join(s.to_json() for s in spans)


def test_without_an_incident_there_is_no_trace():
    assert call("compare_versions", traced=False)[0] == ()


def test_a_collector_that_is_away_does_not_hold_up_the_end():
    """In a process of its own, because it is about the end of the program. Docker kills it after 10 seconds."""
    program = ("import time; from app import tracing; from opentelemetry import trace; tracing.setup(); "
               "trace.get_tracer('t').start_span('s').end(); print(time.time())")
    away = {**os.environ, "OTEL_EXPORTER_OTLP_ENDPOINT": "http://192.0.2.1:4318", "OTEL_TRACES_SAMPLER": "always_on"}
    done = subprocess.run([sys.executable, "-c", program], env=away, check=True, timeout=90, stdout=subprocess.PIPE)
    assert time.time() - float(done.stdout) < 6  # only the end. The start alone can take that long on a busy machine
