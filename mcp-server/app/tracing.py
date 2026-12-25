"""Tracing with OpenTelemetry. The MCP library itself continues the trace of the agent and gives every tool a span.

This file adds what the library cannot know: which source was asked, and how long it took. The queries stay out,
because a log search can contain words that the model wrote.
"""
import atexit
import os
import threading
from contextlib import contextmanager
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import inject
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, StatusCode

_tracer = trace.get_tracer("bug_or_breach.mcp_server")


def setup() -> None:
    if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        # The name, the address, the limits and the sampling come from the standard OTEL_ settings
        provider = TracerProvider(shutdown_on_exit=False)
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
        atexit.register(flush)


def flush(seconds: float = 2) -> None:
    """Send the last spans at the end. The library itself would wait up to 30 seconds for a collector that is away,
    and Docker kills a service after 10."""
    sender = threading.Thread(target=trace.get_tracer_provider().force_flush, daemon=True)
    sender.start()
    sender.join(seconds)


@contextmanager
def _span(name: str, kind: SpanKind, attributes: dict):
    """An error is recorded by its type only, because its text may contain data."""
    with _tracer.start_as_current_span(name, kind=kind, attributes=attributes, record_exception=False,
                                       set_status_on_exception=False) as span:
        try:
            yield span
        except Exception as e:
            span.set_attribute("error.type", type(e).__name__)
            span.set_status(StatusCode.ERROR)
            raise


def ask(system: str, url: str, queries: int = 1):
    """One question to a source. Many Prometheus queries that run together are one span, not twelve."""
    server = urlsplit(url)
    attributes = {"db.system.name": system, "server.address": server.hostname or "", "server.port": server.port or 80}
    if queries > 1:
        attributes["db.operation.batch.size"] = queries
    return _span(f"query {system}", SpanKind.CLIENT, attributes)


@contextmanager
def request(url: str, route: str):
    """One GET to another service of ours. Give the headers with which it continues the trace."""
    server = urlsplit(url)
    with _span(f"GET {route}", SpanKind.CLIENT, {
            "http.request.method": "GET", "url.full": url, "url.template": route,
            "server.address": server.hostname or "", "server.port": server.port or 80}):
        headers: dict[str, str] = {}
        inject(headers)
        yield headers


def retrieval(results: int):
    """One search in the runbooks. The question stays out, because the model wrote it. What was found can go in: the
    names of our own files."""
    return _span("retrieval", SpanKind.INTERNAL, {"gen_ai.operation.name": "retrieval", "gen_ai.retrieval.top_k": results})
