package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

const token = "test-token"

// fakeProxy stands in for Nginx and counts how often traffic really moved.
type fakeProxy struct {
	mu      sync.Mutex
	applied []int
	broken  map[int]bool
}

func (p *fakeProxy) Apply(percent, _ int) error {
	time.Sleep(20 * time.Millisecond) // like Nginx, it takes time, so requests at the same moment really overlap
	p.mu.Lock()
	defer p.mu.Unlock()
	p.applied = append(p.applied, percent)
	if p.broken[percent] {
		return errors.New("refused")
	}
	return nil
}

type setup struct {
	t      *testing.T
	proxy  *fakeProxy
	canary *Canary
	rule   *Rule
	api    http.Handler
	file   string
}

func newSetup(t *testing.T, mode string) *setup {
	s := &setup{t: t, proxy: &fakeProxy{broken: map[int]bool{}}, file: filepath.Join(t.TempDir(), "state.json")}
	s.start(mode)
	return s
}

func (s *setup) start(mode string) {
	var err error
	if s.canary, err = NewCanary(s.file, s.proxy); err != nil {
		s.t.Fatal(err)
	}
	s.rule = &Rule{Mode: mode, HTTP: http.DefaultClient, Canary: s.canary}
	s.api = newAPI(s.canary, s.rule, token)
}

func (s *setup) send(method, path, key, body string, headers ...string) *httptest.ResponseRecorder {
	r := httptest.NewRequest(method, path, strings.NewReader(body))
	r.Header.Set("Authorization", "Bearer "+token)
	r.Header.Set("Idempotency-Key", key)
	for i := 0; i < len(headers); i += 2 {
		r.Header.Set(headers[i], headers[i+1])
	}
	w := httptest.NewRecorder()
	s.api.ServeHTTP(w, r)
	return w
}

func weight(percent, version int, proposal string) string {
	return fmt.Sprintf(`{"v2_percent":%d,"expected_version":%d,"proposal_id":%q,"approved_by":"vishal"}`, percent, version, proposal)
}

func want(t *testing.T, w *httptest.ResponseRecorder, code int) {
	t.Helper()
	if w.Code != code {
		t.Fatalf("got %d, want %d: %s", w.Code, code, w.Body)
	}
}

func TestChangeMovesTrafficAndCountsUp(t *testing.T) {
	s := newSetup(t, "advisory")
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(50, 1, "p1")), 200)
	got := s.canary.Status()
	if got.V2Percent != 50 || got.Version != 2 || *got.LastChange.From != 10 || got.LastChange.By != "human" {
		t.Fatalf("%+v", got)
	}
}

func TestRollbackSendsEverythingToV1(t *testing.T) {
	s := newSetup(t, "advisory")
	want(t, s.send("POST", "/v1/canary/rollback", "k1", `{"expected_version":1,"proposal_id":"p1","approved_by":"vishal"}`), 200)
	if got := s.canary.Status(); got.V2Percent != 0 {
		t.Fatalf("%+v", got)
	}
}

func TestRetryNeverActsTwice(t *testing.T) {
	s := newSetup(t, "advisory")
	first := s.send("POST", "/v1/canary/weight", "k1", weight(25, 1, "p1"))
	s.start("advisory") // the retry comes after a restart
	second := s.send("POST", "/v1/canary/weight", "k1", weight(25, 1, "p1"))
	want(t, first, 200)
	want(t, second, 200)
	if first.Body.String() != second.Body.String() || second.Header().Get("Idempotent-Replay") != "true" {
		t.Fatalf("not the same answer: %s / %s", first.Body, second.Body)
	}
	if len(s.proxy.applied) != 1 {
		t.Fatalf("traffic moved %d times", len(s.proxy.applied))
	}
}

func TestTwentyEqualRequestsAtOnceActOnce(t *testing.T) {
	s := newSetup(t, "advisory")
	var wg sync.WaitGroup
	codes := make([]int, 20)
	for i := range codes {
		wg.Go(func() { codes[i] = s.send("POST", "/v1/canary/weight", "same", weight(50, 1, "p1")).Code })
	}
	wg.Wait()
	for _, c := range codes {
		if c != 200 {
			t.Fatalf("codes %v", codes)
		}
	}
	if len(s.proxy.applied) != 1 || s.canary.Status().Version != 2 {
		t.Fatalf("moved %d times, version %d", len(s.proxy.applied), s.canary.Status().Version)
	}
}

func TestOnlyOneOfManyDecisionsOnTheSameVersionWins(t *testing.T) {
	s := newSetup(t, "advisory")
	var wg sync.WaitGroup
	codes := make([]int, 10)
	for i := range codes {
		wg.Go(func() {
			codes[i] = s.send("POST", "/v1/canary/weight", fmt.Sprint("k", i), weight(50, 1, fmt.Sprint("p", i))).Code
		})
	}
	wg.Wait()
	count := map[int]int{}
	for _, c := range codes {
		count[c]++
	}
	if count[200] != 1 || count[409] != 9 {
		t.Fatalf("%v", count)
	}
}

func TestRefusedRequestsDoNotMoveTraffic(t *testing.T) {
	good := weight(50, 1, "p1")
	for name, c := range map[string]struct {
		path, key, body string
		headers         []string
		code            int
	}{
		"no token":            {"weight", "k", good, []string{"Authorization", ""}, 401},
		"wrong token":         {"weight", "k", good, []string{"Authorization", "Bearer nope"}, 401},
		"no key":              {"weight", "", good, nil, 400},
		"old version":         {"weight", "k", weight(50, 0, "p1"), nil, 409},
		"share not allowed":   {"weight", "k", weight(33, 1, "p1"), nil, 422},
		"nobody approved":     {"weight", "k", `{"v2_percent":50,"expected_version":1,"proposal_id":"p1"}`, nil, 422},
		"no proposal":         {"weight", "k", `{"v2_percent":50,"expected_version":1,"approved_by":"v"}`, nil, 422},
		"no version":          {"weight", "k", `{"v2_percent":50,"proposal_id":"p1","approved_by":"v"}`, nil, 422},
		"unknown field":       {"weight", "k", `{"percent":50}`, nil, 400},
		"rollback with share": {"rollback", "k", good, nil, 422},
	} {
		t.Run(name, func(t *testing.T) {
			s := newSetup(t, "advisory")
			want(t, s.send("POST", "/v1/canary/"+c.path, c.key, c.body, c.headers...), c.code)
			if len(s.proxy.applied) != 0 || s.canary.Status().Version != 1 {
				t.Fatal("traffic moved")
			}
		})
	}
}

func TestAKeyOrProposalCannotBeUsedForSomethingElse(t *testing.T) {
	s := newSetup(t, "advisory")
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(50, 1, "p1")), 200)
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(100, 2, "p2")), 422)
	want(t, s.send("POST", "/v1/canary/weight", "k2", weight(100, 2, "p1")), 409)
}

func TestWhenNginxRefusesTheOldSplitComesBack(t *testing.T) {
	s := newSetup(t, "advisory")
	s.proxy.broken[50] = true
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(50, 1, "p1")), 502)
	if got := s.canary.Status(); got.V2Percent != 10 || got.Version != 1 || got.LastChange != nil {
		t.Fatalf("%+v", got)
	}
	if fmt.Sprint(s.proxy.applied) != "[50 10]" {
		t.Fatalf("applied %v", s.proxy.applied)
	}
	s.proxy.broken[50] = false // nothing happened, so the same request may try again
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(50, 1, "p1")), 200)
}

func TestADamagedStateFileStopsTheStart(t *testing.T) {
	file := filepath.Join(t.TempDir(), "state.json")
	if err := os.WriteFile(file, []byte("{half"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := NewCanary(file, &fakeProxy{}); err == nil {
		t.Fatal("it started with a guessed split")
	}
}

func TestDeploymentsShowStartsAndTrafficNewestFirst(t *testing.T) {
	s := newSetup(t, "advisory")
	now := time.Now()
	for range 2 { // seeing the same start twice adds it once
		_ = s.canary.RecordStart("v2", now.Add(-2*time.Minute))
	}
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(25, 1, "p1")), 200)
	_ = s.canary.RecordStart("v1", now.Add(-5*time.Minute)) // noticed late
	_ = s.canary.RecordStart("v1", now.Add(-3*time.Hour))

	w := s.send("GET", "/v1/deployments?minutes=60", "", "")
	want(t, w, 200)
	var got struct{ Events []Event }
	if err := json.Unmarshal(w.Body.Bytes(), &got); err != nil {
		t.Fatal(err)
	}
	order := ""
	for _, e := range got.Events {
		order += e.Type + e.Version + " "
	}
	if order != "traffic startv2 startv1 " {
		t.Fatalf("%q", order)
	}
	want(t, s.send("GET", "/v1/deployments?minutes=0", "", ""), 422)
}

func TestTheSimpleRule(t *testing.T) {
	good, slow, errs := Health{500, 0, 48}, Health{60, 0, 2006}, Health{60, 19, 50}
	for name, c := range map[string]struct {
		v1, v2 Health
		bad    bool
	}{
		"both healthy":              {good, Health{60, 0, 60}, false},
		"only v2 slow":              {good, slow, true},
		"only v2 has errors":        {good, errs, true},
		"both slow, like no Redis":  {Health{500, 0, 1900}, slow, false},
		"too few requests to v2":    {good, Health{29, 50, 2000}, false},
		"too few requests to v1":    {Health{10, 0, 48}, slow, false},
		"above 500 but not 3 times": {Health{500, 0, 300}, Health{60, 0, 700}, false},
	} {
		if got := failing(c.v1, c.v2) != ""; got != c.bad {
			t.Errorf("%s: got %v", name, got)
		}
	}
}

// prometheus answers each query with the numbers that are current at that moment.
func prometheus(t *testing.T, v1, v2 *Health, up *bool) string {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !*up {
			w.WriteHeader(503)
			return
		}
		q := r.URL.Query().Get("query")
		pick := func(h *Health) float64 {
			switch {
			case strings.Contains(q, "histogram"):
				return h.P95
			case strings.Contains(q, "5.."):
				return h.Requests * h.ErrorPercent / 100
			case strings.Contains(q, "start_time"):
				return 1_000_000
			}
			return h.Requests
		}
		fmt.Fprintf(w, `{"status":"success","data":{"result":[{"metric":{"version":"v1"},"value":[0,"%f"]},{"metric":{"version":"v2"},"value":[0,"%f"]}]}}`,
			pick(v1), pick(v2))
	}))
	t.Cleanup(server.Close)
	return server.URL
}

func TestOnlyTheTwoVersionsCanStart(t *testing.T) {
	s := newSetup(t, "advisory")
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprint(w, `{"status":"success","data":{"result":[{"metric":{"version":"v1"},"value":[0,"1000"]},{"metric":{"version":"unknown"},"value":[0,"2000"]}]}}`)
	}))
	defer server.Close()
	s.rule.Prometheus = server.URL
	s.rule.Check(context.Background())
	events := s.canary.EventsSince(time.Unix(0, 0))
	if len(events) != 1 || events[0].Version != "v1" {
		t.Fatalf("%+v", events)
	}
}

func TestAutoModeRollsBackAfterTwoBadChecks(t *testing.T) {
	v1, v2, up := Health{500, 0, 48}, Health{60, 0, 2006}, true
	s := newSetup(t, "auto")
	s.rule.Prometheus = prometheus(t, &v1, &v2, &up)
	s.rule.Check(context.Background())
	if s.canary.Status().V2Percent != 10 {
		t.Fatal("it acted after one check")
	}
	s.rule.Check(context.Background())
	got := s.canary.Status()
	if got.V2Percent != 0 || got.LastChange.By != "automatic rule" || got.LastChange.ApprovedBy != "" {
		t.Fatalf("%+v", got)
	}
	s.rule.Check(context.Background())
	s.rule.Check(context.Background())
	if len(s.proxy.applied) != 1 {
		t.Fatal("it rolled back again")
	}
}

func TestAdvisoryModeOnlyAdvises(t *testing.T) {
	v1, v2, up := Health{500, 0, 48}, Health{60, 30, 50}, true
	s := newSetup(t, "advisory")
	s.rule.Prometheus = prometheus(t, &v1, &v2, &up)
	for range 3 {
		s.rule.Check(context.Background())
	}
	advice := s.rule.Advice()
	if !advice.Rollback || !strings.Contains(advice.Reason, "30.0%") || len(s.proxy.applied) != 0 {
		t.Fatalf("%+v, applied %v", advice, s.proxy.applied)
	}
}

func TestAGoodCheckOrMissingDataStartsTheCountAgain(t *testing.T) {
	v1, v2, up := Health{500, 0, 48}, Health{60, 0, 2006}, true
	s := newSetup(t, "auto")
	s.rule.Prometheus = prometheus(t, &v1, &v2, &up)
	s.rule.Check(context.Background()) // bad
	up = false
	s.rule.Check(context.Background()) // no data is neither good nor bad
	if s.rule.Advice().Problem == "" {
		t.Fatal("it did not say that data is missing")
	}
	up = true
	s.rule.Check(context.Background()) // bad again, but only the first in a row
	v2.P95 = 50
	s.rule.Check(context.Background()) // good
	v2.P95 = 2006
	s.rule.Check(context.Background()) // the first in a row again
	if len(s.proxy.applied) != 0 {
		t.Fatal("it rolled back without two bad checks in a row")
	}
}

func TestAutoRollbackStepsBackWhenAHumanWasFaster(t *testing.T) {
	s := newSetup(t, "auto")
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(25, 1, "p1")), 200)
	if err := s.canary.AutoRollback(t.Context(), 1, "slow"); !errors.Is(err, errOldVersion) {
		t.Fatal(err)
	}
}

func TestNginxFileAndConfirmation(t *testing.T) {
	dir, ignore := t.TempDir(), false
	nginx := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		data, _ := os.ReadFile(filepath.Join(dir, "split.conf"))
		_, rest, _ := strings.Cut(string(data), `return 200 "`)
		answer, _, _ := strings.Cut(rest, `"`)
		if ignore {
			answer = "v1-10%"
		}
		fmt.Fprint(w, answer)
	}))
	defer nginx.Close()
	n := Nginx{Dir: dir, URL: nginx.URL, Timeout: 2 * time.Second, HTTP: http.DefaultClient}

	for percent := range servers {
		if err := n.Apply(percent, 7); err != nil {
			t.Fatal(err)
		}
		data, _ := os.ReadFile(filepath.Join(dir, "split.conf"))
		if strings.Contains(string(data), "weight=0") {
			t.Fatal("Nginx refuses weight=0")
		}
		if percent == 0 && !strings.Contains(string(data), "server app-v2:8000 down resolve;") {
			t.Fatalf("v2 still gets traffic:\n%s", data)
		}
	}
	ignore, n.Timeout = true, 300*time.Millisecond
	if err := n.Apply(50, 8); err == nil {
		t.Fatal("it believed the change without a confirmation")
	}
	if err := n.Apply(33, 9); err == nil {
		t.Fatal("33 is not allowed")
	}
}

func TestStoppingWaitsForARunningChange(t *testing.T) {
	s := newSetup(t, "advisory")
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	ctx, stop := context.WithCancel(t.Context())
	started := make(chan struct{})
	server := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		close(started)
		time.Sleep(200 * time.Millisecond)
		s.api.ServeHTTP(w, r)
	})}
	go func() {
		r, _ := http.NewRequest("POST", "http://"+listener.Addr().String()+"/v1/canary/weight", strings.NewReader(weight(25, 1, "p1")))
		r.Header.Set("Authorization", "Bearer "+token)
		r.Header.Set("Idempotency-Key", "k1")
		_, _ = http.DefaultClient.Do(r)
	}()
	go func() { <-started; stop() }()
	if err := serve(ctx, server, listener); err != nil {
		t.Fatal(err)
	}
	if now := s.canary.Status(); now.V2Percent != 25 { // the program would end here
		t.Fatalf("it stopped in the middle of a change: %+v", now)
	}
}
