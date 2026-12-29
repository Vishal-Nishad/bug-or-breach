package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math"
	"net/http"
	"net/url"
	"strconv"
	"sync"
	"time"
)

// The limits of the simple rule. The agent's evidence check uses the same numbers.
const (
	minRequests  = 30
	maxErrors    = 5.0   // percent
	maxP95       = 500.0 // milliseconds
	timesSlower  = 3.0
	failsInARow  = 2
	measureOver  = "1m"
	requestTotal = "reservation_api_requests_total"
	latency      = "reservation_api_request_latency_seconds_bucket"
	startTime    = "reservation_app_start_time_seconds"
)

type Health struct {
	Requests, ErrorPercent, P95 float64
}

func (h Health) enough() bool  { return h.Requests >= minRequests }
func (h Health) healthy() bool { return h.enough() && h.ErrorPercent <= maxErrors && h.P95 <= maxP95 }

// failing says why v2 is bad compared with a healthy v1. It gives "" when the rule must not act.
func failing(v1, v2 Health) string {
	if !v1.healthy() || !v2.enough() {
		return "" // both bad means something they share, and a rollback cannot fix that
	}
	if v2.ErrorPercent > maxErrors {
		return fmt.Sprintf("v2 has %.1f%% errors and v1 has %.1f%%", v2.ErrorPercent, v1.ErrorPercent)
	}
	if v2.P95 > maxP95 && v2.P95 > timesSlower*v1.P95 {
		return fmt.Sprintf("v2 p95 is %.0f ms and v1 p95 is %.0f ms", v2.P95, v1.P95)
	}
	return ""
}

// Advice is what the rule thinks. In advisory mode it stays advice.
type Advice struct {
	Mode          string `json:"mode"`
	FailingChecks int    `json:"failing_checks_in_a_row"`
	Rollback      bool   `json:"advises_rollback"`
	Reason        string `json:"reason,omitempty"`
	Problem       string `json:"problem,omitempty"` // why the rule cannot judge right now
}

type Rule struct {
	Mode       string // "auto" or "advisory"
	Prometheus string
	HTTP       *http.Client
	Canary     *Canary

	mu     sync.Mutex
	advice Advice
}

func (r *Rule) Advice() Advice {
	r.mu.Lock()
	defer r.mu.Unlock()
	out := r.advice
	out.Mode = r.Mode
	return out
}

func (r *Rule) set(a Advice) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.advice = a
}

func (r *Rule) Run(ctx context.Context, every time.Duration) {
	tick := time.NewTicker(every)
	defer tick.Stop()
	for {
		r.Check(ctx)
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
	}
}

// Check looks once at both versions.
func (r *Rule) Check(ctx context.Context) {
	split := r.Canary.Status()
	if err := r.recordStarts(ctx); err != nil {
		slog.Warn("start times not read", "problem", err.Error())
	}
	v1, v2, err := r.measure(ctx)
	if err != nil {
		// Without numbers we know nothing, so the count starts again
		slog.Warn("rule has no data", "problem", err.Error())
		r.set(Advice{Problem: "Prometheus did not answer"})
		return
	}
	reason := failing(v1, v2)
	if split.V2Percent == 0 || reason == "" {
		r.set(Advice{})
		return
	}
	next := Advice{FailingChecks: r.Advice().FailingChecks + 1, Reason: reason}
	next.Rollback = next.FailingChecks >= failsInARow
	r.set(next)
	slog.Info("v2 looks bad", "checks", next.FailingChecks, "reason", reason, "mode", r.Mode)

	if next.Rollback && r.Mode == "auto" {
		if err := r.Canary.AutoRollback(ctx, split.Version, reason); err != nil {
			slog.Error("automatic rollback failed", "problem", err.Error())
			return
		}
		slog.Info("automatic rollback done", "reason", reason)
		r.set(Advice{})
	}
}

func (r *Rule) recordStarts(ctx context.Context) error {
	started, err := r.query(ctx, startTime)
	if err != nil {
		return err
	}
	for _, version := range []string{"v1", "v2"} { // anything else that uses this metric is no release
		if seconds, ok := started[version]; ok {
			if err := r.Canary.RecordStart(version, time.Unix(int64(seconds), 0)); err != nil {
				return err
			}
		}
	}
	return nil
}

func (r *Rule) measure(ctx context.Context) (v1, v2 Health, err error) {
	var numbers [3]map[string]float64
	for i, q := range []string{
		fmt.Sprintf("sum by (version) (increase(%s[%s]))", requestTotal, measureOver),
		fmt.Sprintf(`sum by (version) (increase(%s{status=~"5.."}[%s]))`, requestTotal, measureOver),
		fmt.Sprintf("1000 * histogram_quantile(0.95, sum by (version, le) (increase(%s[%s])))", latency, measureOver),
	} {
		if numbers[i], err = r.query(ctx, q); err != nil {
			return v1, v2, err
		}
	}
	read := func(version string) Health {
		h := Health{Requests: numbers[0][version], P95: numbers[2][version]}
		if h.Requests > 0 {
			h.ErrorPercent = 100 * numbers[1][version] / h.Requests
		}
		return h
	}
	return read("v1"), read("v2"), nil
}

func (r *Rule) query(ctx context.Context, promql string) (map[string]float64, error) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet,
		r.Prometheus+"/api/v1/query?query="+url.QueryEscape(promql), nil)
	if err != nil {
		return nil, err
	}
	reply, err := r.HTTP.Do(req)
	if err != nil {
		return nil, err
	}
	defer reply.Body.Close()
	var data struct {
		Status string
		Data   struct {
			Result []struct {
				Metric map[string]string
				Value  [2]any
			}
		}
	}
	if err := json.NewDecoder(reply.Body).Decode(&data); err != nil {
		return nil, err
	}
	if reply.StatusCode != http.StatusOK || data.Status != "success" {
		return nil, errors.New("Prometheus refused the query")
	}
	out := map[string]float64{}
	for _, row := range data.Data.Result {
		text, _ := row.Value[1].(string)
		if v, err := strconv.ParseFloat(text, 64); err == nil && !math.IsNaN(v) {
			out[row.Metric["version"]] = v
		}
	}
	return out, nil
}
