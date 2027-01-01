package main

import (
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"regexp"
	"strconv"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

var uuid = regexp.MustCompile(`^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$`)

// newMetrics gives an empty list of metrics, with those of Go itself.
func newMetrics(ours ...prometheus.Collector) *prometheus.Registry {
	registry := prometheus.NewRegistry()
	registry.MustRegister(collectors.NewGoCollector(), collectors.NewProcessCollector(collectors.ProcessCollectorOpts{}))
	registry.MustRegister(ours...)
	return registry
}

// basicAPI is all that a relay needs.
func basicAPI(metrics *prometheus.Registry) *http.ServeMux {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		reply(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	mux.Handle("GET /metrics", promhttp.HandlerFor(metrics, promhttp.HandlerOpts{}))
	return mux
}

// newAPI can only read. A replay is a command in the container, so nobody can start one from outside.
func newAPI(store *Store, metrics *prometheus.Registry) http.Handler {
	mux := basicAPI(metrics)
	mux.HandleFunc("GET /v1/incidents", func(w http.ResponseWriter, r *http.Request) {
		limit := 20
		if text := r.URL.Query().Get("limit"); text != "" {
			var err error
			if limit, err = strconv.Atoi(text); err != nil || limit < 1 || limit > 100 {
				fail(w, http.StatusUnprocessableEntity, "limit must be from 1 to 100")
				return
			}
		}
		found, err := store.Incidents(r.Context(), limit)
		answer(w, map[string]any{"incidents": found}, err)
	})
	mux.HandleFunc("GET /v1/incidents/{id}", func(w http.ResponseWriter, r *http.Request) {
		if !uuid.MatchString(r.PathValue("id")) {
			fail(w, http.StatusNotFound, errNotFound.Error())
			return
		}
		found, err := store.Timeline(r.Context(), r.PathValue("id"))
		answer(w, found, err)
	})
	mux.HandleFunc("GET /v1/logins", func(w http.ResponseWriter, r *http.Request) {
		from, problem1 := time.Parse(time.RFC3339, r.URL.Query().Get("from"))
		to, problem2 := time.Parse(time.RFC3339, r.URL.Query().Get("to"))
		if errors.Join(problem1, problem2) != nil || !from.Before(to) || to.Sub(from) > longestOfLogins {
			fail(w, http.StatusUnprocessableEntity, "from and to must be times such as 2026-12-31T12:00:00Z, at most 3 hours apart")
			return
		}
		found, err := store.Logins(r.Context(), from, to, mostLogins)
		answer(w, found, err)
	})
	return mux
}

func answer(w http.ResponseWriter, found any, err error) {
	switch {
	case errors.Is(err, errNotFound):
		fail(w, http.StatusNotFound, err.Error())
	case err != nil:
		slog.Warn("cannot read the database", "problem", err.Error())
		fail(w, http.StatusServiceUnavailable, "the database does not answer. The events wait in Kafka")
	default:
		reply(w, http.StatusOK, found)
	}
}

func reply(w http.ResponseWriter, code int, data any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(data)
}

func fail(w http.ResponseWriter, code int, problem string) {
	reply(w, code, map[string]string{"error": problem})
}
