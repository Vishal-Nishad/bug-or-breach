package main

import (
	"crypto/subtle"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"strconv"
	"strings"
	"time"

	"go.opentelemetry.io/otel/attribute"
)

type changeRequest struct {
	V2Percent       *int   `json:"v2_percent"`
	ExpectedVersion *int   `json:"expected_version"`
	ProposalID      string `json:"proposal_id"`
	ApprovedBy      string `json:"approved_by"`
}

// newAPI builds the HTTP API. Reading is open to our own network, and changing needs the token.
func newAPI(canary *Canary, rule *Rule, token string) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		reply(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	mux.HandleFunc("GET /v1/canary", func(w http.ResponseWriter, _ *http.Request) {
		reply(w, http.StatusOK, struct {
			Status
			Rule Advice `json:"rule"`
		}{canary.Status(), rule.Advice()})
	})
	mux.HandleFunc("GET /v1/deployments", func(w http.ResponseWriter, r *http.Request) {
		minutes := 60
		if text := r.URL.Query().Get("minutes"); text != "" {
			n, err := strconv.Atoi(text)
			if err != nil || n < 1 || n > 1440 {
				fail(w, http.StatusUnprocessableEntity, "minutes must be from 1 to 1440")
				return
			}
			minutes = n
		}
		reply(w, http.StatusOK, map[string]any{
			"minutes": minutes, "v2_percent": canary.Status().V2Percent,
			"events": canary.EventsSince(time.Now().Add(-time.Duration(minutes) * time.Minute)),
		})
	})
	mux.HandleFunc("POST /v1/canary/weight", protect(token, func(w http.ResponseWriter, r *http.Request) {
		change(w, r, canary, false)
	}))
	mux.HandleFunc("POST /v1/canary/rollback", protect(token, func(w http.ResponseWriter, r *http.Request) {
		change(w, r, canary, true)
	}))
	return traced(mux)
}

func protect(token string, next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		sent, _ := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		if token == "" || subtle.ConstantTimeCompare([]byte(sent), []byte(token)) != 1 {
			fail(w, http.StatusUnauthorized, "a valid token is needed to change traffic")
			return
		}
		next(w, r)
	}
}

func change(w http.ResponseWriter, r *http.Request, canary *Canary, rollback bool) {
	var body changeRequest
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&body); err != nil {
		fail(w, http.StatusBadRequest, "the body is not valid: "+err.Error())
		return
	}
	key := r.Header.Get("Idempotency-Key")
	percent := 0
	switch {
	case key == "" || len(key) > 100:
		fail(w, http.StatusBadRequest, "the header Idempotency-Key is needed (at most 100 characters)")
		return
	case body.ProposalID == "" || body.ApprovedBy == "" || len(body.ProposalID) > 100 || len(body.ApprovedBy) > 100:
		fail(w, http.StatusUnprocessableEntity, "proposal_id and approved_by are needed (at most 100 characters)")
		return
	case body.ExpectedVersion == nil:
		fail(w, http.StatusUnprocessableEntity, "expected_version is needed")
		return
	case rollback && body.V2Percent != nil:
		fail(w, http.StatusUnprocessableEntity, "a rollback always sends all traffic to v1, so leave v2_percent out")
		return
	case !rollback:
		if body.V2Percent == nil {
			fail(w, http.StatusUnprocessableEntity, "v2_percent is needed")
			return
		}
		if _, ok := servers[*body.V2Percent]; !ok {
			fail(w, http.StatusUnprocessableEntity, "v2_percent must be 0, 10, 25, 50 or 100")
			return
		}
		percent = *body.V2Percent
	}

	status, repeated, err := canary.Do(r.Context(), Change{
		V2Percent: percent, ExpectedVersion: *body.ExpectedVersion, ProposalID: body.ProposalID,
		ApprovedBy: body.ApprovedBy, Key: key, Rollback: rollback,
	})
	note(r.Context(), attribute.String("proposal_id", body.ProposalID), attribute.Bool("repeated", repeated))
	switch {
	case errors.Is(err, errOldVersion), errors.Is(err, errProposalUsed):
		fail(w, http.StatusConflict, err.Error())
	case errors.Is(err, errKeyReused):
		fail(w, http.StatusUnprocessableEntity, err.Error())
	case errors.Is(err, errNotApplied):
		fail(w, http.StatusBadGateway, err.Error())
	case err != nil:
		slog.Error("change failed", "problem", err.Error())
		fail(w, http.StatusInternalServerError, err.Error())
	default:
		if repeated {
			w.Header().Set("Idempotent-Replay", "true")
		}
		slog.Info("split", "v2_percent", status.V2Percent, "version", status.Version, "repeated", repeated,
			"proposal_id", body.ProposalID)
		reply(w, http.StatusOK, status)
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
