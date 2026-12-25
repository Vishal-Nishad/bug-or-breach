"""Tracing with OpenTelemetry: what did the agent do, how long did it take, and what did it cost?

One incident is one trace, also when it pauses for a person and another process continues it.
Without OTEL_EXPORTER_OTLP_ENDPOINT nothing is recorded, and the agent works the same.

The names follow the OpenTelemetry standard for AI agents (semantic-conventions-genai 0.1), so that every tool
which knows the standard can read them. Our own names start with `bug_or_breach.`.

Prompts, log text and the words of the model never go into a span, because more people may look at traces than
at the data. The ID of the investigation leads to its saved state, which has everything.
"""
import atexit
import functools
import inspect
import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import urlsplit

import httpx
from langgraph.errors import GraphBubbleUp
from opentelemetry import context, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.utils import suppress_http_instrumentation
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, SpanKind, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

AGENT = "bug-or-breach"
OURS = "bug_or_breach."

_tracer = trace.get_tracer("bug_or_breach.agent")
_w3c = TraceContextTextMapPropagator()

quiet = suppress_http_instrumentation  # for requests that repeat all the time and would fill the trace


# ---------- start and stop ----------

def setup() -> None:
    if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        # The name, the address and the limits come from the standard OTEL_ settings
        provider = TracerProvider(shutdown_on_exit=False)
        # Sends in the background and drops spans when nobody takes them, so it can never stop the agent
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
        atexit.register(flush)


def flush(seconds: float = 2) -> None:
    """Send what is finished. The library itself would wait up to 30 seconds for a collector that is away,
    and Docker kills a service after 10."""
    send = getattr(trace.get_tracer_provider(), "force_flush", None)
    if send:
        sender = threading.Thread(target=send, daemon=True)
        sender.start()
        sender.join(seconds)


# ---------- the basics ----------

@contextmanager
def span(name: str, attributes: dict | None = None, kind: SpanKind = SpanKind.INTERNAL):
    """One step. An error is recorded by its type only, because its text may contain data."""
    with _tracer.start_as_current_span(name, kind=kind, attributes=_known(attributes or {}),
                                       record_exception=False, set_status_on_exception=False) as current:
        try:
            yield current
        except GraphBubbleUp:
            raise  # LangGraph pauses with an exception. Waiting for a person is not an error
        except Exception as e:
            failed(current, type(e).__name__)
            raise


def failed(current: Span, error_type: str) -> None:
    current.set_attribute("error.type", error_type)
    current.set_status(StatusCode.ERROR)


def note(**ours) -> None:
    """Add our own facts to the step that is running now."""
    trace.get_current_span().set_attributes(_known({OURS + k.replace("__", "."): v for k, v in ours.items()}))


def _known(attributes: dict) -> dict:
    return {k: v for k, v in attributes.items() if v is not None}


# ---------- one incident, one trace ----------

def start_incident(id: str, since: datetime) -> str | None:
    """Write the first span: the time in the queue. Give the address of the trace, to save it with the incident.

    A span cannot stay open while a process restarts. So the whole incident is not one long span. Each piece of
    work is a span below this one, and Jaeger shows the time between the first and the last."""
    first = _tracer.start_span("incident", context=context.Context(), start_time=_ns(since),
                               attributes={"gen_ai.conversation.id": id})
    first.end()
    saved: dict[str, str] = {}
    _w3c.inject(saved, trace.set_span_in_context(first))
    return saved.get("traceparent")


@contextmanager
def continued(trace_parent: str | None):
    """Work inside the trace that another process may have started."""
    token = context.attach(_w3c.extract({"traceparent": trace_parent} if trace_parent else {}, context.Context()))
    try:
        yield
    finally:
        context.detach(token)


def waited(name: str, since: datetime, until: datetime, **ours) -> None:
    """Write a wait after it is over. Its start comes from the saved state, so a restart cannot lose it."""
    past = _tracer.start_span(name, start_time=_ns(since),
                              attributes=_known({OURS + k: v for k, v in ours.items()}))
    past.end(end_time=_ns(max(since, until)))


def trace_id(trace_parent: str) -> str:
    return trace_parent.split("-")[1]


def _ns(at: datetime) -> int:
    return int(at.timestamp() * 1_000_000) * 1000


# ---------- the agent ----------

@contextmanager
def agent_run(id: str, model: str, llm):
    """From one stop to the next. It carries the tokens of all LLM calls inside, which is the cost."""
    with span(f"invoke_agent {AGENT}", {
        "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": AGENT, "gen_ai.conversation.id": id,
        "gen_ai.request.model": model,
    }) as run:
        try:
            yield run
        finally:
            run.set_attributes({"gen_ai.usage.input_tokens": llm.input_tokens,
                                "gen_ai.usage.output_tokens": llm.output_tokens, OURS + "llm_calls": llm.calls})


def step(name: str, function):
    """Give a step of the graph its own span. Not for steps with `interrupt`: they start again from their first line."""
    if inspect.iscoroutinefunction(function):
        @functools.wraps(function)
        async def traced(state):
            with span(name):
                return await function(state)
    else:
        @functools.wraps(function)
        def traced(state):
            with span(name):
                return function(state)
    return traced


def tool(name: str, arguments: dict, fixed: set[str], **ours):
    """`fixed` has the words that the tool itself allows. Any other text was written by the model, so it stays out."""
    shown = {k: "<text>" if isinstance(v, str) and v not in fixed else v for k, v in arguments.items()}
    return span(f"execute_tool {name}", {
        "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name, "gen_ai.agent.name": AGENT,
        "gen_ai.tool.call.arguments": json.dumps(shown), **{OURS + k: v for k, v in ours.items()},
    })


# ---------- the LLM ----------

def llm_call(settings, max_tokens: int, wants_json: bool):
    """One question to the model. With retries it is still one span, and every try has its own span inside."""
    host, port = _server(settings.api_url)
    return span(f"chat {settings.model}", {
        "gen_ai.operation.name": "chat", "gen_ai.provider.name": "groq" if host.endswith("groq.com") else "openai",
        "gen_ai.request.model": settings.model, "gen_ai.request.max_tokens": max_tokens,
        "gen_ai.request.temperature": settings.temperature,
        "gen_ai.request.reasoning.level": settings.reasoning_effort if "gpt-oss" in settings.model else None,
        "gen_ai.output.type": "json" if wants_json else None,
        "server.address": host, "server.port": port,
    }, SpanKind.CLIENT)


def llm_reply(current: Span, data: dict, from_cache: bool, limits: dict) -> None:
    usage = data.get("usage") or {}
    left = limits.get("remaining-requests", "")
    current.set_attributes(_known({
        "gen_ai.response.id": data.get("id"), "gen_ai.response.model": data.get("model"),
        "gen_ai.response.finish_reasons": [str(c.get("finish_reason")) for c in data["choices"]],
        "gen_ai.usage.input_tokens": usage.get("prompt_tokens"),
        "gen_ai.usage.output_tokens": usage.get("completion_tokens"),
        "gen_ai.usage.reasoning.output_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
        OURS + "llm.from_cache": from_cache, OURS + "llm.requests_left": int(left) if left.isdigit() else None,
    }))


@contextmanager
def http_try(url: str, number: int):
    """One HTTP request to the provider. By hand, so that no trace ID goes to another company."""
    host, port = _server(url)
    with span("POST", {"http.request.method": "POST", "url.full": url, "server.address": host, "server.port": port,
                       "http.request.resend_count": number or None}, SpanKind.CLIENT) as current:
        yield current


def http_status(current: Span, code: int) -> None:
    current.set_attribute("http.response.status_code", code)
    if code >= 400:
        failed(current, str(code))


def _server(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    return parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)


# ---------- our own services ----------

def follow(client: httpx.Client) -> None:
    """Every request of this client gets a span, and the other service continues the trace."""
    HTTPXClientInstrumentor.instrument_client(client)
