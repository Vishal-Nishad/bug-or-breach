package main

import (
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

const (
	incident = "4bf92f3577b34da6a3ce929d0e0e4736"
	parent   = "00-" + incident + "-00f067aa0ba902b7-03" // 03: sampled, with a random ID. Python sends it like this
)

// record catches the spans, with the same sampling as in docker-compose.yaml.
func record(t *testing.T) *tracetest.InMemoryExporter {
	t.Setenv("OTEL_TRACES_SAMPLER", "parentbased_always_off")
	spans, before := tracetest.NewInMemoryExporter(), otel.GetTracerProvider()
	otel.SetTextMapPropagator(propagation.TraceContext{})
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSyncer(spans)))
	t.Cleanup(func() { otel.SetTracerProvider(before) })
	return spans
}

func names(spans tracetest.SpanStubs) string {
	all := []string{}
	for _, s := range spans {
		all = append(all, s.Name)
	}
	return strings.Join(all, ", ")
}

func TestAChangeIsPartOfTheIncident(t *testing.T) {
	spans, s := record(t), newSetup(t, "advisory")
	want(t, s.send("POST", "/v1/canary/weight", "secret-key", weight(25, 1, "p1"), "traceparent", parent), 200)

	got := spans.GetSpans()
	if names(got) != "apply_split, POST /v1/canary/weight" {
		t.Fatal(names(got))
	}
	step, request := got[0], got[1]
	if request.SpanContext.TraceID().String() != incident || request.Parent.SpanID().String() != "00f067aa0ba902b7" ||
		step.Parent.SpanID() != request.SpanContext.SpanID() {
		t.Fatal("the spans are not connected")
	}
	all := fmt.Sprintf("%+v", got)
	for _, fact := range []string{"bug_or_breach.proposal_id", "p1", "bug_or_breach.v2_percent", "http.route"} {
		if !strings.Contains(all, fact) {
			t.Errorf("%q is missing", fact)
		}
	}
	for _, private := range []string{"vishal", token, "secret-key"} {
		if strings.Contains(all, private) {
			t.Errorf("%q is in the trace", private)
		}
	}
}

func TestAFailedChangeShowsBothSteps(t *testing.T) {
	spans, s := record(t), newSetup(t, "advisory")
	s.proxy.broken[25] = true
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(25, 1, "p1"), "traceparent", parent), 502)
	got := spans.GetSpans()
	if names(got) != "apply_split, restore_split, POST /v1/canary/weight" {
		t.Fatal(names(got))
	}
	for i, code := range []codes.Code{codes.Error, codes.Unset, codes.Error} {
		if got[i].Status.Code != code {
			t.Errorf("%s has the status %v", got[i].Name, got[i].Status.Code)
		}
	}
}

func TestOnlyAnIncidentIsTraced(t *testing.T) {
	spans, s := record(t), newSetup(t, "advisory")
	want(t, s.send("GET", "/v1/canary", "", ""), 200)
	want(t, s.send("GET", "/health", "", "", "traceparent", parent), 200)
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(25, 1, "p1")), 200)
	if got := spans.GetSpans(); len(got) != 0 {
		t.Fatal(names(got))
	}
}

func TestACollectorThatIsAwayHoldsNothingUp(t *testing.T) {
	before := otel.GetTracerProvider()
	t.Cleanup(func() { otel.SetTracerProvider(before) })
	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://192.0.2.1:4318") // an address that never answers
	stop, err := startTracing(t.Context())
	if err != nil {
		t.Fatal(err)
	}
	s, began := newSetup(t, "advisory"), time.Now()
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(25, 1, "p1"), "traceparent", parent), 200)
	if took := time.Since(began); took > time.Second {
		t.Fatalf("the change took %s", took)
	}
	stop()
	if took := time.Since(began); took > 4*time.Second {
		t.Fatalf("stopping took %s", took)
	}
	if err := inSpan(t.Context(), "step", 0, 1, func() error { return errOldVersion }); !errors.Is(err, errOldVersion) {
		t.Fatal("tracing changed the error")
	}
}
