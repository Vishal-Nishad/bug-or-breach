"""Tracing with OpenTelemetry. One incident is one trace, from the agent to the traffic split.

OTEL_TRACES_SAMPLER=parentbased_always_off: this service records only what belongs to an incident. The page asks
for the list every few seconds, and that must not fill the storage.
"""
import atexit
import os
import threading
from contextlib import contextmanager

import httpx
from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

OURS = "bug_or_breach."

_tracer = trace.get_tracer("bug_or_breach.approval_service")
_w3c = TraceContextTextMapPropagator()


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


def follow_requests(app: FastAPI) -> None:
    FastAPIInstrumentor.instrument_app(app, excluded_urls="/health", exclude_spans=["receive", "send"])


def follow_client(client: httpx.Client) -> None:
    HTTPXClientInstrumentor.instrument_client(client)


def here() -> str | None:
    """The address of the current span, to save it with a proposal."""
    saved: dict[str, str] = {}
    _w3c.inject(saved)
    return saved.get("traceparent")


@contextmanager
def action(proposal: dict):
    """Carrying out an approved action. It belongs to the incident and not to the click, because after a crash
    there is no click any more, only the saved proposal. The name of the person stays out of the trace."""
    parent = _w3c.extract({"traceparent": proposal["trace_parent"]} if proposal["trace_parent"] else {})
    with _tracer.start_as_current_span("carry_out", context=parent, record_exception=False,
                                       set_status_on_exception=False, attributes={
            OURS + "proposal_id": str(proposal["id"]), OURS + "action": proposal["diagnosis"]["action"],
            OURS + "try": proposal["attempts"]}) as span:
        yield span


def result(span: trace.Span, status: str) -> None:
    span.set_attribute(OURS + "result", status)
    if status in ("no_answer", "failed"):  # `outdated` is a correct answer: the split had changed
        span.set_attribute("error.type", status)
        span.set_status(StatusCode.ERROR)
