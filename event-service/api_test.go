package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/santhosh-tekuri/jsonschema/v6"
	"go.yaml.in/yaml/v3"
)

func get(t *testing.T, api http.Handler, path string, code int) string {
	t.Helper()
	reply := httptest.NewRecorder()
	api.ServeHTTP(reply, httptest.NewRequestWithContext(t.Context(), "GET", path, nil))
	if reply.Code != code {
		t.Fatalf("%s: %d %s", path, reply.Code, reply.Body)
	}
	return reply.Body.String()
}

func TestTheAPIAndItsContractAgree(t *testing.T) {
	store, away := database(t)
	for _, m := range story() {
		if err := newSaver(t, store).Save(t.Context(), records(m.topic, m.value)); err != nil {
			t.Fatal(err)
		}
	}
	api := newAPI(store, newMetrics())
	file := filepath.Join(filepath.Dir(os.Getenv("CONTRACT")), "events.openapi.yaml")
	if os.Getenv("CONTRACT") == "" {
		file = "../contracts/events.openapi.yaml"
	}
	var contract any
	if err := yaml.Unmarshal(must(os.ReadFile(file)), &contract); err != nil {
		t.Fatal(err)
	}
	contract = must(jsonschema.UnmarshalJSON(strings.NewReader(string(must(json.Marshal(contract))))))
	compiler := jsonschema.NewCompiler()
	compiler.AssertFormat()
	if err := compiler.AddResource("file:///api", contract); err != nil {
		t.Fatal(err)
	}
	var paths []string
	for path := range contract.(map[string]any)["paths"].(map[string]any) {
		paths = append(paths, path)
	}
	slices.Sort(paths)
	if strings.Join(paths, " ") != "/v1/incidents /v1/incidents/{id} /v1/logins" {
		t.Fatalf("paths: %v", paths)
	}
	for path, schema := range map[string]string{"/v1/incidents": "List", "/v1/incidents/" + incident: "Timeline", "/v1/incidents/" + other: "Timeline",
		"/v1/logins?from=2026-12-01T00:00:00Z&to=2026-12-01T03:00:00Z": "Logins"} {
		found := must(jsonschema.UnmarshalJSON(strings.NewReader(get(t, api, path, 200))))
		if err := must(compiler.Compile("file:///api#/components/schemas/" + schema)).Validate(found); err != nil {
			t.Errorf("%s: %v", path, err)
		}
	}
	if list := get(t, api, "/v1/incidents?limit=1", 200); !strings.Contains(list, incident) || strings.Contains(list, other) {
		t.Errorf("the newest must come first: %s", list)
	}

	get(t, api, "/v1/incidents?limit=0", 422)
	get(t, api, "/v1/incidents/"+proposal, 404) // an ID that is not from an incident
	get(t, api, "/v1/incidents/no-id", 404)
	away.Store(true)
	store.db.Reset()
	if body := get(t, api, "/v1/incidents", 503); strings.Contains(body, "dial") {
		t.Errorf("too much detail for a caller: %s", body)
	}
	get(t, api, "/health", 200)
}

func TestNobodyCanChangeAnythingFromOutside(t *testing.T) {
	store, _ := database(t)
	api := newAPI(store, newMetrics())
	for _, method := range []string{"POST", "PUT", "DELETE", "PATCH"} {
		for _, path := range []string{"/v1/incidents", "/v1/incidents/" + incident, "/v1/replays"} {
			reply := httptest.NewRecorder()
			api.ServeHTTP(reply, httptest.NewRequestWithContext(t.Context(), method, path, strings.NewReader("{}")))
			if reply.Code != http.StatusMethodNotAllowed && reply.Code != http.StatusNotFound {
				t.Errorf("%s %s: %d", method, path, reply.Code)
			}
		}
	}
}
