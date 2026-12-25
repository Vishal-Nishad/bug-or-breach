package main

import (
	"context"
	"net/http"
	"os"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
)

const ours = "bug_or_breach."

// startTracing sends spans to the collector. Without OTEL_EXPORTER_OTLP_ENDPOINT it does nothing.
// The name, the address and the sampling come from the standard OTEL_ settings.
func startTracing(ctx context.Context) (stop func(), err error) {
	otel.SetTextMapPropagator(propagation.TraceContext{})
	if os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT") == "" {
		return func() {}, nil
	}
	exporter, err := otlptracehttp.New(ctx)
	if err != nil {
		return nil, err
	}
	// The batcher sends in the background and drops spans when nobody takes them, so it cannot slow down a change
	provider := sdktrace.NewTracerProvider(sdktrace.WithBatcher(exporter))
	otel.SetTracerProvider(provider)
	return func() {
		wait, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		_ = provider.Shutdown(wait) // a collector that is away must not hold us up
	}, nil
}

// traced gives every request a span named after its route, in the trace of the caller.
func traced(mux *http.ServeMux) http.Handler {
	return otelhttp.NewHandler(otelhttp.RouteMiddleware(mux), "controller", otelhttp.WithRouteTracking(),
		otelhttp.WithFilter(func(r *http.Request) bool { return r.URL.Path != "/health" }))
}

// note adds our own facts to the span of the request. Never the name of the person who approved.
func note(ctx context.Context, facts ...attribute.KeyValue) {
	for i := range facts {
		facts[i].Key = ours + facts[i].Key
	}
	trace.SpanFromContext(ctx).SetAttributes(facts...)
}

// inSpan measures one step of a change.
func inSpan(ctx context.Context, name string, percent, version int, step func() error) error {
	_, span := otel.Tracer("bug_or_breach.controller").Start(ctx, name, trace.WithAttributes(
		attribute.Int(ours+"v2_percent", percent), attribute.Int(ours+"split_version", version)))
	defer span.End()
	err := step()
	if err != nil {
		span.SetAttributes(attribute.String("error.type", "not_confirmed"))
		span.SetStatus(codes.Error, "")
	}
	return err
}
